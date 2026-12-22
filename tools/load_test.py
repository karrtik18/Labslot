"""How many bookings a second can one server take? Starts its own server on a temporary database.

    python tools/load_test.py --bookings 1500 --clients 40
"""

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bookings", type=int, default=1500)
    ap.add_argument("--clients", type=int, default=40)
    ap.add_argument("--port", type=int, default=8791)
    a = ap.parse_args()
    base = f"http://127.0.0.1:{a.port}"

    def call(path, body=None):
        req = urllib.request.Request(base + path, data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Content-Type": "application/json"})
        t = time.perf_counter()
        with urllib.request.urlopen(req, timeout=60) as r:
            data = json.loads(r.read())
        return data, time.perf_counter() - t

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        env = {**os.environ, "LABBOOK_DB": os.path.join(tmp, "load.db"), "ADMIN_TOKEN": ""}
        proc = subprocess.Popen([sys.executable, "run.py", "--port", str(a.port)], cwd=ROOT, env=env, stdout=subprocess.DEVNULL)
        try:
            for _ in range(60):
                try:
                    call("/api/health")
                    break
                except OSError:
                    time.sleep(0.5)
            day = call("/api/state")[0]["days"][-1]
            slots = [s["id"] for s in call("/api/slots?date=" + day)[0]["slots"]]
            jobs = [(f"S{1 + i % 2000:04d}", slots[(i // 2000 + i) % len(slots)]) for i in range(a.bookings)]
            t0 = time.perf_counter()
            with ThreadPoolExecutor(a.clients) as pool:
                res = list(pool.map(lambda j: call("/api/book", {"student_id": j[0], "slot_id": j[1]}), jobs))
            took = time.perf_counter() - t0
        finally:
            proc.terminate()
            proc.wait()
    times = sorted(t for _, t in res)
    done = sum(bool(r.get("ok") or r.get("waitlisted")) for r, _ in res)
    print(f"{done}/{len(res)} accepted, {len(res) / took:.0f} bookings/s with {a.clients} clients; "
          f"typical {times[len(times) // 2] * 1000:.0f} ms, slowest 5% over {times[int(len(times) * .95)] * 1000:.0f} ms")


if __name__ == "__main__":
    main()
