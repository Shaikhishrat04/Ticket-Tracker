# UK Train Ticket Tracker

This Flask application demonstrates UK train search, seat reservations, booking
management, role-based access, and optional PayPal checkout. Train schedules and
fares are illustrative; the app is not connected to live railway operators.

## Run locally

From PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
flask --app app run
```

The SQLite database and generated Flask secret key are stored in `instance\`.
New users can register as members. For local/demo use without PayPal credentials,
bookings are marked as unpaid demo bookings and no money is collected.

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

## PayPal sandbox or live checkout

Create PayPal REST API credentials and set them in the process environment.
Never commit credentials to the repository. PayPal return URLs require the
public HTTPS URL of the deployed app:

```powershell
$env:PAYPAL_CLIENT_ID = "your-client-id"
$env:PAYPAL_CLIENT_SECRET = "your-client-secret"
$env:PAYPAL_MODE = "sandbox"
$env:PUBLIC_BASE_URL = "https://your-public-host"
$env:SESSION_COOKIE_SECURE = "true"
flask --app app run
```

Use `PAYPAL_MODE=live` only with live credentials and a production HTTPS
deployment. The app creates and captures orders server-side, verifies the
captured GBP amount before confirming a ticket, and requests full refunds when
paid bookings are cancelled. Refunds reported as pending can be checked again
from the bookings page. Booking and payment updates appear in the in-app
notifications page; email notifications are not configured.

If either PayPal credential is provided but the configuration is incomplete,
new bookings are blocked rather than silently treated as paid. Without PayPal
credentials and in demo mode, the application clearly labels bookings as
unpaid sample bookings.

## Tests

```powershell
python -m unittest discover -s tests
```
