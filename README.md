# Ticket Tracker

## 1. Project Overview & Security Objectives

Ticket Tracker is a Flask web application for searching sample UK train
services, selecting seats, making bookings, and managing those bookings. It
also provides administration tools for maintaining the train-service
catalogue. The application is branded Northstar Rail in its pages.

This is a student project, not a live railway booking service. Train times and
fares are sample data and are not connected to train operators. New bookings
use a station-counter payment workflow: the booking remains pending until
staff or an admin records payment.

**Technologies used**

- Python and Flask for application routes and server-side logic.
- SQLite for users, train services, bookings, notifications, and login
  attempts.
- Jinja templates, HTML, CSS, and JavaScript for the web interface.
- Flask-WTF for CSRF protection, Werkzeug for password hashing, and Click
  through Flask's command-line interface.
- Python `unittest` and Flask's test client for automated tests.

**Security objectives**

- **Confidentiality:** keep password hashes and account details protected,
  and show standard users only their own bookings and notifications.
- **Integrity:** validate submitted data, restrict administrative actions,
  prevent duplicate active seat reservations, and retain booking history
  when bookings are cancelled.
- **Availability:** handle unavailable seats and invalid requests clearly.
  The local SQLite application is not designed or tested for high-traffic or
  highly available production service.
- **Access control:** distinguish admin, staff, and standard-user permissions
  and enforce privileged actions on the server.

## 2. Features & Role Privileges

In the table, **Standard User** corresponds to the application's `member`
role. The application also has a `staff` role: staff can view and manage
bookings across passengers and confirm counter payments, but cannot administer
train services.

| Feature / Capability | Admin | Standard User |
|---|---:|---:|
| Sign in and log out | Yes | Yes |
| Search and view active train services | Yes | Yes |
| Create a booking and choose an available seat | Yes | Yes |
| View bookings |  All bookings |  Own bookings |
| Edit a booking |  Any booking |  Own bookings |
| Cancel a booking |  Any booking |  Own bookings |
| View passenger details for other bookings | Yes | — |
| Confirm station-counter payment | Yes | — |
| Create and update train services | Yes | — |
| Delete a train service without booking history | Yes | — |
| Archive a train service with booking history | Yes | — |
| Delete own account | — | Yes |
| Manage user accounts through a web page | — | — |
| Access train-administration pages | Yes | — |

Booking cancellation preserves the booking record; there is no permanent
booking-delete feature. A train service with booking history is archived
instead of permanently deleted. Users can register as standard members.
Members can delete their own account from the dashboard. Their profile details
are anonymized and sign-in is disabled, while booking and notification history is
retained with the account anonymized. Admin and staff accounts cannot self-delete.
There is no web-based user-management page; privileged accounts are provisioned
through Flask CLI commands.

## 3. Repository Structure

The following is the project source structure. `instance/`, `venv/`, and
Python cache directories are generated locally and ignored by Git.

```text
Ticket-Tracker/
├── .gitignore
├── README.md
├── app.py
├── requirements.txt
├── instance/                       # Local runtime data; do not commit
│   ├── secret_key                  # Generated if SECRET_KEY is not configured
│   └── ticket_tracker.db           # SQLite database
├── static/
│   ├── css/
│   │   └── style.css
│   ├── img/
│   │   ├── favicon.svg
│   │   └── rail-journey.svg
│   └── js/
│       └── ui.js
├── templates/
│   ├── _icons.html
│   ├── _seat_map.html
│   ├── admin_trains.html
│   ├── base.html
│   ├── bookings.html
│   ├── confirm_booking.html
│   ├── dashboard.html
│   ├── delete_account.html
│   ├── edit_booking.html
│   ├── edit_train.html
│   ├── login.html
│   ├── notifications.html
│   ├── register.html
│   └── trains.html
├── tests/
│   └── test_app.py
└── venv/                            # Local virtual environment; ignored
```

Important files and folders:

- `app.py` defines the Flask application, SQLite schema and initialization,
  seeded sample train services, route handlers, validation, and CLI commands.
- `instance/ticket_tracker.db` is created and initialized when Flask imports
  the application. It contains `users`, `trains`, `bookings`,
  `notifications`, and `login_attempts` tables.
- `instance/secret_key` stores a generated Flask secret when `SECRET_KEY` is
  not supplied through the environment.
