"""Predictions: features, exported models, recommendations, forecast, waitlist chance, API access."""

import json
import os
import random
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from http.server import ThreadingHTTPServer

from labbook import behaviour, config, db, engine, live, ml, server

MON = datetime(2027, 1, 4)
NOW = MON - timedelta(hours=2)


def campus(labs=6, per_lab=5, students=60):
    conn = db.connect(":memory:")
    db.create_schema(conn)
    db.seed_static(conn, labs=labs, per_lab=per_lab, students=students)
    db.seed_slots(conn, MON, weeks=1)
    return conn


def slot(conn, hour, day=0):
    return engine.get_slot(conn, db.slot_id_for(MON + timedelta(days=day, hours=hour)))


class CalendarTests(unittest.TestCase):
    def test_semester_weeks(self):
        self.assertEqual(behaviour.semester_week(datetime(2027, 1, 4)), 1)
        self.assertEqual(behaviour.semester_week(datetime(2026, 12, 23)), 0)
        self.assertEqual(behaviour.week_kind(datetime(2027, 2, 22)), "midterm")
        for i in range(800):  # never crashes, never leaves the range
            self.assertIn(behaviour.semester_week(datetime(2026, 1, 1) + timedelta(days=i)), range(0, 25))

    def test_no_weather_forecast_beyond_a_week(self):
        far = [behaviour.weather_outlook(NOW + timedelta(days=d), NOW) for d in range(8, 25)]
        self.assertEqual(len({f["rain_mm"] for f in far}), 1)  # monthly average, not the hidden future


class NoShowTests(unittest.TestCase):
    def risk(self, past, lead=10, start=MON + timedelta(hours=12), rain=0.0):
        return ml.predict(ml.load("no_show"), ml.no_show_features(past, start, lead, {"rain_mm": rain, "temp_c": 22}))

    def test_direction_of_effects(self):
        good, bad = [0] * 40, [1] * 40
        self.assertGreater(self.risk(bad), self.risk(good) + 0.3)
        mixed = [0, 1] * 20
        self.assertGreater(self.risk(mixed, lead=200), self.risk(mixed, lead=1))
        self.assertGreater(self.risk(mixed, rain=40), self.risk(mixed, rain=0))

    def test_feature_names_match_row(self):
        row = ml.no_show_features([], MON, 1, {"rain_mm": 0, "temp_c": 0})
        self.assertEqual(len(row), len(ml.NO_SHOW_FEATURES))
        self.assertEqual(set(ml.NO_SHOW_FEATURES), set(ml.FEATURE_GROUPS))

    def test_real_history_changes_risk(self):
        conn = campus(students=2100)
        new = "S2099"  # not in the demo history
        s = slot(conn, 12, day=4)
        base = ml._risk(ml._record(conn, [new], NOW)[new], MON + timedelta(days=4, hours=12), NOW, NOW)
        for h in range(9, 17):
            sl = slot(conn, h)
            engine.book_slot(conn, new, sl["id"], now=NOW)
        engine.close_finished_slots(conn, MON + timedelta(hours=18))
        later = MON + timedelta(hours=18)
        rec = ml._record(conn, [new], later)[new]
        self.assertEqual((rec["booked"], rec["missed"]), (8, 8))
        self.assertEqual(ml._record(conn, [new], NOW)[new]["booked"], 0)  # future outcomes are not visible
        self.assertGreater(ml._risk(rec, db.parse(s["start_at"]), NOW, NOW), base)

    def test_predictions_find_simulated_no_shows(self):
        """End to end: seeded students miss slots by habit; higher predicted risk must mean more no-shows."""
        conn = campus(per_lab=40, students=2000)
        live.set_clock(conn, NOW)
        live.seed_day(conn, "2027-01-04", {"seed": 5, "peak_demand": 200, "offpeak_demand": 200, "no_show_rate": 0.5})
        pairs = []
        for h in range(9, 17):
            sl = slot(conn, h)
            miss = {r[0]: r[1] is None for r in conn.execute("SELECT student_id, arrive_at FROM sim_arrivals WHERE slot_id=?", (sl["id"],))}
            pairs += [(b["risk"], miss[b["student_id"]]) for b in ml.slot_risks(conn, sl, NOW)["bookings"]]
        pairs.sort()
        third = len(pairs) // 3
        low, high = (sum(m for _, m in part) / third for part in (pairs[:third], pairs[-third:]))
        self.assertGreater(high, low + 0.2)

    def test_seeding_keeps_the_no_show_rate(self):
        reqs = [{"student": f"S{i:04d}", "requested_at": MON, "arrival": None if i % 2 else 1} for i in range(1, 201)]
        live._by_habit(random.Random(1), reqs, MON + timedelta(hours=12))
        self.assertEqual(sum(r["arrival"] is None for r in reqs), 100)


