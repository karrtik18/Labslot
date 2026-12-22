"""QR codes for machines: a small standard-library QR encoder plus signed check-in payloads.

Each machine's QR code holds a URL like

    https://labs.example.edu/checkin?m=L3-M17&k=4f0c9a1b2e7d

`m` is the machine and `k` is an HMAC of it, so a code can't be made up or edited by hand
(the server rejects it as an invalid QR code). The code never changes between slots: the
server works out whose booking it is at scan time. Opening the URL with a phone's camera app
goes to the check-in page; scanning it inside LabSlot sends the same text to /api/checkin.

The encoder follows ISO/IEC 18004 (byte mode, versions 1-10, any error-correction level),
structured after Project Nayuki's reference implementation (MIT).
"""

import hashlib
import hmac
import re
import secrets
import struct
import zlib
from urllib.parse import parse_qs, urlparse

from . import config

# ---------------------------------------------------------------------------
# Encoder
# ---------------------------------------------------------------------------

ECL_FORMAT_BITS = {"L": 1, "M": 0, "Q": 3, "H": 2}
# Index = version (0 unused). Values from the QR specification tables.
ECC_CODEWORDS_PER_BLOCK = {
    "L": [None, 7, 10, 15, 20, 26, 18, 20, 24, 30, 18],
    "M": [None, 10, 16, 26, 18, 24, 16, 18, 22, 22, 26],
    "Q": [None, 13, 22, 18, 26, 18, 24, 18, 22, 20, 24],
    "H": [None, 17, 28, 22, 16, 22, 28, 26, 26, 24, 28],
}
NUM_ECC_BLOCKS = {
    "L": [None, 1, 1, 1, 1, 1, 2, 2, 2, 2, 4],
    "M": [None, 1, 1, 1, 2, 2, 4, 4, 4, 5, 5],
    "Q": [None, 1, 1, 2, 2, 4, 4, 6, 6, 8, 8],
    "H": [None, 1, 1, 2, 4, 4, 4, 5, 6, 8, 8],
}
MAX_VERSION = 10


class QRError(ValueError):
    pass


def _raw_data_modules(ver):
    result = (16 * ver + 128) * ver + 64
    if ver >= 2:
        n = ver // 7 + 2
        result -= (25 * n - 10) * n - 55
        if ver >= 7:
            result -= 36
    return result


def _num_data_codewords(ver, ecl):
    return _raw_data_modules(ver) // 8 - ECC_CODEWORDS_PER_BLOCK[ecl][ver] * NUM_ECC_BLOCKS[ecl][ver]


def alignment_positions(ver):
    if ver == 1:
        return []
    n = ver // 7 + 2
    size = ver * 4 + 17
    step = (ver * 8 + n * 3 + 5) // (n * 4 - 4) * 2
    result = [0] * n
    pos = size - 7
    for i in range(n - 1, 0, -1):
        result[i] = pos
        pos -= step
    result[0] = 6
    return result


# GF(256) with polynomial x^8 + x^4 + x^3 + x^2 + 1
_EXP = [0] * 512
_LOG = [0] * 256
_x = 1
for _i in range(255):
    _EXP[_i] = _x
    _LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
for _i in range(255, 512):
    _EXP[_i] = _EXP[_i - 255]


def _gf_mul(a, b):
    return 0 if a == 0 or b == 0 else _EXP[_LOG[a] + _LOG[b]]


def _rs_divisor(degree):
    result = [0] * (degree - 1) + [1]
    root = 1
    for _ in range(degree):
        for j in range(degree):
            result[j] = _gf_mul(result[j], root)
            if j + 1 < degree:
                result[j] ^= result[j + 1]
        root = _gf_mul(root, 0x02)
    return result


def rs_remainder(data, degree):
    divisor = _rs_divisor(degree)
    result = [0] * degree
    for b in data:
        factor = b ^ result.pop(0)
        result.append(0)
        for i, coef in enumerate(divisor):
            result[i] ^= _gf_mul(coef, factor)
    return result


def _data_codewords(data, ver, ecl):
    bits = []

    def put(val, n):
        bits.extend((val >> i) & 1 for i in range(n - 1, -1, -1))

    put(0b0100, 4)
    put(len(data), 8 if ver <= 9 else 16)
    for b in data:
        put(b, 8)
    capacity = _num_data_codewords(ver, ecl) * 8
    put(0, min(4, capacity - len(bits)))
    put(0, (-len(bits)) % 8)
    out = [int("".join(map(str, bits[i:i + 8])), 2) for i in range(0, len(bits), 8)]
    pad = 0xEC
    while len(out) < capacity // 8:
        out.append(pad)
        pad ^= 0xEC ^ 0x11
    return out


def _interleave(data, ver, ecl):
    nblocks = NUM_ECC_BLOCKS[ecl][ver]
    ecc_len = ECC_CODEWORDS_PER_BLOCK[ecl][ver]
    raw = _raw_data_modules(ver) // 8
    nshort = nblocks - raw % nblocks
    short_len = raw // nblocks
    blocks, k = [], 0
    for i in range(nblocks):
        n = short_len - ecc_len + (0 if i < nshort else 1)
        dat = data[k:k + n]
        k += n
        blocks.append((dat, rs_remainder(dat, ecc_len)))
    out = []
    for i in range(short_len - ecc_len + 1):
        for dat, _ in blocks:
            if i < len(dat):
                out.append(dat[i])
    for i in range(ecc_len):
        for _, ecc in blocks:
            out.append(ecc[i])
    return out