- `templates/` contains the Jinja pages and reusable page/seat components.
- `templates/delete_account.html` provides the confirmation form for member
  account deletion.
- `static/` contains the stylesheet, small UI script, and SVG images.
- `tests/test_app.py` contains the automated test suite.
- `requirements.txt` lists the Python packages used by the app.
- `.gitignore` excludes the local virtual environment, database files,
  `instance/`, `.env`, and Python cache files.

## 4. Setup & Installation Instructions

The following commands use Windows PowerShell.

1. **Clone the repository:**

   ```powershell
   git clone https://github.com/Shaikhishrat04/Ticket-Tracker.git
   cd Ticket-Tracker
   ```

2. **Open the project in VS Code:**

   ```powershell
   code .
   ```

3. **Create a virtual environment:**

   ```powershell
   py -m venv venv
   ```

4. **Activate it in PowerShell:**

   ```powershell
   .\venv\Scripts\Activate.ps1
   ```

5. **Install dependencies:**

   ```powershell
   python -m pip install -r requirements.txt
   ```

6. **Initialize the database and create an admin account:**

   There is no separate database initialization command. `app.py` calls
   `init_db()` when Flask imports the app, creating the SQLite database and
   sample train services if needed. On a fresh database, create the first
   administrator interactively:

   ```powershell
   flask --app app bootstrap-admin
   ```

   The command asks for the account details and password. It does not use a
   built-in default password.

7. **Run the Flask development server:**

   ```powershell
   flask --app app run
   ```

