"""Engine tests. Run: python -m unittest discover tests"""

import sqlite3
import unittest
from datetime import datetime, timedelta

from labbook import db, engine, live, simulation

START = datetime(2027, 1, 4, 10, 0)


def make(machines=2, students=10):
    conn = db.connect(":memory:")
    db.create_schema(conn)
    db.seed_static(conn, labs=1, per_lab=machines, students=students)
    with db.tx(conn):
        sid = db.add_slot(conn, START)
    return conn, sid


def at(minutes):
    return START + timedelta(minutes=minutes)


def status(conn, student, slot):
    row = conn.execute("SELECT status FROM bookings WHERE student_id = ? AND slot_id = ? ORDER BY id DESC LIMIT 1",
                       (student, slot)).fetchone()
    return row[0] if row else None


class BookingTests(unittest.TestCase):
    def test_book_and_duplicate(self):
        conn, sid = make()
        self.assertTrue(engine.book_slot(conn, "S0001", sid, now=at(-60))["ok"])
        r = engine.book_slot(conn, "S0001", sid, now=at(-59))
        self.assertFalse(r["ok"])
        self.assertIn("already", r["reason"])

    def test_full_slot_goes_to_waitlist(self):
        conn, sid = make(machines=1)
        engine.book_slot(conn, "S0001", sid, now=at(-60))
        r = engine.book_slot(conn, "S0002", sid, now=at(-50))
        self.assertTrue(r["waitlisted"])
        self.assertEqual(r["position"], 1)
        self.assertFalse(engine.book_slot(conn, "S0002", sid, now=at(-40))["ok"])  # duplicate waitlist

    def test_cannot_book_after_grace(self):
        conn, sid = make()
        self.assertFalse(engine.book_slot(conn, "S0001", sid, now=at(6))["ok"])
        self.assertTrue(engine.book_slot(conn, "S0001", sid, now=at(5))["ok"])

    def test_preferred_lab(self):
        conn = db.connect(":memory:")
        db.create_schema(conn)
        db.seed_static(conn, labs=2, per_lab=2, students=5)
        with db.tx(conn):
            sid = db.add_slot(conn, START)
        r = engine.book_slot(conn, "S0001", sid, preferred_lab="LAB2", now=at(-60))
        self.assertEqual(r["booking"]["machine_id"], "L2-M01")

    def test_database_blocks_double_booking_a_machine(self):
        conn, sid = make()
        engine.book_slot(conn, "S0001", sid, now=at(-60))
        with self.assertRaises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO bookings (student_id, slot_id, machine_id, status, booked_at, check_in_deadline) "
                         "VALUES ('S0002', ?, 'L1-M01', 'BOOKED', 'x', 'x')", (sid,))

    def test_cancel_promotes_waitlist(self):
        conn, sid = make(machines=1)
        engine.book_slot(conn, "S0001", sid, now=at(-60))
        engine.book_slot(conn, "S0002", sid, now=at(-50))
        r = engine.cancel_booking(conn, "S0001", sid, now=at(-30))
        self.assertEqual(r["promoted"]["student_id"], "S0002")
        self.assertEqual(status(conn, "S0002", sid), "BOOKED")


class ReleaseTests(unittest.TestCase):
    def test_no_release_inside_grace(self):
        conn, sid = make(machines=1)
        engine.book_slot(conn, "S0001", sid, now=at(-60))
        engine.book_slot(conn, "S0002", sid, now=at(-50))
        self.assertEqual(engine.release_unclaimed_slots(conn, at(5))["released"], [])

    def test_release_after_grace_when_someone_waits(self):
        conn, sid = make(machines=1)
        engine.book_slot(conn, "S0001", sid, now=at(-60))
        engine.book_slot(conn, "S0002", sid, now=at(-50))
        r = engine.release_unclaimed_slots(conn, at(6))
        self.assertEqual(len(r["released"]), 1)
        self.assertEqual(r["reassigned"][0]["student_id"], "S0002")
        self.assertEqual(r["reassigned"][0]["check_in_deadline"], db.ts(at(11)))
        self.assertEqual(status(conn, "S0001", sid), "NO_SHOW")
        self.assertIn("released", engine.check_in(conn, "S0001", now=at(7))["reason"])

    def test_late_check_in_kept_when_nobody_waits(self):
        conn, sid = make(machines=2)
        engine.book_slot(conn, "S0001", sid, now=at(-60))
        self.assertEqual(engine.release_unclaimed_slots(conn, at(20))["released"], [])
        r = engine.check_in(conn, "S0001", "L1-M01", now=at(20))
        self.assertTrue(r["ok"] and r["late"])

    def test_wrong_machine_and_too_early(self):
        conn, sid = make()
        engine.book_slot(conn, "S0001", sid, now=at(-60))
        self.assertFalse(engine.check_in(conn, "S0001", "L1-M01", now=at(-30))["ok"])  # check-in not open yet
        self.assertIn("Wrong machine", engine.check_in(conn, "S0001", "L1-M02", now=at(0))["reason"])
        self.assertTrue(engine.check_in(conn, "S0001", "L1-M01", now=at(-5))["ok"])

    def test_waitlist_penalises_no_shows(self):
        conn, sid = make(machines=1)
        conn.execute("UPDATE students SET no_show_count = 2 WHERE id = 'S0002'")
        engine.book_slot(conn, "S0001", sid, now=at(-60))
        engine.book_slot(conn, "S0002", sid, now=at(-50))  # earlier, but 2 no-shows = +20 min
        engine.book_slot(conn, "S0003", sid, now=at(-40))
        r = engine.release_unclaimed_slots(conn, at(6))
        self.assertEqual(r["reassigned"][0]["student_id"], "S0003")

    def test_close_marks_no_show_and_expires_waitlist(self):
        conn, sid = make(machines=1)
        engine.book_slot(conn, "S0001", sid, now=at(-60))
        engine.check_in(conn, "S0001", now=at(0))
        engine.book_slot(conn, "S0002", sid, now=at(-50))
        closed = engine.close_finished_slots(conn, at(60))
        self.assertEqual(closed[0]["expired"], 1)
        self.assertEqual(status(conn, "S0001", sid), "CHECKED_IN")


class LiveAndSimulationTests(unittest.TestCase):
    def test_live_tick_auto_checks_in_simulated_student(self):
        conn, sid = make(machines=1)
        engine.book_slot(conn, "S0001", sid, now=at(-60))
        conn.execute("INSERT INTO sim_arrivals (student_id, slot_id, arrive_at) VALUES ('S0001', ?, ?)",
                     (sid, db.ts(at(2))))
        live.set_clock(conn, at(-1))
        live.advance(conn, 4)
        self.assertEqual(status(conn, "S0001", sid), "CHECKED_IN")

    def test_small_simulation_is_deterministic(self):
        p = simulation.Params(weeks=1, days=1, students=300, peak_demand=300, offpeak_demand=150)
        a, b = simulation.run(p), simulation.run(p)
        self.assertEqual(a["proposed"]["totals"], b["proposed"]["totals"])
        self.assertGreaterEqual(a["proposed"]["totals"]["used"], a["manual"]["totals"]["used"])


if __name__ == "__main__":
    unittest.main()
