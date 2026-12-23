/* The reel: plays the director's shots in order at any song time, with
   what joins them (cuts, dissolves, black before a drop, the title), and
   keeps the places ahead built before they are needed. */
(function (root) {
  "use strict";
  const F = root.FlashFilm, { smooth } = F;
  class Reel {
    constructor(gl, song, director, { makeCanvas, title = "", by = "", font = "Georgia, serif", detail = {} } = {}) { this.engine = new F.Engine(gl); this.song = song; this.director = director; this.stage = new F.Stage(this.engine, { people: director.lead, other: director.other, ...detail }); this.makeCanvas = makeCanvas; this.title = title; this.by = by; this.font = font; this.cast(); }
    cast() { this.stage.cast = { lead: this.director.lead, other: this.director.other }; this.stage.recipes = { ...(this.recipes || {}), ...(this.director.recipes || {}) }; }
    size(w, h) { this.engine.size(w, h); this.lettered = ""; }
    // The title, set small like a film's, never over the whole picture.
    letter(name, by) {
      const { w, h } = this.engine, key = `${name}|${by}|${w}|${h}`; if (this.lettered === key || !this.makeCanvas) return; this.lettered = key; const W = Math.min(1920, Math.max(960, w)), H = Math.round(W * h / w), c = this.makeCanvas(W, H), g = c.getContext("2d"); g.clearRect(0, 0, W, H); if (!name) { this.engine.words(c); return; }
      let size = H * 0.092; g.font = `${size}px ${this.font}`; const max = W * 0.62; while (g.measureText(name).width > max && size > H * 0.04) { size *= 0.94; g.font = `${size}px ${this.font}`; } g.textAlign = "left"; g.textBaseline = "alphabetic"; g.fillStyle = "rgba(255,248,236,0.96)"; const x = W * 0.07, y = H * 0.84; g.shadowColor = "rgba(0,0,0,0.45)"; g.shadowBlur = H * 0.03; g.fillText(name, x, y);
      if (by) { const s = Math.max(H * 0.03, size * 0.33); g.font = `${s}px ${this.font}`; g.fillStyle = "rgba(255,248,236,0.78)"; g.fillText(by, x + size * 0.04, y + s * 1.75); } this.engine.words(c);
    }
    shotAt(t) { const l = this.director.shots; for (let i = l.length - 1; i >= 0; i--) if (t >= l[i].from) return i; return 0; }
    // Sees that the places and people coming up are built, or being built.
    ready(t, ahead = 16) {
      const d = this.director, S = this.stage; d.extend(t + ahead + 6); this.cast(); const i = this.shotAt(t), near = new Set();
      for (let k = i; k < d.shots.length && d.shots[k].from < t + ahead; k++) { near.add(S.key(d.shots[k])); if (near.size > S.room) break; for (const who of S.who(d.shots[k])) { if (S.crew) S.wantBody(who); else S.body(who); } if (S.crew) S.want(d.shots[k]); else S.prepare(d.shots[k]); }
    }
    // Whether all that T shows is built (saving waits for it; live, the shot
    // before holds instead).
    settled(t) { const S = this.stage, i = this.shotAt(t); return this.director.shots.slice(Math.max(0, i - 1), i + 2).every((s) => t < s.from - 1 || t > s.to + 1 || (S.has(s) && S.hasPeople(s))); }
    draw(t) {
      const d = this.director, E = this.engine; d.extend(t + 10); this.cast(); this.song.nowAt = t; let i = this.shotAt(t); const S = this.stage, can = (x) => S.has(x) && (x.cast === "none" || S.hasPeople(x));
      // A place still being built: the shot before it holds a little longer,
      // so there is always a moving picture.
      while (i > 0 && !can(d.shots[i])) i--; if (!can(d.shots[i])) { if (!this.drawn) return null; return this.drawn; } const s = d.shots[i], next = d.shots[i + 1], beat = 60 / this.song.bpm; let type = 0;
      if (this.title) { const a = (d.begin || 0) + Math.min(1.2, beat * 2), hold = Math.max(4.2, beat * 8); type = smooth(a, a + 1.1, t) * (1 - smooth(a + hold, a + hold + 1.2, t)); if (type > 0) this.letter(this.title, this.by); }
      const at = (shot, time) => { const m = this.stage.moment(shot, time, this.song); if (shot.aurora) m.look.aurora = 0.55 * shot.aurora; let fade = 1; const age = time - shot.from; if (shot.enter === "fade") fade *= smooth(0, 1.6, age); if (shot.enter === "slam") { const f = Math.exp(-age * 9); m.flash = [0.55 * f, 0.5 * f, 0.44 * f]; } if (shot.black && time > shot.to - shot.black && time < shot.to + 0.2) fade = 0; if (shot.end) fade *= 1 - smooth(shot.to - Math.min(3.2, (shot.to - shot.from) * 0.6), shot.to - 0.15, time); if (this.over !== undefined && time > this.over - 2.5) fade *= 1 - smooth(this.over - 2.5, this.over - 0.1, time); m.fade = fade; m.type = type; return m; };
      // A dissolve draws both sides of it.
      const len = Math.min(1.5, beat * 2); if (next && can(next) && next.enter === "dissolve" && t > next.from - len / 2 && s.to - s.from > len) { E.draw(at(next, t), { hold: true }); E.draw(at(s, t), { other: smooth(next.from - len / 2, next.from + len / 2, t) }); } else if (s.enter === "dissolve" && i > 0 && can(d.shots[i - 1]) && t < s.from + len / 2) { E.draw(at(d.shots[i - 1], t), { hold: true }); E.draw(at(s, t), { other: 1 - smooth(s.from - len / 2, s.from + len / 2, t) }); } else E.draw(at(s, t)); this.shot = this.drawn = s; return s;
    }
  }
  F.Reel = Reel;
})(typeof window === "undefined" ? globalThis : window);
