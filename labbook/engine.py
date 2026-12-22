"""
Booking engine. Same rules as the original lab_booking.py, now on SQLite:

- book_slot:               one active booking per student per slot; picks a free machine
                           (preferred lab first) or adds the student to the waitlist
- cancel_booking:          frees the machine and promotes the next waitlisted student
- check_in:                QR scan; allowed until the machine is actually released
- release_unclaimed_slots: after the grace period, take the machine back ONLY if someone
                           is waiting, and give it to the best-ranked waitlisted student
- close_finished_slots:    at slot end, unclaimed bookings become NO_SHOW, waitlist expires

Every function takes `now` so the same code runs live and in the simulation.
All functions return plain dicts: {"ok": bool, "reason": str, ...}.
"""

from datetime import datetime, timedelta

from . import config
from .db import parse, ts, tx


def _now(now):
    return (now or datetime.now()).replace(microsecond=0)


def grace(conn):
    return timedelta(minutes=getattr(conn, "grace_minutes", config.GRACE_MINUTES))


def waitlist_score(requested_at, no_show_count):
    """Lower is better: earlier request wins, each past no-show pushes you back."""
    return requested_at + timedelta(minutes=config.NO_SHOW_PENALTY_MINUTES * no_show_count)


def log_event(conn, now, kind, student_id=None, slot_id=None, machine_id=None, detail=""):
    if getattr(conn, "log_events", True):
        conn.execute("INSERT INTO events (at, kind, student_id, slot_id, machine_id, detail) "
                     "VALUES (?, ?, ?, ?, ?, ?)",
                     (ts(now), kind, student_id, slot_id, machine_id, detail))


def _fail(reason, **extra):
    return {"ok": False, "reason": reason, **extra}


# ---------- Lookups ----------

def get_slot(conn, slot_id):
    return conn.execute("SELECT * FROM slots WHERE id = ?", (slot_id,)).fetchone()


def get_booking(conn, booking_id):
    row = conn.execute("SELECT b.*, s.start_at, s.end_at FROM bookings b JOIN slots s ON s.id = b.slot_id "
                       "WHERE b.id = ?", (booking_id,)).fetchone()
    return dict(row) if row else None


def active_booking(conn, student_id, slot_id):
    row = conn.execute("SELECT * FROM bookings WHERE student_id = ? AND slot_id = ? "
                       "AND status IN ('BOOKED','CHECKED_IN')", (student_id, slot_id)).fetchone()
    return dict(row) if row else None


def has_waiting(conn, slot_id):
    return conn.execute("SELECT 1 FROM waitlist WHERE slot_id = ? AND status = 'WAITING' LIMIT 1",
                        (slot_id,)).fetchone() is not None


def ranked_waitlist(conn, slot_id):
    rows = conn.execute(
        "SELECT w.*, s.name, s.no_show_count FROM waitlist w JOIN students s ON s.id = w.student_id "
        "WHERE w.slot_id = ? AND w.status = 'WAITING'", (slot_id,)).fetchall()
    return sorted(rows, key=lambda r: (waitlist_score(parse(r["requested_at"]), r["no_show_count"]), r["id"]))


# ---------- Internals ----------

_FREE_SQL = ("SELECT m.id FROM machines m WHERE m.active = 1 {lab} AND NOT EXISTS "
             "(SELECT 1 FROM bookings b WHERE b.machine_id = m.id AND b.slot_id = ? "
             "AND b.status IN ('BOOKED','CHECKED_IN')) ORDER BY m.id LIMIT 1")


def _free_machine(conn, slot_id, preferred_lab=None):
    """First free machine, trying the preferred lab first."""
    if preferred_lab:
        row = conn.execute(_FREE_SQL.format(lab="AND m.lab_id = ?"), (preferred_lab, slot_id)).fetchone()
        if row:
            return row["id"]
    row = conn.execute(_FREE_SQL.format(lab=""), (slot_id,)).fetchone()
    return row["id"] if row else None


def _create_booking(conn, student_id, slot_id, machine_id, now, deadline, promoted=False):
    cur = conn.execute(
        "INSERT INTO bookings (student_id, slot_id, machine_id, status, booked_at, check_in_deadline, promoted) "
        "VALUES (?, ?, ?, 'BOOKED', ?, ?, ?)",
        (student_id, slot_id, machine_id, ts(now), ts(deadline), int(promoted)))
    return cur.lastrowid


