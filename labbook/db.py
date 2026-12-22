"""SQLite schema, connection and seed data."""

import os
import random
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta

from . import config

FMT = "%Y-%m-%d %H:%M:%S"


def ts(dt):
    return dt.strftime(FMT)


def parse(s):
    return datetime.fromisoformat(s)


class Connection(sqlite3.Connection):
    """sqlite3 connection with two per-connection switches used by the engine."""
    log_events = True
    grace_minutes = config.GRACE_MINUTES


SCHEMA = """
CREATE TABLE IF NOT EXISTS labs (
    id   TEXT PRIMARY KEY,
    name TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS machines (
    id     TEXT PRIMARY KEY,
    lab_id TEXT NOT NULL REFERENCES labs(id),
    active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS students (
    id            TEXT PRIMARY KEY,
    name          TEXT NOT NULL,
    no_show_count INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS slots (
    id       TEXT PRIMARY KEY,
    start_at TEXT NOT NULL,
    end_at   TEXT NOT NULL,
    closed   INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS ix_slots_start ON slots(start_at);

CREATE TABLE IF NOT EXISTS bookings (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    student_id        TEXT NOT NULL REFERENCES students(id),
    slot_id           TEXT NOT NULL REFERENCES slots(id),
    machine_id        TEXT NOT NULL REFERENCES machines(id),
    status            TEXT NOT NULL CHECK (status IN ('BOOKED','CHECKED_IN','NO_SHOW','CANCELLED')),
    booked_at         TEXT NOT NULL,
    check_in_deadline TEXT NOT NULL,
    checked_in_at     TEXT,
    checkin_source    TEXT,                        -- QR / SIM / MANUAL
    ended_at          TEXT,
    promoted          INTEGER NOT NULL DEFAULT 0,  -- came from the waitlist
    released          INTEGER NOT NULL DEFAULT 0   -- taken back after the grace period
);
-- One active booking per student per slot, one per machine per slot
CREATE UNIQUE INDEX IF NOT EXISTS ux_booking_student ON bookings(student_id, slot_id)
    WHERE status IN ('BOOKED','CHECKED_IN');
CREATE UNIQUE INDEX IF NOT EXISTS ux_booking_machine ON bookings(machine_id, slot_id)
    WHERE status IN ('BOOKED','CHECKED_IN');
CREATE INDEX IF NOT EXISTS ix_booking_slot ON bookings(slot_id, status);
CREATE INDEX IF NOT EXISTS ix_booking_deadline ON bookings(status, check_in_deadline);
CREATE INDEX IF NOT EXISTS ix_booking_student ON bookings(student_id);

CREATE TABLE IF NOT EXISTS waitlist (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    student_id    TEXT NOT NULL REFERENCES students(id),
    slot_id       TEXT NOT NULL REFERENCES slots(id),
    preferred_lab TEXT,
    requested_at  TEXT NOT NULL,
    status        TEXT NOT NULL DEFAULT 'WAITING'
                  CHECK (status IN ('WAITING','PROMOTED','CANCELLED','EXPIRED'))
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_waitlist ON waitlist(student_id, slot_id) WHERE status = 'WAITING';
CREATE INDEX IF NOT EXISTS ix_waitlist_slot ON waitlist(slot_id, status);

CREATE TABLE IF NOT EXISTS events (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    at         TEXT NOT NULL,
    kind       TEXT NOT NULL,
    student_id TEXT,
    slot_id    TEXT,
    machine_id TEXT,
    detail     TEXT
);

CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT
);

-- Behaviour of simulated students in the live demo (not used by real students)
CREATE TABLE IF NOT EXISTS sim_arrivals (
    student_id     TEXT NOT NULL,
    slot_id        TEXT NOT NULL,
    arrive_at      TEXT,
    cancel_at      TEXT,
    promo_response INTEGER,
    PRIMARY KEY (student_id, slot_id)
);
"""