class RecommendTests(unittest.TestCase):
    def test_suggestions_are_bookable(self):
        conn = campus()
        full = slot(conn, 12)["id"]
        for i in range(1, 31):
            engine.book_slot(conn, f"S{i:04d}", full, now=NOW)
        mine = slot(conn, 11)["id"]
        engine.book_slot(conn, "S0050", mine, now=NOW)
        r = ml.recommend(conn, "S0050", NOW, top=6, day="2027-01-04")
        ids = [c["slot_id"] for c in r["recommendations"]]
        self.assertEqual(len(ids), 6)
        self.assertNotIn(full, ids)
        self.assertNotIn(mine, ids)
        for c in r["recommendations"]:
            self.assertTrue(engine.book_slot(conn, "S0050", c["slot_id"], c["labs"][0]["id"], now=NOW)["ok"])

    def test_one_per_day_and_personal(self):
        conn = campus()
        a, b = (ml.recommend(conn, s, NOW) for s in ("S0001", "S0002"))
        self.assertEqual(len({c["start_at"][:10] for c in a["recommendations"]}), 3)
        self.assertTrue(a["personal"])
        self.assertNotEqual([c["slot_id"] for c in a["recommendations"]], [c["slot_id"] for c in b["recommendations"]])

    def test_three_suggestions_differ(self):
        conn = campus(per_lab=40, students=2000)
        kinds = set()
        for i in range(1, 60):
            r = ml.recommend(conn, f"S{i:04d}", NOW)["recommendations"]
            self.assertEqual(len(r), 3)
            self.assertEqual(len({c["start_at"][:10] for c in r}), 3)
            lines = [w for c in r for w in c["why"] if "book" not in w and "Rain" not in w]
            self.assertEqual(len(lines), len(set(lines)), lines)  # no reason is repeated across the cards
            self.assertTrue(all("booked_ids" not in c for c in r))
            for c in r:
                kinds.add(c["tag"])
                if "The calmest of these three slots." in c["why"]:
                    self.assertEqual(c["expected"], min(x["expected"] for x in r))
        self.assertLessEqual({"Best match", "With classmates", "Quiet pick"}, kinds)

    def test_reasons_are_true(self):
        conn = campus(per_lab=40, students=2000)
        me, when = "S0001", MON + timedelta(hours=12)
        mates = [f"S{i:04d}" for i in range(2, 2001) if behaviour.cohort(f"S{i:04d}") == behaviour.cohort(me)]
        s = slot(conn, 12)
        for m in mates[:4]:
            engine.book_slot(conn, m, s["id"], now=NOW)
        rec = ml.recommend(conn, me, NOW, top=8, day="2027-01-04")["recommendations"]
        c = next(x for x in rec if x["slot_id"] == s["id"])
        self.assertIn("4 classmates have already booked this slot.", c["why"])
        self.assertTrue(all(1 <= len(x["why"]) <= 3 for x in rec))
        # "You usually" is only said when the record shows at least 3 visits at that time
        taste = ml.load("students")[me]["taste"]
        for x in rec:
            n = taste.get(str(ml._time_item(db.parse(x["start_at"]))), 0)
            self.assertEqual(x["why"][0].startswith("You usually study " + x["subject"]), n >= 3)

    def test_classmates_share_a_timetable_and_small_groups_stay_private(self):
        me = "S0001"
        mate = next(f"S{i:04d}" for i in range(2, 2001) if behaviour.cohort(f"S{i:04d}") == behaviour.cohort(me))
        self.assertEqual([behaviour.subject(me, 2, h) for h in range(9, 17)], [behaviour.subject(mate, 2, h) for h in range(9, 17)])
        conn = campus(per_lab=40, students=2000)
        s = slot(conn, 12)
        engine.book_slot(conn, mate, s["id"], now=NOW)
        rec = ml.recommend(conn, me, NOW, top=8, day="2027-01-04")["recommendations"]
        self.assertFalse(any("already booked" in w for x in rec for w in x["why"]))
        self.assertEqual(ml.slot_subjects(conn, s)["subjects"], [{"name": behaviour.subject(mate, 0, 12), "students": 1}])

    def test_new_and_unknown_students(self):
        conn = campus(students=2100)
        r = ml.recommend(conn, "S2050", NOW)
        self.assertFalse(r["personal"])
        self.assertEqual(len(r["recommendations"]), 3)
        with self.assertRaises(ValueError):
            ml.recommend(conn, "S9999", NOW)

    def test_full_lab_is_not_suggested(self):
        conn = campus()
        s = slot(conn, 12)
        first = next(c for c in ml.recommend(conn, "S0050", NOW, top=8, day="2027-01-04")["recommendations"]
                     if c["slot_id"] == s["id"])["labs"][0]["id"]
        for i in range(1, 6):
            engine.book_slot(conn, f"S{i:04d}", s["id"], first, now=NOW)
        again = next(c for c in ml.recommend(conn, "S0050", NOW, top=8, day="2027-01-04")["recommendations"]
                     if c["slot_id"] == s["id"])
        self.assertNotIn(first, [lab["id"] for lab in again["labs"]])


