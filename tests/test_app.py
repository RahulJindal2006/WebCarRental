"""Automated acceptance tests for each backlog task.  Run:  python -m pytest -v"""
import os
import re
import sys
from datetime import date, datetime, timedelta, timezone

import io
import sqlite3
import threading

import bcrypt
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app import create_app  # noqa: E402


@pytest.fixture
def app(tmp_path):
    app = create_app({"TESTING": True, "DATABASE": str(tmp_path / "test.db"),
                      "UPLOAD_FOLDER": str(tmp_path / "uploads"),
                      "BCRYPT_ROUNDS": 4, "SMTP_HOST": ""})   # fast hashing, demo mail
    with app.app_context():
        app.init_db()
    return app


@pytest.fixture
def client(app):
    return app.test_client()


def csrf(client, path="/login"):
    html = client.get(path).get_data(as_text=True)
    return re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)


def register(client, email="new@test.ca", pw="Password1", confirm=None):
    return client.post("/register", data={
        "csrf_token": csrf(client, "/register"), "full_name": "Test User", "email": email,
        "mobile": "519-555-1234", "password": pw, "confirm": confirm or pw})


def login(client, email, pw):
    return client.post("/login", data={"csrf_token": csrf(client), "email": email, "password": pw})


def verify_link(client):
    """The newest verification link, read from the demo inbox."""
    html = client.get("/demo/inbox").get_data(as_text=True)
    return re.search(r'href="http://localhost(/verify/[^"]+)"', html).group(1)


def cars(client, query=""):
    """Names on the vehicle cards of the customer search page (ignores flash messages)."""
    html = client.get("/search" + query).get_data(as_text=True)
    return re.findall(r"<h3>([^<]+)</h3>", html)


def db(app, sql, params=()):
    with app.app_context():
        conn = app.get_db()
        rows = conn.execute(sql, params).fetchall()
        conn.commit()
        return rows


# ---------------- AC-1.1 Registration page ----------------
def test_ac11_registration_saves_account(app, client):
    r = register(client)
    assert r.status_code == 200 and "Check your email" in r.get_data(as_text=True)
    row = db(app, "SELECT full_name, email, mobile FROM users WHERE email='new@test.ca'")[0]
    assert tuple(row) == ("Test User", "new@test.ca", "519-555-1234")


def test_ac11_rejects_duplicate_email_and_bad_input(client):
    register(client)
    assert register(client).status_code == 400                       # duplicate
    assert register(client, "x@test.ca", "short").status_code == 400  # weak password
    assert register(client, "y@test.ca", "Password1", "Mismatch1").status_code == 400


# ---------------- AC-1.2 Email verification ----------------
def test_ac12_unverified_user_cannot_log_in(client):
    register(client)
    r = login(client, "new@test.ca", "Password1")
    assert r.status_code == 403 and "verify your email" in r.get_data(as_text=True)


def test_ac12_link_verifies_then_login_works(client):
    register(client)
    client.get(verify_link(client))
    assert login(client, "new@test.ca", "Password1").status_code == 302


def test_ac12_link_expires_after_60_minutes(app, client):
    register(client)
    link = verify_link(client)
    expired = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    db(app, "UPDATE email_tokens SET expires_at = ?", (expired,))
    r = client.get(link, follow_redirects=True)
    assert "expired" in r.get_data(as_text=True)
    assert login(client, "new@test.ca", "Password1").status_code == 403


def test_ac12_token_lifetime_is_60_minutes(app, client):
    register(client)
    exp = datetime.fromisoformat(db(app, "SELECT expires_at FROM email_tokens")[0][0])
    mins = (exp - datetime.now(timezone.utc)).total_seconds() / 60
    assert 59 < mins <= 60


# ---------------- AC-2.1 Secure login / logout ----------------
def test_ac21_password_is_hashed_with_bcrypt(app, client):
    register(client)
    h = db(app, "SELECT password_hash FROM users WHERE email='new@test.ca'")[0][0]
    assert h != "Password1" and h.startswith("$2b$")
    assert bcrypt.checkpw(b"Password1", h.encode())


def test_ac21_wrong_password_rejected_and_logout_works(client):
    assert login(client, "customer@webcarrental.ca", "nope").status_code == 401
    assert login(client, "customer@webcarrental.ca", "Customer123").status_code == 302
    assert client.get("/profile").status_code == 200
    client.post("/logout", data={"csrf_token": csrf(client, "/profile")})
    assert client.get("/profile").status_code == 302  # back to login


# ---------------- AC-2.2 Profile management ----------------
def test_ac22_edit_profile_saves(app, client):
    login(client, "customer@webcarrental.ca", "Customer123")
    client.post("/profile", data={"csrf_token": csrf(client, "/profile"), "full_name": "Casey Updated",
                                  "email": "customer@webcarrental.ca", "mobile": "226-555-0000"})
    row = db(app, "SELECT full_name, mobile FROM users WHERE id=2")[0]
    assert tuple(row) == ("Casey Updated", "226-555-0000")


def test_ac22_delete_requires_confirmation(app, client):
    login(client, "customer@webcarrental.ca", "Customer123")
    t = csrf(client, "/profile")
    r = client.post("/profile/delete", data={"csrf_token": t, "confirm_text": "", "password": "Customer123"})
    assert r.status_code == 400 and db(app, "SELECT 1 FROM users WHERE id=2")
    # blocked while there are upcoming reservations
    client.post("/profile/delete", data={"csrf_token": t, "confirm_text": "DELETE", "password": "Customer123"})
    assert db(app, "SELECT 1 FROM users WHERE id=2")
    for conf, in db(app, "SELECT confirmation_no FROM reservations WHERE user_id=2 AND pickup_at > datetime('now','localtime')"):
        client.post(f"/reservations/{conf}/cancel", data={"csrf_token": t})
    before = db(app, "SELECT COUNT(*) FROM reservations WHERE user_id=2")[0][0]
    client.post("/profile/delete", data={"csrf_token": t, "confirm_text": "DELETE", "password": "Customer123"})
    assert not db(app, "SELECT 1 FROM users WHERE id=2")
    # reservations kept but anonymised
    assert db(app, "SELECT COUNT(*) FROM reservations WHERE user_id IS NULL")[0][0] == before


