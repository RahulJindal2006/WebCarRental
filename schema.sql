-- WebCarRental database schema (SQLite)
PRAGMA foreign_keys = ON;

DROP TRIGGER IF EXISTS trg_no_double_booking;
DROP TABLE IF EXISTS outbox;
DROP TABLE IF EXISTS reservations;
DROP TABLE IF EXISTS vehicles;
DROP TABLE IF EXISTS email_tokens;
DROP TABLE IF EXISTS users;

-- AC-1.1 / AC-2.1: user accounts (passwords stored only as bcrypt hashes)
CREATE TABLE users (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    full_name     TEXT    NOT NULL,
    email         TEXT    NOT NULL UNIQUE COLLATE NOCASE,
    mobile        TEXT    NOT NULL,
    password_hash TEXT    NOT NULL,
    role          TEXT    NOT NULL DEFAULT 'customer' CHECK (role IN ('customer', 'manager')),
    is_verified   INTEGER NOT NULL DEFAULT 0,
    created_at    TEXT    NOT NULL DEFAULT (datetime('now'))
);

-- AC-1.2: one-time email verification tokens, valid for 60 minutes
CREATE TABLE email_tokens (
    token      TEXT    PRIMARY KEY,
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    expires_at TEXT    NOT NULL
);

-- UI-5.1: vehicle table (make, model, registration #, daily rate, location)
CREATE TABLE vehicles (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    make            TEXT    NOT NULL,
    model           TEXT    NOT NULL,
    registration_no TEXT    NOT NULL UNIQUE COLLATE NOCASE,
    category        TEXT    NOT NULL CHECK (category IN ('Economy','SUV','Luxury','Van','Truck','Sport')),
    daily_rate      REAL    NOT NULL CHECK (daily_rate > 0),
    location        TEXT    NOT NULL,
    status          TEXT    NOT NULL DEFAULT 'available' CHECK (status IN ('available','unavailable')),
    image           TEXT    -- path under /static, e.g. uploads/ab12.jpg; NULL = category placeholder
);

-- UI-2.1: reservations (customer, vehicle, pickup/return date and time, status,
-- confirmation #, deposit). Vehicle details are copied in so rental history (UI-4.1)
-- stays complete even if the vehicle is later removed from the fleet.
CREATE TABLE reservations (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    confirmation_no TEXT    NOT NULL UNIQUE,
    user_id         INTEGER REFERENCES users(id) ON DELETE SET NULL,
    vehicle_id      INTEGER REFERENCES vehicles(id) ON DELETE SET NULL,
    vehicle_name    TEXT    NOT NULL,
    registration_no TEXT    NOT NULL,
    category        TEXT    NOT NULL,
    location        TEXT    NOT NULL,
    pickup_at       TEXT    NOT NULL,           -- 'YYYY-MM-DDTHH:MM' (branch local time)
    return_at       TEXT    NOT NULL,
    days            INTEGER NOT NULL CHECK (days >= 1),
    daily_rate      REAL    NOT NULL,
    subtotal        REAL    NOT NULL,
    tax             REAL    NOT NULL,
    total           REAL    NOT NULL,
    deposit         REAL    NOT NULL,           -- UI-2.3: collected when the booking is made
    deposit_status  TEXT    NOT NULL DEFAULT 'paid' CHECK (deposit_status IN ('paid','refunded','kept')),
    card_brand      TEXT,                       -- only brand + last 4 digits are stored,
    card_last4      TEXT,                       -- never the full card number
    payment_ref     TEXT,
    status          TEXT    NOT NULL DEFAULT 'confirmed' CHECK (status IN ('confirmed','cancelled')),
    created_at      TEXT    NOT NULL DEFAULT (datetime('now','localtime')),
    cancelled_at    TEXT,
    request_token   TEXT,                       -- one per reservation form, so a double submit
                                                -- can't book or charge twice
    CHECK (return_at > pickup_at)
);

CREATE UNIQUE INDEX idx_res_request_token ON reservations(request_token);

CREATE INDEX idx_res_vehicle_dates ON reservations(vehicle_id, pickup_at, return_at);
CREATE INDEX idx_res_user ON reservations(user_id, pickup_at);

-- UI-2.1: double-booking guard enforced by the database itself. Even if two
-- requests slip past the application check at the same moment, the second
-- insert is rejected here.
CREATE TRIGGER trg_no_double_booking
BEFORE INSERT ON reservations
WHEN NEW.status = 'confirmed' AND NEW.vehicle_id IS NOT NULL
BEGIN
    SELECT RAISE(ABORT, 'vehicle already booked for these dates')
    WHERE EXISTS (
        SELECT 1 FROM reservations r
        WHERE r.vehicle_id = NEW.vehicle_id AND r.status = 'confirmed'
          AND r.pickup_at < NEW.return_at AND r.return_at > NEW.pickup_at);
END;

-- AC-1.3: copy of each email, kept only while no mail server is configured
-- (demo mode) so the messages can be read in the built-in demo inbox.
CREATE TABLE outbox (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    to_email   TEXT NOT NULL,
    subject    TEXT NOT NULL,
    body       TEXT NOT NULL,
    link_url   TEXT,
    link_label TEXT,
    sent_at    TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

PRAGMA user_version = 3;
