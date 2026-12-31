"""How quick, smooth and sharp Flash's browser is, for the person driving
it in the panel and for the agent. Run by hand:

    python tests/browser_bench.py [chromium|webkit|agent]
"""

# pylint: disable=C0115,C0116,W0212,W0621

import json
import os
import statistics
import sys
import tempfile
import threading
import time
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

STYLE = ("<meta charset=utf-8><style>body{margin:0;font:16px sans-serif}"
         "</style>")
PAGES = {
    "click.html": STYLE + """<title>Click</title>
<body style="height:100vh;background:#fff" onmousedown="document.body.style
.background=(window.on=!window.on)?'#0000ff':'#ffffff'">Press anywhere""",
    "move.html": STYLE + """<title>Move</title><body style="height:100vh">
<script>let n=0;(function go(){n++;document.body.style.background=
n%2?'#ff0000':'#00ff00';window.frames_drawn=n;requestAnimationFrame(go)})()
</script>""",
    "long.html": STYLE + "<title>Long</title><style>p{margin:0;height:40px}"
    "body{background:linear-gradient(#e02020,#2020e0 100px,#20e020 200px,"
    "#e02020 300px) 0 0/100% 300px}</style>" + "".join(
        f"<p>Line {n} of a long page with words to read on it"
        for n in range(800)) + """<script>window.frames_drawn=0;(function go()
{window.frames_drawn++;requestAnimationFrame(go)})()</script>""",
    "form.html": STYLE + """<title>Form</title><form onsubmit="document.title
='sent';document.body.innerHTML='<h1>Thanks '+this.name.value+'</h1>';
return false"><p>Name <input name=name><p>Email <input name=email><p>Size
<select name=size><option>Small<option>Large</select><p><label><input
type=checkbox name=ok> I would like news</label><p><button>Send</button>
</form>""",
}
# A page that never goes quiet, as one with a chat or statistics on it.
PAGES["busy.html"] = PAGES["form.html"] + """<script>setInterval(()=>
fetch('form.html?'+Math.random()),150)</script>"""


class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *args):  # pylint: disable=arguments-differ
        pass


def serve():
    folder = Path(tempfile.mkdtemp())
    for name, text in PAGES.items():
        (folder / name).write_text(text, encoding="utf-8")
    files = ThreadingHTTPServer(("127.0.0.1", 0), partial(
        Quiet, directory=str(folder)))
    threading.Thread(target=files.serve_forever, daemon=True).start()
    return folder, f"http://127.0.0.1:{files.server_address[1]}/"


PROBE = """() => {
  const c = document.createElement('canvas'); c.width = c.height = 1;
  const g = c.getContext('2d', { willReadFrequently: true });
  window.seen = (fx = 0.5, fy = 0.5) => {
    const n = document.querySelector('.browser-view.shown canvas')
      || document.querySelector('.browser-shot img');
    const w = n.naturalWidth || n.width, h = n.naturalHeight || n.height;
    if (!w) return [0, 0, 0];
    g.drawImage(n, Math.floor(w * fx), Math.floor(h * fy), 1, 1, 0, 0, 1, 1);
    return [...g.getImageData(0, 0, 1, 1).data].slice(0, 3); };
  window.apart = (a, b) => Math.abs(a[0] - b[0]) + Math.abs(a[1] - b[1])
    + Math.abs(a[2] - b[2]) > 40;
  window.changes = (ms) => new Promise((yes) => {
    const from = performance.now(), at = []; let last = seen(), n = 0;
    (function look() { const now = seen(); n++;
      if (apart(now, last)) { at.push(performance.now() - from); last = now; }
      if (performance.now() - from < ms) requestAnimationFrame(look);
      else yes({ at, looks: n }); })(); });
  window.until = (what) => new Promise((yes) => {
    const node = document.querySelector('.browser-view');
    const was = seen(); let from = 0;
    node.addEventListener(what, () => { from = performance.now(); },
      { capture: true, once: true });
    (function look() {
      if (from && apart(seen(), was)) yes(performance.now() - from);
      else if (from && performance.now() - from > 5000) yes(5000);
      else requestAnimationFrame(look); })(); });
}"""


def show(path):
    """A picture put into the log, for a machine nobody sits at."""

    import base64
    import io

    from PIL import Image

    picture = Image.open(path).convert("RGB")
    picture.thumbnail((1300, 1300))
    out = io.BytesIO()
    picture.save(out, "JPEG", quality=70)
    print("PICTURE", path, base64.b64encode(out.getvalue()).decode())