def _promote(conn, slot, machine_id, now):
    """Give machine_id to the best-ranked waitlisted student. Returns the new booking or None."""
    queue = ranked_waitlist(conn, slot["id"])
    if not queue:
        return None
    nxt = queue[0]
    conn.execute("UPDATE waitlist SET status = 'PROMOTED' WHERE id = ?", (nxt["id"],))
    start = parse(slot["start_at"])
    # Before the slot: normal deadline. Mid-slot: a fresh grace window from now.
    deadline = max(start + grace(conn), now + grace(conn))
    bid = _create_booking(conn, nxt["student_id"], slot["id"], machine_id, now, deadline, promoted=True)
    log_event(conn, now, "PROMOTED", nxt["student_id"], slot["id"], machine_id,
              f"From waitlist, check in by {deadline:%H:%M}")
    return get_booking(conn, bid)


# ---------- Public API ----------

def book_slot(conn, student_id, slot_id, preferred_lab=None, now=None):
    now = _now(now)
    with tx(conn):
        slot = get_slot(conn, slot_id)
        if not slot:
            return _fail("Slot does not exist")
        if not conn.execute("SELECT 1 FROM students WHERE id = ?", (student_id,)).fetchone():
            return _fail("Unknown student")
        start = parse(slot["start_at"])
        if now > start + grace(conn):
            return _fail("Slot has already started")

        existing = active_booking(conn, student_id, slot_id)
        if existing:
            return _fail("You already have a booking for this slot", booking=existing)
        if conn.execute("SELECT 1 FROM waitlist WHERE student_id = ? AND slot_id = ? AND status = 'WAITING'",
                        (student_id, slot_id)).fetchone():
            return _fail("You are already on the waitlist for this slot")

        machine_id = _free_machine(conn, slot_id, preferred_lab)
        if machine_id is None:
            conn.execute("INSERT INTO waitlist (student_id, slot_id, preferred_lab, requested_at) "
                         "VALUES (?, ?, ?, ?)", (student_id, slot_id, preferred_lab, ts(now)))
            position = [r["student_id"] for r in ranked_waitlist(conn, slot_id)].index(student_id) + 1
            log_event(conn, now, "WAITLISTED", student_id, slot_id, None, f"Position {position}")
            return _fail("No machine free, added to waitlist", waitlisted=True, position=position)

        bid = _create_booking(conn, student_id, slot_id, machine_id, now, start + grace(conn))
        log_event(conn, now, "BOOKED", student_id, slot_id, machine_id)
        return {"ok": True, "booking": get_booking(conn, bid)}


def cancel_booking(conn, student_id, slot_id, now=None, promote=True):
    now = _now(now)
    with tx(conn):
        booking = active_booking(conn, student_id, slot_id)
        if not booking:
            cur = conn.execute("UPDATE waitlist SET status = 'CANCELLED' WHERE student_id = ? AND slot_id = ? "
                               "AND status = 'WAITING'", (student_id, slot_id))
            if cur.rowcount:
                log_event(conn, now, "LEFT_WAITLIST", student_id, slot_id)
                return {"ok": True, "reason": "Removed from waitlist"}
            return _fail("No booking to cancel")
        if booking["status"] == "CHECKED_IN":
            return _fail("Already checked in, cannot cancel")

        conn.execute("UPDATE bookings SET status = 'CANCELLED', ended_at = ? WHERE id = ?",
                     (ts(now), booking["id"]))
        log_event(conn, now, "CANCELLED", student_id, slot_id, booking["machine_id"])

        promoted = None
        slot = get_slot(conn, slot_id)
        if promote and now < parse(slot["end_at"]):
            promoted = _promote(conn, slot, booking["machine_id"], now)
        return {"ok": True, "reason": "Booking cancelled", "promoted": promoted}


CHECKIN_SOURCES = {"QR": "QR scan", "SIM": "Simulated student", "MANUAL": "Lab assistant (manual)"}


