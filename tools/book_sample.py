"""Book a few students into every open slot through the real API.

    python tools/book_sample.py                      # 4-5 per slot on http://127.0.0.1:8765
    python tools/book_sample.py --base http://127.0.0.1:8000 --min 4 --max 5 --days 5

Uses the same /api/book endpoint as the website, so duplicates and full slots are
refused exactly as they would be for a student.
"""

import argparse
import json
import random
import urllib.request


def call(base, path, body=None):
    req = urllib.request.Request(base + path, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json"}, method="POST" if body is not None else "GET")
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8765")
    ap.add_argument("--min", type=int, default=4)
    ap.add_argument("--max", type=int, default=5)
    ap.add_argument("--days", type=int, default=0, help="only the next N days with slots (0 = all)")
    ap.add_argument("--seed", type=int, default=1)
    a = ap.parse_args()
    rnd = random.Random(a.seed)
    state = call(a.base, "/api/state")
    today = state["now"][:10]
    days = [d for d in state["days"] if d >= today]
    if a.days:
        days = days[: a.days]
    labs = [None] + [f"LAB{i}" for i in range(1, 7)]  # None = any lab
    students = [f"S{i:04d}" for i in range(1, 2001)]
    made = skipped = 0
    for day in days:
        for slot in call(a.base, f"/api/slots?date={day}")["slots"]:
            if slot["phase"] == "finished":
                continue
            for sid in rnd.sample(students, rnd.randint(a.min, a.max)):
                r = call(a.base, "/api/book", {"student_id": sid, "slot_id": slot["id"], "preferred_lab": rnd.choice(labs)})
                made += bool(r.get("ok"))
                skipped += not r.get("ok")
        print(f"{day}: done")
    print(f"booked {made}, refused {skipped}")


if __name__ == "__main__":
    main()
