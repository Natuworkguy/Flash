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
M = {"width": 960, "height": 600, "deviceScaleFactor": 1.5, "mobile": False}
with sync_playwright() as p:
    run(p, "plain")
    run(p, "dsf1.5", metrics=M)
    run(p, "dsf1.5 max", metrics=M, cast={"maxWidth": 1440, "maxHeight": 900})
    run(p, "context dsf2", ctx={"viewport": {"width": 960, "height": 600}, "device_scale_factor": 2})
    run(p, "context dsf2 max", ctx={"viewport": {"width": 960, "height": 600}, "device_scale_factor": 2}, cast={"maxWidth": 1920, "maxHeight": 1200})
    run(p, "scale param", metrics={**M, "deviceScaleFactor": 1, "scale": 1.5})
    run(p, "scale+dsf", metrics={**M, "scale": 1.5})
    run(p, "flag2 dsf0", launch={"args": ["--force-device-scale-factor=1.5"]}, metrics={**M, "deviceScaleFactor": 0})
    run(p, "flag2 noviewport", launch={"args": ["--force-device-scale-factor=1.5", "--window-size=960,600"]}, ctx={"no_viewport": True})
    run(p, "flag2 dsf1.5", launch={"args": ["--force-device-scale-factor=1.5"]}, metrics=M)
    run(p, "visible size", metrics=M, pre=[("Emulation.setVisibleSize", {"width": 1440, "height": 900})])
    for ch in ("chromium", "chrome"):
        run(p, ch + " new headless", launch={"channel": ch}, metrics=M)
        run(p, ch + " new flag", launch={"channel": ch, "args": ["--force-device-scale-factor=1.5"]}, metrics={**M, "deviceScaleFactor": 0})
        run(p, ch + " new flag dsf", launch={"channel": ch, "args": ["--force-device-scale-factor=1.5"]}, metrics=M)
