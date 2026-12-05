import base64
import json
import os
import secrets
import sqlite3
import time
import unicodedata
import urllib.error
from urllib.parse import quote, urlparse
from urllib.request import Request, urlopen
from contextlib import closing
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from functools import wraps

import click
from flask import Flask, abort, flash, redirect, render_template, request, session, url_for
from flask_wtf.csrf import CSRFProtect
from werkzeug.security import check_password_hash, generate_password_hash

app = Flask(__name__)
app.config["DATABASE"] = os.path.join(app.instance_path, "ticket_tracker.db")
app.config["MAX_CONTENT_LENGTH"] = 1024 * 1024
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_SECURE"] = (
    os.environ.get(
        "SESSION_COOKIE_SECURE",
        "true"
        if os.environ.get("PUBLIC_BASE_URL", "").lower().startswith("https://")
        else "false",
    ).strip().lower()
    == "true"
)
app.config["PAYPAL_CLIENT_ID"] = os.environ.get("PAYPAL_CLIENT_ID", "").strip()
app.config["PAYPAL_CLIENT_SECRET"] = os.environ.get(
    "PAYPAL_CLIENT_SECRET", ""
).strip()
app.config["PAYPAL_MODE"] = os.environ.get("PAYPAL_MODE", "sandbox").strip().lower()
app.config["PUBLIC_BASE_URL"] = os.environ.get(
    "PUBLIC_BASE_URL", ""
).strip().rstrip("/")


def load_secret_key():
    secret_key = os.environ.get("SECRET_KEY")
    if secret_key:
        return secret_key

    os.makedirs(app.instance_path, exist_ok=True)
    key_path = os.path.join(app.instance_path, "secret_key")
    try:
        with open(key_path, "r", encoding="utf-8") as key_file:
            return key_file.read()
    except FileNotFoundError:
        secret_key = secrets.token_hex(32)
        try:
            with open(key_path, "x", encoding="utf-8") as key_file:
                key_file.write(secret_key)
            return secret_key
        except FileExistsError:
            with open(key_path, "r", encoding="utf-8") as key_file:
                return key_file.read()


app.config["SECRET_KEY"] = load_secret_key()
CSRFProtect(app)


@app.before_request
def refresh_authenticated_user_role():
    user_id = session.get("user_id")
    if user_id is None:
        return

    with closing(sqlite3.connect(app.config["DATABASE"])) as db:
        user = db.execute(
            "SELECT role, deleted_at FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
    if user is None or user[1] is not None:
        session.clear()
        return
    session["user_role"] = user[0]


class PayPalError(Exception):
    pass


def init_db():
    os.makedirs(app.instance_path, exist_ok=True)
    with closing(sqlite3.connect(app.config["DATABASE"])) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                full_name TEXT NOT NULL,
                email TEXT NOT NULL UNIQUE COLLATE NOCASE,
                phone TEXT,
                role TEXT NOT NULL DEFAULT 'member'
                    CHECK (role IN ('admin', 'staff', 'member')),
                password_hash TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                deleted_at TEXT
            )
            """
        )
        columns = {
            row["name"]
            for row in db.execute("PRAGMA table_info(users)").fetchall()
        }
        if "full_name" not in columns:
            db.execute(
                "ALTER TABLE users ADD COLUMN full_name TEXT NOT NULL DEFAULT ''"
            )
        if "phone" not in columns:
            db.execute("ALTER TABLE users ADD COLUMN phone TEXT")
        if "role" not in columns:
            db.execute(
                """
                ALTER TABLE users ADD COLUMN role TEXT NOT NULL DEFAULT 'member'
                    CHECK (role IN ('admin', 'staff', 'member'))
                """
            )
        if "deleted_at" not in columns:
            db.execute("ALTER TABLE users ADD COLUMN deleted_at TEXT")
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS trains (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                origin TEXT NOT NULL,
                destination TEXT NOT NULL,
                departure_time TEXT NOT NULL,
                arrival_time TEXT NOT NULL,
                total_seats INTEGER NOT NULL CHECK (total_seats > 0),
                fare_pence INTEGER NOT NULL DEFAULT 0 CHECK (fare_pence >= 0),
                active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
                UNIQUE (name, origin, destination)
            )
            """
        )
        train_columns = {
            row["name"] for row in db.execute("PRAGMA table_info(trains)").fetchall()
        }
        if "fare_pence" not in train_columns:
            db.execute(
                "ALTER TABLE trains ADD COLUMN fare_pence INTEGER NOT NULL DEFAULT 0"
            )
        if "active" not in train_columns:
            db.execute(
                "ALTER TABLE trains ADD COLUMN active INTEGER NOT NULL DEFAULT 1"
            )
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS bookings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL REFERENCES users(id),
                train_id INTEGER NOT NULL REFERENCES trains(id),
                journey_date TEXT NOT NULL,
                seat_number INTEGER NOT NULL CHECK (seat_number > 0),
                fare_pence INTEGER NOT NULL DEFAULT 0 CHECK (fare_pence >= 0),
                status TEXT NOT NULL DEFAULT 'booked'
                    CHECK (status IN ('booked', 'cancelled')),
                booked_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                cancelled_at TEXT,
                payment_status TEXT NOT NULL DEFAULT 'not_required'
                    CHECK (payment_status IN (
                        'not_required', 'pending', 'processing', 'paid',
                        'failed', 'cancelled', 'refund_pending', 'refund_failed',
                        'refunded'
                    )),
                payment_method TEXT,
                paypal_order_id TEXT,
                paypal_approval_url TEXT,
                paypal_capture_id TEXT,
                paypal_refund_id TEXT
            )
            """
        )
        booking_columns = {
            row["name"]
            for row in db.execute("PRAGMA table_info(bookings)").fetchall()
        }
        if "fare_pence" not in booking_columns:
            db.execute(
                "ALTER TABLE bookings ADD COLUMN fare_pence INTEGER NOT NULL DEFAULT 0"
            )
        if "payment_status" not in booking_columns:
            db.execute(
                """
                ALTER TABLE bookings ADD COLUMN payment_status TEXT NOT NULL
                    DEFAULT 'not_required'
                """
            )
        if "payment_method" not in booking_columns:
            db.execute("ALTER TABLE bookings ADD COLUMN payment_method TEXT")
        for column in (
            "paypal_order_id",
            "paypal_approval_url",
            "paypal_capture_id",
            "paypal_refund_id",
        ):
            if column not in booking_columns:
                db.execute(
                    "ALTER TABLE bookings ADD COLUMN {} TEXT".format(column)
                )
        db.execute(
            """
            UPDATE bookings SET payment_method = 'paypal'
            WHERE payment_method IS NULL AND paypal_order_id IS NOT NULL
            """
        )
        db.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS unique_active_train_seat
            ON bookings (train_id, journey_date, seat_number)
            WHERE status = 'booked'
            """
        )
        db.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS unique_paypal_order_id
            ON bookings (paypal_order_id)
            WHERE paypal_order_id IS NOT NULL
            """
        )
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS notifications (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL REFERENCES users(id),
                booking_id INTEGER REFERENCES bookings(id) ON DELETE SET NULL,
                message TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                read_at TEXT
            )
            """
        )
        db.execute(
            """
            CREATE INDEX IF NOT EXISTS notifications_by_user
            ON notifications (user_id, created_at DESC)
            """
        )
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS login_attempts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                email TEXT NOT NULL,
                ip_address TEXT NOT NULL,
                attempted_at INTEGER NOT NULL
            )
            """
        )
        db.execute(
            """
            CREATE INDEX IF NOT EXISTS login_attempts_by_identity
            ON login_attempts (email, ip_address, attempted_at)
            """
        )
        db.executemany(
            """
            UPDATE trains SET active = 0
            WHERE name IN (?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    "Rajdhani Express",
                    "Deccan Queen",
                    "Shatabdi Express",
                    "Coromandel Express",
                    "Golden Temple Mail",
                    "Vande Bharat Express",
                ),
            ],
        )
        db.executemany(
            """
            INSERT OR IGNORE INTO trains
                (name, origin, destination, departure_time, arrival_time,
                 total_seats, fare_pence, active)
            VALUES (?, ?, ?, ?, ?, ?, ?, 1)
            """,
            [
                (
                    "LNER Azuma",
                    "London King's Cross",
                    "York",
                    "08:00",
                    "09:51",
                    30,
                    4950,
                ),
                (
                    "LNER Azuma",
                    "London King's Cross",
                    "Newcastle",
                    "09:00",
                    "11:52",
                    30,
                    7800,
                ),
                (
                    "Avanti West Coast Pendolino",
                    "London Euston",
                    "Birmingham New Street",
                    "08:23",
                    "09:45",
                    30,
                    3500,
                ),
                (
                    "Avanti West Coast Pendolino",
                    "London Euston",
                    "Manchester Piccadilly",
                    "09:00",
                    "11:08",
                    30,
                    6900,
                ),
                (
                    "GWR Intercity Express",
                    "London Paddington",
                    "Bath Spa",
                    "08:30",
                    "09:45",
                    30,
                    3200,
                ),
                (
                    "ScotRail Express",
                    "Edinburgh Waverley",
                    "Glasgow Queen Street",
                    "10:00",
                    "11:25",
                    30,
                    1850,
                ),
            ],
        )
        db.execute(
            "UPDATE trains SET total_seats = 30 WHERE active = 1 AND total_seats = 40"
        )
        db.commit()


