import base64, io, time, json
from PIL import Image
from playwright.sync_api import sync_playwright
PAGE = "data:text/html,<body style='margin:0;font:20px sans-serif'><div id=a style='width:100px;height:100px;background:red'></div>Some words<script>let n=0;(function g(){n++;a.style.marginLeft=(n%25200)+'px';requestAnimationFrame(g)})()</script>"
def run(p, name, launch=None, ctx=None, metrics=None, cast=None, pre=None):
    try:
        b = p.chromium.launch(**(launch or {}))
        c = b.new_context(**(ctx or {"viewport": {"width": 960, "height": 600}}))
        page = c.new_page(); page.goto(PAGE)
        cdp = c.new_cdp_session(page); got = []
        def on(f):
            got.append((time.time(), f["data"], f["metadata"]))
            cdp.send("Page.screencastFrameAck", {"sessionId": f["sessionId"]})
        cdp.on("Page.screencastFrame", on)
        for m, a in pre or []: cdp.send(m, a)
        if metrics: cdp.send("Emulation.setDeviceMetricsOverride", metrics)
        cdp.send("Page.startScreencast", {"format": "jpeg", "quality": 90, **(cast or {})})
        page.wait_for_timeout(1500)
        im = Image.open(io.BytesIO(base64.b64decode(got[-1][1]))) if got else None
        t = time.time(); s = cdp.send("Page.captureScreenshot", {"format": "jpeg", "quality": 90, "optimizeForSpeed": True}); t = time.time() - t
        si = Image.open(io.BytesIO(base64.b64decode(s["data"])))
        # sharp or blown up: how hard the edge of the red box is
        def edge(i):
            if i is None: return None
            row = [i.convert("RGB").getpixel((x, i.height // 12))[1] for x in range(i.width)]
            return sum(1 for a, z in zip(row, row[1:]) if 12 < abs(a - z)), 
        print("PROBE", name, "frame", im and im.size, "fps", round(len(got) / 1.5, 1), "edge", edge(im), "shot", si.size, round(t * 1000), "ms", "dpr", page.evaluate("[devicePixelRatio, innerWidth]"), {k: got[-1][2].get(k) for k in ("deviceWidth", "deviceHeight", "pageScaleFactor")} if got else "")
        b.close()
    except Exception as e:
        print("PROBE", name, "failed", str(e)[:300])
M = {"width": 1280, "height": 800, "deviceScaleFactor": 1.5, "mobile": False}
F = {"args": ["--force-device-scale-factor=2"]}
def shots(p, name, metrics):
    b = p.chromium.launch(**F)
    c = b.new_context(viewport={"width": 1280, "height": 800}); page = c.new_page(); page.goto(PAGE)
    cdp = c.new_cdp_session(page)
    if metrics: cdp.send("Emulation.setDeviceMetricsOverride", metrics)
    for how in ("css", "device"):
        t = time.time(); im = Image.open(io.BytesIO(page.screenshot(scale=how))); print("PROBE", name, how, im.size, round((time.time() - t) * 1000), "ms")
    page.mouse.move(640, 400); print("PROBE mouse", page.evaluate("new Promise(y => { addEventListener('mousemove', e => y([e.clientX, e.clientY])); setTimeout(() => y('none'), 1500); })") if False else "")
    b.close()
with sync_playwright() as p:
    for d in (1, 1.5, 2):
        run(p, f"flag2 dsf{d}", launch=F, metrics={**M, "deviceScaleFactor": d})
        run(p, f"flag2 dsf{d} max1430", launch=F, metrics={**M, "deviceScaleFactor": d}, cast={"maxWidth": 1430, "maxHeight": 894})
        shots(p, f"shot flag2 dsf{d}", {**M, "deviceScaleFactor": d})
    shots(p, "shot flag2 none", None)
    run(p, "1x", metrics={**M, "deviceScaleFactor": 1})
    run(p, "flag2 q80", launch=F, metrics={**M, "deviceScaleFactor": 2}, cast={"quality": 80})
