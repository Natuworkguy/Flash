/* The show: the live music video as you watch it. It keeps the film to the
   song's clock, has the song heard off to the side, asks Flash's model to
   direct, takes what you type or say, and saves the film as a video. The
   page gives it what it needs of Flash (HOOKS); it knows nothing else. */
(function (root) {
  "use strict";
  const F = root.FlashFilm, WIDE = 2.39, FRAME = 1000 / 30, BASE = "/static/film/";
  const clamp = (v, a, b) => Math.max(a, Math.min(b, v)), el = (tag, cls = "", html = "") => { const n = document.createElement(tag); n.className = cls; n.innerHTML = html; return n; };
  const mmss = (s) => { s = Math.max(0, Math.floor(s || 0)); return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`; };

  /* Where the song is. What the player says comes now and then, and a
     little late; this runs between, leans toward it, and only jumps when
     the song did. Times are in seconds; NOW is the page's own clock. */
  class Clock {
    constructor(now = () => performance.now() / 1000) { this.now = now; this.off = null; this.loose = true; this.paused = false; this.held = 0; this.late = []; this.nudge = 0; this.far = 0; this.jumped = 0; this.last = 0; }
    // Nobody has said where the song is: time still goes on.
    free() { this.off = -this.now(); this.loose = true; this.paused = false; this.late = []; this.far = 0; }
    // The player said POSITION, AGE seconds before it answered; the asking
    // took TRIP seconds there and back.
    hear(position, { paused = false, age = 0, trip = 0 } = {}) {
      const now = this.now(), at = position + (paused ? 0 : age + trip / 2), off = at - now;
      if (this.loose) { this.loose = false; if (this.off === null || Math.abs(off - this.off) > 0.3) this.jumped++; this.off = off; this.paused = paused; this.held = at; this.late = paused ? [] : [[trip, off]]; return; }
      if (paused) { if (!this.paused || Math.abs(this.held - at) > 1) this.jumped++; this.paused = true; this.held = at; this.late = []; return; }
      if (this.paused) { const moved = Math.abs(at - this.held) > 1.5; this.off = off; this.paused = false; this.late = [[trip, off]]; if (moved) this.jumped++; return; }
      if (Math.abs(off - this.off) > 0.35) { // the song was moved, or one answer was odd: the second says which
        if (this.far && Math.abs(off - this.far) < 0.3) { this.off = off; this.late = [[trip, off]]; this.far = 0; this.jumped++; } else this.far = off; return; }
      // The quicker an answer came back, the truer it is.
      this.far = 0; this.late.push([trip, off]); if (this.late.length > 6) this.late.shift(); }
    // The song's time now, going forward smoothly.
    time() {
      const now = this.now(), dt = clamp(now - this.last, 0, 0.5); this.last = now; if (this.off === null) return 0; if (this.paused) return Math.max(0, this.held + this.nudge);
      if (this.late.length) { const best = this.late.reduce((a, b) => (b[0] < a[0] + 0.002 ? b : a)), d = best[1] - this.off, most = dt * 0.03; this.off += clamp(d, -most, most); }
      return Math.max(0, now + this.off + this.nudge);
    }
  }

  // The sound of a song, read as it comes and handed to the ear.
  class Listener {
    constructor(onread) { this.worker = new Worker(BASE + "ear.js"); this.worker.onmessage = (e) => onread(e.data); this.stopper = new AbortController(); this.heard = 0; }
    async song(key, from = 0, most = 20 * 60) {
      this.worker.postMessage({ start: from }); const r = await fetch(`/api/music-video/sound?k=${encodeURIComponent(key)}&from=${from}`, { credentials: "same-origin", signal: this.stopper.signal }); if (!r.ok || !r.body) throw new Error("no sound");
      const reader = r.body.getReader(); let odd = new Uint8Array(0);
      for (;;) { const { value, done } = await reader.read(); if (done) break; let x = value; if (odd.length) { x = new Uint8Array(odd.length + value.length); x.set(odd); x.set(value, odd.length); } const even = x.length & ~1; odd = x.slice(even); const sound = new Int16Array(x.slice(0, even).buffer); this.heard += sound.length / F.EAR_RATE; this.worker.postMessage({ sound }, [sound.buffer]); if (this.heard > most) { reader.cancel().catch(() => {}); break; } }
      this.worker.postMessage({ end: true }); return this.heard;
    }
    // The room: what the microphone hears, from song time FROM on.
    async room(time) {
      this.stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: false, noiseSuppression: false, autoGainControl: false } }); const ctx = this.ctx = new AudioContext(), src = ctx.createMediaStreamSource(this.stream), tap = this.tap = ctx.createScriptProcessor(4096, 1, 1), step = ctx.sampleRate / F.EAR_RATE; let at = 0, last = 0, begun = false;
      tap.onaudioprocess = (e) => { const x = e.inputBuffer.getChannelData(0); if (!begun) { begun = true; this.worker.postMessage({ start: Math.max(0, time() - x.length / ctx.sampleRate - 0.03) }); } const out = []; for (; at < x.length; at += step) { const i = Math.floor(at), a = i ? x[i - 1] : last, b = x[i]; out.push(clamp((a + (b - a) * (at - i)) * 32767, -32767, 32767)); } at -= x.length; last = x[x.length - 1]; const sound = Int16Array.from(out); this.worker.postMessage({ sound }, [sound.buffer]); };
      src.connect(tap); tap.connect(ctx.destination);
    }
    close() { this.stopper.abort(); this.worker.terminate(); if (this.tap) this.tap.disconnect(); if (this.stream) this.stream.getTracks().forEach((t) => t.stop()); if (this.ctx) this.ctx.close().catch(() => {}); }
  }

  /* One film being saved: drawn again from its start on a canvas of its
     own, picture by picture, while the live one goes on. */
  class Saver {
    constructor(show, { from, to, director, whole }, hooks) { Object.assign(this, { from, to, director, whole, hooks }); this.song = show.song; this.title = show.title; this.by = show.by; this.sound = show.sound; this.recipes = show.reel.recipes; this.font = show.font; this.fps = 30; this.done = 0; this.stopped = false; }
    get frames() { return Math.max(1, Math.round((this.to - this.from) * this.fps)); }
    async run(onpart) {
      const [w, h] = F.SAVE, canvas = document.createElement("canvas"); canvas.width = w; canvas.height = h; const gl = canvas.getContext("webgl2", { antialias: false, alpha: false, powerPreference: "high-performance" }); if (!gl) throw new Error("This browser can't draw a second film to save.");
      const crew = new Worker(BASE + "crew.js"), song = Object.assign(Object.create(Object.getPrototypeOf(this.song)), this.song), reel = new F.Reel(gl, song, this.director, { makeCanvas: canvasOf, title: this.title, by: this.by, font: this.font }); reel.recipes = this.recipes; reel.size(w, h); reel.over = this.to; reel.stage.crew = crew; crew.onmessage = (e) => reel.stage.arrived(e.data); let job = "";
      const jpeg = () => new Promise((ok, no) => canvas.toBlob((b) => (b ? b.arrayBuffer().then((x) => ok(base64(new Uint8Array(x))), no) : no(new Error("A picture could not be made."))), "image/jpeg", 0.93));
      try {
        const start = await this.hooks.command("save", { title: this.title ? `${this.title} (music video)` : "Music video", fps: this.fps, sound: this.sound || "", from: this.from, seconds: this.to - this.from }); job = start.job; let batch = [], first = 0, sending = Promise.resolve();
        for (let i = 0; i < this.frames; i++) {
          if (this.stopped) throw new Error("stopped"); const t = this.from + i / this.fps; reel.ready(t, 8); for (let n = 0; !reel.settled(t) && n < 400; n++) await rest(20); reel.draw(t); batch.push(await jpeg()); this.done = (i + 1) / this.frames;
          if (batch.length >= 20 || i === this.frames - 1) { await sending; const send = batch, at = first; first += batch.length; batch = []; sending = this.hooks.api("/api/music-video/frames", { job, first: at, frames: send }); sending.catch(() => {}); onpart(this.done); }
          await turn();
        }
        await sending; const end = await this.hooks.command("saved", { job }); job = ""; return end;
      } finally { if (job) this.hooks.command("save-cancel", { job }).catch(() => {}); crew.terminate(); reel.engine.close(); }
    }
    stop() { this.stopped = true; }
  }
  const rest = (ms) => new Promise((r) => setTimeout(r, ms));
  // Lets the page breathe between pictures, at full speed behind another tab too.
  const turn = () => new Promise((r) => { const c = new MessageChannel(); c.port1.onmessage = () => { c.port1.close(); r(); }; c.port2.postMessage(0); });
  const canvasOf = (w, h) => { const c = document.createElement("canvas"); c.width = w; c.height = h; return c; };
  const base64 = (bytes) => { let s = ""; for (let i = 0; i < bytes.length; i += 0x8000) s += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000)); return btoa(s); };

  const CSS = `
.film { position: fixed; inset: 0; z-index: 400; background: #000; color: #f6f0e6; display: grid; place-items: center; font-size: 14px; animation: film-in .35s ease-out; outline: none; }
.film.leaving { opacity: 0; transition: opacity .25s; }
@keyframes film-in { from { opacity: 0; } }
.film canvas { display: block; }
.film.quiet { cursor: none; }
.film-deck { position: absolute; left: 0; right: 0; bottom: 0; padding: 56px 28px 24px; display: flex; flex-direction: column; align-items: flex-start; gap: 14px; background: linear-gradient(transparent, rgba(0,0,0,.72)); transition: opacity .3s; }
.film.quiet .film-deck { opacity: 0; pointer-events: none; }
.film-now { display: flex; align-items: baseline; gap: 10px; max-width: 100%; min-width: 0; }
.film-now b { font: 500 19px/1.3 Newsreader, Georgia, serif; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.film-now small { font-size: 13px; opacity: .7; white-space: nowrap; }
.film-badge { border: 0; background: none; color: inherit; font: inherit; font-size: 11.5px; opacity: .75; padding: 4px 2px; cursor: pointer; display: inline-flex; align-items: center; gap: 6px; }
.film-badge::before { content: ""; width: 6px; height: 6px; border-radius: 50%; background: var(--dot, #e9b04a); }
.film-say { min-height: 20px; line-height: 1.45; max-width: 62ch; opacity: .9; }
.film-say:empty { display: none; }
.film-say button { margin-left: 10px; }
.film-row { display: flex; flex-wrap: wrap; gap: 10px; align-items: center; width: 100%; }
.film-row form { flex: 1 1 260px; max-width: 460px; display: flex; gap: 8px; align-items: center; height: 40px; padding: 0 6px 0 14px; border-radius: 10px; background: rgba(255,250,240,.1); border: 1px solid rgba(255,250,240,.2); }
.film-row form:focus-within { border-color: rgba(255,250,240,.55); }
.film-row input { flex: 1; min-width: 0; border: 0; background: none; color: inherit; font: inherit; outline: none; }
.film-row input::placeholder { color: rgba(246,240,230,.55); }
.film-key { display: inline-flex; align-items: center; justify-content: center; gap: 8px; height: 40px; min-width: 40px; padding: 0 12px; border-radius: 10px; border: 1px solid rgba(255,250,240,.2); background: rgba(255,250,240,.06); color: inherit; font: inherit; font-size: 13px; cursor: pointer; }
.film-key:hover, .film-key:focus-visible { background: rgba(255,250,240,.18); }
.film-key svg { width: 16px; height: 16px; flex: none; }
.film-key.small { height: 30px; min-width: 30px; padding: 0 8px; border-color: transparent; background: none; }
.film-key.on { background: #f6f0e6; color: #17130e; }
.film-menu { display: flex; flex-direction: column; align-items: stretch; gap: 6px; padding: 8px; border-radius: 12px; background: rgba(24,20,16,.94); border: 1px solid rgba(255,250,240,.16); }
.film-menu[hidden] { display: none; }
.film-menu button { display: flex; gap: 12px; align-items: baseline; justify-content: space-between; padding: 10px 12px; border: 0; border-radius: 8px; background: none; color: inherit; font: inherit; text-align: left; cursor: pointer; }
.film-menu button:hover, .film-menu button:focus-visible { background: rgba(255,250,240,.12); }
.film-menu small { opacity: .65; font-variant-numeric: tabular-nums; }
.film-saving { position: fixed; right: 20px; top: 20px; z-index: 401; display: flex; align-items: center; gap: 12px; padding: 8px 8px 8px 14px; border-radius: 10px; background: #17130e; color: #f6f0e6; border: 1px solid rgba(255,250,240,.18); font-size: 13px; font-variant-numeric: tabular-nums; }
.film-saving button { border: 0; background: none; color: inherit; font: inherit; opacity: .75; padding: 6px 8px; border-radius: 7px; cursor: pointer; }
.film-saving button:hover { opacity: 1; background: rgba(255,250,240,.12); }
@media (max-width: 640px) { .film-deck { padding: 40px 16px 18px; } .film-key span { display: none; } }
@media (prefers-reduced-motion: reduce) { .film, .film.leaving { animation: none; transition: none; } }
`;

  const LEVELS = [832, 1024, 1280, 1536, 1792, 2048];

  class Show {
    /* HOOKS: api(path, body), command(arg, extra), icon(name), toast(text),
       page() (the page's own player: {id, title, position, paused} or null),
       guess() ({title, artist, position, paused} the page already knows, or
       null), talk(on) (what to do with the sound while someone talks),
       hear(pcm) (words from 16-bit speech at 16000), closed(). */
    constructor(hooks, { query = "", wish = "" } = {}) {
      this.hooks = hooks; this.query = query; this.wish = wish; this.wants = wish ? [wish] : []; this.id = Math.random().toString(36).slice(2, 10); this.clock = new Clock(); this.clock.nudge = clamp(Number(load("nudge")) || 0, -0.6, 0.6); this.song = new F.Song(112).suppose(0); this.seed = 1 + Math.floor(Math.random() * 9000); this.director = new F.Director(this.song, { seed: this.seed }); this.director.gentle = matchMedia("(prefers-reduced-motion: reduce)").matches; this.how = ""; this.title = ""; this.by = ""; this.sound = ""; this.duration = 0; this.over = false; this.asks = 0; this.font = "Newsreader, Georgia, serif"; this.level = 2; this.top = LEVELS.length - 1; this.pace = FRAME; this.savers = new Set(); this.jumps = 0; this.round = 0; this.shown = 0; this.gone = 0; this.smooth = 0; this.clock.free();
    }

    open() {
      if (!document.getElementById("film-css")) { const s = el("style"); s.id = "film-css"; s.textContent = CSS; document.head.appendChild(s); }
      const { icon } = this.hooks, box = this.box = el("div", "film"); box.tabIndex = -1; box.setAttribute("role", "dialog"); box.setAttribute("aria-modal", "true"); box.setAttribute("aria-label", "Music video");
      this.canvas = el("canvas"); const deck = this.deck = el("div", "film-deck", `<div class="film-now"><b></b><small></small><button type="button" class="film-badge" hidden aria-label="What it follows"></button></div><div class="film-say" aria-live="polite"></div><div class="film-menu" hidden role="menu"></div><div class="film-row"><form><input type="text" maxlength="400" placeholder="Make it night, more city, slower…" aria-label="Change the music video"><button type="button" class="film-key small film-mic" aria-label="Say it" title="Say it">${icon("mic")}</button></form><button type="button" class="film-key film-new">${icon("retry")}<span>New story</span></button><button type="button" class="film-key film-save" aria-haspopup="menu">${icon("download")}<span>Save</span></button><button type="button" class="film-key film-full" aria-label="Full screen" title="Full screen (F)">${icon("expand")}</button><button type="button" class="film-key film-close" aria-label="Close" title="Close (Esc)">${icon("x")}</button></div>`);
      box.append(this.canvas, deck); document.body.appendChild(box); this.was = document.activeElement; box.focus({ preventScroll: true }); const $ = (s) => box.querySelector(s);
      $("form").onsubmit = (e) => { e.preventDefault(); const text = $("input").value.trim(); $("input").value = ""; if (text) this.say(text); }; $(".film-new").onclick = () => this.say("a new story"); $(".film-close").onclick = () => this.close(); $(".film-full").onclick = () => this.full(); $(".film-save").onclick = () => this.menu(); $(".film-badge").onclick = () => this.explain(); $(".film-mic").onclick = () => this.talk(); if (!navigator.mediaDevices || !this.hooks.hear) $(".film-mic").remove();
      this.keys = (e) => this.key(e); addEventListener("keydown", this.keys, true); this.fits = () => this.fit(true); addEventListener("resize", this.fits); this.wake = () => this.stir(); box.addEventListener("pointermove", this.wake); box.addEventListener("pointerdown", this.wake); this.seen = () => { if (!document.hidden) { this.poll(); this.awake(); } }; document.addEventListener("visibilitychange", this.seen); this.fulls = () => { $(".film-full").innerHTML = icon(document.fullscreenElement ? "shrink" : "expand"); this.fit(true); }; document.addEventListener("fullscreenchange", this.fulls);
      this.canvas.addEventListener("webglcontextlost", (e) => { e.preventDefault(); this.reel = null; }); this.canvas.addEventListener("webglcontextrestored", () => this.make());
      // It begins at once: with where the page thinks the song is, or a story
      // of its own until Flash says.
      const g = !this.query && this.hooks.guess && this.hooks.guess(); if (g && g.title) { this.clock.hear(g.position || 0, { paused: !!g.paused }); this.jumps = this.clock.jumped; this.name(g.title, g.artist); }
      this.director.from(this.clock.time()); if (!this.make()) { this.close(); throw new Error("This browser can't draw a film: it needs WebGL 2."); }
      if (document.fonts && document.fonts.load) document.fonts.load("40px Newsreader").then(() => { if (this.reel) this.reel.engine && (this.reel.lettered = ""); }).catch(() => {});
      this.stir(); this.awake(); this.running = requestAnimationFrame((t) => this.frame(t)); this.find(this.query); return this;
    }

    // The picture, new or after the graphics card let go of it.
    make() {
      const gl = this.canvas.getContext("webgl2", { antialias: false, alpha: false, powerPreference: "high-performance" }); if (!gl) return false;
      this.reel = new F.Reel(gl, this.song, this.director, { makeCanvas: canvasOf, title: this.title, by: this.by, font: this.font }); if (this.recipes) this.reel.recipes = this.recipes;
      try { if (this.crew) this.crew.terminate(); const crew = this.crew = new Worker(BASE + "crew.js"), reel = this.reel; crew.onmessage = (e) => reel.stage.arrived(e.data); crew.onerror = () => { reel.stage.crew = null; }; reel.stage.crew = crew; } catch (_) { /* built here instead */ }
      this.fit(true); return true;
    }
    // Wide like a film where there is room, taller on a phone held upright.
    fit(now) {
      if (!this.box) return; const W = this.box.clientWidth || innerWidth, H = this.box.clientHeight || innerHeight, ratio = W / H < 1 ? 1.1 : Math.min(WIDE, Math.max(1.6, W / H * 1.35)), cw = Math.min(W, H * ratio), ch = cw / ratio; this.canvas.style.width = `${Math.round(cw)}px`; this.canvas.style.height = `${Math.round(ch)}px`;
      const w = Math.min(LEVELS[this.level], Math.round(cw * (devicePixelRatio || 1))) & ~1, h = Math.round(w / ratio) & ~1; if (this.reel && (now || w !== this.canvas.width) && (this.canvas.width !== w || this.canvas.height !== h || !this.reel.engine.w)) { this.canvas.width = w; this.canvas.height = h; this.reel.size(w, h); }
    }

    frame(stamp) {
      if (!this.box) return; this.running = requestAnimationFrame((t) => this.frame(t)); if (stamp - (this.drew || 0) < FRAME - 5 || !this.reel) return;
      const gap = stamp - (this.drew || stamp); this.drew = stamp; const t = this.clock.time(), d = this.director;
      if (this.clock.jumped !== this.jumps) { this.jumps = this.clock.jumped; const last = d.shots[d.shots.length - 1]; if (this.shown && (t < (d.begin || 0) - 0.2 || !last || t > last.to + 1 || t < this.t - 0.6 || t > this.t + 4)) d.from(t, true); else if (!this.shown) d.from(t); }
      this.t = t; if (this.clock.paused && this.still === this.version() ) return; this.still = this.clock.paused ? this.version() : "";
      const cut = this.reel.shot; this.reel.ready(t); const s = this.reel.draw(t); if (s) this.shown++;
      // Slower than it should be, for a while: a smaller picture, from the next cut on.
      if (gap > 0 && gap < 400 && !this.clock.paused) this.pace += (gap - this.pace) * 0.04; if (s && s !== cut && this.shown > 45) { if (this.pace > FRAME * 1.3 && this.level > 0) { this.level--; this.top = this.level; this.pace = FRAME; this.smooth = 0; this.fit(); } else if (this.pace < FRAME * 1.06 && this.level < this.top && ++this.smooth > 5) { this.level++; this.smooth = 0; this.fit(); } }
      if (this.duration && t > this.duration - 0.05 && !this.over) this.ended();
    }
    version() { return `${this.t}|${this.director.shots.length}|${this.canvas.width}|${this.reel ? this.reel.stage.built.size * 9 + this.reel.stage.sets.size : 0}|${this.title}`; }

    // A song to go on to, by name.
    play(query) { this.next(query); }
    // Which song, and what of it can be heard.
    async find(query = "") {
      const round = ++this.round; if (query) this.note(`Finding ${query}…`); let r; const asked = performance.now(), page = this.hooks.page && this.hooks.page();
      try { r = await this.hooks.command("source", { query, page }); } catch (error) { if (round !== this.round || !this.box) return; this.note(error.message, 0); this.lost = true; this.poll(); return; }
      if (round !== this.round || !this.box) return; this.lost = false; this.note(""); this.recipes = {}; for (const p of r.places || []) this.recipes[p.name] = p; if (this.reel) this.reel.recipes = this.recipes; this.director.recipes = { ...(this.director.recipes || {}), ...this.recipes };
      this.name(r.title, r.artist); this.duration = r.duration || 0; this.how = r.how; this.sound = r.sound || ""; this.over = false; this.page = !!r.page; this.app = (r.clock || {}).app || ""; this.told(r.clock, (performance.now() - asked) / 1000, true); if (this.duration) { this.reel.over = undefined; this.song.suppose(this.duration); this.director.relearn(this.clock.time()); }
      this.follow(); if (this.sound) return this.listen(round);
      // Another app has the song: the same recording, if it can be had.
      let m = null; if (!(r.clock || {}).live) m = await this.hooks.command("match", { title: r.title, artist: r.artist, duration: this.duration }).catch(() => null); if (round !== this.round || !this.box) return; if (m && m.sound) { this.sound = m.sound; this.how = m.how; return this.listen(round); }
      this.badge(); if (this.wish) this.direct(this.wish);
    }
    async listen(round) {
      if (this.ear) this.ear.close(); const ear = this.ear = new Listener((m) => { if (round === this.round && this.box) this.learned(m); }), t = this.clock.time(), long = this.duration > 25 * 60;
      try { await ear.song(this.sound, long ? Math.max(0, Math.floor(t - 20)) : 0); } catch (error) { if (round === this.round && this.box) { this.how = "time"; this.badge(); } }
    }
    // The song's room, when nothing else has its sound.
    async room() { this.note("Listening. Keep the song playing out loud."); try { if (this.ear) this.ear.close(); const round = this.round, ear = this.ear = new Listener((m) => { if (round === this.round && this.box) this.learned(m, true); }); await ear.room(() => this.clock.time()); this.mic = true; } catch (error) { this.note(error.name === "NotAllowedError" ? "The microphone isn't allowed here." : "No microphone could be opened."); } }
    learned(m, live = false) {
      if (!m.read) { if (m.end && !live) { this.how = "time"; this.badge(); } return; } const t = this.clock.time(); if (!m.end && m.read.heardTo < t + 6 && !live) return; const first = this.song.unsure, d = this.director;
      // Followed only when there is a beat to follow.
      if (m.read.sure < 0.06 && !m.end) return; this.song.learn(m.read, m.curve); if (first) { d.pick(); if (this.shown < 90 || t - (d.begin || 0) < 6) d.from(d.shots.length ? d.begin : t, this.shown > 30); else d.relearn(t); } else d.relearn(t);
      this.beat = live ? "room" : this.how; if (first) this.note(""); this.badge(); if (m.end || (live && m.read.heardTo - m.read.began > 45 && !this.planned)) { this.whole = !!m.end; if (!this.planned || this.wish) this.direct(this.wish); }
    }

    // The model, asked for a plan. The film never waits for it.
    async direct(wish = "") {
      this.planned = true; this.wish = ""; const ask = this.ask = String(++this.asks), t = this.clock.time(), notes = F.songNotes(this.song.read), parts = this.song.read.parts, part = Math.max(0, parts.findIndex((p) => t < p.to)); if (this.song.unsure) notes.guessed = true;
      const now = wish && this.shown > 60 ? { at: mmss(t), part, plan: this.director.plan || this.story() } : null; try { const r = await this.hooks.command("direct", { film: this.id, ask, song: { title: this.title, artist: this.by }, notes, wish, now }); if (r.asked === false && wish) this.note("No model is picked to direct with. I follow plain words, like night, rain or slower."); else if (wish) this.waiting = ask; } catch (_) { /* its own stories go on */ }
    }
    story() { const d = this.director, parts = d.parts(); return { story: d.story.name, scenes: parts.slice(0, 24).map((p, i) => { const s = d.scenes(p, i, parts)[0]; return { part: i, place: s.place, look: s.look, who: s.who || "lead", doing: s.doing || "walk" }; }) }; }
    // News from Flash for this film.
    news(event) {
      if (event.film !== this.id || event.ask !== this.ask) return; const mine = this.waiting === event.ask; this.waiting = ""; const t = this.clock.time(), d = this.director; if (event.plan && event.plan.scenes) { if (mine) d.steer = {}; if (d.adopt(event.plan, t)) { d.recipes = { ...(d.recipes || {}), ...(this.recipes || {}) }; if (mine) this.note("Changed.", 2); return; } } if (mine) this.note("I couldn't work that one in. Try a place, a light or a pace.", 5);
    }

    // What you typed or said.
    say(text) {
      text = String(text || "").trim(); if (!text) return; this.stir(); this.wants = [...(this.wants || []), text].slice(-5); const did = this.director.ask(text, this.clock.time()); if (did) this.note(did[0].toUpperCase() + did.slice(1) + ".", 3);
      // More was said than a word or two of it covers: the model hears it too.
      const words = text.split(/\s+/).length, covered = did ? did.split(", ").length : 0; if (/^A new story/.test(did)) { this.wants = []; return; } if (!did || words > 5 + covered * 2) { if (!did) this.note("Working that in…", 0); this.direct(this.wants.join(". Then: ")); }
    }
    async talk() {
      const key = this.box.querySelector(".film-mic"); if (this.talking) { this.talking.finish(); return; } key.classList.add("on"); this.hooks.talk && this.hooks.talk(true); let words = "";
      try { this.note("Listening…", 0); const pcm = await this.speech(); this.note(""); if (pcm && pcm.length > 4000) { const heard = await this.hooks.hear(pcm); words = String(heard || "").trim(); if (!words) this.note("I didn't catch that.", 3); } } catch (error) { this.note(error.name === "NotAllowedError" ? "The microphone isn't allowed here." : error.message || "No microphone could be opened.", 4); }
      this.hooks.talk && this.hooks.talk(false); if (this.box) { key.classList.remove("on"); if (words) this.say(words); }
    }
    async speech() {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true } }), ctx = new AudioContext(), src = ctx.createMediaStreamSource(stream), tap = ctx.createScriptProcessor(2048, 1, 1), step = ctx.sampleRate / 16000, out = []; let at = 0, floor = 0.02, spoke = 0, still = 0;
      return new Promise((resolve) => { const done = () => { if (!this.talking) return; this.talking = null; clearTimeout(limit); tap.disconnect(); stream.getTracks().forEach((t) => t.stop()); ctx.close().catch(() => {}); resolve(Int16Array.from(out)); }, limit = setTimeout(done, 9000); this.talking = { finish: done };
        tap.onaudioprocess = (e) => { const x = e.inputBuffer.getChannelData(0); let sum = 0; for (let i = 0; i < x.length; i++) sum += x[i] * x[i]; const loud = Math.sqrt(sum / x.length), dt = x.length / ctx.sampleRate; for (; at < x.length; at += step) out.push(clamp(x[Math.floor(at)] * 32767, -32767, 32767)); at -= x.length; if (loud > floor * 2.2 && loud > 0.012) { spoke += dt; still = 0; } else { floor += (loud - floor) * 0.08; still += dt; } if ((spoke > 0.25 && still > 1) || (!spoke && still > 6)) done(); }; src.connect(tap); tap.connect(ctx.destination); });
    }

    // The song's clock: asked often at first, then now and then.
    follow() { clearTimeout(this.timer); const n = this.polls = (this.polls || 0) + 1; this.timer = setTimeout(() => this.poll(), this.page ? 500 : this.clock.far ? 200 : this.lost ? 2500 : n < 8 ? 900 : 3500); }
    async poll() {
      clearTimeout(this.timer); if (!this.box || this.polling) return; this.polling = true; const round = this.round;
      try { if (this.page) { const p = this.hooks.page && this.hooks.page(); if (p && this.pageId && p.id !== this.pageId) { this.polling = false; this.next(); return; } if (p) { this.pageId = p.id; this.clock.hear(p.position, { paused: p.paused }); this.duration = this.duration || p.duration || 0; } } else if (!document.hidden) { const asked = performance.now(), r = await this.hooks.command("clock", {}); if (round === this.round && this.box) this.told(r.clock, (performance.now() - asked) / 1000); } } catch (_) { /* the next one */ } this.polling = false; if (this.box) this.follow();
    }
    told(c, trip, first = false) {
      if (!c || !c.title) { if (!first && !this.page && !this.lost && !this.over && this.shown > 60 && ++this.gone > 1) this.ended(); return; } this.gone = 0; if (c.starting) return;
      if (!first && this.key1 && `${c.title}|${c.artist}` !== this.key1) { this.next(); return; } if (this.lost && !first) { this.next(); return; } this.key1 = `${c.title}|${c.artist}`; if (this.over && !c.paused && this.duration && c.position < this.duration - 5) { this.next(); return; }
      this.clock.hear(c.position, { paused: c.paused, age: c.age || 0, trip }); if (c.paused !== this.wasPaused) { this.wasPaused = c.paused; this.name(this.title, this.by); }
    }
    // Another song has begun: another film.
    next(query = "") { this.over = false; this.lost = false; this.gone = 0; this.key1 = ""; this.pageId = ""; this.planned = false; this.beat = ""; this.seed += 31; this.clock.free(); this.song = new F.Song(112).suppose(0); const steer = this.director.steer, gentle = this.director.gentle; this.director = new F.Director(this.song, { seed: this.seed }); this.director.steer = steer; this.director.gentle = gentle; this.director.from(0); if (this.reel) { this.reel.song = this.song; this.reel.director = this.director; } this.menuOff(); this.find(query); }
    // The page's own news that something plays, sooner than asking.
    playing(now) { if (!this.box || this.page) return; if (now && now.title && this.key1 === `${now.title}|${now.artist}` && !now.starting) { this.clock.hear(now.position || 0, { paused: !!now.paused, trip: 0.3 }); if (now.paused !== this.wasPaused) { this.wasPaused = now.paused; this.name(this.title, this.by); } } this.poll(); }
    ended() { this.over = true; this.stir(true); this.note("That was the end of it. Play another song and it goes on.", 0); }

    name(title, by) { this.title = title || ""; this.by = by || ""; if (this.reel) { this.reel.title = this.title; this.reel.by = this.by; } if (!this.box) return; const b = this.box.querySelector(".film-now b"), s = this.box.querySelector(".film-now small"); b.textContent = this.title; s.textContent = [this.by, this.clock.paused ? "Paused" : ""].filter(Boolean).join(" · "); }
    note(text, seconds = 6, ...more) { if (!this.box) return; const n = this.box.querySelector(".film-say"); clearTimeout(this.noteTimer); n.textContent = text || ""; n.append(...more); if (text && seconds) this.noteTimer = setTimeout(() => { n.textContent = ""; }, seconds * 1000); if (text) this.stir(); }
    badge() { const b = this.box.querySelector(".film-badge"), on = !this.song.unsure; b.hidden = false; b.textContent = on ? "On the beat" : "By time"; b.style.setProperty("--dot", on ? "#7ccf8a" : "#e9b04a"); if (!on && !this.sound && !this.saidTime) { this.saidTime = true; this.explain(); } }
    explain() {
      if (!this.song.unsure) { this.note(({ own: "Flash plays this song itself, so the cuts are on its real beats.", match: "Another app plays this. I found the beats in the same recording.", room: "I hear the beats through the microphone." }[this.beat] || "The cuts are on the song's real beats.") + " If the picture feels early or late, press [ or ].", 9); return; }
      if (this.sound) { this.note("Still hearing the song. The cuts land on its beats in a moment.", 5); return; } const more = []; if (navigator.mediaDevices && !this.mic) { const k = el("button", "film-key small", `${this.hooks.icon("mic")}Listen with the microphone`); k.type = "button"; k.onclick = () => this.room(); more.push(k); } this.note("Another app plays this and I can't hear it, so I know where the song is but not its beats.", 12, ...more);
    }

    // Saving ---------------------------------------------------------------
    menu() {
      const m = this.box.querySelector(".film-menu"); if (!m.hidden) { this.menuOff(); return; } const d = this.director, t = Math.min(this.clock.time(), this.duration || 1e9), from = d.begin || 0, whole = this.song.unsure ? this.duration : this.duration || this.song.read.heardTo, rows = [];
      if (t - from > 3 && !(whole && from < 0.6 && t > whole - 1)) rows.push(["What I've watched", `${mmss(from)} to ${mmss(t)}`, () => this.save({ from, to: t, director: d.kept(from, t) })]); if (whole) rows.push(["The whole song", mmss(whole), () => this.save(this.whole1(whole))]); m.innerHTML = ""; for (const [name, more, act] of rows) { const b = el("button"); b.type = "button"; b.setAttribute("role", "menuitem"); b.append(name, Object.assign(el("small"), { textContent: more })); b.onclick = () => { this.menuOff(); act(); }; m.append(b); } if (!rows.length) { this.note("Watch a little of it first.", 3); return; } m.hidden = false; m.firstChild.focus();
    }
    menuOff() { const m = this.box && this.box.querySelector(".film-menu"); if (m) m.hidden = true; }
    // The whole song: what you watched as it was, the rest as it would be.
    whole1(to) { const d = this.director; if ((d.begin || 0) < 0.6) { d.extend(to + 1); return { from: 0, to, whole: true, director: d.kept(0, to) }; } const w = new F.Director(this.song, { seed: d.seed, story: d.story.name }); w.steer = { ...d.steer }; w.plan = d.plan; w.recipes = d.recipes; w.gentle = d.gentle; w.from(0); w.extend(to + 1); return { from: 0, to, whole: true, director: w.kept(0, to) }; }
    // Asked in words: the whole song when it is known, else what was watched.
    keep() { const d = this.director, t = this.clock.time(), whole = this.song.unsure ? this.duration : this.duration || this.song.read.heardTo; if (whole) this.save(this.whole1(whole)); else if (t - (d.begin || 0) > 3) this.save({ from: d.begin || 0, to: t, director: d.kept(d.begin || 0, t) }); else this.note("Watch a little of it first.", 3); }
    save(what) {
      if (this.savers.size) { this.note("One film is being saved already.", 3); return; } const s = new Saver(this, what, this.hooks), pill = el("div", "film-saving", `<span></span><button type="button">Cancel</button>`), word = pill.firstChild; pill.setAttribute("role", "status"); word.textContent = "Saving the video"; pill.lastChild.onclick = () => s.stop(); (document.fullscreenElement || document.body).appendChild(pill); this.savers.add(s); const stay = (e) => { e.preventDefault(); }; addEventListener("beforeunload", stay);
      s.run((p) => { word.textContent = `Saving the video, ${Math.round(p * 100)}%`; }).then((r) => { this.hooks.toast(`Saved as ${r.name}${r.sound ? "" : ", without sound: another app has the song"}`); if (this.hooks.saved) this.hooks.saved(r); if (this.box) this.note(`Saved: ${r.path}`, 10); }, (error) => { if (error.message !== "stopped") this.hooks.toast(error.message); }).finally(() => { pill.remove(); this.savers.delete(s); removeEventListener("beforeunload", stay); });
    }

    key(e) {
      if (!this.box || e.isComposing) return; const typing = e.target && e.target.matches && e.target.matches("input"), k = e.key; if (k === "Tab") { this.stir(); this.trap(e); return; } if (e.ctrlKey || e.metaKey || e.altKey) return;
      if (k === "Escape") { e.preventDefault(); e.stopPropagation(); if (!this.box.querySelector(".film-menu").hidden) this.menuOff(); else if (typing) this.box.focus(); else if (document.fullscreenElement) document.exitFullscreen(); else this.close(); return; } e.stopPropagation(); this.stir(); if (typing) return;
      if (k === "f" || k === "F") { e.preventDefault(); this.full(); } else if (k === "[" || k === "]") { this.clock.nudge = clamp(this.clock.nudge + (k === "]" ? 0.02 : -0.02), -0.6, 0.6); keep("nudge", this.clock.nudge.toFixed(2)); this.note(`Picture ${Math.abs(Math.round(this.clock.nudge * 1000))} ms ${this.clock.nudge < 0 ? "later" : "earlier"}`, 2); } else if (k.length === 1 && /\S/.test(k) && !(e.target.matches && e.target.matches("button"))) this.box.querySelector("input").focus(); // typing goes in the box
    }
    trap(e) { const all = [...this.box.querySelectorAll("button, input")].filter((n) => n.offsetParent); if (!all.length) return; const a = document.activeElement, i = all.indexOf(a); if (e.shiftKey ? i <= 0 : i === all.length - 1) { e.preventDefault(); all[e.shiftKey ? all.length - 1 : 0].focus(); } e.stopPropagation(); }
    stir(stay = false) { if (!this.box) return; this.box.classList.remove("quiet"); clearTimeout(this.quiet); if (!stay) this.quiet = setTimeout(() => { if (!this.box) return; const m = this.box.querySelector(".film-menu"); if (!m.hidden || this.talking || this.over || this.lost || this.box.querySelector("input").value || this.deck.matches(":hover")) { this.stir(); return; } this.box.classList.add("quiet"); }, 3200); }
    async full() { try { if (document.fullscreenElement) await document.exitFullscreen(); else await this.box.requestFullscreen(); } catch (_) { this.note("It fills this window; this browser has no full screen for it.", 3); } }
    async awake() { try { if (navigator.wakeLock) this.lock = await navigator.wakeLock.request("screen"); } catch (_) { /* the screen may dim */ } }

    close() {
      if (!this.box) return; const box = this.box; this.box = null; cancelAnimationFrame(this.running); clearTimeout(this.timer); clearTimeout(this.quiet); clearTimeout(this.noteTimer); this.round++; if (this.talking) this.talking.finish(); if (this.ear) this.ear.close(); if (this.crew) this.crew.terminate(); if (this.lock) this.lock.release().catch(() => {});
      removeEventListener("keydown", this.keys, true); removeEventListener("resize", this.fits); document.removeEventListener("visibilitychange", this.seen); document.removeEventListener("fullscreenchange", this.fulls); if (document.fullscreenElement === box) document.exitFullscreen().catch(() => {}); for (const pill of box.querySelectorAll(".film-saving")) document.body.appendChild(pill);
      const reel = this.reel; this.reel = null; box.classList.add("leaving"); setTimeout(() => { box.remove(); if (reel) reel.engine.close(); }, 260); if (this.was && this.was.focus) this.was.focus({ preventScroll: true }); if (this.hooks.closed) this.hooks.closed();
    }
  }
  const load = (k) => { try { return localStorage.getItem(`flash-film-${k}`); } catch (_) { return null; } }, keep = (k, v) => { try { localStorage.setItem(`flash-film-${k}`, v); } catch (_) { /* fine */ } };
  Object.assign(F, { SAVE: [1920, 804], Show, Clock, Saver, Listener });
})(typeof window === "undefined" ? globalThis : window);