def find_user_by_email(email):
    with closing(sqlite3.connect(app.config["DATABASE"])) as db:
        db.row_factory = sqlite3.Row
        return db.execute(
            """
            SELECT id, full_name, email, phone, role, password_hash
            FROM users WHERE email = ? AND deleted_at IS NULL
            """,
            (email,),
        ).fetchone()


def insert_user(full_name, email, phone, role, password):
    with closing(sqlite3.connect(app.config["DATABASE"])) as db:
        db.execute(
            """
            INSERT INTO users (full_name, email, phone, role, password_hash)
            VALUES (?, ?, ?, ?, ?)
            """,
            (full_name, email, phone, role, generate_password_hash(password)),
        )
        db.commit()


def is_valid_person_name(full_name):
    allowed_separators = " '-\u2019"
    return (
        bool(full_name)
        and len(full_name) <= 120
        and any(character.isalpha() for character in full_name)
        and all(
            character.isalpha()
            or unicodedata.category(character).startswith("M")
            or character in allowed_separators
            for character in full_name
        )
    )


def is_valid_email_address(email):
    if len(email) > 254 or email.count("@") != 1:
        return False

    local_part, domain = email.rsplit("@", 1)
    allowed_local_characters = (
        "abcdefghijklmnopqrstuvwxyz"
        "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
        "0123456789.!#$%&'*+/=?^_`{|}~-"
    )
    if (
        not local_part
        or len(local_part) > 64
        or local_part.startswith(".")
        or local_part.endswith(".")
        or ".." in local_part
        or any(character not in allowed_local_characters for character in local_part)
    ):
        return False

    domain_labels = domain.split(".")
    if len(domain_labels) < 2:
        return False
    return all(
        label
        and len(label) <= 63
        and label.isascii()
        and label[0].isalnum()
        and label[-1].isalnum()
        and all(character.isalnum() or character == "-" for character in label)
        for label in domain_labels
    )


def has_password_special_character(password):
    return any(
        not character.isalnum() and not character.isspace()
        for character in password
    )


def is_valid_uk_phone_number(phone):
    return (
        len(phone) == 11
        and phone.startswith("0")
        and phone.isascii()
        and phone.isdigit()
    )


def add_notification(user_id, message, booking_id=None):
    with closing(sqlite3.connect(app.config["DATABASE"])) as db:
        db.execute(
            """
            INSERT INTO notifications (user_id, booking_id, message)
            VALUES (?, ?, ?)
            """,
            (user_id, booking_id, message),
        )
        db.commit()


def login_attempts_limited(email, ip_address):
    now = int(time.time())
    window_start = now - 900
    with closing(sqlite3.connect(app.config["DATABASE"])) as db:
        db.execute(
            "DELETE FROM login_attempts WHERE attempted_at < ?",
            (window_start,),
        )
        attempts = db.execute(
            """
            SELECT COUNT(*) FROM login_attempts
            WHERE attempted_at >= ?
              AND (email = ? OR ip_address = ?)
            """,
            (window_start, email, ip_address),
        ).fetchone()[0]
        db.commit()
    return attempts >= 5


def record_login_failure(email, ip_address):
    with closing(sqlite3.connect(app.config["DATABASE"])) as db:
        db.execute(
            """
            INSERT INTO login_attempts (email, ip_address, attempted_at)
            VALUES (?, ?, ?)
            """,
            (email, ip_address, int(time.time())),
        )
        db.commit()


def clear_login_failures(email):
    with closing(sqlite3.connect(app.config["DATABASE"])) as db:
        db.execute("DELETE FROM login_attempts WHERE email = ?", (email,))
        db.commit()


def paypal_is_configured():
    return bool(
        app.config.get("PAYPAL_CLIENT_ID")
        and app.config.get("PAYPAL_CLIENT_SECRET")
        and app.config.get("PAYPAL_MODE") in ("sandbox", "live")
    )


def paypal_setup_requested():
    return bool(
        app.config.get("PAYPAL_CLIENT_ID")
        or app.config.get("PAYPAL_CLIENT_SECRET")
        or app.config.get("PAYPAL_MODE") != "sandbox"
    )


def paypal_api_base():
    mode = app.config.get("PAYPAL_MODE")
    if mode == "sandbox":
        return "https://api-m.sandbox.paypal.com"
    if mode == "live":
        return "https://api-m.paypal.com"
    raise PayPalError("PayPal mode must be set to sandbox or live.")


def paypal_json_response(request_object):
    try:
        with urlopen(request_object, timeout=15) as response:
            result = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        raise PayPalError(
            "PayPal returned an HTTP {} response.".format(error.code)
        ) from error
    except urllib.error.URLError as error:
        raise PayPalError("Could not connect to PayPal.") from error
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise PayPalError("PayPal returned an invalid response.") from error
    if not isinstance(result, dict):
        raise PayPalError("PayPal returned an invalid response.")
    return result


def paypal_access_token():
    if not paypal_is_configured():
        raise PayPalError(
            "PayPal credentials or a valid PayPal mode are not configured."
        )
    credentials = "{}:{}".format(
        app.config["PAYPAL_CLIENT_ID"],
        app.config["PAYPAL_CLIENT_SECRET"],
    ).encode("utf-8")
    request_object = Request(
        paypal_api_base() + "/v1/oauth2/token",
        data=b"grant_type=client_credentials",
        headers={
            "Authorization": "Basic {}".format(
                base64.b64encode(credentials).decode("ascii")
            ),
            "Content-Type": "application/x-www-form-urlencoded",
        },
        method="POST",
    )
    result = paypal_json_response(request_object)
    access_token = result.get("access_token")
    if not access_token:
        raise PayPalError("PayPal did not provide an access token.")
    return access_token


def paypal_api_request(method, path, payload=None, request_id=None):
    body = None if payload is None else json.dumps(payload).encode("utf-8")
    headers = {
        "Authorization": "Bearer {}".format(paypal_access_token()),
        "Content-Type": "application/json",
    }
    if request_id:
        headers["PayPal-Request-Id"] = request_id
    request_object = Request(
        paypal_api_base() + path,
        data=body,
        headers=headers,
        method=method,
    )
    return paypal_json_response(request_object)


