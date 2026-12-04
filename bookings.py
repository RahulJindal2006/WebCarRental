"""
Reservations for WebCarRental.

  UI-2.1  Reservations table + server-side double-booking check
  UI-2.2  Reservation page (dates, times, total price, booked dates greyed out)
  UI-2.3  Initial deposit collected with the reservation
  UI-2.4  Unique confirmation number + confirmation email
  UI-3.1  My reservations page with Cancel
  UI-3.2  48-hour cancellation policy and deposit refund
  UI-4.1  Rental history
  UI-4.2  Print / share / download history
"""
import csv
import io
import math
import secrets
import sqlite3
from datetime import date, datetime, timedelta

from flask import (Response, abort, flash, g, make_response, redirect, render_template,
                   request, url_for)

TAX_RATE = 0.13            # Ontario HST
DEPOSIT_RATE = 0.20        # share of the total collected at booking
FREE_CANCEL_HOURS = 48     # cancel at least this long before pickup for a refund
OPEN_HOUR, CLOSE_HOUR = 8, 20
MAX_RENTAL_DAYS = 30
FMT = "%Y-%m-%dT%H:%M"
CONF_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"   # no 0/O or 1/I look-alikes


# ------------------------------------------------------------ pure helpers --
def quote(daily_rate, pickup, ret):
    """Price for a rental. Each started 24 hours counts as one day."""
    days = max(1, math.ceil((ret - pickup).total_seconds() / 86400))
    subtotal = round(daily_rate * days, 2)
    tax = round(subtotal * TAX_RATE, 2)
    total = round(subtotal + tax, 2)
    deposit = round(total * DEPOSIT_RATE, 2)
    return {"days": days, "subtotal": subtotal, "tax": tax, "total": total,
            "deposit": deposit, "balance": round(total - deposit, 2)}


def new_confirmation_no():
    return "WCR-" + "".join(secrets.choice(CONF_ALPHABET) for _ in range(6))


def refund_due(pickup, now):
    """UI-3.2: the deposit is refunded only when cancelling 48+ hours before pickup."""
    return pickup - now >= timedelta(hours=FREE_CANCEL_HOURS)


def _luhn_ok(number):
    total = 0
    for i, ch in enumerate(reversed(number)):
        d = int(ch)
        if i % 2 == 1:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
    return total % 10 == 0


def check_card(name, number, expiry, cvc, today=None):
    """Validate card details. Returns (digits, error)."""
    today = today or date.today()
    digits = "".join(c for c in number if c.isdigit())
    if len(name.strip()) < 2:
        return None, "Enter the name on the card."
    if not 13 <= len(digits) <= 19 or not _luhn_ok(digits):
        return None, "Enter a valid card number."
    try:
        month, year = expiry.replace(" ", "").split("/")
        month, year = int(month), int(year) + (2000 if len(year) <= 2 else 0)
        if not 1 <= month <= 12 or (year, month) < (today.year, today.month):
            raise ValueError
    except ValueError:
        return None, "Enter a valid expiry date (MM/YY) that is not in the past."
    if not (cvc.isdigit() and len(cvc) in (3, 4)):
        return None, "Enter the 3 or 4 digit security code."
    return digits, None


def charge_deposit(digits, amount):
    """Stand-in for a payment processor. No money moves and the full card number
    is never stored: only the brand, last four digits and a reference are kept.
    Returns (payment, error)."""
    if digits == "4000000000000002":
        return None, "Your card was declined. Please try a different card."
    brand = {"4": "Visa", "5": "Mastercard", "3": "Amex"}.get(digits[0], "Card")
    return {"brand": brand, "last4": digits[-4:], "ref": "pay_" + secrets.token_hex(8),
            "amount": amount}, None


def insert_reservation(db, user_id, vehicle, pickup, ret, payment=None, status="confirmed",
                       deposit_status="paid", cancelled_at=None, request_token=None,
                       created_at=None):
    """Insert one reservation row. Raises sqlite3.IntegrityError when the vehicle is
    already booked for an overlapping period (database trigger)."""
    q = quote(vehicle["daily_rate"], pickup, ret)
    payment = payment or {"brand": "Visa", "last4": "4242", "ref": "pay_" + secrets.token_hex(8)}
    while True:
        conf = new_confirmation_no()
        if not db.execute("SELECT 1 FROM reservations WHERE confirmation_no = ?", (conf,)).fetchone():
            break
    db.execute(
        """INSERT INTO reservations (confirmation_no, user_id, vehicle_id, vehicle_name, registration_no,
               category, location, pickup_at, return_at, days, daily_rate, subtotal, tax, total, deposit,
               deposit_status, card_brand, card_last4, payment_ref, status, cancelled_at, request_token,
               created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                   COALESCE(?, datetime('now','localtime')))""",
        (conf, user_id, vehicle["id"], f"{vehicle['make']} {vehicle['model']}", vehicle["registration_no"],
         vehicle["category"], vehicle["location"], pickup.strftime(FMT), ret.strftime(FMT), q["days"],
         vehicle["daily_rate"], q["subtotal"], q["tax"], q["total"], q["deposit"], deposit_status,
         payment["brand"], payment["last4"], payment["ref"], status, cancelled_at, request_token,
         created_at.strftime("%Y-%m-%d %H:%M:%S") if created_at else None))
    return conf


