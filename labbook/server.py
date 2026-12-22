"""HTTP server: JSON API under /api/, static website from web/. Standard library only."""

import hmac
import json
import mimetypes
import os
import secrets
import threading
import traceback
from dataclasses import asdict
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from . import config, db, engine, live, ml, qr, queries, simulation
from .db import parse, ts

mimetypes.add_type("image/webp", ".webp")
mimetypes.add_type("image/svg+xml", ".svg")

ROUTES = {}
ADMIN_ROUTES = set()
_sim_lock = threading.Lock()
_slots_checked = None  # (database, day) for which upcoming slots were last topped up


def ensure_slots(conn):
    """Keep the next 4 weeks bookable: checked once per campus day, and harmless to repeat."""
    global _slots_checked
    today = live.now(conn)
    key = (config.DB_PATH, today.date())
    if key != _slots_checked:
        db.seed_slots(conn, db.week_monday(today))
        _slots_checked = key

SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
    "X-Frame-Options": "DENY",
    "Content-Security-Policy": ("default-src 'self'; img-src 'self' data: blob:; media-src 'self' blob:; "
                                "style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; "
                                "connect-src 'self'; frame-ancestors 'none'"),
    "Permissions-Policy": "camera=(self), microphone=(), geolocation=()",
}


class Raw:
    """A non-JSON response (QR images, stylesheets)."""
    def __init__(self, data, ctype, filename=None):
        self.data = data if isinstance(data, bytes) else data.encode()
        self.ctype, self.filename = ctype, filename


def route(method, path, admin=False):
    def wrap(fn):
        ROUTES[(method, path)] = fn
        if admin:
            ADMIN_ROUTES.add((method, path))
        return fn
    return wrap


def _require(data, *keys):
    missing = [k for k in keys if not data.get(k)]
    if missing:
        raise ValueError("Missing: " + ", ".join(missing))


# ---------- Read endpoints ----------

@route("GET", "/api/state")
def state(conn, q, body):
    now = live.now(conn)
    slot = queries.current_slot(conn, now)
    return {
        "now": ts(now),
        "real_now": ts(datetime.now().replace(microsecond=0)),
        "offset_minutes": round(live.offset_seconds(conn) / 60),
        "grace_minutes": engine.grace(conn).seconds // 60,
        "machines": queries.machine_count(conn),
        "labs": [dict(r) for r in conn.execute("SELECT * FROM labs ORDER BY id")],
        "days": queries.days(conn),
        "current_slot": queries.slot_summary(conn, slot, now) if slot else None,
        "admin_required": bool(config.ADMIN_TOKEN),
    }


@route("GET", "/api/health")
def health(conn, q, body):
    return {"ok": True, "now": ts(live.now(conn))}


@route("GET", "/api/students")
def students(conn, q, body):
    return {"students": queries.search_students(conn, q.get("q", ""))}


@route("GET", "/api/student")
def student(conn, q, body):
    _require(q, "id")
    s = queries.student(conn, q["id"])
    if not s:
        return {"error": "Unknown student"}, 404
    return {"student": s, **queries.student_bookings(conn, q["id"], live.now(conn))}


@route("GET", "/api/slots")
def slots(conn, q, body):
    now = live.now(conn)
    day = q.get("date") or now.strftime("%Y-%m-%d")
    return {"date": day, "slots": queries.day_slots(conn, day, now, q.get("student_id"))}


@route("GET", "/api/slot")
def slot_detail(conn, q, body):
    now = live.now(conn)
    slot = engine.get_slot(conn, q["id"]) if q.get("id") else queries.current_slot(conn, now)
    if not slot:
        return {"error": "No slot"}, 404
    day = slot["start_at"][:10]
    return {
        "summary": queries.slot_summary(conn, slot, now),
        "labs": queries.lab_grid(conn, slot["id"], now),
        "waitlist": queries.waitlist(conn, slot["id"]),
        "day_stats": queries.day_stats(conn, day, now),
        "events": queries.recent_events(conn, 30, slot["id"]),
    }


@route("GET", "/api/events")
def events(conn, q, body):
    return {"events": queries.recent_events(conn, int(q.get("limit", 40)))}


@route("GET", "/api/simulate/defaults")
def sim_defaults(conn, q, body):
    p = asdict(simulation.Params())
    return {"params": p}


# ---------- Student actions ----------

@route("POST", "/api/book")
def book(conn, b, body):
    _require(body, "student_id", "slot_id")
    return engine.book_slot(conn, body["student_id"], body["slot_id"], body.get("preferred_lab") or None,
                            now=live.now(conn))