def public_url(endpoint, **values):
    configured_base = app.config.get("PUBLIC_BASE_URL", "")
    try:
        parsed_base = urlparse(configured_base)
    except ValueError as error:
        raise PayPalError(
            "Set PUBLIC_BASE_URL to the public HTTPS address of this app."
        ) from error
    if (
        parsed_base.scheme != "https"
        or not parsed_base.hostname
        or parsed_base.username
        or parsed_base.password
        or parsed_base.query
        or parsed_base.fragment
    ):
        raise PayPalError(
            "Set PUBLIC_BASE_URL to the public HTTPS address of this app."
        )
    return configured_base.rstrip("/") + url_for(endpoint, **values)


def paypal_checkout_is_available():
    if not paypal_is_configured():
        return False
    try:
        public_url("paypal_success")
    except PayPalError:
        return False
    return True


def create_paypal_order(booking):
    amount = "{:.2f}".format(Decimal(booking["fare_pence"]) / 100)
    result = paypal_api_request(
        "POST",
        "/v2/checkout/orders",
        {
            "intent": "CAPTURE",
            "purchase_units": [
                {
                    "reference_id": str(booking["id"]),
                    "custom_id": str(booking["id"]),
                    "description": "{}: {} to {}".format(
                        booking["train_name"],
                        booking["origin"],
                        booking["destination"],
                    ),
                    "amount": {"currency_code": "GBP", "value": amount},
                }
            ],
            "application_context": {
                "return_url": public_url("paypal_success"),
                "cancel_url": public_url(
                    "paypal_cancel", booking_id=booking["id"]
                ),
                "user_action": "PAY_NOW",
            },
        },
        request_id="booking-{}".format(booking["id"]),
    )
    order_id = result.get("id")
    links = result.get("links", [])
    if not isinstance(links, list):
        raise PayPalError("PayPal returned invalid checkout details.")
    approval_url = next(
        (
            link.get("href")
            for link in links
            if isinstance(link, dict) and link.get("rel") == "approve"
        ),
        None,
    )
    if (
        not isinstance(order_id, str)
        or not order_id
        or not valid_paypal_approval_url(approval_url)
    ):
        raise PayPalError("PayPal returned invalid checkout details.")
    return order_id, approval_url


def valid_paypal_approval_url(approval_url):
    expected_host = (
        "www.sandbox.paypal.com"
        if app.config.get("PAYPAL_MODE") == "sandbox"
        else "www.paypal.com"
    )
    try:
        parsed_url = urlparse(approval_url or "")
        port = parsed_url.port
    except (TypeError, ValueError):
        return False
    return (
        parsed_url.scheme == "https"
        and parsed_url.hostname == expected_host
        and port in (None, 443)
        and not parsed_url.username
        and not parsed_url.password
        and not parsed_url.fragment
    )


def verify_paypal_capture(result, booking):
    purchase_units = result.get("purchase_units", [])
    if result.get("status") != "COMPLETED" or not isinstance(purchase_units, list):
        return None
    for purchase_unit in purchase_units:
        if not isinstance(purchase_unit, dict):
            continue
        if purchase_unit.get("reference_id") != str(booking["id"]):
            continue
        payments = purchase_unit.get("payments", {})
        if not isinstance(payments, dict):
            continue
        captures = payments.get("captures", [])
        if not isinstance(captures, list):
            continue
        for capture in captures:
            if not isinstance(capture, dict):
                continue
            amount = capture.get("amount", {})
            if not isinstance(amount, dict):
                continue
            if (
                capture.get("status") == "COMPLETED"
                and amount.get("currency_code") == "GBP"
                and amount.get("value")
                == "{:.2f}".format(Decimal(booking["fare_pence"]) / 100)
                and capture.get("id")
            ):
                return capture["id"]
    return None


def valid_paypal_refund(result, booking, expected_refund_id=None):
    amount = result.get("amount", {})
    if not isinstance(amount, dict):
        return False
    return (
        isinstance(result.get("id"), str)
        and bool(result["id"])
        and (
            expected_refund_id is None
            or result["id"] == expected_refund_id
        )
        and result.get("capture_id") == booking["paypal_capture_id"]
        and amount.get("currency_code") == "GBP"
        and amount.get("value")
        == "{:.2f}".format(Decimal(booking["fare_pence"]) / 100)
    )


def set_booking_payment_state(
    booking_id,
    payment_status,
    booking_status=None,
    capture_id=None,
    refund_id=None,
):
    with closing(sqlite3.connect(app.config["DATABASE"])) as db:
        assignments = ["payment_status = ?"]
        parameters = [payment_status]
        if booking_status is not None:
            assignments.append("status = ?")
            parameters.append(booking_status)
            if booking_status == "cancelled":
                assignments.append("cancelled_at = CURRENT_TIMESTAMP")
        if capture_id is not None:
            assignments.append("paypal_capture_id = ?")
            parameters.append(capture_id)
        if refund_id is not None:
            assignments.append("paypal_refund_id = ?")
            parameters.append(refund_id)
        parameters.append(booking_id)
        db.execute(
            "UPDATE bookings SET {} WHERE id = ?".format(", ".join(assignments)),
            parameters,
        )
        db.commit()


def role_required(*allowed_roles):
    def decorator(view_function):
        @wraps(view_function)
        def wrapped_view(*args, **kwargs):
            if "user_id" not in session:
                return redirect(url_for("login"))
            if session.get("user_role") not in allowed_roles:
                abort(403)
            return view_function(*args, **kwargs)

        return wrapped_view

    return decorator


init_db()


