/* The ear: hears a song's sound and says where its beats and bars are,
   how strong each moment is, and where it changes (a verse, a build, a
   drop). It can listen as the song comes in, and hears it all again,
   better, with every piece. No words of a song are heard or kept. */
(function (root) {
  "use strict";
  const F = root.FlashFilm = root.FlashFilm || {};
  const RATE = 22050, SIZE = 1024, HOP = 256, FPS = RATE / HOP, BANDS = 24;
  const clamp = (v, a, b) => (v < a ? a : v > b ? b : v);

  // The spectrum of a piece of sound (a plain fast Fourier transform).
  const COS = new Float32Array(SIZE / 2), SIN = new Float32Array(SIZE / 2), WIN = new Float32Array(SIZE), REV = new Uint16Array(SIZE);
  for (let i = 0; i < SIZE / 2; i++) { COS[i] = Math.cos(2 * Math.PI * i / SIZE); SIN[i] = Math.sin(2 * Math.PI * i / SIZE); }
  for (let i = 0; i < SIZE; i++) { WIN[i] = 0.5 - 0.5 * Math.cos(2 * Math.PI * i / SIZE); let r = 0; for (let b = 0; b < 10; b++) r |= ((i >> b) & 1) << (9 - b); REV[i] = r; }
  const re = new Float32Array(SIZE), im = new Float32Array(SIZE);
  function spectrum(x, at, out) {
    for (let i = 0; i < SIZE; i++) { re[REV[i]] = (x[at + i] || 0) * WIN[i]; im[i] = 0; }
    for (let half = 1; half < SIZE; half <<= 1) { const step = SIZE / (half * 2); for (let i = 0; i < SIZE; i += half * 2) for (let j = 0, k = 0; j < half; j++, k += step) { const a = i + j, b = a + half, r = re[b] * COS[k] + im[b] * SIN[k], m = im[b] * COS[k] - re[b] * SIN[k]; re[b] = re[a] - r; im[b] = im[a] - m; re[a] += r; im[a] += m; } }
    for (let i = 0; i < SIZE / 2; i++) out[i] = Math.hypot(re[i], im[i]);
  }
  // Bands about as wide as an ear's, 40 Hz to 10 kHz, and the twelve notes.
  const EDGE = []; { const mel = (f) => 2595 * Math.log10(1 + f / 700), hz = (m) => 700 * (10 ** (m / 2595) - 1), a = mel(40), b = mel(10000); for (let i = 0; i <= BANDS; i++) EDGE.push(hz(a + (b - a) * i / BANDS) * SIZE / RATE); }
  const NOTE = new Int8Array(SIZE / 2).fill(-1); for (let i = 5; i < SIZE / 2; i++) { const f = i * RATE / SIZE; if (f > 110 && f < 2100) NOTE[i] = ((Math.round(12 * Math.log2(f / 440)) % 12) + 12 + 9) % 12; }

  const quantile = (list, q) => { const a = Array.from(list).sort((x, y) => x - y); return a.length ? a[Math.min(a.length - 1, Math.floor(q * a.length))] : 0; };
  const mean = (a, i, j) => { let s = 0; for (let k = i; k < j; k++) s += a[k]; return j > i ? s / (j - i) : 0; };

  class Ear {
    constructor(length = 0) { this.length = length; this.left = new Float32Array(0); this.frames = 0; this.room(4096); this.mag = new Float32Array(SIZE / 2); this.last = new Float32Array(BANDS); this.heard = 0; this.began = 0; }
    room(n) { const grow = (old, w) => { const a = new Float32Array(n * w); if (old) a.set(old); return a; }; this.space = n; this.band = grow(this.band, BANDS); this.note = grow(this.note, 12); this.flux = grow(this.flux, 1); this.low = grow(this.low, 1); this.high = grow(this.high, 1); this.loud = grow(this.loud, 1); this.bass = grow(this.bass, 1); this.mid = grow(this.mid, 1); }
    // More of the song: samples between -1 and 1, one channel, 22050 a second.
    push(samples) {
      const x = new Float32Array(this.left.length + samples.length); x.set(this.left); x.set(samples, this.left.length); let at = 0; this.heard += samples.length;
      for (; at + SIZE <= x.length; at += HOP) {
        const n = this.frames; if (n >= this.space) this.room(this.space * 2); spectrum(x, at, this.mag); let flux = 0, low = 0, high = 0, sum = 0, i = 0;
        for (let b = 0; b < BANDS; b++) { let e = 0, c = 0; const to = Math.max(i + 1, Math.round(EDGE[b + 1])); if (!b) i = Math.round(EDGE[0]); for (; i < to; i++) { e += this.mag[i] * this.mag[i]; c++; } const v = Math.log1p(60 * Math.sqrt(e / Math.max(1, c))), up = Math.max(0, v - this.last[b]); this.last[b] = v; this.band[n * BANDS + b] = v; flux += up; if (b < 3) low += up; if (b > 13) high += up; sum += v; }
        for (let k = 5; k < SIZE / 2; k++) if (NOTE[k] >= 0) this.note[n * 12 + NOTE[k]] += this.mag[k];
        this.flux[n] = flux / BANDS; this.low[n] = low / 3; this.high[n] = high / 10; this.loud[n] = sum / BANDS; { let e = 0; for (let k = 2; k < 6; k++) e += this.mag[k] * this.mag[k]; this.bass[n] = Math.log1p(12 * Math.sqrt(e / 4)); } this.mid[n] = mean(this.band, n * BANDS + 14, n * BANDS + 22); this.frames++;
      }
      this.left = x.slice(at);
    }
    get seconds() { return this.began + this.frames / FPS; }

    // The beats: how fast, then the best path of beats through what was
    // heard (strong moments, evenly spaced).
    beats() {
      const n = this.frames; if (n < FPS * 3) return null; const on = new Float32Array(n);
      for (let i = 0; i < n; i++) { const a = Math.max(0, i - 24), b = Math.min(n, i + 25); on[i] = Math.max(0, this.flux[i] + 0.8 * this.low[i] - 1.02 * (mean(this.flux, a, b) + 0.8 * mean(this.low, a, b))); }
      const top = quantile(on, 0.97) || 1; for (let i = 0; i < n; i++) on[i] = Math.min(1.6, on[i] / top);
      const from = Math.round(FPS * 60 / 210), to = Math.round(FPS * 60 / 48), ac = new Float32Array(to * 4 + 2), use = Math.min(n, Math.round(FPS * 150)), s0 = Math.max(0, Math.floor((n - use) / 2));
      for (let lag = from; lag < ac.length && lag < use / 2; lag++) { let s = 0; for (let i = s0; i < s0 + use - lag; i++) s += on[i] * on[i + lag]; ac[lag] = s / (use - lag); }
      const at = (l) => { const i = Math.floor(l); return i + 1 < ac.length ? ac[i] + (ac[i + 1] - ac[i]) * (l - i) : 0; }, liking = (bpm) => Math.exp(-0.5 * (Math.log2(bpm / 118) / 0.8) ** 2), curve = [];
      for (let bpm = 54; bpm <= 204; bpm += 0.5) { const p = FPS * 60 / bpm; curve.push([(at(p) + 0.6 * at(p * 2) + 0.35 * at(p * 3) + 0.6 * at(p * 4) + 0.25 * at(p / 2)) * liking(bpm), bpm]); }
      // The likeliest speeds, each tried as an even grid over the whole song:
      // how much stronger the sound is on the grid than between.
      const peaks = curve.filter(([v], i) => i && i < curve.length - 1 && v >= curve[i - 1][0] && v > curve[i + 1][0]).sort((a, b) => b[0] - a[0]).slice(0, 5).map((x) => x[1]), tries = [];
      for (const p of peaks) for (const k of [1, 2, 0.5, 4 / 3, 3 / 4]) { const v = p * k; if (v >= 58 && v <= 200 && tries.every((t) => Math.abs(t / v - 1) > 0.012)) tries.push(v); }
      const fat = new Float32Array(n + 2); for (let i = 0; i < n; i++) fat[i] = Math.max(on[i], 0.75 * Math.max(on[i - 1] || 0, on[i + 1] || 0)); const base = mean(fat, 0, n);
      const grid = (bpm, step, fine) => { const p = FPS * 60 / bpm; let top = -1, best = 0; for (let ph = 0; ph < p; ph += fine) { let s = 0, c = 0; for (let x = ph; x < n; x += p * step) { s += fat[(x + 0.5) | 0]; c++; } if (s / c > top) { top = s / c; best = ph; } } return [top, best]; };
      let period = FPS * 0.5, even = null; { let top = -1, winner = 0; for (const t of tries) { let v = -1, b = t; for (let q = t * 0.985; q <= t * 1.015; q += t * Math.min(0.0012, 12 / n)) { const g = grid(q, 1, 2)[0]; if (g > v) { v = g; b = q; } } const [, ph] = grid(b, 1, 1), p = FPS * 60 / b, on3 = (k) => { let q = 0, c = 0; for (let x = ph + p * k; x < n; x += p) { q += fat[(x + 0.5) | 0]; c++; } return q / c - base; }; // halves belong to a beat, thirds mostly to another speed
          const full = (v - base + 0.35 * on3(0.5) - 0.55 * (on3(1 / 3) + on3(2 / 3))) * (0.5 + 0.5 * liking(t)); if (full > top) { top = full; winner = b; } }
        if (winner) { let v = -1; for (let q = winner * 0.9985; q <= winner * 1.0015; q += winner * Math.min(0.0002, 2 / n)) { const g = grid(q, 1, 1); if (g[0] > v) { v = g[0]; even = { bpm: q, at: g[1], on: g[0] }; } } period = FPS * 60 / even.bpm; } }
      const score = new Float32Array(n), prev = new Int32Array(n).fill(-1), tight = 640, lo = Math.round(period * 0.55), hi = Math.round(period * 1.9), cost = []; for (let d = lo; d <= hi; d++) cost.push(-tight * Math.log(d / period) ** 2 / 100);
      for (let i = 0; i < n; i++) { let b = -1e9, k = -1; for (let d = lo; d <= hi && d <= i; d++) { const v = score[i - d] + cost[d - lo]; if (v > b) { b = v; k = i - d; } } const o = on[i] + 0.4 * ((on[i - 1] || 0) + (on[i + 1] || 0)); if (k >= 0 && b > 0) { score[i] = o + b; prev[i] = k; } else score[i] = o; }
      let end = Math.max(0, n - Math.round(period * 1.1)); for (let i = end; i < n; i++) if (score[i] > score[end]) end = i; const path = []; for (let i = end; i >= 0; i = prev[i]) path.push(i); path.reverse(); if (path.length < 4) return null;
      // Each beat is put where the sound begins to rise; then the spacing is
      // smoothed, as people keep time better than single notes show.
      const beat = path.map((i) => i + 2.2), smoothOut = beat.map((v, i) => { const a = Math.max(0, i - 4), b = Math.min(beat.length - 1, i + 4), m = b - a + 1; let sx = 0, sy = 0, sxx = 0, sxy = 0; for (let k = a; k <= b; k++) { sx += k; sy += beat[k]; sxx += k * k; sxy += k * beat[k]; } const g = (m * sxy - sx * sy) / (m * sxx - sx * sx || 1); return (sy - g * sx) / m + g * i; });
      // Most songs are made to a steady clock: when an even grid fits about as
      // well as the beats followed one by one, it is the better guide, and it
      // holds through the quiet parts.
      const followed = path.reduce((a, i) => a + fat[i], 0) / path.length; if (even && even.on > 0.72 * followed && even.on > base * 1.25) { const p = FPS * 60 / even.bpm; smoothOut.length = 0; for (let x = even.at; x < n; x += p) smoothOut.push(x + 2.2); }
      const step = (smoothOut[smoothOut.length - 1] - smoothOut[0]) / (smoothOut.length - 1); while (smoothOut[0] > step * 0.6) smoothOut.unshift(smoothOut[0] - step);
      let on1 = 0, off1 = 0; for (let i = 1; i < smoothOut.length; i++) { const a = Math.round(smoothOut[i]), m = Math.round((smoothOut[i] + smoothOut[i - 1]) / 2); on1 += Math.max(on[a - 1] || 0, on[a] || 0, on[a + 1] || 0); off1 += Math.max(on[m - 1] || 0, on[m] || 0, on[m + 1] || 0); }
      return { times: smoothOut.map((f) => this.began + f / FPS), frames: smoothOut, bpm: FPS * 60 / step, sure: clamp((on1 - off1) / (on1 + off1 + 1e-6) * 2.2, 0, 1) };
    }

    // The whole reading: beats, bars, strength, sections, and its mood.
    read() {
      const n = this.frames, b = this.beats(); if (!b) return null; const B = b.frames, m = B.length - 1, F0 = (i) => clamp(Math.round(B[i]), 0, n - 1);
      const loud = [], bass = [], hit = [], busy = [], air = [], chroma = [], tone = [];
      for (let i = 0; i < m; i++) { const a = F0(i), z = Math.max(a + 1, F0(i + 1)); loud.push(mean(this.loud, a, z)); bass.push(mean(this.bass, a, z)); air.push(mean(this.mid, a, z)); busy.push(mean(this.flux, a, z)); hit.push(Math.max(this.low[a - 1] || 0, this.low[a], this.low[a + 1] || 0, this.low[a + 2] || 0)); const c = new Float32Array(12), t = new Float32Array(BANDS); for (let f = a; f < z; f++) { for (let k = 0; k < 12; k++) c[k] += this.note[f * 12 + k]; for (let k = 0; k < BANDS; k++) t[k] += this.band[f * BANDS + k]; } const cl = Math.hypot(...c) || 1; chroma.push(c.map((v) => v / cl)); tone.push(t.map((v) => v / (z - a))); }
      // The first beat of a bar: where the chords change and the low end lands.
      let phase = 0, top = -1e9; for (let p = 0; p < 4; p++) { let s = 0, c = 0; for (let i = p; i < m; i += 4) { if (i) { let d = 0; for (let k = 0; k < 12; k++) d += chroma[i][k] * chroma[i - 1][k]; s += 1.6 * (1 - d); } s += 0.5 * hit[i] + 0.3 * Math.max(0, loud[i] - (loud[i - 1] || loud[i])); c++; } s /= c || 1; if (s > top) { top = s; phase = p; } }
      const bars = []; for (let i = phase; i + 4 <= m; i += 4) bars.push(i); if (phase > 1) bars.unshift(phase - 4 < 0 ? 0 : phase - 4); if (!bars.length) bars.push(0);
      const lo = quantile(loud, 0.06), hi = quantile(loud, 0.95), L = (v) => clamp((v - lo) / (hi - lo || 1), 0, 1), blo = quantile(bass, 0.06), bhi = quantile(bass, 0.95), BL = (v) => clamp((v - blo) / (bhi - blo || 1), 0, 1), flat = hi - lo < 0.18;
      const bar = bars.map((s, i) => { const e = bars[i + 1] || Math.min(m, s + 4), at = (a) => mean(a, s, e); return { beat: s, end: e, loud: flat ? 0.55 : L(at(loud)), bass: flat ? 0.55 : BL(at(bass)), busy: at(busy), air: at(air), tone: tone.slice(s, e).reduce((x, y) => x.map((v, k) => v + y[k] / (e - s)), new Float32Array(BANDS)), chroma: chroma.slice(s, e).reduce((x, y) => x.map((v, k) => v + y[k] / (e - s)), new Float32Array(12)) }; });
      const by = quantile(bar.map((x) => x.busy), 0.95) || 1; for (const x of bar) { x.busy = clamp(x.busy / by, 0, 1); x.power = clamp(0.5 * x.loud + 0.35 * x.bass + 0.15 * x.busy, 0, 1); }
      // Where it changes: how different the four bars after are from the four
      // before, picked on bars that keep phrases in fours.
      const gap = (i, w) => { const a = Math.max(0, i - w), z = Math.min(bar.length, i + w); if (i - a < 1 || z - i < 1) return 0; const avg = (s, e, key, k) => { let v = 0; for (let j = s; j < e; j++) v += bar[j][key][k]; return v / (e - s); }; let d = 0; for (let k = 0; k < BANDS; k++) d += Math.abs(avg(a, i, "tone", k) - avg(i, z, "tone", k)) / BANDS; let c = 0; for (let k = 0; k < 12; k++) c += Math.abs(avg(a, i, "chroma", k) - avg(i, z, "chroma", k)) / 12; const p = (s, e) => { let v = 0; for (let j = s; j < e; j++) v += bar[j].power; return v / (e - s); }; return d * 1.1 + c * 1.5 + Math.abs(p(a, i) - p(i, z)) * 1.4; };
      const news = bar.map((_, i) => 0.6 * gap(i, 4) + 0.4 * gap(i, 2)), limit = quantile(news, 0.55), cuts = [0]; const order = news.map((v, i) => [v, i]).filter(([v, i]) => i > 1 && i < bar.length - 1 && v > limit && v >= (news[i - 1] || 0) && v >= (news[i + 1] || 0)).sort((x, y) => y[0] - x[0]);
      const lead = order.length ? order[0][1] : 0; for (const o of order) { const d = Math.abs(o[1] - lead); o[0] *= d % 4 === 0 ? 1.25 : d % 2 === 0 ? 1 : 0.7; } order.sort((x, y) => y[0] - x[0]);
      // Where the low end comes back in is where a drop lands, to the bar.
      const jump = bar.map((_, i) => (i < 1 || i > bar.length - 2 ? 0 : (bar[i].bass + bar[i + 1].bass) / 2 - (i > 1 ? (bar[i - 1].bass + bar[i - 2].bass) / 2 : bar[0].bass)));
      jump.map((v, i) => [v, i]).filter(([v, i]) => v > 0.28 && bar[i].bass - bar[i - 1].bass > 0.2 && v >= (jump[i - 1] || 0) && v >= (jump[i + 1] || 0)).sort((x, y) => y[0] - x[0]).forEach(([, i]) => { if (cuts.every((c) => Math.abs(c - i) >= 2)) cuts.push(i); });
      for (const [v, i] of order) if (v > 0.16 && cuts.every((c) => Math.abs(c - i) >= 4) && cuts.length < 22) cuts.push(i); cuts.sort((x, y) => x - y);
      let parts = cuts.map((s, i) => { const e = cuts[i + 1] || bar.length, list = bar.slice(s, e), avg = (k) => list.reduce((x, y) => x + y[k], 0) / list.length; return { from: s, to: e, power: avg("power"), bass: avg("bass"), loud: avg("loud"), busy: avg("busy"), rise: list.length > 2 ? (list.slice(-Math.ceil(list.length / 3)).reduce((x, y) => x + y.air + y.busy, 0) / Math.ceil(list.length / 3)) - (list.slice(0, Math.ceil(list.length / 3)).reduce((x, y) => x + y.air + y.busy, 0) / Math.ceil(list.length / 3)) : 0 }; });
      const strong = quantile(parts.map((p) => p.power), 0.8), weak = quantile(parts.map((p) => p.power), 0.25), spread = strong - weak;
      parts.forEach((p, i) => { const next = parts[i + 1], prev = parts[i - 1], length = p.to - p.from; p.kind = p.power >= strong - spread * 0.22 && (spread > 0.08 || i > 0) ? "chorus" : p.power <= weak + spread * 0.12 && i > 0 && i < parts.length - 1 && spread > 0.1 ? "break" : "verse";
        if (next && next.power - p.power > 0.16 && next.bass - p.bass > 0.1 && length <= 9 && p.kind !== "chorus" && i > 0 && p.rise > 0.05) p.kind = "build"; if (i === 0 && p.kind !== "chorus" && length <= 12) p.kind = "intro"; if (i === parts.length - 1 && i > 1 && p.power < strong - 0.12) p.kind = "outro"; p.drop = p.kind === "chorus" && !!prev && p.power - prev.power > 0.15 && p.bass - prev.bass > 0.1; });
      // Every drop has a run-up: the last bars before it, where cuts quicken.
      parts = parts.flatMap((p, i) => { const next = parts[i + 1], length = p.to - p.from; if (!next || !next.drop || length < 4) return [p]; const up = Math.min(4, length >> 1), quiet = p.kind === "build" ? (p.power < weak + spread * 0.25 ? "break" : "verse") : p.kind; return [{ ...p, kind: quiet, to: p.to - up }, { ...p, kind: "build", from: p.to - up, drop: false }]; });
      const T = (barIndex) => (barIndex < bar.length ? b.times[bar[barIndex].beat] : b.times[bar[bar.length - 1].end] || this.seconds);
      parts = parts.map((p) => ({ kind: p.kind, drop: !!p.drop, power: p.power, rise: p.rise, from: p.from === 0 ? this.began : T(p.from), to: Math.min(T(p.to), this.seconds) }));
      // Major or minor, bright or dark.
      const all = new Float32Array(12); for (const c of chroma) for (let k = 0; k < 12; k++) all[k] += c[k]; const MAJ = [6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88], MIN = [6.33, 2.68, 3.52, 5.38, 2.6, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17], fit = (P, r) => { let ma = 0, mp = 0; for (let k = 0; k < 12; k++) { ma += all[k] / 12; mp += P[k] / 12; } let s = 0, a = 0, z = 0; for (let k = 0; k < 12; k++) { const x = all[(k + r) % 12] - ma, y = P[k] - mp; s += x * y; a += x * x; z += y * y; } return s / Math.sqrt(a * z || 1); }; let major = -1, minor = -1; for (let r = 0; r < 12; r++) { major = Math.max(major, fit(MAJ, r)); minor = Math.max(minor, fit(MIN, r)); }
      const bright = clamp((mean(this.mid, 0, n) / (mean(this.loud, 0, n) || 1) - 0.45) / 0.6, 0, 1), steady = clamp(quantile(hit, 0.6) / (quantile(hit, 0.95) || 1), 0, 1), force = clamp(0.35 * steady + 0.35 * clamp((b.bpm - 70) / 80, 0, 1) + 0.3 * clamp(mean(this.flux, 0, n) / 0.28, 0, 1), 0, 1);
      return { bpm: b.bpm, sure: b.sure, beats: b.times, bars: bar.map((x) => ({ at: b.times[x.beat], beat: x.beat, power: x.power, bass: x.bass })), parts, mood: { major: major > minor + 0.01, bright, force }, heardTo: this.seconds, began: this.began };
    }
    // How hard the kick, the snare and the whole song land, frame by frame.
    curves() { const n = this.frames, k = new Float32Array(n), s = new Float32Array(n), e = new Float32Array(n), kt = quantile(this.low.subarray(0, n), 0.985) || 1, st = quantile(this.high.subarray(0, n), 0.985) || 1, lo = quantile(this.loud.subarray(0, n), 0.05), hi = quantile(this.loud.subarray(0, n), 0.95); let a = 0, b = 0, c = 0; for (let i = 0; i < n; i++) { a = Math.max(a * 0.93, clamp((this.low[i] / kt - 0.22) * 1.3, 0, 1)); b = Math.max(b * 0.9, clamp((this.high[i] / st - 0.25) * 1.3, 0, 1)); c += (clamp((this.loud[i] - lo) / (hi - lo || 1), 0, 1) - c) * 0.05; k[i] = a; s[i] = b; e[i] = c; } return { fps: FPS, began: this.began, kick: k, snare: s, energy: e }; }
  }

  /* What everything drawn asks of the song: which beat it is at T, how hard
     the drum just landed. Before anything is heard, and past what has been
     heard, it keeps the time it knows. */
  class Song {
    constructor(guess = 110) { this.bpm = guess; this.read = null; this.curve = null; this.anchor = 0; this.beat0 = 0; }
    learn(read, curve) { if (read) { this.unsure = false; this.read = read; this.bpm = read.bpm; this.offset = read.bars.length ? read.bars[0].beat % 4 : 0; } if (curve) this.curve = curve; }
    // Nothing heard: the shape most songs have, over this one's length, so
    // the film still moves from part to part. No beat is claimed.
    suppose(seconds, from = 0) {
      const long = seconds > 40 ? seconds : 210, step = 60 / this.bpm, n = Math.ceil(long / step), kinds = [["intro", 0.07, 0.3], ["verse", 0.17, 0.45], ["chorus", 0.14, 0.75], ["verse", 0.16, 0.5], ["chorus", 0.15, 0.8], ["break", 0.1, 0.3], ["chorus", 0.15, 0.9], ["outro", 0.06, 0.3]]; let at = 0;
      const parts = kinds.map(([kind, share, power]) => { const to = Math.min(n, at + Math.max(8, Math.round(n * share / 8) * 8)), p = { kind, drop: false, power, rise: 0, from: at * step, to: to * step }; at = to; return p; }).filter((p) => p.to > p.from); parts[parts.length - 1].to = long; void from;
      this.read = { bpm: this.bpm, sure: 0, beats: Array.from({ length: n + 1 }, (_, i) => i * step), bars: Array.from({ length: n >> 2 }, (_, i) => ({ at: i * 4 * step, beat: i * 4, power: 0.5, bass: 0.5 })), parts, mood: { major: true, bright: 0.5, force: 0.45 }, heardTo: long, began: 0 }; this.offset = 0; this.curve = null; this.unsure = true; return this;
    }
    beatAt(t) { const b = this.read && this.read.beats; if (!b || b.length < 2) return (t - this.anchor) * this.bpm / 60; const o = this.offset || 0; if (t <= b[0]) return (t - b[0]) / (b[1] - b[0]) - o; const n = b.length - 1; if (t >= b[n]) return n + (t - b[n]) * this.bpm / 60 - o; let lo = 0, hi = n; while (hi - lo > 1) { const m = (lo + hi) >> 1; if (b[m] <= t) lo = m; else hi = m; } return lo + (t - b[lo]) / (b[hi] - b[lo]) - o; }
    timeOf(beat) { const b = this.read && this.read.beats; if (!b || b.length < 2) return this.anchor + beat * 60 / this.bpm; const i = beat + (this.offset || 0), n = b.length - 1; if (i <= 0) return b[0] + i * (b[1] - b[0]); if (i >= n) return b[n] + (i - n) * 60 / this.bpm; const k = Math.floor(i); return b[k] + (b[k + 1] - b[k]) * (i - k); }
    from(name, t) { const c = this.curve; if (!c) return null; const i = (t - c.began) * c.fps; if (i < 0 || i >= c[name].length - 1) return null; const k = Math.floor(i); return c[name][k] + (c[name][k + 1] - c[name][k]) * (i - k); }
    kick(t) { if (this.unsure) return 0; const v = this.from("kick", t); if (v !== null) return v; const b = this.beatAt(t); return 0.7 * Math.exp(-(b - Math.floor(b)) * 4.5); }
    snare(t) { if (this.unsure) return 0; const v = this.from("snare", t); if (v !== null) return v; const b = this.beatAt(t) / 2 + 0.5; return 0.55 * Math.exp(-(b - Math.floor(b)) * 9); }
    energy(t) { const v = this.from("energy", t); return v === null ? 0.55 : v; }
    part(t) { const p = this.read && this.read.parts; return p ? p.find((x) => t < x.to) || p[p.length - 1] : null; }
  }

  // The reading made small enough to hand to the director (Flash's model):
  // when each part starts and how strong it is. No words, no sound.
  function notes(read) { const c = (s) => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, "0")}`; return { bpm: Math.round(read.bpm), key: read.mood.major ? "major" : "minor", bright: +read.mood.bright.toFixed(2), force: +read.mood.force.toFixed(2), parts: read.parts.map((p) => ({ kind: p.drop ? "drop" : p.kind, from: c(p.from), to: c(p.to), at: +p.from.toFixed(1), power: +p.power.toFixed(2) })) }; }
  Object.assign(F, { Ear, Song, songNotes: notes, EAR_RATE: RATE });

  // Run as a worker, it hears off to the side, so the picture never waits.
  if (typeof window === "undefined" && typeof importScripts === "function") {
    let ear = null, due = 0; root.onmessage = (e) => { const m = e.data; if (m.start !== undefined) { ear = new Ear(); ear.began = m.start || 0; due = 0; return; } if (!ear) return; if (m.sound) { const x = new Float32Array(m.sound.length); for (let i = 0; i < x.length; i++) x[i] = m.sound[i] / 32768; ear.push(x); } const had = ear.frames / FPS; if (m.end || had >= due) { const read = ear.read(); due = had < 40 ? had + 8 : had * 1.5; if (read) root.postMessage({ read, curve: ear.curves(), end: !!m.end }); else if (m.end) root.postMessage({ end: true }); } };
  }
})(typeof window === "undefined" ? globalThis : window);