@route("POST", "/api/cancel")
def cancel(conn, q, body):
    _require(body, "student_id", "slot_id")
    return engine.cancel_booking(conn, body["student_id"], body["slot_id"], now=live.now(conn))


@route("POST", "/api/checkin")
def checkin(conn, q, body):
    """Student check-in. `qr` is the text read from the machine's QR code (scanned in the app or
    opened from the phone camera); the server checks its signature before anything else."""
    _require(body, "student_id")
    if not body.get("qr"):
        return {"ok": False, "code": "INVALID_QR", "reason": "Scan the QR code on your machine to check in."}
    try:
        machine_id = qr.parse_payload(conn, str(body["qr"]))
    except qr.QRError as e:
        return {"ok": False, "code": "INVALID_QR", "reason": str(e)}
    res = engine.check_in(conn, str(body["student_id"]).strip().upper(), machine_id, now=live.now(conn), source="QR")
    return {**res, "scanned": machine_id}


@route("POST", "/api/checkin/manual", admin=True)
def checkin_manual(conn, q, body):
    """Lab assistant checks a student in by hand (dead phone, damaged sticker)."""
    _require(body, "student_id", "machine_id")
    return engine.check_in(conn, str(body["student_id"]).strip().upper(), str(body["machine_id"]).strip().upper(),
                           now=live.now(conn), source="MANUAL")


@route("GET", "/api/changes")
def changes(conn, q, body):
    """Cheap poll target: the latest event id changes whenever anything happens (and polling drives the clock)."""
    row = conn.execute("SELECT COALESCE(MAX(id), 0) FROM events").fetchone()
    return {"v": row[0], "now": ts(live.now(conn))}


# ---------- Predictions (labbook/ml.py). Advice only: they never decide who gets a machine ----------

def _slot_or_404(conn, slot_id):
    slot = engine.get_slot(conn, slot_id)
    if not slot:
        raise KeyError("Unknown slot")
    return slot


@route("GET", "/api/ml/recommend")
def ml_recommend(conn, q, body):
    """?student_id=S0007[&date=YYYY-MM-DD] -> slots and labs that suit this student."""
    _require(q, "student_id")
    return ml.recommend(conn, q["student_id"].strip().upper(), live.now(conn), day=q.get("date"),
                        top=6 if q.get("date") else 3)


@route("GET", "/api/ml/outlook")
def ml_outlook(conn, q, body):
    """?date=YYYY-MM-DD -> how busy each slot of that day is expected to be."""
    _require(q, "date")
    return {"slots": ml.day_outlook(conn, q["date"])}


@route("GET", "/api/ml/waitlist")
def ml_waitlist(conn, q, body):
    """?student_id=&slot_id= -> chance that this waitlist place turns into a machine."""
    _require(q, "student_id", "slot_id")
    slot = _slot_or_404(conn, q["slot_id"])
    ranked = [r["student_id"] for r in engine.ranked_waitlist(conn, slot["id"])]
    if q["student_id"] not in ranked:
        return {"error": "Not on this waitlist"}, 404
    position = ranked.index(q["student_id"]) + 1
    return {"position": position, **ml.waitlist_chance(conn, slot, position, live.now(conn))}


@route("GET", "/api/ml/risks", admin=True)
def ml_risks(conn, q, body):
    """?slot_id= -> no-show risk of each booking (names individual students, so lab assistants only)."""
    _require(q, "slot_id")
    slot = _slot_or_404(conn, q["slot_id"])
    return {**ml.slot_risks(conn, slot, live.now(conn)), **ml.slot_subjects(conn, slot)}


@route("GET", "/api/ml/forecast")
def ml_forecast(conn, q, body):
    return ml.forecast(conn, live.now(conn), int(q.get("weeks", 12)))


@route("GET", "/api/ml/info")
def ml_info(conn, q, body):
    return ml.info()


# ---------- Machine QR codes (lab assistants) ----------

def _qr_machine(conn, q):
    machine_id = (q.get("machine") or "").strip().upper()
    row = conn.execute("SELECT m.id, l.name FROM machines m JOIN labs l ON l.id = m.lab_id WHERE m.id = ?",
                       (machine_id,)).fetchone()
    if not row:
        raise KeyError(f"Unknown machine {machine_id or '(none)'}")
    return row


@route("GET", "/api/qr", admin=True)
def qr_code(conn, q, body):
    """?machine=L1-M01&format=svg|png|json[&download=1]"""
    m = _qr_machine(conn, q)
    payload = qr.machine_payload(conn, q["_base"], m["id"])
    matrix = qr.encode(payload, "M")
    fmt = q.get("format", "svg")
    name = f"labslot-{m['id']}" if q.get("download") else None
    if fmt == "png":
        return Raw(qr.to_png(matrix, scale=int(q.get("scale", 12)) if str(q.get("scale", "12")).isdigit() else 12),
                   "image/png", name and name + ".png")
    svg = qr.to_svg(matrix, title=f"{m['name']} · {m['id']}", caption=f"{m['name']} · {m['id']}")
    if fmt == "json":
        return {"machine": m["id"], "lab": m["name"], "payload": payload, "svg": svg}
    return Raw(svg, "image/svg+xml", name and name + ".svg")


