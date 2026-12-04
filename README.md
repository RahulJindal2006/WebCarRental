# WebCarRental (CP317 Group 43)

Working prototype of the WebCarRental system covering accounts (AC-1, AC-2),
fleet management (UI-5), vehicle search (UI-1), reservations with a deposit (UI-2),
cancellation (UI-3), rental history (UI-4) and manager reports (REP-1 to REP-3).

**Stack:** Python 3 · Flask · SQLite · bcrypt. No database server is needed. The SQLite file is created on first run.

## Environment requirements

| Requirement | Version / notes |
|---|---|
| Python | 3.10 or newer (tested on 3.13) |
| pip | Comes with Python |
| Python packages | `flask>=3.0`, `bcrypt>=4.0`, `pytest>=8.0`, `certifi>=2024.0` (see `requirements.txt`) |
| Database | SQLite (built into Python, no server to install) |
| OS | Windows, macOS or Linux |
| Browser | Any modern browser (Chrome, Edge, Firefox, Safari) |
| Email (optional) | An SMTP account, e.g. Gmail with an App password. Without one the app uses a built-in demo inbox. |

**Environment files:** `requirements.txt` lists the Python packages, and `.env.example` is the template for the optional email settings. Copy it to `.env` to send real emails. Without it the site runs in demo mode.

## Setup instructions

1. **Get the code.** Clone the repository, or download and unzip it:
   ```bash
   git clone https://github.com/RahulJindal2006/WebCarRental.git
   cd WebCarRental
   ```
2. **(Optional) Create a virtual environment:**
   ```bash
   python -m venv venv
   # Windows
   venv\Scripts\activate
   # macOS / Linux
   source venv/bin/activate
   ```
3. **Install the dependencies:**
   ```bash
   pip install -r requirements.txt
   ```
4. **Run the app:**
   ```bash
   python app.py
   ```
5. Open **http://127.0.0.1:5000** in your browser.

On the first run the app creates `webcarrental.db` and loads the demo data automatically.

## Database and seed files

| File | Purpose |
|---|---|
| `schema.sql` | Creates every table, index and the double-booking trigger. |
| `seed_db()` in `app.py` | The demo data: accounts, the 12-car fleet, upcoming bookings and a year of past rentals for the reports. |
| `seed.py` | Resets the database and reloads the demo data. |

To reset the database to the demo data at any time:

```bash
python seed.py
```

You can also delete `webcarrental.db` and start the app again. Booking dates are set relative
to today, so the demo always has upcoming and past reservations.

## Test accounts

| Role | Email | Password |
|---|---|---|
| Rental manager | manager@webcarrental.ca | Manager123 |
| Customer | customer@webcarrental.ca | Customer123 |
| Second customer | jordan@webcarrental.ca | Jordan123 |

The demo customer (Casey) starts with two upcoming reservations and a rental history:
the **Toyota Corolla** is booked for tomorrow (inside the 48-hour window, so cancelling keeps the deposit)
and the **Honda CR-V** from 3 to 6 days from today (free cancellation). Jordan has the **Ford Transit**
(3 to 6 days out) and the **Ford Mustang** (10 to 12 days out).

**Test cards for the deposit** (no real money is charged):

| Card number | Result |
|---|---|
| `4242 4242 4242 4242` | Approved (any future expiry, any 3-digit CVC) |
| `4000 0000 0000 0002` | Always declined |

## Project structure

```
WebCarRental/
├── app.py              # Flask app: accounts, fleet, search, routes, seed data
├── bookings.py         # Reservations, deposit, cancellation, history
├── reports.py          # Manager reports (daily, utilization, revenue)
├── exporters.py        # Excel (.xlsx) and PDF export
├── mailer.py           # SMTP email / demo inbox
├── schema.sql          # Database schema
├── seed.py             # Reset the database with demo data
├── requirements.txt    # Python dependencies
├── .env.example        # Email settings template
├── static/             # CSS, JavaScript, vehicle images
├── templates/          # HTML (Jinja2) pages
├── tests/test_app.py   # 56 automated acceptance tests
└── screenshots/        # Screenshots of the main flows
```

## Sending real emails (AC-1.3)

Without any setup the app runs in **demo mode**: emails are saved and shown in the built-in
demo inbox (link in the page footer). To send to real inboxes:

1. Copy `.env.example` to `.env` (same folder as `app.py`).
2. Fill in your mail server details. For Gmail, turn on 2-Step Verification, create an
   **App password** and use it as `SMTP_PASSWORD`.
3. Restart the app. The terminal prints `Email: sending through smtp.gmail.com`.

`.env` is listed in `.gitignore`, so the password is not committed to GitHub.

## Run the tests

```bash
python -m pytest -v
```

There are 56 automated acceptance tests, at least one per backlog task, in `tests/test_app.py`.

## Where each task lives

