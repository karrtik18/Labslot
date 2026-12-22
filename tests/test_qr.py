"""QR encoder, signed machine payloads, and the browser decoder (run through Node if installed)."""

import json
import os
import shutil
import subprocess
import tempfile
import unittest

from labbook import config, db, qr

HERE = os.path.dirname(os.path.abspath(__file__))


class EncoderTests(unittest.TestCase):
    def test_reed_solomon_reference_vector(self):
        # "HELLO WORLD" 1-M example from the QR specification tutorials
        data = [32, 91, 11, 120, 209, 114, 220, 77, 67, 64, 236, 17, 236, 17, 236, 17]
        self.assertEqual(qr.rs_remainder(data, 10), [196, 35, 39, 119, 235, 215, 231, 226, 93, 23])

    def test_format_and_version_bits(self):
        self.assertEqual(format(qr._format_bits("L", 4), "015b"), "110011000101111")
        self.assertEqual(format(qr._format_bits("M", 0), "015b"), "101010000010010")
        self.assertEqual(format(qr._version_bits(7), "018b"), "000111110010010100")

    def test_sizes_and_structure(self):
        m = qr.encode("https://labs.example.edu/checkin?m=L6-M40&k=0123456789ab")
        self.assertEqual(len(m), 33)  # version 4
        for cx, cy in ((0, 0), (26, 0), (0, 26)):  # finder pattern corners
            self.assertTrue(all(m[cy][cx + i] for i in range(7)))
            self.assertFalse(any(m[cy + 1][cx + i] for i in range(1, 6)))
        self.assertTrue(all(m[6][i] == (i % 2 == 0) for i in range(8, 25)))  # timing
        self.assertEqual(len(qr.encode("x" * 200, "L")), 4 * 9 + 17)
        with self.assertRaises(qr.QRError):
            qr.encode("x" * 400, "H")

    def test_png_and_svg(self):
        m = qr.encode("hello")
        png = qr.to_png(m, 4)
        self.assertTrue(png.startswith(b"\x89PNG"))
        svg = qr.to_svg(m, title="L1-M01", caption="L1-M01")
        self.assertIn("<svg", svg)
        self.assertIn("L1-M01", svg)


class PayloadTests(unittest.TestCase):
    def setUp(self):
        self.conn = db.init_db(":memory:")
        self._saved = config.QR_SECRET
        config.QR_SECRET = ""

    def tearDown(self):
        config.QR_SECRET = self._saved
        self.conn.close()

    def test_round_trip_every_machine(self):
        ids = [r[0] for r in self.conn.execute("SELECT id FROM machines")]
        self.assertEqual(len(ids), 240)
        payloads = {qr.machine_payload(self.conn, "http://x", i) for i in ids}
        self.assertEqual(len(payloads), 240)  # unique per machine
        for i in ids[:: 37]:
            self.assertEqual(qr.parse_payload(self.conn, qr.machine_payload(self.conn, "https://h/", i)), i)

    def test_rejections(self):
        good = qr.machine_payload(self.conn, "http://x", "L2-M05")
        for bad in ["", "hello", "http://x/other?m=L2-M05", good.replace("L2-M05", "L2-M06"),
                    good[:-1] + ("0" if good[-1] != "0" else "1"), "http://x/checkin?m=L2-M05",
                    "http://x/checkin?m=../../etc&k=aa", "http://x/checkin?m=L9-M99&k=" + qr.signature(qr.secret(self.conn), "L9-M99")]:
            with self.assertRaises(qr.QRError, msg=bad):
                qr.parse_payload(self.conn, bad)

    def test_env_secret_overrides(self):
        a = qr.machine_payload(self.conn, "http://x", "L1-M01")
        config.QR_SECRET = "fixed-secret"
        b = qr.machine_payload(self.conn, "http://x", "L1-M01")
        self.assertNotEqual(a, b)
        self.assertEqual(qr.parse_payload(self.conn, b), "L1-M01")


@unittest.skipUnless(shutil.which("node"), "Node.js not installed: browser decoder not tested")
class BrowserDecoderTests(unittest.TestCase):
    def test_decoder_reads_distorted_photos(self):
        conn = db.init_db(":memory:")
        texts = [(qr.machine_payload(conn, "https://labs.example.edu", "L3-M17"), "M"),
                 (qr.machine_payload(conn, "http://127.0.0.1:8765", "L6-M40"), "M"),
                 ("LabSlot test 123", "H"), ("x" * 120, "L")]
        fixtures = [{"text": t, "matrix": qr.encode(t, e)} for t, e in texts]
        fixtures[2]["only"] = ["straight", "rotated 17°", "perspective tilt"]
        fixtures[3]["only"] = ["straight", "perspective tilt"]
        for n in range(1, 41):  # tilted photos of many machines: some codes imitate the alignment pattern
            t = qr.machine_payload(conn, "https://labslot.up.railway.app", f"L{n % 6 + 1}-M{n:02d}")
            fixtures.append({"text": t, "matrix": qr.encode(t, "M"), "only": ["perspective tilt", "strong tilt"]})
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "fx.json")
            with open(path, "w") as f:
                json.dump(fixtures, f)
            out = subprocess.run(["node", os.path.join(HERE, "js", "qr_scan.test.js"), path],
                                 capture_output=True, text=True, timeout=180)
        self.assertEqual(out.returncode, 0, out.stderr)
        results = json.loads(out.stdout)
        failed = [r for r in results if not r["ok"]]
        self.assertFalse(failed, json.dumps(failed, indent=1))


if __name__ == "__main__":
    unittest.main()