8. **Open the website** at [http://127.0.0.1:5000](http://127.0.0.1:5000).

Use the Flask development server for local development only. Production
deployment requires an appropriate WSGI server and HTTPS configuration.

## 5. Usage Guide & Demo Credentials

### Admin

1. Create the first admin with `flask --app app bootstrap-admin`, or create an
   additional privileged account with
   `flask --app app create-user --role admin`.
2. Sign in with the email address and password supplied to the CLI.
3. Use **Manage** to create, edit, archive, or delete train services.
4. Use booking management to review bookings across passengers, edit or cancel
   bookings, and confirm station-counter payments.

Admin passwords must be at least 12 characters. The CLI can also create a
staff account with `flask --app app create-user --role staff`; staff passwords
must be at least 8 characters.

### Standard User

1. Create an account from the registration page, then sign in with its email
   address and password.
2. Search train services, select an available seat, review the fare, and
   confirm the booking.
3. Pay at the station counter. The booking stays pending until staff or an
   admin confirms receipt.
4. View, edit, or cancel your own bookings and view your notifications.
5. From the dashboard, choose **Delete account** to remove your profile.
   Confirm with your current password and the checkbox. Booking and notification
   history is kept with identifying account details anonymized; deletion is
   irreversible.

Standard-user passwords must be at least 8 characters and include at least
one special character. Staff passwords must meet the same minimum; admin
passwords must be at least 12 characters and include a special character.
Registration names allow Unicode letters, spaces, apostrophes, and hyphens,
but not numbers. Email addresses receive basic syntax validation; digits are
allowed in valid addresses.

The phone number on registration is optional. If supplied, it must be exactly
11 digits beginning with `0` (for example, `07700900123`). The application
checks the format, not ownership or whether the number is active.

### Demo credentials

No fixed demo username or password is included in the source or seeded into a
fresh database. Use the bootstrap command above to create a local admin
account. Do not publish credentials from a local database.

## 6. Security Improvements & Defensive Controls

| Security Control | Purpose | Implementation Status |
|---|---|---|
| Password hashing | Avoid storing account passwords in plain text. | **Implemented** — Werkzeug password hashing is used when accounts are created and checked at login. |
| SQL injection prevention | Keep submitted values separate from SQL commands. | **Implemented** — SQLite queries use bound parameters for values. |
| Role-based access control | Restrict administrative and staff actions. | **Implemented** — `admin`, `staff`, and `member` roles are checked server-side. |
| User ownership checks | Stop members from viewing or changing another member's bookings. | **Implemented** — member booking queries are scoped to the signed-in user; staff/admin have broader booking access. |
| Account deletion | Let members remove personal profile data without breaking booking records. | **Implemented** — member deletion requires the current password and explicit confirmation; profile details are anonymized, login is disabled, login-attempt records are removed, and existing sessions are rejected. Booking and notification history is retained. |
| Session security | Protect authenticated session data. | **Partially implemented** — a generated or environment-provided secret key is used; cookies are `HttpOnly` and `SameSite=Lax`. `Secure` depends on deployment configuration and can default to false. No explicit idle timeout is configured. |
| Input validation | Reject malformed or out-of-range data. | **Partially implemented** — server checks names, email syntax, dates, seat numbers, fares, UK phone format, password length, and a password special character. Email validation is not a complete standards parser; phone ownership and account email are not verified. |
| CSRF protection | Prevent forged form submissions from other sites. | **Implemented** — Flask-WTF CSRF protection is enabled and forms include CSRF tokens. |
| XSS prevention | Escape user-provided content in HTML pages. | **Implemented** — Flask/Jinja template auto-escaping is used; avoid marking user content as safe HTML. |
| Request-size limit | Limit oversized request bodies. | **Implemented** — Flask request size is capped at 1 MB. |
| Brute-force protection | Slow repeated password guessing. | **Partially implemented** — login failures are limited to five attempts in a 15-minute window by email or IP. This is not general rate limiting for all routes. |
| Database integrity | Preserve valid relationships and unique active seat reservations. | **Partially implemented** — database constraints and a unique active-seat index are defined. SQLite foreign-key enforcement is enabled on initialization and selected write connections, rather than through a shared connection helper. |
| Secure error handling | Avoid disclosing sensitive details when requests fail. | **Partially implemented** — login errors are generic and form errors are user-facing; there is no custom production error-handling or monitoring setup in the repository. |
| Audit logging | Record security-sensitive changes for later review. | **Not implemented / Future improvement** — login attempts are stored, but there is no general audit trail for admin actions or account changes. |
| MFA and account recovery | Add stronger protection and safe recovery for accounts. | **Not implemented / Future improvement** — no multi-factor authentication, email verification, or password-reset flow is present. |
| Dependency auditing | Identify vulnerable third-party packages. | **Not implemented / Future improvement** — dependencies are listed in `requirements.txt`; no lock file or automated dependency audit is configured in the repository. |

For production, configure HTTPS and set `SESSION_COOKIE_SECURE=true`. Protect
the SQLite database and generated secret key from public access, keep
credentials out of Git, and use a production WSGI server. The app does not
provide high availability, encrypted database backups, or security alerting.

## 7. Testing Process

Run the test suite from the repository root with the virtual environment
active:

```powershell
python -m unittest discover -s tests
```

**Latest verified result:** 25 tests passed. The tests use Python `unittest`,
Flask's test client, and temporary SQLite databases. Most test cases disable
CSRF to simplify form submission; a dedicated test enables it and verifies
that mutation requests without tokens are rejected.

| Test area | Current coverage | Result |
|---|---|---|
| Unsuccessful login and repeated-failure throttling | `test_login_throttles_repeated_failures` | Passed |
| Successful login | No dedicated successful-login test was found. | Planned |
| Admin access and privileges | Role separation and admin train-service CRUD tests. | Passed |
| Standard-user access and ownership | Own-booking access and cross-user edit/cancel restrictions. | Passed |
| Create, view, edit, and cancel bookings | Booking lifecycle and seat-release test. Cancellation preserves the record; permanent booking deletion is not implemented. | Passed for implemented lifecycle |
| Create, update, and delete/archive train services | Admin train-service CRUD and history-preserving archive test. | Passed |
| Invalid input and unauthorized actions | Phone validation, role restrictions, CSRF rejection, duplicate seat booking, and payment validation tests. | Passed |

The automated suite is not a substitute for browser-based accessibility
testing, penetration testing, load testing, or production deployment review.

## 8. References & Credits

- [Python documentation](https://docs.python.org/3/)
- [Flask documentation](https://flask.palletsprojects.com/)
- [Flask-WTF CSRF documentation](https://flask-wtf.readthedocs.io/en/1.2.x/csrf/)
- [Werkzeug password hashing utilities](https://werkzeug.palletsprojects.com/en/stable/utils/#werkzeug.security.generate_password_hash)
- [SQLite documentation](https://www.sqlite.org/docs.html)
- [OWASP SQL Injection Prevention Cheat Sheet](https://cheatsheetseries.owasp.org/cheatsheets/SQL_Injection_Prevention_Cheat_Sheet.html) 
