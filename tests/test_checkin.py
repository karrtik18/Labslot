"""QR check-in scenarios, end to end through the server's check-in handler (QR text in, booking out)."""

import unittest
from datetime import timedelta

from labbook import config, db, engine, qr, server
from tests.test_engine import START, at, make, status


class QRCheckInTests(unittest.TestCase):
    def setUp(self):
        self._saved = config.QR_SECRET
        config.QR_SECRET = ""
        # 2 machines, so a third student ends up on the waitlist
        self.conn, self.slot = make(machines=2, students=12)
        self.clock = START - timedelta(minutes=60)

    def tearDown(self):
        config.QR_SECRET = self._saved
        self.conn.close()

    def code(self, machine):
        return qr.machine_payload(self.conn, "https://labs.example.edu", machine)

    def scan(self, student, machine=None, minutes=None, text=None):
        """What /api/checkin does, with the campus clock at START + minutes."""
        now = at(minutes)
        try:
            m = qr.parse_payload(self.conn, text if text is not None else self.code(machine))
        except qr.QRError as e:
            return {"ok": False, "code": "INVALID_QR", "reason": str(e)}
        return engine.check_in(self.conn, student, m, now=now, source="QR")

    def book(self, student, minutes=-60):
        return engine.book_slot(self.conn, student, self.slot, now=at(minutes))

    def row(self, student):
        return self.conn.execute("SELECT * FROM bookings WHERE student_id = ? AND slot_id = ? ORDER BY id DESC LIMIT 1",
                                 (student, self.slot)).fetchone()

    # 1. Successful QR check-in
    def test_successful_qr_checkin(self):
        m = self.book("S0001")["booking"]["machine_id"]
        r = self.scan("S0001", m, minutes=2)
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["code"], "CHECKED_IN")
        b = self.row("S0001")
        self.assertEqual(b["status"], "CHECKED_IN")
        self.assertEqual(b["checked_in_at"], db.ts(at(2)))
        self.assertEqual(b["checkin_source"], "QR")
        ev = self.conn.execute("SELECT detail FROM events WHERE kind = 'CHECKED_IN'").fetchone()
        self.assertIn("QR scan", ev[0])

    # 2. Incorrect machine QR code
    def test_wrong_machine(self):
        m = self.book("S0001")["booking"]["machine_id"]
        other = "L1-M02" if m == "L1-M01" else "L1-M01"
        r = self.scan("S0001", other, minutes=0)
        self.assertEqual(r["code"], "WRONG_MACHINE")
        self.assertIn(m, r["reason"])
        self.assertEqual(status(self.conn, "S0001", self.slot), "BOOKED")

    # 3. Invalid or expired booking
    def test_no_booking_unknown_student_and_ended_slot(self):
        self.assertEqual(self.scan("S0005", "L1-M01", minutes=0)["code"], "NO_BOOKING")
        self.assertEqual(self.scan("S9999", "L1-M01", minutes=0)["code"], "UNKNOWN_STUDENT")
        self.book("S0002")
        engine.close_finished_slots(self.conn, now=at(61))          # slot ended at 60
        self.assertEqual(status(self.conn, "S0002", self.slot), "NO_SHOW")
        r = self.scan("S0002", self.row("S0002")["machine_id"], minutes=65)
        self.assertEqual(r["code"], "SLOT_ENDED")

    def test_cancelled_booking(self):
        m = self.book("S0001")["booking"]["machine_id"]
        engine.cancel_booking(self.conn, "S0001", self.slot, now=at(-30))
        self.assertEqual(self.scan("S0001", m, minutes=0)["code"], "CANCELLED")

    def test_waitlisted_student_cannot_check_in(self):
        self.book("S0001"); self.book("S0002"); self.book("S0003", -50)
        r = self.scan("S0003", "L1-M01", minutes=0)
        self.assertEqual(r["code"], "WAITLISTED")
        self.assertIn("#1", r["reason"])

    # 4. Duplicate QR scan
    def test_duplicate_scan(self):
        m = self.book("S0001")["booking"]["machine_id"]
        self.assertTrue(self.scan("S0001", m, minutes=1)["ok"])
        r = self.scan("S0001", m, minutes=3)
        self.assertTrue(r["ok"])
        self.assertTrue(r["already"])
        self.assertEqual(r["code"], "ALREADY_CHECKED_IN")
        self.assertEqual(self.row("S0001")["checked_in_at"], db.ts(at(1)))  # unchanged
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM events WHERE kind = 'CHECKED_IN'").fetchone()[0], 1)

    # 5. Check-in outside the permitted time
    def test_too_early_and_deadline_with_waitlist(self):
        m = self.book("S0001")["booking"]["machine_id"]
        r = self.scan("S0001", m, minutes=-30)
        self.assertEqual(r["code"], "TOO_EARLY")
        self.assertIn("09:50", r["reason"])
        self.assertTrue(self.scan("S0001", m, minutes=-10)["ok"])  # window opens 10 min before

    def test_after_deadline_someone_waiting_is_refused(self):
        m1 = self.book("S0001")["booking"]["machine_id"]
        self.book("S0002"); self.book("S0003", -50)           # S0003 waiting
        # release job hasn't run (no tick): a scan 3 min after the deadline still loses to the waitlist
        r = self.scan("S0001", m1, minutes=config.GRACE_MINUTES + 3)
        self.assertEqual(r["code"], "DEADLINE_PASSED")
        self.assertEqual(status(self.conn, "S0001", self.slot), "BOOKED")

    def test_after_deadline_nobody_waiting_is_late_but_allowed(self):
        m = self.book("S0001")["booking"]["machine_id"]
        r = self.scan("S0001", m, minutes=20)
        self.assertTrue(r["ok"])
        self.assertTrue(r["late"])

    # 6. No-show and automatic reassignment, 7. reassigned student checks in, 8. original student refused
    def test_no_show_reassignment_and_who_can_check_in(self):
        m1 = self.book("S0001")["booking"]["machine_id"]
        self.book("S0002"); self.book("S0003", -50)
        self.assertTrue(self.scan("S0002", self.row("S0002")["machine_id"], minutes=1)["ok"])
        out = engine.release_unclaimed_slots(self.conn, now=at(config.GRACE_MINUTES + 1))
        self.assertEqual([b["student_id"] for b in out["released"]], ["S0001"])
        new = out["reassigned"][0]
        self.assertEqual((new["student_id"], new["machine_id"]), ("S0003", m1))
        self.assertEqual(status(self.conn, "S0002", self.slot), "CHECKED_IN")  # checked in: never released
        # 8. the original holder scans the same sticker
        r = self.scan("S0001", m1, minutes=config.GRACE_MINUTES + 2)
        self.assertEqual(r["code"], "RELEASED")
        self.assertIn("waitlist", r["reason"])
        # 7. the promoted student uses the same machine's QR code inside their fresh window
        deadline = db.parse(self.row("S0003")["check_in_deadline"])
        self.assertEqual(deadline, at(config.GRACE_MINUTES + 1 + config.GRACE_MINUTES))
        r = self.scan("S0003", m1, minutes=config.GRACE_MINUTES + 4)
        self.assertTrue(r["ok"], r)
        self.assertEqual(self.row("S0003")["checkin_source"], "QR")
        self.assertEqual(self.row("S0003")["promoted"], 1)

    def test_checked_in_machine_is_not_released(self):
        m = self.book("S0001")["booking"]["machine_id"]
        self.book("S0002"); self.book("S0003", -50)
        self.scan("S0001", m, minutes=0)
        out = engine.release_unclaimed_slots(self.conn, now=at(30))
        self.assertNotIn("S0001", [b["student_id"] for b in out["released"]])
        self.assertEqual(status(self.conn, "S0001", self.slot), "CHECKED_IN")

    def test_release_then_scan_never_both(self):
        """The release job and a late scan touch the same row; whichever commits first wins."""
        m1 = self.book("S0001")["booking"]["machine_id"]
        self.book("S0002"); self.book("S0003", -50)
        engine.release_unclaimed_slots(self.conn, now=at(config.GRACE_MINUTES + 1))
        self.scan("S0001", m1, minutes=config.GRACE_MINUTES + 1)
        rows = self.conn.execute("SELECT status FROM bookings WHERE machine_id = ? AND slot_id = ? "
                                 "AND status IN ('BOOKED','CHECKED_IN')", (m1, self.slot)).fetchall()
        self.assertEqual(len(rows), 1)  # exactly one active holder (S0003)
        self.assertEqual(status(self.conn, "S0001", self.slot), "NO_SHOW")

    # 9. Invalid or malformed QR code
    def test_invalid_and_malformed_codes(self):
        self.book("S0001")
        good = self.code("L1-M01")
        cases = ["", "hello world", "https://evil.example/checkin?m=L1-M01&k=000000000000",
                 good.replace("L1-M01", "L1-M02"), good + "x", "https://labs.example.edu/checkin?m=L1-M01",
                 "https://labs.example.edu/checkin?m=L1%20M01&k=abc", "x" * 500]
        for text in cases:
            r = self.scan("S0001", text=text, minutes=0)
            self.assertEqual(r.get("code"), "INVALID_QR", text)
        self.assertEqual(status(self.conn, "S0001", self.slot), "BOOKED")

    def test_simulated_checkins_are_marked(self):
        m = self.book("S0001")["booking"]["machine_id"]
        engine.check_in(self.conn, "S0001", m, now=at(0), source="SIM")
        self.assertEqual(self.row("S0001")["checkin_source"], "SIM")
        self.book("S0002")
        engine.check_in(self.conn, "S0002", self.row("S0002")["machine_id"], now=at(0), source="MANUAL")
        self.assertEqual(self.row("S0002")["checkin_source"], "MANUAL")

    def test_server_handler_uses_qr(self):
        m = self.book("S0001")["booking"]["machine_id"]
        conn = self.conn
        from labbook import live
        live.set_clock(conn, at(1))
        r = server.checkin(conn, {}, {"student_id": "s0001", "qr": self.code(m)})
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["scanned"], m)
        r = server.checkin(conn, {}, {"student_id": "S0001", "machine_id": m})
        self.assertEqual(r["code"], "INVALID_QR")  # a bare machine id is not a scan


if __name__ == "__main__":
    unittest.main()
