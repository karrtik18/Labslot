"""
Multi-week simulation: manual system vs proposed system, on the same random data.
Runs the real engine (book_slot, cancel_booking, check_in, release_unclaimed_slots,
close_finished_slots) against an in-memory SQLite database. Nothing is hardcoded.

CLI: python -m labbook.simulation --seed 42
"""

import argparse
import random
import time
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict, dataclass, fields
from datetime import datetime, timedelta

from . import db, engine
from .db import parse


@dataclass
class Params:
    seed: int = 42
    weeks: int = 4
    days: int = 5
    slots_per_day: int = 8
    labs: int = 6
    machines_per_lab: int = 40
    students: int = 2000
    peak_demand: int = 330          # mean requests per peak slot
    offpeak_demand: int = 190       # mean requests per off-peak slot
    no_show_rate: float = 0.50      # of students holding a booking
    cancel_rate_peak: float = 0.12
    cancel_rate_offpeak: float = 0.05
    early_rate: float = 0.10        # of those who show up
    late_rate: float = 0.15         # of those who show up, arrive after grace
    promoted_show_rate: float = 0.75
    grace_minutes: int = 5

    LIMITS = {
        "seed": (0, 10**9), "weeks": (1, 8), "days": (1, 7), "slots_per_day": (1, 12),
        "labs": (1, 20), "machines_per_lab": (1, 100), "students": (50, 20000),
        "peak_demand": (0, 3000), "offpeak_demand": (0, 3000), "grace_minutes": (1, 30),
    }

    @classmethod
    def from_dict(cls, d):
        p = cls()
        for f in fields(cls):
            if f.name in (d or {}) and d[f.name] not in (None, ""):
                val = f.type(d[f.name]) if f.type in (int, float) else d[f.name]
                if f.type is float:
                    val = min(1.0, max(0.0, val))
                elif f.name in cls.LIMITS:
                    lo, hi = cls.LIMITS[f.name]
                    val = min(hi, max(lo, val))
                setattr(p, f.name, val)
        return p


