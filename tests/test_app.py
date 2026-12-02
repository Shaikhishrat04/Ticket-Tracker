import os
import re
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import date, timedelta
from unittest.mock import patch

from app import add_notification, app, init_db, insert_user


class TrainBookingTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.original_database = app.config["DATABASE"]
        self.original_csrf = app.config.get("WTF_CSRF_ENABLED", True)
        self.original_paypal_config = {
            key: app.config.get(key)
            for key in (
                "PAYPAL_CLIENT_ID",
                "PAYPAL_CLIENT_SECRET",
                "PAYPAL_MODE",
                "PUBLIC_BASE_URL",
            )
        }
        app.config["DATABASE"] = os.path.join(self.temp_dir.name, "test.db")
        app.config["WTF_CSRF_ENABLED"] = False
        init_db()
        insert_user("Test User", "test@example.com", None, "member", "password123")
        insert_user("Support Staff", "staff@example.com", None, "staff", "password123")
        insert_user("Train Admin", "admin@example.com", None, "admin", "password123")
        with closing(sqlite3.connect(app.config["DATABASE"])) as db:
            self.user_id = db.execute(
                "SELECT id FROM users WHERE email = ?", ("test@example.com",)
            ).fetchone()[0]
            self.staff_user_id = db.execute(
                "SELECT id FROM users WHERE email = ?", ("staff@example.com",)
            ).fetchone()[0]
            self.admin_user_id = db.execute(
                "SELECT id FROM users WHERE email = ?", ("admin@example.com",)
            ).fetchone()[0]
            self.train_id = db.execute(
                "SELECT id FROM trains WHERE destination = ?",
                ("York",),
            ).fetchone()[0]
            self.seat_count = db.execute(
                "SELECT total_seats FROM trains WHERE id = ?", (self.train_id,)
            ).fetchone()[0]
        self.client = app.test_client()
        with self.client.session_transaction() as user_session:
            user_session["user_id"] = self.user_id
            user_session["user_email"] = "test@example.com"
            user_session["user_name"] = "Test User"
            user_session["user_role"] = "member"

    def tearDown(self):
        app.config["DATABASE"] = self.original_database
        app.config["WTF_CSRF_ENABLED"] = self.original_csrf
        app.config.update(self.original_paypal_config)
        self.temp_dir.cleanup()

    def test_search_shows_uk_services_and_only_available_seats(self):
        response = self.client.get(
            "/trains",
            query_string={
                "origin": "London King's Cross",
                "destination": "York",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"LNER Azuma", response.data)
        self.assertIn(b"London King&#39;s Cross", response.data)
        self.assertIn(b"York", response.data)
        self.assertIn(b"49.50", response.data)
        self.assertNotIn(b"SAMPLE TIMETABLE", response.data)
        self.assertNotIn(b"Rajdhani Express", response.data)
        self.assertIn(b'name="seat_number" type="radio"', response.data)
        self.assertEqual(self.seat_count, 30)
        self.assertIn(b"Already booked", response.data)
        self.assertIn(
            "seat-{}-30".format(self.train_id).encode(), response.data
        )
        self.assertNotIn(
            "seat-{}-31".format(self.train_id).encode(), response.data
        )

    def test_confirmation_booking_and_cancellation_release_a_seat(self):
        journey_date = (date.today() + timedelta(days=1)).isoformat()
        form_data = {
            "train_id": str(self.train_id),
            "journey_date": journey_date,
            "seat_number": "1",
        }

        bypass_response = self.client.post("/bookings", data=form_data)
        self.assertEqual(bypass_response.status_code, 302)
        self.assertEqual(
            self.client.get("/bookings").get_data(as_text=True).count("LNER Azuma"),
            0,
        )

        confirmation_response = self.client.post(
            "/bookings/confirm", data=form_data
        )
        self.assertEqual(confirmation_response.status_code, 200)
        self.assertIn(b"Confirm your journey", confirmation_response.data)
        self.assertIn(b"Seat fare", confirmation_response.data)
        self.assertIn(b"49.50", confirmation_response.data)
        self.assertEqual(
            self.client.get("/bookings").get_data(as_text=True).count("LNER Azuma"),
            0,
        )

        booking_response = self.client.post("/bookings", data=form_data)
        self.assertEqual(booking_response.status_code, 302)
        seat_response = self.client.get(
            "/trains",
            query_string={
                "origin": "London King's Cross",
                "destination": "York",
                "journey_date": journey_date,
            },
        )
        self.assertIn(b"seat-booked", seat_response.data)
        self.assertRegex(
            seat_response.data,
            br'<button class="seat-button seat-booked"\s+type="button"\s+disabled',
        )
        self.assertNotIn(b"Not available (already booked)", seat_response.data)
        available_seat_one = re.compile(
            br'name="seat_number"\s+type="radio"\s+value="1"'
        )
        available_seat_two = re.compile(
            br'name="seat_number"\s+type="radio"\s+value="2"'
        )
        self.assertIsNone(available_seat_one.search(seat_response.data))
        self.assertIsNotNone(available_seat_two.search(seat_response.data))

        duplicate_response = self.client.post(
            "/bookings/confirm", data=form_data
        )
        self.assertEqual(duplicate_response.status_code, 302)
        self.assertIn(
            "no longer available",
            self.client.get(duplicate_response.headers["Location"]).get_data(
                as_text=True
            ),
        )

        with closing(sqlite3.connect(app.config["DATABASE"])) as db:
            booking_id = db.execute(
                "SELECT id FROM bookings WHERE user_id = ?", (self.user_id,)
            ).fetchone()[0]
        self.assertEqual(
            self.client.get("/bookings/{}/edit".format(booking_id)).status_code,
            200,
        )
        update_response = self.client.post(
            "/bookings/{}/edit".format(booking_id),
            data={"journey_date": journey_date, "seat_number": "2"},
        )
        self.assertEqual(update_response.status_code, 302)
        updated_seats = self.client.get(
            "/trains",
            query_string={
                "origin": "London King's Cross",
                "destination": "York",
                "journey_date": journey_date,
            },
        )
        self.assertIsNotNone(available_seat_one.search(updated_seats.data))
        self.assertIsNone(available_seat_two.search(updated_seats.data))

        cancel_response = self.client.post(
            "/bookings/{}/cancel".format(booking_id)
        )
        self.assertEqual(cancel_response.status_code, 302)

        available_response = self.client.get(
            "/trains",
            query_string={
                "origin": "London King's Cross",
                "destination": "York",
                "journey_date": journey_date,
            },
        )
        self.assertIsNotNone(available_seat_one.search(available_response.data))
        self.assertIsNotNone(available_seat_two.search(available_response.data))
        bookings_response = self.client.get("/bookings")
        self.assertIn(b"49.50", bookings_response.data)

    def test_member_staff_and_admin_have_different_privileges(self):
        journey_date = (date.today() + timedelta(days=1)).isoformat()
        with closing(sqlite3.connect(app.config["DATABASE"])) as db:
            db.execute(
                """
                INSERT INTO bookings
                    (user_id, train_id, journey_date, seat_number, fare_pence)
                VALUES (?, ?, ?, ?, ?)
                """,
                (self.user_id, self.train_id, journey_date, 1, 4950),
            )
            db.execute(
                """
                INSERT INTO bookings
                    (user_id, train_id, journey_date, seat_number, fare_pence)
                VALUES (?, ?, ?, ?, ?)
                """,
                (self.staff_user_id, self.train_id, journey_date, 2, 4950),
            )
            db.commit()

        member_bookings = self.client.get("/bookings")
        self.assertIn(b"LNER Azuma", member_bookings.data)
        self.assertNotIn(b"staff@example.com", member_bookings.data)
        self.assertEqual(self.client.get("/admin/trains").status_code, 403)
        with self.client.session_transaction() as user_session:
            user_session["user_id"] = self.staff_user_id
            user_session["user_email"] = "staff@example.com"
            user_session["user_name"] = "Support Staff"
            user_session["user_role"] = "staff"
        staff_bookings = self.client.get("/bookings")
        self.assertIn(b"test@example.com", staff_bookings.data)
        self.assertIn(b"staff@example.com", staff_bookings.data)
        self.assertEqual(self.client.get("/admin/trains").status_code, 403)
        member_booking_id = None
        with closing(sqlite3.connect(app.config["DATABASE"])) as db:
            member_booking_id = db.execute(
                "SELECT id FROM bookings WHERE user_id = ?", (self.user_id,)
            ).fetchone()[0]
        self.assertEqual(
            self.client.post(
                "/bookings/{}/cancel".format(member_booking_id)
            ).status_code,
            302,
        )

        with self.client.session_transaction() as user_session:
            user_session["user_id"] = self.admin_user_id
            user_session["user_email"] = "admin@example.com"
            user_session["user_name"] = "Train Admin"
            user_session["user_role"] = "admin"
        self.assertEqual(self.client.get("/admin/trains").status_code, 200)

    def test_admin_can_create_update_and_delete_train_services(self):
        with self.client.session_transaction() as user_session:
            user_session["user_id"] = self.admin_user_id
            user_session["user_email"] = "admin@example.com"
            user_session["user_name"] = "Train Admin"
            user_session["user_role"] = "admin"

        new_train = {
            "name": "Cardiff Regional",
            "origin": "Cardiff Central",
            "destination": "Bristol Temple Meads",
            "departure_time": "07:30",
            "arrival_time": "08:45",
            "total_seats": "30",
            "fare": "28.45",
        }
        create_response = self.client.post("/admin/trains", data=new_train)
        self.assertEqual(create_response.status_code, 302)
        with closing(sqlite3.connect(app.config["DATABASE"])) as db:
            train_id = db.execute(
                "SELECT id FROM trains WHERE name = ?", ("Cardiff Regional",)
            ).fetchone()[0]
        self.assertEqual(
            self.client.get("/admin/trains/{}/edit".format(train_id)).status_code,
            200,
        )

        new_train["name"] = "Cardiff Express"
        new_train["fare"] = "29.00"
        new_train["active"] = "1"
        update_response = self.client.post(
            "/admin/trains/{}/edit".format(train_id), data=new_train
        )
        self.assertEqual(update_response.status_code, 302)
        with closing(sqlite3.connect(app.config["DATABASE"])) as db:
            updated_train = db.execute(
                "SELECT name, fare_pence, active FROM trains WHERE id = ?",
                (train_id,),
            ).fetchone()
        self.assertEqual(updated_train, ("Cardiff Express", 2900, 1))

        delete_response = self.client.post(
            "/admin/trains/{}/delete".format(train_id)
        )
        self.assertEqual(delete_response.status_code, 302)
        with closing(sqlite3.connect(app.config["DATABASE"])) as db:
            deleted = db.execute(
                "SELECT id FROM trains WHERE id = ?", (train_id,)
            ).fetchone()
        self.assertIsNone(deleted)

        journey_date = (date.today() + timedelta(days=2)).isoformat()
        with closing(sqlite3.connect(app.config["DATABASE"])) as db:
            db.execute(
                """
                INSERT INTO bookings
                    (user_id, train_id, journey_date, seat_number, fare_pence)
                VALUES (?, ?, ?, ?, ?)
                """,
                (self.user_id, self.train_id, journey_date, 3, 4950),
            )
            db.commit()
        history_preserving_delete = self.client.post(
            "/admin/trains/{}/delete".format(self.train_id)
        )
        self.assertEqual(history_preserving_delete.status_code, 302)
        with closing(sqlite3.connect(app.config["DATABASE"])) as db:
            archived = db.execute(
                "SELECT active FROM trains WHERE id = ?", (self.train_id,)
            ).fetchone()[0]
            preserved_booking = db.execute(
                "SELECT id FROM bookings WHERE train_id = ?", (self.train_id,)
            ).fetchone()
        self.assertEqual(archived, 0)
        self.assertIsNotNone(preserved_booking)

    def test_booking_and_cancellation_pages_require_a_signed_in_user(self):
        with self.client.session_transaction() as user_session:
            user_session.clear()
        paths = (
            ("GET", "/trains"),
            ("GET", "/bookings"),
            ("POST", "/bookings/confirm"),
        )
        for method, path in paths:
            response = self.client.open(path, method=method)
            self.assertEqual(response.status_code, 302)
            self.assertIn("/", response.headers["Location"])

    def test_paypal_capture_and_refund_are_verified_and_notified(self):
        app.config.update(
            PAYPAL_CLIENT_ID="sandbox-client",
            PAYPAL_CLIENT_SECRET="sandbox-secret",
            PAYPAL_MODE="sandbox",
            PUBLIC_BASE_URL="https://tickets.example.test",
        )
        journey_date = (date.today() + timedelta(days=1)).isoformat()
        booking_form = {
            "train_id": str(self.train_id),
            "journey_date": journey_date,
            "seat_number": "1",
        }
        confirmation = self.client.post("/bookings/confirm", data=booking_form)
        self.assertEqual(confirmation.status_code, 200)
        self.assertIn(b"Continue to PayPal", confirmation.data)

        with patch(
            "app.create_paypal_order",
            return_value=(
                "order-123",
                "https://www.sandbox.paypal.com/checkoutnow?token=order-123",
            ),
        ):
            checkout = self.client.post("/bookings", data=booking_form)
        self.assertEqual(checkout.status_code, 302)
        self.assertIn("www.sandbox.paypal.com", checkout.headers["Location"])
        with closing(sqlite3.connect(app.config["DATABASE"])) as db:
            booking_id, payment_status = db.execute(
                """
                SELECT id, payment_status FROM bookings
                WHERE paypal_order_id = ?
                """,
                ("order-123",),
            ).fetchone()
        self.assertEqual(payment_status, "pending")

        capture_response = {
            "id": "order-123",
            "status": "COMPLETED",
            "purchase_units": [
                {
                    "reference_id": str(booking_id),
                    "payments": {
                        "captures": [
                            {
                                "id": "capture-123",
                                "status": "COMPLETED",
                                "amount": {
                                    "currency_code": "GBP",
                                    "value": "49.50",
                                },
                            }
                        ]
                    },
                }
            ],
        }
        with patch("app.paypal_api_request", return_value=capture_response):
            payment = self.client.get(
                "/payments/paypal/success",
                query_string={"token": "order-123"},
            )
        self.assertEqual(payment.status_code, 302)
        with closing(sqlite3.connect(app.config["DATABASE"])) as db:
            payment_status, capture_id = db.execute(
                "SELECT payment_status, paypal_capture_id FROM bookings WHERE id = ?",
                (booking_id,),
            ).fetchone()
        self.assertEqual((payment_status, capture_id), ("paid", "capture-123"))

        refund_response = {
            "id": "refund-123",
            "capture_id": "capture-123",
            "status": "COMPLETED",
            "amount": {"currency_code": "GBP", "value": "49.50"},
        }
        with patch("app.paypal_api_request", return_value=refund_response):
            cancellation = self.client.post(
                "/bookings/{}/cancel".format(booking_id)
            )
        self.assertEqual(cancellation.status_code, 302)
        with closing(sqlite3.connect(app.config["DATABASE"])) as db:
            final_state = db.execute(
                "SELECT status, payment_status FROM bookings WHERE id = ?",
                (booking_id,),
            ).fetchone()
            notification_count = db.execute(
                "SELECT COUNT(*) FROM notifications WHERE user_id = ?",
                (self.user_id,),
            ).fetchone()[0]
        self.assertEqual(final_state, ("cancelled", "refunded"))
        self.assertEqual(notification_count, 3)
        self.assertEqual(self.client.get("/notifications").status_code, 200)

    def test_paypal_capture_with_wrong_amount_does_not_confirm_booking(self):
        app.config.update(
            PAYPAL_CLIENT_ID="sandbox-client",
            PAYPAL_CLIENT_SECRET="sandbox-secret",
            PAYPAL_MODE="sandbox",
            PUBLIC_BASE_URL="https://tickets.example.test",
        )
        journey_date = (date.today() + timedelta(days=1)).isoformat()
        booking_form = {
            "train_id": str(self.train_id),
            "journey_date": journey_date,
            "seat_number": "1",
        }
        self.client.post("/bookings/confirm", data=booking_form)
        with patch(
            "app.create_paypal_order",
            return_value=(
                "order-wrong",
                "https://www.sandbox.paypal.com/checkoutnow?token=order-wrong",
            ),
        ):
            self.client.post("/bookings", data=booking_form)
        with closing(sqlite3.connect(app.config["DATABASE"])) as db:
            booking_id = db.execute(
                "SELECT id FROM bookings WHERE paypal_order_id = ?",
                ("order-wrong",),
            ).fetchone()[0]

        mismatched_capture = {
            "id": "order-wrong",
            "status": "COMPLETED",
            "purchase_units": [
                {
                    "reference_id": str(booking_id),
                    "payments": {
                        "captures": [
                            {
                                "id": "capture-wrong",
                                "status": "COMPLETED",
                                "amount": {
                                    "currency_code": "GBP",
                                    "value": "1.00",
                                },
                            }
                        ]
                    },
                }
            ],
        }
        with patch("app.paypal_api_request", return_value=mismatched_capture):
            response = self.client.get(
                "/payments/paypal/success",
                query_string={"token": "order-wrong"},
            )
        self.assertEqual(response.status_code, 302)
        with closing(sqlite3.connect(app.config["DATABASE"])) as db:
            state = db.execute(
                "SELECT status, payment_status FROM bookings WHERE id = ?",
                (booking_id,),
            ).fetchone()
        self.assertEqual(state, ("booked", "processing"))
        self.client.post("/bookings/{}/cancel".format(booking_id))
        with closing(sqlite3.connect(app.config["DATABASE"])) as db:
            state_after_cancel_attempt = db.execute(
                "SELECT status, payment_status FROM bookings WHERE id = ?",
                (booking_id,),
            ).fetchone()
        self.assertEqual(state_after_cancel_attempt, ("booked", "processing"))

    def test_partial_paypal_configuration_does_not_create_free_booking(self):
        app.config["PAYPAL_CLIENT_ID"] = "sandbox-client"
        journey_date = (date.today() + timedelta(days=1)).isoformat()
        response = self.client.post(
            "/bookings/confirm",
            data={
                "train_id": str(self.train_id),
                "journey_date": journey_date,
                "seat_number": "1",
            },
        )
        self.assertEqual(response.status_code, 302)
        with closing(sqlite3.connect(app.config["DATABASE"])) as db:
            booking_count = db.execute(
                "SELECT COUNT(*) FROM bookings WHERE user_id = ?",
                (self.user_id,),
            ).fetchone()[0]
        self.assertEqual(booking_count, 0)

    def test_login_throttles_repeated_failures(self):
        for _ in range(5):
            response = self.client.post(
                "/", data={"email": "test@example.com", "password": "wrong"}
            )
            self.assertIn(b"Email or password is incorrect", response.data)
        blocked = self.client.post(
            "/", data={"email": "test@example.com", "password": "password123"}
        )
        self.assertIn(b"Too many failed sign-in attempts", blocked.data)

    def test_notifications_are_private_to_their_account(self):
        add_notification(self.user_id, "A private booking update")
        dashboard = self.client.get("/dashboard")
        self.assertEqual(dashboard.status_code, 200)
        self.assertIn(b"Updates", dashboard.data)
        self.assertIn(b'class="nav-count">1</span>', dashboard.data)
        with closing(sqlite3.connect(app.config["DATABASE"])) as db:
            notification_id = db.execute(
                "SELECT id FROM notifications WHERE user_id = ?",
                (self.user_id,),
            ).fetchone()[0]

        with self.client.session_transaction() as user_session:
            user_session["user_id"] = self.staff_user_id
            user_session["user_email"] = "staff@example.com"
            user_session["user_name"] = "Support Staff"
            user_session["user_role"] = "staff"
        response = self.client.get("/notifications")
        self.assertNotIn(b"A private booking update", response.data)
        self.client.post(
            "/notifications/{}/read".format(notification_id)
        )
        with closing(sqlite3.connect(app.config["DATABASE"])) as db:
            read_at = db.execute(
                "SELECT read_at FROM notifications WHERE id = ?",
                (notification_id,),
            ).fetchone()[0]
        self.assertIsNone(read_at)

    def test_bootstrap_admin_creates_only_the_first_privileged_account(self):
        with closing(sqlite3.connect(app.config["DATABASE"])) as db:
            db.execute("DELETE FROM users WHERE role = 'admin'")
            db.commit()
        runner = app.test_cli_runner()
        result = runner.invoke(
            args=["bootstrap-admin"],
            input=(
                "First Admin\nfirst-admin@example.com\n\n"
                "SecurePassword123!\nSecurePassword123!\n"
            ),
        )
        self.assertEqual(result.exit_code, 0, result.output)
        with closing(sqlite3.connect(app.config["DATABASE"])) as db:
            admin_count = db.execute(
                "SELECT COUNT(*) FROM users WHERE role = 'admin'"
            ).fetchone()[0]
        self.assertEqual(admin_count, 1)

        existing_admin = runner.invoke(args=["bootstrap-admin"])
        self.assertEqual(existing_admin.exit_code, 1)
        self.assertIn("An admin account already exists", existing_admin.output)

    def test_existing_database_migrates_payment_and_notification_tables(self):
        legacy_path = os.path.join(self.temp_dir.name, "legacy.db")
        with closing(sqlite3.connect(legacy_path)) as db:
            db.executescript(
                """
                CREATE TABLE users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    full_name TEXT NOT NULL,
                    email TEXT NOT NULL UNIQUE COLLATE NOCASE,
                    phone TEXT,
                    role TEXT NOT NULL DEFAULT 'member',
                    password_hash TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE trains (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    origin TEXT NOT NULL,
                    destination TEXT NOT NULL,
                    departure_time TEXT NOT NULL,
                    arrival_time TEXT NOT NULL,
                    total_seats INTEGER NOT NULL,
                    UNIQUE (name, origin, destination)
                );
                CREATE TABLE bookings (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL REFERENCES users(id),
                    train_id INTEGER NOT NULL REFERENCES trains(id),
                    journey_date TEXT NOT NULL,
                    seat_number INTEGER NOT NULL,
                    status TEXT NOT NULL DEFAULT 'booked',
                    booked_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    cancelled_at TEXT
                );
                INSERT INTO users (full_name, email, password_hash)
                VALUES ('Legacy User', 'legacy@example.com', 'legacy-hash');
                INSERT INTO trains
                    (name, origin, destination, departure_time, arrival_time,
                     total_seats)
                VALUES
                    ('Legacy Service', 'London', 'York', '08:00', '09:00', 30);
                INSERT INTO bookings (user_id, train_id, journey_date, seat_number)
                VALUES (1, 1, '2099-01-01', 1);
                """
            )
            db.commit()

        app.config["DATABASE"] = legacy_path
        try:
            init_db()
            with closing(sqlite3.connect(legacy_path)) as db:
                payment_status = db.execute(
                    "SELECT payment_status FROM bookings WHERE id = 1"
                ).fetchone()[0]
                columns = {
                    row[1] for row in db.execute("PRAGMA table_info(bookings)")
                }
                notifications_table = db.execute(
                    """
                    SELECT 1 FROM sqlite_master
                    WHERE type = 'table' AND name = 'notifications'
                    """
                ).fetchone()
            self.assertEqual(payment_status, "not_required")
            self.assertIn("paypal_order_id", columns)
            self.assertIn("paypal_capture_id", columns)
            self.assertIsNotNone(notifications_table)
        finally:
            app.config["DATABASE"] = os.path.join(
                self.temp_dir.name, "test.db"
            )


if __name__ == "__main__":
    unittest.main()