def check_in(conn, student_id, machine_id=None, now=None, source="QR"):
    """Check a student in at a machine.

    machine_id is the machine whose QR code was scanned (None skips the machine check; the
    4-week simulation uses that). source: QR (a real scan), SIM (a simulated student) or
    MANUAL (a lab assistant). Everything runs in one write transaction, so it can't interleave
    with release_unclaimed_slots: a booking ends up checked in or released, never both.

    Window: from CHECKIN_OPENS_MINUTES before the slot until the booking's check_in_deadline
    (start + grace, or a fresh grace window for a student promoted from the waitlist). After the
    deadline the release job hands the machine to the waitlist at the next minute; if nobody
    is waiting the booking is kept and a late check-in is still accepted (marked late).
    """
    now = _now(now)
    source = source if source in CHECKIN_SOURCES else "QR"
    with tx(conn):
        if not conn.execute("SELECT 1 FROM students WHERE id = ?", (student_id,)).fetchone():
            return _fail(f"There's no student with ID {student_id}. Check the ID and try again.", code="UNKNOWN_STUDENT")
        T = ts(now)
        opens = ts(now + timedelta(minutes=config.CHECKIN_OPENS_MINUTES))
        rows = conn.execute(
            "SELECT b.*, s.start_at, s.end_at FROM bookings b JOIN slots s ON s.id = b.slot_id "
            "WHERE b.student_id = ? AND s.start_at <= ? AND s.end_at > ? ORDER BY b.id DESC",
            (student_id, opens, T)).fetchall()
        active = [r for r in rows if r["status"] in ("BOOKED", "CHECKED_IN")]
        if not active:
            return _explain_no_booking(conn, student_id, rows, machine_id, now)
        b = active[0]
        if machine_id and b["machine_id"] != machine_id:
            return _fail(f"Wrong machine. You scanned {machine_id}, but your booking for {_hm(b['start_at'])} "
                         f"is on {b['machine_id']}. Go to {b['machine_id']} and scan its code.",
                         code="WRONG_MACHINE", machine_id=b["machine_id"], scanned=machine_id)
        if b["status"] == "CHECKED_IN":
            return {"ok": True, "already": True, "code": "ALREADY_CHECKED_IN",
                    "reason": f"You're already checked in on {b['machine_id']} (since {_hm(b['checked_in_at'])}).",
                    "booking": get_booking(conn, b["id"])}
        deadline = parse(b["check_in_deadline"])
        late = now > deadline
        # The release job runs every minute; past that point a waiting student has priority
        if now > deadline + timedelta(minutes=1) and has_waiting(conn, b["slot_id"]):
            return _fail(f"Too late: check-in for {b['machine_id']} closed at {_hm(b['check_in_deadline'])} and "
                         "students are waiting, so the machine is going to the next one in line.",
                         code="DEADLINE_PASSED", machine_id=b["machine_id"])
        cur = conn.execute("UPDATE bookings SET status = 'CHECKED_IN', checked_in_at = ?, checkin_source = ? "
                           "WHERE id = ? AND status = 'BOOKED'", (T, source, b["id"]))
        if cur.rowcount != 1:
            return _fail("Your booking changed while you were checking in. Please scan again.", code="CONFLICT")
        detail = CHECKIN_SOURCES[source] + (" · late (no one was waiting)" if late else "")
        log_event(conn, now, "CHECKED_IN", student_id, b["slot_id"], b["machine_id"], detail)
        return {"ok": True, "late": late, "code": "CHECKED_IN", "source": source,
                "reason": f"Checked in on {b['machine_id']}" + (" (late, but nobody was waiting)" if late else "") + ".",
                "booking": get_booking(conn, b["id"])}


def _hm(value):
    return value[11:16] if value else ""


def _explain_no_booking(conn, student_id, rows, machine_id, now):
    """Why a student with no active booking in this window can't check in."""
    T = ts(now)
    released = next((r for r in rows if r["status"] == "NO_SHOW" and r["released"]), None)
    if released:
        new_owner = conn.execute("SELECT student_id FROM bookings WHERE slot_id = ? AND machine_id = ? "
                                 "AND status IN ('BOOKED','CHECKED_IN')", (released["slot_id"], released["machine_id"])).fetchone()
        return _fail(f"Your booking for {released['machine_id']} was released at {_hm(released['ended_at'])} because you "
                     f"hadn't checked in by {_hm(released['check_in_deadline'])}"
                     + (", and it now belongs to a student from the waitlist." if new_owner else "."),
                     code="RELEASED", machine_id=released["machine_id"])
    if any(r["status"] == "CANCELLED" for r in rows):
        return _fail("You cancelled your booking for this slot, so there's nothing to check in to.", code="CANCELLED")
    opens_cut = ts(now + timedelta(minutes=config.CHECKIN_OPENS_MINUTES))
    w = conn.execute("SELECT w.slot_id FROM waitlist w JOIN slots s ON s.id = w.slot_id WHERE w.student_id = ? "
                     "AND w.status = 'WAITING' AND s.start_at <= ? AND s.end_at > ?", (student_id, opens_cut, T)).fetchone()
    if w:
        pos = next((i + 1 for i, x in enumerate(ranked_waitlist(conn, w["slot_id"])) if x["student_id"] == student_id), None)
        return _fail(f"You're on the waitlist for this slot{f' (#{pos})' if pos else ''}, not booked yet. "
                     "If a machine is released to you, it will show in My bookings with its own deadline.", code="WAITLISTED")
    nxt = conn.execute("SELECT b.machine_id, s.start_at FROM bookings b JOIN slots s ON s.id = b.slot_id "
                       "WHERE b.student_id = ? AND b.status = 'BOOKED' AND s.start_at > ? AND substr(s.start_at,1,10) = ? "
                       "ORDER BY s.start_at LIMIT 1", (student_id, opens_cut, T[:10])).fetchone()
    if nxt:
        opens_at = parse(nxt["start_at"]) - timedelta(minutes=config.CHECKIN_OPENS_MINUTES)
        return _fail(f"Too early. Check-in for your {_hm(nxt['start_at'])} slot on {nxt['machine_id']} opens at "
                     f"{opens_at.strftime('%H:%M')}.", code="TOO_EARLY", machine_id=nxt["machine_id"])
    ended = conn.execute("SELECT b.machine_id, b.status, s.start_at, s.end_at FROM bookings b JOIN slots s ON s.id = b.slot_id "
                         "WHERE b.student_id = ? AND s.end_at <= ? AND s.end_at > ? AND b.status != 'CANCELLED' "
                         "ORDER BY s.end_at DESC LIMIT 1", (student_id, T, ts(now - timedelta(hours=3)))).fetchone()
    if ended:
        return _fail(f"Your {_hm(ended['start_at'])}–{_hm(ended['end_at'])} booking on {ended['machine_id']} has already ended.",
                     code="SLOT_ENDED")
    where = f" on {machine_id}" if machine_id else ""
    return _fail(f"You don't have a booking{where} for the current slot. Book a machine first.", code="NO_BOOKING")