@app.route("/", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        ip_address = request.remote_addr or "unknown"

        if len(email) > 254:
            flash("Email or password is incorrect.", "error")
        elif login_attempts_limited(email, ip_address):
            flash("Too many failed sign-in attempts. Try again in 15 minutes.", "error")
        else:
            user = find_user_by_email(email)
            if user and check_password_hash(user["password_hash"], password):
                clear_login_failures(email)
                session.clear()
                session["user_id"] = user["id"]
                session["user_email"] = user["email"]
                session["user_name"] = user["full_name"]
                session["user_phone"] = user["phone"]
                session["user_role"] = user["role"]
                return redirect(url_for("dashboard"))

            record_login_failure(email, ip_address)
            flash("Email or password is incorrect.", "error")

    return render_template("login.html")


@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        full_name = unicodedata.normalize(
            "NFC", request.form.get("full_name", "").strip()
        )
        email = request.form.get("email", "").strip().lower()
        phone = request.form.get("phone", "").strip() or None
        password = request.form.get("password", "")
        confirm_password = request.form.get("confirm_password", "")

        if not is_valid_person_name(full_name):
            flash(
                "Use letters, spaces, apostrophes, or hyphens for your name "
                "(up to 120 characters).",
                "error",
            )
        elif not is_valid_email_address(email):
            flash("Enter a valid email address.", "error")
        elif phone and len(phone) > 11:
            flash("Phone number must be 11 characters or fewer.", "error")
        elif phone and not is_valid_uk_phone_number(phone):
            flash(
                "Enter an 11-digit UK phone number beginning with 0.",
                "error",
            )
        elif len(password) < 8:
            flash("Your password must be at least 8 characters.", "error")
        elif not has_password_special_character(password):
            flash(
                "Your password must contain at least one special character.",
                "error",
            )
        elif password != confirm_password:
            flash("The passwords do not match.", "error")
        else:
            try:
                insert_user(full_name, email, phone, "member", password)
            except sqlite3.IntegrityError:
                flash("An account with that email already exists.", "error")
            else:
                flash("Account created. You can now log in.", "success")
                return redirect(url_for("login"))

    return render_template("register.html")


@app.cli.command("create-user")
@click.option(
    "--role",
    type=click.Choice(["admin", "staff"], case_sensitive=False),
    required=True,
    help="Account role to create.",
)
def create_user_command(role):
    """Create an admin or staff account from the command line."""
    full_name = unicodedata.normalize("NFC", click.prompt("Full name").strip())
    email = click.prompt("Email address").strip().lower()
    phone = click.prompt("Phone number (optional)", default="", show_default=False)
    password = click.prompt(
        "Password", hide_input=True, confirmation_prompt=True
    )

    if not is_valid_person_name(full_name):
        raise click.ClickException(
            "Use letters, spaces, apostrophes, or hyphens for the full name "
            "(up to 120 characters)."
        )
    if not is_valid_email_address(email):
        raise click.ClickException("Enter a valid email address.")
    if len(phone) > 11:
        raise click.ClickException("Phone number must be 11 characters or fewer.")
    if phone and not is_valid_uk_phone_number(phone):
        raise click.ClickException(
            "Enter an 11-digit UK phone number beginning with 0."
        )
    minimum_password_length = 12 if role.lower() == "admin" else 8
    if len(password) < minimum_password_length:
        raise click.ClickException(
            "Password must be at least {} characters.".format(
                minimum_password_length
            )
        )
    if not has_password_special_character(password):
        raise click.ClickException(
            "Password must contain at least one special character."
        )

    try:
        insert_user(full_name, email, phone or None, role.lower(), password)
    except sqlite3.IntegrityError:
        raise click.ClickException("An account with that email already exists.")

    click.echo("{} account created for {}.".format(role.lower(), email))


@app.cli.command("bootstrap-admin")
def bootstrap_admin_command():
    """Create the first admin interactively without a built-in password."""
    with closing(sqlite3.connect(app.config["DATABASE"])) as db:
        admin_exists = db.execute(
            "SELECT 1 FROM users WHERE role = 'admin' LIMIT 1"
        ).fetchone()
    if admin_exists:
        raise click.ClickException(
            "An admin account already exists. Use create-user to add another."
        )

    full_name = unicodedata.normalize(
        "NFC", click.prompt("Admin full name").strip()
    )
    email = click.prompt("Admin email address").strip().lower()
    phone = click.prompt("Phone number (optional)", default="", show_default=False)
    password = click.prompt(
        "Admin password", hide_input=True, confirmation_prompt=True
    )
    if not is_valid_person_name(full_name):
        raise click.ClickException(
            "Use letters, spaces, apostrophes, or hyphens for the full name "
            "(up to 120 characters)."
        )
    if not is_valid_email_address(email):
        raise click.ClickException("Enter a valid email address.")
    if len(phone) > 11:
        raise click.ClickException("Phone number must be 11 characters or fewer.")
    if phone and not is_valid_uk_phone_number(phone):
        raise click.ClickException(
            "Enter an 11-digit UK phone number beginning with 0."
        )
    if len(password) < 12:
        raise click.ClickException("Admin password must be at least 12 characters.")
    if not has_password_special_character(password):
        raise click.ClickException(
            "Admin password must contain at least one special character."
        )

    try:
        with closing(sqlite3.connect(app.config["DATABASE"])) as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute(
                "SELECT 1 FROM users WHERE role = 'admin' LIMIT 1"
            ).fetchone():
                db.rollback()
                raise click.ClickException(
                    "An admin account already exists. Use create-user to add another."
                )
            db.execute(
                """
                INSERT INTO users (full_name, email, phone, role, password_hash)
                VALUES (?, ?, ?, 'admin', ?)
                """,
                (
                    full_name,
                    email,
                    phone or None,
                    generate_password_hash(password),
                ),
            )
            db.commit()
    except sqlite3.IntegrityError:
        raise click.ClickException("An account with that email already exists.")
    click.echo("Admin account created for {}.".format(email))


@app.route("/dashboard")
def dashboard():
    if "user_id" not in session:
        return redirect(url_for("login"))
    with closing(sqlite3.connect(app.config["DATABASE"])) as db:
        unread_notifications = db.execute(
            "SELECT COUNT(*) FROM notifications WHERE user_id = ? AND read_at IS NULL",
            (session["user_id"],),
        ).fetchone()[0]
    return render_template(
        "dashboard.html",
        full_name=session["user_name"],
        email=session["user_email"],
        phone=session.get("user_phone"),
        role=session["user_role"],
        can_manage_bookings=session["user_role"] in ("staff", "admin"),
        unread_notifications=unread_notifications,
    )


@app.route("/account/delete", methods=["GET", "POST"])
@role_required("member")
def delete_account():
    if request.method == "POST":
        if request.form.get("confirm_delete") != "yes":
            flash("Confirm that you want to delete your account.", "error")
            return render_template("delete_account.html")

        password = request.form.get("password", "")
        user_id = session["user_id"]
        with closing(sqlite3.connect(app.config["DATABASE"])) as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN IMMEDIATE")
            user = db.execute(
                """
                SELECT email, password_hash, deleted_at
                FROM users
                WHERE id = ? AND role = 'member'
                """,
                (user_id,),
            ).fetchone()
            if user is None or user["deleted_at"] is not None:
                db.rollback()
                session.clear()
                return redirect(url_for("login"))
            if not check_password_hash(user["password_hash"], password):
                db.rollback()
                flash("Your password is incorrect.", "error")
                return render_template("delete_account.html")

            anonymized_email = "deleted-user-{}-{}@invalid.local".format(
                user_id, secrets.token_hex(8)
            )
            db.execute(
                """
                UPDATE users
                SET full_name = 'Deleted account',
                    email = ?,
                    phone = NULL,
                    password_hash = ?,
                    deleted_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (
                    anonymized_email,
                    generate_password_hash(secrets.token_urlsafe(32)),
                    user_id,
                ),
            )
            db.execute(
                "DELETE FROM login_attempts WHERE email = ? COLLATE NOCASE",
                (user["email"],),
            )
            db.commit()

        session.clear()
        flash(
            "Your account has been deleted. Booking history has been retained "
            "with your personal details removed.",
            "success",
        )
        return redirect(url_for("login"))

    return render_template("delete_account.html")


@app.route("/notifications")
def notifications():
    if "user_id" not in session:
        return redirect(url_for("login"))
    with closing(sqlite3.connect(app.config["DATABASE"])) as db:
        db.row_factory = sqlite3.Row
        notification_rows = db.execute(
            """
            SELECT id, booking_id, message, created_at, read_at
            FROM notifications
            WHERE user_id = ?
            ORDER BY created_at DESC, id DESC
            """,
            (session["user_id"],),
        ).fetchall()
    return render_template("notifications.html", notifications=notification_rows)


@app.route("/notifications/<int:notification_id>/read", methods=["POST"])
def mark_notification_read(notification_id):
    if "user_id" not in session:
        return redirect(url_for("login"))
    with closing(sqlite3.connect(app.config["DATABASE"])) as db:
        db.execute(
            """
            UPDATE notifications SET read_at = CURRENT_TIMESTAMP
            WHERE id = ? AND user_id = ? AND read_at IS NULL
            """,
            (notification_id, session["user_id"]),
        )
        db.commit()
    return redirect(url_for("notifications"))


def parse_train_form(form, active_default=1):
    name = form.get("name", "").strip()
    origin = form.get("origin", "").strip()
    destination = form.get("destination", "").strip()
    departure_time = form.get("departure_time", "").strip()
    arrival_time = form.get("arrival_time", "").strip()
    try:
        total_seats = int(form.get("total_seats", ""))
        fare = Decimal(form.get("fare", "").strip())
    except (ValueError, InvalidOperation):
        return None, "Enter a valid seat count and fare."

    if not name or len(name) > 120:
        return None, "Train name is required and must be 120 characters or fewer."
    if (
        not origin
        or not destination
        or len(origin) > 120
        or len(destination) > 120
        or origin.casefold() == destination.casefold()
    ):
        return None, "Enter two different station names (up to 120 characters)."
    for value in (departure_time, arrival_time):
        try:
            if datetime.strptime(value, "%H:%M").strftime("%H:%M") != value:
                raise ValueError
        except ValueError:
            return None, "Enter departure and arrival times in 24-hour HH:MM format."
    if total_seats < 1 or total_seats > 30:
        return None, "Seat count must be between 1 and 30."
    if not fare.is_finite() or fare < 0 or fare > 10000:
        return None, "Fare must be between £0.00 and £10,000.00."
    if fare.as_tuple().exponent < -2:
        return None, "Fare can have no more than two decimal places."

    return {
        "name": name,
        "origin": origin,
        "destination": destination,
        "departure_time": departure_time,
        "arrival_time": arrival_time,
        "total_seats": total_seats,
        "fare_pence": int(fare * 100),
        "active": int(form.get("active", str(active_default)) == "1"),
    }, None


@app.route("/admin/trains", methods=["GET", "POST"])
@role_required("admin")
def manage_trains():
    if request.method == "POST":
        train, error = parse_train_form(request.form)
        if error:
            flash(error, "error")
        else:
            try:
                with closing(sqlite3.connect(app.config["DATABASE"])) as db:
                    db.execute(
                        """
                        INSERT INTO trains
                            (name, origin, destination, departure_time,
                             arrival_time, total_seats, fare_pence, active)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            train["name"],
                            train["origin"],
                            train["destination"],
                            train["departure_time"],
                            train["arrival_time"],
                            train["total_seats"],
                            train["fare_pence"],
                            train["active"],
                        ),
                    )
                    db.commit()
            except sqlite3.IntegrityError:
                flash("A train with that name and route already exists.", "error")
            else:
                flash("Train service created.", "success")
                return redirect(url_for("manage_trains"))

    with closing(sqlite3.connect(app.config["DATABASE"])) as db:
        db.row_factory = sqlite3.Row
        trains = db.execute(
            "SELECT * FROM trains ORDER BY active DESC, origin, departure_time"
        ).fetchall()
    return render_template(
        "admin_trains.html",
        trains=trains,
        form=request.form if request.method == "POST" else {},
    )


