/* LabSlot QR reader: finds and decodes QR codes (versions 1-10, any EC level) in camera frames
   and photos. No dependencies. Uses the browser's BarcodeDetector first when it exists.

   LabQR.decode(imageData)          -> text or null   (sync, pure JS)
   LabQR.decodeAsync(source)        -> Promise<text|null>  (BarcodeDetector, then pure JS)
   LabQR.decodeFile(file)           -> Promise<text|null>
   Works in browsers and in Node (decode only), so it can be unit-tested. */
(function (root) {
  "use strict";

  // ---------------- GF(256) & Reed-Solomon ----------------
  const EXP = new Uint8Array(512), LOG = new Uint8Array(256);
  for (let i = 0, x = 1; i < 255; i++) { EXP[i] = x; LOG[x] = i; x <<= 1; if (x & 0x100) x ^= 0x11d; }
  for (let i = 255; i < 512; i++) EXP[i] = EXP[i - 255];
  const mul = (a, b) => (a && b ? EXP[LOG[a] + LOG[b]] : 0);
  const div = (a, b) => (a ? EXP[(LOG[a] + 255 - LOG[b]) % 255] : 0);
  const polyEval = (p, x) => { let y = 0; for (const c of p) y = mul(y, x) ^ c; return y; }; // p high->low

  // Corrects `block` (data+ecc, high-order first) in place. Returns false if uncorrectable.
  function rsCorrect(block, nsym) {
    const n = block.length, synd = new Array(nsym);
    let bad = false;
    for (let i = 0; i < nsym; i++) { synd[i] = polyEval(block, EXP[i]); if (synd[i]) bad = true; }
    if (!bad) return true;
    // Berlekamp-Massey -> error locator (low->high)
    let C = [1], B = [1], L = 0, m = 1, b = 1;
    for (let i = 0; i < nsym; i++) {
      let d = synd[i];
      for (let j = 1; j <= L; j++) d ^= mul(C[j] || 0, synd[i - j]);
      if (d === 0) { m++; continue; }
      const T = C.slice(), coef = div(d, b);
      while (C.length < B.length + m) C.push(0);
      for (let j = 0; j < B.length; j++) C[j + m] ^= mul(coef, B[j]);
      if (2 * L <= i) { L = i + 1 - L; B = T; b = d; m = 1; } else m++;
    }
    if (2 * L > nsym) return false;
    // Chien search: positions where locator(X^-1) == 0
    const pos = [];
    for (let i = 0; i < n; i++) {
      const xinv = EXP[(255 - i) % 255];
      let v = 0;
      for (let j = C.length - 1; j >= 0; j--) v = mul(v, xinv) ^ C[j];
      if (v === 0) pos.push(i); // i = power from the end
    }
    if (pos.length !== L) return false;
    // Forney: omega = synd(x) * C(x) mod x^nsym
    const omega = new Array(nsym).fill(0);
    for (let i = 0; i < nsym; i++) for (let j = 0; j < C.length && i + j < nsym; j++) omega[i + j] ^= mul(synd[i], C[j]);
    for (const p of pos) {
      const X = EXP[p], xinv = EXP[(255 - p) % 255];
      let num = 0, den = 0;
      for (let i = omega.length - 1; i >= 0; i--) num = mul(num, xinv) ^ omega[i];
      for (let j = 1; j < C.length; j += 2) den ^= mul(C[j], EXP[(LOG[xinv] * (j - 1)) % 255]);
      if (!den) return false;
      block[n - 1 - p] ^= mul(X, div(num, den));
    }
    for (let i = 0; i < nsym; i++) if (polyEval(block, EXP[i])) return false;
    return true;
  }

  // ---------------- Version tables (same as labbook/qr.py) ----------------
  const ECC = { L: [0, 7, 10, 15, 20, 26, 18, 20, 24, 30, 18], M: [0, 10, 16, 26, 18, 24, 16, 18, 22, 22, 26],
    Q: [0, 13, 22, 18, 26, 18, 24, 18, 22, 20, 24], H: [0, 17, 28, 22, 16, 22, 28, 26, 26, 24, 28] };
  const BLOCKS = { L: [0, 1, 1, 1, 1, 1, 2, 2, 2, 2, 4], M: [0, 1, 1, 1, 2, 2, 4, 4, 4, 5, 5],
    Q: [0, 1, 1, 2, 2, 4, 4, 6, 6, 8, 8], H: [0, 1, 1, 2, 4, 4, 4, 5, 6, 8, 8] };
  const ECL_OF_BITS = ["M", "L", "H", "Q"];
  const rawModules = (v) => { let r = (16 * v + 128) * v + 64; if (v >= 2) { const n = (v / 7 | 0) + 2; r -= (25 * n - 10) * n - 55; if (v >= 7) r -= 36; } return r; };
  function alignPos(v) {
    if (v === 1) return [];
    const n = (v / 7 | 0) + 2, size = v * 4 + 17, step = ((v * 8 + n * 3 + 5) / (n * 4 - 4) | 0) * 2, r = [6];
    for (let i = n - 1, p = size - 7; i > 0; i--, p -= step) r[i] = p;
    return r;
  }
  const FORMATS = [];
  for (let d = 0; d < 32; d++) { let r = d; for (let i = 0; i < 10; i++) r = (r << 1) ^ ((r >> 9) * 0x537); FORMATS.push([((d << 10) | r) ^ 0x5412, d]); }
  const popcount = (x) => { let c = 0; while (x) { c += x & 1; x >>= 1; } return c; };
  const MASKS = [(x, y) => (x + y) % 2 === 0, (x, y) => y % 2 === 0, (x) => x % 3 === 0, (x, y) => (x + y) % 3 === 0,
    (x, y) => ((x / 3 | 0) + (y / 2 | 0)) % 2 === 0, (x, y) => (x * y) % 2 + (x * y) % 3 === 0,
    (x, y) => ((x * y) % 2 + (x * y) % 3) % 2 === 0, (x, y) => ((x + y) % 2 + (x * y) % 3) % 2 === 0];

  function functionMask(v) {
    const s = v * 4 + 17, f = Array.from({ length: s }, () => new Uint8Array(s));
    const mark = (x, y) => { if (x >= 0 && y >= 0 && x < s && y < s) f[y][x] = 1; };
    for (let i = 0; i < s; i++) { mark(6, i); mark(i, 6); }
    for (const [cx, cy] of [[3, 3], [s - 4, 3], [3, s - 4]]) for (let dy = -4; dy <= 4; dy++) for (let dx = -4; dx <= 4; dx++) mark(cx + dx, cy + dy);
    const ap = alignPos(v), n = ap.length;
    for (let i = 0; i < n; i++) for (let j = 0; j < n; j++) {
      if ((i === 0 && j === 0) || (i === 0 && j === n - 1) || (i === n - 1 && j === 0)) continue;
      for (let dy = -2; dy <= 2; dy++) for (let dx = -2; dx <= 2; dx++) mark(ap[i] + dx, ap[j] + dy);
    }
    for (let i = 0; i < 9; i++) { mark(8, i); mark(i, 8); }
    for (let i = 0; i < 8; i++) { mark(s - 1 - i, 8); mark(8, s - 1 - i); }
    if (v >= 7) for (let i = 0; i < 18; i++) { const a = s - 11 + (i % 3), b = (i / 3) | 0; mark(a, b); mark(b, a); }
    return f;
  }

  // ---------------- Matrix -> text ----------------
  function readFormat(get, s) {
    let a = 0, b = 0;
    const A = [[8, 0], [8, 1], [8, 2], [8, 3], [8, 4], [8, 5], [8, 7], [8, 8], [7, 8], [5, 8], [4, 8], [3, 8], [2, 8], [1, 8], [0, 8]];
    A.forEach(([x, y], i) => { if (get(x, y)) a |= 1 << i; });
    for (let i = 0; i < 8; i++) if (get(s - 1 - i, 8)) b |= 1 << i;
    for (let i = 8; i < 15; i++) if (get(8, s - 15 + i)) b |= 1 << i;
    let best = null;
    for (const [code, d] of FORMATS) for (const bits of [a, b]) {
      const dist = popcount(code ^ bits);
      if (!best || dist < best.dist) best = { dist, d };
    }
    return best.dist <= 3 ? { ecl: ECL_OF_BITS[best.d >> 3], mask: best.d & 7 } : null;
  }

  function decodeMatrix(get, v) {
    const s = v * 4 + 17, fmt = readFormat(get, s);
    if (!fmt) return null;
    const fn = functionMask(v), mask = MASKS[fmt.mask], total = rawModules(v) >> 3, raw = new Uint8Array(total);
    let i = 0;
    for (let right = s - 1; right >= 1; right -= 2) {
      if (right === 6) right = 5;
      for (let vert = 0; vert < s; vert++) for (let j = 0; j < 2; j++) {
        const x = right - j, up = ((right + 1) & 2) === 0, y = up ? s - 1 - vert : vert;
        if (fn[y][x] || i >= total * 8) continue;
        if (get(x, y) !== mask(x, y)) raw[i >> 3] |= 0x80 >> (i & 7);
        i++;
      }
    }
    // De-interleave and correct
    const nb = BLOCKS[fmt.ecl][v], ecLen = ECC[fmt.ecl][v], nShort = nb - (total % nb), shortLen = (total / nb) | 0;
    const blocks = [];
    for (let b = 0; b < nb; b++) blocks.push(new Array(shortLen + (b < nShort ? 0 : 1)));
    let k = 0;
    for (let c = 0; c < shortLen - ecLen + 1; c++) for (let b = 0; b < nb; b++) if (c < blocks[b].length - ecLen) blocks[b][c] = raw[k++];
    for (let c = 0; c < ecLen; c++) for (let b = 0; b < nb; b++) blocks[b][blocks[b].length - ecLen + c] = raw[k++];
    const data = [];
    for (const blk of blocks) { if (!rsCorrect(blk, ecLen)) return null; data.push(...blk.slice(0, blk.length - ecLen)); }
    return parseSegments(data, v);
  }

  function parseSegments(bytes, v) {
    let pos = 0;
    const read = (n) => { let r = 0; for (let i = 0; i < n; i++, pos++) r = (r << 1) | ((bytes[pos >> 3] >> (7 - (pos & 7))) & 1); return r; };
    const left = () => bytes.length * 8 - pos;
    const out = [];
    const AN = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ $%*+-./:";
    while (left() >= 4) {
      const mode = read(4);
      if (mode === 0) break;
      if (mode === 4) { const n = read(v <= 9 ? 8 : 16); const b = []; for (let i = 0; i < n; i++) b.push(read(8)); out.push(utf8(b)); }
      else if (mode === 2) { let n = read(v <= 9 ? 9 : 11); let t = ""; while (n >= 2) { const x = read(11); t += AN[(x / 45) | 0] + AN[x % 45]; n -= 2; } if (n) t += AN[read(6)]; out.push(t); }
      else if (mode === 1) { let n = read(v <= 9 ? 10 : 12); let t = ""; while (n >= 3) { t += String(read(10)).padStart(3, "0"); n -= 3; } if (n === 2) t += String(read(7)).padStart(2, "0"); else if (n === 1) t += String(read(4)); out.push(t); }
      else if (mode === 7) { read(8); } // ECI: assume UTF-8
      else return null;
    }
    return out.join("");
  }
  function utf8(b) {
    try { return typeof TextDecoder !== "undefined" ? new TextDecoder("utf-8", { fatal: false }).decode(new Uint8Array(b)) : Buffer.from(b).toString("utf8"); }
    catch { return String.fromCharCode(...b); }
  }

  // ---------------- Image -> binary ----------------
  function toGray(img) {
    const { width: w, height: h, data } = img, g = new Uint8Array(w * h);
    for (let i = 0, j = 0; i < g.length; i++, j += 4) g[i] = (data[j] * 77 + data[j + 1] * 150 + data[j + 2] * 29) >> 8;
    return g;
  }
  // Local-mean threshold using an integral image. dark = 1.
  function binarize(g, w, h, frac) {
    const I = new Uint32Array((w + 1) * (h + 1));
    for (let y = 0; y < h; y++) { let row = 0; for (let x = 0; x < w; x++) { row += g[y * w + x]; I[(y + 1) * (w + 1) + x + 1] = I[y * (w + 1) + x + 1] + row; } }
    const r = Math.max(8, Math.round(Math.max(w, h) * frac)), out = new Uint8Array(w * h);
    let minG = 255, maxG = 0;
    for (const v of g) { if (v < minG) minG = v; if (v > maxG) maxG = v; }
    const flat = Math.max(8, (maxG - minG) * 0.08);
    for (let y = 0; y < h; y++) {
      const y0 = Math.max(0, y - r), y1 = Math.min(h, y + r + 1);
      for (let x = 0; x < w; x++) {
        const x0 = Math.max(0, x - r), x1 = Math.min(w, x + r + 1);
        const sum = I[y1 * (w + 1) + x1] - I[y0 * (w + 1) + x1] - I[y1 * (w + 1) + x0] + I[y0 * (w + 1) + x0];
        const mean = sum / ((x1 - x0) * (y1 - y0)), v = g[y * w + x];
        out[y * w + x] = v < mean - flat * 0.25 || (mean - minG < flat && v < (minG + maxG) / 2) ? 1 : 0;
      }
    }
    return out;
  }
  function otsu(g) {
    const hist = new Uint32Array(256); for (const v of g) hist[v]++;
    let sum = 0; for (let i = 0; i < 256; i++) sum += i * hist[i];
    let sB = 0, wB = 0, best = 0, t = 128;
    for (let i = 0; i < 256; i++) {
      wB += hist[i]; if (!wB) continue; const wF = g.length - wB; if (!wF) break;
      sB += i * hist[i]; const mB = sB / wB, mF = (sum - sB) / wF, between = wB * wF * (mB - mF) ** 2;
      if (between > best) { best = between; t = i; }
    }
    const out = new Uint8Array(g.length); for (let i = 0; i < g.length; i++) out[i] = g[i] <= t ? 1 : 0;
    return out;
  }

  // ---------------- Finder patterns ----------------
  function ratioOK(c, tol = 0.6) {
    const total = c[0] + c[1] + c[2] + c[3] + c[4];
    if (total < 7) return false;
    const m = total / 7, d = m * tol;
    return Math.abs(m - c[0]) < d && Math.abs(m - c[1]) < d && Math.abs(3 * m - c[2]) < 3 * d && Math.abs(m - c[3]) < d && Math.abs(m - c[4]) < d;
  }
  // Count the 1:1:3:1:1 pattern through (cx, cy) along direction (dx, dy). Returns {center offset, size} or null.
  function crossCheck(B, w, h, cx, cy, dx, dy, maxCount) {
    const at = (x, y) => (x >= 0 && y >= 0 && x < w && y < h ? B[y * w + x] : -1);
    const c = [0, 0, 0, 0, 0];
    let x = cx, y = cy;
    while (at(x, y) === 1) { c[2]++; x -= dx; y -= dy; }
    if (at(x, y) < 0) return null;
    while (at(x, y) === 0 && c[1] <= maxCount) { c[1]++; x -= dx; y -= dy; }
    if (at(x, y) < 0 || c[1] > maxCount) return null;
    while (at(x, y) === 1 && c[0] <= maxCount) { c[0]++; x -= dx; y -= dy; }
    if (c[0] > maxCount) return null;
    x = cx + dx; y = cy + dy;
    while (at(x, y) === 1) { c[2]++; x += dx; y += dy; }
    if (at(x, y) < 0) return null;
    while (at(x, y) === 0 && c[3] <= maxCount) { c[3]++; x += dx; y += dy; }
    if (at(x, y) < 0 || c[3] > maxCount) return null;
    while (at(x, y) === 1 && c[4] <= maxCount) { c[4]++; x += dx; y += dy; }
    if (c[4] > maxCount || !ratioOK(c, 0.7)) return null;
    // distance from (cx,cy) to the centre of the middle run, along the direction
    const end = (dx ? x - cx : y - cy) * (dx || dy);
    return { offset: end - c[4] - c[3] - c[2] / 2, size: c.reduce((a, b) => a + b, 0) };
  }

  function findFinders(B, w, h) {
    const found = [];
    const step = Math.max(1, Math.floor(h / 300));
    for (let y = 0; y < h; y += step) {
      const c = [0, 0, 0, 0, 0];
      let state = 0;
      for (let x = 0; x <= w; x++) {
        const dark = x < w && B[y * w + x] === 1;
        if (dark) {
          if (state & 1) state++;
          c[state]++;
        } else if (!(state & 1)) {
          if (state === 4) {
            if (ratioOK(c)) {
              const total = c.reduce((a, b) => a + b, 0);
              let cx = Math.round(x - c[4] - c[3] - c[2] / 2);
              const v = crossCheck(B, w, h, cx, y, 0, 1, c[2] * 2);
              if (v) {
                const cy = Math.round(y + v.offset);
                const hz = crossCheck(B, w, h, cx, cy, 1, 0, c[2] * 2);
                if (hz) {
                  cx = Math.round(cx + hz.offset);
                  // a real finder also reads 1:1:3:1:1 diagonally; data patterns rarely do
                  const dg = crossCheck(B, w, h, cx, cy, 1, 1, c[2] * 3) || crossCheck(B, w, h, cx, cy, 1, -1, c[2] * 3);
                  if (dg) addCandidate(found, cx, cy, (total + v.size + hz.size) / 3 / 7);
                }
              }
            }
            c[0] = c[2]; c[1] = c[3]; c[2] = c[4]; c[3] = 1; c[4] = 0; state = 3;
          } else { state++; c[state]++; }
        } else c[state]++;
      }
    }
    return found;
  }
  function addCandidate(list, x, y, ms) {
    for (const f of list) {
      if (Math.abs(f.x - x) <= ms * 2 && Math.abs(f.y - y) <= ms * 2 && Math.abs(f.ms - ms) <= Math.max(1, f.ms * 0.6)) {
        const n = f.n + 1;
        f.x = (f.x * f.n + x) / n; f.y = (f.y * f.n + y) / n; f.ms = (f.ms * f.n + ms) / n; f.n = n;
        return;
      }
    }
    list.push({ x, y, ms, n: 1 });
  }

  // Order three finder centres as [topLeft, topRight, bottomLeft]
  function orderTriple(a, b, c) {
    const d = (p, q) => Math.hypot(p.x - q.x, p.y - q.y);
    const ab = d(a, b), bc = d(b, c), ac = d(a, c);
    let tl, p, q;
    if (bc >= ab && bc >= ac) [tl, p, q] = [a, b, c];
    else if (ac >= ab && ac >= bc) [tl, p, q] = [b, a, c];
    else [tl, p, q] = [c, a, b];
    const cross = (p.x - tl.x) * (q.y - tl.y) - (p.y - tl.y) * (q.x - tl.x);
    return cross > 0 ? [tl, p, q] : [tl, q, p];
  }

  // ---------------- Perspective ----------------
  function squareToQuad(x0, y0, x1, y1, x2, y2, x3, y3) {
    const dx3 = x0 - x1 + x2 - x3, dy3 = y0 - y1 + y2 - y3;
    if (Math.abs(dx3) < 1e-9 && Math.abs(dy3) < 1e-9) return [x1 - x0, x2 - x1, x0, y1 - y0, y2 - y1, y0, 0, 0, 1];
    const dx1 = x1 - x2, dx2 = x3 - x2, dy1 = y1 - y2, dy2 = y3 - y2, den = dx1 * dy2 - dx2 * dy1;
    const a13 = (dx3 * dy2 - dx2 * dy3) / den, a23 = (dx1 * dy3 - dx3 * dy1) / den;
    return [x1 - x0 + a13 * x1, x3 - x0 + a23 * x3, x0, y1 - y0 + a13 * y1, y3 - y0 + a23 * y3, y0, a13, a23, 1];
  }
  function invert(m) {
    const [a, b, c, d, e, f, g, h, i] = m;
    return [e * i - f * h, c * h - b * i, b * f - c * e, f * g - d * i, a * i - c * g, c * d - a * f, d * h - e * g, b * g - a * h, a * e - b * d];
  }
  const times = (A, B) => [0, 1, 2].flatMap((r) => [0, 1, 2].map((col) => A[r * 3] * B[col] + A[r * 3 + 1] * B[3 + col] + A[r * 3 + 2] * B[6 + col]));
  // matrix mapping module coords -> image coords, from 4 correspondences
  function quadToQuad(src, dst) {
    // transforms are column-vector form: [x',y',w'] = M [x,y,1] with M stored row-major
    const toM = (q) => { const t = squareToQuad(...q); return [t[0], t[1], t[2], t[3], t[4], t[5], t[6], t[7], t[8]]; };
    return times(toM(dst), invert(toM(src)));
  }
  const apply = (M, x, y) => { const w = M[6] * x + M[7] * y + M[8]; return [(M[0] * x + M[1] * y + M[2]) / w, (M[3] * x + M[4] * y + M[5]) / w]; };

  // Places that look like the alignment pattern near (ex, ey), most convincing first. Data modules can
  // imitate it, so the caller tries several; error correction rejects the wrong ones.
  function findAlignments(B, w, h, ex, ey, ms, radius) {
    const r = Math.max(4, Math.round(ms * radius)), at = (x, y) => (x >= 0 && y >= 0 && x < w && y < h ? B[y * w + x] : 0);
    const spots = [];
    for (let y = Math.round(ey - r); y <= ey + r; y++) for (let x = Math.round(ex - r); x <= ex + r; x++) {
      if (!at(x, y)) continue;
      // dark centre, light ring at ~1 module, dark ring at ~2 modules
      let score = 0;
      for (const [dx, dy] of [[1, 0], [-1, 0], [0, 1], [0, -1], [0.8, 0.8], [-0.8, 0.8], [0.8, -0.8], [-0.8, -0.8]]) {
        if (!at(Math.round(x + dx * ms), Math.round(y + dy * ms))) score++;
        if (at(Math.round(x + dx * ms * 2), Math.round(y + dy * ms * 2))) score++;
      }
      if (score < 13) continue;
      const s = spots.find((q) => Math.hypot(q.x / q.n - x, q.y / q.n - y) < ms * 1.2);
      if (s) { s.x += x; s.y += y; s.n++; s.best = Math.max(s.best, score); } else spots.push({ x, y, n: 1, best: score });
    }
    return spots.map((q) => ({ x: q.x / q.n, y: q.y / q.n, rank: q.best + 2 * Math.min(1, q.n / (ms * ms * 0.5)) - Math.hypot(q.x / q.n - ex, q.y / q.n - ey) / (ms * 4) }))
      .sort((a, b) => b.rank - a.rank).slice(0, 6);
  }

  function sampleAndDecode(B, w, h, tl, tr, bl, dim) {
    const v = (dim - 17) / 4;
    if (v < 1 || v > 10 || v % 1) return null;
    const ms = (tl.ms + tr.ms + bl.ms) / 3;
    // affine estimate of bottom-right
    let brImg = [tr.x - tl.x + bl.x, tr.y - tl.y + bl.y], brMod = dim - 3.5;
    if (v >= 2) {
      const k = (dim - 6.5 - 3.5) / (dim - 7);
      const ex = tl.x + (tr.x - tl.x) * k + (bl.x - tl.x) * k, ey = tl.y + (tr.y - tl.y) * k + (bl.y - tl.y) * k;
      brImg = [ex, ey]; brMod = dim - 6.5;
      // A tilted code has bigger modules on its near side, so look for a slightly larger and smaller pattern too
      for (const scale of [1, 1.2, 0.85]) for (const al of Date.now() > deadline ? [] : findAlignments(B, w, h, ex, ey, ms * scale, 7)) {
        if (Date.now() > deadline) return null;
        const r = sampleAt(B, w, h, tl, tr, bl, dim, v, [al.x, al.y], brMod);
        if (r) return r;
      }
    }
    return sampleAt(B, w, h, tl, tr, bl, dim, v, brImg, brMod);
  }

  function sampleAt(B, w, h, tl, tr, bl, dim, v, brImg, brMod) {
    const M = quadToQuad([3.5, 3.5, dim - 3.5, 3.5, brMod, brMod, 3.5, dim - 3.5],
      [tl.x, tl.y, tr.x, tr.y, brImg[0], brImg[1], bl.x, bl.y]);
    const grid = Array.from({ length: dim }, () => new Uint8Array(dim));
    for (let y = 0; y < dim; y++) for (let x = 0; x < dim; x++) {
      let dark = 0, n = 0;
      for (const [ox, oy] of [[0.5, 0.5], [0.35, 0.35], [0.65, 0.35], [0.35, 0.65], [0.65, 0.65]]) {
        const [ix, iy] = apply(M, x + ox, y + oy), px = Math.round(ix), py = Math.round(iy);
        if (px < 0 || py < 0 || px >= w || py >= h) continue;
        dark += B[py * w + px]; n++;
      }
      if (!n) return null;
      grid[y][x] = dark * 2 > n ? 1 : 0;
    }
    return decodeMatrix((x, y) => grid[y][x] === 1, v) || decodeMatrix((x, y) => grid[x][y] === 1, v); // also mirrored
  }

  function decodeBinary(B, w, h) {
    const cands = findFinders(B, w, h).sort((a, b) => b.n - a.n).slice(0, 10);
    if (cands.length < 3) return null;
    const tried = [];
    for (let i = 0; i < cands.length; i++) for (let j = i + 1; j < cands.length; j++) for (let k = j + 1; k < cands.length; k++) {
      const [a, b, c] = [cands[i], cands[j], cands[k]];
      const mss = [a.ms, b.ms, c.ms], lo = Math.min(...mss), hi = Math.max(...mss);
      if (hi > lo * 1.8) continue;
      const [tl, tr, bl] = orderTriple(a, b, c);
      const d1 = Math.hypot(tr.x - tl.x, tr.y - tl.y), d2 = Math.hypot(bl.x - tl.x, bl.y - tl.y);
      if (Math.max(d1, d2) > Math.min(d1, d2) * 1.6) continue;
      tried.push({ tl, tr, bl, d1, d2, score: a.n + b.n + c.n });
    }
    tried.sort((x, y) => y.score - x.score);
    for (const { tl, tr, bl, d1, d2 } of tried.slice(0, 14)) {
      const ms = (tl.ms + tr.ms + bl.ms) / 3;
      let dim = Math.round((d1 + d2) / 2 / ms) + 7;
      const r = dim % 4; dim += r === 0 ? 1 : r === 2 ? -1 : r === 3 ? -2 : 0;
      for (const dd of [0, 4, -4, 8]) {
        if (Date.now() > deadline) return null;
        const out = sampleAndDecode(B, w, h, tl, tr, bl, dim + dd);
        if (out) return out;
      }
    }
    return null;
  }

  // Time limit for one image, checked between attempts so a cluttered picture can't freeze the page
  let deadline = Infinity;
  function decode(img, budgetMs = 4000) {
    deadline = Date.now() + budgetMs;
    // keep work bounded: downscale large frames
    let { width: w, height: h } = img, g = toGray(img);
    const maxSide = 900;
    if (Math.max(w, h) > maxSide) {
      const s = maxSide / Math.max(w, h), nw = Math.round(w * s), nh = Math.round(h * s), ng = new Uint8Array(nw * nh);
      for (let y = 0; y < nh; y++) for (let x = 0; x < nw; x++) ng[y * nw + x] = g[Math.min(h - 1, Math.round(y / s)) * w + Math.min(w - 1, Math.round(x / s))];
      g = ng; w = nw; h = nh;
    }
    for (const make of [() => binarize(g, w, h, 1 / 12), () => otsu(g), () => binarize(g, w, h, 1 / 5)]) {
      if (Date.now() > deadline) return null;
      const B = make();
      const r = decodeBinary(B, w, h);
      if (r) return r;
      const inv = B.map((v) => 1 - v); // light-on-dark codes
      const r2 = decodeBinary(inv, w, h);
      if (r2) return r2;
    }
    return null;
  }

  // ---------------- Browser helpers ----------------
  let detector = null;
  if (typeof window !== "undefined" && "BarcodeDetector" in window) {
    try { detector = new window.BarcodeDetector({ formats: ["qr_code"] }); } catch { detector = null; }
  }
  async function decodeAsync(source, imageData, budgetMs) {
    if (detector) {
      try { const r = await detector.detect(source); if (r && r.length) return r[0].rawValue; } catch { /* fall back */ }
    }
    return imageData ? decode(imageData, budgetMs) : null;
  }
  function frameData(source, maxSide = 900) {
    const sw = source.videoWidth || source.naturalWidth || source.width, sh = source.videoHeight || source.naturalHeight || source.height;
    if (!sw || !sh) return null;
    const s = Math.min(1, maxSide / Math.max(sw, sh)), c = document.createElement("canvas");
    c.width = Math.round(sw * s); c.height = Math.round(sh * s);
    const ctx = c.getContext("2d", { willReadFrequently: true });
    ctx.drawImage(source, 0, 0, c.width, c.height);
    return ctx.getImageData(0, 0, c.width, c.height);
  }
  async function decodeFile(file) {
    const url = URL.createObjectURL(file);
    try {
      const img = await new Promise((res, rej) => { const i = new Image(); i.onload = () => res(i); i.onerror = () => rej(new Error("not an image")); i.src = url; });
      for (const side of [1200, 700, 1800]) {
        const r = await decodeAsync(img, frameData(img, side));
        if (r) return r;
      }
      return null;
    } finally { URL.revokeObjectURL(url); }
  }

  const api = { decode, decodeAsync, decodeFile, frameData, native: !!detector, _rsCorrect: rsCorrect, _decodeMatrix: decodeMatrix };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.LabQR = api;
})(typeof window !== "undefined" ? window : globalThis);