# ---------------- UI-5.1 Vehicle table + manager-only access ----------------
def test_ui51_vehicle_table_has_required_fields(app):
    cols = {r[1] for r in db(app, "PRAGMA table_info(vehicles)")}
    assert {"make", "model", "registration_no", "daily_rate", "location"} <= cols


def test_ui51_only_managers_can_access_fleet(client):
    assert client.get("/manager/fleet").status_code == 302               # anonymous -> login
    login(client, "customer@webcarrental.ca", "Customer123")
    assert client.get("/manager/fleet").status_code == 403               # customer blocked
    client.post("/logout", data={"csrf_token": csrf(client, "/profile")})
    login(client, "manager@webcarrental.ca", "Manager123")
    assert client.get("/manager/fleet").status_code == 200


# ---------------- UI-5.2 Add / edit / remove, visible to customers immediately ----------------
def test_ui52_add_edit_remove_reflect_on_customer_search(app, client):
    login(client, "manager@webcarrental.ca", "Manager123")
    t = csrf(client, "/manager/fleet")
    v = {"csrf_token": t, "make": "Kia", "model": "Soul", "registration_no": "NEW-777",
         "category": "Economy", "daily_rate": "44", "location": "Guelph", "status": "available"}
    client.post("/manager/fleet/new", data=v)
    assert "Kia Soul" in cars(client, "")
    vid = db(app, "SELECT id FROM vehicles WHERE registration_no='NEW-777'")[0][0]
    client.post(f"/manager/fleet/{vid}/edit", data={**v, "model": "Niro"})
    page = cars(client, "")
    assert "Kia Niro" in page and "Kia Soul" not in page
    client.post(f"/manager/fleet/{vid}/delete", data={"csrf_token": t})
    assert "Kia Niro" not in cars(client, "")


def test_ui52_vehicle_with_future_booking_is_marked_unavailable(app, client):
    login(client, "manager@webcarrental.ca", "Manager123")
    client.post("/manager/fleet/1/delete", data={"csrf_token": csrf(client, "/manager/fleet")})
    assert db(app, "SELECT status FROM vehicles WHERE id=1")[0][0] == "unavailable"
    assert "Toyota Corolla" not in cars(client, "")


# ---------------- UI-1.1 Search & filters ----------------
def test_ui11_filters(client):
    page = cars(client, "?category=Luxury")
    assert "BMW 5 Series" in page and "Toyota Corolla" not in page
    page = cars(client, "?make=Ford")
    assert "Ford Transit" in page and "Honda CR-V" not in page
    page = cars(client, "?min_price=100&max_price=150")
    assert "Ford Mustang" in page and "BMW 5 Series" not in page and "Toyota Corolla" not in page
    page = cars(client, "?location=Toronto")
    assert "Toyota RAV4" in page and "Honda CR-V" not in page


# ---------------- UI-1.2 Availability ----------------
def test_ui12_booked_vehicles_hidden_for_overlapping_dates(client):
    d = lambda n: (date.today() + timedelta(days=n)).isoformat()
    overlap = cars(client, f"?start={d(5)}&end={d(8)}")
    assert "Honda CR-V" not in overlap and "Ford Transit" not in overlap
    assert "Ford Mustang" in overlap
    free = cars(client, f"?start={d(7)}&end={d(9)}")
    assert "Honda CR-V" in free and "Ford Transit" in free


# ---------------- UI-5.2 Vehicle photos ----------------
PNG_1PX = bytes.fromhex("89504e470d0a1a0a0000000d4948445200000001000000010806000000"
                        "1f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082")


def vehicle_data(token, **extra):
    d = {"csrf_token": token, "make": "Kia", "model": "Soul", "registration_no": "IMG-001",
         "category": "Economy", "daily_rate": "44", "location": "Guelph", "status": "available"}
    d.update(extra)
    return d


def test_ui52_seeded_vehicles_have_images(app, client):
    assert db(app, "SELECT COUNT(*) FROM vehicles WHERE image IS NULL")[0][0] == 0
    html = client.get("/search").get_data(as_text=True)
    assert 'src="/static/vehicles/car-1001.jpg"' in html
    assert client.get("/static/vehicles/car-1001.jpg").status_code == 200
    credits = client.get("/credits").get_data(as_text=True)          # photo attribution page
    assert "Toyota Corolla" in credits and "CC BY-SA 4.0" in credits


def test_ui52_upload_photo_when_adding_vehicle(app, client, tmp_path):
    login(client, "manager@webcarrental.ca", "Manager123")
    t = csrf(client, "/manager/fleet")
    client.post("/manager/fleet/new", content_type="multipart/form-data",
                data=vehicle_data(t, image=(io.BytesIO(PNG_1PX), "soul.png")))
    path = db(app, "SELECT image FROM vehicles WHERE registration_no='IMG-001'")[0][0]
    assert path.startswith("uploads/") and path.endswith(".png")
    assert os.path.exists(tmp_path / "uploads" / os.path.basename(path))
    assert path in client.get("/search").get_data(as_text=True)


