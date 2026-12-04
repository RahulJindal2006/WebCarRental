"""
WebCarRental - web-based car rental management system (CP317 Group 43)

Features:
  AC-1.1  Registration page (full name, email, mobile #, password) saved to DB
  AC-1.2  Email verification link that expires after 60 minutes; unverified users can't log in
  AC-2.1  Secure login / logout, passwords hashed with bcrypt before storage
  AC-2.2  Profile management: edit (Save button) + delete account after confirmation
  UI-5.1  Vehicle table (make, model, registration #, daily rate, location), manager-only access
  UI-5.2  Manager page to add / edit / remove vehicles (with photo upload), visible to customers immediately
  UI-1.1  Search page with filters for category, make, price and location
  UI-1.2  Only vehicles not booked for the selected dates are shown
  AC-1.3  Emails sent to real inboxes over SMTP (see mailer.py)
  UI-2/3/4  Reservations, cancellation and rental history (see bookings.py)
  REP-1/2/3 Manager reports: daily activity, utilization, revenue + export (see reports.py)

Run:  python app.py   ->  http://127.0.0.1:5000
"""
import json
import os
import random
import secrets
import sqlite3
from datetime import date, datetime, timedelta, timezone
from functools import wraps

import bcrypt

import bookings
import mailer
import reports
from flask import (Flask, abort, flash, g, redirect, render_template, request,
                   session, url_for)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CATEGORIES = ["Economy", "SUV", "Luxury", "Van", "Truck", "Sport"]
SEARCH_SORTS = {                       # value -> (label, ORDER BY)
    "": ("Lowest price", "v.daily_rate, v.id"),
    "price_desc": ("Highest price", "v.daily_rate DESC, v.id"),
    "name": ("Make and model", "v.make, v.model, v.id"),
}
TOKEN_LIFETIME = timedelta(minutes=60)
# Accepted vehicle photo types, checked by file signature (not just the extension)
IMAGE_SIGNATURES = {
    "jpg": (b"\xff\xd8\xff",),
    "png": (b"\x89PNG\r\n\x1a\n",),
    "webp": (b"RIFF",),
}
MAX_IMAGE_MB = 5
SCHEMA_VERSION = 3

mailer.load_env_file(os.path.join(BASE_DIR, ".env"))