def panel(engine):
    from playwright.sync_api import sync_playwright

    from flash import browser, web

    folder, here = serve()
    server = web.Server(0)
    threading.Thread(target=server.serve_forever,
                     kwargs={"poll_interval": 0.02}, daemon=True).start()
    found = {}

    def go(name):
        page.click(".browser-view .url")
        page.keyboard.type(here + name)
        page.keyboard.press("Enter")

    def remote(code):
        return browser._on_browser_thread(
            lambda: browser._session.page.evaluate(code))()

    remote_lens = browser._on_browser_thread(
        lambda: browser._session.lens(browser._session.page))

    with sync_playwright() as driver:
        sized = {} if hasattr(browser, "tabs") else {
            "width": 1280, "height": 800}
        assert not browser.open_page(here + "click.html", wait_ms=0, **sized)
        shot = folder / "shot.png"
        browser.snapshot(shot, full_page=False)
        kept = web.workspace.keep_file(str(shot))
        chat = server.session.new_chat()
        server.session.emit(chat, {
            "type": "browser", **kept, "run": "bench", "title": "Bench",
            "url": browser.where()[0], "note": "Opened"})
        ui = getattr(driver, engine).launch()
        page = ui.new_page(viewport={"width": 1800, "height": 1000},
                           device_scale_factor=2)
        page.goto(server.url)
        page.wait_for_function("!loading")
        # A new Flash's welcome would come over the page.
        page.evaluate("window.openSetup = async () => {}; closeSetup()")
        page.evaluate("(id) => switchTo(id)", chat.id)
        page.click(".browser-card")
        page.wait_for_timeout(1000)
        if page.locator(".browser-view.shown").count():
            box = page.locator(".browser-shot").bounding_box()
            page.mouse.click(box["x"] + 300, box["y"] + 300)
        elif page.locator(".browser-view .take").is_visible():
            page.click(".browser-view .take")
        page.evaluate(PROBE)
        page.wait_for_timeout(1500)
        box = page.locator(".browser-shot").bounding_box()
        middle = (box["x"] + box["width"] / 2, box["y"] + 150)
        page.mouse.move(*middle)

        times = []
        for _ in range(15):
            asked = page.evaluate_handle("() => ({ is: until('mousedown') })")
            page.mouse.down()
            page.mouse.up()
            times.append(page.evaluate("(a) => a.is", asked))
            page.wait_for_timeout(250)
        found["click to picture, ms"] = [round(statistics.median(times)),
                                         round(max(times))]
        found["picture sharpness"] = page.evaluate("""() => {
          const n = document.querySelector('.browser-view.shown canvas')
            || document.querySelector('.browser-shot img');
          const w = n.naturalWidth || n.width;
          const box = n.getBoundingClientRect();
          return { picture: w, on_screen: Math.round(box.width * 2),
                   share: +(w / (box.width * 2)).toFixed(2) }; }""")
        go("move.html")
        page.wait_for_timeout(1500)
        before = remote("window.frames_drawn")
        said = page.evaluate("changes(3000)")
        gaps = [b - a for a, b in zip(said["at"], said["at"][1:])]
        found["pictures a second"] = round(len(said["at"]) / 3, 1)
        found["longest gap, ms"] = round(max(gaps or [3000]))
        found["page's own frames a second"] = round(
            (remote("window.frames_drawn") - before) / 3, 1)
        found["panel's own frames a second"] = round(said["looks"] / 3, 1)

        go("long.html")
        page.wait_for_timeout(1500)
        page.mouse.move(*middle)
        times = []
        for _ in range(12):
            asked = page.evaluate_handle("() => ({ is: until('wheel') })")
            page.mouse.wheel(0, 70)
            times.append(page.evaluate("(a) => a.is", asked))
            page.wait_for_timeout(200)
        found["wheel to picture, ms"] = [round(statistics.median(times)),
                                         round(max(times))]
        drawn, acts = [], []
        lens = remote_lens()
        was_acts = browser._user_act
        lens.cdp.on("Page.screencastFrame",
                    lambda f: drawn.append((time.monotonic(),
                                            len(f["data"]) // 1024)))

        def counted(kind, *more):
            began = time.monotonic()
            try:
                return was_acts(kind, *more)
            finally:
                acts.append((began, time.monotonic() - began, more[5]))

        browser._user_act = counted
        before = remote("window.frames_drawn")
        asked = page.evaluate_handle("() => ({ is: changes(2500) })")
        for _ in range(80):
            page.mouse.wheel(0, 30)
            page.wait_for_timeout(16)
        said = page.evaluate("(a) => a.is", asked)
        browser._user_act = was_acts
        print("SCROLL", len(acts), "acts in", round(acts[-1][0] - acts[0][0],
              2), "s, longest", round(max(a[1] for a in acts), 3),
              "frames", len(drawn), "in",
              round(drawn[-1][0] - drawn[0][0], 2), "KB", drawn[-1][1],
              "seen", len(said["at"]), "gaps", [round(1000 * (b[0] - a[0]))
              for a, b in zip(drawn, drawn[1:])], [round(a[2]) for a in acts])
        found["scrolling, pictures a second"] = round(
            len(said["at"]) * 1000 / (said["at"][-1] - said["at"][0]), 1)
        found["page's own frames a second, scrolling"] = round(
            (remote("window.frames_drawn") - before) / 2.5, 1)
        found["panel's own frames a second, scrolling"] = round(
            said["looks"] / 2.5, 1)
        times = []
        for name in ("move.html", "click.html", "long.html"):
            page.click(".browser-view .url")
            page.keyboard.type(here + name)
            asked = page.evaluate_handle("() => ({ is: until('keydown') })")
            page.keyboard.press("Enter")
            times.append(page.evaluate("(a) => a.is", asked))
            page.wait_for_timeout(700)
        found["address to picture, ms"] = [round(t) for t in times]
        Path("out").mkdir(exist_ok=True)
        go("form.html")
        page.wait_for_timeout(500)
        page.click(".browser-view [data-newtab]")
        page.keyboard.type(here + "long.html")
        page.keyboard.press("Enter")
        page.mouse.move(400, 500)
        page.wait_for_timeout(1200)
        page.screenshot(path=f"out/panel-{engine}.png")
        ui.close()
        if os.environ.get("SHOW_IN_LOG"):
            show(f"out/panel-{engine}.png")
    browser.take_control(False)
    browser.close_session()
    return found


def agent():
    from flash import browser, theme, tools

    _, here = serve()
    tools.model_sees_images = lambda *_: True
    shown = []
    theme.route_output(lambda *a: shown.append(a)) if hasattr(
        theme, "route_output") else None
    found = {}

    def timed(name, *steps):
        from_ = time.perf_counter()
        for step in steps:
            step()
        found[name] = {"calls": len(steps),
                       "seconds": round(time.perf_counter() - from_, 2)}

    def do(*args, **kwargs):
        def step():
            said = tools.interact(*args, **kwargs)
            assert "did not work" not in said, said
        return step

    def form(page):
        return (lambda: tools.open_page(here + page),
                do("fill", "[name=name]", "Sam"),
                do("fill", "[name=email]", "sam@example.com"),
                do("select", "[name=size]", "Large"),
                do("click", "[name=ok]"), do("click", "Send"))

    timed("open a page", lambda: tools.open_page(here + "click.html"))
    timed("open a second page", lambda: tools.open_page(here + "long.html"))
    timed("open a page that never goes quiet",
          lambda: tools.open_page(here + "busy.html"))
    timed("a click on it", do("click", "[name=ok]"))
    if hasattr(browser, "tabs"):
        def at_once(page):
            return (lambda: tools.open_page(here + page),
                    do(steps=[
                        {"action": "fill", "selector": "[name=name]",
                         "value": "Sam"},
                        {"action": "fill", "selector": "[name=email]",
                         "value": "sam@example.com"},
                        {"action": "select", "selector": "[name=size]",
                         "value": "Large"},
                        {"action": "click", "selector": "[name=ok]"},
                        {"action": "click", "selector": "Send"}]))
        timed("the form in steps", *at_once("form.html"))
        assert browser.where()[1] == "sent"
        timed("the form in steps, never quiet", *at_once("busy.html"))
        assert browser.where()[1] == "sent"
    timed("fill in and send a form", *form("form.html"))
    assert browser.where()[1] == "sent"
    timed("the same on a page that never goes quiet", *form("busy.html"))
    assert browser.where()[1] == "sent"
    browser.close_session()
    return found


if __name__ == "__main__":
    os.environ.setdefault("NO_COMMAND_CONFIRMATION", "1")
    sys.path.insert(0, str(Path(__file__).parent.parent))
    asked = sys.argv[1] if len(sys.argv) > 1 else "chromium"
    print("BENCH", asked, json.dumps(
        agent() if asked == "agent" else panel(asked), indent=1))
    sys.stdout.flush()
    os._exit(0)
