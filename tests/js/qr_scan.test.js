// Renders QR matrices as distorted "photos" and checks web/qr-scan.js reads them back.
// Usage: node tests/js/qr_scan.test.js fixtures.json   (fixtures: [{text, matrix}], made by tests/test_qr.py)
"use strict";
const fs = require("fs");
const path = require("path");
const LabQR = require(path.join(__dirname, "..", "..", "web", "qr-scan.js"));

let seed = 7;
const rnd = () => ((seed = (seed * 1103515245 + 12345) & 0x7fffffff) / 0x7fffffff);

// Solve for the homography mapping unit-square corners to quad (independent of the decoder's maths)
function homography(quad) {
  const src = [[0, 0], [1, 0], [1, 1], [0, 1]], A = [], b = [];
  src.forEach(([x, y], i) => {
    const [u, v] = quad[i];
    A.push([x, y, 1, 0, 0, 0, -u * x, -u * y]); b.push(u);
    A.push([0, 0, 0, x, y, 1, -v * x, -v * y]); b.push(v);
  });
  for (let c = 0; c < 8; c++) {           // Gaussian elimination
    let p = c; for (let r = c + 1; r < 8; r++) if (Math.abs(A[r][c]) > Math.abs(A[p][c])) p = r;
    [A[c], A[p]] = [A[p], A[c]]; [b[c], b[p]] = [b[p], b[c]];
    for (let r = 0; r < 8; r++) if (r !== c) { const f = A[r][c] / A[c][c]; for (let k = c; k < 8; k++) A[r][k] -= f * A[c][k]; b[r] -= f * b[c]; }
  }
  const h = b.map((v, i) => v / A[i][i]);
  const [a, bb, c, d, e, f, g, hh] = h;
  // inverse of [[a,bb,c],[d,e,f],[g,hh,1]]
  const m = [a, bb, c, d, e, f, g, hh, 1];
  const inv = [m[4] * m[8] - m[5] * m[7], m[2] * m[7] - m[1] * m[8], m[1] * m[5] - m[2] * m[4],
    m[5] * m[6] - m[3] * m[8], m[0] * m[8] - m[2] * m[6], m[2] * m[3] - m[0] * m[5],
    m[3] * m[7] - m[4] * m[6], m[1] * m[6] - m[0] * m[7], m[0] * m[4] - m[1] * m[3]];
  return (u, v) => { const w = inv[6] * u + inv[7] * v + inv[8]; return [(inv[0] * u + inv[1] * v + inv[2]) / w, (inv[3] * u + inv[4] * v + inv[5]) / w]; };
}

function render(matrix, { W = 480, H = 400, quad, noise = 0, blur = false, light = 0, contrast = 1, invert = false, damage = 0 }) {
  const n = matrix.length, border = 4, total = n + border * 2;
  const m = matrix.map((r) => r.slice());
  for (let i = 0; i < damage; i++) { const x = 9 + Math.floor(rnd() * (n - 18)), y = 9 + Math.floor(rnd() * (n - 18)); m[y][x] = !m[y][x]; }
  const toUnit = homography(quad);
  let g = new Float32Array(W * H);
  for (let y = 0; y < H; y++) for (let x = 0; x < W; x++) {
    const [ux, uy] = toUnit(x + 0.5, y + 0.5), mx = Math.floor(ux * total) - border, my = Math.floor(uy * total) - border;
    const inside = ux >= 0 && ux <= 1 && uy >= 0 && uy <= 1;
    let dark = inside && mx >= 0 && my >= 0 && mx < n && my < n && m[my][mx];
    if (invert && inside) dark = !dark;
    let v = inside ? (dark ? 30 : 235) : 170 + 40 * Math.sin(x / 37) * Math.cos(y / 23); // busy background
    v = 128 + (v - 128) * contrast + light * (x / W - 0.5) * 2 + (rnd() - 0.5) * 2 * noise;
    g[y * W + x] = v;
  }
  if (blur) {
    const o = new Float32Array(W * H);
    for (let y = 1; y < H - 1; y++) for (let x = 1; x < W - 1; x++) { let s = 0; for (let dy = -1; dy <= 1; dy++) for (let dx = -1; dx <= 1; dx++) s += g[(y + dy) * W + x + dx]; o[y * W + x] = s / 9; }
    g = o;
  }
  const data = new Uint8ClampedArray(W * H * 4);
  for (let i = 0; i < W * H; i++) { const v = Math.max(0, Math.min(255, g[i])); data[i * 4] = data[i * 4 + 1] = data[i * 4 + 2] = v; data[i * 4 + 3] = 255; }
  return { width: W, height: H, data };
}

const rot = (cx, cy, s, a, skew = 0) => [[-1, -1], [1, -1], [1, 1], [-1, 1]].map(([x, y]) => {
  const yy = y * s * (1 + skew * x), xx = x * s;
  return [cx + xx * Math.cos(a) - yy * Math.sin(a), cy + xx * Math.sin(a) + yy * Math.cos(a)];
});

const CASES = {
  "straight": { quad: rot(240, 200, 150, 0) },
  "rotated 17°": { quad: rot(240, 200, 140, 0.3) },
  "upside down": { quad: rot(240, 200, 140, Math.PI) },
  "rotated 90° + noise": { quad: rot(240, 200, 140, Math.PI / 2), noise: 45 },
  "perspective tilt": { quad: [[110, 60], [380, 95], [360, 330], [130, 360]] },
  "strong tilt": { quad: rot(240, 200, 150, 0.15, 0.18) },
  "small in frame": { quad: rot(300, 250, 70, 0.1), W: 640, H: 480 },
  "blur + low contrast": { quad: rot(240, 200, 150, -0.2), blur: true, contrast: 0.55 },
  "uneven lighting": { quad: rot(240, 200, 150, 0.05), light: 70, noise: 20 },
  "damaged modules": { quad: rot(240, 200, 150, 0.1), damage: 6 },
  "inverted colours": { quad: rot(240, 200, 150, 0), invert: true },
};

const fixtures = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));
const results = [];
for (const fx of fixtures) for (const [name, opts] of Object.entries(CASES)) {
  if (fx.only && !fx.only.includes(name)) continue;
  const t0 = Date.now();
  let got = null;
  try { got = LabQR.decode(render(fx.matrix, opts)); } catch (e) { got = "ERROR " + e.message; }
  results.push({ text: fx.text, case: name, ok: got === fx.text, got, ms: Date.now() - t0 });
}
// RS: correct injected byte errors directly
const rs = [32, 91, 11, 120, 209, 114, 220, 77, 67, 64, 236, 17, 236, 17, 236, 17, 196, 35, 39, 119, 235, 215, 231, 226, 93, 23];
const broken = rs.slice(); broken[2] ^= 0x55; broken[9] ^= 0x0f; broken[20] ^= 0xff; broken[25] ^= 1; broken[0] ^= 9;
const rsOK = LabQR._rsCorrect(broken, 10) && broken.every((v, i) => v === rs[i]);
const tooMany = rs.slice(); for (const i of [0, 3, 6, 9, 12, 15]) tooMany[i] ^= 0x33;
results.push({ case: "reed-solomon fixes 5 errors", ok: rsOK }, { case: "reed-solomon rejects 6 errors", ok: !LabQR._rsCorrect(tooMany, 10) });
console.log(JSON.stringify(results));
