"""
Live campus: a movable clock plus a background "tick" that runs the engine minute by minute.

- The clock is real time + an offset stored in settings, so an admin can fast-forward.
- tick() catches up from the last processed minute to now. For each minute it:
    1. applies scheduled cancellations of simulated students
    2. checks in simulated students who have arrived
    3. runs release_unclaimed_slots (and schedules arrival for promoted students)
    4. closes finished slots
- seed_day() fills a day with random simulated students (same generator as the simulation).
Real students using the website are never auto-checked-in; only rows in sim_arrivals are.
"""

import math
import random
from datetime import datetime, timedelta

from . import behaviour, config, engine, simulation
from .db import parse, ts, tx


def _get(conn, key, default=None):
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row[0] if row else default


def _set(conn, key, value):
    conn.execute("INSERT INTO settings (key, value) VALUES (?, ?) "
                 "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, str(value)))


# ---------- Clock ----------

def offset_seconds(conn):
    return int(float(_get(conn, "clock_offset", "0")))


def now(conn):
    return (datetime.now() + timedelta(seconds=offset_seconds(conn))).replace(microsecond=0)


def set_clock(conn, target):
    with tx(conn):
        # rounded up, so the clock never lands a second before the target (08:59 instead of 09:00)
        _set(conn, "clock_offset", math.ceil((target - datetime.now()).total_seconds()))
    return tick(conn)


def advance(conn, minutes):
    return set_clock(conn, now(conn) + timedelta(minutes=minutes))


def use_real_time(conn):
    with tx(conn):
        _set(conn, "clock_offset", 0)
    return tick(conn)


# ---------- Tick ----------

def tick(conn):
    """Process every minute between the last tick and now. Returns minutes processed."""
    with tx(conn):
        target = now(conn).replace(second=0)
        last_s = _get(conn, "last_tick")
        if not last_s:
            _set(conn, "last_tick", ts(target))
            return 0
        last = parse(last_s)
        if target <= last:
            if target < last:  # clock moved backwards: don't replay
                _set(conn, "last_tick", ts(target))
            return 0
        max_gap = timedelta(minutes=config.MAX_CATCHUP_MINUTES)
        if target - last > max_gap:
            last = target - max_gap
        steps = 0
        t = last
        while t < target:
            t += timedelta(minutes=1)
            _step(conn, t)
            steps += 1
        _set(conn, "last_tick", ts(target))
        return steps


def _step(conn, t):
    T = ts(t)
    # 1. scheduled cancellations
    for a in conn.execute("SELECT student_id, slot_id FROM sim_arrivals WHERE cancel_at IS NOT NULL "
                          "AND cancel_at <= ?", (T,)).fetchall():
        engine.cancel_booking(conn, a["student_id"], a["slot_id"], now=t)
        conn.execute("UPDATE sim_arrivals SET cancel_at = NULL WHERE student_id = ? AND slot_id = ?",
                     (a["student_id"], a["slot_id"]))

    # 2. simulated students arriving and scanning the QR code
    for r in conn.execute(
            "SELECT b.student_id, b.machine_id FROM bookings b JOIN sim_arrivals a "
            "ON a.student_id = b.student_id AND a.slot_id = b.slot_id "
            "WHERE b.status = 'BOOKED' AND a.arrive_at IS NOT NULL AND a.arrive_at <= ?", (T,)).fetchall():
        engine.check_in(conn, r["student_id"], r["machine_id"], now=t, source="SIM")

    # Late students whose machine was already given away
    for r in conn.execute(
            "SELECT a.student_id, a.slot_id, b.machine_id FROM sim_arrivals a JOIN bookings b "
            "ON a.student_id = b.student_id AND a.slot_id = b.slot_id "
            "WHERE a.arrive_at IS NOT NULL AND a.arrive_at <= ? AND b.released = 1 AND b.status = 'NO_SHOW'",
            (T,)).fetchall():
        engine.log_event(conn, t, "LATE_TURNED_AWAY", r["student_id"], r["slot_id"], r["machine_id"],
                         "Arrived after grace period, machine already reassigned")
        conn.execute("UPDATE sim_arrivals SET arrive_at = NULL WHERE student_id = ? AND slot_id = ?",
                     (r["student_id"], r["slot_id"]))

    # 3. release + schedule promoted students' arrival
    for nb in engine.release_unclaimed_slots(conn, t)["reassigned"]:
        a = conn.execute("SELECT promo_response FROM sim_arrivals WHERE student_id = ? AND slot_id = ?",
                         (nb["student_id"], nb["slot_id"])).fetchone()
        if a is not None:
            arrive = None if a["promo_response"] is None else ts(t + timedelta(minutes=a["promo_response"]))
            conn.execute("UPDATE sim_arrivals SET arrive_at = ? WHERE student_id = ? AND slot_id = ?",
                         (arrive, nb["student_id"], nb["slot_id"]))

    # 4. close finished slots
    engine.close_finished_slots(conn, t)


# ---------- Random demand for the live demo ----------

def _by_habit(rng, reqs, start):
    """Decide *who* misses the slot from each student's habits, so no-show predictions mean something here.
    The number of no-shows stays exactly what the chosen no-show rate produced."""
    shows = [r["arrival"] for r in reqs if r["arrival"] is not None]

    def key(r):  # weighted draw without replacement: likelier no-shows get larger keys
        p = behaviour.true_no_show(r["student"], start, (start - r["requested_at"]).total_seconds() / 3600)
        return rng.random() ** ((1 - p) / p)
    ranked = sorted(reqs, key=key, reverse=True)
    missing = len(reqs) - len(shows)
    for r in ranked[:missing]:
        r["arrival"] = None
    for r, arrival in zip(ranked[missing:], shows):
        r["arrival"] = arrival


def seed_day(conn, day, options=None):
    """Fill every not-yet-started slot on `day` (YYYY-MM-DD) with simulated students."""
    options = options or {}
    p = simulation.Params.from_dict(options)
    rng = random.Random(options.get("seed") if options.get("seed") not in (None, "") else None)
    clock = now(conn)
    student_ids = [r[0] for r in conn.execute("SELECT id FROM students")]
    slots = conn.execute("SELECT * FROM slots WHERE substr(start_at, 1, 10) = ? ORDER BY start_at",
                         (day,)).fetchall()
    g = engine.grace(conn)
    stats = {"slots": 0, "skipped": 0, "requests": 0, "booked": 0, "waitlisted": 0, "cancellations_scheduled": 0}

    conn.log_events = False
    try:
        with tx(conn):
            for idx, s in enumerate(slots):
                start = parse(s["start_at"])
                if clock > start + g:
                    stats["skipped"] += 1
                    continue
                stats["slots"] += 1
                reqs = simulation.generate_requests(rng, start, idx, p, student_ids)
                _by_habit(rng, reqs, start)
                for r in reqs:
                    conn.execute(
                        "INSERT OR REPLACE INTO sim_arrivals (student_id, slot_id, arrive_at, cancel_at, promo_response) "
                        "VALUES (?, ?, ?, ?, ?)",
                        (r["student"], s["id"],
                         None if r["arrival"] is None else ts(start + timedelta(minutes=r["arrival"])),
                         ts(r["cancel_at"]) if r["cancel_at"] else None, r["promo_response"]))
                events = [(r["requested_at"], 0, r) for r in reqs] + \
                         [(r["cancel_at"], 1, r) for r in reqs if r["cancel_at"]]
                events.sort(key=lambda e: (e[0], e[1]))
                for t, kind, r in events:
                    if kind == 0:
                        stats["requests"] += 1
                        res = engine.book_slot(conn, r["student"], s["id"], now=min(t, clock))
                        stats["booked"] += bool(res["ok"])
                        stats["waitlisted"] += bool(res.get("waitlisted"))
                    elif t <= clock:  # cancellation already in the past: apply now
                        engine.cancel_booking(conn, r["student"], s["id"], now=t)
                        conn.execute("UPDATE sim_arrivals SET cancel_at = NULL WHERE student_id = ? AND slot_id = ?",
                                     (r["student"], s["id"]))
                    else:
                        stats["cancellations_scheduled"] += 1
    finally:
        conn.log_events = True
    with tx(conn):
        engine.log_event(conn, clock, "SEEDED", detail=(
            f"{day}: {stats['requests']} requests in {stats['slots']} slots, {stats['booked']} booked, "
            f"{stats['waitlisted']} waitlisted"))
    return stats


def clear_all(conn):
    """Remove all bookings and activity; keep labs, machines, students and slots."""
    with tx(conn):
        for table in ("bookings", "waitlist", "events", "sim_arrivals"):
            conn.execute(f"DELETE FROM {table}")
        conn.execute("UPDATE students SET no_show_count = 0")
        conn.execute("UPDATE slots SET closed = 0")
        conn.execute("DELETE FROM settings")