def create_app(test_config=None):
    app = Flask(__name__)
    app.config.update(
        SECRET_KEY=os.environ.get("SECRET_KEY", secrets.token_hex(32)),
        DATABASE=os.path.join(BASE_DIR, "webcarrental.db"),
        UPLOAD_FOLDER=os.path.join(BASE_DIR, "static", "uploads"),
        MAX_CONTENT_LENGTH=MAX_IMAGE_MB * 1024 * 1024,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        BCRYPT_ROUNDS=12,
        **mailer.mail_config_from_env(),
    )
    if test_config:
        app.config.update(test_config)

    # ------------------------------------------------------------------ DB --
    def get_db():
        if "db" not in g:
            g.db = sqlite3.connect(app.config["DATABASE"], timeout=10)
            g.db.row_factory = sqlite3.Row
            g.db.execute("PRAGMA foreign_keys = ON")
        return g.db

    @app.teardown_appcontext
    def close_db(_exc):
        db = g.pop("db", None)
        if db is not None:
            db.close()

    def init_db(seed=True):
        db = get_db()
        with open(os.path.join(BASE_DIR, "schema.sql")) as f:
            db.executescript(f.read())
        if seed:
            seed_db(db, app.config["BCRYPT_ROUNDS"])
        db.commit()

    def send_email(to, subject, body, link_url=None, link_label=None):
        return mailer.send_email(app.config, get_db(), to, subject, body, link_url, link_label)

    app.get_db = get_db
    app.init_db = init_db
    app.send_email = send_email

    @app.cli.command("init-db")
    def init_db_command():
        init_db()
        print("Database initialised with demo data.")

    # ------------------------------------------------------------- helpers --
    def now_utc():
        return datetime.now(timezone.utc)

    def hash_password(pw):
        return bcrypt.hashpw(pw.encode(), bcrypt.gensalt(app.config["BCRYPT_ROUNDS"])).decode()

    def check_password(pw, hashed):
        return bcrypt.checkpw(pw.encode(), hashed.encode())

    def current_user():
        uid = session.get("user_id")
        if uid is None:
            return None
        return get_db().execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()

    @app.before_request
    def load_user_and_csrf():
        g.user = current_user()
        if "csrf" not in session:
            session["csrf"] = secrets.token_hex(16)
        if request.method == "POST":
            if request.form.get("csrf_token") != session["csrf"]:
                abort(400, "Invalid form token. Please reload the page and try again.")

    @app.template_filter("vehicle_img")
    def vehicle_img(v):
        """URL of a vehicle's photo, or a neutral illustration for its category."""
        path = v["image"] or f"vehicles/default-{v['category'].lower()}.svg"
        return url_for("static", filename=path)

    @app.context_processor
    def inject_globals():
        return {"user": g.get("user"), "csrf_token": session.get("csrf"),
                "categories": CATEGORIES, "demo_mail": not app.config["SMTP_HOST"],
                "policy": {"cancel_hours": bookings.FREE_CANCEL_HOURS,
                           "deposit_pct": round(bookings.DEPOSIT_RATE * 100)}}

    @app.template_filter("dt")
    def format_dt(value):
        """'2026-11-14T10:00' -> 'Sat, Nov 14, 2026 at 10:00 AM'"""
        d = datetime.strptime(value, bookings.FMT)
        return f"{d:%a, %b} {d.day}, {d.year} at {d.hour % 12 or 12}:{d:%M %p}"

    @app.template_filter("dt_short")
    def format_dt_short(value):
        d = datetime.strptime(value[:10], "%Y-%m-%d")
        return f"{d:%b} {d.day}, {d.year}"

    @app.template_filter("clock")
    def format_clock(value):
        """'14:05' -> '2:05 PM'"""
        h, m = int(value[:2]), value[3:5]
        return f"{h % 12 or 12}:{m} {'AM' if h < 12 else 'PM'}"

    @app.template_filter("money")
    def format_money(value):
        return f"${value:,.2f}"

    def login_required(view):
        @wraps(view)
        def wrapped(*a, **kw):
            if g.user is None:
                flash("Please log in first.", "error")
                return redirect(url_for("login", next=request.full_path.rstrip("?")))
            return view(*a, **kw)
        return wrapped

    def manager_required(view):
        """UI-5.1: role check is done on the server, not just hidden in the UI."""
        @wraps(view)
        @login_required
        def wrapped(*a, **kw):
            if g.user["role"] != "manager":
                abort(403)
            return view(*a, **kw)
        return wrapped

    def issue_verification(user):
        """AC-1.2 / AC-1.3: create a single-use token that expires in 60 minutes and
        email the link. Returns True when the email was sent."""
        db = get_db()
        db.execute("DELETE FROM email_tokens WHERE user_id = ?", (user["id"],))
        token = secrets.token_urlsafe(32)
        expires = (now_utc() + TOKEN_LIFETIME).isoformat()
        db.execute("INSERT INTO email_tokens (token, user_id, expires_at) VALUES (?, ?, ?)",
                   (token, user["id"], expires))
        db.commit()
        return send_email(
            user["email"], "Verify your WebCarRental email",
            f"Hi {user['full_name'].split()[0]},\n\nThanks for signing up. Please confirm your email address "
            f"to activate your account. This link expires in 60 minutes.\n\n"
            f"If you didn't create an account, you can ignore this message.",
            url_for("verify_email", token=token, _external=True), "Verify my email")

    def check_email_page(user):
        sent = issue_verification(user)
        if not sent:
            flash("We couldn't send the verification email right now. Please try again in a few minutes.",
                  "error")
        return render_template("check_email.html", email=user["email"], sent=sent)

    # ---------------------------------------------------- validation utils --
    def validate_profile(full_name, email, mobile):
        errors = []
        if len(full_name.strip()) < 2:
            errors.append("Full name is required.")
        if "@" not in email or "." not in email.split("@")[-1]:
            errors.append("Enter a valid email address.")
        digits = "".join(c for c in mobile if c.isdigit())
        if not 10 <= len(digits) <= 15:
            errors.append("Mobile number must contain 10-15 digits.")
        return errors

    def validate_password(pw, confirm):
        errors = []
        if len(pw) < 8 or not any(c.isdigit() for c in pw) or not any(c.isalpha() for c in pw):
            errors.append("Password must be at least 8 characters and include a letter and a number.")
        if pw != confirm:
            errors.append("Passwords do not match.")
        return errors

    # ============================================================== ROUTES ==
    @app.route("/")
    def index():
        return redirect(url_for("search"))

    # ---------------------------------------------------- AC-1.1 Register --
    @app.route("/register", methods=["GET", "POST"])
    def register():
        form = {"full_name": "", "email": "", "mobile": ""}
        if request.method == "POST":
            form = {k: request.form.get(k, "").strip() for k in form}
            pw = request.form.get("password", "")
            errors = validate_profile(**form) + validate_password(pw, request.form.get("confirm", ""))
            db = get_db()
            if not errors and db.execute("SELECT 1 FROM users WHERE email = ?",
                                         (form["email"],)).fetchone():
                errors.append("An account with that email already exists.")
            if errors:
                for e in errors:
                    flash(e, "error")
                return render_template("register.html", form=form), 400
            cur = db.execute(
                "INSERT INTO users (full_name, email, mobile, password_hash) VALUES (?, ?, ?, ?)",
                (form["full_name"], form["email"].lower(), form["mobile"], hash_password(pw)))
            db.commit()
            user = db.execute("SELECT * FROM users WHERE id = ?", (cur.lastrowid,)).fetchone()
            return check_email_page(user)
        return render_template("register.html", form=form)

    # ---------------------------------------------- AC-1.2 Verify e-mail --
    @app.route("/verify/<token>")
    def verify_email(token):
        db = get_db()
        row = db.execute("SELECT * FROM email_tokens WHERE token = ?", (token,)).fetchone()
        if row is None:
            flash("That verification link is invalid or has already been used.", "error")
            return redirect(url_for("login"))
        if datetime.fromisoformat(row["expires_at"]) < now_utc():
            db.execute("DELETE FROM email_tokens WHERE token = ?", (token,))
            db.commit()
            flash("That verification link has expired (links last 60 minutes). "
                  "Log in to get a new one.", "error")
            return redirect(url_for("login"))
        db.execute("UPDATE users SET is_verified = 1 WHERE id = ?", (row["user_id"],))
        db.execute("DELETE FROM email_tokens WHERE token = ?", (token,))
        db.commit()
        flash("Email verified! You can now log in.", "success")
        return redirect(url_for("login"))

    @app.route("/resend-verification", methods=["POST"])
    def resend_verification():
        email = request.form.get("email", "").strip()
        user = get_db().execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
        if user and not user["is_verified"]:
            return check_email_page(user)
        flash("If that account exists and is unverified, a new link has been sent.", "info")
        return redirect(url_for("login"))

    # ------------------------------------------ AC-2.1 Login / Logout --
    @app.route("/login", methods=["GET", "POST"])
    def login():
        if request.method == "POST":
            email = request.form.get("email", "").strip()
            pw = request.form.get("password", "")
            user = get_db().execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
            if user is None or not check_password(pw, user["password_hash"]):
                flash("Incorrect email or password.", "error")
                return render_template("login.html", email=email), 401
            if not user["is_verified"]:
                flash("Please verify your email before logging in.", "error")
                return render_template("login.html", email=email, unverified=True), 403
            session.clear()
            session["user_id"] = user["id"]
            session["csrf"] = secrets.token_hex(16)
            flash(f"Welcome back, {user['full_name'].split()[0]}!", "success")
            nxt = request.args.get("next", "")
            if nxt.startswith("/") and not nxt.startswith("//"):
                return redirect(nxt)
            return redirect(url_for("fleet" if user["role"] == "manager" else "search"))
        return render_template("login.html", email="")

    @app.route("/logout", methods=["POST"])
    def logout():
        session.clear()
        flash("You have been logged out.", "info")
        return redirect(url_for("login"))

    # ------------------------------------------- AC-2.2 Profile management --
    @app.route("/profile", methods=["GET", "POST"])
    @login_required
    def profile():
        db = get_db()
        if request.method == "POST":
            form = {k: request.form.get(k, "").strip() for k in ("full_name", "email", "mobile")}
            errors = validate_profile(**form)
            clash = db.execute("SELECT 1 FROM users WHERE email = ? AND id != ?",
                               (form["email"], g.user["id"])).fetchone()
            if clash:
                errors.append("That email is already used by another account.")
            new_pw = request.form.get("new_password", "")
            if new_pw:
                if not check_password(request.form.get("current_password", ""),
                                      g.user["password_hash"]):
                    errors.append("Current password is incorrect.")
                errors += validate_password(new_pw, request.form.get("confirm", ""))
            if errors:
                for e in errors:
                    flash(e, "error")
                return render_template("profile.html", form=form), 400
            db.execute("UPDATE users SET full_name = ?, email = ?, mobile = ? WHERE id = ?",
                       (form["full_name"], form["email"].lower(), form["mobile"], g.user["id"]))
            if new_pw:
                db.execute("UPDATE users SET password_hash = ? WHERE id = ?",
                           (hash_password(new_pw), g.user["id"]))
            db.commit()
            flash("Profile saved.", "success")
            return redirect(url_for("profile"))
        return render_template("profile.html", form=dict(g.user))

    @app.route("/profile/delete", methods=["GET", "POST"])
    @login_required
    def delete_account():
        if request.method == "POST":
            if request.form.get("confirm_text", "").strip().upper() != "DELETE":
                flash('Type DELETE in the box to confirm.', "error")
                return render_template("delete_account.html"), 400
            if not check_password(request.form.get("password", ""), g.user["password_hash"]):
                flash("Password is incorrect.", "error")
                return render_template("delete_account.html"), 400
            db = get_db()
            upcoming = db.execute(
                """SELECT COUNT(*) FROM reservations WHERE user_id = ? AND status = 'confirmed'
                   AND return_at > ?""", (g.user["id"], datetime.now().strftime(bookings.FMT))).fetchone()[0]
            if upcoming:
                flash("You have upcoming reservations. Please cancel them before deleting your account.",
                      "error")
                return redirect(url_for("my_reservations"))
            # Personal data removed; reservation rows are kept anonymised (user_id -> NULL)
            db.execute("DELETE FROM users WHERE id = ?", (g.user["id"],))
            db.commit()
            session.clear()
            flash("Your account and personal data have been permanently deleted.", "info")
            return redirect(url_for("login"))
        return render_template("delete_account.html")

    # ------------------------------------- UI-1.1 / UI-1.2 Search + filter --
    @app.route("/search")
    def search():
        a = request.args
        f = {
            "start": a.get("start", ""), "end": a.get("end", ""),
            "location": a.get("location", ""), "make": a.get("make", ""),
            "category": a.getlist("category"),
            "min_price": a.get("min_price", ""), "max_price": a.get("max_price", ""),
            "sort": a.get("sort", "") if a.get("sort") in SEARCH_SORTS else "",
        }
        db = get_db()
        sql = ["SELECT * FROM vehicles v WHERE v.status = 'available'"]
        params = []
        if f["category"]:
            cats = [c for c in f["category"] if c in CATEGORIES]
            if cats:
                sql.append(f"AND v.category IN ({','.join('?' * len(cats))})")
                params += cats
        if f["make"]:
            sql.append("AND v.make = ?")
            params.append(f["make"])
        if f["location"]:
            sql.append("AND v.location = ?")
            params.append(f["location"])
        for key, op in (("min_price", ">="), ("max_price", "<=")):
            try:
                if f[key]:
                    params.append(float(f[key]))
                    sql.append(f"AND v.daily_rate {op} ?")
            except ValueError:
                flash("Price filters must be numbers.", "error")

        days = None
        if f["start"] or f["end"]:
            try:
                s = date.fromisoformat(f["start"])
                e = date.fromisoformat(f["end"])
                if e < s:
                    raise ValueError("end before start")
                if s < date.today():
                    raise ValueError("start in past")
                days = (e - s).days or 1
                # UI-1.2: exclude any vehicle with an overlapping confirmed reservation
                sql.append("""AND NOT EXISTS (
                    SELECT 1 FROM reservations r
                    WHERE r.vehicle_id = v.id AND r.status = 'confirmed'
                      AND r.pickup_at <= ? AND r.return_at >= ?)""")
                params += [f["end"] + "T23:59", f["start"] + "T00:00"]
            except ValueError:
                flash("Choose a valid pickup and return date (return on or after pickup, "
                      "pickup not in the past).", "error")
        sql.append("ORDER BY " + SEARCH_SORTS[f["sort"]][1])
        vehicles = db.execute(" ".join(sql), params).fetchall()

        # Category strip above the results: cheapest daily rate and a photo for each type
        strip = []
        for c in CATEGORIES:
            row = db.execute("""SELECT * FROM vehicles WHERE status = 'available' AND category = ?
                                ORDER BY daily_rate, id LIMIT 1""", (c,)).fetchone()
            if row:
                strip.append({"category": c, "from": row["daily_rate"], "vehicle": row})

        makes = [r[0] for r in db.execute(
            "SELECT DISTINCT make FROM vehicles WHERE status='available' ORDER BY make")]
        locations = [r[0] for r in db.execute(
            "SELECT DISTINCT location FROM vehicles WHERE status='available' ORDER BY location")]
        return render_template("search.html", vehicles=vehicles, f=f, makes=makes,
                               locations=locations, days=days, today=date.today().isoformat(),
                               strip=strip, sorts=SEARCH_SORTS)

    # --------------------------------------- UI-5.1 / UI-5.2 Fleet (manager) --
    def save_vehicle_image(file):
        """Validate an uploaded photo and store it under a random name.
        Returns (relative_path, error)."""
        if not file or not file.filename:
            return None, None
        ext = file.filename.rsplit(".", 1)[-1].lower() if "." in file.filename else ""
        ext = "jpg" if ext == "jpeg" else ext
        if ext not in IMAGE_SIGNATURES:
            return None, "Photo must be a JPG, PNG or WebP image."
        head = file.stream.read(12)
        file.stream.seek(0)
        if not any(head.startswith(sig) for sig in IMAGE_SIGNATURES[ext]) or \
                (ext == "webp" and head[8:12] != b"WEBP"):
            return None, "That file doesn't look like a valid image."
        os.makedirs(app.config["UPLOAD_FOLDER"], exist_ok=True)
        name = f"{secrets.token_hex(12)}.{ext}"
        file.save(os.path.join(app.config["UPLOAD_FOLDER"], name))
        return f"uploads/{name}", None

    def delete_vehicle_image(path):
        """Remove an uploaded photo from disk (built-in illustrations are left alone)."""
        if path and path.startswith("uploads/"):
            full = os.path.join(app.config["UPLOAD_FOLDER"], os.path.basename(path))
            if os.path.exists(full):
                os.remove(full)

    def read_vehicle_form():
        v = {k: request.form.get(k, "").strip() for k in
             ("make", "model", "registration_no", "category", "daily_rate", "location", "status")}
        errors = []
        for k in ("make", "model", "registration_no", "location"):
            if not v[k]:
                errors.append(f"{k.replace('_no', ' #').replace('_', ' ').capitalize()} is required.")
        if v["category"] not in CATEGORIES:
            errors.append("Choose a valid category.")
        try:
            v["daily_rate"] = round(float(v["daily_rate"]), 2)
            if v["daily_rate"] <= 0:
                raise ValueError
        except ValueError:
            errors.append("Daily rate must be a positive number.")
        if v["status"] not in ("available", "unavailable"):
            v["status"] = "available"
        v["registration_no"] = v["registration_no"].upper()
        return v, errors

    @app.route("/manager/fleet")
    @manager_required
    def fleet():
        vehicles = get_db().execute("""
            SELECT v.*, (SELECT COUNT(*) FROM reservations r WHERE r.vehicle_id = v.id
                         AND r.status='confirmed' AND r.return_at >= ?) AS future_bookings
            FROM vehicles v ORDER BY v.make, v.model""",
            (datetime.now().strftime(bookings.FMT),)).fetchall()
        return render_template("fleet.html", vehicles=vehicles)

    @app.route("/manager/fleet/<int:vid>")
    @manager_required
    def vehicle_bookings(vid):
        """Manager view of one vehicle: when it is booked and by which customer."""
        db = get_db()
        vehicle = db.execute("SELECT * FROM vehicles WHERE id = ?", (vid,)).fetchone()
        if vehicle is None:
            abort(404)
        rows = db.execute("""
            SELECT r.*, u.full_name AS customer_name, u.email AS customer_email, u.mobile AS customer_mobile
            FROM reservations r LEFT JOIN users u ON u.id = r.user_id
            WHERE r.vehicle_id = ? ORDER BY r.pickup_at""", (vid,)).fetchall()
        now = datetime.now().strftime(bookings.FMT)
        upcoming = [r for r in rows if r["status"] == "confirmed" and r["return_at"] > now]
        past = [r for r in reversed(rows) if r not in upcoming]
        return render_template("vehicle_bookings.html", v=vehicle, upcoming=upcoming, past=past, now=now)

    @app.route("/manager/fleet/new", methods=["GET", "POST"])
    @manager_required
    def vehicle_new():
        v = {"status": "available"}
        if request.method == "POST":
            v, errors = read_vehicle_form()
            image = None
            if not errors:
                image, img_error = save_vehicle_image(request.files.get("image"))
                if img_error:
                    errors.append(img_error)
            if not errors:
                try:
                    db = get_db()
                    db.execute("""INSERT INTO vehicles
                        (make, model, registration_no, category, daily_rate, location, status, image)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                        (v["make"], v["model"], v["registration_no"], v["category"],
                         v["daily_rate"], v["location"], v["status"], image))
                    db.commit()
                    flash(f"{v['make']} {v['model']} added to the fleet.", "success")
                    return redirect(url_for("fleet"))
                except sqlite3.IntegrityError:
                    delete_vehicle_image(image)
                    errors.append("A vehicle with that registration # already exists.")
            v["image"] = None
            for e in errors:
                flash(e, "error")
            return render_template("vehicle_form.html", v=v, mode="Add"), 400
        return render_template("vehicle_form.html", v=v, mode="Add")

    @app.route("/manager/fleet/<int:vid>/edit", methods=["GET", "POST"])
    @manager_required
    def vehicle_edit(vid):
        db = get_db()
        existing = db.execute("SELECT * FROM vehicles WHERE id = ?", (vid,)).fetchone()
        if existing is None:
            abort(404)
        if request.method == "POST":
            v, errors = read_vehicle_form()
            new_image = None
            if not errors:
                new_image, img_error = save_vehicle_image(request.files.get("image"))
                if img_error:
                    errors.append(img_error)
            if not errors:
                image = existing["image"]
                if new_image:
                    image = new_image
                elif request.form.get("remove_image"):
                    image = None
                try:
                    db.execute("""UPDATE vehicles SET make=?, model=?, registration_no=?,
                        category=?, daily_rate=?, location=?, status=?, image=? WHERE id=?""",
                        (v["make"], v["model"], v["registration_no"], v["category"],
                         v["daily_rate"], v["location"], v["status"], image, vid))
                    db.commit()
                    if image != existing["image"]:
                        delete_vehicle_image(existing["image"])
                    flash("Vehicle updated.", "success")
                    return redirect(url_for("fleet"))
                except sqlite3.IntegrityError:
                    delete_vehicle_image(new_image)
                    errors.append("A vehicle with that registration # already exists.")
            v["image"] = existing["image"]
            for e in errors:
                flash(e, "error")
            v["id"] = vid
            return render_template("vehicle_form.html", v=v, mode="Edit"), 400
        return render_template("vehicle_form.html", v=dict(existing), mode="Edit")

    @app.route("/manager/fleet/<int:vid>/delete", methods=["POST"])
    @manager_required
    def vehicle_delete(vid):
        db = get_db()
        veh = db.execute("SELECT * FROM vehicles WHERE id = ?", (vid,)).fetchone()
        if veh is None:
            abort(404)
        future = db.execute("""SELECT COUNT(*) FROM reservations WHERE vehicle_id = ?
                               AND status='confirmed' AND return_at >= ?""",
                            (vid, datetime.now().strftime(bookings.FMT))).fetchone()[0]
        if future:
            # From Milestone 02 UI-5: can't delete a car with future bookings
            db.execute("UPDATE vehicles SET status='unavailable' WHERE id = ?", (vid,))
            db.commit()
            flash(f"{veh['make']} {veh['model']} has {future} upcoming booking(s), so it was "
                  "marked unavailable instead of deleted.", "info")
        else:
            # Past reservations keep their own copy of the vehicle details (vehicle_id -> NULL)
            db.execute("DELETE FROM vehicles WHERE id = ?", (vid,))
            db.commit()
            delete_vehicle_image(veh["image"])
            flash(f"{veh['make']} {veh['model']} removed from the fleet.", "success")
        return redirect(url_for("fleet"))

    # ------------------------------------------------ AC-1.3 Demo inbox --
    @app.route("/demo/inbox")
    def demo_inbox():
        """Only exists while no mail server is configured."""
        if app.config["SMTP_HOST"]:
            abort(404)
        emails = get_db().execute("SELECT * FROM outbox ORDER BY id DESC LIMIT 50").fetchall()
        return render_template("inbox.html", emails=emails)

    @app.route("/credits")
    def credits():
        """Photographers and licences of the vehicle photos (Wikimedia Commons)."""
        with open(os.path.join(BASE_DIR, "static", "vehicles", "credits.json"), encoding="utf-8") as f:
            return render_template("credits.html", photos=json.load(f))

    bookings.init_bookings(app, login_required)
    reports.init_reports(app, manager_required, CATEGORIES)

    @app.errorhandler(403)
    def forbidden(_e):
        return render_template("error.html", code=403,
                               message="You don't have access to this page."), 403

    @app.errorhandler(404)
    def not_found(_e):
        return render_template("error.html", code=404, message="Page not found."), 404

    @app.errorhandler(413)
    def too_large(_e):
        flash(f"Photo is too large. The maximum size is {MAX_IMAGE_MB} MB.", "error")
        return redirect(request.referrer or url_for("fleet"))

    @app.errorhandler(400)
    def bad_request(e):
        return render_template("error.html", code=400, message=e.description), 400

    return app


# ------------------------------------------------------------------ seed --
def seed_db(db, rounds=12):
    hpw = lambda p: bcrypt.hashpw(p.encode(), bcrypt.gensalt(rounds)).decode()
    db.execute("""INSERT INTO users (full_name, email, mobile, password_hash, role, is_verified)
                  VALUES (?, ?, ?, ?, 'manager', 1)""",
               ("Morgan Manager", "manager@webcarrental.ca", "519-555-0100", hpw("Manager123")))
    db.execute("""INSERT INTO users (full_name, email, mobile, password_hash, role, is_verified)
                  VALUES (?, ?, ?, ?, 'customer', 1)""",
               ("Casey Customer", "customer@webcarrental.ca", "519-555-0199", hpw("Customer123")))
    db.execute("""INSERT INTO users (full_name, email, mobile, password_hash, role, is_verified)
                  VALUES (?, ?, ?, ?, 'customer', 1)""",
               ("Jordan Lee", "jordan@webcarrental.ca", "519-555-0177", hpw("Jordan123")))
    vehicles = [
        ("Toyota", "Corolla", "CAR-1001", "Economy", 52, "Waterloo"),
        ("Honda", "Civic", "CAR-1002", "Economy", 55, "Kitchener"),
        ("Hyundai", "Elantra", "CAR-1003", "Economy", 48, "Toronto"),
        ("Honda", "CR-V", "CAR-2001", "SUV", 78, "Waterloo"),
        ("Toyota", "RAV4", "CAR-2002", "SUV", 82, "Toronto"),
        ("Ford", "Transit", "CAR-3001", "Van", 96, "Waterloo"),
        ("Chrysler", "Pacifica", "CAR-3002", "Van", 89, "Kitchener"),
        ("BMW", "5 Series", "CAR-4001", "Luxury", 165, "Toronto"),
        ("Mercedes-Benz", "E-Class", "CAR-4002", "Luxury", 172, "Waterloo"),
        ("Ford", "F-150", "CAR-5001", "Truck", 110, "Kitchener"),
        ("Chevrolet", "Silverado", "CAR-5002", "Truck", 105, "Toronto"),
        ("Ford", "Mustang", "CAR-6001", "Sport", 140, "Waterloo"),
    ]
    db.executemany("""INSERT INTO vehicles (make, model, registration_no, category, daily_rate, location, image)
                      VALUES (?, ?, ?, ?, ?, ?, ?)""",
                   [v + (f"vehicles/{v[2].lower()}.jpg",) for v in vehicles])
    # Demo bookings (pickup and return at 10:00). n = days from today.
    start = datetime.combine(date.today(), datetime.min.time()).replace(hour=10)
    at = lambda n: start + timedelta(days=n)
    car = lambda vid: db.execute("SELECT * FROM vehicles WHERE id = ?", (vid,)).fetchone()
    book = lambda uid, vid, a, b, **kw: bookings.insert_reservation(db, uid, car(vid), at(a), at(b), **kw)
    CASEY, JORDAN = 2, 3
    # Upcoming
    book(CASEY, 1, 1, 2)            # Corolla, inside the 48-hour window (deposit kept if cancelled)
    book(CASEY, 4, 3, 6)            # CR-V, free cancellation
    book(JORDAN, 6, 3, 6)           # Transit
    book(JORDAN, 12, 10, 12)        # Mustang
    # Casey's rental history (booked a week before each pickup)
    hist = lambda vid, a, b, **kw: book(CASEY, vid, a, b, created_at=at(a - 7), **kw)
    hist(12, -20, -17)
    hist(5, -62, -57)
    hist(2, -125, -123)
    hist(8, -40, -38, status="cancelled", deposit_status="kept", cancelled_at=at(-41).strftime(bookings.FMT))
    hist(7, -90, -88, status="cancelled", deposit_status="refunded", cancelled_at=at(-96).strftime(bookings.FMT))
    seed_report_history(db, car, hpw("Demo-only-account-1"))


def seed_report_history(db, car, shared_hash):
    """A year of bookings by other demo customers, so the manager reports have data.
    Generated with a fixed seed, so the demo looks the same every time it is reset."""
    rng = random.Random(317)
    names = ["Priya Shah", "Marcus Chen", "Elena Rossi", "Noah Tremblay", "Aisha Khan", "Liam O'Brien"]
    ids = []
    for i, name in enumerate(names):
        first = name.split()[0].lower()
        cur = db.execute("""INSERT INTO users (full_name, email, mobile, password_hash, role, is_verified)
                            VALUES (?, ?, ?, ?, 'customer', 1)""",
                         (name, f"{first}@example.com", f"519-555-{110 + i:04d}", shared_hash))
        ids.append(cur.lastrowid)
    customers = ids + [3]                                     # plus Jordan
    day0 = datetime.combine(date.today(), datetime.min.time())
    at = lambda days, hour, minute=0: day0 + timedelta(days=days, hours=hour, minutes=minute)

    def book(vid, pickup, ret, created, uid=None, **kw):
        try:
            bookings.insert_reservation(db, uid or rng.choice(customers), car(vid), pickup, ret,
                                        created_at=created, **kw)
        except sqlite3.IntegrityError:
            pass                                              # overlaps an earlier booking: skip it

    # Today's activity for the daily summary (REP-1)
    book(2, at(0, 14), at(2, 14), at(-6, 18, 22))             # pickups today
    book(8, at(0, 11), at(3, 11), at(-12, 9, 40))
    book(11, at(0, 16), at(4, 16), at(-3, 20, 5))
    book(7, at(0, 9), at(5, 9), at(-9, 13, 31))
    book(9, at(-4, 10), at(0, 15), at(-15, 11, 2))            # returns today
    book(3, at(-2, 12), at(0, 12), at(-5, 16, 47))
    book(10, at(-6, 9), at(0, 17), at(-20, 10, 15))
    book(3, at(8, 10), at(10, 10), at(0, 9, 12))              # booked today
    book(4, at(14, 13), at(16, 13), at(0, 11, 38))

    # A year of past rentals. Lower gap = more popular; summer and December are busier.
    gaps = {"Economy": 2.5, "SUV": 3, "Sport": 5, "Luxury": 6, "Van": 8, "Truck": 9}
    season = {1: .7, 2: .7, 3: .85, 4: .95, 5: 1.1, 6: 1.35, 7: 1.5, 8: 1.45, 9: 1.0, 10: .9, 11: .8, 12: 1.2}
    for v in db.execute("SELECT * FROM vehicles ORDER BY id").fetchall():
        end = day0 - timedelta(days=1)
        while end > day0 - timedelta(days=365):
            length = rng.choice([1, 2, 2, 3, 3, 4, 5, 7])
            hour = rng.choice([9, 10, 10, 11, 13, 15])
            pickup = (end - timedelta(days=length)).replace(hour=hour)
            ret = pickup + timedelta(days=length)
            created = pickup - timedelta(days=rng.randint(1, 21), hours=rng.randint(0, 9))
            roll = rng.random()
            if roll < .05:                                    # late cancellation: deposit kept
                book(v["id"], pickup, ret, created, status="cancelled", deposit_status="kept",
                     cancelled_at=(pickup - timedelta(hours=rng.randint(4, 40))).strftime(bookings.FMT))
            elif roll < .10:                                  # early cancellation: refunded
                book(v["id"], pickup, ret, created, status="cancelled", deposit_status="refunded",
                     cancelled_at=(pickup - timedelta(days=rng.randint(3, 9))).strftime(bookings.FMT))
            else:
                book(v["id"], pickup, ret, created)
            gap = rng.expovariate(1 / (gaps[v["category"]] / season[pickup.month]))
            end = pickup - timedelta(days=1 + int(gap))


def ensure_db(app):
    """Create the database on first run, or rebuild it if it comes from an older version."""
    path = app.config["DATABASE"]
    current = None
    if os.path.exists(path):
        conn = sqlite3.connect(path)
        current = conn.execute("PRAGMA user_version").fetchone()[0]
        if current == 2:
            # v2 -> v3: add the double-submit token without losing accounts or bookings
            conn.executescript("""
                ALTER TABLE reservations ADD COLUMN request_token TEXT;
                CREATE UNIQUE INDEX IF NOT EXISTS idx_res_request_token ON reservations(request_token);
                PRAGMA user_version = 3;""")
            current = 3
            print("Database upgraded to version 3 (existing data kept).")
        # The demo vehicles used to have drawings (.svg); they now have real photos (.jpg)
        if current == SCHEMA_VERSION:   # an empty or unknown file is rebuilt below instead
            conn.execute("UPDATE vehicles SET image = replace(image, '.svg', '.jpg') "
                         "WHERE image LIKE 'vehicles/car-%.svg'")
            conn.commit()
        conn.close()
    if current != SCHEMA_VERSION:
        with app.app_context():
            app.init_db()
        print("Created webcarrental.db with demo data." if current is None else
              "Database was from an older version, so it was rebuilt with fresh demo data.")


app = create_app()

if __name__ == "__main__":
    ensure_db(app)
    print("Email: " + (f"sending through {app.config['SMTP_HOST']}" if app.config["SMTP_HOST"]
                       else "demo mode (no SMTP settings found, see .env.example)"))
    app.run(debug=False)
