"""
Manager reports for WebCarRental.

  REP-1.1  Reports page with the day's new rentals, pickups and returns, and a total for each
  REP-1.2  Choose the date, and all locations together or one location
  REP-2.1  How often each category and each vehicle was rented in a period (confirmed bookings only)
  REP-2.2  Utilization table and graph, most rented to least rented
  REP-3.1  Revenue by day, week, month, quarter and year, including deposits kept from late cancellations
  REP-3.2  Revenue by vehicle or by category, sortable
  REP-3.3  Export the revenue summary as .xlsx or .pdf

Only manager accounts can open these pages. Customer contact details are never shown; the
pickup and return lists show the customer's name only, so staff know who to expect.
"""
import math
from datetime import date, datetime, timedelta

from flask import Response, flash, render_template, request, url_for

import exporters

PERIODS = {"day": "Day", "week": "Week", "month": "Month", "quarter": "Quarter", "year": "Year"}
MAX_DAILY_BUCKETS = 62
NOTE = "All amounts include HST."
MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


# ---------------------------------------------------------------- helpers --
def parse_day(value, default):
    try:
        return date.fromisoformat(value) if value else default
    except ValueError:
        return default


def nice(d):
    return f"{MONTHS[d.month - 1]} {d.day}, {d.year}"


def locations(db):
    return [r[0] for r in db.execute(
        "SELECT location FROM vehicles UNION SELECT location FROM reservations ORDER BY 1")]


def nice_max(value, ticks=4):
    """Axis maximum with clean tick steps (1, 2, 2.5 or 5 x 10^n per step)."""
    if value <= 0:
        return 1
    raw = value / ticks
    mag = 10 ** math.floor(math.log10(raw))
    step = next(s * mag for s in (1, 2, 2.5, 5, 10) if s * mag >= raw)
    return step * ticks


def nice_axis(value):
    """(axis maximum, number of tick steps): whichever of 4 or 5 steps leaves less empty space."""
    return min(((nice_max(value, n), n) for n in (4, 5)), key=lambda a: a[0])


def compact_money(v):
    if v >= 1000:
        k = v / 1000
        return f"${k:.0f}K" if k == int(k) else f"${k:.1f}K"
    return f"${v:,.0f}"


# ------------------------------------------------------- REP-1 Daily summary --
def daily_summary(db, day, location=None):
    d = day.isoformat()
    where_loc = " AND r.location = ?" if location else ""
    extra = [location] if location else []

    def fetch(date_col, order):
        return db.execute(
            f"""SELECT r.*, COALESCE(u.full_name, 'Deleted account') AS customer
                FROM reservations r LEFT JOIN users u ON u.id = r.user_id
                WHERE r.status = 'confirmed' AND substr(r.{date_col}, 1, 10) = ?{where_loc}
                ORDER BY r.{order}""", [d] + extra).fetchall()

    new = fetch("created_at", "created_at")
    pickups = fetch("pickup_at", "pickup_at")
    returns = fetch("return_at", "return_at")
    by_location = []
    if not location:
        for loc in locations(db):
            counts = [sum(1 for r in rows if r["location"] == loc) for rows in (new, pickups, returns)]
            if any(counts):
                by_location.append({"location": loc, "new": counts[0], "pickups": counts[1],
                                    "returns": counts[2]})
    return {
        "new": new, "pickups": pickups, "returns": returns, "by_location": by_location,
        "new_value": round(sum(r["total"] for r in new), 2),
        "balance_due": round(sum(r["total"] - r["deposit"] for r in pickups), 2),
    }