@app.route("/admin/trains/<int:train_id>/edit", methods=["GET", "POST"])
@role_required("admin")
def edit_train(train_id):
    with closing(sqlite3.connect(app.config["DATABASE"])) as db:
        db.row_factory = sqlite3.Row
        train = db.execute(
            "SELECT * FROM trains WHERE id = ?", (train_id,)
        ).fetchone()
    if not train:
        abort(404)

    if request.method == "POST":
        values, error = parse_train_form(request.form, active_default=0)
        if error:
            flash(error, "error")
            return render_template("edit_train.html", train=train, form=request.form)
        with closing(sqlite3.connect(app.config["DATABASE"])) as db:
            highest_booked_seat = db.execute(
                """
                SELECT MAX(seat_number) FROM bookings
                WHERE train_id = ? AND status = 'booked'
                """,
                (train_id,),
            ).fetchone()[0]
        if highest_booked_seat and values["total_seats"] < highest_booked_seat:
            flash(
                "Seat capacity cannot be lower than an already-booked seat.",
                "error",
            )
            return render_template("edit_train.html", train=train, form=request.form)
        try:
            with closing(sqlite3.connect(app.config["DATABASE"])) as db:
                db.execute(
                    """
                    UPDATE trains
                    SET name = ?, origin = ?, destination = ?,
                        departure_time = ?, arrival_time = ?,
                        total_seats = ?, fare_pence = ?, active = ?
                    WHERE id = ?
                    """,
                    (
                        values["name"],
                        values["origin"],
                        values["destination"],
                        values["departure_time"],
                        values["arrival_time"],
                        values["total_seats"],
                        values["fare_pence"],
                        values["active"],
                        train_id,
                    ),
                )
                db.commit()
        except sqlite3.IntegrityError:
            flash("A train with that name and route already exists.", "error")
            return render_template("edit_train.html", train=train, form=request.form)
        flash("Train service updated.", "success")
        return redirect(url_for("manage_trains"))

    return render_template("edit_train.html", train=train, form={})


@app.route("/admin/trains/<int:train_id>/delete", methods=["POST"])
@role_required("admin")
def delete_train(train_id):
    with closing(sqlite3.connect(app.config["DATABASE"])) as db:
        cursor = db.execute(
            """
            DELETE FROM trains
            WHERE id = ?
              AND NOT EXISTS (
                  SELECT 1 FROM bookings WHERE bookings.train_id = trains.id
              )
            """,
            (train_id,),
        )
        if cursor.rowcount:
            db.commit()
            flash("Train service deleted.", "success")
            return redirect(url_for("manage_trains"))

        cursor = db.execute(
            "UPDATE trains SET active = 0 WHERE id = ? AND active = 1",
            (train_id,),
        )
        db.commit()
    if cursor.rowcount:
        flash(
            "This train has bookings, so it was archived to preserve trip history.",
            "success",
        )
    else:
        flash("Train service not found or is already archived.", "error")
    return redirect(url_for("manage_trains"))


def parse_journey_date(value):
    try:
        journey_date = date.fromisoformat(value)
    except ValueError:
        return None
    if journey_date < date.today():
        return None
    return journey_date.isoformat()


def get_booking_for_current_user(booking_id):
    can_manage_bookings = session.get("user_role") in ("staff", "admin")
    with closing(sqlite3.connect(app.config["DATABASE"])) as db:
        db.row_factory = sqlite3.Row
        return db.execute(
            """
            SELECT bookings.*, trains.name AS train_name, trains.origin,
                   trains.destination, trains.departure_time, trains.arrival_time,
                   trains.total_seats, trains.active AS train_active,
                   users.full_name AS customer_name,
                   users.email AS customer_email
            FROM bookings
            JOIN trains ON trains.id = bookings.train_id
            JOIN users ON users.id = bookings.user_id
            WHERE bookings.id = ?
              AND (? = 1 OR bookings.user_id = ?)
            """,
            (booking_id, int(can_manage_bookings), session["user_id"]),
        ).fetchone()


def capture_paypal_booking(booking):
    if booking["payment_status"] == "pending":
        with closing(sqlite3.connect(app.config["DATABASE"])) as db:
            db.execute("BEGIN IMMEDIATE")
            cursor = db.execute(
                """
                UPDATE bookings SET payment_status = 'processing'
                WHERE id = ? AND status = 'booked' AND payment_status = 'pending'
                """,
                (booking["id"],),
            )
            db.commit()
        if cursor.rowcount != 1:
            flash(
                "Payment is already being checked. Refresh your bookings shortly.",
                "error",
            )
            return

    order_id = booking["paypal_order_id"]
    try:
        result = paypal_api_request(
            "POST",
            "/v2/checkout/orders/{}/capture".format(quote(order_id, safe="")),
            {},
            request_id="capture-{}".format(booking["id"]),
        )
    except (PayPalError, sqlite3.IntegrityError):
        flash(
            "PayPal could not confirm the capture yet. Your seat remains reserved; "
            "retry payment verification from My bookings.",
            "error",
        )
        return

    capture_id = (
        verify_paypal_capture(result, booking)
        if result.get("id") == order_id
        else None
    )
    if not capture_id:
        flash(
            "PayPal has not confirmed the expected payment. Your seat remains "
            "reserved; retry verification or contact staff.",
            "error",
        )
        return

    with closing(sqlite3.connect(app.config["DATABASE"])) as db:
        cursor = db.execute(
            """
            UPDATE bookings
            SET payment_status = 'paid', paypal_capture_id = ?
            WHERE id = ? AND status = 'booked' AND payment_status = 'processing'
            """,
            (capture_id, booking["id"]),
        )
        db.commit()
    if cursor.rowcount:
        add_notification(
            booking["user_id"],
            "PayPal payment was received and your booking is confirmed.",
            booking["id"],
        )
        flash("Payment confirmed. Your booking is complete.", "success")
    else:
        flash("Payment was received; staff will verify your booking status.", "error")


