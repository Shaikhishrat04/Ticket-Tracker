import os
import secrets
import sqlite3
from contextlib import closing
from datetime import date

import click
from flask import Flask, flash, redirect, render_template, request, session, url_for
from flask_wtf.csrf import CSRFProtect
from werkzeug.security import check_password_hash, generate_password_hash

app = Flask(__name__)
app.config["DATABASE"] = os.path.join(app.instance_path, "ticket_tracker.db")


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
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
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
                cancelled_at TEXT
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
        db.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS unique_active_train_seat
            ON bookings (train_id, journey_date, seat_number)
            WHERE status = 'booked'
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
        db.execute("UPDATE trains SET total_seats = 30 WHERE active = 1")
        db.commit()


def find_user_by_email(email):
    with closing(sqlite3.connect(app.config["DATABASE"])) as db:
        db.row_factory = sqlite3.Row
        return db.execute(
            """
            SELECT id, full_name, email, phone, role, password_hash
            FROM users WHERE email = ?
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


init_db()


@app.route("/", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        user = find_user_by_email(email)

        if user and check_password_hash(user["password_hash"], password):
            session.clear()
            session["user_id"] = user["id"]
            session["user_email"] = user["email"]
            session["user_name"] = user["full_name"]
            session["user_phone"] = user["phone"]
            session["user_role"] = user["role"]
            return redirect(url_for("dashboard"))

        flash("Email or password is incorrect.", "error")

    return render_template("login.html")


@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        full_name = request.form.get("full_name", "").strip()
        email = request.form.get("email", "").strip().lower()
        phone = request.form.get("phone", "").strip() or None
        password = request.form.get("password", "")
        confirm_password = request.form.get("confirm_password", "")

        if not full_name or len(full_name) > 120:
            flash("Enter your name (up to 120 characters).", "error")
        elif not email or "@" not in email or len(email) > 254:
            flash("Enter a valid email address.", "error")
        elif phone and len(phone) > 30:
            flash("Phone number must be 30 characters or fewer.", "error")
        elif len(password) < 8:
            flash("Your password must be at least 8 characters.", "error")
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
    full_name = click.prompt("Full name").strip()
    email = click.prompt("Email address").strip().lower()
    phone = click.prompt("Phone number (optional)", default="", show_default=False)
    password = click.prompt(
        "Password", hide_input=True, confirmation_prompt=True
    )

    if not full_name or len(full_name) > 120:
        raise click.ClickException(
            "Full name is required and must be 120 characters or fewer."
        )
    if not email or "@" not in email or len(email) > 254:
        raise click.ClickException("Enter a valid email address.")
    if len(phone) > 30:
        raise click.ClickException("Phone number must be 30 characters or fewer.")
    if len(password) < 8:
        raise click.ClickException("Password must be at least 8 characters.")

    try:
        insert_user(full_name, email, phone or None, role.lower(), password)
    except sqlite3.IntegrityError:
        raise click.ClickException("An account with that email already exists.")

    click.echo("{} account created for {}.".format(role.lower(), email))


@app.route("/dashboard")
def dashboard():
    if "user_id" not in session:
        return redirect(url_for("login"))
    return render_template(
        "dashboard.html",
        full_name=session["user_name"],
        email=session["user_email"],
        phone=session.get("user_phone"),
        role=session["user_role"],
    )


def parse_journey_date(value):
    try:
        journey_date = date.fromisoformat(value)
    except ValueError:
        return None
    if journey_date < date.today():
        return None
    return journey_date.isoformat()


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

        try:
            with closing(sqlite3.connect(app.config["DATABASE"])) as db:
                db.execute("PRAGMA foreign_keys = ON")
                db.execute("BEGIN IMMEDIATE")
                db.row_factory = sqlite3.Row
                train = db.execute(
                    """
                    SELECT total_seats, fare_pence, origin, destination FROM trains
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
                        (user_id, train_id, journey_date, seat_number, fare_pence)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        session["user_id"],
                        train_id,
                        journey_date,
                        seat_number,
                        train["fare_pence"],
                    ),
                )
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

        flash("Your seat has been booked.", "success")
        return redirect(url_for("bookings"))

    with closing(sqlite3.connect(app.config["DATABASE"])) as db:
        db.row_factory = sqlite3.Row
        booking_rows = db.execute(
            """
            SELECT bookings.id, bookings.journey_date, bookings.seat_number,
                   bookings.fare_pence, bookings.status, bookings.booked_at,
                   bookings.cancelled_at,
                   trains.name AS train_name, trains.origin, trains.destination,
                   trains.departure_time, trains.arrival_time
            FROM bookings
            JOIN trains ON trains.id = bookings.train_id
            WHERE bookings.user_id = ?
            ORDER BY bookings.journey_date DESC, bookings.id DESC
            """,
            (session["user_id"],),
        ).fetchall()
    return render_template("bookings.html", bookings=booking_rows)


@app.route("/bookings/<int:booking_id>/cancel", methods=["POST"])
def cancel_booking(booking_id):
    if "user_id" not in session:
        return redirect(url_for("login"))

    with closing(sqlite3.connect(app.config["DATABASE"])) as db:
        cursor = db.execute(
            """
            UPDATE bookings
            SET status = 'cancelled', cancelled_at = CURRENT_TIMESTAMP
            WHERE id = ? AND user_id = ? AND status = 'booked'
            """,
            (booking_id, session["user_id"]),
        )
        db.commit()

    if cursor.rowcount:
        flash("Your booking has been cancelled.", "success")
    else:
        flash("That active booking could not be found.", "error")
    return redirect(url_for("bookings"))


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    flash("You have been logged out.", "success")
    return redirect(url_for("login"))


if __name__ == "__main__":
    app.run(debug=True)