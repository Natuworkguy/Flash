// Run by test_page_music_video.py, with the folder of the film's parts.
const assert = require("assert");
for (const part of ["kit", "engine", "places", "stage", "ear", "director", "reel", "film"]) require(process.argv[2] + "/" + part + ".js");
const F = globalThis.FlashFilm, RATE = F.EAR_RATE;
// 64 beats quiet, 64 with a kick and a bass, starting .4 s in.
const first = 0.4, beat = 0.5, long = first + 128 * beat, x = new Float32Array(Math.ceil(long * RATE));
let s = 7; const noise = () => ((s = (s * 16807) % 2147483647) / 2147483647) * 2 - 1;
for (let b = 0; b < 128; b++) {
  const full = b >= 64, at = Math.round((first + b * beat) * RATE);
  for (let i = 0; i < RATE * beat && at + i < x.length; i++) {
    const t = i / RATE; let v = 0.12 * noise() * Math.exp(-t * 60) + 0.05 * Math.sin(2 * Math.PI * (b % 8 < 4 ? 440 : 392) * t) * Math.exp(-t * 3);
    if (full) v += 0.6 * Math.sin(2 * Math.PI * (55 + 60 * Math.exp(-t * 30)) * t) * Math.exp(-t * 9) + 0.18 * Math.sin(2 * Math.PI * 65 * t) + 0.1 * noise() * Math.exp(-((t + beat / 2) % beat) * 40);
    x[at + i] += v;
  }
}
const ear = new F.Ear(); for (let i = 0; i < x.length; i += 5000) ear.push(x.subarray(i, i + 5000));
const read = ear.read(), song = new F.Song(); song.learn(read, ear.curves());
assert(Math.abs(read.bpm - 120) < 0.5, `bpm ${read.bpm}`);
for (const t of read.beats.slice(2, -2)) { const off = (t - first) / beat, d = Math.abs(off - Math.round(off)) * beat; assert(d < 0.045, `a beat ${d} s off at ${t}`); }
const drop = read.parts.find((p) => p.drop); assert(drop && Math.abs(drop.from - (first + 64 * beat)) < 0.1, "the drop is where it is");

// The film: shots follow each other with no gap, and cut on the beat.
const film = new F.Director(song, { seed: 5 }); film.from(0); film.extend(long);
const near = (t) => { const b = song.beatAt(t); return Math.abs(b - Math.round(b)) * beat; };
film.shots.forEach((shot, i) => { assert(shot.to > shot.from); assert(F.PLACES[shot.place], shot.place); assert(F.SHOTS[shot.cam], shot.cam); if (i) { assert.strictEqual(shot.from, film.shots[i - 1].to); if (shot.from < long - 2) assert(near(shot.from) < 0.03, `cut ${near(shot.from)} off at ${shot.from}`); } });
const at = film.shots.findIndex((shot) => Math.abs(shot.from - drop.from) < 0.1); assert(at > 0, "it cuts on the drop"); assert.strictEqual(film.shots[at].enter, "slam"); assert(film.shots[at - 1].black > 0);
const pace = (a, b) => { const l = film.shots.filter((q) => q.from >= a && q.to <= b); return l.reduce((v, q) => v + q.to - q.from, 0) / l.length; };
assert(pace(first + 64 * beat, long) < pace(0, first + 56 * beat), "quicker once it is full");

// Asked for something: from the next beat on, and what is on now stays.
const on = film.shots.find((q) => q.to > 10), was = { ...on };
assert.strictEqual(film.ask("make it night, in the forest", 10), "night, the forest"); film.extend(30);
assert.strictEqual(on.place, was.place); assert(film.shots.filter((q) => q.from >= on.to).every((q) => q.place === "forest" && q.look === "night"));
assert.strictEqual(film.ask("hum along with it", 12), "");
// A plan is held to what can be filmed.
assert.strictEqual(film.adopt({ scenes: [{ part: 0, place: "the moon" }] }, 12), false);
film.steer = {}; assert(film.adopt({ lead: "nobody", scenes: read.parts.map((_, part) => ({ part, place: "Shore", look: "sepia", doing: "fly" })) }, 12)); film.extend(40);
assert(film.shots.filter((q) => q.from > 13).every((q) => q.place === "shore" && F.LOOKS[q.look] && F.MOVES[q.move])); assert(F.CAST[film.lead]);
// Kept for saving: the shots as they were, whatever is asked after.
const kept = film.kept(2, 20), copy = JSON.stringify(kept.shots); film.ask("snow", 3); film.extend(30); assert.strictEqual(JSON.stringify(kept.shots), copy);

// With no sound to hear, the film moves from part to part and shows no beat.
const deaf = new F.Song(112).suppose(200), quiet = new F.Director(deaf, { seed: 2 }); quiet.from(0); quiet.extend(200);
assert.strictEqual(deaf.kick(10), 0); assert(new Set(quiet.shots.map((q) => q.place)).size > 2);

// The clock: late answers don't push it about, one odd one is let go, and
// a real move is followed.
let now = 100; const clock = new F.Clock(() => now); clock.free(); clock.time(); clock.hear(30, { trip: 0.02 }); assert(Math.abs(clock.time() - 30.01) < 0.001);
for (let i = 1; i <= 40; i++) { now += 0.25; clock.time(); clock.hear(30 + i * 0.25 - (i % 3 ? 0 : 0.09), { trip: i % 3 ? 0.02 : 0.2 }); } assert(Math.abs(clock.time() - 40.01) < 0.02, `clock ${clock.time()}`);
const jumps = clock.jumped; clock.hear(90, { trip: 0.02 }); assert.strictEqual(clock.jumped, jumps); clock.hear(90, { trip: 0.02 }); assert.strictEqual(clock.jumped, jumps + 1); assert(Math.abs(clock.time() - 90.01) < 0.01);
clock.hear(90.5, { paused: true }); now += 5; assert.strictEqual(clock.time(), 90.5);
console.log("ok");
