/* The crew: builds the film's places and people off to the side, so the
   picture never waits for one. Runs as a worker. */
/* global importScripts, FlashFilm */
importScripts("kit.js", "places.js", "stage.js");
self.onmessage = (e) => {
  const m = e.data;
  // The copies handed over are cut to what they hold, then moved, not copied.
  const pack = (g) => ({ ...g, data: g.data.slice(), index: g.index.slice() });
  if (m.set) {
    const set = FlashFilm.makeSet(m.set); set.geos = set.geos.map(pack); set.shapes = set.shapes.map(pack);
    self.postMessage({ key: m.set.key, set }, [...set.geos, ...set.shapes].flatMap((g) => [g.data.buffer, g.index.buffer]));
  }
  if (m.body) { const skin = pack(FlashFilm.makeBody(m.body, m.step)); self.postMessage({ body: m.body, skin }, [skin.data.buffer, skin.index.buffer]); }
};
