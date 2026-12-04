"""Reset the database and load the demo (seed) data.

Usage:
    python seed.py

This drops every table, rebuilds them from schema.sql and adds the demo
accounts, fleet and bookings defined in seed_db() in app.py. Booking dates are
relative to today, so the demo always has upcoming and past reservations.
"""
from app import app

if __name__ == "__main__":
    with app.app_context():
        app.init_db()
    print("webcarrental.db reset with demo data.")
    print("  Manager:  manager@webcarrental.ca  / Manager123")
    print("  Customer: customer@webcarrental.ca / Customer123")
    print("  Customer: jordan@webcarrental.ca   / Jordan123")
