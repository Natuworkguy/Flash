/* The set and the camera crew: puts a place, the people and the weather
   together for one moment of a shot, and moves the camera the way the
   shot is called ("track", "close", "crane"). Everything follows from the
   song's time alone, so any moment can be drawn twice and match. */
(function (root) {
  "use strict";
  const F = root.FlashFilm, { V, M, clamp, mix, smooth, rng, noise, TAU } = F;

  // Who is in it. One strong colour on the lead, so they are the same
  // person in every place, however small in the frame.
  const CAST = {
    coat: { coat: "long", hair: "short", top: [0.19, 0.017, 0.014], legs: [0.02, 0.022, 0.03], shoes: [0.015, 0.013, 0.012] },
    dress: { coat: "dress", hair: "long", slim: true, top: [0.5, 0.33, 0.05], legs: [0.16, 0.09, 0.06], shoes: [0.03, 0.02, 0.015], hairColour: [0.03, 0.018, 0.012] },
    hood: { coat: "jacket", hood: true, top: [0.36, 0.2, 0.018], legs: [0.02, 0.022, 0.032], shoes: [0.3, 0.3, 0.3] },
    hat: { coat: "long", hat: true, hair: "none", top: [0.032, 0.032, 0.036], legs: [0.02, 0.02, 0.022], hatColour: [0.03, 0.028, 0.028], scarf: true, accent: [0.5, 0.035, 0.025] },
    bun: { coat: "long", hair: "bun", slim: true, top: [0.025, 0.09, 0.1], legs: [0.02, 0.02, 0.02], scarf: true, accent: [0.55, 0.42, 0.3] },
    white: { coat: "jacket", hair: "short", top: [0.42, 0.41, 0.4], legs: [0.05, 0.06, 0.09], shoes: [0.3, 0.3, 0.3] },
    slip: { coat: "dress", hair: "bun", slim: true, top: [0.33, 0.02, 0.05], legs: [0.18, 0.1, 0.07], shoes: [0.02, 0.02, 0.02] },
  };
  const ACCENTS = { ember: [1, 0.3, 0.07], rose: [1, 0.12, 0.3], ice: [0.35, 0.65, 1], gold: [1, 0.62, 0.18], teal: [0.08, 0.8, 0.75], violet: [0.55, 0.25, 1], white: [1, 0.9, 0.8] };

  // Slow, small wandering, as a camera held by a person has.
  const hand = (t, seed, k) => [(noise(t * 0.55 + seed, 1.3) - 0.5) * k + (noise(t * 1.9 + seed, 4.1) - 0.5) * k * 0.3, (noise(t * 0.5 + seed, 7.7) - 0.5) * k + (noise(t * 2.1 + seed, 9.4) - 0.5) * k * 0.3];
  const deg = Math.PI / 180;

  // The shots. S is where the person is (their feet), W what is ahead and
  // round them, U how far through the shot (0 to 1), D seconds into it.
  const SHOTS = {
    wide: (S, W, u, d, q) => { const s = q.side, x = s * W.half * 0.92; return { eye: [x, 0.9 + 0.35 * u, S.z0 + 17 + q.k * 6 - d * 0.35], at: [S.p[0] * 0.5 - s * 0.6, 1.55, S.z0 + 4 + q.k], fov: 27, focus: "S", open: 0.25, shake: 0.35 }; },
    beyond: (S, W, u, d, q) => ({ eye: [S.p[0] + q.side * (0.9 + q.k * 0.5), 1.05 + 0.25 * u, S.p[2] - 6.4 + 0.5 * u], at: [S.p[0] - q.side * 0.35, 2.0 + 0.7 * u, S.p[2] + 12], fov: 38, focus: "S", open: 0.3, shake: 0.5 }),
    track: (S, W, u, d, q) => { const x = q.side * Math.min(W.half, 4.2); return { eye: [x, 1.2, S.p[2] + 0.7 - 1.4 * u], at: [S.p[0], 1.12, S.p[2] + 0.55 * (1 - 2 * u) * 0.5], fov: 33, focus: "S", open: 0.55, shake: 0.45 }; },
    far: (S, W, u, d, q) => ({ eye: [q.side * W.half * 0.8, 1.7, S.z0 + 34 + q.k * 10], at: [S.p[0], 1.5, S.p[2]], fov: 10.5, focus: "S", open: 0.95, shake: 0.18 }),
    follow: (S, W, u, d, q) => ({ eye: [S.p[0] + q.side * 0.42, 1.62, S.p[2] - 2.3 + 0.3 * u], at: [S.p[0] - q.side * 0.16, 1.5, S.p[2] + 3], fov: 42, focus: "S", open: 0.6, shake: 1.1 }),
    lead: (S, W, u, d, q) => ({ eye: [S.p[0] + q.side * 0.5, 1.4, S.p[2] + 3.1 - 0.4 * u], at: [S.p[0], 1.34, S.p[2]], fov: 31, focus: "S", open: 0.8, shake: 0.9 }),
    close: (S, W, u, d, q) => { const a = (q.k < 0.25 ? 58 : q.k < 0.6 ? 92 : 122) * deg * q.side, r = 1.5 - 0.12 * u; return { eye: [S.head[0] + Math.sin(a) * r, S.head[1] + 0.02, S.head[2] + Math.cos(a) * r], at: [S.head[0], S.head[1] + 0.015, S.head[2] + 0.04], fov: 23, focus: "head", open: 1.0, shake: 0.35, turn: S.yaw }; },
    behind: (S, W, u, d, q) => { const a = (180 - q.side * 24) * deg, r = 1.35 - 0.1 * u; return { eye: [S.head[0] + Math.sin(a) * r, S.head[1] + 0.05, S.head[2] + Math.cos(a) * r], at: [S.head[0] + q.side * 0.18, S.head[1] + 0.02, S.head[2]], fov: 30, focus: "head", open: 1.0, shake: 0.6, turn: S.yaw }; },
    low: (S, W, u, d, q) => ({ eye: [S.p[0] + q.side * 0.75, 0.22, S.z0 + S.go * 0.55 + 1.6], at: [S.p[0] * 0.5, 1.5, S.p[2] * 0.35 + (S.z0 + S.go * 0.55) * 0.65], fov: 54, focus: "S", open: 0.35, shake: 0.4 }),
    feet: (S, W, u, d, q) => ({ eye: [S.p[0] + q.side * 1.25, 0.2, S.p[2] + 0.55 - 0.3 * u], at: [S.p[0], 0.2, S.p[2] + 0.1], fov: 30, focus: "feet", open: 1.0, shake: 0.5 }),
    top: (S, W, u, d, q) => { const h = Math.min(W.high || 9, W.ceiling ? W.ceiling - 0.4 : 99, 13) + (W.ceiling ? 0 : 2.5 * u), a = q.side * (0.25 + 0.35 * u); return { eye: [S.p[0] * 0.6, h, S.p[2] + 0.6], at: [S.p[0] * 0.6, 0, S.p[2] + 0.55], up: [Math.sin(a), 0, Math.cos(a)], fov: 44, focus: "S", open: 0.2, shake: 0.2 }; },
    crane: (S, W, u, d, q) => { const e = smooth(0, 1, u), h = Math.min(W.high || 6, W.ceiling || 99, 6.5); return { eye: [S.p[0] + q.side * 1.2, mix(1.1, h, e), S.p[2] - mix(4.5, 15, e)], at: [S.p[0], mix(1.5, 0.6, e), S.p[2] + mix(6, 17, e)], fov: 50, focus: "S", open: 0.25, shake: 0.25 }; },
    push: (S, W, u, d, q) => { const e = smooth(-0.1, 1.05, u); return { eye: [S.p[0] + q.side * mix(0.7, 0.35, e), 1.42, S.p[2] + mix(7.5, 2.5, e)], at: [S.p[0], 1.4, S.p[2]], fov: 30, focus: "S", open: 0.7, shake: 0.35 }; },
    orbit: (S, W, u, d, q) => { const a = (q.k * 360 + q.side * (150 * u)) * deg, r = Math.min(W.half * 0.95, 3.1); return { eye: [S.p[0] + Math.sin(a) * r, 0.95, S.p[2] + Math.cos(a) * r], at: [S.p[0], 1.28, S.p[2]], fov: 42, focus: "S", open: 0.6, shake: 0.4 }; },
    drive: (S, W, u, d, q) => ({ eye: [q.side * W.half * 0.25, 1.1 + q.k * 1.2, S.drive], at: [q.side * W.half * 0.1, 1.5 + q.k * 0.7, S.drive + 16], fov: 58, focus: 24, open: 0.12, shake: 0.5 }),
    ground: (S, W, u, d, q) => ({ eye: [q.side * Math.min(1.6, W.half * 0.5), 0.13, S.z0 - 7 + 0.25 * d], at: [S.p[0] * 0.4, 1.05, S.p[2] + 3], fov: 35, focus: "S", open: 0.55, shake: 0.12 }),
    empty: (S, W, u, d, q) => ({ eye: [q.side * W.half * 0.7, 1.5 + 1.0 * u, S.z0 - 9 + 0.4 * d], at: [0, 2.6 + 0.5 * u, S.z0 + 26], fov: 41, focus: 22, open: 0.1, shake: 0.2 }),
    sky: (S, W, u, d, q) => { const e = smooth(0, 1, u); return { eye: [S.p[0] + q.side * 0.9, 0.85, S.p[2] - 5.2], at: [S.p[0], mix(1.9, 7.5, e), S.p[2] + 9], fov: 44, focus: "S", open: 0.2, shake: 0.2 }; },
    car: (S, W, u, d, q) => { const c = S.car; return q.k < 0.34 ? { eye: [c[0] + q.side * 4.4, 0.75, c[2] + 5.2 - 2.5 * u], at: [c[0], 0.85, c[2]], fov: 34, focus: 6, open: 0.35, shake: 0.6 } : q.k < 0.67 ? { eye: [c[0] + 0.5 * q.side, 1.5, c[2] - 7.5 + u], at: [c[0], 1.1, c[2] + 12], fov: 40, focus: 7, open: 0.3, shake: 0.6 } : { eye: [c[0] + q.side * 3.4, 0.55, c[2] - 0.6 + 1.5 * u], at: [c[0], 0.78, c[2] + 0.4], fov: 40, focus: 3.4, open: 0.4, shake: 0.8 }; },
    // On a stage or in a room, where the person stays put.
    crowd: (S, W, u, d, q) => ({ eye: [q.side * (1 + 3 * q.k) + d * 0.18 * q.side, 1.78 + 0.25 * q.k, 7.5 - 9 * q.k + 0.35 * d], at: [0, 3.3, 20], fov: 42, focus: 19, open: 0.35, shake: 0.7 }),
    stage: (S, W, u, d, q) => ({ eye: [q.side * (2.4 - 1.2 * u), 1.75, 12.6], at: [0, 2.35, 18.4], fov: 42, focus: "S", open: 0.4, shake: 0.6 }),
    back: (S, W, u, d, q) => ({ eye: [q.side * 1.5, 3.0, 21.6 - 0.4 * d * 0.4], at: [-q.side * 0.6, 2.2, 6], fov: 46, focus: "S", open: 0.4, shake: 0.6 }),
    fly: (S, W, u, d, q) => ({ eye: [q.side * mix(8, 3, u), mix(5.6, 4.2, u), mix(-9, 5, u)], at: [0, 2.6, 18], fov: 46, focus: 18, open: 0.15, shake: 0.25 }),
    corner: (S, W, u, d, q) => ({ eye: [2.45 - 0.35 * u, 1.35, -2.75 + 0.35 * u], at: [-1.2, 1.12, 0.7], fov: 47, focus: "S", open: 0.4, shake: 0.18 }),
    window: (S, W, u, d, q) => ({ eye: [-0.15 - 0.25 * u, 1.45, -0.9 * q.side + 0.45], at: [-2.2, 1.42, 0.45], fov: 40, focus: "S", open: 0.7, shake: 0.25 }),
    desk: (S, W, u, d, q) => ({ eye: [-1.15, 1.18, -2.35 + 0.1 * u], at: [-2.1, 0.86, -2.98], fov: 33, focus: 1.1, open: 1.0, shake: 0.2 }),
    bed: (S, W, u, d, q) => ({ eye: [-1.7 + 0.3 * u, 0.95, -1.2], at: [1.1, 0.95, 1.2], fov: 40, focus: "S", open: 0.6, shake: 0.2 }),
  };
  const STILL = new Set(["crowd", "stage", "back", "fly", "corner", "window", "desk", "bed"]);

  // A place as plain numbers: what the crew builds, and hands over.
  function makeSet({ place, seed, accent, recipe, crowdStep }) {
    const about = F.PLACES[place] || (recipe ? F.fromRecipe(recipe) : F.PLACES.street), r = rng(F.hashText(place) ^ ((seed || 0) * 7919 + 13)), b = about.build(r, { accent: ACCENTS[accent] }), shapes = [], geos = b.geos.map((x) => ({ ...x.geo.done(), flat: x.flat, under: x.under }));
    const things = b.things.map((t) => { let i = shapes.indexOf(t.shape); if (i < 0) i = shapes.push(t.shape) - 1; return { shape: i, matrix: t.matrix }; });
    if (b.crowd) { const p = F.person({ step: crowdStep || 0.045, hair: "short", mitts: true }), g = new F.Geo(p.points + 8); g.paint([0.02, 0.02, 0.025], F.MAT.cloth); // their arms up
      const up = F.bend({ armL: [-2.75, 0, 0.22], armR: [-2.6, 0, -0.18], foreL: [-0.35, 0, -0.1], foreR: [-0.5, 0, 0.1], head: [-0.12, 0, 0] }, [0, 0, 0], 0), B = (i) => up.subarray(i * 16, i * 16 + 16), d = p.data;
      for (let i = 0; i < p.points; i++) { const o = i * 14, q = [d[o], d[o + 1], d[o + 2]], n = [d[o + 3], d[o + 4], d[o + 5]], w = d[o + 12], x = V.mix(M.point(B(d[o + 11]), q), M.point(B(d[o + 10]), q), w), m = V.mix(M.dir(B(d[o + 11]), n), M.dir(B(d[o + 10]), n), w); g.v(...x, ...m); }
      for (let i = 0; i < p.count; i += 3) g.tri(p.index[i], p.index[i + 1], p.index[i + 2]); geos.push({ ...g.done(), spots: b.crowd }); }
    const rest = { ...b, drive: !!about.drive, inside: !!about.inside }; delete rest.geos; delete rest.things; delete rest.crowd; return { geos, shapes, things, about: rest };
  }
  const makeBody = (name, step) => F.person({ ...(CAST[name] || CAST.coat), step });

  class Stage {
    constructor(engine, { people = "coat", other = "white", step = 0.0165, crowdStep = 0.045 } = {}) { this.engine = engine; this.sets = new Map(); this.built = new Map(); this.asked = new Set(); this.crew = null; this.room = 4; this.step = step; this.crowdStep = crowdStep; this.bodies = new Map(); this.cast = { lead: people, other }; this.recipes = {}; }
    body(name) { if (!this.bodies.has(name)) this.bodies.set(name, this.engine.mesh(makeBody(name, this.step))); return this.bodies.get(name); }
    key(shot) { return `${shot.place}/${shot.seed || 0}`; }
    // A place ahead of its first shot. With a crew it is built off to the side
    // (want) and is null here until it arrives; without one, it's built now.
    prepare(shot) {
      const key = this.key(shot), had = this.sets.get(key); if (had) { this.sets.delete(key); this.sets.set(key, had); return had; }
      const raw = this.built.get(key) || F.makeSet(this.order(shot)), E = this.engine; this.built.delete(key);
      const meshes = raw.geos.map((x) => Object.assign(E.mesh(x, x.spots), { flat: x.flat, under: x.under })), shapes = raw.shapes.map((x) => E.mesh(x));
      const set = { ...raw.about, name: shot.place, height: F.LAND[shot.place], meshes, things: raw.things.map((t) => ({ mesh: shapes[t.shape], matrix: t.matrix })), owned: [...meshes, ...shapes] };
      this.sets.set(key, set); while (this.sets.size > this.room) { const [old, gone] = this.sets.entries().next().value; for (const m of gone.owned) E.free(m); this.sets.delete(old); }
      return set;
    }
    order(shot) { return { key: this.key(shot), place: shot.place, seed: shot.seed || 0, accent: shot.accent, recipe: F.PLACES[shot.place] ? null : this.recipes[shot.place] || null, crowdStep: this.crowdStep }; }
    // Whether SHOT can be drawn this moment, without stopping to build.
    has(shot) { return this.sets.has(this.key(shot)) || this.built.has(this.key(shot)) || !this.crew; }
    // Who is in it, and whether they are ready.
    lead(shot) { return shot.people ? shot.people[0] : this.cast.lead; }
    other(shot) { return shot.people ? shot.people[1] : this.cast.other; }
    who(shot) { return shot.cast === "none" ? [] : shot.cast === "both" ? [this.lead(shot), this.other(shot)] : [shot.cast === "other" ? this.other(shot) : this.lead(shot)]; }
    hasPeople(shot) { return !this.crew || this.who(shot).every((name) => this.bodies.has(name)); }
    // Asks the crew for a place or a person not built yet. True if it did.
    want(shot) { const key = this.key(shot); if (!this.crew || this.sets.has(key) || this.built.has(key) || this.asked.has(key)) return false; this.asked.add(key); this.crew.postMessage({ set: this.order(shot) }); return true; }
    wantBody(name) { const key = `body ${name}`; if (!this.crew || this.bodies.has(name) || this.asked.has(key)) return false; this.asked.add(key); this.crew.postMessage({ body: name, step: this.step }); return true; }
    arrived(m) { if (m.set) { this.asked.delete(m.key); this.built.set(m.key, m.set); while (this.built.size > 3) this.built.delete(this.built.keys().next().value); } if (m.body) { this.asked.delete(`body ${m.body}`); if (!this.bodies.has(m.body)) this.bodies.set(m.body, this.engine.mesh(m.skin)); } }
    extra(name, make) { this.extras = this.extras || {}; return this.extras[name] || (this.extras[name] = this.engine.mesh(make())); }

    // Everything in SHOT at song time T. SONG says where the beat is.
    moment(shot, t, song, { plain = false } = {}) {
      const set = this.prepare(shot), E = this.engine, d = t - shot.from, long = Math.max(0.1, shot.to - shot.from), u = clamp(d / long, 0, 1), beats = song.beatAt(t), b0 = song.beatAt(shot.from), bpm = song.bpm || 110, slow = shot.pace || 1;
      const r = rng((shot.n || 0) * 101 + (shot.seed || 0) + 5), q = { side: shot.side || (r.yes(0.5) ? 1 : -1), k: shot.k === undefined ? r() : shot.k }; if (set.side) q.side = set.side * (["track", "wide", "far"].includes(shot.cam) ? 1 : q.side);
      const move = shot.move || (set.stand ? (set.rig ? "dance" : "stand") : "walk"), run = move === "run", want = run ? 168 : 106, rate = [0.25, 0.5, 1, 2].reduce((a, b) => (Math.abs(Math.log(bpm * b * slow / want)) < Math.abs(Math.log(bpm * a * slow / want)) ? b : a)), going = (move === "walk" || run) && !set.stand, stride = run ? 1.32 : 0.7;
      const [r0, r1] = set.roam, span = Math.max(1, r1 - r0), z0 = set.stand ? set.stand[2] : r0 + (((shot.start || 0) % 1) + 1) % 1 * span * 0.8, go = going ? (beats - b0) * rate * stride : 0, z = z0 + go, x0 = set.stand ? set.stand[0] : 0, high = set.height || (() => 0), y = set.stand ? set.stand[1] : high(x0, z);
      const S = { z0, go: going ? (song.beatAt(shot.to) - b0) * rate * stride : 0, p: [x0, y, z], yaw: set.face || 0 };
      const steps = beats * rate, people = [], done = (shot.done || 0) + u, T = t * slow;
      const pose = (m, who) => { const k = 0.5 + 0.5 * (shot.energy || 0.5); if (m === "walk") return F.MOVES.walk(steps, 0.8 + 0.4 * (shot.energy || 0.5), { pockets: who === "lead" && shot.pockets, nod: shot.nod || 0 }); if (m === "run") return F.MOVES.run(steps); if (m === "dance") return F.MOVES.dance(beats * (bpm > 150 ? 0.5 : 1), k); if (m === "sit") return F.MOVES.sit(T, 0, { seat: set.bed ? 0.72 : 0.55 }); if (m === "open") return F.MOVES.open(clamp(u * 1.6, 0, 1)); if (m === "reach") return F.MOVES.reach(clamp(u * 1.6, 0, 1)); return F.MOVES.stand(T, 0, { pockets: shot.pockets, nod: shot.nod === undefined ? 0 : shot.nod, look: 0.25 * Math.sin(T * 0.4) }); };
      const has = shot.cast === undefined ? "lead" : shot.cast;
      if (has !== "none") {
        let p = S.p, yaw = S.yaw; if (move === "sit" && set.bed) { p = [set.bed[0], 0, set.bed[2] + 0.3]; yaw = -Math.PI / 2; S.p = p; S.yaw = yaw; }
        const bones = F.bend(pose(move, "lead"), p, yaw); S.head = V.add(bones.joints.head, [0, 0.09, 0]); people.push({ mesh: this.body(has === "other" ? this.other(shot) : this.lead(shot)), bones, carry: going });
        if (has === "both") { const near = shot.gap === undefined ? 1.15 : shot.gap, face = shot.meet ? Math.PI : yaw, pp = shot.meet ? [p[0] + 0.12, high(0, z + 0.9), z + mix(shot.meet, 0.82, smooth(0, 0.75, u))] : [p[0] + near * -q.side, high(p[0] + near, z), z - 0.12], b = F.bend(shot.meet ? (u < 0.72 ? F.MOVES.walk(steps + 0.5) : F.MOVES.stand(T + 3)) : pose(move, "other"), pp, face); people.push({ mesh: this.body(this.other(shot)), bones: b, carry: going }); }
      } else S.head = [x0, y + 1.65, z];
      // Cars: one the shot is about, and others passing.
      const things = set.things.slice(), lamps = [], beams = [], bps = bpm / 60, v = (shot.speed || 15) * slow; S.drive = r0 + 12 + ((z0 - r0) * 0.6) + (set.gap ? (beats - b0) * set.gap * (shot.rush || 1) : v * d); S.car = [shot.lane === undefined ? (set.traffic && set.traffic.length ? 2.2 : 1.7) : shot.lane, 0, S.drive];
      const headlights = (x, zz, dirz, k) => { for (const s of [-0.58, 0.58]) beams.push({ from: [x + s, 0.66, zz + dirz * 2.25], to: [x + s * 1.6, -0.25, zz + dirz * 17], width: 0.17, c: [1, 0.86, 0.64], k: 0.16 * k }); lamps.push({ p: [x, 0.75, zz + dirz * 4.2], c: [6 * k, 5 * k, 3.8 * k], r: 24, halo: 0.55 }); lamps.push({ p: [x, 0.8, zz - dirz * 2.7], c: [1.6 * k, 0.08 * k, 0.05 * k], r: 9, halo: 0.6 }); };
      const mk = (x, zz, dirz, c, k, carry) => { things.push({ mesh: this.extra("car" + c, () => F.carShape(c ? [0.03, 0.033, 0.04] : [0.36, 0.03, 0.02], true)), matrix: M.mul(M.move(x, 0, zz), M.ry(dirz > 0 ? 0 : Math.PI)), carry }); headlights(x, zz, dirz, k); };
      if (shot.cam === "car") mk(S.car[0], S.car[2], 1, 0, 1, true); else if (set.traffic && set.traffic.length && shot.traffic !== 0 && !plain) { const lane = set.traffic[1], span2 = 190, zz = z0 + 110 - ((t * 11.5 + (shot.seed || 0) * 37) % span2); mk(lane, zz, -1, 1, 0.8, false); }
      // The camera.
      const how = SHOTS[shot.cam] ? shot.cam : set.stand ? (set.rig ? "stage" : "corner") : "track"; const cam = (at, uu, dd, SS) => { const c = SHOTS[how](SS, set, uu, dd, q), k = (c.shake || 0) * 0.055 * (shot.shake === undefined ? 1 : shot.shake), w = hand(at * slow, q.k * 50 + (shot.n || 0) * 7, k); let e = c.eye.slice(), a = c.at.slice(); if (c.turn && set.stand) { const m = M.ry(c.turn), o = V.sub(e, SS.head), oo = V.sub(a, SS.head); e = V.add(SS.head, M.dir(m, o)); a = V.add(SS.head, M.dir(m, oo)); } if (!STILL.has(how) && !set.stand) { const lift = high(e[0], e[2]), under = SS.p[1]; e[1] += how === "close" || how === "behind" ? 0 : Math.max(lift, under * 0.7 + lift * 0.3); if (how !== "close" && how !== "behind") a[1] += under; e[1] = Math.max(e[1], lift + 0.12); } else if (set.stand && !STILL.has(how) && how !== "close" && how !== "behind") { e[1] += SS.p[1]; a[1] += SS.p[1]; } const dist = V.len(V.sub(a, e)); a = [a[0] + w[0] * dist * 0.5, a[1] + w[1] * dist * 0.35, a[2]]; e = [e[0] + w[1] * 0.6, e[1] + w[0] * 0.4, e[2]]; const f = c.focus === "S" ? V.len(V.sub([SS.p[0], SS.p[1] + 1.2, SS.p[2]], e)) : c.focus === "head" ? V.len(V.sub(SS.head, e)) : c.focus === "feet" ? V.len(V.sub([SS.p[0], SS.p[1] + 0.1, SS.p[2] + 0.1], e)) : c.focus || 10; return { eye: e, at: a, up: c.up, fov: (c.fov + (shot.wide || 0)) * deg, focus: Math.max(0.3, f), open: c.open || 0 }; };
      const camera = cam(t, u, d, S); let before = null; { const dt = 1 / 48, t1 = t - dt, bb = song.beatAt(t1), g1 = going ? (bb - b0) * rate * stride : 0, moved = z0 + g1 - z, dv = set.gap ? (bb - beats) * set.gap * (shot.rush || 1) : -v * dt, S1 = { ...S, p: [S.p[0], S.p[1], S.p[2] + (going ? moved : 0)], head: [S.head[0], S.head[1], S.head[2] + (going ? moved : 0)], drive: S.drive + dv, car: [S.car[0], 0, S.car[2] + dv] }; before = cam(t1, clamp((d - dt) / long, 0, 1), d - dt, S1); }
      // The light, turned so that the camera shoots towards it.
      const L = { ...(F.LOOKS[shot.look] || F.LOOKS.dusk) }; const ahead = V.norm(V.sub(camera.at, camera.eye)); if (L.sun && !set.inside) { let az = Math.atan2(L.sun[0], L.sun[2]), el = Math.asin(L.sun[1]); if (set.sun) az = set.sun[0] * deg; const lookAz = Math.atan2(ahead[0], ahead[2]); let off = az - lookAz; off = Math.atan2(Math.sin(off), Math.cos(off)); if (Math.abs(off) > 1.75 && !set.water && el < 0.5) az += Math.PI; L.sun = [Math.sin(az) * Math.cos(el), Math.sin(el), Math.cos(az) * Math.cos(el)]; }
      const kick = song.kick(t), snare = song.snare(t), energy = song.energy(t), rain = shot.rain || 0, falling = shot.snow || 0; L.mist *= (set.mist || 1) * (shot.mist || 1) * (1 + rain * 0.7); if (rain) { L.stars = 0; L.clouds = Math.max(L.clouds, 0.9); L.sunCol = V.mul(L.sunCol, 0.6); } L.floor = set.floor || 0;
      const flash = [0, 0, 0]; let expose = 1; if (shot.storm) { const bar = Math.floor(beats / 4), hit = Math.abs(Math.sin(bar * 78.233) * 43758.5) % 1 < 0.3 + 0.4 * energy ? beats / 4 - bar : 1, f = Math.exp(-hit * 16) + 0.6 * Math.exp(-Math.abs(hit - 0.055) * 70); L.sunCol = V.add(L.sunCol, [1.8 * f, 2.1 * f, 2.7 * f]); L.hor = V.add(L.hor, [0.35 * f, 0.42 * f, 0.55 * f]); }
      // The hall's rig, and the lighthouse.
      const accent = ACCENTS[shot.accent] || ACCENTS.ember, white = [1, 0.92, 0.82], day = L.sunCol[0] > 0.6 && L.sun[1] > 0.02 && !set.inside;
      if (set.rig) {
        const e = clamp(0.25 + energy * 0.9, 0, 1.15), bar = Math.floor(beats / 4), mode = Math.floor(rng(bar + (shot.seed || 0) * 13)() * 4), n = 9; for (let i = 0; i < n; i++) { const x = (i - 4) * 2.75, w = beats * TAU / 8, ph = i * 0.7; let tx, tz, on = 1; if (mode === 0) { tx = x + Math.sin(w + ph) * 7; tz = 6 + Math.cos(w * 0.5 + ph) * 6; } else if (mode === 1) { tx = x * 1.9 + Math.sin(w * 2) * 3; tz = 2; on = (i + Math.floor(beats * 2)) % 2 ? 0.25 : 1; } else if (mode === 2) { tx = -x * 0.8; tz = 4 + 5 * Math.sin(w); } else { tx = Math.sin(w + (i % 2) * Math.PI) * 12; tz = 9; on = (i + Math.floor(beats)) % 3 ? 0.35 : 1; } const c = i % 2 || mode === 1 ? accent : white; beams.push({ from: [x, 7.6, 22.4], to: [tx, 0, tz - 6], width: 0.085, c, k: (0.10 + 0.34 * kick) * on * e }); if (i % 2 === 0) beams.push({ from: [x, 7.6, 15.4], to: [tx * 0.6, 1.2, 18 + Math.sin(w + ph) * 2], width: 0.07, c: white, k: (0.06 + 0.16 * snare) * on * e }); if (i % 2 === 0) lamps.push({ p: [x, 7.3, 22], c: V.mul(c, 5 * on * e * (0.4 + kick)), r: 26, halo: 0.7 }); }
        lamps.push({ p: [0, 6.5, 24.4], c: V.mul(accent, 9 * e * (0.5 + 0.7 * kick)), r: 30, halo: 0.3 }, { p: [3.4, 5.5, 13], c: V.mul(white, 7), r: 18, halo: 0 }, { p: [0, 5.2, 7], c: V.mul(accent, 9 * e * (0.4 + kick)), r: 30, halo: 0 });
      }
      if (set.beacon && !day) { const a = beats * TAU / 16; for (const s of [0, Math.PI]) beams.push({ from: set.beacon, to: [set.beacon[0] + Math.sin(a + s) * 190, set.beacon[1] - 6, set.beacon[2] + Math.cos(a + s) * 190], width: 0.05, c: [1, 0.86, 0.62], k: 0.28 }); }
      if (set.small) { const s = 0.9 + 0.1 * noise(t * 2, 3); L.sunCol = V.mul(L.sunCol, s * (shot.blue || 1)); }
      // The lamps nearest what is seen; the rest fade before they go.
      const off = day ? 0.12 : 1, centre = V.add(camera.eye, V.mul(ahead, set.small ? 1 : 9)), lit = [...lamps.map((l) => ({ ...l, far: V.len(V.sub(l.p, centre)) * 0.6, own: true })), ...set.lamps.map((l) => { const bq = beats, g = l.mode === 1 ? 0.25 + 1.5 * kick : l.mode === 2 ? 0.2 + 1.7 * snare : l.mode === 3 ? ((bq * 0.5 + (l.phase || 0)) % 1 < 0.5 ? 0 : 1) : l.mode === 4 ? 0.5 + 1.7 * Math.max(0, 1 - Math.abs(((bq * 0.25 - (l.phase || 0) + 100.5) % 1) - 0.5) * 5) ** 2 : 1; return { ...l, c: V.mul(l.c, g * off), far: V.len(V.sub(l.p, centre)) / Math.sqrt(0.4 + Math.max(...l.c) * 0.12) }; })].sort((a, b) => a.far - b.far);
      // Out in the dark with no lamp near, the lead gets a film light of their
      // own: soft, from behind and to the side, as a crew would set it.
      if (!day && !set.inside && has !== "none" && (!lit[0] || V.len(V.sub(lit[0].p, S.p)) > 9)) { const warm = shot.dust === "fireflies", back = V.norm([S.p[0] - camera.eye[0], 0, S.p[2] - camera.eye[2]]), w = V.cross(back, [0, 1, 0]); lit.unshift({ p: [S.p[0] + back[0] * 1.5 + w[0] * q.side * 2, S.p[1] + 2.7, S.p[2] + back[2] * 1.5 + w[2] * q.side * 2], c: warm ? [2.6, 2.9, 1.0] : [1.5, 1.9, 2.8], r: 11, halo: 0, far: 0, own: true }); }
      const edge = lit[F.LIGHTS] ? lit[F.LIGHTS].far : 1e9, near = lit.slice(0, F.LIGHTS).map((l) => ({ ...l, c: V.mul(l.c, l.own ? 1 : smooth(edge, edge * 0.8, l.far)) }));
      const dust = [...(set.dust || [])]; if (rain) dust.push({ kind: "rain", much: rain }); if (falling) dust.push({ kind: "snow", much: falling }); if (shot.dust) dust.push({ kind: shot.dust, much: 0.5 });
      const wind = set.windy || [0.2, 0.1, 0.2], gust = 0.75 + 0.5 * noise(t * 0.35, 8) + 0.5 * energy;
      return { time: T, beats, kick, snare, energy, look: L, camera, before: shot.blur === false ? null : before, meshes: set.meshes, things, people, lamps: near, beams, dust, wind: [wind[0] * gust * (shot.windy || 1), wind[1] * gust * (shot.windy || 1), wind[2]], wet: Math.max(set.wet || 0, rain ? (set.wet || set.road && set.road[0] ? 1 : 0) : 0), rain, water: set.water, level: set.level || 0, road: set.road, ground: set.ground, shore: set.shore, snow: Math.max(set.snow || 0, 0), accent, blink: energy * 0.5, reach: set.small ? 6 : set.stand ? 26 : how === "wide" || how === "far" || how === "empty" || how === "crane" || how === "top" ? 60 : 34, unlit: set.rig || set.name === "tunnel", bump: kick * (shot.bump === undefined ? 0.6 : shot.bump), expose: expose * (shot.expose || 1), flash };
    }
  }
  Object.assign(F, { Stage, makeSet, makeBody, SHOTS, STILL, CAST, ACCENTS });
})(typeof window === "undefined" ? globalThis : window);