def amount_paid(r):
    """What the customer actually paid for a past booking (UI-4.1)."""
    if r["status"] == "cancelled":
        return r["deposit"] if r["deposit_status"] == "kept" else 0.0
    return r["total"]


# ------------------------------------------------------------------ routes --
def init_bookings(app, login_required):
    get_db = app.get_db

    def now():
        return datetime.now().replace(second=0, microsecond=0)

    def now_str():
        return now().strftime(FMT)

    def is_free(db, vehicle_id, pickup, ret):
        return db.execute(
            """SELECT 1 FROM reservations WHERE vehicle_id = ? AND status = 'confirmed'
               AND pickup_at < ? AND return_at > ?""",
            (vehicle_id, ret.strftime(FMT), pickup.strftime(FMT))).fetchone() is None

    def booked_ranges(db, vehicle_id):
        """Days that already have a booking, for greying out on the calendar."""
        rows = db.execute(
            """SELECT pickup_at, return_at FROM reservations
               WHERE vehicle_id = ? AND status = 'confirmed' AND return_at > ? ORDER BY pickup_at""",
            (vehicle_id, now_str())).fetchall()
        return [[r["pickup_at"][:10], r["return_at"][:10]] for r in rows]

    def own_reservation(conf):
        r = get_db().execute("SELECT * FROM reservations WHERE confirmation_no = ?", (conf,)).fetchone()
        if r is None:
            abort(404)
        if r["user_id"] != g.user["id"] and g.user["role"] != "manager":
            abort(403)
        return r

    def email_confirmation(r):
        body = (
            f"Hi {g.user['full_name'].split()[0]},\n\n"
            f"Your reservation is confirmed.\n\n"
            f"Confirmation number: {r['confirmation_no']}\n"
            f"Vehicle: {r['vehicle_name']} ({r['category']})\n"
            f"Pickup: {app.jinja_env.filters['dt'](r['pickup_at'])} at our {r['location']} branch\n"
            f"Return: {app.jinja_env.filters['dt'](r['return_at'])}\n\n"
            f"Total ({r['days']} day{'s' if r['days'] != 1 else ''}, incl. tax): ${r['total']:,.2f}\n"
            f"Deposit paid today: ${r['deposit']:,.2f} ({r['card_brand']} ending {r['card_last4']})\n"
            f"Balance due at pickup: ${r['total'] - r['deposit']:,.2f}\n\n"
            f"Free cancellation up to {FREE_CANCEL_HOURS} hours before pickup. After that the deposit "
            f"is not refunded.")
        return app.send_email(g.user["email"], f"Reservation confirmed: {r['confirmation_no']}", body,
                              url_for("reservation_detail", conf=r["confirmation_no"], _external=True),
                              "View reservation")

    # ------------------------------------- UI-2.2 / UI-2.3 Reservation page --
    @app.route("/reserve/<int:vid>", methods=["GET", "POST"])
    @login_required
    def reserve(vid):
        db = get_db()
        vehicle = db.execute("SELECT * FROM vehicles WHERE id = ?", (vid,)).fetchone()
        if vehicle is None:
            abort(404)
        if vehicle["status"] != "available":
            flash("That vehicle is no longer available to book.", "error")
            return redirect(url_for("search"))

        form = {"pickup_date": request.args.get("start", ""), "return_date": request.args.get("end", ""),
                "pickup_time": "10:00", "return_time": "10:00", "card_name": g.user["full_name"],
                "card_expiry": "", "request_token": secrets.token_urlsafe(16)}

        def page(status=200):
            resp = make_response(render_template(
                "reserve.html", v=vehicle, form=form, booked=booked_ranges(db, vid),
                today=date.today().isoformat(), hours=[f"{h:02d}:00" for h in range(OPEN_HOUR, CLOSE_HOUR + 1)],
                tax_rate=TAX_RATE, deposit_rate=DEPOSIT_RATE, cancel_hours=FREE_CANCEL_HOURS,
                max_days=MAX_RENTAL_DAYS), status)
            # Never reuse a saved copy (e.g. after pressing Back): the booked dates must be current.
            resp.headers["Cache-Control"] = "no-store"
            return resp

        if request.method == "GET":
            return page()

        form = {k: request.form.get(k, "").strip() for k in
                ("pickup_date", "pickup_time", "return_date", "return_time", "card_name", "card_expiry")}
        form["request_token"] = request.form.get("request_token", "").strip()[:64] or secrets.token_urlsafe(16)
        errors = []
        pickup = ret = None
        try:
            pickup = datetime.strptime(f"{form['pickup_date']}T{form['pickup_time']}", FMT)
            ret = datetime.strptime(f"{form['return_date']}T{form['return_time']}", FMT)
        except ValueError:
            errors.append("Choose a pickup and return date and time.")
        if pickup and ret:
            if pickup <= now():
                errors.append("Pickup must be in the future.")
            if ret <= pickup:
                errors.append("Return must be after pickup.")
            elif ret - pickup > timedelta(days=MAX_RENTAL_DAYS):
                errors.append(f"Rentals can be at most {MAX_RENTAL_DAYS} days.")
            if not all(OPEN_HOUR <= t.hour <= CLOSE_HOUR and (t.hour < CLOSE_HOUR or t.minute == 0)
                       for t in (pickup, ret)):
                errors.append(f"Pickup and return must be between {OPEN_HOUR}:00 and {CLOSE_HOUR}:00.")
        digits, card_error = check_card(form["card_name"], request.form.get("card_number", ""),
                                        form["card_expiry"], request.form.get("card_cvc", "").strip())
        if card_error:
            errors.append(card_error)
        if not request.form.get("agree"):
            errors.append("Please accept the cancellation policy to continue.")
        if errors:
            for e in errors:
                flash(e, "error")
            return page(400)

        price = quote(vehicle["daily_rate"], pickup, ret)

        def taken():
            flash("Sorry, this vehicle has just been booked for those dates. Your card was not charged. "
                  "Here are the vehicles that are still free.", "error")
            return redirect(url_for("search", start=form["pickup_date"], end=form["return_date"]))

        # UI-2.1: the availability check, the deposit and the insert all happen inside one
        # write transaction. BEGIN IMMEDIATE takes the database write lock, so a second
        # customer booking the same car at the same moment waits here and then fails the check.
        db.commit()
        db.execute("BEGIN IMMEDIATE")
        try:
            # Same form submitted twice (double click, or a resend while the first request is
            # still sending its email): show the booking the first submit made. No new charge.
            done = db.execute("SELECT confirmation_no FROM reservations WHERE request_token = ? AND user_id = ?",
                              (form["request_token"], g.user["id"])).fetchone()
            if done:
                db.rollback()
                return redirect(url_for("reservation_detail", conf=done["confirmation_no"], new=1))
            if not is_free(db, vid, pickup, ret):
                mine = db.execute(
                    """SELECT confirmation_no FROM reservations WHERE vehicle_id = ? AND user_id = ?
                       AND status = 'confirmed' AND pickup_at < ? AND return_at > ?""",
                    (vid, g.user["id"], ret.strftime(FMT), pickup.strftime(FMT))).fetchone()
                db.rollback()
                if mine:
                    flash(f"You already have this vehicle reserved for those dates ({mine['confirmation_no']}). "
                          "You were not charged again.", "info")
                    return redirect(url_for("reservation_detail", conf=mine["confirmation_no"]))
                return taken()
            payment, pay_error = charge_deposit(digits, price["deposit"])
            if pay_error:
                db.rollback()
                flash(pay_error, "error")
                return page(402)
            conf = insert_reservation(db, g.user["id"], vehicle, pickup, ret, payment,
                                      request_token=form["request_token"])
            db.commit()
        except sqlite3.IntegrityError:        # database trigger caught an overlap
            db.rollback()
            return taken()
        except Exception:
            db.rollback()
            raise

        r = db.execute("SELECT * FROM reservations WHERE confirmation_no = ?", (conf,)).fetchone()
        if not email_confirmation(r):
            flash("Your booking is confirmed, but we couldn't send the confirmation email.", "info")
        return redirect(url_for("reservation_detail", conf=conf, new=1))

    # ------------------------------------------------- UI-2.4 Confirmation --
    @app.route("/reservations/<conf>")
    @login_required
    def reservation_detail(conf):
        r = own_reservation(conf)
        pickup = datetime.strptime(r["pickup_at"], FMT)
        return render_template("reservation.html", r=r, is_new=request.args.get("new") == "1",
                               can_cancel=r["status"] == "confirmed" and pickup > now(),
                               refundable=refund_due(pickup, now()), cancel_hours=FREE_CANCEL_HOURS)

    # ----------------------------------------------- UI-3.1 My reservations --
    @app.route("/reservations")
    @login_required
    def my_reservations():
        rows = get_db().execute(
            """SELECT r.*, v.image FROM reservations r LEFT JOIN vehicles v ON v.id = r.vehicle_id
               WHERE r.user_id = ? AND r.status = 'confirmed' AND r.return_at > ?
               ORDER BY r.pickup_at""", (g.user["id"], now_str())).fetchall()
        items = []
        for r in rows:
            pickup = datetime.strptime(r["pickup_at"], FMT)
            items.append({"r": r, "started": pickup <= now(), "refundable": refund_due(pickup, now())})
        return render_template("reservations.html", items=items, cancel_hours=FREE_CANCEL_HOURS)

    # ------------------------------------------ UI-3.1 / UI-3.2 Cancellation --
    @app.route("/reservations/<conf>/cancel", methods=["POST"])
    @login_required
    def cancel_reservation(conf):
        r = own_reservation(conf)
        if r["user_id"] != g.user["id"]:
            abort(403)
        pickup = datetime.strptime(r["pickup_at"], FMT)
        if r["status"] != "confirmed":
            flash("That reservation is already cancelled.", "info")
        elif pickup <= now():
            flash("This rental has already started, so it can't be cancelled online.", "error")
        else:
            refunded = refund_due(pickup, now())
            db = get_db()
            db.execute("""UPDATE reservations SET status = 'cancelled', cancelled_at = ?, deposit_status = ?
                          WHERE id = ? AND status = 'confirmed'""",
                       (now_str(), "refunded" if refunded else "kept", r["id"]))
            db.commit()
            outcome = (f"Your ${r['deposit']:,.2f} deposit will be refunded to your {r['card_brand']} "
                       f"ending {r['card_last4']}." if refunded else
                       f"Because this was cancelled less than {FREE_CANCEL_HOURS} hours before pickup, "
                       f"the ${r['deposit']:,.2f} deposit is not refunded.")
            app.send_email(g.user["email"], f"Reservation cancelled: {r['confirmation_no']}",
                           f"Hi {g.user['full_name'].split()[0]},\n\nYour reservation {r['confirmation_no']} for the "
                           f"{r['vehicle_name']} (pickup {app.jinja_env.filters['dt'](r['pickup_at'])}) has been "
                           f"cancelled.\n\n{outcome}")
            flash(f"Reservation {r['confirmation_no']} cancelled. {outcome}", "success")
        return redirect(url_for("my_reservations"))

    # ---------------------------------------------- UI-4.1 / UI-4.2 History --
    def history_rows():
        rows = get_db().execute(
            """SELECT * FROM reservations WHERE user_id = ?
               AND (status = 'cancelled' OR return_at <= ?) ORDER BY pickup_at DESC""",
            (g.user["id"], now_str())).fetchall()
        return [{"r": r, "paid": amount_paid(r),
                 "label": "Completed" if r["status"] == "confirmed" else "Cancelled"} for r in rows]

    @app.route("/history")
    @login_required
    def history():
        items = history_rows()
        dt = app.jinja_env.filters["dt_short"]
        lines = [f"{i['r']['vehicle_name']}, {dt(i['r']['pickup_at'])} to {dt(i['r']['return_at'])}, "
                 f"{i['r']['location']}: ${i['paid']:,.2f} ({i['label'].lower()})" for i in items]
        total = sum(i["paid"] for i in items)
        share_text = "My WebCarRental history\n" + "\n".join(lines) + f"\nTotal paid: ${total:,.2f}"
        return render_template("history.html", items=items, total=total, share_text=share_text,
                               completed=sum(1 for i in items if i["label"] == "Completed"))

    @app.route("/history.csv")
    @login_required
    def history_csv():
        out = io.StringIO()
        w = csv.writer(out)
        w.writerow(["Confirmation #", "Vehicle", "Registration #", "Category", "Location", "Pickup",
                    "Return", "Days", "Status", "Amount paid"])
        for i in history_rows():
            r = i["r"]
            w.writerow([r["confirmation_no"], r["vehicle_name"], r["registration_no"], r["category"],
                        r["location"], r["pickup_at"].replace("T", " "), r["return_at"].replace("T", " "),
                        r["days"], i["label"], f"{i['paid']:.2f}"])
        return Response(out.getvalue(), mimetype="text/csv", headers={
            "Content-Disposition": "attachment; filename=webcarrental-history.csv"})
