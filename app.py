import os
import secrets
import sqlite3
from contextlib import closing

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


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    flash("You have been logged out.", "success")
    return redirect(url_for("login"))


if __name__ == "__main__":
    app.run(debug=True)