# ------------------------------------------------------- REP-2 Utilization --
def utilization(db, start, end, categories):
    """Rentals per category and per vehicle, counting confirmed reservations whose pickup
    falls in [start, end]. Cancelled bookings are not counted."""
    rows = db.execute(
        """SELECT registration_no, vehicle_name, category, location,
                  COUNT(*) AS rentals, SUM(days) AS days
           FROM reservations
           WHERE status = 'confirmed' AND substr(pickup_at, 1, 10) BETWEEN ? AND ?
           GROUP BY registration_no""", (start.isoformat(), end.isoformat())).fetchall()
    found = {r["registration_no"].upper(): dict(r) for r in rows}
    fleet = db.execute("SELECT * FROM vehicles").fetchall()
    in_fleet = set()
    for v in fleet:
        reg = v["registration_no"].upper()
        in_fleet.add(reg)
        entry = found.setdefault(reg, {"registration_no": v["registration_no"], "rentals": 0, "days": 0})
        entry.update(vehicle_name=f"{v['make']} {v['model']}", category=v["category"], location=v["location"],
                     status=v["status"])
    vehicles = list(found.values())
    for v in vehicles:
        v["removed"] = v["registration_no"].upper() not in in_fleet
        v["days"] = v["days"] or 0
    total = sum(v["rentals"] for v in vehicles)
    for v in vehicles:
        v["share"] = v["rentals"] / total if total else 0
    vehicles.sort(key=lambda v: (-v["rentals"], -v["days"], v["vehicle_name"]))

    cats = {c: {"category": c, "rentals": 0, "days": 0, "vehicles": 0} for c in categories}
    for v in vehicles:
        c = cats.setdefault(v["category"], {"category": v["category"], "rentals": 0, "days": 0, "vehicles": 0})
        c["rentals"] += v["rentals"]
        c["days"] += v["days"]
        if not v["removed"]:
            c["vehicles"] += 1
    cat_list = sorted(cats.values(), key=lambda c: (-c["rentals"], -c["days"], c["category"]))
    for c in cat_list:
        c["share"] = c["rentals"] / total if total else 0
        c["per_vehicle"] = c["rentals"] / c["vehicles"] if c["vehicles"] else 0
    return {"vehicles": vehicles, "categories": cat_list, "total": total,
            "total_days": sum(v["days"] for v in vehicles)}


# ----------------------------------------------------------- REP-3 Revenue --
def bucket_of(d, period):
    if period == "day":
        return d, nice(d), f"{MONTHS[d.month - 1]} {d.day}"
    if period == "week":
        monday = d - timedelta(days=d.weekday())
        return monday, f"Week of {nice(monday)}", f"{MONTHS[monday.month - 1]} {monday.day}"
    if period == "month":
        return (d.year, d.month), f"{MONTHS[d.month - 1]} {d.year}", f"{MONTHS[d.month - 1]} {str(d.year)[2:]}"
    if period == "quarter":
        q = (d.month - 1) // 3 + 1
        return (d.year, q), f"Q{q} {d.year}", f"Q{q} {str(d.year)[2:]}"
    return d.year, str(d.year), str(d.year)


def revenue_items(db, start, end, now, category=None):
    """Money the business has earned in [start, end]:
       - the full price of each rental that has been picked up, on its pickup date
       - the deposit kept from each late cancellation, on the date it was cancelled
       Refunded deposits and bookings that have not started yet are not revenue."""
    cat_sql, extra = (" AND category = ?", [category]) if category else ("", [])
    s, e, n = start.isoformat(), end.isoformat(), now.strftime("%Y-%m-%dT%H:%M")
    items = []
    for r in db.execute(
            f"""SELECT * FROM reservations WHERE status = 'confirmed' AND pickup_at <= ?
                AND substr(pickup_at, 1, 10) BETWEEN ? AND ?{cat_sql}""", [n, s, e] + extra):
        items.append({"date": date.fromisoformat(r["pickup_at"][:10]), "rental": r["total"], "kept": 0.0,
                      "vehicle": r["vehicle_name"], "reg": r["registration_no"], "category": r["category"]})
    for r in db.execute(
            f"""SELECT * FROM reservations WHERE status = 'cancelled' AND deposit_status = 'kept'
                AND substr(cancelled_at, 1, 10) BETWEEN ? AND ?{cat_sql}""", [s, e] + extra):
        items.append({"date": date.fromisoformat(r["cancelled_at"][:10]), "rental": 0.0, "kept": r["deposit"],
                      "vehicle": r["vehicle_name"], "reg": r["registration_no"], "category": r["category"]})
    return items


