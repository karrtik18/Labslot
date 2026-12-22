"""Settings for the lab booking system. Override DB path / port with env vars."""

import os

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _load_env_file(path):
    """Local settings from a private .env file (NAME=value lines). Real environment variables win."""
    if os.path.isfile(path):
        with open(path, encoding="utf-8-sig") as f:
            for line in f:
                name, eq, value = line.strip().partition("=")
                if eq and not name.startswith("#"):
                    os.environ.setdefault(name.strip(), value.strip())


_load_env_file(os.path.join(BASE_DIR, ".env"))
DB_PATH = os.environ.get("LABBOOK_DB", os.path.join(BASE_DIR, "data", "labbook.db"))
WEB_DIR = os.path.join(BASE_DIR, "web")
HOST = os.environ.get("HOST", "127.0.0.1")
PORT = int(os.environ.get("PORT", "8000"))
# When set, clock / seed / release / reset need header "X-Admin-Token: <value>". Set it on any public deployment.
ADMIN_TOKEN = os.environ.get("ADMIN_TOKEN", "")
MAX_BODY_BYTES = 64 * 1024
# Signs machine QR codes. Set it on a deployment so printed stickers survive a database reset.
QR_SECRET = os.environ.get("QR_SECRET", "")
# Address printed in QR codes, e.g. https://labs.example.edu (default: the address the page was opened on)
PUBLIC_URL = os.environ.get("PUBLIC_URL", "").rstrip("/")
if not PUBLIC_URL and os.environ.get("RAILWAY_PUBLIC_DOMAIN"):  # Railway sets this once a domain exists
    PUBLIC_URL = "https://" + os.environ["RAILWAY_PUBLIC_DOMAIN"]
ON_RAILWAY = bool(os.environ.get("RAILWAY_ENVIRONMENT") or os.environ.get("RAILWAY_ENVIRONMENT_NAME"))

# Campus
LABS = 6
MACHINES_PER_LAB = 40
STUDENTS = 2000

# Timetable
SLOTS_PER_DAY = 8
FIRST_SLOT_HOUR = 9
SLOT_MINUTES = 60
WORKING_DAYS = 5
WEEKS_OF_SLOTS = 4

# Rules
GRACE_MINUTES = 5               # check-in window after slot start
NO_SHOW_PENALTY_MINUTES = 10    # each past no-show pushes you back this much in the waitlist
CHECKIN_OPENS_MINUTES = 10      # check-in opens this many minutes before slot start

# Live clock: how far back the server catches up after being idle
MAX_CATCHUP_MINUTES = 3 * 24 * 60