def release_unclaimed_slots(conn, now=None):
    """Run every minute."""
    now = _now(now)
    released, reassigned = [], []
    with tx(conn):
        rows = conn.execute(
            "SELECT b.id, b.student_id, b.slot_id, b.machine_id FROM bookings b JOIN slots s ON s.id = b.slot_id "
            "WHERE b.status = 'BOOKED' AND b.check_in_deadline < ? AND s.end_at > ? "
            "AND EXISTS (SELECT 1 FROM waitlist w WHERE w.slot_id = b.slot_id AND w.status = 'WAITING') "
            "ORDER BY b.check_in_deadline, b.id", (ts(now), ts(now))).fetchall()
        for b in rows:
            # Nobody waiting: keep the booking so a late student can still check in
            if not has_waiting(conn, b["slot_id"]):
                continue
            conn.execute("UPDATE bookings SET status = 'NO_SHOW', released = 1, ended_at = ? WHERE id = ?",
                         (ts(now), b["id"]))
            conn.execute("UPDATE students SET no_show_count = no_show_count + 1 WHERE id = ?", (b["student_id"],))
            log_event(conn, now, "RELEASED", b["student_id"], b["slot_id"], b["machine_id"],
                      "Not checked in within grace period")
            released.append(dict(b))
            new_b = _promote(conn, get_slot(conn, b["slot_id"]), b["machine_id"], now)
            if new_b:
                reassigned.append(new_b)
    return {"released": released, "reassigned": reassigned}


def close_finished_slots(conn, now=None):
    """Bookings never claimed become NO_SHOW (counts against the student); waitlist expires."""
    now = _now(now)
    closed = []
    with tx(conn):
        for s in conn.execute("SELECT * FROM slots WHERE closed = 0 AND end_at <= ?", (ts(now),)).fetchall():
            no_shows = [r[0] for r in conn.execute(
                "SELECT student_id FROM bookings WHERE slot_id = ? AND status = 'BOOKED'", (s["id"],))]
            conn.executemany("UPDATE students SET no_show_count = no_show_count + 1 WHERE id = ?",
                             [(x,) for x in no_shows])
            conn.execute("UPDATE bookings SET status = 'NO_SHOW', ended_at = ? WHERE slot_id = ? AND status = 'BOOKED'",
                         (s["end_at"], s["id"]))
            conn.execute("UPDATE bookings SET ended_at = ? WHERE slot_id = ? AND status = 'CHECKED_IN'",
                         (s["end_at"], s["id"]))
            expired = conn.execute("UPDATE waitlist SET status = 'EXPIRED' WHERE slot_id = ? AND status = 'WAITING'",
                                   (s["id"],)).rowcount
            conn.execute("UPDATE slots SET closed = 1 WHERE id = ?", (s["id"],))
            if no_shows or expired:
                log_event(conn, parse(s["end_at"]), "SLOT_CLOSED", None, s["id"], None,
                          f"{len(no_shows)} no-shows, {expired} waitlist requests unserved")
            closed.append({"slot_id": s["id"], "no_shows": len(no_shows), "expired": expired})
    return closed