def _format_bits(ecl, mask):
    data = ECL_FORMAT_BITS[ecl] << 3 | mask
    rem = data
    for _ in range(10):
        rem = (rem << 1) ^ ((rem >> 9) * 0x537)
    return (data << 10 | rem) ^ 0x5412


def _version_bits(ver):
    rem = ver
    for _ in range(12):
        rem = (rem << 1) ^ ((rem >> 11) * 0x1F25)
    return ver << 12 | rem


MASKS = [
    lambda x, y: (x + y) % 2 == 0,
    lambda x, y: y % 2 == 0,
    lambda x, y: x % 3 == 0,
    lambda x, y: (x + y) % 3 == 0,
    lambda x, y: (x // 3 + y // 2) % 2 == 0,
    lambda x, y: x * y % 2 + x * y % 3 == 0,
    lambda x, y: (x * y % 2 + x * y % 3) % 2 == 0,
    lambda x, y: ((x + y) % 2 + x * y % 3) % 2 == 0,
]


class _Grid:
    def __init__(self, ver):
        self.ver = ver
        self.size = ver * 4 + 17
        self.mod = [[False] * self.size for _ in range(self.size)]
        self.fn = [[False] * self.size for _ in range(self.size)]

    def setf(self, x, y, dark):
        self.mod[y][x] = bool(dark)
        self.fn[y][x] = True

    def draw_function_patterns(self):
        s = self.size
        for i in range(s):
            self.setf(6, i, i % 2 == 0)
            self.setf(i, 6, i % 2 == 0)
        for cx, cy in ((3, 3), (s - 4, 3), (3, s - 4)):
            for dy in range(-4, 5):
                for dx in range(-4, 5):
                    x, y = cx + dx, cy + dy
                    if 0 <= x < s and 0 <= y < s:
                        d = max(abs(dx), abs(dy))
                        self.setf(x, y, d not in (2, 4))
        pos = alignment_positions(self.ver)
        n = len(pos)
        for i in range(n):
            for j in range(n):
                if (i, j) in ((0, 0), (0, n - 1), (n - 1, 0)):
                    continue
                for dy in range(-2, 3):
                    for dx in range(-2, 3):
                        self.setf(pos[i] + dx, pos[j] + dy, max(abs(dx), abs(dy)) != 1)
        self.draw_format(0, "M")  # reserve; real bits drawn later
        if self.ver >= 7:
            bits = _version_bits(self.ver)
            for i in range(18):
                bit = (bits >> i) & 1
                a, b = s - 11 + i % 3, i // 3
                self.setf(a, b, bit)
                self.setf(b, a, bit)

    def draw_format(self, mask, ecl):
        bits = _format_bits(ecl, mask)
        s = self.size
        g = lambda i: (bits >> i) & 1  # noqa: E731
        for i in range(6):
            self.setf(8, i, g(i))
        self.setf(8, 7, g(6))
        self.setf(8, 8, g(7))
        self.setf(7, 8, g(8))
        for i in range(9, 15):
            self.setf(14 - i, 8, g(i))
        for i in range(8):
            self.setf(s - 1 - i, 8, g(i))
        for i in range(8, 15):
            self.setf(8, s - 15 + i, g(i))
        self.setf(8, s - 8, True)

    def draw_codewords(self, data):
        s, i, right = self.size, 0, self.size - 1
        total = len(data) * 8
        while right >= 1:
            if right == 6:
                right = 5
            for vert in range(s):
                for j in range(2):
                    x = right - j
                    upward = ((right + 1) & 2) == 0
                    y = s - 1 - vert if upward else vert
                    if not self.fn[y][x] and i < total:
                        self.mod[y][x] = bool((data[i >> 3] >> (7 - (i & 7))) & 1)
                        i += 1
            right -= 2

    def apply_mask(self, mask):
        f = MASKS[mask]
        for y in range(self.size):
            for x in range(self.size):
                if not self.fn[y][x] and f(x, y):
                    self.mod[y][x] = not self.mod[y][x]

    def penalty(self):
        m, s, score = self.mod, self.size, 0
        lines = [row for row in m] + [[m[y][x] for y in range(s)] for x in range(s)]
        finder = ([True, False, True, True, True, False, True, False, False, False, False],
                  [False, False, False, False, True, False, True, True, True, False, True])
        for line in lines:
            run = 1
            for i in range(1, s + 1):
                if i < s and line[i] == line[i - 1]:
                    run += 1
                else:
                    if run >= 5:
                        score += 3 + run - 5
                    run = 1
            for i in range(s - 10):
                if line[i:i + 11] in finder:
                    score += 40
        for y in range(s - 1):
            for x in range(s - 1):
                c = m[y][x]
                if c == m[y][x + 1] == m[y + 1][x] == m[y + 1][x + 1]:
                    score += 3
        dark = sum(map(sum, m))
        total = s * s
        k = (abs(dark * 20 - total * 10) + total - 1) // total - 1
        return score + max(0, k) * 10


def encode(text, ecl="M"):
    """Return the QR matrix (list of rows of booleans, True = dark) for `text`."""
    data = text.encode("utf-8") if isinstance(text, str) else bytes(text)
    for ver in range(1, MAX_VERSION + 1):
        cap = _num_data_codewords(ver, ecl) * 8
        if 4 + (8 if ver <= 9 else 16) + len(data) * 8 <= cap:
            break
    else:
        raise QRError("Text too long for a version 1-10 QR code")
    codewords = _interleave(_data_codewords(data, ver, ecl), ver, ecl)
    best = None
    for mask in range(8):
        g = _Grid(ver)
        g.draw_function_patterns()
        g.draw_codewords(codewords)
        g.apply_mask(mask)
        g.draw_format(mask, ecl)
        p = g.penalty()
        if best is None or p < best[0]:
            best = (p, g)
    return best[1].mod


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------

def to_svg(matrix, border=4, title=None, caption=None):
    n = len(matrix)
    size = n + border * 2
    extra = 6 if caption else 0
    path = []
    for y, row in enumerate(matrix):
        x = 0
        while x < n:
            if row[x]:
                start = x
                while x < n and row[x]:
                    x += 1
                path.append(f"M{start + border},{y + border}h{x - start}v1h{start - x}z")
            else:
                x += 1
    esc = lambda t: str(t).replace("&", "&amp;").replace("<", "&lt;")  # noqa: E731
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {size} {size + extra}" '
            f'shape-rendering="crispEdges" role="img" aria-label="{esc(title or "QR code")}">'
            + (f"<title>{esc(title)}</title>" if title else "")
            + f'<rect width="{size}" height="{size + extra}" fill="#fff"/>'
            + f'<path d="{"".join(path)}" fill="#172B49"/>'
            + (f'<text x="{size / 2}" y="{size + 3.6}" text-anchor="middle" font-family="sans-serif" '
               f'font-size="3.2" font-weight="700" fill="#172B49">{esc(caption)}</text>' if caption else "")
            + "</svg>")


