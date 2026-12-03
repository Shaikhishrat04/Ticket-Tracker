# UK Train Ticket Tracker

This Flask application provides UK train search, seat reservations, booking
management, and role-based access. Train schedules and fares are illustrative;
the app is not connected to live railway operators.

## Run locally

From PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
flask --app app run
```

The SQLite database and generated Flask secret key are stored in `instance\`.
New users can register as members. After reserving a seat, passengers pay at a
station counter. The booking stays pending until a staff member or admin
confirms receipt from the booking management page.

## Privileged accounts

Create the first administrator interactively; the command asks for the name,
email, and password and does not create a known default password:

```powershell
flask --app app bootstrap-admin
```

The bootstrap command refuses to run after an admin exists. To add further
privileged accounts, use `flask --app app create-user --role staff` or
`flask --app app create-user --role admin`. Admin passwords must be at least
12 characters; staff passwords must be at least 8 characters.

Members manage their own bookings. Staff can review bookings across passengers.
Admins can also create, update, and archive train services.

Booking and payment updates appear in the in-app notifications page; email
notifications are not configured. If a counter-paid booking is cancelled, the
passenger should contact station staff about any refund. Payment records from
older versions are retained; configured PayPal credentials are only needed to
complete refunds for those older online payments.

## Tests

```powershell
python -m unittest discover -s tests
```