def test_ui52_rejects_non_image_upload(app, client):
    login(client, "manager@webcarrental.ca", "Manager123")
    t = csrf(client, "/manager/fleet")
    r = client.post("/manager/fleet/new", content_type="multipart/form-data",
                    data=vehicle_data(t, image=(io.BytesIO(b"not really a picture"), "evil.png")))
    assert r.status_code == 400
    assert not db(app, "SELECT 1 FROM vehicles WHERE registration_no='IMG-001'")


def test_ui52_replace_and_cleanup_photo(app, client, tmp_path):
    login(client, "manager@webcarrental.ca", "Manager123")
    t = csrf(client, "/manager/fleet")
    client.post("/manager/fleet/new", content_type="multipart/form-data",
                data=vehicle_data(t, image=(io.BytesIO(PNG_1PX), "a.png")))
    vid, first = db(app, "SELECT id, image FROM vehicles WHERE registration_no='IMG-001'")[0]
    client.post(f"/manager/fleet/{vid}/edit", content_type="multipart/form-data",
                data=vehicle_data(t, image=(io.BytesIO(PNG_1PX), "b.png")))
    second = db(app, "SELECT image FROM vehicles WHERE id=?", (vid,))[0][0]
    assert second != first and not os.path.exists(tmp_path / first)
    client.post(f"/manager/fleet/{vid}/delete", data={"csrf_token": t})
    assert not os.listdir(tmp_path / "uploads")


# ======================= Reservations, cancellation, history =======================
def day(n, hour=10):
    return (date.today() + timedelta(days=n)).isoformat(), f"{hour:02d}:00"


def new_bookings(app, vid, cols="*"):
    """Reservations a test made for a vehicle (the demo data has none 15+ days out)."""
    return db(app, f"SELECT {cols} FROM reservations WHERE vehicle_id=? AND pickup_at >= ?",
              (vid, (date.today() + timedelta(days=15)).isoformat()))


def booking_data(token, start=20, end=23, **extra):
    d = {"csrf_token": token, "pickup_date": day(start)[0], "pickup_time": "10:00",
         "return_date": day(end)[0], "return_time": "10:00", "card_name": "Casey Customer",
         "card_number": "4242 4242 4242 4242", "card_expiry": "12/30", "card_cvc": "123", "agree": "1"}
    d.update(extra)
    return d


def as_casey(client):
    login(client, "customer@webcarrental.ca", "Customer123")
    return csrf(client, "/profile")


# ---------------- AC-1.3 Emails sent over SMTP ----------------
class FakeSMTP:
    sent = []

    def __init__(self, host, port, timeout=None):
        self.host, self.port, self.tls, self.auth = host, port, False, None

    def __enter__(self): return self
    def __exit__(self, *a): return False
    def starttls(self, context=None): self.tls = True
    def login(self, user, pw): self.auth = (user, pw)
    def send_message(self, msg): FakeSMTP.sent.append((self, msg))


def test_ac13_verification_email_is_sent_through_smtp(tmp_path, monkeypatch):
    import mailer
    FakeSMTP.sent = []
    monkeypatch.setattr(mailer.smtplib, "SMTP", FakeSMTP)
    app = create_app({"TESTING": True, "DATABASE": str(tmp_path / "t.db"), "BCRYPT_ROUNDS": 4,
                      "SMTP_HOST": "smtp.example.com", "SMTP_PORT": 587, "SMTP_USE_SSL": False,
                      "SMTP_USERNAME": "mailer@example.com", "SMTP_PASSWORD": "secret",
                      "MAIL_FROM": "mailer@example.com"})
    with app.app_context():
        app.init_db()
    c = app.test_client()
    page = register(c, "real.person@example.com").get_data(as_text=True)
    server, msg = FakeSMTP.sent[-1]
    assert server.host == "smtp.example.com" and server.tls and server.auth == ("mailer@example.com", "secret")
    assert msg["To"] == "real.person@example.com" and "Verify" in msg["Subject"]
    link = re.search(r"http://localhost(/verify/\S+)", msg.get_body(("plain",)).get_content()).group(1)
    assert "/verify/" not in page                        # link is only in the email, never on screen
    assert c.get("/demo/inbox").status_code == 404       # no demo inbox with a real mail server
    assert db(app, "SELECT COUNT(*) FROM outbox")[0][0] == 0
    c.get(link)
    assert login(c, "real.person@example.com", "Password1").status_code == 302


def test_ac13_smtp_failure_is_handled(tmp_path, monkeypatch):
    import mailer

    def boom(*a, **k):
        raise OSError("connection refused")
    monkeypatch.setattr(mailer.smtplib, "SMTP", boom)
    app = create_app({"TESTING": True, "DATABASE": str(tmp_path / "t.db"), "BCRYPT_ROUNDS": 4,
                      "SMTP_HOST": "smtp.example.com", "SMTP_USE_SSL": False})
    with app.app_context():
        app.init_db()
    r = register(app.test_client(), "x@example.com")
    assert r.status_code == 200 and "couldn't be sent" in r.get_data(as_text=True)


# ---------------- UI-2.1 Reservations table + double-booking check ----------------
def test_ui21_table_has_required_fields(app):
    cols = {r[1] for r in db(app, "PRAGMA table_info(reservations)")}
    assert {"user_id", "vehicle_id", "pickup_at", "return_at", "status", "confirmation_no", "deposit"} <= cols


def test_ui21_overlapping_booking_rejected_by_server(app, client):
    t = as_casey(client)
    assert client.post("/reserve/3", data=booking_data(t, 20, 23)).status_code == 302
    other = app.test_client()
    login(other, "jordan@webcarrental.ca", "Jordan123")
    r = other.post("/reserve/3", data=booking_data(csrf(other, "/profile"), 22, 25), follow_redirects=True)
    assert "just been booked" in r.get_data(as_text=True)
    # the same customer re-booking their own dates is told they already have it
    r = client.post("/reserve/3", data=booking_data(t, 22, 25), follow_redirects=True)
    assert "already have this vehicle reserved" in r.get_data(as_text=True)
    assert len(new_bookings(app, 3)) == 1
    # back-to-back is fine: returns 10:00, next pickup 10:00 the same day
    assert client.post("/reserve/3", data=booking_data(t, 23, 24)).status_code == 302
    assert len(new_bookings(app, 3)) == 2