@app.route("/trains")
def trains():
    if "user_id" not in session:
        return redirect(url_for("login"))
    session.pop("pending_booking", None)

    today = date.today().isoformat()
    origin = request.args.get("origin", "").strip()
    destination = request.args.get("destination", "").strip()
    journey_date = request.args.get("journey_date", today)
    if parse_journey_date(journey_date) is None:
        flash("Choose today or a future travel date.", "error")
        journey_date = today

    with closing(sqlite3.connect(app.config["DATABASE"])) as db:
        db.row_factory = sqlite3.Row
        train_rows = db.execute(
            """
            SELECT * FROM trains
            WHERE active = 1
              AND (? = '' OR origin = ?)
              AND (? = '' OR destination = ?)
            ORDER BY departure_time, name
            """,
            (origin, origin, destination, destination),
        ).fetchall()
        locations = [
            row["location"]
            for row in db.execute(
                """
                SELECT origin AS location FROM trains WHERE active = 1
                UNION
                SELECT destination AS location FROM trains WHERE active = 1
                ORDER BY location
                """
            ).fetchall()
        ]
        booked_rows = db.execute(
            """
            SELECT bookings.train_id, bookings.seat_number FROM bookings
            JOIN trains ON trains.id = bookings.train_id
            WHERE bookings.journey_date = ?
              AND bookings.status = 'booked'
              AND trains.active = 1
            """,
            (journey_date,),
        ).fetchall()

    booked_seats = {}
    for row in booked_rows:
        booked_seats.setdefault(row["train_id"], set()).add(row["seat_number"])
    available_seats = {
        train["id"]: [
            seat_number
            for seat_number in range(1, train["total_seats"] + 1)
            if seat_number not in booked_seats.get(train["id"], set())
        ]
        for train in train_rows
    }
    return render_template(
        "trains.html",
        trains=train_rows,
        booked_seats=booked_seats,
        available_seats=available_seats,
        origin=origin,
        destination=destination,
        journey_date=journey_date,
        today=today,
        locations=locations,
    )


@app.route("/bookings/confirm", methods=["POST"])
def confirm_booking():
    if "user_id" not in session:
        return redirect(url_for("login"))

    journey_date = parse_journey_date(
        request.form.get("journey_date", "").strip()
    )
    try:
        train_id = int(request.form.get("train_id", ""))
        seat_number = int(request.form.get("seat_number", ""))
    except ValueError:
        flash("Choose a valid train and available seat.", "error")
        return redirect(url_for("trains"))

    if journey_date is None:
        flash("Choose today or a future travel date.", "error")
        return redirect(url_for("trains"))

    with closing(sqlite3.connect(app.config["DATABASE"])) as db:
        db.row_factory = sqlite3.Row
        train = db.execute(
            """
            SELECT id, name, origin, destination, departure_time,
                   arrival_time, total_seats, fare_pence
            FROM trains WHERE id = ? AND active = 1
            """,
            (train_id,),
        ).fetchone()
        if not train or seat_number < 1 or seat_number > train["total_seats"]:
            flash("Choose a valid train and available seat.", "error")
            return redirect(url_for("trains", journey_date=journey_date))
        existing_booking = db.execute(
            """
            SELECT 1 FROM bookings
            WHERE train_id = ? AND journey_date = ? AND seat_number = ?
              AND status = 'booked'
            """,
            (train_id, journey_date, seat_number),
        ).fetchone()

    if existing_booking:
        flash(
            "That seat has just been booked and is no longer available. "
            "Please choose another seat.",
            "error",
        )
        return redirect(
            url_for(
                "trains",
                origin=train["origin"],
                destination=train["destination"],
                journey_date=journey_date,
            )
        )

    session["pending_booking"] = {
        "train_id": train_id,
        "journey_date": journey_date,
        "seat_number": seat_number,
    }
    return render_template(
        "confirm_booking.html",
        train=train,
        journey_date=journey_date,
        seat_number=seat_number,
    )


@app.route("/bookings", methods=["GET", "POST"])
def bookings():
    if "user_id" not in session:
        return redirect(url_for("login"))

    if request.method == "POST":
        pending_booking = session.pop("pending_booking", None)
        journey_date = parse_journey_date(
            request.form.get("journey_date", "").strip()
        )
        try:
            train_id = int(request.form.get("train_id", ""))
            seat_number = int(request.form.get("seat_number", ""))
        except ValueError:
            flash("Choose a valid train and seat.", "error")
            return redirect(url_for("trains"))

        if journey_date is None:
            flash("Choose today or a future travel date.", "error")
            return redirect(url_for("trains"))
        if pending_booking != {
            "train_id": train_id,
            "journey_date": journey_date,
            "seat_number": seat_number,
        }:
            flash("Please review your journey and confirm before booking.", "error")
            return redirect(url_for("trains", journey_date=journey_date))

        payment_status = "pending"
        try:
            with closing(sqlite3.connect(app.config["DATABASE"])) as db:
                db.execute("PRAGMA foreign_keys = ON")
                db.execute("BEGIN IMMEDIATE")
                db.row_factory = sqlite3.Row
                train = db.execute(
                    """
                    SELECT name, total_seats, fare_pence, origin, destination
                    FROM trains
                    WHERE id = ? AND active = 1
                    """,
                    (train_id,),
                ).fetchone()
                if (
                    not train
                    or seat_number < 1
                    or seat_number > train["total_seats"]
                ):
                    db.rollback()
                    flash("Choose a valid train and available seat.", "error")
                    return redirect(url_for("trains", journey_date=journey_date))
                db.execute(
                    """
                    INSERT INTO bookings
                        (user_id, train_id, journey_date, seat_number,
                         fare_pence, payment_status, payment_method)
                    VALUES (?, ?, ?, ?, ?, ?, 'counter')
                    """,
                    (
                        session["user_id"],
                        train_id,
                        journey_date,
                        seat_number,
                        train["fare_pence"],
                        payment_status,
                    ),
                )
                booking_id = db.execute("SELECT last_insert_rowid()").fetchone()[0]
                db.commit()
        except sqlite3.IntegrityError:
            flash(
                "That seat is not available because it has already been booked. "
                "Please choose another seat.",
                "error",
            )
            return redirect(
                url_for(
                    "trains",
                    origin=train["origin"],
                    destination=train["destination"],
                    journey_date=journey_date,
                )
            )

        add_notification(
            session["user_id"],
            "Your seat is reserved. Pay at the station counter; staff will confirm "
            "your payment.",
            booking_id,
        )
        flash(
            "Your seat is reserved. Please pay at the station counter.",
            "success",
        )
        return redirect(url_for("bookings"))

    can_manage_bookings = session.get("user_role") in ("staff", "admin")
    with closing(sqlite3.connect(app.config["DATABASE"])) as db:
        db.row_factory = sqlite3.Row
        booking_rows = db.execute(
            """
            SELECT bookings.id, bookings.user_id, bookings.journey_date,
                   bookings.seat_number,
                   bookings.fare_pence, bookings.status, bookings.booked_at,
                   bookings.cancelled_at, bookings.payment_status,
                   bookings.payment_method,
                   bookings.paypal_approval_url,
                   trains.name AS train_name, trains.origin, trains.destination,
                   trains.departure_time, trains.arrival_time,
                   users.full_name AS customer_name,
                   users.email AS customer_email
            FROM bookings
            JOIN trains ON trains.id = bookings.train_id
            JOIN users ON users.id = bookings.user_id
            WHERE (? = 1 OR bookings.user_id = ?)
            ORDER BY bookings.journey_date DESC, bookings.id DESC
            """,
            (int(can_manage_bookings), session["user_id"]),
        ).fetchall()
    return render_template(
        "bookings.html",
        bookings=booking_rows,
        can_manage_bookings=can_manage_bookings,
    )


