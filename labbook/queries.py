"""Read-only views used by the website."""

from . import engine
from .db import parse, ts


def _scalar(conn, sql, args=()):
    return conn.execute(sql, args).fetchone()[0]


def machine_count(conn):
    return _scalar(conn, "SELECT COUNT(*) FROM machines WHERE active = 1")


def slot_phase(conn, slot, now):
    start, end = parse(slot["start_at"]), parse(slot["end_at"])
    if now < start:
        return "upcoming"
    if now <= start + engine.grace(conn):
        return "grace"
    if now < end:
        return "running"
    return "finished"


def slot_summary(conn, slot, now, total=None):
    sid = slot["id"]
    total = total if total is not None else machine_count(conn)
    counts = {r["status"]: r["n"] for r in conn.execute(
        "SELECT status, COUNT(*) n FROM bookings WHERE slot_id = ? GROUP BY status", (sid,))}
    booked, checked = counts.get("BOOKED", 0), counts.get("CHECKED_IN", 0)
    return {
        "id": sid,
        "start_at": slot["start_at"],
        "end_at": slot["end_at"],
        "phase": slot_phase(conn, slot, now),
        "total": total,
        "free": total - booked - checked,
        "booked": booked,
        "checked_in": checked,
        "overdue": _scalar(conn, "SELECT COUNT(*) FROM bookings WHERE slot_id = ? AND status = 'BOOKED' "
                                 "AND check_in_deadline < ?", (sid, ts(now))),
        "no_show": counts.get("NO_SHOW", 0),
        "cancelled": counts.get("CANCELLED", 0),
        "released": _scalar(conn, "SELECT COUNT(*) FROM bookings WHERE slot_id = ? AND released = 1", (sid,)),
        "promoted": _scalar(conn, "SELECT COUNT(*) FROM bookings WHERE slot_id = ? AND promoted = 1", (sid,)),
        "reallocated": _scalar(conn, "SELECT COUNT(*) FROM bookings WHERE slot_id = ? AND promoted = 1 "
                                     "AND status = 'CHECKED_IN'", (sid,)),
        "waiting": _scalar(conn, "SELECT COUNT(*) FROM waitlist WHERE slot_id = ? AND status = 'WAITING'", (sid,)),
        "utilization": round(100.0 * checked / total, 1) if total else 0,
    }


def current_slot(conn, now):
    """The slot running now, or the next one."""
    return conn.execute("SELECT * FROM slots WHERE end_at > ? ORDER BY start_at LIMIT 1", (ts(now),)).fetchone()


def days(conn):
    return [r[0] for r in conn.execute("SELECT DISTINCT substr(start_at, 1, 10) FROM slots ORDER BY 1")]


def day_slots(conn, day, now, student_id=None):
    total = machine_count(conn)
    out = []
    for s in conn.execute("SELECT * FROM slots WHERE substr(start_at, 1, 10) = ? ORDER BY start_at", (day,)):
        item = slot_summary(conn, s, now, total)
        if student_id:
            b = conn.execute("SELECT * FROM bookings WHERE student_id = ? AND slot_id = ? ORDER BY id DESC LIMIT 1",
                             (student_id, s["id"])).fetchone()
            item["my_booking"] = dict(b) if b else None
            ranked = [r["student_id"] for r in engine.ranked_waitlist(conn, s["id"])]
            item["my_waitlist_position"] = ranked.index(student_id) + 1 if student_id in ranked else None
        out.append(item)
    return out


def lab_grid(conn, slot_id, now):
    active = {r["machine_id"]: r for r in conn.execute(
        "SELECT b.*, s.name FROM bookings b JOIN students s ON s.id = b.student_id "
        "WHERE b.slot_id = ? AND b.status IN ('BOOKED','CHECKED_IN')", (slot_id,))}
    released = {r[0] for r in conn.execute(
        "SELECT machine_id FROM bookings WHERE slot_id = ? AND released = 1", (slot_id,))}
    labs = {}
    for m in conn.execute("SELECT m.id, m.lab_id, l.name FROM machines m JOIN labs l ON l.id = m.lab_id "
                          "ORDER BY m.lab_id, m.id"):
        b = active.get(m["id"])
        if not b:
            state = "free"
        elif b["status"] == "CHECKED_IN":
            state = "in_use"
        elif parse(b["check_in_deadline"]) < now:
            state = "overdue"
        else:
            state = "booked"
        lab = labs.setdefault(m["lab_id"], {"id": m["lab_id"], "name": m["name"], "machines": []})
        lab["machines"].append({
            "id": m["id"], "state": state,
            "student_id": b["student_id"] if b else None,
            "student_name": b["name"] if b else None,
            "deadline": b["check_in_deadline"] if b else None,
            "promoted": bool(b["promoted"]) if b else False,
            "was_released": m["id"] in released,
            "booked_at": b["booked_at"] if b else None,
            "checked_in_at": b["checked_in_at"] if b else None,
            "checkin_source": b["checkin_source"] if b else None,
        })
    return list(labs.values())