def test_ui21_database_trigger_blocks_overlap(app):
    with app.app_context():
        conn = app.get_db()
        row = dict(conn.execute("SELECT * FROM reservations WHERE vehicle_id=4 AND status='confirmed'").fetchone())
        row.pop("id"); row["confirmation_no"] = "WCR-DUP001"
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(f"INSERT INTO reservations ({','.join(row)}) VALUES ({','.join('?' * len(row))})",
                         list(row.values()))


def test_ui21_two_customers_at_the_same_moment_only_one_wins(app):
    results = []
    barrier = threading.Barrier(2)

    def attempt(email, pw):
        c = app.test_client()
        login(c, email, pw)
        t = csrf(c, "/profile")
        barrier.wait()
        results.append(c.post("/reserve/9", data=booking_data(t, 30, 33)).headers.get("Location", ""))

    threads = [threading.Thread(target=attempt, args=a) for a in
               (("customer@webcarrental.ca", "Customer123"), ("jordan@webcarrental.ca", "Jordan123"))]
    [th.start() for th in threads]; [th.join() for th in threads]
    assert sum("/reservations/WCR-" in loc for loc in results) == 1
    assert sum("/search" in loc for loc in results) == 1
    assert len(new_bookings(app, 9)) == 1


# ---------------- UI-2.2 Reservation page ----------------
def test_ui22_page_requires_login_and_shows_booked_dates(client):
    assert "/login" in client.get("/reserve/4").headers["Location"]
    as_casey(client)
    html = client.get("/reserve/4").get_data(as_text=True)
    assert f'["{day(3)[0]}", "{day(6)[0]}"]' in html            # CR-V's booked range for the calendar
    assert "pickup_time" in html and "Deposit due today" in html


def test_ui22_total_price_and_validation(app, client):
    t = as_casey(client)
    client.post("/reserve/3", data=booking_data(t, 20, 23))             # Elantra $48 x 3 days
    r = new_bookings(app, 3)[0]
    assert (r["days"], r["subtotal"], r["tax"], r["total"]) == (3, 144.0, 18.72, 162.72)
    # 3 days + 2 hours counts as 4 days
    client.post("/reserve/11", data=booking_data(t, 20, 23, return_time="12:00"))
    assert new_bookings(app, 11, "days")[0][0] == 4
    for bad in (dict(start=-1, end=2), dict(start=22, end=21), dict(start=20, end=60),
                dict(pickup_time="03:00")):
        kw = {k: v for k, v in bad.items() if k not in ("start", "end")}
        assert client.post("/reserve/10", data=booking_data(t, bad.get("start", 20), bad.get("end", 23), **kw)).status_code == 400
    assert not new_bookings(app, 10)


# ---------------- UI-2.3 Deposit ----------------
def test_ui23_deposit_saved_and_card_number_never_stored(app, client):
    t = as_casey(client)
    client.post("/reserve/3", data=booking_data(t))
    r = new_bookings(app, 3)[0]
    assert r["deposit"] == 32.54 and r["deposit_status"] == "paid"       # 20% of 162.72
    assert (r["card_brand"], r["card_last4"]) == ("Visa", "4242") and r["payment_ref"].startswith("pay_")
    assert "4242424242424242" not in "".join(str(v) for v in tuple(r))


def test_ui23_invalid_or_declined_card_makes_no_booking(app, client):
    t = as_casey(client)
    assert client.post("/reserve/3", data=booking_data(t, card_number="1234 5678 9012 3456")).status_code == 400
    assert client.post("/reserve/3", data=booking_data(t, card_expiry="01/20")).status_code == 400
    r = client.post("/reserve/3", data=booking_data(t, card_number="4000 0000 0000 0002"))
    assert r.status_code == 402 and "declined" in r.get_data(as_text=True)
    assert client.post("/reserve/3", data={k: v for k, v in booking_data(t).items() if k != "agree"}).status_code == 400
    assert not new_bookings(app, 3)


# ---------------- UI-2.4 Confirmation number + email ----------------
def test_ui24_unique_confirmation_number_and_email(app, client):
    t = as_casey(client)
    loc = client.post("/reserve/3", data=booking_data(t)).headers["Location"]
    conf = re.search(r"(WCR-[A-Z0-9]{6})", loc).group(1)
    page = client.get(loc).get_data(as_text=True)
    assert conf in page and "You're booked" in page
    numbers = [r[0] for r in db(app, "SELECT confirmation_no FROM reservations")]
    assert len(numbers) == len(set(numbers))
    mail = db(app, "SELECT * FROM outbox ORDER BY id DESC")[0]
    assert mail["to_email"] == "customer@webcarrental.ca" and conf in mail["subject"]
    for expected in ("Hyundai Elantra", "$162.72", "$32.54", "Pickup", "Return"):
        assert expected in mail["body"]


def test_ui24_other_customers_cannot_view_a_reservation(app, client):
    conf = db(app, "SELECT confirmation_no FROM reservations WHERE user_id=3")[0][0]
    as_casey(client)
    assert client.get(f"/reservations/{conf}").status_code == 403
    assert client.post(f"/reservations/{conf}/cancel", data={"csrf_token": csrf(client, "/profile")}).status_code == 403


