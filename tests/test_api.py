"""End-to-end API tests against a real server on a temporary database."""

import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

from labbook import config, db, server

TOKEN = "test-admin-token"


class ApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls._saved = (config.DB_PATH, config.ADMIN_TOKEN)
        config.DB_PATH = os.path.join(cls.tmp.name, "api.db")
        config.ADMIN_TOKEN = TOKEN
        db.init_db().close()
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        # Put the campus clock at 08:00 on the first day that has slots
        day = cls.get("/api/state")[1]["days"][0]
        cls.day = day
        cls.post("/api/clock", {"action": "set", "at": f"{day} 08:00"}, admin=True)

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        config.DB_PATH, config.ADMIN_TOKEN = cls._saved
        cls.tmp.cleanup()

    # ---- helpers
    @classmethod
    def request(cls, path, data=None, admin=False, raw=None, headers=None):
        h = {"Content-Type": "application/json", **(headers or {})}
        if admin:
            h["X-Admin-Token"] = TOKEN
        body = raw if raw is not None else (json.dumps(data).encode() if data is not None else None)
        req = urllib.request.Request(cls.base + path, data=body, headers=h, method="POST" if body is not None else "GET")
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.status, r.read(), dict(r.headers)
        except urllib.error.HTTPError as e:
            return e.code, e.read(), dict(e.headers)

    @classmethod
    def get(cls, path):
        status, body, _ = cls.request(path)
        return status, json.loads(body)

    @classmethod
    def post(cls, path, data, admin=False):
        status, body, _ = cls.request(path, data, admin=admin)
        return status, json.loads(body)

    def slot(self, hour):
        return f"{self.day.replace('-', '')}-{hour:02d}00"

    # ---- pages & static
    def test_pages_and_assets(self):
        for path, ctype in [("/", "text/html"), ("/checkin?machine=L1-M01", "text/html"), ("/app.js", "javascript"),
                            ("/style.css", "text/css"), ("/illustrations/04-booking-confirmed.svg", "image/svg+xml"),
                            ("/img/lab-scene.webp", "image/webp")]:
            status, _, headers = self.request(path)
            self.assertEqual(status, 200, path)
            self.assertIn(ctype, headers["Content-Type"], path)
            self.assertEqual(headers["X-Content-Type-Options"], "nosniff")

    def test_unknown_page_and_traversal_get_404_page(self):
        for path in ("/nope", "/../labbook/config.py", "/%2e%2e/run.py"):
            status, body, headers = self.request(path)
            self.assertEqual(status, 404, path)
            self.assertIn(b"couldn't find that page", body)
        self.assertEqual(self.get("/api/nope")[0], 404)

    # ---- student flow
    def test_book_duplicate_cancel(self):
        s, r = self.post("/api/book", {"student_id": "S0101", "slot_id": self.slot(16), "preferred_lab": "LAB2"})
        self.assertTrue(r["ok"], r)
        self.assertTrue(r["booking"]["machine_id"].startswith("L2-"))
        s, r = self.post("/api/book", {"student_id": "S0101", "slot_id": self.slot(16)})
        self.assertFalse(r["ok"])
        self.assertIn("already", r["reason"])
        st, info = self.get("/api/student?id=S0101")
        self.assertEqual(st, 200)
        self.assertEqual(len([b for b in info["bookings"] if b["status"] == "BOOKED"]), 1)
        s, r = self.post("/api/cancel", {"student_id": "S0101", "slot_id": self.slot(16)})
        self.assertTrue(r["ok"])

    def test_checkin_rules(self):
        self.post("/api/book", {"student_id": "S0202", "slot_id": self.slot(9)})
        mine = [b for b in self.get("/api/student?id=S0202")[1]["bookings"] if b["status"] == "BOOKED"][0]
        code = lambda m: self.get(f"/api/qr?machine={m}&format=json")  # noqa: E731  (admin: token below)
        _, body, _ = self.request(f"/api/qr?machine={mine['machine_id']}&format=json", admin=True)
        payload = json.loads(body)["payload"]
        self.assertEqual(code(mine["machine_id"])[0], 401)  # QR codes are for lab assistants only
        self.assertEqual(self.post("/api/checkin", {"student_id": "S0202", "qr": payload})[1]["code"], "TOO_EARLY")
        self.post("/api/clock", {"action": "set", "at": f"{self.day} 08:55"}, admin=True)
        wrong = "L6-M40" if mine["machine_id"] != "L6-M40" else "L6-M39"
        _, body, _ = self.request(f"/api/qr?machine={wrong}&format=json", admin=True)
        r = self.post("/api/checkin", {"student_id": "S0202", "qr": json.loads(body)["payload"]})[1]
        self.assertEqual(r["code"], "WRONG_MACHINE")
        self.assertEqual(self.post("/api/checkin", {"student_id": "S0202", "qr": "not a code"})[1]["code"], "INVALID_QR")
        r = self.post("/api/checkin", {"student_id": "s0202 ", "qr": payload})[1]
        self.assertTrue(r["ok"], r)
        slot = self.get(f"/api/slot?id={self.slot(9)}")[1]
        m = [x for l in slot["labs"] for x in l["machines"] if x["id"] == mine["machine_id"]][0]
        self.assertEqual((m["state"], m["checkin_source"]), ("in_use", "QR"))
        self.assertEqual(m["checked_in_at"][11:16], "08:55")
        self.post("/api/clock", {"action": "set", "at": f"{self.day} 08:00"}, admin=True)

    def test_qr_images_and_sheet(self):
        status, png, headers = self.request("/api/qr?machine=L2-M07&format=png&download=1", admin=True)
        self.assertEqual(status, 200)
        self.assertTrue(png.startswith(b"\x89PNG"))
        self.assertIn("labslot-L2-M07.png", headers["Content-Disposition"])
        status, svg, headers = self.request("/api/qr?machine=L2-M07", admin=True)
        self.assertIn("image/svg+xml", headers["Content-Type"])
        self.assertIn(b"L2-M07", svg)
        self.assertEqual(self.request("/api/qr?machine=L9-M99", admin=True)[0], 400)
        status, body, _ = self.request("/api/qr/sheet?lab=LAB3", admin=True)
        sheet = json.loads(body)
        self.assertEqual(len(sheet["machines"]), 40)
        self.assertEqual(self.get("/api/changes")[0], 200)
        status, css, _ = self.request("/fonts.css")
        self.assertIn(b"Graphik", css)

    def test_slots_and_lab_views(self):
        st, r = self.get(f"/api/slots?date={self.day}&student_id=S0001")
        self.assertEqual(st, 200)
        self.assertEqual(len(r["slots"]), 8)
        st, d = self.get(f"/api/slot?id={self.slot(10)}")
        self.assertEqual(sum(len(l["machines"]) for l in d["labs"]), 240)
        self.assertIn("utilization", d["summary"])
        self.assertEqual(self.get("/api/slot?id=nope")[0], 404)
        self.assertEqual(self.get("/api/student?id=S9999")[0], 404)
        self.assertGreater(len(self.get("/api/students?q=S00")[1]["students"]), 0)

    # ---- errors & validation
    def test_bad_requests(self):
        self.assertEqual(self.post("/api/book", {"slot_id": self.slot(10)})[0], 400)  # missing student
        status, body, _ = self.request("/api/book", raw=b"{not json")
        self.assertEqual(status, 400)
        self.assertIn(b"valid JSON", body)
        status, _, _ = self.request("/api/book", raw=b"[1,2]")
        self.assertEqual(status, 400)
        status, _, _ = self.request("/api/book", raw=b"x" * (config.MAX_BODY_BYTES + 1))
        self.assertEqual(status, 413)
        self.assertFalse(self.post("/api/book", {"student_id": "S0001", "slot_id": "nope"})[1]["ok"])
        self.assertFalse(self.post("/api/book", {"student_id": "ZZZ", "slot_id": self.slot(10)})[1]["ok"])
        self.assertEqual(self.post("/api/clock", {"action": "fly"}, admin=True)[0], 400)

    def test_admin_routes_need_token(self):
        for path in ("/api/clock", "/api/release", "/api/seed", "/api/reset"):
            self.assertEqual(self.post(path, {"action": "advance", "minutes": 1})[0], 401, path)
        status, _, _ = self.request("/api/reset", {}, headers={"X-Admin-Token": "wrong"})
        self.assertEqual(status, 401)
        self.assertTrue(self.post("/api/release", {}, admin=True)[1]["ok"])
        self.assertTrue(self.get("/api/state")[1]["admin_required"])

    # ---- live campus
    def test_seed_and_fast_forward_reallocates(self):
        day2 = self.get("/api/state")[1]["days"][1]
        s, r = self.post("/api/seed", {"date": day2, "seed": 3}, admin=True)
        self.assertTrue(r["ok"])
        self.assertGreater(r["waitlisted"], 0)
        self.post("/api/clock", {"action": "set", "at": f"{day2} 12:30"}, admin=True)
        d = self.get(f"/api/slot?id={day2.replace('-', '')}-1200")[1]["summary"]
        self.assertGreater(d["checked_in"], 0)
        self.assertGreater(d["released"], 0)
        self.assertGreater(d["reallocated"], 0)
        self.post("/api/clock", {"action": "set", "at": f"{self.day} 08:00"}, admin=True)

    def test_simulation_endpoint(self):
        s, r = self.post("/api/simulate", {"weeks": 1, "days": 1, "students": 400, "peak_demand": 300, "offpeak_demand": 120})
        self.assertEqual(s, 200)
        self.assertEqual(len(r["manual"]["weeks"]), 1)
        self.assertGreaterEqual(r["proposed"]["totals"]["used"], r["manual"]["totals"]["used"])
        self.assertTrue(r["summary"])

    def test_health(self):
        self.assertTrue(self.get("/api/health")[1]["ok"])


if __name__ == "__main__":
    unittest.main()