def is_peak(slot_idx, p):
    quarter = p.slots_per_day // 4
    return quarter <= slot_idx < quarter + max(1, p.slots_per_day // 2)


# ---------- Random data (shared by both scenarios) ----------

def arrival_offset(rng, p):
    """Minutes after slot start the student arrives, or None for a no-show."""
    if rng.random() < p.no_show_rate:
        return None
    r = rng.random()
    if r < p.early_rate:
        return rng.randint(-5, -1)
    if r < 1 - p.late_rate:
        return rng.randint(0, p.grace_minutes)
    return rng.randint(p.grace_minutes + 1, p.grace_minutes + 15)


def generate_requests(rng, slot_start, slot_idx, p, student_ids):
    peak = is_peak(slot_idx, p)
    mean = p.peak_demand if peak else p.offpeak_demand
    sd = mean * (0.09 if peak else 0.18)
    n = min(len(student_ids), max(0, int(rng.gauss(mean, sd))))
    cancel_rate = p.cancel_rate_peak if peak else p.cancel_rate_offpeak
    reqs = []
    for s in rng.sample(student_ids, n):
        req_at = slot_start - timedelta(minutes=rng.randint(30, 48 * 60))
        cancel_at = None
        if rng.random() < cancel_rate:
            gap = int((slot_start - req_at).total_seconds() // 60)
            cancel_at = req_at + timedelta(minutes=rng.randint(1, max(1, gap - 10)))
        reqs.append({
            "student": s,
            "requested_at": req_at,
            "cancel_at": cancel_at,
            "arrival": arrival_offset(rng, p),
            "promo_response": rng.randint(1, 8) if rng.random() < p.promoted_show_rate else None,
        })
    return reqs


def build_schedule(p):
    rng = random.Random(p.seed)
    student_ids = [f"S{i:04d}" for i in range(1, p.students + 1)]
    first_day = datetime(2027, 1, 4)  # a Monday; fixed so a seed always gives the same data
    schedule = []
    for w in range(p.weeks):
        for d in range(p.days):
            day = first_day + timedelta(weeks=w, days=d)
            for i in range(p.slots_per_day):
                start = day + timedelta(hours=9 + i)
                schedule.append((w + 1, f"W{w+1}D{d+1}S{i+1}", start, i,
                                 generate_requests(rng, start, i, p, student_ids)))
    return schedule


# ---------- One scenario ----------

METRICS = ["requests", "booked", "waitlisted", "cancellations", "no_shows", "promoted", "reallocated",
           "used", "minutes_used", "late_turned_away", "idle_booked", "unserved_waitlist", "capacity"]


def _scalar(conn, sql, args=()):
    return conn.execute(sql, args).fetchone()[0]


def run_scenario(schedule, p, proposed):
    conn = db.connect(":memory:")
    conn.log_events = False
    conn.grace_minutes = p.grace_minutes
    db.create_schema(conn)
    db.seed_static(conn, p.labs, p.machines_per_lab, p.students)
    with db.tx(conn):
        for _, slot_id, start, _, _ in schedule:
            db.add_slot(conn, start, 60, slot_id)
    machines = p.labs * p.machines_per_lab

    weeks = {}
    hours = [{"used": 0, "capacity": 0} for _ in range(p.slots_per_day)]
    for week, slot_id, start, idx, reqs in schedule:
        m = weeks.setdefault(week, dict.fromkeys(METRICS, 0))
        m["capacity"] += machines
        info = {r["student"]: r for r in reqs}
        with db.tx(conn):  # one transaction per slot keeps the run fast
            _run_slot(conn, m, hours, slot_id, start, idx, reqs, info, proposed, machines)
    conn.close()
    return weeks, hours


def _run_slot(conn, m, hours, slot_id, start, idx, reqs, info, proposed, machines):
    # Booking phase: requests and cancellations in time order
    events = [(r["requested_at"], 0, r) for r in reqs] + \
             [(r["cancel_at"], 1, r) for r in reqs if r["cancel_at"]]
    events.sort(key=lambda e: (e[0], e[1]))
    for t, kind, r in events:
        if kind == 0:
            m["requests"] += 1
            res = engine.book_slot(conn, r["student"], slot_id, now=t)
            if res["ok"]:
                m["booked"] += 1
            elif res.get("waitlisted"):
                m["waitlisted"] += 1
        else:
            m["cancellations"] += 1
            res = engine.cancel_booking(conn, r["student"], slot_id, now=t, promote=proposed)
            if res.get("promoted"):
                m["promoted"] += 1

    held = conn.execute("SELECT student_id FROM bookings WHERE slot_id = ? AND status = 'BOOKED'",
                        (slot_id,)).fetchall()
    holders = [r[0] for r in held]
    m["no_shows"] += sum(1 for s in holders if info[s]["arrival"] is None)
    end = start + timedelta(minutes=60)

    if not proposed:
        # Manual: whoever turns up during the hour uses the machine; nothing is released
        used = sum(1 for s in holders if info[s]["arrival"] is not None and info[s]["arrival"] < 60)
        minutes = sum(60 - max(0, info[s]["arrival"]) for s in holders
                      if info[s]["arrival"] is not None and info[s]["arrival"] < 60)
        engine.close_finished_slots(conn, end)
    else:
        arrive = {s: info[s]["arrival"] for s in holders}
        original = set(holders)
        for minute in range(-5, 60):
            now = start + timedelta(minutes=minute)
            for s in [s for s, a in arrive.items() if a is not None and a <= minute]:
                res = engine.check_in(conn, s, None, now, source="SIM")
                if not res["ok"] and s in original:
                    m["late_turned_away"] += 1
                del arrive[s]
            for nb in engine.release_unclaimed_slots(conn, now)["reassigned"]:
                m["promoted"] += 1
                resp = info[nb["student_id"]]["promo_response"]
                arrive[nb["student_id"]] = None if resp is None else minute + resp
        engine.close_finished_slots(conn, end)
        rows = conn.execute("SELECT promoted, checked_in_at FROM bookings WHERE slot_id = ? "
                            "AND status = 'CHECKED_IN'", (slot_id,)).fetchall()
        used = len(rows)
        m["reallocated"] += sum(r["promoted"] for r in rows)
        minutes = sum(60 - max(0, int((parse(r["checked_in_at"]) - start).total_seconds() // 60))
                      for r in rows)

    m["used"] += used
    m["minutes_used"] += minutes
    held_any = _scalar(conn, "SELECT COUNT(DISTINCT machine_id) FROM bookings WHERE slot_id = ? "
                             "AND status != 'CANCELLED'", (slot_id,))
    m["idle_booked"] += held_any - used
    m["unserved_waitlist"] += _scalar(conn, "SELECT COUNT(*) FROM waitlist WHERE slot_id = ? "
                                            "AND status = 'EXPIRED'", (slot_id,))
    hours[idx]["used"] += used
    hours[idx]["capacity"] += machines


# ---------- Whole run ----------

def _totals(weeks):
    t = dict.fromkeys(METRICS, 0)
    for m in weeks.values():
        for k in METRICS:
            t[k] += m[k]
    return t


def _pct(a, b):
    return round(100.0 * a / b, 1) if b else 0.0


def run(params=None):
    p = params if isinstance(params, Params) else Params.from_dict(params or {})
    t0 = time.time()
    schedule = build_schedule(p)
    # The two scenarios are independent: run them in parallel processes
    try:
        with ProcessPoolExecutor(max_workers=2) as pool:
            fm = pool.submit(run_scenario, schedule, p, False)
            fp = pool.submit(run_scenario, schedule, p, True)
            (manual, manual_hours), (proposed, proposed_hours) = fm.result(), fp.result()
    except (OSError, RuntimeError):
        manual, manual_hours = run_scenario(schedule, p, proposed=False)
        proposed, proposed_hours = run_scenario(schedule, p, proposed=True)

    def week_rows(data):
        rows = []
        for w, m in sorted(data.items()):
            rows.append({"week": w, **m, "utilization": _pct(m["used"], m["capacity"])})
        return rows

    tm, tp = _totals(manual), _totals(proposed)
    tm["utilization"], tp["utilization"] = _pct(tm["used"], tm["capacity"]), _pct(tp["used"], tp["capacity"])

    weeks_better = sum(1 for w in manual if proposed[w]["used"] > manual[w]["used"])
    gain = tp["used"] - tm["used"]
    summary = [
        f"Utilization went from {tm['utilization']}% to {tp['utilization']}% "
        f"({gain:+,} machine-slots, {_pct(gain, tm['used']):+}%).",
        f"The proposed system used more machines in {weeks_better} of {p.weeks} weeks.",
        f"{tp['reallocated']:,} waitlisted students got a machine that the manual system left empty.",
        f"Booked-but-empty machine-slots fell from {tm['idle_booked']:,} to {tp['idle_booked']:,}.",
    ]
    if tp["promoted"]:
        summary.append(f"{_pct(tp['reallocated'], tp['promoted'])}% of {tp['promoted']:,} waitlist promotions "
                       f"turned into a check-in.")
    observations = []
    if weeks_better < p.weeks:
        observations.append(f"In {p.weeks - weeks_better} week(s) the proposed system did not beat manual.")
    if tp["unserved_waitlist"]:
        observations.append(f"{tp['unserved_waitlist']:,} waitlist requests were never served: "
                            f"demand exceeded capacity even after reallocation.")
    else:
        observations.append("Every waitlisted request got an offer; the waitlist was too short to fill "
                            "all no-show machines, which caps utilization.")
    if tp["late_turned_away"]:
        observations.append(f"{tp['late_turned_away']:,} students arrived after the {p.grace_minutes}-minute grace "
                            f"period and found their machine given away.")
    if tp["promoted"] and tp["reallocated"] / tp["promoted"] < 0.6:
        observations.append("Under 60% of promotions led to a check-in; notifying waitlisted students "
                            "faster would help.")
    if tp["used"]:
        observations.append(f"Average session length in the proposed system: "
                            f"{tp['minutes_used'] / tp['used']:.1f} of 60 minutes "
                            f"(reallocated students start mid-slot).")

    verdict = ("Proposed system performs better" if gain > 0 and weeks_better == p.weeks
               else "Mixed result" if gain > 0 else "Proposed system performs worse")

    return {
        "params": {k: v for k, v in asdict(p).items()},
        "elapsed_seconds": round(time.time() - t0, 2),
        "manual": {"weeks": week_rows(manual), "totals": tm,
                   "by_hour": [_pct(h["used"], h["capacity"]) for h in manual_hours]},
        "proposed": {"weeks": week_rows(proposed), "totals": tp,
                     "by_hour": [_pct(h["used"], h["capacity"]) for h in proposed_hours]},
        "hours": [f"{9 + i:02d}:00" for i in range(p.slots_per_day)],
        "peak_hours": [is_peak(i, p) for i in range(p.slots_per_day)],
        "summary": summary,
        "observations": observations,
        "verdict": verdict,
    }


# ---------- CLI ----------

def _table(title, headers, rows):
    widths = [max(len(str(x)) for x in col) for col in zip(headers, *rows)]
    line = "+" + "+".join("-" * (w + 2) for w in widths) + "+"
    print(f"\n{title}\n{line}")
    print("| " + " | ".join(str(h).ljust(w) for h, w in zip(headers, widths)) + " |")
    print(line)
    for r in rows:
        print("| " + " | ".join(str(c).rjust(w) for c, w in zip(r, widths)) + " |")
    print(line)


def main():
    ap = argparse.ArgumentParser(description="Lab booking simulation")
    for f in fields(Params):
        ap.add_argument("--" + f.name.replace("_", "-"), type=f.type, default=None)
    args = {k: v for k, v in vars(ap.parse_args()).items() if v is not None}
    r = run(args)
    cols = ["requests", "booked", "waitlisted", "cancellations", "no_shows", "reallocated", "used"]
    head = ["Week", "Requests", "Booked", "Waitlisted", "Cancelled", "No-shows", "Reallocated", "Used", "Util."]
    for name in ("manual", "proposed"):
        rows = [[f"Week {w['week']}"] + [w[c] for c in cols] + [f"{w['utilization']}%"] for w in r[name]["weeks"]]
        t = r[name]["totals"]
        rows.append(["TOTAL"] + [t[c] for c in cols] + [f"{t['utilization']}%"])
        _table(name.upper(), head, rows)
    print(f"\nVerdict: {r['verdict']}  ({r['elapsed_seconds']}s)")
    for line in r["summary"] + r["observations"]:
        print(" -", line)


if __name__ == "__main__":
    main()
