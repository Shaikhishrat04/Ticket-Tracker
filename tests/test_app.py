import os
import re
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import date, timedelta
from unittest.mock import patch

from app import add_notification, app, init_db, insert_user
from werkzeug.security import check_password_hash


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
        self.assertNotIn(b"Payment is not enabled in this demo", confirmation_response.data)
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

    def test_member_cannot_edit_or_cancel_another_users_booking(self):
        journey_date = (date.today() + timedelta(days=1)).isoformat()
        with closing(sqlite3.connect(app.config["DATABASE"])) as db:
            db.execute(
                """
                INSERT INTO bookings
                    (user_id, train_id, journey_date, seat_number, fare_pence)
                VALUES (?, ?, ?, ?, ?)
                """,
                (self.staff_user_id, self.train_id, journey_date, 2, 4950),
            )
            db.commit()
            booking_id = db.execute(
                "SELECT id FROM bookings WHERE user_id = ?",
                (self.staff_user_id,),
            ).fetchone()[0]

        edit_url = "/bookings/{}/edit".format(booking_id)
        self.assertEqual(self.client.get(edit_url).status_code, 404)
        self.assertEqual(
            self.client.post(
                edit_url,
                data={"journey_date": journey_date, "seat_number": "3"},
            ).status_code,
            404,
        )
        self.assertEqual(
            self.client.post(
                "/bookings/{}/cancel".format(booking_id)
            ).status_code,
            302,
        )
        with closing(sqlite3.connect(app.config["DATABASE"])) as db:
            state = db.execute(
                """
                SELECT user_id, journey_date, seat_number, status
                FROM bookings WHERE id = ?
                """,
                (booking_id,),
            ).fetchone()
        self.assertEqual(
            state,
            (self.staff_user_id, journey_date, 2, "booked"),
        )

    def test_only_admin_can_create_update_or_delete_trains(self):
        new_train = {
            "name": "Unauthorized Service",
            "origin": "Leeds",
            "destination": "York",
            "departure_time": "12:00",
            "arrival_time": "13:00",
            "total_seats": "30",
            "fare": "10.00",
        }
        edit_url = "/admin/trains/{}/edit".format(self.train_id)
        delete_url = "/admin/trains/{}/delete".format(self.train_id)

        for user_id, email, name, role in (
            (self.user_id, "test@example.com", "Test User", "member"),
            (self.staff_user_id, "staff@example.com", "Support Staff", "staff"),
        ):
            with self.client.session_transaction() as user_session:
                user_session["user_id"] = user_id
                user_session["user_email"] = email
                user_session["user_name"] = name
                user_session["user_role"] = role
            self.assertEqual(
                self.client.post("/admin/trains", data=new_train).status_code,
                403,
            )
            self.assertEqual(
                self.client.post(edit_url, data=new_train).status_code,
                403,
            )
            self.assertEqual(
                self.client.post(delete_url).status_code,
                403,
            )

        with closing(sqlite3.connect(app.config["DATABASE"])) as db:
            new_train_count = db.execute(
                "SELECT COUNT(*) FROM trains WHERE name = ?",
                ("Unauthorized Service",),
            ).fetchone()[0]
            original_train = db.execute(
                "SELECT name, active FROM trains WHERE id = ?",
                (self.train_id,),
            ).fetchone()
        self.assertEqual(new_train_count, 0)
        self.assertEqual(original_train, ("LNER Azuma", 1))

    def test_existing_session_loses_access_after_role_is_revoked(self):
        journey_date = (date.today() + timedelta(days=1)).isoformat()
        with closing(sqlite3.connect(app.config["DATABASE"])) as db:
            db.execute(
                """
                INSERT INTO bookings
                    (user_id, train_id, journey_date, seat_number, fare_pence)
                VALUES (?, ?, ?, ?, ?)
                """,
                (self.staff_user_id, self.train_id, journey_date, 2, 4950),
            )
            db.execute(
                "UPDATE users SET role = 'member' WHERE id = ?",
                (self.admin_user_id,),
            )
            db.commit()
        with self.client.session_transaction() as user_session:
            user_session["user_id"] = self.admin_user_id
            user_session["user_email"] = "admin@example.com"
            user_session["user_name"] = "Train Admin"
            user_session["user_role"] = "admin"

        self.assertEqual(self.client.get("/admin/trains").status_code, 403)
        bookings_page = self.client.get("/bookings")
        self.assertNotIn(b"staff@example.com", bookings_page.data)
        with self.client.session_transaction() as user_session:
            self.assertEqual(user_session["user_role"], "member")

    def test_csrf_rejects_mutations_when_protection_is_enabled(self):
        app.config["WTF_CSRF_ENABLED"] = True
        with self.client.session_transaction() as user_session:
            user_session["user_id"] = self.admin_user_id
            user_session["user_email"] = "admin@example.com"
            user_session["user_name"] = "Train Admin"
            user_session["user_role"] = "admin"
        paths = (
            "/bookings/confirm",
            "/bookings",
            "/bookings/1/edit",
            "/bookings/1/cancel",
            "/bookings/1/counter-payment/confirm",
            "/admin/trains",
            "/admin/trains/1/edit",
            "/admin/trains/1/delete",
            "/account/delete",
        )
        for path in paths:
            with self.subTest(path=path):
                self.assertEqual(
                    self.client.post(path).status_code,
                    400,
                    "POST {} should reject a missing CSRF token".format(path),
                )

    def test_two_sessions_cannot_reserve_the_same_seat(self):
        journey_date = (date.today() + timedelta(days=1)).isoformat()
        booking_form = {
            "train_id": str(self.train_id),
            "journey_date": journey_date,
            "seat_number": "1",
        }
        second_client = app.test_client()
        with second_client.session_transaction() as user_session:
            user_session["user_id"] = self.staff_user_id
            user_session["user_email"] = "staff@example.com"
            user_session["user_name"] = "Support Staff"
            user_session["user_role"] = "staff"

        first_review = self.client.post("/bookings/confirm", data=booking_form)
        second_review = second_client.post(
            "/bookings/confirm", data=booking_form
        )
        self.assertEqual(first_review.status_code, 200)
        self.assertEqual(second_review.status_code, 200)
        first_reservation = self.client.post("/bookings", data=booking_form)
        second_reservation = second_client.post("/bookings", data=booking_form)
        self.assertEqual(first_reservation.status_code, 302)
        self.assertEqual(second_reservation.status_code, 302)
        with closing(sqlite3.connect(app.config["DATABASE"])) as db:
            active_bookings = db.execute(
                """
                SELECT COUNT(*) FROM bookings
                WHERE train_id = ? AND journey_date = ? AND seat_number = 1
                  AND status = 'booked'
                """,
                (self.train_id, journey_date),
            ).fetchone()[0]
        self.assertEqual(active_bookings, 1)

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
        archived_attempt = self.client.post(
            "/bookings/confirm",
            data={
                "train_id": str(self.train_id),
                "journey_date": (date.today() + timedelta(days=3)).isoformat(),
                "seat_number": "4",
            },
        )
        self.assertEqual(archived_attempt.status_code, 302)
        with closing(sqlite3.connect(app.config["DATABASE"])) as db:
            booking_count = db.execute(
                "SELECT COUNT(*) FROM bookings WHERE train_id = ?",
                (self.train_id,),
            ).fetchone()[0]
        self.assertEqual(booking_count, 1)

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
        self.assertIn(b"Pay at the station counter", confirmation.data)

        reservation = self.client.post("/bookings", data=booking_form)
        self.assertEqual(reservation.status_code, 302)
        with closing(sqlite3.connect(app.config["DATABASE"])) as db:
            booking_id = db.execute(
                """
                SELECT id FROM bookings
                WHERE user_id = ? AND train_id = ? AND journey_date = ?
                  AND seat_number = ?
                """,
                (self.user_id, self.train_id, journey_date, 1),
            ).fetchone()[0]
            db.execute(
                """
                UPDATE bookings
                SET payment_method = 'paypal', paypal_order_id = ?,
                    paypal_approval_url = ?
                WHERE id = ?
                """,
                (
                    "order-123",
                    "https://www.sandbox.paypal.com/checkoutnow?token=order-123",
                    booking_id,
                ),
            )
            db.commit()
        with closing(sqlite3.connect(app.config["DATABASE"])) as db:
            payment_status, payment_method = db.execute(
                """
                SELECT payment_status, payment_method FROM bookings WHERE id = ?
                """,
                (booking_id,),
            ).fetchone()
        self.assertEqual((payment_status, payment_method), ("pending", "paypal"))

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

    def test_counter_payment_requires_staff_and_cancellation_does_not_refund_online(self):
        app.config.update(
            PAYPAL_CLIENT_ID="",
            PAYPAL_CLIENT_SECRET="",
            PAYPAL_MODE="sandbox",
            PUBLIC_BASE_URL="",
        )
        journey_date = (date.today() + timedelta(days=1)).isoformat()
        booking_form = {
            "train_id": str(self.train_id),
            "journey_date": journey_date,
            "seat_number": "1",
        }
        confirmation = self.client.post("/bookings/confirm", data=booking_form)
        self.assertEqual(confirmation.status_code, 200)
        self.assertIn(b"Pay at the station counter", confirmation.data)
        reservation = self.client.post("/bookings", data=booking_form)
        self.assertEqual(reservation.status_code, 302)
        self.assertTrue(reservation.headers["Location"].endswith("/bookings"))

        with closing(sqlite3.connect(app.config["DATABASE"])) as db:
            booking_id = db.execute(
                """
                SELECT id FROM bookings
                WHERE user_id = ? AND train_id = ? AND journey_date = ?
                  AND seat_number = ?
                """,
                (self.user_id, self.train_id, journey_date, 1),
            ).fetchone()[0]
        with closing(sqlite3.connect(app.config["DATABASE"])) as db:
            pending_state = db.execute(
                "SELECT payment_status, payment_method FROM bookings WHERE id = ?",
                (booking_id,),
            ).fetchone()
        self.assertEqual(pending_state, ("pending", "counter"))
        member_bookings = self.client.get("/bookings")
        self.assertIn(b"Pay at the station counter", member_bookings.data)
        self.assertNotIn(b"Choose payment method", member_bookings.data)
        self.assertNotIn(b"Card preview", member_bookings.data)
        self.assertNotIn(b"PayPal checkout", member_bookings.data)
        self.assertEqual(
            self.client.get("/bookings/{}/payment".format(booking_id)).status_code,
            404,
        )

        with patch("app.paypal_api_request") as paypal_request:
            denied = self.client.post(
                "/bookings/{}/counter-payment/confirm".format(booking_id)
            )
        self.assertEqual(denied.status_code, 403)
        paypal_request.assert_not_called()
        with closing(sqlite3.connect(app.config["DATABASE"])) as db:
            state = db.execute(
                "SELECT payment_status FROM bookings WHERE id = ?",
                (booking_id,),
            ).fetchone()[0]
        self.assertEqual(state, "pending")

        with self.client.session_transaction() as user_session:
            user_session["user_id"] = self.staff_user_id
            user_session["user_email"] = "staff@example.com"
            user_session["user_name"] = "Support Staff"
            user_session["user_role"] = "staff"
        self.assertIn(b"Confirm counter payment", self.client.get("/bookings").data)
        with patch("app.paypal_api_request") as paypal_request:
            confirmed = self.client.post(
                "/bookings/{}/counter-payment/confirm".format(booking_id)
            )
        self.assertEqual(confirmed.status_code, 302)
        paypal_request.assert_not_called()
        with closing(sqlite3.connect(app.config["DATABASE"])) as db:
            paid_state = db.execute(
                "SELECT status, payment_status, payment_method FROM bookings WHERE id = ?",
                (booking_id,),
            ).fetchone()
        self.assertEqual(paid_state, ("booked", "paid", "counter"))
        with patch("app.paypal_api_request") as paypal_request:
            duplicate_confirmation = self.client.post(
                "/bookings/{}/counter-payment/confirm".format(booking_id)
            )
        self.assertEqual(duplicate_confirmation.status_code, 302)
        paypal_request.assert_not_called()
        with closing(sqlite3.connect(app.config["DATABASE"])) as db:
            confirmation_notifications = db.execute(
                "SELECT COUNT(*) FROM notifications WHERE booking_id = ?",
                (booking_id,),
            ).fetchone()[0]
        self.assertEqual(confirmation_notifications, 2)

        with self.client.session_transaction() as user_session:
            user_session["user_id"] = self.user_id
            user_session["user_email"] = "test@example.com"
            user_session["user_name"] = "Test User"
            user_session["user_role"] = "member"
        with patch("app.paypal_api_request") as paypal_request:
            cancellation = self.client.post(
                "/bookings/{}/cancel".format(booking_id),
                follow_redirects=True,
            )
        self.assertEqual(cancellation.status_code, 200)
        self.assertIn(b"contact station staff about a refund", cancellation.data)
        paypal_request.assert_not_called()
        with closing(sqlite3.connect(app.config["DATABASE"])) as db:
            final_state = db.execute(
                "SELECT status, payment_status FROM bookings WHERE id = ?",
                (booking_id,),
            ).fetchone()
        self.assertEqual(final_state, ("cancelled", "cancelled"))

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
        reservation = self.client.post("/bookings", data=booking_form)
        self.assertEqual(reservation.status_code, 302)
        with closing(sqlite3.connect(app.config["DATABASE"])) as db:
            booking_id = db.execute(
                """
                SELECT id FROM bookings
                WHERE user_id = ? AND train_id = ? AND journey_date = ?
                  AND seat_number = ?
                """,
                (self.user_id, self.train_id, journey_date, 1),
            ).fetchone()[0]
            db.execute(
                """
                UPDATE bookings
                SET payment_method = 'paypal', paypal_order_id = ?
                WHERE id = ?
                """,
                ("order-wrong", booking_id),
            )
            db.commit()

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

    def test_partial_paypal_configuration_keeps_counter_booking_pending(self):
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
        self.assertEqual(response.status_code, 200)
        reservation = self.client.post(
            "/bookings",
            data={
                "train_id": str(self.train_id),
                "journey_date": journey_date,
                "seat_number": "1",
            },
        )
        self.assertEqual(reservation.status_code, 302)
        with closing(sqlite3.connect(app.config["DATABASE"])) as db:
            booking_state = db.execute(
                """
                SELECT payment_status, payment_method FROM bookings
                WHERE user_id = ?
                """,
                (self.user_id,),
            ).fetchone()
        self.assertEqual(booking_state, ("pending", "counter"))

    def test_registration_validates_uk_phone_numbers(self):
        registration = {
            "full_name": "Phone Test",
            "password": "Password123!",
            "confirm_password": "Password123!",
        }
        valid_numbers = (
            ("domestic@example.com", "07700900123"),
            ("landline@example.com", "02079460018"),
        )
        for email, phone in valid_numbers:
            with self.subTest(phone=phone):
                response = self.client.post(
                    "/register",
                    data=dict(registration, email=email, phone=phone),
                )
                self.assertEqual(response.status_code, 302)
                with closing(sqlite3.connect(app.config["DATABASE"])) as db:
                    stored_phone = db.execute(
                        "SELECT phone FROM users WHERE email = ?",
                        (email,),
                    ).fetchone()[0]
                self.assertEqual(stored_phone, phone)

        invalid_numbers = (
            ("letters@example.com", "not a phone"),
            ("wrong-length@example.com", "0770090012"),
            ("formatted@example.com", "07700 900123"),
            ("international@example.com", "+447700900123"),
            ("wrong-prefix@example.com", "17700900123"),
            ("non-ascii@example.com", "٠٧٧٠٠٩٠٠١٢٣"),
        )
        for email, phone in invalid_numbers:
            with self.subTest(phone=phone):
                response = self.client.post(
                    "/register",
                    data=dict(registration, email=email, phone=phone),
                )
                self.assertEqual(response.status_code, 200)
                self.assertIn(b"phone number", response.data.lower())
                with closing(sqlite3.connect(app.config["DATABASE"])) as db:
                    user = db.execute(
                        "SELECT id FROM users WHERE email = ?",
                        (email,),
                    ).fetchone()
                self.assertIsNone(user)

    def test_registration_validates_name_email_and_password(self):
        valid_response = self.client.post(
            "/register",
            data={
                "full_name": "Élodie O'Connor-Smith",
                "email": "alex7@example.com",
                "phone": "",
                "password": "Abcdef1!",
                "confirm_password": "Abcdef1!",
            },
        )
        self.assertEqual(valid_response.status_code, 302)
        with closing(sqlite3.connect(app.config["DATABASE"])) as db:
            created_user = db.execute(
                "SELECT full_name FROM users WHERE email = ?",
                ("alex7@example.com",),
            ).fetchone()
        self.assertEqual(created_user[0], "Élodie O'Connor-Smith")

        invalid_submissions = (
            (
                "Jordan2",
                "name-with-number@example.com",
                "StrongPass1!",
                "letters, spaces, apostrophes, or hyphens",
            ),
            (
                "Valid Name",
                "not-an-email",
                "StrongPass1!",
                "valid email address",
            ),
            (
                "Valid Name",
                "no-special@example.com",
                "Password123",
                "special character",
            ),
            (
                "Valid Name",
                "short-password@example.com",
                "Short!",
                "at least 8 characters",
            ),
        )
        for full_name, email, password, expected_message in invalid_submissions:
            with self.subTest(email=email):
                response = self.client.post(
                    "/register",
                    data={
                        "full_name": full_name,
                        "email": email,
                        "phone": "",
                        "password": password,
                        "confirm_password": password,
                    },
                )
                self.assertEqual(response.status_code, 200)
                self.assertIn(expected_message.encode(), response.data)
                with closing(sqlite3.connect(app.config["DATABASE"])) as db:
                    user = db.execute(
                        "SELECT id FROM users WHERE email = ?",
                        (email,),
                    ).fetchone()
                self.assertIsNone(user)

    def test_create_user_command_rejects_invalid_phone_number(self):
        result = app.test_cli_runner().invoke(
            args=["create-user", "--role", "staff"],
            input=(
                "Invalid Phone\ninvalid-phone-staff@example.com\n12345\n"
                "SecurePass123!\nSecurePass123!\n"
            ),
        )
        self.assertEqual(result.exit_code, 1)
        self.assertIn("11-digit UK phone number", result.output)
        with closing(sqlite3.connect(app.config["DATABASE"])) as db:
            user = db.execute(
                "SELECT id FROM users WHERE email = ?",
                ("invalid-phone-staff@example.com",),
            ).fetchone()
        self.assertIsNone(user)

    def test_create_user_command_validates_name_email_and_password(self):
        invalid_accounts = (
            (
                "Numeric2 Name",
                "valid-name@example.com",
                "SecurePass123!",
                "letters, spaces, apostrophes, or hyphens",
            ),
            (
                "Valid Name",
                "not-an-email",
                "SecurePass123!",
                "valid email address",
            ),
            (
                "Valid Name",
                "weak-password@example.com",
                "Password123",
                "special character",
            ),
        )
        runner = app.test_cli_runner()
        for full_name, email, password, expected_message in invalid_accounts:
            with self.subTest(email=email):
                result = runner.invoke(
                    args=["create-user", "--role", "staff"],
                    input=(
                        "{}\n{}\n\n{}\n{}\n".format(
                            full_name, email, password, password
                        )
                    ),
                )
                self.assertEqual(result.exit_code, 1)
                self.assertIn(expected_message, result.output)
                with closing(sqlite3.connect(app.config["DATABASE"])) as db:
                    user = db.execute(
                        "SELECT id FROM users WHERE email = ?",
                        (email,),
                    ).fetchone()
                self.assertIsNone(user)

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

    def test_dashboard_exposes_logout_and_member_account_deletion(self):
        dashboard = self.client.get("/dashboard")
        self.assertEqual(dashboard.status_code, 200)
        self.assertIn(b"Log out", dashboard.data)
        self.assertIn(b"Delete account", dashboard.data)

        delete_page = self.client.get("/account/delete")
        self.assertEqual(delete_page.status_code, 200)
        self.assertIn(b"Delete your account?", delete_page.data)
        self.assertIn(b"travel records.", delete_page.data)

        logout_response = self.client.post("/logout")
        self.assertEqual(logout_response.status_code, 302)
        with self.client.session_transaction() as user_session:
            self.assertNotIn("user_id", user_session)

    def test_member_deletion_anonymizes_profile_and_invalidates_sessions(self):
        journey_date = (date.today() + timedelta(days=1)).isoformat()
        add_notification(self.user_id, "A retained booking update")
        with closing(sqlite3.connect(app.config["DATABASE"])) as db:
            db.execute(
                """
                INSERT INTO bookings (user_id, train_id, journey_date, seat_number)
                VALUES (?, ?, ?, ?)
                """,
                (self.user_id, self.train_id, journey_date, 29),
            )
            db.execute(
                """
                INSERT INTO login_attempts (email, ip_address, attempted_at)
                VALUES (?, ?, ?)
                """,
                ("test@example.com", "127.0.0.1", 1),
            )
            db.commit()

        other_client = app.test_client()
        with other_client.session_transaction() as other_session:
            other_session["user_id"] = self.user_id
            other_session["user_email"] = "test@example.com"
            other_session["user_name"] = "Test User"
            other_session["user_role"] = "member"

        wrong_password = self.client.post(
            "/account/delete",
            data={"password": "wrong-password", "confirm_delete": "yes"},
        )
        self.assertEqual(wrong_password.status_code, 200)
        self.assertIn(b"Your password is incorrect", wrong_password.data)

        missing_confirmation = self.client.post(
            "/account/delete",
            data={"password": "password123"},
        )
        self.assertEqual(missing_confirmation.status_code, 200)
        self.assertIn(b"Confirm that you want to delete", missing_confirmation.data)

        deletion = self.client.post(
            "/account/delete",
            data={"password": "password123", "confirm_delete": "yes"},
        )
        self.assertEqual(deletion.status_code, 302)
        with self.client.session_transaction() as user_session:
            self.assertNotIn("user_id", user_session)

        with closing(sqlite3.connect(app.config["DATABASE"])) as db:
            deleted_user = db.execute(
                """
                SELECT full_name, email, phone, password_hash, deleted_at
                FROM users WHERE id = ?
                """,
                (self.user_id,),
            ).fetchone()
            booking_count = db.execute(
                "SELECT COUNT(*) FROM bookings WHERE user_id = ?",
                (self.user_id,),
            ).fetchone()[0]
            notification_count = db.execute(
                "SELECT COUNT(*) FROM notifications WHERE user_id = ?",
                (self.user_id,),
            ).fetchone()[0]
            login_attempt_count = db.execute(
                "SELECT COUNT(*) FROM login_attempts WHERE email = ?",
                ("test@example.com",),
            ).fetchone()[0]
        self.assertEqual(deleted_user[0], "Deleted account")
        self.assertTrue(deleted_user[1].startswith("deleted-user-"))
        self.assertTrue(deleted_user[1].endswith("@invalid.local"))
        self.assertIsNone(deleted_user[2])
        self.assertIsNotNone(deleted_user[4])
        self.assertFalse(check_password_hash(deleted_user[3], "password123"))
        self.assertEqual(booking_count, 1)
        self.assertEqual(notification_count, 1)
        self.assertEqual(login_attempt_count, 0)

        revoked_session_response = other_client.get("/dashboard")
        self.assertEqual(revoked_session_response.status_code, 302)
        with other_client.session_transaction() as other_session:
            self.assertNotIn("user_id", other_session)
        old_email_login = other_client.post(
            "/",
            data={"email": "test@example.com", "password": "password123"},
        )
        self.assertIn(b"Email or password is incorrect", old_email_login.data)

    def test_only_members_can_open_account_deletion(self):
        with self.client.session_transaction() as user_session:
            user_session["user_id"] = self.staff_user_id
            user_session["user_email"] = "staff@example.com"
            user_session["user_name"] = "Support Staff"
            user_session["user_role"] = "staff"

        response = self.client.get("/account/delete")
        self.assertEqual(response.status_code, 403)

    def test_bootstrap_admin_creates_only_the_first_privileged_account(self):
        with closing(sqlite3.connect(app.config["DATABASE"])) as db:
            db.execute("DELETE FROM users WHERE role = 'admin'")
            db.commit()
        runner = app.test_cli_runner()
        invalid_password = runner.invoke(
            args=["bootstrap-admin"],
            input=(
                "Weak Password Admin\nweak-admin@example.com\n\n"
                "Password1234\nPassword1234\n"
            ),
        )
        self.assertEqual(invalid_password.exit_code, 1)
        self.assertIn("special character", invalid_password.output)

        invalid_phone = runner.invoke(
            args=["bootstrap-admin"],
            input=(
                "Invalid Phone Admin\ninvalid-admin@example.com\n12345\n"
                "SecurePassword123!\nSecurePassword123!\n"
            ),
        )
        self.assertEqual(invalid_phone.exit_code, 1)
        self.assertIn("11-digit UK phone number", invalid_phone.output)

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
                user_columns = {
                    row[1] for row in db.execute("PRAGMA table_info(users)")
                }
                notifications_table = db.execute(
                    """
                    SELECT 1 FROM sqlite_master
                    WHERE type = 'table' AND name = 'notifications'
                    """
                ).fetchone()
            self.assertEqual(payment_status, "not_required")
            self.assertIn("paypal_order_id", columns)
            self.assertIn("payment_method", columns)
            self.assertIn("paypal_capture_id", columns)
            self.assertIn("deleted_at", user_columns)
            self.assertIsNotNone(notifications_table)
        finally:
            app.config["DATABASE"] = os.path.join(
                self.temp_dir.name, "test.db"
            )


if __name__ == "__main__":
    unittest.main()