def waitlist(conn, slot_id):
    out = []
    for i, r in enumerate(engine.ranked_waitlist(conn, slot_id), 1):
        out.append({"rank": i, "student_id": r["student_id"], "name": r["name"],
                    "requested_at": r["requested_at"], "no_show_count": r["no_show_count"],
                    "score": ts(engine.waitlist_score(parse(r["requested_at"]), r["no_show_count"]))})
    return out


def student(conn, student_id):
    row = conn.execute("SELECT * FROM students WHERE id = ?", (student_id,)).fetchone()
    return dict(row) if row else None


def student_bookings(conn, student_id, now):
    rows = conn.execute(
        "SELECT b.*, s.start_at, s.end_at FROM bookings b JOIN slots s ON s.id = b.slot_id "
        "WHERE b.student_id = ? ORDER BY s.start_at DESC, b.id DESC LIMIT 40", (student_id,)).fetchall()
    bookings = []
    for r in rows:
        d = dict(r)
        d["phase"] = slot_phase(conn, r, now)
        bookings.append(d)
    waits = []
    for w in conn.execute("SELECT w.*, s.start_at, s.end_at FROM waitlist w JOIN slots s ON s.id = w.slot_id "
                          "WHERE w.student_id = ? AND w.status = 'WAITING' ORDER BY s.start_at", (student_id,)):
        ranked = [r["student_id"] for r in engine.ranked_waitlist(conn, w["slot_id"])]
        waits.append({**dict(w), "position": ranked.index(student_id) + 1})
    return {"bookings": bookings, "waitlist": waits}


def search_students(conn, q, limit=12):
    like = f"%{q}%"
    return [dict(r) for r in conn.execute(
        "SELECT * FROM students WHERE id LIKE ? OR name LIKE ? ORDER BY id LIMIT ?", (like, like, limit))]


def recent_events(conn, limit=40, slot_id=None):
    sql = ("SELECT e.*, s.name FROM events e LEFT JOIN students s ON s.id = e.student_id "
           + ("WHERE e.slot_id = ? " if slot_id else "") + "ORDER BY e.id DESC LIMIT ?")
    args = (slot_id, limit) if slot_id else (limit,)
    return [dict(r) for r in conn.execute(sql, args)]


def day_stats(conn, day, now):
    """Totals for one day, over slots that have started."""
    slots = conn.execute("SELECT * FROM slots WHERE substr(start_at, 1, 10) = ? AND start_at <= ?",
                         (day, ts(now))).fetchall()
    ids = [s["id"] for s in slots]
    total = machine_count(conn)
    if not ids:
        return {"slots_started": 0, "checked_in": 0, "no_show": 0, "released": 0, "reallocated": 0,
                "waitlisted": 0, "bookings": 0, "utilization": 0}
    marks = ",".join("?" * len(ids))

    def q(where):
        return _scalar(conn, f"SELECT COUNT(*) FROM bookings WHERE slot_id IN ({marks}) AND {where}", ids)
    checked = q("status = 'CHECKED_IN'")
    return {
        "slots_started": len(ids),
        "bookings": q("promoted = 0"),
        "checked_in": checked,
        "no_show": q("status = 'NO_SHOW'"),
        "released": q("released = 1"),
        "reallocated": q("promoted = 1 AND status = 'CHECKED_IN'"),
        "waitlisted": _scalar(conn, f"SELECT COUNT(*) FROM waitlist WHERE slot_id IN ({marks})", ids),
        "utilization": round(100.0 * checked / (total * len(ids)), 1) if total else 0,
    }