FIRST_NAMES = ["Aarav", "Diya", "Kabir", "Meera", "Rohan", "Ananya", "Vihaan", "Isha", "Arjun", "Sara",
               "Kunal", "Priya", "Dev", "Nisha", "Aditya", "Riya", "Yash", "Tara", "Neel", "Kavya",
               "Sam", "Alex", "Jordan", "Maya", "Leo", "Zara", "Omar", "Lina", "Ravi", "Pooja"]
LAST_NAMES = ["Sharma", "Patel", "Iyer", "Reddy", "Gupta", "Nair", "Khan", "Das", "Mehta", "Joshi",
              "Singh", "Rao", "Bose", "Kapoor", "Verma", "Menon", "Shah", "Pillai", "Chopra", "Sen"]


def connect(path=None):
    path = path or config.DB_PATH
    if path != ":memory:":
        os.makedirs(os.path.dirname(path), exist_ok=True)
    conn = sqlite3.connect(path, timeout=15, isolation_level=None,
                           check_same_thread=False, factory=Connection)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    if path != ":memory:":
        conn.execute("PRAGMA journal_mode = WAL")
    return conn


@contextmanager
def tx(conn):
    """Write transaction. Nested calls join the outer transaction."""
    if conn.in_transaction:
        yield conn
        return
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def create_schema(conn):
    conn.executescript(SCHEMA)
    # Databases made before QR check-in existed
    cols = {r[1] for r in conn.execute("PRAGMA table_info(bookings)")}
    if "checkin_source" not in cols:
        conn.execute("ALTER TABLE bookings ADD COLUMN checkin_source TEXT")
        conn.execute("UPDATE bookings SET checkin_source = 'SIM' WHERE checked_in_at IS NOT NULL")
        conn.commit()


def seed_static(conn, labs=config.LABS, per_lab=config.MACHINES_PER_LAB,
                students=config.STUDENTS, seed=1):
    rng = random.Random(seed)
    with tx(conn):
        for lab in range(1, labs + 1):
            conn.execute("INSERT OR IGNORE INTO labs VALUES (?, ?)", (f"LAB{lab}", f"Lab {lab}"))
            conn.executemany("INSERT OR IGNORE INTO machines (id, lab_id) VALUES (?, ?)",
                             [(f"L{lab}-M{n:02d}", f"LAB{lab}") for n in range(1, per_lab + 1)])
        conn.executemany("INSERT OR IGNORE INTO students (id, name) VALUES (?, ?)",
                         [(f"S{i:04d}", f"{rng.choice(FIRST_NAMES)} {rng.choice(LAST_NAMES)}")
                          for i in range(1, students + 1)])


def slot_id_for(start):
    return start.strftime("%Y%m%d-%H%M")


def add_slot(conn, start, minutes=config.SLOT_MINUTES, slot_id=None):
    sid = slot_id or slot_id_for(start)
    conn.execute("INSERT OR IGNORE INTO slots (id, start_at, end_at) VALUES (?, ?, ?)",
                 (sid, ts(start), ts(start + timedelta(minutes=minutes))))
    return sid


def week_monday(d):
    return (d - timedelta(days=d.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)


def seed_slots(conn, first_day, weeks=config.WEEKS_OF_SLOTS):
    with tx(conn):
        for w in range(weeks):
            for d in range(config.WORKING_DAYS):
                day = first_day + timedelta(weeks=w, days=d)
                for i in range(config.SLOTS_PER_DAY):
                    add_slot(conn, day + timedelta(hours=config.FIRST_SLOT_HOUR,
                                                   minutes=i * config.SLOT_MINUTES))


def init_db(path=None, reset=False):
    path = path or config.DB_PATH
    if reset and path != ":memory:":
        for suffix in ("", "-wal", "-shm"):
            if os.path.exists(path + suffix):
                os.remove(path + suffix)
    conn = connect(path)
    create_schema(conn)
    if conn.execute("SELECT COUNT(*) FROM machines").fetchone()[0] == 0:
        seed_static(conn)
        seed_slots(conn, week_monday(datetime.now()))
    return conn