# ---------------- UI-3.1 My reservations + cancel ----------------
def test_ui31_lists_only_my_upcoming_reservations(client):
    as_casey(client)
    html = client.get("/reservations").get_data(as_text=True)
    assert "Toyota Corolla" in html and "Honda CR-V" in html
    assert "Ford Transit" not in html          # Jordan's booking
    assert "Toyota RAV4" not in html           # past rental
    assert html.count('data-confirm-title="Cancel this reservation?"') == 2


def test_ui31_cancel_frees_the_vehicle(app, client):
    t = as_casey(client)
    conf = db(app, "SELECT confirmation_no FROM reservations WHERE user_id=2 AND vehicle_id=4")[0][0]
    q = f"?start={day(4)[0]}&end={day(5)[0]}"
    assert "Honda CR-V" not in cars(client, q)
    client.post(f"/reservations/{conf}/cancel", data={"csrf_token": t})
    assert "Honda CR-V" in cars(client, q)
    assert "Honda CR-V" not in client.get("/reservations").get_data(as_text=True)


# ---------------- UI-3.2 48-hour policy ----------------
def test_ui32_refund_when_cancelled_48h_or_more_before_pickup(app, client):
    t = as_casey(client)
    conf = db(app, "SELECT confirmation_no FROM reservations WHERE user_id=2 AND vehicle_id=4")[0][0]   # in 3 days
    assert "deposit will be refunded in full" in client.get("/reservations").get_data(as_text=True)
    r = client.post(f"/reservations/{conf}/cancel", data={"csrf_token": t}, follow_redirects=True)
    assert "will be refunded" in r.get_data(as_text=True)
    assert tuple(db(app, "SELECT status, deposit_status FROM reservations WHERE confirmation_no=?", (conf,))[0]) == ("cancelled", "refunded")
    assert "cancelled" in db(app, "SELECT subject FROM outbox ORDER BY id DESC")[0][0]


def test_ui32_deposit_kept_inside_48_hours(app, client):
    t = as_casey(client)
    soon = (datetime.now() + timedelta(hours=30)).strftime("%Y-%m-%dT%H:%M")
    later = (datetime.now() + timedelta(hours=54)).strftime("%Y-%m-%dT%H:%M")
    db(app, "UPDATE reservations SET pickup_at=?, return_at=? WHERE user_id=2 AND vehicle_id=1", (soon, later))
    conf = db(app, "SELECT confirmation_no FROM reservations WHERE user_id=2 AND vehicle_id=1")[0][0]
    assert "will NOT be refunded" in client.get("/reservations").get_data(as_text=True)
    r = client.post(f"/reservations/{conf}/cancel", data={"csrf_token": t}, follow_redirects=True)
    assert "is not refunded" in r.get_data(as_text=True)
    assert tuple(db(app, "SELECT status, deposit_status FROM reservations WHERE confirmation_no=?", (conf,))[0]) == ("cancelled", "kept")


