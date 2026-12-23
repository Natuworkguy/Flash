/* The film kit: what the live music video's places and people are made
   of. Everything is built here from numbers (no pictures, no models to
   download): boxes, posts, trees, cars, buildings, land, and a person
   with a skeleton. Metres, Y up; a street or path runs along Z. */
(function (root) {
  "use strict";

  const TAU = Math.PI * 2;
  const clamp = (v, a, b) => (v < a ? a : v > b ? b : v);
  const mix = (a, b, t) => a + (b - a) * t;
  const smooth = (a, b, v) => { const t = clamp((v - a) / (b - a), 0, 1); return t * t * (3 - 2 * t); };

  // The same numbers every time for the same seed, so a saved film is the
  // film that was watched.
  function rng(seed) {
    let s = (seed >>> 0) || 1;
    const next = () => { s = (s + 0x6d2b79f5) >>> 0; let t = s; t = Math.imul(t ^ (t >>> 15), t | 1); t ^= t + Math.imul(t ^ (t >>> 7), t | 61); return ((t ^ (t >>> 14)) >>> 0) / 4294967296; };
    next.in = (a, b) => a + (b - a) * next();
    next.pick = (list) => list[Math.floor(next() * list.length) % list.length];
    next.yes = (p) => next() < p;
    return next;
  }
  function hashText(text) { let h = 2166136261; for (const c of String(text)) { h ^= c.codePointAt(0); h = Math.imul(h, 16777619); } return h >>> 0; }

  const fract = (v) => v - Math.floor(v);
  const hash2 = (x, y) => fract(Math.sin(x * 127.1 + y * 311.7) * 43758.5453);
  function noise(x, y) {
    const ix = Math.floor(x), iy = Math.floor(y), fx = x - ix, fy = y - iy;
    const u = fx * fx * (3 - 2 * fx), v = fy * fy * (3 - 2 * fy);
    return mix(mix(hash2(ix, iy), hash2(ix + 1, iy), u), mix(hash2(ix, iy + 1), hash2(ix + 1, iy + 1), u), v);
  }
  function fbm(x, y, n = 4) { let a = 0.5, s = 0; for (let i = 0; i < n; i++) { s += a * noise(x, y); x = x * 2.03 + 17.1; y = y * 2.03 + 9.2; a *= 0.5; } return s; }

  // Vectors and matrices (column first, as WebGL wants them).
  const V = {
    add: (a, b) => [a[0] + b[0], a[1] + b[1], a[2] + b[2]], sub: (a, b) => [a[0] - b[0], a[1] - b[1], a[2] - b[2]],
    mul: (a, s) => [a[0] * s, a[1] * s, a[2] * s], dot: (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2],
    cross: (a, b) => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]],
    len: (a) => Math.hypot(a[0], a[1], a[2]), norm: (a) => { const l = Math.hypot(a[0], a[1], a[2]) || 1; return [a[0] / l, a[1] / l, a[2] / l]; },
    mix: (a, b, t) => [mix(a[0], b[0], t), mix(a[1], b[1], t), mix(a[2], b[2], t)],
  };
  const M = {
    id: () => [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1],
    mul: (a, b) => { const o = new Array(16); for (let c = 0; c < 4; c++) for (let r = 0; r < 4; r++) o[c * 4 + r] = a[r] * b[c * 4] + a[4 + r] * b[c * 4 + 1] + a[8 + r] * b[c * 4 + 2] + a[12 + r] * b[c * 4 + 3]; return o; },
    move: (x, y, z) => [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, x, y, z, 1],
    scale: (x, y, z) => [x, 0, 0, 0, 0, y, 0, 0, 0, 0, z, 0, 0, 0, 0, 1],
    rx: (a) => { const c = Math.cos(a), s = Math.sin(a); return [1, 0, 0, 0, 0, c, s, 0, 0, -s, c, 0, 0, 0, 0, 1]; },
    ry: (a) => { const c = Math.cos(a), s = Math.sin(a); return [c, 0, -s, 0, 0, 1, 0, 0, s, 0, c, 0, 0, 0, 0, 1]; },
    rz: (a) => { const c = Math.cos(a), s = Math.sin(a); return [c, s, 0, 0, -s, c, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]; },
    point: (m, p) => [m[0] * p[0] + m[4] * p[1] + m[8] * p[2] + m[12], m[1] * p[0] + m[5] * p[1] + m[9] * p[2] + m[13], m[2] * p[0] + m[6] * p[1] + m[10] * p[2] + m[14]],
    dir: (m, p) => [m[0] * p[0] + m[4] * p[1] + m[8] * p[2], m[1] * p[0] + m[5] * p[1] + m[9] * p[2], m[2] * p[0] + m[6] * p[1] + m[10] * p[2]],
    look: (eye, at, up) => { const z = V.norm(V.sub(eye, at)), x = V.norm(V.cross(up, z)), y = V.cross(z, x); return [x[0], y[0], z[0], 0, x[1], y[1], z[1], 0, x[2], y[2], z[2], 0, -V.dot(x, eye), -V.dot(y, eye), -V.dot(z, eye), 1]; },
    persp: (fovy, aspect, n, f) => { const t = 1 / Math.tan(fovy / 2); return [t / aspect, 0, 0, 0, 0, t, 0, 0, 0, 0, (f + n) / (n - f), -1, 0, 0, 2 * f * n / (n - f), 0]; },
    ortho: (w, h, n, f) => [2 / w, 0, 0, 0, 0, 2 / h, 0, 0, 0, 0, -2 / (f - n), 0, 0, 0, -(f + n) / (f - n), 1],
    inv: (m) => {
      const [a, b, c, d, e, f, g, h, i, j, k, l, mm, n, o, p] = m;
      const q = a * f - b * e, r = a * g - c * e, s = a * h - d * e, t = b * g - c * f, u = b * h - d * f, v = c * h - d * g, w = i * n - j * mm, x = i * o - k * mm, y = i * p - l * mm, z = j * o - k * n, A = j * p - l * n, B = k * p - l * o;
      const D = 1 / (q * B - r * A + s * z + t * y - u * x + v * w);
      return [(f * B - g * A + h * z) * D, (c * A - b * B - d * z) * D, (n * v - o * u + p * t) * D, (k * u - j * v - l * t) * D, (g * y - e * B - h * x) * D, (a * B - c * y + d * x) * D, (o * s - mm * v - p * r) * D, (i * v - k * s + l * r) * D, (e * A - f * y + h * w) * D, (b * y - a * A - d * w) * D, (mm * u - n * s + p * q) * D, (j * s - i * u - l * q) * D, (f * x - e * z - g * w) * D, (a * z - b * x + c * w) * D, (n * r - mm * t - o * q) * D, (i * t - j * r + k * q) * D];
    },
  };

  // What a surface is made of, for the light (engine.js reads these).
  const MAT = { matte: 0, facade: 1, lamp: 2, road: 3, water: 4, leaf: 5, cloth: 6, metal: 7, land: 8, glass: 9, grass: 10, screen: 11, shop: 12 };

  // Triangles, growing: position, normal, colour, and a material with
  // three numbers of its own.
  class Geo {
    constructor(room = 4096) { this.f = new Float32Array(room * 6); this.b = new Uint8Array(this.f.buffer); this.n = 0; this.i = new Uint32Array(room * 2); this.k = 0; this.c = [0.5, 0.5, 0.5]; this.m = [0, 0.1, 0, 1]; this.x = null; }
    paint(colour, kind = 0, a = 0.1, b = 0, c = 1) { this.c = colour; this.m = [kind, a, b, c]; return this; }
    at(matrix) { this.x = matrix; return this; }
    v(px, py, pz, nx, ny, nz, ao) {
      if ((this.n + 1) * 6 > this.f.length) { const f = new Float32Array(this.f.length * 2); f.set(this.f); this.f = f; this.b = new Uint8Array(f.buffer); }
      if (this.x) { const p = M.point(this.x, [px, py, pz]), q = V.norm(M.dir(this.x, [nx, ny, nz])); px = p[0]; py = p[1]; pz = p[2]; nx = q[0]; ny = q[1]; nz = q[2]; }
      const o = this.n * 6, b = o * 4; this.f[o] = px; this.f[o + 1] = py; this.f[o + 2] = pz;
      const s = (v) => { const r = Math.round(clamp(v, -1, 1) * 127); return r < 0 ? r + 256 : r; };
      this.b[b + 12] = s(nx); this.b[b + 13] = s(ny); this.b[b + 14] = s(nz); this.b[b + 15] = 0;
      for (let j = 0; j < 3; j++) this.b[b + 16 + j] = clamp(Math.sqrt(Math.max(0, this.c[j])) * 255, 0, 255);
      this.b[b + 20] = this.m[0]; this.b[b + 21] = clamp(this.m[1] * 255, 0, 255); this.b[b + 22] = clamp(this.m[2] * 255, 0, 255); this.b[b + 23] = clamp((ao === undefined ? this.m[3] : ao * this.m[3]) * 255, 0, 255);
      return this.n++;
    }
    tri(a, b, c) { if (this.k + 3 > this.i.length) { const i = new Uint32Array(this.i.length * 2); i.set(this.i); this.i = i; } this.i[this.k++] = a; this.i[this.k++] = b; this.i[this.k++] = c; }
    // Four corners, going round anticlockwise as seen from the front.
    quad(a, b, c, d, ao) {
      const n = V.norm(V.cross(V.sub(b, a), V.sub(d, a))), q = ao || [1, 1, 1, 1];
      const p = [a, b, c, d].map((w, i) => this.v(w[0], w[1], w[2], n[0], n[1], n[2], q[i]));
      this.tri(p[0], p[1], p[2]); this.tri(p[0], p[2], p[3]);
    }
    // A box standing on Y, its middle at X, Z; turned by YAW.
    box(x, y, z, w, h, d, yaw = 0, open = "") {
      const c = Math.cos(yaw), s = Math.sin(yaw), W = w / 2, D = d / 2;
      const P = (a, b, e) => [x + a * c + e * s, y + b, z - a * s + e * c];
      const lo = y < 0.05 && h > 0.6 ? 0.45 : 1, A = [lo, lo, 1, 1];
      this.quad(P(-W, 0, D), P(W, 0, D), P(W, h, D), P(-W, h, D), A);
      this.quad(P(W, 0, -D), P(-W, 0, -D), P(-W, h, -D), P(W, h, -D), A);
      this.quad(P(W, 0, D), P(W, 0, -D), P(W, h, -D), P(W, h, D), A);
      this.quad(P(-W, 0, -D), P(-W, 0, D), P(-W, h, D), P(-W, h, -D), A);
      if (!open.includes("t")) this.quad(P(-W, h, D), P(W, h, D), P(W, h, -D), P(-W, h, -D));
      if (!open.includes("b") && y > 0.05) this.quad(P(-W, 0, -D), P(W, 0, -D), P(W, 0, D), P(-W, 0, D));
    }
    // A post or trunk from A to B, RA thick at A and RB at B.
    rod(a, b, ra, rb = ra, sides = 6, ends = true) {
      const d = V.norm(V.sub(b, a)), u = V.norm(V.cross(Math.abs(d[1]) > 0.9 ? [1, 0, 0] : [0, 1, 0], d)), w = V.cross(d, u), first = this.n;
      for (let i = 0; i <= sides; i++) {
        const t = i / sides * TAU, n = V.add(V.mul(u, Math.cos(t)), V.mul(w, Math.sin(t)));
        this.v(a[0] + n[0] * ra, a[1] + n[1] * ra, a[2] + n[2] * ra, n[0], n[1], n[2], a[1] < 0.1 && a[1] < b[1] ? 0.5 : 1);
        this.v(b[0] + n[0] * rb, b[1] + n[1] * rb, b[2] + n[2] * rb, n[0], n[1], n[2]);
      }
      for (let i = 0; i < sides; i++) { const o = first + i * 2; this.tri(o, o + 2, o + 3); this.tri(o, o + 3, o + 1); }
      if (ends && rb > 0.004) { const m = this.v(b[0], b[1], b[2], d[0], d[1], d[2]), e = this.n; for (let i = 0; i <= sides; i++) { const t = i / sides * TAU, n = V.add(V.mul(u, Math.cos(t)), V.mul(w, Math.sin(t))); this.v(b[0] + n[0] * rb, b[1] + n[1] * rb, b[2] + n[2] * rb, d[0], d[1], d[2]); } for (let i = 0; i < sides; i++) this.tri(m, e + i, e + i + 1); }
    }
    ball(x, y, z, r, sy = 1, n = 8) {
      const first = this.n;
      for (let j = 0; j <= n; j++) for (let i = 0; i <= n * 2; i++) { const a = j / n * Math.PI, b = i / n * Math.PI, q = [Math.sin(a) * Math.cos(b), Math.cos(a), Math.sin(a) * Math.sin(b)]; this.v(x + q[0] * r, y + q[1] * r * sy, z + q[2] * r, q[0], q[1] / sy, q[2]); }
      const w = n * 2 + 1; for (let j = 0; j < n; j++) for (let i = 0; i < n * 2; i++) { const o = first + j * w + i; this.tri(o, o + 1, o + w + 1); this.tri(o, o + w + 1, o + w); }
    }
    // A hanging wire between two points.
    wire(a, b, sag, r = 0.015, n = 8) { let last = a; for (let i = 1; i <= n; i++) { const t = i / n, p = V.mix(a, b, t); p[1] -= sag * 4 * t * (1 - t); this.rod(last, p, r, r, 3, false); last = p; } }
    // Land: a grid whose height is HEIGHT(x, z).
    land(x0, x1, z0, z1, nx, nz, height, tint) {
      const first = this.n, base = this.c, E = 0.6;
      for (let j = 0; j <= nz; j++) for (let i = 0; i <= nx; i++) {
        const x = mix(x0, x1, i / nx), z = mix(z0, z1, j / nz), h = height(x, z);
        const n = V.norm([height(x - E, z) - height(x + E, z), 2 * E, height(x, z - E) - height(x, z + E)]);
        if (tint) this.c = tint(x, z, h, n); this.v(x, h, z, n[0], n[1], n[2]);
      }
      this.c = base; const w = nx + 1; for (let j = 0; j < nz; j++) for (let i = 0; i < nx; i++) { const o = first + j * w + i; this.tri(o, o + w, o + w + 1); this.tri(o, o + w + 1, o + 1); }
    }
    done() { return { data: new Uint8Array(this.f.buffer, 0, this.n * 24), index: this.i.subarray(0, this.k), count: this.k }; }
  }

  // A shape given as a distance, made into a smooth skin: the surface
  // where DIST(x, y, z) is 0, on a grid of STEP (surface nets).
  function skin(dist, lo, hi, step, each) {
    const nx = Math.ceil((hi[0] - lo[0]) / step) + 1, ny = Math.ceil((hi[1] - lo[1]) / step) + 1, nz = Math.ceil((hi[2] - lo[2]) / step) + 1;
    const g = new Float32Array(nx * ny * nz), I = (x, y, z) => x + nx * (y + ny * z);
    for (let z = 0; z < nz; z++) for (let y = 0; y < ny; y++) for (let x = 0; x < nx; x++) g[I(x, y, z)] = dist(lo[0] + x * step, lo[1] + y * step, lo[2] + z * step);
    const cell = new Int32Array(nx * ny * nz).fill(-1), tris = []; let n = 0;
    for (let z = 0; z < nz - 1; z++) for (let y = 0; y < ny - 1; y++) for (let x = 0; x < nx - 1; x++) {
      let sx = 0, sy = 0, sz = 0, k = 0;
      const edge = (ax, ay, az, bx, by, bz) => { const a = g[I(x + ax, y + ay, z + az)], b = g[I(x + bx, y + by, z + bz)]; if ((a < 0) === (b < 0)) return; const t = a / (a - b); sx += ax + (bx - ax) * t; sy += ay + (by - ay) * t; sz += az + (bz - az) * t; k++; };
      edge(0, 0, 0, 1, 0, 0); edge(0, 1, 0, 1, 1, 0); edge(0, 0, 1, 1, 0, 1); edge(0, 1, 1, 1, 1, 1); edge(0, 0, 0, 0, 1, 0); edge(1, 0, 0, 1, 1, 0); edge(0, 0, 1, 0, 1, 1); edge(1, 0, 1, 1, 1, 1); edge(0, 0, 0, 0, 0, 1); edge(1, 0, 0, 1, 0, 1); edge(0, 1, 0, 0, 1, 1); edge(1, 1, 0, 1, 1, 1);
      if (!k) continue;
      const p = [lo[0] + (x + sx / k) * step, lo[1] + (y + sy / k) * step, lo[2] + (z + sz / k) * step], e = step * 0.6;
      const m = V.norm([dist(p[0] + e, p[1], p[2]) - dist(p[0] - e, p[1], p[2]), dist(p[0], p[1] + e, p[2]) - dist(p[0], p[1] - e, p[2]), dist(p[0], p[1], p[2] + e) - dist(p[0], p[1], p[2] - e)]);
      each(p, m); cell[I(x, y, z)] = n++;
    }
    const face = (a, b, c, d, turn) => { if (a < 0 || b < 0 || c < 0 || d < 0) return; if (turn) tris.push(a, c, b, a, d, c); else tris.push(a, b, c, a, c, d); };
    for (let z = 1; z < nz - 1; z++) for (let y = 1; y < ny - 1; y++) for (let x = 1; x < nx - 1; x++) {
      const a = g[I(x, y, z)] < 0;
      if (a !== (g[I(x + 1, y, z)] < 0)) face(cell[I(x, y - 1, z - 1)], cell[I(x, y, z - 1)], cell[I(x, y, z)], cell[I(x, y - 1, z)], !a);
      if (a !== (g[I(x, y + 1, z)] < 0)) face(cell[I(x - 1, y, z - 1)], cell[I(x - 1, y, z)], cell[I(x, y, z)], cell[I(x, y, z - 1)], !a);
      if (a !== (g[I(x, y, z + 1)] < 0)) face(cell[I(x - 1, y - 1, z)], cell[I(x, y - 1, z)], cell[I(x, y, z)], cell[I(x - 1, y, z)], !a);
    }
    return tris;
  }

  // People --------------------------------------------------------------
  // The skeleton: each bone's joint at rest and the bone it hangs from.
  // X is the person's left, Z is ahead.
  const BONES = [
    ["hips", -1, [0, 0.96, 0]], ["chest", 0, [0, 1.16, 0.0]], ["neck", 1, [0, 1.47, -0.015]], ["head", 2, [0, 1.56, 0.0]],
    ["armL", 1, [0.185, 1.415, -0.01]], ["foreL", 4, [0.255, 1.145, -0.02]], ["handL", 5, [0.30, 0.905, 0.005]],
    ["armR", 1, [-0.185, 1.415, -0.01]], ["foreR", 7, [-0.255, 1.145, -0.02]], ["handR", 8, [-0.30, 0.905, 0.005]],
    ["legL", 0, [0.092, 0.93, 0]], ["shinL", 10, [0.1, 0.505, 0.008]], ["footL", 11, [0.105, 0.085, -0.02]],
    ["legR", 0, [-0.092, 0.93, 0]], ["shinR", 13, [-0.1, 0.505, 0.008]], ["footR", 14, [-0.105, 0.085, -0.02]],
  ];
  const BONE = Object.fromEntries(BONES.map((b, i) => [b[0], i]));

  const seg = (p, a, b, ra, rb, sx = 1, sz = 1) => { // a limb from a to b, thinner one way than the other
    const dx = b[0] - a[0], dy = b[1] - a[1], dz = b[2] - a[2], px = p[0] - a[0], py = p[1] - a[1], pz = p[2] - a[2];
    const t = clamp((px * dx + py * dy + pz * dz) / (dx * dx + dy * dy + dz * dz || 1), 0, 1);
    return Math.hypot((px - dx * t) / sx, py - dy * t, (pz - dz * t) / sz) - mix(ra, rb, t);
  };
  const melt = (a, b, k) => { const h = clamp(0.5 + 0.5 * (b - a) / k, 0, 1); return mix(b, a, h) - k * h * (1 - h); };

  // A person: WEAR says what they have on. Returns the skin's data with
  // two bones to each point, for the shader to bend.
  function person(wear = {}) {
    const J = (n) => BONES[BONE[n]][2], slim = wear.slim ? 0.92 : 1, step = wear.step || 0.0165;
    const coat = wear.coat || "", hair = wear.hair || "short";
    const tone = wear.skin || [0.36, 0.2, 0.13], top = wear.top || [0.06, 0.06, 0.07], legs = wear.legs || [0.03, 0.032, 0.04], shoe = wear.shoes || [0.02, 0.02, 0.02], locks = wear.hairColour || [0.025, 0.018, 0.015];
    const low = coat === "long" ? 0.42 : coat === "dress" ? 0.52 : coat === "jacket" ? 0.84 : 0;
    const parts = (x, y, z) => {
      const p = [x, y, z], s = Math.abs(x), q = [s, y, z];
      const torso = melt(seg(p, [0, 1.0, 0], [0, 1.13, 0.005], 0.112, 0.104, 1.3 * slim, 0.9), seg(p, [0, 1.17, 0.005], [0, 1.36, -0.005], 0.112, 0.118, 1.38 * slim, 0.88), 0.07);
      let body = melt(torso, seg(q, [0.02, 1.425, -0.015], [0.148, 1.40, -0.015], 0.06, 0.052), 0.06); body = melt(body, seg(q, [0.02, 1.5, -0.022], [0.12, 1.43, -0.015], 0.036, 0.034), 0.05);
      const arm = Math.min(seg(q, J("armL"), J("foreL"), 0.054, 0.043), seg(q, J("foreL"), J("handL"), 0.043, 0.031));
      const hand = seg(q, [0.302, 0.9, 0.005], [0.315, 0.79, 0.028], wear.mitts ? 0.05 : 0.031, wear.mitts ? 0.044 : 0.018, wear.mitts ? 1 : 0.62, 1.15);
      const leg = Math.min(seg(q, [0.085, 0.93, 0], J("shinL"), 0.088 * slim, 0.06), seg(q, J("shinL"), J("footL"), 0.058, 0.041));
      const foot = melt(seg(q, [0.105, 0.05, -0.045], [0.112, 0.036, 0.135], 0.047, 0.038, 0.95, 1), seg(q, [0.105, 0.1, -0.03], [0.105, 0.05, -0.03], 0.046, 0.05), 0.03);
      const neck = seg(p, [0, 1.42, -0.02], [0, 1.56, 0.0], 0.053, 0.047);
      let head = seg(p, [0, 1.672, -0.02], [0, 1.668, 0.006], 0.092, 0.088, 0.83, 1.04); // the skull, then the jaw, brow, nose, lips and chin
      head = melt(head, seg(q, [0.026, 1.60, 0.018], [0.008, 1.573, 0.068], 0.045, 0.024), 0.04); head = melt(head, seg(q, [0.034, 1.682, 0.066], [0, 1.688, 0.078], 0.017, 0.018), 0.02);
      head = melt(head, seg(p, [0, 1.674, 0.086], [0, 1.64, 0.1035], 0.007, 0.0105), 0.014); head = melt(head, seg(q, [0.012, 1.606, 0.089], [0, 1.608, 0.094], 0.0085, 0.0105), 0.012); head = melt(head, seg(p, [0.01, 1.571, 0.079], [-0.01, 1.571, 0.079], 0.0145, 0.0145), 0.02);
      head = Math.max(head, -(Math.hypot(s - 0.033, (y - 1.657) * 1.25, z - 0.106) - 0.0195)); head = melt(head, Math.hypot(s - 0.031, y - 1.656, z - 0.071) - 0.0125, 0.006); head = Math.min(head, Math.max(Math.hypot((s - 0.081) * 2.4, (y - 1.645) * 0.95, z + 0.014) - 0.031, -1));
      let hairs = 9;
      const lock = 0.0035 * Math.sin(x * 190 + 40 * z) + 0.003 * Math.sin(y * 130 + x * 90), line = (at) => -(y - at - (z > 0 ? z * 1.05 : z * 0.72));
      if (hair === "short") hairs = Math.max(Math.min(seg(p, [0, 1.695, -0.026], [0, 1.695, 0.0], 0.106, 0.103, 0.86, 1.06), seg(p, [0.02, 1.735, 0.045], [-0.02, 1.745, 0.03], 0.05, 0.05, 1.4, 1)) + lock, line(1.655));
      if (hair === "long") hairs = melt(Math.max(seg(p, [0, 1.69, -0.022], [0, 1.68, -0.01], 0.104, 0.102, 0.9, 1.05), -(y - 1.64 - Math.max(0, z) * 0.7)), Math.max(seg(p, [0, 1.62, -0.055], [0, 1.36, -0.105], 0.088, 0.06, 1.1, 0.72), y - 1.7), 0.04);
      if (hair === "bun") hairs = Math.min(Math.max(seg(p, [0, 1.69, -0.022], [0, 1.685, -0.008], 0.101, 0.1, 0.87, 1.05) + lock * 0.5, line(1.648)), seg(p, [0, 1.74, -0.108], [0, 1.745, -0.112], 0.046, 0.046) + lock);
      if (wear.hat) hairs = Math.min(hairs, Math.max(Math.hypot(x * 1.0, (z + 0.005) * 0.94) - 0.165, Math.abs(y - 1.705 + z * 0.06) - 0.008), seg(p, [0, 1.72, -0.012], [0, 1.775, -0.012], 0.1, 0.083, 0.86, 1.04));
      if (wear.hood) { const shell = Math.min(seg(p, [0, 1.70, -0.045], [0, 1.655, -0.02], 0.108, 0.116, 0.88, 1.12), seg(p, [0, 1.735, -0.075], [0, 1.66, -0.1], 0.05, 0.075)); hairs = Math.max(shell, -seg(p, [0, 1.69, 0.12], [0, 1.60, 0.115], 0.104, 0.09, 0.82, 1.15)); hairs = Math.min(hairs, Math.max(seg(p, [0, 1.695, -0.02], [0, 1.695, 0.0], 0.1, 0.097, 0.86, 1.04) + lock, line(1.675))); }
      let cloth = body, sleeve = arm;
      if (coat) {
        const w = clamp((1.12 - y) / (1.12 - low), 0, 1), flare = mix(coat === "dress" ? 0.125 : 0.137, coat === "dress" ? 0.27 : coat === "long" ? 0.2 : 0.155, w * w * 0.6 + w * 0.4);
        const skirt = Math.max((Math.hypot(x / 1.16, z / 0.94) - flare) * 0.8, y - 1.14, low - y);
        cloth = melt(body - (coat === "dress" ? 0.004 : 0.015), skirt, 0.04); sleeve = arm - (coat === "dress" ? 0 : 0.014);
        if (coat === "long" && !wear.hood) { const rim = Math.abs(Math.hypot(x / 1.05, (z + 0.012) / 1.0) - 0.078 - Math.max(0, y - 1.47) * 0.35) - 0.011, open = 0.03 + (y - 1.44) * 0.55; cloth = Math.min(cloth, Math.max(rim, y - 1.555 + Math.max(0, z) * 0.55, 1.43 - y, z > 0 ? open - Math.abs(x) : -1)); }
      }
      if (wear.hood) cloth = melt(cloth, seg(p, [0, 1.475, -0.05], [0, 1.45, -0.02], 0.085, 0.09, 1.15, 0.9), 0.05);
      let scarf = 9;
      if (wear.scarf) { scarf = Math.abs(seg(p, [0, 1.485, -0.005], [0, 1.45, 0.01], 0.082, 0.098, 1.12, 1)) - 0.018; scarf = Math.max(scarf, y - 1.53, 1.415 - y); scarf = Math.min(scarf, Math.max(seg(p, [0.05, 1.45, 0.1], [0.075, 1.08, 0.13], 0.03, 0.034, 1.5, 0.45), y - 1.5)); }
      return { cloth, sleeve, hand, leg, foot, neck, head, hairs, scarf };
    };
    const whole = (x, y, z) => { const p = parts(x, y, z); return Math.min(melt(melt(Math.min(p.cloth, p.scarf), p.sleeve, 0.03), p.leg, coat ? 0.012 : 0.035), melt(p.foot, p.leg, 0.02), p.hand); }, above = (x, y, z) => { const p = parts(x, y, z); return Math.min(melt(p.head, p.neck, 0.025), p.hairs); };
    const pos = [], nor = [], col = [], bone = [], weight = [];
    const bonesOf = (x, y, z, which) => { // which two bones move this point, and how much the first
      const s = x > 0 ? "L" : "R", B = (n) => BONE[n];
      if (which === "head") return [B("head"), B("neck"), smooth(1.52, 1.6, y)];
      if (which === "arm") { if (y < 0.9) return [B("hand" + s), B("fore" + s), smooth(0.93, 0.88, y)]; if (y < 1.27) return [B("fore" + s), B("arm" + s), smooth(1.18, 1.11, y)]; return [B("arm" + s), B("chest"), smooth(0.12, 0.19, Math.abs(x))]; }
      if (which === "leg") { if (y < 0.16) return [B("foot" + s), B("shin" + s), smooth(0.12, 0.07, y)]; if (y < 0.72) return [B("shin" + s), B("leg" + s), smooth(0.56, 0.45, y)]; return [B("leg" + s), B("hips"), smooth(1.0, 0.86, y)]; }
      if (which === "skirt") return [B("legL"), B("legR"), smooth(-0.11, 0.11, x)];
      if (y > 1.4) return [B("chest"), B("neck"), smooth(1.52, 1.42, y)];
      return [B("chest"), B("hips"), smooth(1.04, 1.2, y)];
    };
    const point = (top_) => (p, n) => {
      const [x, y, z] = p, d = parts(x, y, z); if (top_) d.cloth = d.sleeve = d.scarf = d.leg = 9; const list = [["cloth", d.cloth, top], ["arm", d.sleeve, top], ["arm", d.hand, tone], ["leg", coat && y > low + 0.01 ? 9 : d.leg, legs], ["foot", d.foot, shoe], ["head", d.neck, tone], ["head", d.head, tone], ["hair", d.hairs, locks], ["scarf", d.scarf, wear.accent || [0.5, 0.05, 0.03]]];
      list.sort((a, b) => a[1] - b[1]);
      let [what, , colour] = list[0]; if (what === "hair" && wear.hat) colour = wear.hatColour || top; if (what === "hair" && wear.hood) colour = Math.max(seg(p, [0, 1.695, -0.02], [0, 1.695, 0.0], 0.1, 0.097, 0.86, 1.04), 0) < 0.008 && z > 0.02 ? locks : top;
      const which = what === "hair" ? "head" : what === "foot" ? "leg" : what === "cloth" || what === "scarf" ? (coat && y < 0.95 ? "skirt" : "body") : what;
      let [a, b, w] = bonesOf(x, y, z, which);
      pos.push(x, y, z); nor.push(n[0], n[1], n[2]); col.push(...colour, what === "arm" && colour === tone || what === "head" ? 0.35 : what === "hair" && !wear.hood && !wear.hat ? 0.5 : 0.08); bone.push(a, b); weight.push(w, which === "skirt" ? smooth(0.95, low || 0.5, y) : 0);
    };
    const tris = skin(whole, [-0.4, -0.03, -0.24], [0.4, 1.6, 0.26], step, point(false)), n0 = pos.length / 3; // the head is finer than the rest
    for (const i of skin(above, [-0.18, wear.hair === "long" ? 1.28 : 1.42, -0.19], [0.18, wear.hat ? 1.88 : 1.82, 0.19], step * 0.48, point(true))) tris.push(i + n0);
    const n = pos.length / 3, out = new Float32Array(n * 14);
    for (let i = 0, o = 0; i < n; i++, o += 14) { for (let j = 0; j < 3; j++) { out[o + j] = pos[i * 3 + j]; out[o + 3 + j] = nor[i * 3 + j]; } for (let j = 0; j < 4; j++) out[o + 6 + j] = col[i * 4 + j]; out[o + 10] = bone[i * 2]; out[o + 11] = bone[i * 2 + 1]; out[o + 12] = weight[i * 2]; out[o + 13] = weight[i * 2 + 1]; }
    return { data: out, index: new Uint32Array(tris), count: tris.length, points: n };
  }

  // Where every bone is, for a pose: angles in turn for each joint, the
  // feet kept on the ground. Returns 16 matrices, from rest to posed.
  function bend(pose, at, yaw) {
    const world = [], rest = (i) => BONES[i][2];
    const local = BONES.map(([name], i) => {
      const a = pose[name] || [0, 0, 0], p = BONES[i][1], j = rest(i), from = p < 0 ? [0, 0, 0] : rest(p);
      return M.mul(M.move(j[0] - from[0], j[1] - from[1], j[2] - from[2]), M.mul(M.ry(a[1]), M.mul(M.rz(a[2]), M.rx(a[0]))));
    });
    for (let i = 0; i < BONES.length; i++) world[i] = BONES[i][1] < 0 ? local[i] : M.mul(world[BONES[i][1]], local[i]);
    let low = 1e9;
    for (const s of ["footL", "footR"]) for (const p of [[0, -0.085, 0.16], [0, -0.085, -0.07]]) low = Math.min(low, M.point(world[BONE[s]], p)[1]);
    const lift = pose.seat !== undefined ? pose.seat - 0.96 : -low + (pose.up || 0), base = M.mul(M.move(at[0], at[1] + lift, at[2]), M.ry(yaw));
    const out = new Float32Array(16 * 16), joints = {};
    for (let i = 0; i < BONES.length; i++) { const w = M.mul(base, world[i]), j = rest(i); joints[BONES[i][0]] = [w[12], w[13], w[14]]; out.set(M.mul(w, M.move(-j[0], -j[1], -j[2])), i * 16); }
    out.joints = joints; return out;
  }

  // Ways to move. PHASE counts steps (a foot lands on each whole number,
  // so a step can land on a beat); K is how much, 0 to 1.
  const MOVES = {
    walk: (ph, k = 1, o = {}) => {
      const a = ph * Math.PI, s = Math.sin(a), A = 0.42 * (0.7 + 0.3 * k), p = {};
      const leg = (f) => { const th = A * Math.sin(f) + 0.04, swing = Math.max(0, Math.cos(f + 0.35)); return [-th, 0.08 + 0.95 * swing ** 1.6 * (0.75 + 0.25 * k) + 0.16 * Math.max(0, Math.sin(f - 0.5)) ** 4]; };
      const L = leg(a + Math.PI / 2), R = leg(a - Math.PI / 2);
      p.legL = [L[0], 0, 0.02]; p.shinL = [L[1], 0, 0]; p.legR = [R[0], 0, -0.02]; p.shinR = [R[1], 0, 0];
      const foot = (f, l) => [clamp(-l[0] * -0.55 - l[1] * 0.35 + 0.45 * Math.max(0, -Math.sin(f)) ** 3 - 0.25 * Math.max(0, Math.sin(f)) ** 6, -0.5, 0.7), 0, 0];
      p.footL = foot(a + Math.PI / 2, L); p.footR = foot(a - Math.PI / 2, R);
      const c = Math.cos(a); p.hips = [0.03, 0.07 * c, 0.03 * s]; p.chest = [0.03 + (o.lean || 0), -0.13 * c, -0.03 * s]; p.neck = [0.02, 0.03 * c, 0]; p.head = [(o.nod || 0) - 0.02, (o.look || 0) + 0.03 * c, 0];
      const w = o.pockets ? 0.1 : 0.42 * k; p.armL = [w * c - (o.pockets ? 0.1 : 0), 0, o.pockets ? 0.08 : -0.055]; p.armR = [-w * c - (o.pockets ? 0.1 : 0), 0, o.pockets ? -0.08 : 0.055];
      p.foreL = [o.pockets ? -0.75 : -0.22 - 0.2 * Math.max(0, -c), 0, o.pockets ? -0.35 : 0]; p.foreR = [o.pockets ? -0.75 : -0.22 - 0.2 * Math.max(0, c), 0, o.pockets ? 0.35 : 0];
      return p;
    },
    run: (ph, k = 1) => {
      const a = ph * Math.PI, c = Math.cos(a), s = Math.sin(a), p = {};
      const leg = (f) => [-(0.72 * Math.sin(f) + 0.16), 0.32 + 1.55 * Math.max(0, Math.cos(f + 0.5)) ** 1.4];
      const L = leg(a + Math.PI / 2), R = leg(a - Math.PI / 2);
      p.legL = [L[0], 0, 0]; p.shinL = [L[1], 0, 0]; p.legR = [R[0], 0, 0]; p.shinR = [R[1], 0, 0]; p.footL = [0.2 + 0.3 * Math.max(0, c * -1), 0, 0]; p.footR = [0.2 + 0.3 * Math.max(0, c), 0, 0];
      p.hips = [0.1, 0.12 * c, 0]; p.chest = [0.16, -0.24 * c, 0]; p.head = [-0.16, 0.08 * c, 0]; p.neck = [-0.05, 0, 0];
      p.armL = [0.8 * c + 0.12, 0, -0.03]; p.armR = [-0.8 * c + 0.12, 0, 0.03]; p.foreL = [-1.35 + 0.2 * c, 0, -0.32]; p.foreR = [-1.35 - 0.2 * c, 0, 0.32]; p.up = 0.055 * Math.abs(s) * k; return p;
    },
    stand: (t, k = 0, o = {}) => { const b = Math.sin(t * 1.5) * 0.012; return { hips: [0, 0.05, 0.02], chest: [0.02 + b, -0.04, -0.02], head: [(o.nod || 0) - b, o.look || 0, 0], legL: [-0.03, 0, 0.05], shinL: [0.03, 0, 0], legR: [0.03, 0, -0.03], shinR: [0.05, 0, 0], footL: [0, 0.15, 0], footR: [-0.05, -0.15, 0], armL: [o.pockets ? -0.08 : 0.03 + b, 0, o.pockets ? 0.1 : -0.06], armR: [o.pockets ? -0.08 : 0.03 - b, 0, o.pockets ? -0.1 : 0.06], foreL: [o.pockets ? -0.8 : -0.15, 0, o.pockets ? -0.4 : 0], foreR: [o.pockets ? -0.8 : -0.15, 0, o.pockets ? 0.4 : 0] }; },
    sit: (t, k = 0, o = {}) => { const b = Math.sin(t * 1.3) * 0.012; return { seat: o.seat || 0.55, hips: [0.05, 0, 0], chest: [0.26 + b, 0, 0], neck: [0.05, 0, 0], head: [(o.nod === undefined ? 0.12 : o.nod) - b, o.look || 0, 0], legL: [-1.42, -0.12, 0.06], legR: [-1.42, 0.12, -0.06], shinL: [1.45, 0, 0], shinR: [1.38, 0, 0], armL: [-0.62, 0, 0.03], armR: [-0.62, 0, -0.03], foreL: [-0.62, 0, -0.18], foreR: [-0.62, 0, 0.18] }; },
    // Dancing: PHASE in beats, a bounce on each and a sway over two.
    dance: (ph, k = 1) => {
      const hit = Math.pow(0.5 + 0.5 * Math.cos(ph * TAU), 2), sw = Math.sin(ph * Math.PI), d = 0.2 + 0.32 * hit * k, w = Math.sin(ph * Math.PI / 2);
      return { hips: [0.04, 0.16 * sw * k, 0.09 * sw * k], chest: [0.05 + 0.13 * hit * k, -0.24 * sw * k, -0.13 * sw * k], neck: [0.05, 0, 0], head: [0.2 * hit * k - 0.1, 0.12 * sw, 0.05 * sw], legL: [-d, 0, 0.1], shinL: [d * 1.9, 0, 0], footL: [-d * 0.85, 0.2, 0], legR: [-d, 0, -0.1], shinR: [d * 1.9, 0, 0], footR: [-d * 0.85, -0.2, 0], armL: [-0.5 - 1.4 * Math.max(0, w) * k, 0, 0.3 + 0.35 * Math.max(0, w)], armR: [-0.5 - 1.4 * Math.max(0, -w) * k, 0, -0.3 - 0.35 * Math.max(0, -w)], foreL: [-1.15 + 0.35 * hit, 0, 0], foreR: [-1.15 + 0.35 * hit, 0, 0] };
    },
    // Arms opening to the sky, over PHASE 0 to 1.
    open: (ph, k = 1) => { const e = smooth(0, 1, ph) * k; return { ...MOVES.stand(ph * 3), chest: [-0.16 * e, 0, 0], neck: [-0.14 * e, 0, 0], head: [-0.32 * e, 0, 0], armL: [-0.25 * e, 0, 0.05 + 1.62 * e], armR: [-0.25 * e, 0, -0.05 - 1.62 * e], foreL: [-0.2, 0, 0.12 * e], foreR: [-0.2, 0, -0.12 * e] }; },
    reach: (ph, k = 1) => { const e = smooth(0, 1, ph) * k; return { ...MOVES.stand(ph * 3), chest: [-0.1 * e, -0.15 * e, 0], head: [-0.42 * e, 0, 0], armR: [-2.55 * e, 0, -0.1], foreR: [-0.2, 0, 0] }; },
  };

  const Film = root.FlashFilm = root.FlashFilm || {};
  Object.assign(Film, { TAU, clamp, mix, smooth, rng, hashText, noise, fbm, V, M, MAT, Geo, skin, person, bend, MOVES, BONES, BONE, seg, melt });
})(typeof window === "undefined" ? globalThis : window);