def revenue_report(db, start, end, period, now, category=None, group="vehicle", sort="revenue", direction="desc"):
    items = revenue_items(db, start, end, now, category)

    # REP-3.1: one row per period, including periods with no revenue
    buckets, order = {}, []
    d = start
    while d <= end:
        key, label, short = bucket_of(d, period)
        if key not in buckets:
            buckets[key] = {"label": label, "short": short, "rentals": 0, "rental": 0.0, "kept": 0.0}
            order.append(key)
        d += timedelta(days=1)
    for it in items:
        b = buckets[bucket_of(it["date"], period)[0]]
        b["rentals"] += 1 if it["rental"] else 0
        b["rental"] += it["rental"]
        b["kept"] += it["kept"]
    periods = [buckets[k] for k in order]
    for b in periods:
        b["rental"], b["kept"] = round(b["rental"], 2), round(b["kept"], 2)
        b["total"] = round(b["rental"] + b["kept"], 2)

    # REP-3.2: breakdown by vehicle or category
    groups = {}
    for it in items:
        key = it["reg"].upper() if group == "vehicle" else it["category"]
        g = groups.setdefault(key, {"name": it["vehicle"] if group == "vehicle" else it["category"],
                                    "cat": it["category"], "reg": it["reg"],
                                    "detail": f"{it['category']}, {it['reg']}" if group == "vehicle" else "",
                                    "rentals": 0, "rental": 0.0, "kept": 0.0})
        g["rentals"] += 1 if it["rental"] else 0
        g["rental"] += it["rental"]
        g["kept"] += it["kept"]
    rental_total = round(sum(it["rental"] for it in items), 2)
    kept_total = round(sum(it["kept"] for it in items), 2)
    grand = round(rental_total + kept_total, 2)
    breakdown = list(groups.values())
    for g in breakdown:
        g["rental"], g["kept"] = round(g["rental"], 2), round(g["kept"], 2)
        g["total"] = round(g["rental"] + g["kept"], 2)
        g["share"] = g["total"] / grand if grand else 0
    keyf = {"revenue": lambda g: (g["total"], g["name"]), "rentals": lambda g: (g["rentals"], g["total"]),
            "name": lambda g: g["name"].lower()}[sort]
    breakdown.sort(key=keyf, reverse=direction == "desc")

    rentals = sum(b["rentals"] for b in periods)
    upcoming = db.execute(
        f"""SELECT COUNT(*), COALESCE(SUM(total), 0) FROM reservations
            WHERE status = 'confirmed' AND pickup_at > ?{' AND category = ?' if category else ''}""",
        [now.strftime("%Y-%m-%dT%H:%M")] + ([category] if category else [])).fetchone()
    return {"periods": periods, "breakdown": breakdown, "total": grand, "rental_total": rental_total,
            "kept_total": kept_total, "rentals": rentals,
            "average": round(rental_total / rentals, 2) if rentals else 0.0,
            "kept_count": sum(1 for it in items if it["kept"]),
            "upcoming_count": upcoming[0], "upcoming_total": round(upcoming[1], 2)}


