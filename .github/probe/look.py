"""Flash as the Start menu shortcut starts it, its Settings in Edge, and
every console window that shows meanwhile."""
import ctypes
import json
import os
import subprocess
import sys
import threading
import time
from ctypes import wintypes
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
OUT = Path("out")
OUT.mkdir(exist_ok=True)
u = ctypes.windll.user32
seen = {}
CB = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
start = time.time()
stop = threading.Event()


def look(h, _):
    if not u.IsWindowVisible(h):
        return True
    c = ctypes.create_unicode_buffer(200)
    u.GetClassNameW(h, c, 200)
    if c.value in ("ConsoleWindowClass", "CASCADIA_HOSTING_WINDOW_CLASS") \
            and h not in seen:
        t = ctypes.create_unicode_buffer(300)
        u.GetWindowTextW(h, t, 300)
        pid = wintypes.DWORD()
        u.GetWindowThreadProcessId(h, ctypes.byref(pid))
        seen[h] = (round(time.time() - start, 1), t.value, pid.value)
        print("WINDOW", seen[h], flush=True)
    return True


def watch():
    cb = CB(look)
    while not stop.is_set():
        u.EnumWindows(cb, 0)
        time.sleep(0.01)


threading.Thread(target=watch, daemon=True).start()
# does the watcher see one at all
quiet = Path(sys.executable).with_name("pythonw.exe")
subprocess.run([str(quiet), "-c",
                "import subprocess;subprocess.run(['ping','-n','2','127.0.0.1'])"])
print("watcher saw a plain one:", len(seen), flush=True)
seen.clear()
probe = OUT.resolve() / "popen.log"
sys.path.insert(0, os.getcwd())
from flash import launcher  # noqa: E402

from flash import extensions  # noqa: E402

there = Path(os.environ["EXT"])
print("EXT", extensions.install(there, "github@Natuworkguy/flash-chatgpt"))
launcher._write_entry()
cmd = launcher.command()
print("CMD", cmd, flush=True)
subprocess.Popen(cmd, cwd=str(Path.home()),
                 env={**os.environ, "PROBE_LOG": str(probe),
                      "PYTHONPATH": str(Path(__file__).resolve().parent)})
run = Path.home() / ".flash"
found = None
for _ in range(120):
    time.sleep(0.5)
    for p in run.rglob("running.json"):
        try:
            found = json.loads(p.read_text("utf-8"))
        except ValueError:
            pass
    if found:
        break
log = run / "background.log"
if log.exists():
    print("LOG", log.read_text("utf-8", "replace")[-3000:])
print("windows while starting:", len(seen), flush=True)
print("FILES", [str(p) for p in run.rglob("*")][:60])
url = found["url"]
from playwright.sync_api import sync_playwright  # noqa: E402

TABS = ["general", "usage", "memory", "email", "connectors", "security",
        "people", "developer"]
with sync_playwright() as p:
    b = p.chromium.launch(channel="msedge")
    page = b.new_page(viewport={"width": 1300, "height": 900})
    page.on("pageerror", lambda e: print("PAGEERROR", e.message, e.stack,
                                         flush=True))
    page.on("console", lambda m: print("CONSOLE", m.type, m.text[:500],
                                       flush=True)
            if m.type in ("error", "warning") else None)

    def bad(r):
        if r.status >= 400:
            try:
                print("BAD", r.status, r.url[:80], r.request.post_data,
                      r.text()[:300], flush=True)
            except Exception as e:
                print("BAD", r.status, r.url[:80], e)
    page.on("response", bad)
    page.add_init_script("""
      new MutationObserver((ms) => { for (const m of ms) for (const n of m.addedNodes)
        if (n.nodeType === 1 && /toast/.test(n.className || '')) console.error('TOAST ' + n.textContent); })
        .observe(document, { childList: true, subtree: true });""")
    page.goto(url)
    page.wait_for_timeout(4000)
    page.screenshot(path="out/start.png")
    base = url.split("?")[0].rstrip("/")
    for t in TABS:
        n = len(seen)
        print("== tab", t, flush=True)
        page.goto(f"{base}/settings/{t}")
        page.wait_for_timeout(3500)
        page.screenshot(path=f"out/{t}.png", full_page=True)
        print("   at", page.url, "windows:", len(seen) - n,
              [v[1] for v in list(seen.values())[n:]], flush=True)
        for w in page.locator("button:visible").all():
            try:
                s = w.inner_text().strip()
            except Exception:
                continue
            if "test" in s.lower():
                print("   test button:", repr(s[:80]), w.is_enabled())
    for how in ("{}", "error", "slow"):
        def answer(route, how=how):
            body = route.request.post_data or ""
            name = json.loads(body).get("name", "") if body else ""
            if how == "{}":
                route.fulfill(status=200, content_type="application/json",
                              body="{}")
            elif how == "error":
                route.fulfill(status=400, content_type="application/json",
                              body='{"error": "no %s"}' % name)
        if how == "slow":
            continue
        for t in TABS:
            print("== with", how, t, flush=True)
            page.unroute("**/api/command")
            page.route("**/api/command", answer)
            page.goto(f"{base}/settings/{t}")
            page.wait_for_timeout(1500)
            page.evaluate("showSettings('%s')" % t)
            page.wait_for_timeout(1000)
    page.unroute("**/api/command")
    page.goto(base + "/")
    page.wait_for_timeout(2500)
    page.evaluate("document.getElementById('setup')?.remove()")
    print("DOTS", page.evaluate("[...document.querySelectorAll('*')].filter(n => !n.children.length && /ChatGPT plan/.test(n.textContent)).map(n => n.textContent)"))
    page.click("#settings-btn")
    page.wait_for_timeout(2500)
    page.fill(".settings-search input", "test")
    page.wait_for_timeout(4000)
    page.screenshot(path="out/search.png")
    keys = page.evaluate("Object.keys(info)")
    print("INFO KEYS", len(keys))
    for t in TABS:
        for k in keys:
            said = page.evaluate("""([t, k]) => { const was = info[k]; delete info[k];
              try { settingsTab = t; view = 'settings'; drawPage(); return ''; }
              catch (e) { return e.message + ' ' + (e.stack || '').split('\\n').slice(0, 4).join(' | '); } finally { info[k] = was; } }""", [t, k])
            if said:
                print("WITHOUT", k, "in", t, ":", said, flush=True)
    page.wait_for_timeout(2000)
    b.close()
stop.set()
print("POPENS", probe.read_text("utf-8") if probe.exists() else None)
print("LOG", log.read_text("utf-8", "replace")[-6000:] if log.exists() else "")
print("ALL WINDOWS", json.dumps(list(seen.values()), indent=1))