| Task | What was built | Code |
|---|---|---|
| AC-1.1 Registration Page | Sign-up form (full name, email, mobile #, password + confirm) with validation. Rejects duplicate emails. Saved to the `users` table. | `register()` · `register.html` |
| AC-1.2 Email Verification | A one-time token is stored in `email_tokens` and expires after **60 minutes**. Login is refused until the email is verified, and the user can request a new link. | `issue_verification()`, `verify_email()` |
| AC-2.1 Secure Login | Login and logout with session cookies. Passwords are hashed with **bcrypt** (salted) before storage, and the plain password is never stored. | `login()`, `logout()` |
| AC-2.2 Profile Management | Edit name, email, mobile and password. Changes are only stored when you click **Save** (an unsaved-changes warning is shown). Deleting an account needs you to type DELETE, enter your password and pass a browser confirm prompt. | `profile()`, `delete_account()` |
| UI-5.1 Vehicle DB & Access | `vehicles` table: make, model, registration #, category, daily rate, location, status. Manager pages are protected **on the server** by role (customers get 403). | `schema.sql`, `manager_required` |
| UI-5.2 Add/Edit/Remove | Manager fleet page with add, edit and remove. The search page reads the same table, so changes appear to customers immediately. A car with future bookings is marked unavailable instead of being deleted, as described in Milestone 02. | `fleet()`, `vehicle_*()` |
| UI-5.2 Vehicle photos | The add/edit form has a photo upload (JPG, PNG or WebP, up to 5 MB) with a live preview and a "Remove current photo" option. Files are checked by their contents, not just the extension, and saved under random names in `static/uploads/`. Replaced or deleted photos are cleaned up automatically. A car without a photo shows a neutral illustration for its category. | `save_vehicle_image()`, `vehicle_form.html` |
| UI-1.1 Search & Filter | Filters for category (multi-select), make, min/max price and location. | `search()` · `search.html` |
| UI-1.2 Availability | When dates are chosen, any vehicle with an overlapping confirmed reservation is excluded in SQL (`NOT EXISTS … start <= end AND end >= start`). | `search()` |
| AC-1.3 Real emails | Verification, booking confirmation and cancellation emails are sent over SMTP (TLS) using the settings in `.env`. With no settings the app falls back to a demo inbox. A failed send is reported to the user instead of crashing. | `mailer.py` |
| UI-2.1 Reservations DB + double booking | `reservations` table (customer, vehicle, pickup/return date and time, status, confirmation #, deposit). The availability check, deposit and insert run in one `BEGIN IMMEDIATE` transaction, and a database trigger rejects any overlapping insert, so two customers booking at the same moment cannot both succeed. | `schema.sql`, `reserve()` in `bookings.py` |
| UI-2.2 Reservation page | Calendar with already-booked days greyed out, pickup/return dates and times, and a live price summary (days, HST, total, deposit, balance). | `reserve.html` |
| UI-2.3 Deposit | 20% deposit taken at booking through a stand-in payment processor (no real charge). Card numbers are validated, declined cards make no booking, and only the brand, last 4 digits and a payment reference are stored. | `check_card()`, `charge_deposit()` |
| UI-2.4 Confirmation # and email | Unique `WCR-XXXXXX` number, a confirmation page and an email with vehicle, dates, total and deposit. | `insert_reservation()`, `email_confirmation()` |
| UI-3.1 My reservations | Upcoming bookings with a Cancel button and a confirmation dialog. Cancelling frees the vehicle immediately. | `my_reservations()`, `reservations.html` |
| UI-3.2 Cancellation policy | Cancel 48+ hours before pickup and the deposit is refunded, otherwise it is kept. The policy and the exact outcome are shown before the customer confirms. | `refund_due()`, `cancel_reservation()` |
| UI-4.1 Rental history | Past rentals and cancelled bookings, most recent first, with vehicle, dates, location and amount paid. History is kept even if the vehicle is later removed from the fleet. | `history()`, `history.html` |
| UI-4.2 Print / share | Print (with a print stylesheet), Share (device share sheet or copy to clipboard) and Download CSV. | `history_csv()`, `static/app.js` |
| REP-1.1 Daily summary | Manager-only Reports page with the day's new rentals, pickups and returns, a total for each, and a list of each with time, confirmation #, customer name, vehicle and balance due. Customer contact details are not shown. | `daily_summary()` in `reports.py`, `reports_daily.html` |
| REP-1.2 Date and location filter | Pick any date (or step a day back/forward) and see all locations together with a per-location breakdown, or one location on its own. | `reports_daily()` |
| REP-2.1 Utilization counts | Rentals and rental days for each category and each vehicle over a chosen period, counting confirmed bookings only. Vehicles with no rentals are still listed. | `utilization()` |
| REP-2.2 Utilization table and graph | Ranked bar chart by category and a ranked table with inline bars by vehicle, most rented first, with hover tooltips. | `reports_utilization.html` |
| REP-3.1 Revenue by period | Totals by day, week, month, quarter or year, with a column chart and table. Includes deposits kept from late cancellations. | `revenue_report()`, `column_chart()` |
| REP-3.2 By vehicle or category | Breakdown by vehicle or by category, sortable by revenue, rentals or name, with a category filter. | `revenue_report()` |
| REP-3.3 Export | Excel (.xlsx, three sheets) and PDF downloads of the current revenue view. Both are written with the Python standard library, so nothing extra needs installing. | `build_xlsx()`, `build_pdf()`, `exporters.py` |


## Manager reports

Log in as the manager and open **Reports**. The demo data includes a year of past rentals by
other demo customers, plus pickups and returns scheduled for today, so every report has data.

How revenue is counted: each rental counts at its full price (including HST) on its pickup date,
and a deposit kept from a late cancellation counts on the day it was cancelled. Refunded deposits
and bookings that have not started are not counted. Upcoming bookings are shown separately.

## Vehicle images
The demo fleet uses photos from Wikimedia Commons, credited on the site's **Photo credits** page and listed in `static/vehicles/credits.json`. A car without a photo shows an illustration for its category. To change a photo, log in as the manager, open **Fleet**, click **Edit** on a car and upload a new picture.

## Security notes (NFR alignment)
- All SQL uses parameterized queries (`?` placeholders), which prevents SQL injection.
- Every POST form carries a CSRF token.
- Role checks happen on the server, not only by hiding links.
- Deleting an account removes personal data but keeps anonymized reservation rows (`user_id → NULL`), as described in the Milestone 02 ethics section.

## Not yet included
- **Real card payments.** The deposit uses a stand-in processor, so no money moves.
- **HTTPS.** This will be handled at deployment.