@app.route(
    "/bookings/<int:booking_id>/counter-payment/confirm",
    methods=["POST"],
)
@role_required("staff", "admin")
def confirm_counter_payment(booking_id):
    booking = get_booking_for_current_user(booking_id)
    if (
        not booking
        or booking["status"] != "booked"
        or booking["payment_status"] != "pending"
        or booking["payment_method"] != "counter"
    ):
        flash("This booking is not awaiting counter payment.", "error")
        return redirect(url_for("bookings"))

    with closing(sqlite3.connect(app.config["DATABASE"])) as db:
        db.execute("BEGIN IMMEDIATE")
        cursor = db.execute(
            """
            UPDATE bookings
            SET payment_status = 'paid'
            WHERE id = ? AND status = 'booked'
              AND payment_status = 'pending' AND payment_method = 'counter'
            """,
            (booking_id,),
        )
        db.commit()
    if cursor.rowcount != 1:
        flash("This booking is no longer awaiting counter payment.", "error")
        return redirect(url_for("bookings"))

    add_notification(
        booking["user_id"],
        "Station-counter payment received. Your booking is confirmed.",
        booking_id,
    )
    flash("Counter payment confirmed.", "success")
    return redirect(url_for("bookings"))


@app.route("/payments/paypal/<int:booking_id>/checkout")
def paypal_checkout(booking_id):
    if "user_id" not in session:
        return redirect(url_for("login"))
    booking = get_booking_for_current_user(booking_id)
    if (
        not booking
        or booking["status"] != "booked"
        or booking["payment_status"] != "pending"
    ):
        flash("This booking does not have a pending PayPal payment.", "error")
        return redirect(url_for("bookings"))
    if not valid_paypal_approval_url(booking["paypal_approval_url"]):
        flash("The saved PayPal checkout link is invalid.", "error")
        return redirect(url_for("bookings"))
    return redirect(booking["paypal_approval_url"])


@app.route("/payments/paypal/success")
def paypal_success():
    if "user_id" not in session:
        return redirect(url_for("login"))
    order_id = request.args.get("token", "").strip()
    if not order_id or len(order_id) > 128:
        flash("PayPal did not provide a valid order reference.", "error")
        return redirect(url_for("bookings"))

    with closing(sqlite3.connect(app.config["DATABASE"])) as db:
        db.row_factory = sqlite3.Row
        booking = db.execute(
            """
            SELECT bookings.*, trains.name AS train_name, trains.origin,
                   trains.destination
            FROM bookings
            JOIN trains ON trains.id = bookings.train_id
            WHERE bookings.paypal_order_id = ? AND bookings.user_id = ?
            """,
            (order_id, session["user_id"]),
        ).fetchone()
    if not booking:
        abort(404)
    if booking["payment_status"] == "paid":
        flash("Payment is already confirmed for this booking.", "success")
        return redirect(url_for("bookings"))
    if booking["status"] != "booked" or booking["payment_status"] not in (
        "pending",
        "processing",
    ):
        flash("This booking is not awaiting payment.", "error")
        return redirect(url_for("bookings"))

    capture_paypal_booking(booking)
    return redirect(url_for("bookings"))


@app.route("/payments/paypal/<int:booking_id>/verify", methods=["POST"])
def retry_paypal_capture(booking_id):
    if "user_id" not in session:
        return redirect(url_for("login"))
    booking = get_booking_for_current_user(booking_id)
    if (
        not booking
        or booking["status"] != "booked"
        or booking["payment_status"] != "processing"
        or not booking["paypal_order_id"]
    ):
        flash("There is no payment awaiting verification.", "error")
        return redirect(url_for("bookings"))
    capture_paypal_booking(booking)
    return redirect(url_for("bookings"))


@app.route("/payments/paypal/cancel/<int:booking_id>")
def paypal_cancel(booking_id):
    if "user_id" not in session:
        return redirect(url_for("login"))
    booking = get_booking_for_current_user(booking_id)
    if not booking:
        abort(404)
    if booking["status"] == "booked" and booking["payment_status"] == "pending":
        flash(
            "PayPal checkout was cancelled. Cancel the booking from My bookings "
            "to release your seat.",
            "error",
        )
    else:
        flash("Your booking has not been changed.", "success")
    return redirect(url_for("bookings"))


@app.route("/payments/paypal/refund/<int:booking_id>", methods=["POST"])
def check_paypal_refund(booking_id):
    if "user_id" not in session:
        return redirect(url_for("login"))
    booking = get_booking_for_current_user(booking_id)
    if not booking or booking["payment_status"] != "refund_pending":
        flash("There is no pending refund to check.", "error")
        return redirect(url_for("bookings"))
    if not booking["paypal_refund_id"]:
        flash("The refund reference is missing; contact staff for help.", "error")
        return redirect(url_for("bookings"))

    try:
        result = paypal_api_request(
            "GET",
            "/v2/payments/refunds/{}".format(
                quote(booking["paypal_refund_id"], safe="")
            ),
        )
    except PayPalError:
        flash("PayPal could not retrieve the refund status. Try again later.", "error")
        return redirect(url_for("bookings"))

    if not valid_paypal_refund(
        result, booking, expected_refund_id=booking["paypal_refund_id"]
    ):
        flash("PayPal returned an invalid refund record. Contact staff.", "error")
    elif result.get("status") == "COMPLETED":
        set_booking_payment_state(booking_id, "refunded")
        add_notification(
            booking["user_id"],
            "PayPal completed the refund for your cancelled booking.",
            booking_id,
        )
        flash("PayPal completed your refund.", "success")
    elif result.get("status") in ("CANCELLED", "FAILED"):
        set_booking_payment_state(booking_id, "refund_failed")
        add_notification(
            booking["user_id"],
            "PayPal could not complete your refund. Please contact staff.",
            booking_id,
        )
        flash("PayPal could not complete the refund. Please contact staff.", "error")
    else:
        flash("Your refund is still being processed by PayPal.", "success")
    return redirect(url_for("bookings"))


@app.route("/bookings/<int:booking_id>/edit", methods=["GET", "POST"])
def edit_booking(booking_id):
    if "user_id" not in session:
        return redirect(url_for("login"))

    booking = get_booking_for_current_user(booking_id)
    if not booking or booking["status"] != "booked":
        abort(404)
    if not booking["train_active"]:
        flash("This train is archived, so its booking cannot be changed.", "error")
        return redirect(url_for("bookings"))

    if request.method == "POST":
        journey_date = parse_journey_date(
            request.form.get("journey_date", "").strip()
        )
        try:
            seat_number = int(request.form.get("seat_number", ""))
        except ValueError:
            flash("Choose a valid available seat.", "error")
            return redirect(url_for("edit_booking", booking_id=booking_id))
        if journey_date is None:
            flash("Choose today or a future travel date.", "error")
            return redirect(url_for("edit_booking", booking_id=booking_id))

        try:
            with closing(sqlite3.connect(app.config["DATABASE"])) as db:
                db.execute("PRAGMA foreign_keys = ON")
                db.execute("BEGIN IMMEDIATE")
                db.row_factory = sqlite3.Row
                train = db.execute(
                    """
                    SELECT total_seats FROM trains
                    WHERE id = ? AND active = 1
                    """,
                    (booking["train_id"],),
                ).fetchone()
                if not train or seat_number < 1 or seat_number > train["total_seats"]:
                    db.rollback()
                    flash("Choose a valid available seat.", "error")
                    return redirect(
                        url_for("edit_booking", booking_id=booking_id)
                    )
                cursor = db.execute(
                    """
                    UPDATE bookings
                    SET journey_date = ?, seat_number = ?
                    WHERE id = ? AND status = 'booked'
                      AND (? = 1 OR user_id = ?)
                    """,
                    (
                        journey_date,
                        seat_number,
                        booking_id,
                        int(session.get("user_role") in ("staff", "admin")),
                        session["user_id"],
                    ),
                )
                if cursor.rowcount == 0:
                    db.rollback()
                    flash("That booking is no longer active.", "error")
                    return redirect(url_for("bookings"))
                db.commit()
        except sqlite3.IntegrityError:
            flash(
                "That seat is already booked for this date. Choose another seat.",
                "error",
            )
            return redirect(
                url_for(
                    "edit_booking",
                    booking_id=booking_id,
                    journey_date=journey_date,
                )
            )
        flash("Booking updated.", "success")
        return redirect(url_for("bookings"))

    journey_date = request.args.get("journey_date", booking["journey_date"])
    if parse_journey_date(journey_date) is None:
        journey_date = booking["journey_date"]
    with closing(sqlite3.connect(app.config["DATABASE"])) as db:
        db.row_factory = sqlite3.Row
        reserved_rows = db.execute(
            """
            SELECT seat_number FROM bookings
            WHERE train_id = ? AND journey_date = ? AND status = 'booked'
              AND id != ?
            """,
            (booking["train_id"], journey_date, booking_id),
        ).fetchall()
    reserved_seats = {row["seat_number"] for row in reserved_rows}
    available_seats = [
        seat
        for seat in range(1, booking["total_seats"] + 1)
        if seat not in reserved_seats
    ]
    return render_template(
        "edit_booking.html",
        booking=booking,
        journey_date=journey_date,
        available_seats=available_seats,
        reserved_seats=reserved_seats,
        today=date.today().isoformat(),
    )