@route("GET", "/api/qr/sheet", admin=True)
def qr_sheet(conn, q, body):
    """Every machine's QR code (optionally one lab) for the printable sticker sheet."""
    lab = (q.get("lab") or "").upper()
    rows = conn.execute("SELECT m.id, l.name, l.id AS lab_id FROM machines m JOIN labs l ON l.id = m.lab_id "
                        + ("WHERE l.id = ? " if lab else "") + "ORDER BY l.id, m.id", (lab,) if lab else ()).fetchall()
    out = []
    for r in rows:
        payload = qr.machine_payload(conn, q["_base"], r["id"])
        out.append({"machine": r["id"], "lab": r["name"], "svg": qr.to_svg(qr.encode(payload, "M"))})
    return {"base": q["_base"], "machines": out}


# ---------- Admin / simulation controls ----------

@route("POST", "/api/clock", admin=True)
def clock(conn, q, body):
    action = body.get("action")
    if action == "advance":
        steps = live.advance(conn, int(body.get("minutes", 1)))
    elif action == "set":
        _require(body, "at")
        steps = live.set_clock(conn, datetime.fromisoformat(body["at"].replace("T", " ")))
    elif action == "next_slot":
        now = live.now(conn)
        nxt = conn.execute("SELECT start_at FROM slots WHERE start_at > ? ORDER BY start_at LIMIT 1",
                           (ts(now),)).fetchone()
        if not nxt:
            return {"ok": False, "reason": "No later slot"}
        steps = live.set_clock(conn, parse(nxt[0]))
    elif action == "real":
        steps = live.use_real_time(conn)
    else:
        raise ValueError("Unknown clock action")
    return {"ok": True, "now": ts(live.now(conn)), "minutes_processed": steps}


@route("POST", "/api/release", admin=True)
def release(conn, q, body):
    res = engine.release_unclaimed_slots(conn, live.now(conn))
    return {"ok": True, "released": len(res["released"]), "reassigned": len(res["reassigned"])}


@route("POST", "/api/seed", admin=True)
def seed(conn, q, body):
    day = body.get("date") or live.now(conn).strftime("%Y-%m-%d")
    return {"ok": True, **live.seed_day(conn, day, body)}


@route("POST", "/api/reset", admin=True)
def reset(conn, q, body):
    live.clear_all(conn)
    return {"ok": True}


@route("POST", "/api/simulate")
def simulate(conn, q, body):
    if not _sim_lock.acquire(blocking=False):
        return {"error": "A simulation is already running, try again shortly"}, 429
    try:
        return simulation.run(body)
    finally:
        _sim_lock.release()


# ---------- HTTP plumbing ----------