def test_ui32_policy_boundary_and_started_rentals(app, client):
    from bookings import refund_due
    now = datetime(2026, 11, 10, 9, 0)
    assert refund_due(now + timedelta(hours=48), now)
    assert not refund_due(now + timedelta(hours=47, minutes=59), now)
    t = as_casey(client)
    started = (datetime.now() - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M")
    db(app, "UPDATE reservations SET pickup_at=? WHERE user_id=2 AND vehicle_id=1", (started,))
    conf = db(app, "SELECT confirmation_no FROM reservations WHERE user_id=2 AND vehicle_id=1")[0][0]
    client.post(f"/reservations/{conf}/cancel", data={"csrf_token": t})
    assert db(app, "SELECT status FROM reservations WHERE confirmation_no=?", (conf,))[0][0] == "confirmed"


# ---------------- UI-4.1 Rental history ----------------
def test_ui41_history_most_recent_first_with_amounts(client):
    as_casey(client)
    html = client.get("/history").get_data(as_text=True)
    names = re.findall(r'<span class="vname">([^<]+)</span>', html)
    assert names == ["Ford Mustang", "BMW 5 Series", "Toyota RAV4", "Chrysler Pacifica", "Honda Civic"]
    assert "Honda CR-V" not in names                                   # upcoming, not history
    for expected in ("Waterloo", "$474.60", "$74.58", "$463.30", "$0.00", "$124.30", "$1,136.78"):
        assert expected in html     # location, Mustang total, kept deposit, RAV4, refunded, Civic, grand total


def test_ui41_history_survives_vehicle_removal(app, client):
    login(client, "manager@webcarrental.ca", "Manager123")
    client.post("/manager/fleet/5/delete", data={"csrf_token": csrf(client, "/manager/fleet")})   # RAV4
    assert not db(app, "SELECT 1 FROM vehicles WHERE id=5")
    client.post("/logout", data={"csrf_token": csrf(client, "/profile")})
    as_casey(client)
    assert "Toyota RAV4" in client.get("/history").get_data(as_text=True)


# ---------------- UI-4.2 Print / share / download ----------------
def test_ui42_print_share_and_csv_download(client):
    as_casey(client)
    html = client.get("/history").get_data(as_text=True)
    assert 'data-action="print"' in html and 'data-action="share"' in html and "Total paid: $1,136.78" in html
    r = client.get("/history.csv")
    assert r.mimetype == "text/csv" and "attachment" in r.headers["Content-Disposition"]
    lines = r.get_data(as_text=True).strip().splitlines()
    assert lines[0].startswith("Confirmation #,Vehicle") and len(lines) == 6
    assert "Ford Mustang" in lines[1] and lines[1].endswith("Completed,474.60")


# ---------------- Double submit / stale page (UI-2.1, UI-2.2) ----------------
def test_ui21_double_submit_books_and_charges_only_once(app, client):
    t = as_casey(client)
    html = client.get("/reserve/3").get_data(as_text=True)
    token = re.search(r'name="request_token" value="([^"]+)"', html).group(1)
    first = client.post("/reserve/3", data=booking_data(t, 20, 23, request_token=token))
    second = client.post("/reserve/3", data=booking_data(t, 20, 23, request_token=token))
    assert first.headers["Location"] == second.headers["Location"]      # same booking shown
    assert "/reservations/WCR-" in second.headers["Location"]
    assert len(new_bookings(app, 3)) == 1
    assert db(app, "SELECT COUNT(*) FROM outbox WHERE subject LIKE 'Reservation confirmed%'")[0][0] == 1


def test_ui22_reserve_page_is_never_cached(client):
    as_casey(client)
    assert client.get("/reserve/4").headers["Cache-Control"] == "no-store"


# ---------------- Manager: who booked a vehicle ----------------
def test_manager_sees_bookings_and_customer_details(client):
    login(client, "manager@webcarrental.ca", "Manager123")
    assert "/manager/fleet/4" in client.get("/manager/fleet").get_data(as_text=True)
    html = client.get("/manager/fleet/4").get_data(as_text=True)       # CR-V, booked by Casey
    assert "Casey Customer" in html and "customer@webcarrental.ca" in html and "519-555-0199" in html
    assert "Upcoming bookings" in html


def test_customers_cannot_see_vehicle_bookings(client):
    as_casey(client)
    assert client.get("/manager/fleet/4").status_code == 403


# ============================== Manager reports ==============================
import zipfile                                                        # noqa: E402
from datetime import datetime as _dt                                  # noqa: E402

import bookings as _bk                                                # noqa: E402


@pytest.fixture
def rapp(tmp_path):
    """An app with a small, known data set (no demo seed) for exact report numbers."""
    app = create_app({"TESTING": True, "DATABASE": str(tmp_path / "r.db"), "BCRYPT_ROUNDS": 4, "SMTP_HOST": ""})
    with app.app_context():
        app.init_db(seed=False)
        c = app.get_db()
        h = lambda p: bcrypt.hashpw(p.encode(), bcrypt.gensalt(4)).decode()
        c.execute("INSERT INTO users (full_name, email, mobile, password_hash, role, is_verified) "
                  "VALUES ('Morgan Manager', 'm@test.ca', '5195550100', ?, 'manager', 1)", (h("Manager123"),))
        c.execute("INSERT INTO users (full_name, email, mobile, password_hash, role, is_verified) "
                  "VALUES ('Riley Renter', 'riley@test.ca', '5195550101', ?, 'customer', 1)", (h("Customer123"),))
        c.executemany("INSERT INTO vehicles (make, model, registration_no, category, daily_rate, location) "
                      "VALUES (?, ?, ?, ?, ?, ?)",
                      [("Kia", "Rio", "T-1", "Economy", 50, "Waterloo"),
                       ("Mazda", "CX-5", "T-2", "SUV", 100, "Toronto"),
                       ("Audi", "A6", "T-3", "Luxury", 200, "Toronto")])
        car = lambda vid: c.execute("SELECT * FROM vehicles WHERE id = ?", (vid,)).fetchone()
        at = lambda s: _dt.strptime(s, "%Y-%m-%d %H:%M")
        book = lambda vid, a, b, **kw: _bk.insert_reservation(c, 2, car(vid), at(a), at(b), **kw)
        # Past rentals in 2025 (pickup and return at 10:00)
        book(1, "2025-01-06 10:00", "2025-01-08 10:00", created_at=at("2025-01-01 09:00"))   # $113.00
        book(1, "2025-01-20 10:00", "2025-01-21 10:00", created_at=at("2025-01-02 09:00"))   # $56.50
        book(2, "2025-02-03 10:00", "2025-02-06 10:00", created_at=at("2025-01-03 09:00"))   # $339.00
        book(2, "2025-04-01 10:00", "2025-04-02 10:00", status="cancelled", deposit_status="kept",
             cancelled_at="2025-03-31T15:00", created_at=at("2025-03-01 09:00"))           # $22.60 kept
        book(1, "2025-05-05 10:00", "2025-05-06 10:00", status="cancelled", deposit_status="refunded",
             cancelled_at="2025-04-20T15:00", created_at=at("2025-04-01 09:00"))           # refunded
        book(2, "2025-07-14 10:00", "2025-07-16 10:00", created_at=at("2025-06-01 09:00"))   # $226.00
        book(1, "2025-09-01 10:00", "2025-09-02 10:00", created_at=at("2025-08-01 09:00"))   # $56.50
        # Today's activity
        today = date.today()
        d = lambda n, hh: (_dt.combine(today, _dt.min.time()) + timedelta(days=n, hours=hh))
        _bk.insert_reservation(c, 2, car(1), d(0, 9), d(2, 9), created_at=d(-3, 12))         # pickup today
        _bk.insert_reservation(c, 2, car(2), d(-2, 10), d(0, 15), created_at=d(-5, 12))      # return today
        _bk.insert_reservation(c, 2, car(3), d(10, 10), d(12, 10), created_at=d(0, 8))       # booked today
        _bk.insert_reservation(c, 2, car(2), d(0, 11), d(1, 11), status="cancelled",
                               deposit_status="refunded", cancelled_at=d(-1, 9).strftime(_bk.FMT),
                               created_at=d(-4, 12))                                         # cancelled
        _bk.insert_reservation(c, 2, car(3), d(1, 10), d(3, 10), created_at=d(-2, 12))       # pickup tomorrow
        c.commit()
    return app


def as_manager(client, email="m@test.ca"):
    login(client, email, "Manager123")
    return client


def rev(client, **q):
    from urllib.parse import urlencode
    return client.get("/manager/reports/revenue?" + urlencode(q)).get_data(as_text=True)


def table_rows(html, n=0):
    """Text of the cells of each row in the n-th <tbody> on the page."""
    body = re.findall(r"<tbody>(.*?)</tbody>", html, re.S)[n]
    rows = re.findall(r"<tr[^>]*>(.*?)</tr>", body, re.S)
    clean = lambda s: re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", s)).strip()
    return [[clean(c) for c in re.findall(r"<td[^>]*>(.*?)</td>", r, re.S)] for r in rows]


# ---------------- Access ----------------
def test_reports_are_manager_only(rapp):
    c = rapp.test_client()
    urls = ["/manager/reports", "/manager/reports/utilization", "/manager/reports/revenue",
            "/manager/reports/revenue.xlsx", "/manager/reports/revenue.pdf"]
    for u in urls:
        assert "/login" in c.get(u).headers["Location"]
    login(c, "riley@test.ca", "Customer123")
    for u in urls:
        assert c.get(u).status_code == 403
    assert "Reports" not in re.findall(r'class="navlink[^"]*"[^>]*>([^<]+)<', c.get("/search").get_data(as_text=True))


# ---------------- REP-1.1 Daily summary ----------------
def test_rep11_daily_summary_counts_and_lists(rapp):
    c = as_manager(rapp.test_client())
    html = c.get("/manager/reports").get_data(as_text=True)
    tiles = re.findall(r'<span class="tile-label">([^<]+)</span>\s*<strong class="tile-value">([^<]+)<', html)
    assert tiles == [("New rentals", "1"), ("Pickups", "1"), ("Returns", "1")]   # cancelled one excluded
    assert "Kia Rio" in html and "Mazda CX-5" in html and "Audi A6" in html
    assert "9:00 AM" in html and "3:00 PM" in html
    assert "Riley Renter" in html and "riley@test.ca" not in html and "5195550101" not in html
    assert "$90.40 to collect" in html      # pickup total $113.00 minus $22.60 deposit


def test_rep11_daily_summary_on_seeded_demo(app, client):
    as_manager(client, "manager@webcarrental.ca")
    html = client.get("/manager/reports").get_data(as_text=True)
    tiles = dict(re.findall(r'<span class="tile-label">([^<]+)</span>\s*<strong class="tile-value">([^<]+)<', html))
    assert tiles["Pickups"] == "4" and tiles["Returns"] == "3"


# ---------------- REP-1.2 Date and location filter ----------------
def test_rep12_location_and_date_filters(rapp):
    c = as_manager(rapp.test_client())
    tor = c.get("/manager/reports?location=Toronto").get_data(as_text=True)
    tiles = re.findall(r'<strong class="tile-value">([^<]+)<', tor)
    assert tiles == ["1", "0", "1"]                 # new (Audi), no pickups, return (Mazda)
    assert "By branch" not in tor and "Kia Rio" not in tor
    allp = c.get("/manager/reports").get_data(as_text=True)
    assert table_rows(allp, 0) == [["Toronto", "1", "0", "1"], ["Waterloo", "0", "1", "0"]]
    tomorrow = (date.today() + timedelta(days=1)).isoformat()
    t = c.get(f"/manager/reports?date={tomorrow}").get_data(as_text=True)
    assert re.findall(r'<strong class="tile-value">([^<]+)<', t) == ["0", "1", "0"]
    assert c.get("/manager/reports?location=Nowhere&date=bad").status_code == 200   # bad input falls back


# ---------------- REP-2.1 Utilization counts ----------------
def test_rep21_counts_confirmed_rentals_only(rapp):
    from reports import utilization
    with rapp.app_context():
        u = utilization(rapp.get_db(), date(2025, 1, 1), date(2025, 12, 31),
                        ["Economy", "SUV", "Luxury", "Van", "Truck", "Sport"])
    veh = {v["registration_no"]: (v["rentals"], v["days"]) for v in u["vehicles"]}
    assert veh == {"T-1": (3, 4), "T-2": (2, 5), "T-3": (0, 0)}          # cancelled bookings not counted
    cats = {c["category"]: c["rentals"] for c in u["categories"]}
    assert cats["Economy"] == 3 and cats["SUV"] == 2 and cats["Luxury"] == 0 and cats["Van"] == 0
    assert u["total"] == 5
    with rapp.app_context():
        feb = utilization(rapp.get_db(), date(2025, 2, 1), date(2025, 2, 28), ["Economy", "SUV"])
    assert {v["registration_no"]: v["rentals"] for v in feb["vehicles"]} == {"T-1": 0, "T-2": 1, "T-3": 0}


# ---------------- REP-2.2 Table and graph, most to least ----------------
def test_rep22_ranked_table_and_graph(rapp):
    c = as_manager(rapp.test_client())
    html = c.get("/manager/reports/utilization?start=2025-01-01&end=2025-12-31").get_data(as_text=True)
    assert re.findall(r'<span class="hbar-label">([^<]+)</span>', html)[:3] == ["Economy", "SUV", "Luxury"]
    assert 'class="hbars" role="img"' in html and "data-tip=\"Economy: 3 rentals" in html
    ranked = [r[1].split(" Economy")[0].split(" SUV")[0].split(" Luxury")[0] for r in table_rows(html, 1)]
    assert ranked == ["Kia Rio", "Mazda CX-5", "Audi A6"]
    assert 'style="width: 100.0%"' in html                               # top vehicle has the full-length bar
    assert "60.0%" in html                                               # Kia Rio's share (3 of 5)


# ---------------- REP-3.1 Revenue by period ----------------
def test_rep31_revenue_totals_by_period(rapp):
    from reports import revenue_report
    now = _dt.now()
    with rapp.app_context():
        db_ = rapp.get_db()
        y = lambda p: revenue_report(db_, date(2025, 1, 1), date(2025, 12, 31), p, now)
        month = {b["label"]: b["total"] for b in y("month")["periods"]}
        quarter = {b["label"]: b["total"] for b in y("quarter")["periods"]}
        year = y("year")
        week = {b["label"]: b["total"] for b in y("week")["periods"]}
        day = revenue_report(db_, date(2025, 1, 1), date(2025, 1, 31), "day", now)
    assert len(month) == 12 and month["Jan 2025"] == 169.5 and month["Feb 2025"] == 339.0
    assert month["Mar 2025"] == 22.6                 # kept deposit, counted on its cancellation date
    assert month["May 2025"] == 0 and month["Apr 2025"] == 0          # refunded deposit not counted
    assert quarter == {"Q1 2025": 531.1, "Q2 2025": 0.0, "Q3 2025": 282.5, "Q4 2025": 0.0}
    assert [b["total"] for b in year["periods"]] == [813.6]
    assert year["total"] == 813.6 and year["rentals"] == 5 and year["kept_total"] == 22.6
    assert week["Week of Jan 6, 2025"] == 113.0 and week["Week of Jan 20, 2025"] == 56.5
    assert len(day["periods"]) == 31 and day["periods"][5]["total"] == 113.0


def test_rep31_bookings_count_only_once_picked_up(rapp):
    from reports import revenue_report
    today = date.today()
    morning = _dt.combine(today, _dt.min.time()).replace(hour=8)       # before the 9 AM pickup
    evening = morning.replace(hour=18)                                 # after it
    with rapp.app_context():
        before = revenue_report(rapp.get_db(), today, today + timedelta(days=60), "week", morning)
        after = revenue_report(rapp.get_db(), today, today + timedelta(days=60), "week", evening)
    assert before["total"] == 0 and before["upcoming_count"] == 3        # today 9 AM, tomorrow, in 10 days
    assert after["total"] == 113.0 and after["rentals"] == 1 and after["upcoming_count"] == 2
    c = as_manager(rapp.test_client())


def test_rep31_long_daily_range_switches_to_weeks(rapp):
    c = as_manager(rapp.test_client())
    html = rev(c, start="2025-01-01", end="2025-12-31", period="day")
    assert "shown by week" in html and "Week of Jan 6, 2025" in html


# ---------------- REP-3.2 By vehicle or category, sortable ----------------
def test_rep32_breakdown_and_sorting(rapp):
    c = as_manager(rapp.test_client())
    q = dict(start="2025-01-01", end="2025-12-31")
    names = lambda html: [r[0].split(" Economy")[0].split(" SUV")[0] for r in table_rows(html, 1)]
    assert names(rev(c, **q)) == ["Mazda CX-5", "Kia Rio"]                      # revenue, high to low
    assert names(rev(c, **q, sort="revenue", dir="asc")) == ["Kia Rio", "Mazda CX-5"]
    assert names(rev(c, **q, sort="rentals", dir="desc")) == ["Kia Rio", "Mazda CX-5"]
    assert names(rev(c, **q, sort="name", dir="asc")) == ["Kia Rio", "Mazda CX-5"]
    cat = table_rows(rev(c, **q, group="category"), 1)
    assert [r[0] for r in cat] == ["SUV", "Economy"] and cat[0][4] == "$587.60"
    suv = rev(c, **q, category="SUV")
    tiles = dict(re.findall(r'<span class="tile-label">([^<]+)</span><strong class="tile-value">([^<]+)<', suv))
    assert tiles["Total revenue"] == "$587.60" and names(suv) == ["Mazda CX-5"]


# ---------------- REP-3.3 Export ----------------
def test_rep33_excel_export(rapp):
    c = as_manager(rapp.test_client())
    r = c.get("/manager/reports/revenue.xlsx?start=2025-01-01&end=2025-12-31&period=quarter&group=category")
    assert r.mimetype == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    assert "attachment; filename=webcarrental-revenue-2025-01-01-to-2025-12-31.xlsx" == r.headers["Content-Disposition"]
    z = zipfile.ZipFile(io.BytesIO(r.data))
    assert z.testzip() is None
    book = z.read("xl/workbook.xml").decode()
    assert all(f'name="{n}"' in book for n in ("Summary", "By quarter", "By category"))
    by_q = z.read("xl/worksheets/sheet2.xml").decode()
    assert "Q1 2025" in by_q and "<v>531.1</v>" in by_q and "<v>813.6</v>" in by_q
    try:
        import openpyxl
    except ImportError:
        return
    wb = openpyxl.load_workbook(io.BytesIO(r.data))
    assert wb["By category"]["A2"].value == "SUV" and wb["By category"]["E2"].value == 587.6
    assert wb["By quarter"]["E6"].value == 813.6 and wb["By quarter"]["E2"].number_format == '"$"#,##0.00'


def test_rep33_pdf_export(rapp):
    c = as_manager(rapp.test_client())
    r = c.get("/manager/reports/revenue.pdf?start=2025-01-01&end=2025-12-31&period=month")
    assert r.mimetype == "application/pdf" and r.data.startswith(b"%PDF-1.4") and r.data.rstrip().endswith(b"%%EOF")
    assert "attachment; filename=webcarrental-revenue-2025-01-01-to-2025-12-31.pdf" == r.headers["Content-Disposition"]
    for text in (b"Revenue summary", b"Jan 2025", b"$813.60", b"$22.60", b"Mazda CX-5", b"Page 1 of 1"):
        assert text in r.data, text
    # long reports continue onto more pages, each numbered
    big = c.get("/manager/reports/revenue.pdf?start=2025-01-01&end=2025-12-31&period=week").data
    pages = int(re.search(rb"/Count (\d+)", big).group(1))
    assert pages >= 2 and all(b"Page %d of %d" % (i, pages) in big for i in range(1, pages + 1))