@app.route("/bookings/<int:booking_id>/cancel", methods=["POST"])
def cancel_booking(booking_id):
    if "user_id" not in session:
        return redirect(url_for("login"))

    booking = get_booking_for_current_user(booking_id)
    if not booking or booking["status"] != "booked":
        flash("That active booking could not be found.", "error")
        return redirect(url_for("bookings"))

    if booking["payment_status"] == "processing":
        flash("Payment is being checked. Try cancelling again in a moment.", "error")
        return redirect(url_for("bookings"))

    if (
        booking["payment_status"] == "paid"
        and booking["payment_method"] == "card_demo"
    ):
        with closing(sqlite3.connect(app.config["DATABASE"])) as db:
            db.execute("BEGIN IMMEDIATE")
            cursor = db.execute(
                """
                UPDATE bookings
                SET status = 'cancelled', payment_status = 'cancelled',
                    cancelled_at = CURRENT_TIMESTAMP
                WHERE id = ? AND status = 'booked'
                  AND payment_status = 'paid' AND payment_method = 'card_demo'
                  AND (? = 1 OR user_id = ?)
                """,
                (
                    booking_id,
                    int(session.get("user_role") in ("staff", "admin")),
                    session["user_id"],
                ),
            )
            db.commit()
        if cursor.rowcount != 1:
            flash("That booking is already being changed.", "error")
            return redirect(url_for("bookings"))
        add_notification(
            booking["user_id"],
            "Your practice card booking was cancelled. No payment was taken.",
            booking_id,
        )
        flash("Booking cancelled. No payment was taken.", "success")
        return redirect(url_for("bookings"))

    if (
        booking["payment_status"] == "paid"
        and booking["payment_method"] == "counter"
    ):
        with closing(sqlite3.connect(app.config["DATABASE"])) as db:
            db.execute("BEGIN IMMEDIATE")
            cursor = db.execute(
                """
                UPDATE bookings
                SET status = 'cancelled', payment_status = 'cancelled',
                    cancelled_at = CURRENT_TIMESTAMP
                WHERE id = ? AND status = 'booked'
                  AND payment_status = 'paid' AND payment_method = 'counter'
                  AND (? = 1 OR user_id = ?)
                """,
                (
                    booking_id,
                    int(session.get("user_role") in ("staff", "admin")),
                    session["user_id"],
                ),
            )
            db.commit()
        if cursor.rowcount != 1:
            flash("That booking is already being changed.", "error")
            return redirect(url_for("bookings"))
        add_notification(
            booking["user_id"],
            "Your booking was cancelled. Contact station staff about a counter-payment refund.",
            booking_id,
        )
        flash(
            "Booking cancelled. Please contact station staff about a refund.",
            "success",
        )
        return redirect(url_for("bookings"))

    is_paid = booking["payment_status"] in ("paid", "refund_failed")
    if is_paid:
        if not booking["paypal_capture_id"] or not paypal_is_configured():
            flash(
                "A refund cannot be started right now. Your booking is unchanged; "
                "please contact staff.",
                "error",
            )
            return redirect(url_for("bookings"))
        with closing(sqlite3.connect(app.config["DATABASE"])) as db:
            db.execute("BEGIN IMMEDIATE")
            cursor = db.execute(
                """
                UPDATE bookings
                SET payment_status = 'refund_pending', paypal_refund_id = NULL
                WHERE id = ? AND status = 'booked'
                  AND payment_status IN ('paid', 'refund_failed')
                  AND (? = 1 OR user_id = ?)
                """,
                (
                    booking_id,
                    int(session.get("user_role") in ("staff", "admin")),
                    session["user_id"],
                ),
            )
            db.commit()
        if cursor.rowcount != 1:
            flash("That booking is already being changed.", "error")
            return redirect(url_for("bookings"))

        try:
            result = paypal_api_request(
                "POST",
                "/v2/payments/captures/{}/refund".format(
                    quote(booking["paypal_capture_id"], safe="")
                ),
                {},
                request_id="refund-{}".format(booking_id),
            )
        except PayPalError:
            set_booking_payment_state(booking_id, "refund_failed")
            add_notification(
                booking["user_id"],
                "PayPal could not start the refund. Your booking remains active; "
                "please retry or contact staff.",
                booking_id,
            )
            flash(
                "PayPal could not start the refund. Your booking remains active.",
                "error",
            )
            return redirect(url_for("bookings"))

        refund_id = result.get("id")
        if (
            not valid_paypal_refund(result, booking)
            or result.get("status") not in ("COMPLETED", "PENDING")
        ):
            set_booking_payment_state(booking_id, "refund_failed")
            add_notification(
                booking["user_id"],
                "PayPal did not confirm the refund. Your booking remains active; "
                "please contact staff.",
                booking_id,
            )
            flash(
                "PayPal did not confirm the refund. Your booking remains active.",
                "error",
            )
            return redirect(url_for("bookings"))
        if result["status"] == "COMPLETED":
            set_booking_payment_state(
                booking_id,
                "refunded",
                booking_status="cancelled",
                refund_id=refund_id,
            )
            add_notification(
                booking["user_id"],
                "Your booking was cancelled and PayPal completed the refund.",
                booking_id,
            )
            flash("Booking cancelled and refund completed.", "success")
        else:
            set_booking_payment_state(
                booking_id,
                "refund_pending",
                booking_status="cancelled",
                refund_id=refund_id,
            )
            add_notification(
                booking["user_id"],
                "Your booking was cancelled. PayPal is still processing the refund.",
                booking_id,
            )
            flash(
                "Booking cancelled. PayPal is still processing your refund.",
                "success",
            )
        return redirect(url_for("bookings"))

    with closing(sqlite3.connect(app.config["DATABASE"])) as db:
        db.execute("BEGIN IMMEDIATE")
        cursor = db.execute(
            """
            UPDATE bookings
            SET payment_status = CASE
                    WHEN payment_status = 'pending' THEN 'cancelled'
                    ELSE payment_status
                END,
                status = 'cancelled',
                cancelled_at = CURRENT_TIMESTAMP
            WHERE id = ? AND status = 'booked'
              AND payment_status IN ('pending', 'not_required')
              AND (? = 1 OR user_id = ?)
            """,
            (
                booking_id,
                int(session.get("user_role") in ("staff", "admin")),
                session["user_id"],
            ),
        )
        db.commit()
    if cursor.rowcount != 1:
        flash("That booking is already being changed.", "error")
        return redirect(url_for("bookings"))

    add_notification(
        booking["user_id"],
        "Your booking was cancelled.",
        booking_id,
    )
    flash("Your booking has been cancelled.", "success")
    return redirect(url_for("bookings"))


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    flash("You have been logged out.", "success")
    return redirect(url_for("login"))


if __name__ == "__main__":
    app.run()