class Handler(BaseHTTPRequestHandler):
    server_version = "LabBook/1.0"

    def log_message(self, fmt, *args):
        pass

    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def _dispatch(self, method):
        url = urlparse(self.path)
        if not url.path.startswith("/api/"):
            return self._static(url.path)
        fn = ROUTES.get((method, url.path))
        if not fn:
            self._drain()
            return self._json({"error": "Not found"}, 404)
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        query["_base"] = config.PUBLIC_URL or self._base_url()
        if (method, url.path) in ADMIN_ROUTES and config.ADMIN_TOKEN:
            given = self.headers.get("X-Admin-Token", "")
            if not hmac.compare_digest(given.encode(), config.ADMIN_TOKEN.encode()):
                self._drain()
                return self._json({"error": "Admin password required"}, 401)
        try:
            body = {}
            if method == "POST":
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                except ValueError:
                    return self._json({"error": "Bad Content-Length"}, 400)
                if length > config.MAX_BODY_BYTES:
                    self._drain()
                    return self._json({"error": "Request too large"}, 413)
                try:
                    body = json.loads(self.rfile.read(length) or b"{}")
                except (json.JSONDecodeError, UnicodeDecodeError):
                    return self._json({"error": "Request body must be valid JSON"}, 400)
                if not isinstance(body, dict):
                    return self._json({"error": "Request body must be a JSON object"}, 400)
            conn = db.connect()
            try:
                if url.path not in ("/api/simulate", "/api/health"):
                    live.tick(conn)
                    ensure_slots(conn)
                result = fn(conn, query, body)
            finally:
                conn.close()
            if isinstance(result, Raw):
                return self._raw(result)
            status = 200
            if isinstance(result, tuple):
                result, status = result
            self._json(result, status)
        except (ValueError, KeyError) as e:
            self._json({"error": str(e)}, 400)
        except Exception:  # noqa: BLE001
            traceback.print_exc()
            self._json({"error": "Something went wrong on the server. Please try again."}, 500)

    def _drain(self, limit=1024 * 1024):
        """Read an unwanted request body before refusing it. Closing with unread data can reset the
        connection, and the client then sees a network error instead of our answer."""
        try:
            left = min(limit, int(self.headers.get("Content-Length") or 0))
            while left > 0:
                chunk = self.rfile.read(min(left, 65536))
                if not chunk:
                    break
                left -= len(chunk)
        except (ValueError, OSError):
            pass

    def _json(self, data, status=200):
        payload = json.dumps(data, default=str).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self._security_headers()
        self.end_headers()
        self.wfile.write(payload)

    def _base_url(self):
        host = (self.headers.get("X-Forwarded-Host") or self.headers.get("Host") or f"127.0.0.1:{config.PORT}").split(",")[0].strip()
        proto = (self.headers.get("X-Forwarded-Proto") or "http").split(",")[0].strip()
        if not all(c.isalnum() or c in ".-:[]" for c in host):
            host = f"127.0.0.1:{config.PORT}"
        return f"{'https' if proto == 'https' else 'http'}://{host}"

    def _raw(self, r):
        self.send_response(200)
        self.send_header("Content-Type", r.ctype)
        self.send_header("Content-Length", str(len(r.data)))
        self.send_header("Cache-Control", "no-store")
        if r.filename:
            self.send_header("Content-Disposition", f'attachment; filename="{r.filename}"')
        self._security_headers()
        self.end_headers()
        self.wfile.write(r.data)

    def _fonts_css(self):
        """@font-face for Graphik: a locally installed copy first, then licensed files dropped in web/fonts/."""
        weights = {400: "Regular", 500: "Medium", 600: "Semibold", 700: "Bold"}
        fonts_dir = os.path.join(config.WEB_DIR, "fonts")
        css = []
        for w, name in weights.items():
            src = [f'local("Graphik {name}")', f'local("Graphik-{name}")']
            if w == 400:
                src.insert(0, 'local("Graphik")')
            for ext, fmt in (("woff2", "woff2"), ("woff", "woff"), ("otf", "opentype"), ("ttf", "truetype")):
                if os.path.isfile(os.path.join(fonts_dir, f"Graphik-{name}.{ext}")):
                    src.append(f'url("/fonts/Graphik-{name}.{ext}") format("{fmt}")')
            css.append(f'@font-face {{ font-family: "Graphik"; font-weight: {w}; font-style: normal; '
                       f'font-display: swap; src: {", ".join(src)}; }}')
        return Raw("\n".join(css) + "\n", "text/css; charset=utf-8")

    def _static(self, path):
        if path == "/fonts.css":
            return self._raw(self._fonts_css())
        if path in ("", "/"):
            path = "/index.html"
        elif path == "/checkin":
            path = "/checkin.html"
        elif path == "/qr-sheet":
            path = "/qr-sheet.html"
        root = os.path.normpath(config.WEB_DIR)
        full = os.path.normpath(os.path.join(root, path.lstrip("/")))
        status = 200
        if not full.startswith(root + os.sep) or not os.path.isfile(full):
            full, status = os.path.join(root, "404.html"), 404
        with open(full, "rb") as f:
            data = f.read()
        self.send_response(status)
        self.send_header("Content-Type", (mimetypes.guess_type(full)[0] or "application/octet-stream")
                         + ("; charset=utf-8" if full.endswith((".html", ".js", ".css")) else ""))
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache")
        self._security_headers()
        self.end_headers()
        self.wfile.write(data)

    def _security_headers(self):
        for k, v in SECURITY_HEADERS.items():
            self.send_header(k, v)


def serve(host=config.HOST, port=config.PORT):
    db.init_db().close()
    if config.ON_RAILWAY and not config.ADMIN_TOKEN:  # never leave "Clear all data" open to the internet
        config.ADMIN_TOKEN = secrets.token_urlsafe(12)
        print(f"ADMIN_TOKEN is not set. Temporary admin password until the next restart: {config.ADMIN_TOKEN}", flush=True)
    httpd = ThreadingHTTPServer((host, port), Handler)
    httpd.daemon_threads = True
    print(f"Lab booking system running at http://{host}:{port}"
          + ("" if config.ADMIN_TOKEN else "  (no ADMIN_TOKEN set: admin actions are open)"), flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