class ForecastTests(unittest.TestCase):
    def test_exam_weeks_are_busier(self):
        conn = campus(per_lab=40)
        f = ml.forecast(conn, datetime(2026, 12, 23, 10), 12)
        by = {}
        for w in f["weeks"]:
            by.setdefault(w["kind"], []).append(w["requests"])
        self.assertGreater(min(by["midterm"]), max(by["normal"]))
        self.assertLess(max(by["break"]), min(by["normal"]))
        self.assertEqual(f["capacity"], 240)

    def test_real_bookings_override_a_low_forecast(self):
        self.assertEqual(ml.slot_outlook(datetime(2026, 12, 23, 9), 230, 30, 240)["level"], "full")

    def test_waitlist_chance(self):
        conn = campus(per_lab=2)
        s = slot(conn, 12)
        for i in range(1, 25):
            engine.book_slot(conn, f"S{i:04d}", s["id"], now=NOW)
        got = [ml.waitlist_chance(conn, s, k, NOW)["chance"] for k in (1, 5, 9, 12, 13)]
        self.assertEqual(got, sorted(got, reverse=True))
        self.assertGreater(got[0], 0.8)
        self.assertEqual(got[-1], 0.0)  # only 12 machines are booked, so a 13th cannot free up


class ApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.saved = (config.DB_PATH, config.ADMIN_TOKEN)
        config.DB_PATH, config.ADMIN_TOKEN = os.path.join(cls.tmp.name, "ml.db"), "secret"
        db.init_db().close()
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        config.DB_PATH, config.ADMIN_TOKEN = cls.saved
        cls.tmp.cleanup()

    def get(self, path, token=None):
        req = urllib.request.Request(f"http://127.0.0.1:{self.httpd.server_address[1]}{path}",
                                     headers={"X-Admin-Token": token} if token else {})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_clock_never_lands_early(self):
        conn = db.connect()
        for hour in (9, 10, 11, 12, 13):
            target = MON.replace(hour=hour, minute=0, second=0, microsecond=0) + timedelta(days=1)
            live.set_clock(conn, target)
            self.assertLess(abs(live.now(conn) - target), timedelta(seconds=3))
            self.assertGreaterEqual(live.now(conn), target)
        live.use_real_time(conn)
        conn.close()

    def test_slots_never_run_out(self):
        conn = db.connect()
        last = conn.execute("SELECT MAX(start_at) FROM slots").fetchone()[0]
        n = conn.execute("SELECT COUNT(*) FROM slots").fetchone()[0]
        live.set_clock(conn, db.parse(last) + timedelta(days=30))
        days = self.get("/api/state")[1]["days"]
        self.assertGreater(days[-1], last[:10])
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM slots").fetchone()[0], n + 160)
        self.get("/api/state")
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM slots").fetchone()[0], n + 160)  # no duplicates
        live.use_real_time(conn)
        conn.close()

    def test_endpoints(self):
        day = self.get("/api/state")[1]["days"][-1]
        sid = self.get("/api/slots?date=" + day)[1]["slots"][0]["id"]
        self.assertEqual(self.get("/api/ml/risks?slot_id=" + sid)[0], 401)  # names students: admins only
        self.assertEqual(self.get("/api/ml/risks?slot_id=" + sid, "secret")[0], 200)
        self.assertEqual(self.get("/api/ml/risks?slot_id=nope", "secret")[0], 400)
        self.assertEqual(len(self.get("/api/ml/outlook?date=" + day)[1]["slots"]), 8)
        self.assertEqual(self.get("/api/ml/recommend?student_id=s0007")[0], 200)
        self.assertEqual(self.get("/api/ml/recommend?student_id=S9999")[0], 400)
        self.assertEqual(self.get("/api/ml/waitlist?student_id=S0007&slot_id=" + sid)[0], 404)
        self.assertEqual(len(self.get("/api/ml/forecast?weeks=3")[1]["weeks"]), 3)
        self.assertTrue(self.get("/api/ml/info")[1]["history"]["randomised"])


if __name__ == "__main__":
    unittest.main()
