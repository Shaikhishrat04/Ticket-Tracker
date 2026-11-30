import os
import re
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import date, timedelta

from app import app, init_db, insert_user


class TrainBookingTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.original_database = app.config["DATABASE"]
        self.original_csrf = app.config.get("WTF_CSRF_ENABLED", True)
        app.config["DATABASE"] = os.path.join(self.temp_dir.name, "test.db")
        app.config["WTF_CSRF_ENABLED"] = False
        init_db()
        insert_user("Test User", "test@example.com", None, "member", "password123")
        with closing(sqlite3.connect(app.config["DATABASE"])) as db:
            self.user_id = db.execute(
                "SELECT id FROM users WHERE email = ?", ("test@example.com",)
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
        bookings_response = self.client.get("/bookings")
        self.assertIn(b"49.50", bookings_response.data)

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


if __name__ == "__main__":
    unittest.main()