def to_png(matrix, scale=10, border=4):
    n = len(matrix)
    size = (n + border * 2) * scale
    rows = []
    for y in range(size):
        my = y // scale - border
        row = bytearray([0])  # filter type 0
        for x in range(size):
            mx = x // scale - border
            dark = 0 <= mx < n and 0 <= my < n and matrix[my][mx]
            row.append(0 if dark else 255)
        rows.append(bytes(row))

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"".join(rows), 9))
            + chunk(b"IEND", b""))


# ---------------------------------------------------------------------------
# Signed machine payloads
# ---------------------------------------------------------------------------

MACHINE_RE = re.compile(r"^L(\d+)-M(\d+)$")


def secret(conn):
    """QR_SECRET env var if set (keeps printed codes valid across database resets), else one stored in the DB."""
    if config.QR_SECRET:
        return config.QR_SECRET
    row = conn.execute("SELECT value FROM settings WHERE key = 'qr_secret'").fetchone()
    if row:
        return row[0]
    value = secrets.token_hex(16)
    conn.execute("INSERT OR IGNORE INTO settings (key, value) VALUES ('qr_secret', ?)", (value,))
    conn.commit()
    return conn.execute("SELECT value FROM settings WHERE key = 'qr_secret'").fetchone()[0]


def signature(key, machine_id):
    return hmac.new(key.encode(), f"labslot-machine:{machine_id}".encode(), hashlib.sha256).hexdigest()[:12]


def machine_payload(conn, base_url, machine_id):
    return f"{base_url.rstrip('/')}/checkin?m={machine_id}&k={signature(secret(conn), machine_id)}"


def parse_payload(conn, text):
    """Machine id from a scanned QR text, or QRError with a message for the student."""
    text = (text or "").strip()
    if not text:
        raise QRError("The QR code was empty. Scan the sticker on the machine again.")
    if len(text) > 300:
        raise QRError("That isn't a LabSlot machine QR code.")
    url = urlparse(text)
    q = parse_qs(url.query)
    if not url.path.rstrip("/").endswith("/checkin") or "m" not in q:
        raise QRError("That isn't a LabSlot machine QR code. Scan the sticker on the machine.")
    machine_id = q["m"][0].strip().upper()
    key = q.get("k", [""])[0].strip().lower()
    if not MACHINE_RE.match(machine_id):
        raise QRError("This QR code is damaged or malformed. Ask a lab assistant for a new sticker.")
    if not hmac.compare_digest(key, signature(secret(conn), machine_id)):
        raise QRError("This QR code isn't valid for LabSlot (it may be a copy or out of date). "
                      "Ask a lab assistant to check the sticker.")
    if not conn.execute("SELECT 1 FROM machines WHERE id = ?", (machine_id,)).fetchone():
        raise QRError(f"Machine {machine_id} isn't in any lab. Ask a lab assistant.")
    return machine_id
