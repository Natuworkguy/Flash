"""What the panel's drawing costs, a way at a time."""
import sys
import threading

import browser_bench as b
from playwright.sync_api import sync_playwright

from flash import browser, web

RATE = """(ms) => new Promise((yes) => { let n = 0, d = drawn.n, long = 0;
 const from = performance.now(); let was = from; (function on() { n++;
 const now = performance.now(); long = Math.max(long, now - was); was = now;
 if (now - from < ms) requestAnimationFrame(on);
 else yes([+(n * 1000 / (now - from)).toFixed(1),
   +((drawn.n - d) * 1000 / (now - from)).toFixed(1), Math.round(long),
   drawn.t.slice(-8)]); })(); })"""
WAYS = {
    "now": "",
    "opaque pen": "live.pen = null; { const c = live.canvas.cloneNode(); "
    "live.canvas.replaceWith(c); live.canvas = c; c.hidden = false;"
    "live.pen = c.getContext('2d', { alpha: false }); }",
    "plain box": "live.canvas.style.cssText += ';border-radius:0;"
    "box-shadow:none'",
    "own layer": "live.canvas.style.willChange = 'transform'",
    "img": """window.liveDraw = async (me) => {
      if (me.drawing) return; me.drawing = true;
      if (!me.img) { me.img = new Image(); me.img.style.cssText =
        'display:block;width:100%';
        me.canvas.after(me.img); me.canvas.style.display = 'none'; }
      while (me.waiting && !me.over) { const p = me.waiting; me.waiting = null;
        const t = performance.now();
        const u = URL.createObjectURL(new Blob([p], { type: 'image/jpeg' }));
        const old = me.img.src; me.img.src = u;
        try { await me.img.decode(); } catch (_) {}
        if (old) URL.revokeObjectURL(old);
        drawn.n++; drawn.t.push(Math.round(performance.now() - t)); }
      me.drawing = false; }""",
}


def main(engine):
    folder, here = b.serve()
    server = web.Server(0)
    threading.Thread(target=server.serve_forever, daemon=True,
                     kwargs={"poll_interval": 0.02}).start()
    with sync_playwright() as driver:
        page = getattr(driver, engine).launch().new_page(
            viewport={"width": 1500, "height": 950}, device_scale_factor=2)
        page.goto(server.url)
        page.wait_for_timeout(2500)
        page.evaluate("window.openSetup = async () => {}; closeSetup();"
                      "openMyBrowser(%r)" % (here + "move.html"))
        page.wait_for_timeout(4000)
        page.evaluate("""() => { window.drawn = { n: 0, t: [] };
          window.make = createImageBitmap; let t = 0;
          window.createImageBitmap = async (...a) => { t = performance.now();
            const got = await make(...a); drawn.n++;
            drawn.t.push(Math.round(performance.now() - t)); return got; }; }
        """)
        print("SIZE", page.evaluate("[live.canvas.width, live.canvas.height,"
                                    "devicePixelRatio, live.size]"))
        for name, how in WAYS.items():
            if how:
                page.evaluate("() => { %s }" % how)
            page.wait_for_timeout(500)
            print("WAY", name, page.evaluate(RATE, 3000), flush=True)
        page.evaluate(b.PROBE)
        print("WAY", "img, looked at", page.evaluate(
            "async () => { const c = changes(3000); return [await (%s)(2900),"
            "(await c).looks]; }" % RATE))
        page.evaluate("dropLive()")
        page.wait_for_timeout(1000)
        print("WAY", "nothing moving", page.evaluate(RATE, 2000))
    browser.close_session()
    server.shutdown()


if __name__ == "__main__":
    main(sys.argv[1])