def column_chart(periods):
    """Single-series column chart of revenue per period, as percentages for an HTML chart."""
    peak = max((p["total"] for p in periods), default=0)
    axis_max, steps = nice_axis(peak)
    n = max(len(periods), 1)
    every = max(1, round(n / 12))                     # label at most ~12 periods
    peak_i = max(range(len(periods)), key=lambda i: periods[i]["total"]) if periods and peak else None
    cols = []
    for i, p in enumerate(periods):
        cols.append({"h": round(100 * p["total"] / axis_max, 3) if axis_max else 0,
                     "label": p["short"] if i % every == 0 else "", "minor": (i // every) % 2 == 1,
                     "tip": f"{p['label']}: ${p['total']:,.2f}, {p['rentals']} rental{'s' if p['rentals'] != 1 else ''}",
                     "peak": compact_money(peak) if i == peak_i else ""})
    ticks = [{"pct": round(100 * k / steps, 3), "label": compact_money(axis_max * k / steps)} for k in range(steps + 1)]
    return {"cols": cols, "ticks": ticks}


# ------------------------------------------------------------ REP-3.3 Export --
def export_rows(rep, f):
    title = "WebCarRental revenue summary"
    scope = (f"{nice(f['start'])} to {nice(f['end'])}, by {PERIODS[f['period']].lower()}, "
             f"{f['category'] or 'all categories'}")
    return title, scope


def build_xlsx(rep, f, generated):
    title, scope = export_rows(rep, f)
    group_name = "Vehicle" if f["group"] == "vehicle" else "Category"
    summary = [
        [(title, "title")], [(scope, "muted")], [(f"Generated {generated}. All amounts include HST.", "muted")], [],
        [("Total revenue", "bold"), (rep["total"], "money_bold")],
        ["Rental revenue", (rep["rental_total"], "money")],
        ["Deposits kept from late cancellations", (rep["kept_total"], "money")],
        ["Rentals", rep["rentals"]],
        ["Average rental", (rep["average"], "money")],
        ["Booked, not yet picked up", (rep["upcoming_total"], "money")],
    ]
    by_period = [[(PERIODS[f["period"]], "header"), ("Rentals", "header_right"), ("Rental revenue", "header_right"),
                  ("Kept deposits", "header_right"), ("Total revenue", "header_right")]]
    for p in rep["periods"]:
        by_period.append([p["label"], p["rentals"], (p["rental"], "money"), (p["kept"], "money"),
                          (p["total"], "money")])
    by_period.append([("Total", "bold"), (rep["rentals"], "int_bold"), (rep["rental_total"], "money_bold"),
                      (rep["kept_total"], "money_bold"), (rep["total"], "money_bold")])
    breakdown = [[(group_name, "header")] + ([("Category", "header"), ("Registration #", "header")]
                                             if f["group"] == "vehicle" else [])
                 + [("Rentals", "header_right"), ("Rental revenue", "header_right"),
                    ("Kept deposits", "header_right"), ("Total revenue", "header_right"),
                    ("Share", "header_right")]]
    for g in rep["breakdown"]:
        lead = [g["name"]] + ([g["cat"], g["reg"]] if f["group"] == "vehicle" else [])
        breakdown.append(lead + [g["rentals"], (g["rental"], "money"), (g["kept"], "money"),
                                 (g["total"], "money"), (round(g["share"], 4), "pct")])
    widths_b = [24, 12, 15, 10, 16, 15, 16, 9] if f["group"] == "vehicle" else [16, 10, 16, 15, 16, 9]
    return exporters.xlsx_bytes([
        ("Summary", summary, [44, 16]),
        (f"By {PERIODS[f['period']].lower()}", by_period, [24, 10, 16, 15, 16]),
        (f"By {group_name.lower()}", breakdown, widths_b),
    ])


def build_pdf(rep, f, generated):
    title, scope = export_rows(rep, f)
    pdf = exporters.Pdf(title)
    M, R = 48, 612 - 48
    ink, muted, line, data, fill = "#15191d", "#5a626a", "#dcdfe2", "#4a545d", "#eef0f2"

    pdf.text(M, 57, "WebCarRental", 13, True)
    pdf.text(R, 57, f"Generated {generated}", 8.5, color=muted, align="right")
    pdf.text(M, 96, "Revenue summary", 20, True)
    pdf.text(M, 114, scope, 10, color=muted)

    tiles = [("Total revenue", f"${rep['total']:,.2f}"), ("Rentals", f"{rep['rentals']:,}"),
             ("Average rental", f"${rep['average']:,.2f}"), ("Deposits kept", f"${rep['kept_total']:,.2f}")]
    tw = (R - M - 3 * 10) / 4
    for i, (label, value) in enumerate(tiles):
        x = M + i * (tw + 10)
        pdf.rect(x, 132, tw, 52, fill)
        pdf.text(x + 10, 150, label, 8.5, color=muted)
        pdf.text(x + 10, 172, value, 15, True)

    # Column chart of revenue per period
    top, h = 214, 120
    pdf.text(M, 206, f"Revenue by {PERIODS[f['period']].lower()}", 11, True)
    peak = max((p["total"] for p in rep["periods"]), default=0)
    axis_max, steps = nice_axis(peak)
    left = M + 40
    for i in range(steps + 1):
        y = top + h - h * i / steps
        pdf.line(left, y, R, y, line, 0.5)
        pdf.text(left - 6, y + 3, compact_money(axis_max * i / steps), 7.5, color=muted, align="right")
    n = max(len(rep["periods"]), 1)
    slot = (R - left) / n
    bar = min(20, slot * 0.62)
    every = max(1, round(n / 12))
    for i, p in enumerate(rep["periods"]):
        bh = h * p["total"] / axis_max if axis_max else 0
        x = left + slot * i + (slot - bar) / 2
        if bh > 0:
            pdf.rect(x, top + h - bh, bar, bh, data)
        if i % every == 0:
            pdf.text(left + slot * i + slot / 2, top + h + 12, p["short"], 7.5, color=muted, align="center")

    y = top + h + 40

    def table(y, heading, cols, rows, total=None):
        """cols: (title, width, align). Starts a new page when the table runs past the bottom."""
        def header(y):
            pdf.rect(M, y, R - M, 18, fill)
            x = M
            for t, w, a in cols:
                pdf.text(x + w - 6 if a == "right" else x + 6, y + 12.5, t, 8.5, True, align=a)
                x += w
            return y + 18

        if y > 792 - 120:
            pdf.new_page()
            y = 56
        pdf.text(M, y, heading, 11, True)
        y = header(y + 8)
        for idx, row in enumerate(rows + ([total] if total else [])):
            if y > 792 - 60:
                pdf.new_page()
                y = header(56)
            bold = total is not None and idx == len(rows)
            x = M
            for (t, w, a), v in zip(cols, row):
                pdf.text(x + w - 6 if a == "right" else x + 6, y + 12, str(v), 8.5, bold, ink, a)
                x += w
            y += 17
            pdf.line(M, y, R, y, line, 0.5)
        return y + 22

    money = lambda v: f"${v:,.2f}"
    y = table(y, f"By {PERIODS[f['period']].lower()}",
              [(PERIODS[f["period"]], 196, "left"), ("Rentals", 70, "right"), ("Rental revenue", 90, "right"),
               ("Kept deposits", 80, "right"), ("Total", 80, "right")],
              [[p["label"], p["rentals"], money(p["rental"]), money(p["kept"]), money(p["total"])]
               for p in rep["periods"]],
              ["Total", rep["rentals"], money(rep["rental_total"]), money(rep["kept_total"]), money(rep["total"])])
    group_name = "Vehicle" if f["group"] == "vehicle" else "Category"
    y = table(y, f"By {group_name.lower()}",
              [(group_name, 170, "left"), ("Rentals", 56, "right"), ("Rental revenue", 90, "right"),
               ("Kept deposits", 84, "right"), ("Total", 66, "right"), ("Share", 50, "right")],
              [[g["name"], g["rentals"], money(g["rental"]), money(g["kept"]), money(g["total"]),
                f"{g['share'] * 100:.1f}%"] for g in rep["breakdown"]]
              or [["No revenue in this period", "", "", "", "", ""]])
    if y + 24 > 792 - 36:                             # keep the two-line note above the page number
        pdf.new_page()
        y = 56
    words, line_ = NOTE.split(), ""
    for w in words:                                   # wrap the note to the page width
        if pdf.width(f"{line_} {w}".strip(), 8) > R - M:
            pdf.text(M, y, line_, 8, color=muted)
            y, line_ = y + 11, w
        else:
            line_ = f"{line_} {w}".strip()
    pdf.text(M, y, line_, 8, color=muted)
    total_pages = len(pdf.pages)
    for i, ops in enumerate(pdf.pages, 1):
        pdf.ops = ops
        pdf.text(R, 792 - 28, f"Page {i} of {total_pages}", 8, color=muted, align="right")
    return pdf.bytes()


# ------------------------------------------------------------------ routes --
def init_reports(app, manager_required, categories):
    get_db = app.get_db

    def now():
        return datetime.now().replace(second=0, microsecond=0)

    # ---------------------------------------- REP-1.1 / REP-1.2 Daily summary --
    @app.route("/manager/reports")
    @manager_required
    def reports_daily():
        db = get_db()
        today = date.today()
        day = parse_day(request.args.get("date"), today)
        locs = locations(db)
        loc = request.args.get("location", "")
        loc = loc if loc in locs else ""
        data = daily_summary(db, day, loc or None)
        return render_template("reports_daily.html", tab="daily", day=day, day_label=nice(day), loc=loc,
                               locations=locs, d=data, is_today=day == today,
                               prev=(day - timedelta(days=1)).isoformat(), next=(day + timedelta(days=1)).isoformat(),
                               today=today.isoformat())

    # ------------------------------------------- REP-2.1 / REP-2.2 Utilization --
    def range_from_args(default_days):
        today = date.today()
        end = parse_day(request.args.get("end"), today)
        start = parse_day(request.args.get("start"), end - timedelta(days=default_days - 1))
        if start > end:
            flash("The start date must be on or before the end date.", "error")
            start = end
        return start, end

    @app.route("/manager/reports/utilization")
    @manager_required
    def reports_utilization():
        start, end = range_from_args(90)
        data = utilization(get_db(), start, end, categories)
        today = date.today()
        presets = [(label, (today - timedelta(days=n - 1)).isoformat(), today.isoformat())
                   for label, n in (("Last 30 days", 30), ("Last 90 days", 90), ("Last 12 months", 365))]
        return render_template("reports_utilization.html", tab="utilization", start=start, end=end,
                               range_label=f"{nice(start)} to {nice(end)}", u=data, presets=presets,
                               max_cat=max((c["rentals"] for c in data["categories"]), default=0) or 1,
                               max_veh=max((v["rentals"] for v in data["vehicles"]), default=0) or 1)

    # ------------------------------------------- REP-3.1 / 3.2 / 3.3 Revenue --
    def revenue_filters():
        today = date.today()
        default_start = date(today.year - 1, today.month, 1) + timedelta(days=32)
        default_start = default_start.replace(day=1)          # first day of the month, 11 months ago
        f = {"period": request.args.get("period", "month"),
             "category": request.args.get("category", ""),
             "group": request.args.get("group", "vehicle"),
             "sort": request.args.get("sort", "revenue"),
             "dir": request.args.get("dir", "desc")}
        f["end"] = parse_day(request.args.get("end"), today)
        f["start"] = parse_day(request.args.get("start"), default_start)
        if f["start"] > f["end"]:
            flash("The start date must be on or before the end date.", "error")
            f["start"] = f["end"]
        f["period"] = f["period"] if f["period"] in PERIODS else "month"
        f["category"] = f["category"] if f["category"] in categories else ""
        f["group"] = f["group"] if f["group"] in ("vehicle", "category") else "vehicle"
        f["sort"] = f["sort"] if f["sort"] in ("revenue", "rentals", "name") else "revenue"
        f["dir"] = f["dir"] if f["dir"] in ("asc", "desc") else "desc"
        note = None
        if f["period"] == "day" and (f["end"] - f["start"]).days + 1 > MAX_DAILY_BUCKETS:
            note = f"Ranges over {MAX_DAILY_BUCKETS} days are shown by week."
            f["period"] = "week"
        return f, note

    def build(f):
        return revenue_report(get_db(), f["start"], f["end"], f["period"], now(), f["category"] or None,
                              f["group"], f["sort"], f["dir"])

    def query(f, **changes):
        q = {"start": f["start"].isoformat(), "end": f["end"].isoformat(), "period": f["period"],
             "category": f["category"], "group": f["group"], "sort": f["sort"], "dir": f["dir"]}
        q.update(changes)
        return {k: v for k, v in q.items() if v}

    @app.route("/manager/reports/revenue")
    @manager_required
    def reports_revenue():
        f, note = revenue_filters()
        if note:
            flash(note, "info")
        rep = build(f)
        today = date.today()
        q_start = date(today.year, ((today.month - 1) // 3) * 3 + 1, 1)
        presets = [
            ("This month", today.replace(day=1), "day"),
            ("This quarter", q_start, "week"),
            ("This year", today.replace(month=1, day=1), "month"),
            ("Last 12 months", (date(today.year - 1, today.month, 1) + timedelta(days=32)).replace(day=1), "month"),
        ]

        def sort_link(col):
            new_dir = "asc" if f["sort"] == col and f["dir"] == "desc" else "desc"
            if f["sort"] != col:
                new_dir = "asc" if col == "name" else "desc"
            return url_for("reports_revenue", **query(f, sort=col, dir=new_dir))

        return render_template(
            "reports_revenue.html", tab="revenue", f=f, rep=rep, periods=PERIODS, chart=column_chart(rep["periods"]),
            range_label=f"{nice(f['start'])} to {nice(f['end'])}", sort_link=sort_link,
            presets=[(label, url_for("reports_revenue", **query(f, start=s.isoformat(), end=today.isoformat(),
                                                                 period=p))) for label, s, p in presets],
            xlsx_url=url_for("reports_revenue_xlsx", **query(f)), pdf_url=url_for("reports_revenue_pdf", **query(f)))

    def filename(f, ext):
        return f"webcarrental-revenue-{f['start'].isoformat()}-to-{f['end'].isoformat()}.{ext}"

    def generated():
        n = now()
        return f"{nice(n.date())} at {n.hour % 12 or 12}:{n:%M %p}"

    @app.route("/manager/reports/revenue.xlsx")
    @manager_required
    def reports_revenue_xlsx():
        f, _ = revenue_filters()
        data = build_xlsx(build(f), f, generated())
        return Response(data, mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers={"Content-Disposition": f"attachment; filename={filename(f, 'xlsx')}"})

    @app.route("/manager/reports/revenue.pdf")
    @manager_required
    def reports_revenue_pdf():
        f, _ = revenue_filters()
        data = build_pdf(build(f), f, generated())
        return Response(data, mimetype="application/pdf",
                        headers={"Content-Disposition": f"attachment; filename={filename(f, 'pdf')}"})
