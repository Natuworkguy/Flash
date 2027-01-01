"""Headless browser screenshots and page control for Flash CLI.

Playwright drives a real Chromium so the model can look at a page it
built instead of guessing from the source. The import is deferred to the
moment a browser is asked for, because Playwright is slow to import and
Flash starts fine without it; a missing install turns into a tool result
the model can read and relay rather than a crash at startup.

`capture` is the one-shot photograph. The session half of this module is
for the pages a picture cannot answer questions about: it keeps one
Chromium open across tool calls so the model can click a button, fill a
field, run JavaScript against the live DOM, and look again at what its
last action actually did.
"""

import atexit
import base64
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote_plus, urlparse

from .browserlive import FINE, Lens, View, Worker, fitted

PAGE_EXTENSIONS = {".html", ".htm", ".xhtml", ".svg"}

INSTALL_HINT_END = "Install it, then re-run this tool"

PACKAGE_HINT = (
    "Playwright is not installed. It can be installed with "
    "`pip install playwright` followed by `playwright install chromium`."
    + INSTALL_HINT_END
)
BROWSER_HINT = (
    "Playwright is installed but its Chromium is not. You can "
    "download it with `playwright install chromium`."
    + INSTALL_HINT_END
)

# A page that never stops loading should not hang the turn.
NAVIGATION_TIMEOUT_MS = 20000


def resolve_target(
    target: str,
) -> tuple[Optional[str], str]:
    """Turn `target` into a URL a browser can open.

    Accepts an http(s) or file URL as given, and turns a local path to a
    page into a `file://` URL. Returns `(url, "")` or `(None, reason)`.
    """

    target = target.strip()

    if not target:
        return None, "No page given to screenshot."

    scheme = urlparse(target).scheme.lower()

    if scheme in {"http", "https", "file"}:
        return target, ""

    # A bare Windows path starts with a one-letter drive scheme, so only a
    # longer scheme is a real URL Flash has to turn down.
    if len(scheme) > 1:
        return None, (
            f"Cannot open a '{scheme}:' URL. Use http, https, or a path to a "
            "local file."
        )

    path = Path(target).expanduser()

    if path.is_dir():
        return None, f"{path} is a directory. Point at the page file itself."

    if not path.is_file():
        return None, f"Page not found: {path}"

    if path.suffix.lower() not in PAGE_EXTENSIONS:
        return None, (
            f"'{path.suffix}' is not a page Flash can render. Supported: "
            + ", ".join(sorted(PAGE_EXTENSIONS))
        )

    return path.resolve().as_uri(), ""


# A headless browser draws no pointer, so the agent's is drawn into the
# page: the Flash cursor, following every move of Playwright's mouse, so
# a screenshot shows where it pointed and what it clicked. It lives in a
# closed shadow root with pointer-events off: nothing on the page can
# style it, find it, or be blocked by it.
_CURSOR_JS = """
(() => {
  if (window.__flashCursor) return;
  const svg = '<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24"'
    + ' viewBox="0 0 32 32" style="display:block;overflow:visible;'
    + 'filter:drop-shadow(0 1px 1.2px rgba(0,0,0,.4))"><path'
    + ' d="M4 3 23.7 18.2 13.2 20.4 6.1 28.4Z" fill="#d97757"'
    + ' stroke="#fff" stroke-width="1.8" stroke-linejoin="round"'
    + ' paint-order="stroke"/></svg>';
  let host = null, x = 0, y = 0, shown = false, pressed = false;
  const place = () => {
    if (!host) return;
    host.style.display = shown ? 'block' : 'none';
    host.style.transform = 'translate(' + (x - 3) + 'px,' + (y - 2) + 'px)'
      + (pressed ? ' scale(0.84)' : '');
  };
  const make = () => {
    const root = document.documentElement;
    if (!root || (host && host.isConnected)) return;
    host = document.createElement('flash-cursor');
    host.style.cssText = 'position:fixed;left:0;top:0;width:24px;'
      + 'height:24px;z-index:2147483647;pointer-events:none;'
      + 'transform-origin:3px 2px;display:none;';
    host.attachShadow({mode: 'closed'}).innerHTML = svg;
    root.appendChild(host);
    place();
  };
  window.__flashCursor = (nx, ny) => {
    x = nx; y = ny; shown = true; make(); place();
  };
  // While the user has the browser their own pointer shows, so this one
  // stays away; the page says instead what their pointer should look like
  // over it, and hands them the choices of a list it cannot draw.
  const tell = (what) => {
    if (window.__flashTell) window.__flashTell(what);
  };
  let user = false, look = '';
  window.__flashUser = (on) => {
    user = on; look = '';
    if (on) { shown = false; place(); }
  };
  const overWords = (e) => {
    for (const node of e.target.childNodes || []) {
      if (node.nodeType !== 3 || !node.data.trim()) continue;
      const range = document.createRange();
      range.selectNodeContents(node);
      for (const r of range.getClientRects()) {
        if (e.clientX >= r.left && e.clientX <= r.right
            && e.clientY >= r.top && e.clientY <= r.bottom) return true;
      }
    }
    return false;
  };
  const lookOver = (e) => {
    if (!(e.target instanceof Element)) return 'default';
    const style = getComputedStyle(e.target);
    if (style.cursor !== 'auto') return style.cursor.split(',').pop().trim();
    if (e.target.isContentEditable
        || /^(input|textarea)$/i.test(e.target.tagName)) {
      return /^(button|submit|reset|checkbox|radio|range|color|file|image)$/i
        .test(e.target.type) ? 'default' : 'text';
    }
    return style.userSelect !== 'none' && overWords(e) ? 'text' : 'default';
  };
  addEventListener('mousemove', (e) => {
    if (user) {
      const now = lookOver(e);
      if (now !== look) { look = now; tell({cursor: now}); }
      return;
    }
    window.__flashCursor(e.clientX, e.clientY);
    if (window.__flashMoved) window.__flashMoved(e.clientX, e.clientY);
  }, true);
  addEventListener('mousedown', (e) => {
    pressed = true; place();
    const list = user && e.target instanceof Element
      && e.target.closest('select');
    if (!list || list.multiple || list.size > 1 || list.disabled) return;
    e.preventDefault();
    list.focus();
    window.__flashList = list;
    tell({list: [...list.options].slice(0, 500).map((o) => ({
      label: (o.label || o.text).slice(0, 200), off: o.disabled,
      group: o.parentElement !== list ? o.parentElement.label || '' : '',
    })), at: list.selectedIndex});
  }, true);
  window.__flashChoose = (at) => {
    const list = window.__flashList;
    if (!list || !list.options[at]) return;
    list.selectedIndex = at;
    for (const kind of ['input', 'change']) {
      list.dispatchEvent(new Event(kind, {bubbles: true}));
    }
  };
  addEventListener('mouseup', () => { pressed = false; place(); }, true);
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', make);
  } else {
    make();
  }
  if (window.__flashTell) {
    window.__flashTell({who: 1}).then((on) => { if (on) window.__flashUser(
      true); }, () => {});
  }
})();
"""


def _point(text: str) -> Optional[tuple[float, float]]:
    """An "x,y" the model typed, in the page's pixels, or None."""

    numbers = re.findall(r"-?\d+(?:\.\d+)?", text or "")
    if len(numbers) < 2:
        return None
    return float(numbers[0]), float(numbers[1])


def _watch(page, problems: list[str]) -> None:
    """Record the page's own errors so a broken render explains itself."""

    def on_console(message) -> None:
        if message.type == "error":
            problems.append(f"console error: {message.text}")

    page.on("console", on_console)
    page.on("pageerror", lambda exc: problems.append(f"page error: {exc}"))


# The page is quiet once nothing on it has changed for this long, and the
# longest one is waited for: a page with a clock on it never is.
QUIET_MS = 100
BRIEF_QUIET_MS = 30
MOST_SETTLE_MS = 2500
# Drawn on a canvas, a chart or a scene comes in without a word.
CANVAS_MS = 700

_QUIET_JS = """([quiet, most]) => new Promise((yes) => {
  const from = performance.now();
  const left = () => Math.max(0, most - (performance.now() - from));
  const sleep = (ms) => new Promise((y) => setTimeout(y, ms));
  let over = 0;
  const settled = async () => {
    if (over++) return;
    watch.disconnect(); clearTimeout(timer); clearTimeout(end);
    // Its own typefaces, and what is on its way in or out.
    if (document.fonts) await Promise.race([document.fonts.ready,
      sleep(Math.min(1000, left()))]);
    const moving = document.getAnimations().filter((a) => {
      const t = a.effect && a.effect.getComputedTiming();
      return a.playState === 'running' && t && t.endTime < 3000;
    });
    if (moving.length) await Promise.race([
      Promise.allSettled(moving.map((a) => a.finished)),
      sleep(Math.min(1200, left()))]);
    yes(!!document.querySelector('canvas'));
  };
  let timer = setTimeout(settled, quiet);
  const end = setTimeout(settled, most);
  const watch = new MutationObserver(() => {
    clearTimeout(timer); timer = setTimeout(settled, quiet);
  });
  watch.observe(document, {subtree: true, childList: true,
    characterData: true});
})"""


def _settle(
    page,
    wait_ms: int,
    idle_timeout: int = NAVIGATION_TIMEOUT_MS,
    since: float = 0.0,
    opened: bool = False,
    quiet: int = QUIET_MS,
) -> None:
    """Wait until the page has done what was asked of it: loaded, if it
    went somewhere; heard back from what it asked for because of it (the
    requests made SINCE then, not the ones it makes all day); and stopped
    changing. OPENED: it has only just been opened."""

    until = time.monotonic() + MOST_SETTLE_MS / 1000 * (2 if opened else 1)
    since = since or time.monotonic()
    asked = 0.0

    def left() -> int:
        return max(0, int((until - time.monotonic()) * 1000))

    # None of the waits may fail the look at the page: one that keeps a
    # socket open or loads a picture for ever is worth looking at too.
    for _ in range(6):
        try:
            page.wait_for_load_state(
                "load", timeout=max(1, min(idle_timeout, left())))
        except Exception:  # noqa: BLE001, S110
            pass
        try:
            drawn = page.evaluate(_QUIET_JS, [quiet, max(1, left())])
        except Exception:  # noqa: BLE001  (it went somewhere: once more)
            drawn = False
            if not left():
                break
            try:
                page.wait_for_timeout(50)
            except Exception:  # noqa: BLE001  (the page has closed)
                return
            continue
        # Only what it asked for up to now: a page that asks for more all
        # day is not waited for all day.
        asked = asked or time.monotonic()
        waited = False
        while left() and _waiting_on(page, since, asked):
            page.wait_for_timeout(20)
            waited = True
        # What that brought is given its moment too.
        if not left() or not waited:
            if drawn and opened and not wait_ms:
                page.wait_for_timeout(CANVAS_MS)
            break

    if wait_ms:
        page.wait_for_timeout(wait_ms)


def _waiting_on(page, since: float, asked: float) -> bool:
    """Whether the page still waits for something it asked for between
    SINCE and ASKED."""

    if _session is None or _session.page is not page:
        return False
    return any(
        e.get("ms", 0) is None and since <= e["started"] <= asked
        and e["type"] in ("document", "fetch", "xhr", "script", "stylesheet")
        for e in _session.network[-60:])


def capture(
    url: str,
    out: Path,
    *,
    width: int,
    height: int,
    full_page: bool,
    wait_ms: int,
    mouse: Optional[tuple[float, float]] = None,
    cursor: bool = True,
) -> tuple[list[str], str]:
    """Render `url` to `out` as a PNG.

    `cursor` False leaves out the Flash cursor drawn on the page.

    With `mouse`, the pointer is moved there first, so the picture shows
    what hovering does, with the Flash cursor where it rests.

    Returns `(problems, "")` on success, where `problems` are errors the
    page itself reported, or `([], reason)` when no screenshot was taken.
    """

    try:
        from playwright.sync_api import Error as PlaywrightError
        from playwright.sync_api import sync_playwright
    except ImportError:
        return [], PACKAGE_HINT

    problems: list[str] = []

    try:
        with sync_playwright() as driver:
            try:
                browser = launch_chromium(driver)
            except PlaywrightError as exc:
                return [], _launch_reason(exc)

            try:
                page = browser.new_page(
                    viewport={"width": width, "height": height},
                )
                _watch(page, problems)
                if cursor:
                    page.add_init_script(_CURSOR_JS)
                page.goto(
                    url,
                    wait_until="domcontentloaded",
                    timeout=NAVIGATION_TIMEOUT_MS,
                )
                _settle(page, wait_ms, opened=True)
                if mouse is not None:
                    page.mouse.move(*mouse)
                    # Long enough for a hover's transition to show.
                    page.wait_for_timeout(HOVER_SETTLE_MS)
                page.screenshot(path=str(out), full_page=full_page)
            finally:
                browser.close()
    except PlaywrightError as exc:
        return problems, _first_line(exc)

    if not out.is_file() or out.stat().st_size == 0:
        return problems, f"Chromium wrote no screenshot for {url}."

    return problems, ""


def _first_line(exc: Exception) -> str:
    """Playwright errors carry a long trace; the first line is the fault."""

    text = str(exc).strip()

    return text.splitlines()[0] if text else exc.__class__.__name__


# What a Chromium download is called, in each kind of build, newest
# kind first: the headless shell suits a page nobody watches.
_CHROMIUM_NAMES = (
    "chrome-headless-shell", "chrome-headless-shell.exe",
    "Google Chrome for Testing", "Chromium", "chrome", "chrome.exe",
)


def _browser_caches() -> list[Path]:
    """Where Playwright keeps the browsers it downloads, on any system."""

    found = []
    given = os.environ.get("PLAYWRIGHT_BROWSERS_PATH", "").strip()
    if given and given != "0":
        found.append(Path(given).expanduser())
    home = Path.home()
    found += [
        home / "Library" / "Caches" / "ms-playwright",
        home / ".cache" / "ms-playwright",
        Path(os.environ.get("LOCALAPPDATA") or home) / "ms-playwright",
    ]
    return [path for path in found if path.is_dir()]


def installed_chromiums() -> list[Path]:
    """Every Chromium Playwright has downloaded, of whatever version, the
    newest build first: the one this Playwright wants may not be among
    them, and another version usually works as well."""

    found: list[tuple[int, int, Path]] = []
    for cache in _browser_caches():
        for build in cache.glob("chromium*-*"):
            number = build.name.rsplit("-", 1)[-1]
            if not number.isdigit():
                continue
            for rank, name in enumerate(_CHROMIUM_NAMES):
                for path in build.rglob(name):
                    if path.is_file() and os.access(path, os.X_OK):
                        found.append((-int(number), rank, path))
    return [path for _, _, path in sorted(found)]


def launch_chromium(driver: Any, **how: Any) -> Any:
    """A headless Chromium from DRIVER: Playwright's own, or when that
    one was never downloaded, another version it has, or Google Chrome.
    Raises Playwright's error for the first when none of them starts."""

    from playwright.sync_api import Error as PlaywrightError

    try:
        return driver.chromium.launch(**how)
    except PlaywrightError as exc:
        if "playwright install" not in str(exc).lower() and \
                "executable doesn't exist" not in str(exc).lower():
            raise
        first = exc
    for path in installed_chromiums():
        try:
            return driver.chromium.launch(executable_path=str(path),
                                          **how)
        except PlaywrightError:
            continue
    try:
        return driver.chromium.launch(channel="chrome", **how)
    except PlaywrightError:
        raise first from None


def _launch_reason(exc: Exception) -> str:
    """Name the missing download when that is why Chromium did not start."""

    if "playwright install" in str(exc).lower():
        return BROWSER_HINT

    return f"Chromium would not start: {_first_line(exc)}"


# A click on a button that never appears should fail fast; only a whole
# navigation is worth waiting the longer time for.
ACTION_TIMEOUT_MS = 5000

# After the mouse arrives somewhere, before the picture: a hover's own
# transition is usually done by then.
HOVER_SETTLE_MS = 300

# How many steps a move or a drag is made in: enough that the page sees
# the pointer travel, as it would a hand's, and not jump.
MOUSE_STEPS = 12

# A page can carry hundreds of links. Enough of them to work with beats a
# list the model has to wade through.
MAX_ELEMENTS = 80

NO_PAGE = "No page is open. Open one with the open_page tool first."

# Numbering the interactive elements and stamping the number onto each
# one gives the model a selector it cannot get wrong. The stamp is a data
# attribute, so it changes nothing about how the page looks or behaves,
# and it is rewritten on every scan because the DOM moves under it.
_SCAN_JS = """
(limit) => {
  const wanted = [
    'a[href]', 'button', 'input', 'select', 'textarea', 'summary',
    '[role="button"]', '[role="link"]', '[role="tab"]', '[role="checkbox"]',
    '[role="menuitem"]', '[role="option"]', '[role="switch"]',
    '[role="radio"]', '[role="combobox"]', '[onclick]',
    '[contenteditable=""]', '[contenteditable="true"]',
  ].join(', ');
  const found = [];
  const look = (root) => {
    for (const el of root.querySelectorAll('*')) {
      if (el.shadowRoot) look(el.shadowRoot);
      el.removeAttribute('data-flash-id');
      if (!el.matches(wanted) || el.type === 'hidden') continue;
      const box = el.getBoundingClientRect();
      if (!box.width || !box.height) continue;
      const style = window.getComputedStyle(el);
      if (style.visibility === 'hidden' || style.display === 'none') continue;
      found.push({el, off: box.bottom <= 0 ? 'above'
        : box.top >= innerHeight ? 'below' : ''});
    }
  };
  look(document);
  // What is on the screen first; what is further down as far as there is
  // room, still in the page's order.
  const seen = found.filter((f) => !f.off).slice(0, limit);
  const rest = found.filter((f) => f.off).slice(0, limit - seen.length);
  const kept = new Set([...seen, ...rest]);
  const items = [];
  let id = 0;
  for (const f of found) {
    if (!kept.has(f)) continue;
    const el = f.el;
    id += 1;
    el.setAttribute('data-flash-id', String(id));
    const type = String(el.type || '').toLowerCase();
    const own = type === 'password' ? '' : el.value;
    const named = el.labels && el.labels[0] ? el.labels[0].innerText : '';
    const field = /^(input|textarea|select)$/i.test(el.tagName);
    const label = el.getAttribute('aria-label')
      || (field ? '' : (el.innerText || '').trim()) || named
      || (/^(button|submit|reset)$/.test(type) && field ? own : '')
      || el.getAttribute('placeholder')
      || el.getAttribute('title')
      || el.getAttribute('name')
      || (el.querySelector && (el.querySelector('img[alt]') || {}).alt)
      || '';
    let holds = '';
    if (/^(checkbox|radio)$/.test(type)) holds = el.checked ? 'ticked' : '';
    else if (el.tagName === 'SELECT') {
      holds = el.selectedOptions[0] ? el.selectedOptions[0].text : '';
    } else if (field && !/^(button|submit|reset|file)$/.test(type)) {
      holds = own;
    }
    if (el.getAttribute('aria-checked') === 'true') holds = 'ticked';
    if (el.getAttribute('aria-selected') === 'true') holds = 'picked';
    items.push({
      id: id,
      tag: el.tagName.toLowerCase(),
      type: el.getAttribute('type') || '',
      label: String(label).replace(/\\s+/g, ' ').trim().slice(0, 60),
      holds: String(holds).replace(/\\s+/g, ' ').trim().slice(0, 60),
      disabled: el.disabled === true,
      off: f.off,
    });
  }
  return {items: items, total: found.length};
}
"""


class PageProblem(Exception):
    """Something the model asked of the page that the page would not do."""


class _Session:
    """A Chromium that outlives the tool call which opened it."""

    def __init__(self, driver, browser, whose: tuple = ()) -> None:
        self.driver = driver
        self.browser = browser
        # Who it was opened for: another person, or a chat that keeps
        # nothing, gets a browser of their own.
        self.whose = whose
        self.context: Any = None
        self.page: Any = None
        self.pages: list = []
        self.problems: list[str] = []
        # Where the agent's pointer is, in the page's pixels, once it has
        # moved: drawn again on a page it navigated to.
        self.mouse: Optional[tuple[float, float]] = None
        # The size the agent asked for, or None: as big as the panel.
        self.fixed: Optional[tuple[int, int]] = None
        self.size: tuple[int, int, int, int] = (*PLAIN_SIZE, 0, 0)
        self.sizes: dict[int, tuple[int, int, int, int]] = {}
        self.panel: Optional[tuple[float, float]] = None
        self.fine = 1
        self.held = False
        # Each tab as the browser itself sees it, and the one whose
        # pictures are being sent.
        self.lenses: dict[int, Lens] = {}
        self.cast: Optional[Lens] = None
        # Where the user's own pointer last was.
        self.at: Optional[tuple[float, float]] = None
        # What there is to say of the page to whoever watches it.
        self.news = True
        self.looked = 0.0
        self.loading: dict[int, bool] = {}
        self.cursor = "default"
        self.list: Optional[dict] = None
        self.list_frame: Any = None
        self.dialog: Any = None
        self.chooser: Any = None
        self.saved: list[dict] = []
        self.titles: dict[int, str] = {}
        self.forget()

    def forget(self) -> None:
        """Start counting again, for a page just opened."""

        # What the page has fetched, and everything it has logged, since
        # it opened: kept quietly, for the devtools tool to show when it
        # is asked. Each request by its number, for a closer look.
        self.problems.clear()
        self.network: list[dict] = []
        self.requests: dict[int, Any] = {}
        self.console: list[dict] = []
        self.seq = 0

    def add(self, page) -> None:
        """A tab: one Flash or the user opened, or one a page did. It is
        the one looked at from now on."""

        if page in self.pages:
            return
        self.pages.append(page)
        self.page = page
        self.news = True
        page.set_default_timeout(ACTION_TIMEOUT_MS)
        _watch(page, self.problems)
        _record(page, self)
        _follow(page, self)

    def closed(self, page) -> None:
        if page in self.pages:
            self.pages.remove(page)
        for kept in (self.loading, self.titles, self.lenses, self.sizes):
            kept.pop(id(page), None)
        if self.page is page and self.pages:
            self.page = self.pages[-1]
        self.news = True

    def moved(self, x: float, y: float) -> None:
        self.mouse = (x, y)

    def redraw_cursor(self) -> None:
        """Put the cursor back where the pointer is, on a page that was
        loaded since it last moved and so has not drawn it yet."""

        if self.mouse is None or self.page is None:
            return
        try:
            self.page.evaluate(
                "([x, y]) => window.__flashCursor"
                " && window.__flashCursor(x, y)",
                list(self.mouse),
            )
        except Exception:  # noqa: BLE001, S110
            pass

    def drain(self) -> list[str]:
        """Hand over the errors seen since the last time we asked."""

        seen = list(self.problems)
        self.problems.clear()

        return seen

    def lens(self, page) -> Lens:
        found = self.lenses.get(id(page))
        if found is None:
            found = self.lenses[id(page)] = Lens(page, view)
        return found

    def shut(self) -> None:
        self.cast = None
        # Shutting down is best-effort: a browser that has already
        # crashed must not stop Flash from opening the next one.
        for stop in (self.browser.close, self.driver.stop):
            try:
                stop()
            except Exception:  # noqa: BLE001, S110
                pass


_session: Optional[_Session] = None


def is_open() -> bool:
    """True while there is a live page to act on."""

    if _session is None or _session.page is None:
        return False

    try:
        return not _session.page.is_closed()
    except Exception:  # noqa: BLE001
        return False


PLAIN_SIZE = (1280, 800)
# More tabs than this, and the oldest goes.
MOST_TABS = 12


def _whose() -> tuple:
    """Who the browser is being opened for: what one person's is signed in
    to is not for another, nor for a chat that is to leave nothing."""

    from . import incognito, people, tools

    chat = tools.current_owner() if incognito.running_now() else ""
    return people.current() or people.OWNER, chat


def _launch(whose: tuple) -> tuple[Optional[_Session], str]:
    """A new browser with nothing open. `(session, why not)`."""

    try:
        from playwright.sync_api import Error as PlaywrightError
        from playwright.sync_api import sync_playwright
    except ImportError:
        return None, PACKAGE_HINT

    try:
        driver = sync_playwright().start()
    except Exception as exc:  # noqa: BLE001
        return None, f"Chromium would not start: {_first_line(exc)}"

    try:
        # Drawn this fine, the picture of the page is as sharp as a good
        # screen; the page is told only while somebody watches.
        fine = 1 if view.last and view.last["scale"] <= 1 else FINE
        browser = launch_chromium(
            driver, args=[f"--force-device-scale-factor={fine}"])
    except PlaywrightError as exc:
        driver.stop()
        return None, _launch_reason(exc)

    session = _Session(driver, browser, whose)
    session.fine = fine
    try:
        context = session.context = browser.new_context(
            viewport={"width": PLAIN_SIZE[0], "height": PLAIN_SIZE[1]})
        context.expose_function("__flashMoved", session.moved)
        context.expose_binding(
            "__flashTell",
            lambda source, what: _page_told(session, source, what))
        context.add_init_script(_CURSOR_JS)
        context.on("page", session.add)
        session.add(context.new_page())
    except PlaywrightError as exc:
        session.shut()
        return None, _first_line(exc)
    return session, ""


def open_page(url: str, *, width: Optional[int] = None,
              height: Optional[int] = None, wait_ms: int = 0,
              whose: tuple = ()) -> str:
    """Open `url` in a browser that stays open for later interaction, and
    stays signed in from one page to the next. Without WIDTH and HEIGHT,
    the page is as big as the panel it is watched in. WHOSE it is
    (_whose) says when it has to be a browser of their own.

    Returns `""` once the page has loaded, or the reason it has not.
    """

    global _session

    try:
        from playwright.sync_api import Error as PlaywrightError
    except ImportError:
        return PACKAGE_HINT

    _control["acted"] = time.monotonic()
    # One browser at a time: a second Chromium the model has forgotten
    # about is a leak, not a feature.
    if _session is not None and (_session.whose != whose or not is_open()):
        close_session()

    fresh = _session is None
    if fresh:
        session, why = _launch(whose)
        if session is None:
            return why
    else:
        session = _session
        session.forget()
    session.fixed = ((width or PLAIN_SIZE[0], height or PLAIN_SIZE[1])
                     if width or height else None)

    page = session.page
    since = time.monotonic()
    try:
        _resize(session, anew=True)
        if not fresh:
            _forget_kept(page)
        page.goto(url, wait_until="domcontentloaded",
                  timeout=NAVIGATION_TIMEOUT_MS)
        if not fresh and "#" in url:
            # The same address but for its # goes nowhere by itself.
            page.reload(wait_until="domcontentloaded",
                        timeout=NAVIGATION_TIMEOUT_MS)
        _session = session
        _settle(page, wait_ms, since=since, opened=True)
    except PlaywrightError as exc:
        if fresh:
            _session = None
            session.shut()
        return _first_line(exc)

    return ""


def _forget_kept(page) -> None:
    """Have the files the browser kept fetched again: the one just edited
    may be among them. What it is signed in to stays."""

    try:
        cdp = page.context.new_cdp_session(page)
        cdp.send("Network.clearBrowserCache")
        cdp.detach()
    except Exception:  # noqa: BLE001, S110
        pass


def interact(
    action: str,
    *,
    selector: str = "",
    value: str = "",
    wait_ms: int = 0,
    brief: bool = False,
) -> tuple[str, str]:
    """Do one thing to the open page. BRIEF: something else is done to it
    straight after, so it is given only as long as it needs.

    Returns `(note, "")` describing what happened, or `("", reason)` when
    nothing did.
    """

    if not is_open():
        return "", NO_PAGE

    handler = _ACTIONS.get(action.strip().lower())

    if handler is None:
        return "", (
            f"Unknown action '{action}'. Use one of: "
            + ", ".join(ACTIONS)
            + "."
        )

    from playwright.sync_api import Error as PlaywrightError

    page = _session.page
    since = time.monotonic()

    try:
        note = handler(page, selector.strip(), value)
        # The action may have navigated or started a fetch, so let the
        # page catch up before anyone photographs it. It may also have
        # opened or closed a tab: the one looked at now is the one.
        if not is_open():
            raise PageProblem("That closed the page, and it was the last.")
        page = _session.page
        _settle(page, wait_ms, ACTION_TIMEOUT_MS, since=since,
                quiet=BRIEF_QUIET_MS if brief else QUIET_MS)
    except (PageProblem, PlaywrightError) as exc:
        return "", _first_line(exc)
    finally:
        if _session is not None:
            _session.redraw_cursor()

    return note, ""


def snapshot(out: Path, *, full_page: bool) -> str:
    """Photograph the open page as it stands. Returns "" or the reason."""

    if not is_open():
        return NO_PAGE

    from playwright.sync_api import Error as PlaywrightError

    try:
        _session.page.screenshot(path=str(out), full_page=full_page,
                                 scale="css")
    except PlaywrightError as exc:
        return _first_line(exc)

    if not out.is_file() or out.stat().st_size == 0:
        return "Chromium wrote no screenshot of the open page."

    return ""


def elements() -> tuple[list[str], str]:
    """Number what can be clicked or typed into. Returns `(lines, why)`."""

    if not is_open():
        return [], NO_PAGE

    from playwright.sync_api import Error as PlaywrightError

    try:
        found = _session.page.evaluate(_SCAN_JS, MAX_ELEMENTS)
    except PlaywrightError as exc:
        return [], _first_line(exc)

    items = found.get("items", [])
    lines = [_describe(item) for item in items]

    hidden = found.get("total", 0) - len(items)
    if hidden > 0:
        lines.append(f"... and {hidden} more not listed")

    return lines, ""


def where() -> tuple[str, str]:
    """The open page's `(url, title)`, or `("", "")` when none is open."""

    if not is_open():
        return "", ""

    page = _session.page

    try:
        return page.url, page.title()
    except Exception:  # noqa: BLE001
        return getattr(page, "url", ""), ""


def drain_problems() -> list[str]:
    """The errors the page has thrown since the last time it was asked."""

    return [] if _session is None else _session.drain()


def close_session() -> bool:
    """Shut the open browser. True when there was one to shut."""

    global _session

    session = _session
    _session = None

    if session is None:
        return False

    session.shut()

    return True


def _close_at_exit() -> None:
    """Chromium runs in its own process, so leaving one behind would
    outlive Flash itself."""

    if _session is None:
        return
    try:
        _worker.submit(_close_session).result(5)
    except Exception:  # noqa: BLE001, S110
        pass


atexit.register(_close_at_exit)


def _describe(item: dict) -> str:
    """One element as a line the model can read and then act on."""

    kind = item.get("tag", "?")
    if item.get("type"):
        kind += ":" + item["type"]

    line = f"[{item.get('id')}] {kind}"

    if item.get("label"):
        line += ' "' + item["label"] + '"'

    if item.get("holds"):
        line += ' = "' + item["holds"] + '"'

    if item.get("disabled"):
        line += " (disabled)"

    if item.get("off"):
        line += f" ({item['off']}, off the screen)"

    return line


def _locate(page, selector: str):
    """Turn what the model typed into a locator for one element.

    A bare number is an id from the last element list. Anything else is
    tried as a CSS selector first and as the visible text second, because
    a model reaches for 'Sign in' far more readily than for
    'button.primary:nth-of-type(2)'.
    """

    if not selector:
        raise PageProblem(
            "That action needs a selector: an element number from the "
            "list, a CSS selector, or the text on the element."
        )

    if selector.isdigit():
        stamped = page.locator('[data-flash-id="' + selector + '"]')
        if not stamped.count():
            raise PageProblem(
                f"There is no element {selector} on this page. The numbers "
                "are handed out again after every action, so use the list "
                "that came with the most recent result."
            )

        return stamped.first

    try:
        css = page.locator(selector)
        if css.count():
            return css.first
    except Exception:  # noqa: BLE001, S110
        pass  # Not a selector Playwright understands; try it as text.

    by_text = page.get_by_text(selector)
    if by_text.count():
        return by_text.first

    quoted = json.dumps(selector)
    labelled = page.locator(
        ", ".join(
            "[" + name + "=" + quoted + "]"
            for name in ("aria-label", "placeholder", "title", "name", "value")
        )
    )
    if labelled.count():
        return labelled.first

    raise PageProblem(
        f"Nothing on the page matches '{selector}'. Check the element list "
        "in the last result and act on one of its numbers."
    )


def _act_click(page, selector: str, value: str) -> str:
    # No selector, a point: a click where the model sees something in the
    # screenshot that no selector names, like a spot on a canvas.
    if not selector:
        spot = _point(value)
        if spot is None:
            raise PageProblem(
                "click needs a selector, or a point as value: \"x,y\" in "
                "the screenshot's pixels."
            )
        page.mouse.move(*spot, steps=MOUSE_STEPS)
        page.mouse.click(*spot)

        return f"Clicked at {_spot(spot)}."

    _locate(page, selector).click(timeout=ACTION_TIMEOUT_MS)

    return f"Clicked {selector}."


def _spot(point: tuple[float, float]) -> str:
    return f"{point[0]:g},{point[1]:g}"


def _act_move(page, selector: str, value: str) -> str:
    """Move the pointer onto an element, or to a point, and leave it."""

    if selector:
        _locate(page, selector).hover(timeout=ACTION_TIMEOUT_MS)

        return f"Moved the mouse onto {selector}."

    spot = _point(value)
    if spot is None:
        raise PageProblem(
            "move needs a selector, or a point as value: \"x,y\" in the "
            "screenshot's pixels."
        )
    page.mouse.move(*spot, steps=MOUSE_STEPS)

    return f"Moved the mouse to {_spot(spot)}."


def _act_drag(page, selector: str, value: str) -> str:
    """Press at one point, move to another, let go: a slider, a canvas,
    something dragged into place."""

    numbers = re.findall(r"-?\d+(?:\.\d+)?", value or "")
    if len(numbers) < 4:
        raise PageProblem(
            "drag needs two points as value: \"x1,y1 x2,y2\" in the "
            "screenshot's pixels, from where to where."
        )
    start = (float(numbers[0]), float(numbers[1]))
    end = (float(numbers[2]), float(numbers[3]))
    page.mouse.move(*start, steps=MOUSE_STEPS)
    page.mouse.down()
    page.mouse.move(*end, steps=MOUSE_STEPS)
    page.mouse.up()

    return f"Dragged from {_spot(start)} to {_spot(end)}."


def _act_fill(page, selector: str, value: str) -> str:
    if not value:
        raise PageProblem("fill needs the text to type, in value.")

    _locate(page, selector).fill(value, timeout=ACTION_TIMEOUT_MS)

    return f"Typed '{value}' into {selector}."


def _act_press(page, selector: str, value: str) -> str:
    key = value.strip() or "Enter"

    if selector:
        _locate(page, selector).press(key, timeout=ACTION_TIMEOUT_MS)

        return f"Pressed {key} on {selector}."

    page.keyboard.press(key)

    return f"Pressed {key}."


def _act_hover(page, selector: str, value: str) -> str:
    _locate(page, selector).hover(timeout=ACTION_TIMEOUT_MS)

    return f"Hovered over {selector}."


def _act_select(page, selector: str, value: str) -> str:
    if not value:
        raise PageProblem("select needs the option to choose, in value.")

    _locate(page, selector).select_option(value, timeout=ACTION_TIMEOUT_MS)

    return f"Selected '{value}' in {selector}."


def _act_scroll(page, selector: str, value: str) -> str:
    if selector:
        _locate(page, selector).scroll_into_view_if_needed(
            timeout=ACTION_TIMEOUT_MS,
        )

        return f"Scrolled {selector} into view."

    where_to = value.strip().lower() or "bottom"

    if where_to in {"bottom", "end", "down"}:
        page.evaluate("window.scrollTo(0, document.body.scrollHeight)")

        return "Scrolled to the bottom of the page."

    if where_to in {"top", "start", "up"}:
        page.evaluate("window.scrollTo(0, 0)")

        return "Scrolled to the top of the page."

    try:
        pixels = int(float(where_to))
    except ValueError:
        raise PageProblem(
            "scroll takes 'top', 'bottom', or a number of pixels in value."
        ) from None

    page.evaluate("(y) => window.scrollBy(0, y)", pixels)

    return f"Scrolled {pixels} pixels down the page."


def _act_wait(page, selector: str, value: str) -> str:
    if selector:
        _locate(page, selector).wait_for(
            state="visible",
            timeout=NAVIGATION_TIMEOUT_MS,
        )

        return f"{selector} is now visible."

    try:
        pause = int(float(value.strip() or 1000))
    except ValueError:
        pause = 1000

    pause = min(pause, NAVIGATION_TIMEOUT_MS)
    page.wait_for_timeout(pause)

    return f"Waited {pause} ms."


def _act_eval(page, selector: str, value: str) -> str:
    if not value.strip():
        raise PageProblem("eval needs the JavaScript to run, in value.")

    return f"JavaScript returned: {_short(page.evaluate(value))}"


def _act_back(page, selector: str, value: str) -> str:
    if page.go_back(wait_until="load", timeout=NAVIGATION_TIMEOUT_MS) is None:
        return "There was nothing to go back to."

    return f"Went back to {page.url}."


def _act_reload(page, selector: str, value: str) -> str:
    page.reload(wait_until="load", timeout=NAVIGATION_TIMEOUT_MS)

    return f"Reloaded {page.url}."


def _act_hold(page, selector: str, value: str) -> str:
    """Keep a key down for a while: a game, a slider, a page that asks."""

    words = value.split()
    key = words[0] if words else "Space"
    try:
        held = min(10000, max(1, int(float(words[1])))) if len(words) > 1 \
            else 500
    except ValueError:
        held = 500
    if selector:
        _locate(page, selector).focus(timeout=ACTION_TIMEOUT_MS)
    page.keyboard.down(key)
    page.wait_for_timeout(held)
    page.keyboard.up(key)

    return f"Held {key} for {held} ms."


# How much of a page's own words one look reads.
MAX_READ = 6000

_READ_JS = """() => {
  const main = document.querySelector('main, [role="main"], article');
  const all = (document.body || document.documentElement).innerText || '';
  const some = main ? main.innerText || '' : '';
  return some.length > 400 ? some : all;
}"""


def _act_read(page, selector: str, value: str) -> str:
    """The words on the page, or in one part of it, from where the last
    look left off when VALUE says."""

    text = (_locate(page, selector).inner_text(timeout=ACTION_TIMEOUT_MS)
            if selector else page.evaluate(_READ_JS))
    text = re.sub(r"\n{3,}", "\n\n", _unsecret(str(text)).strip())
    try:
        start = max(0, int(float(value or 0)))
    except ValueError:
        start = 0
    piece = text[start:start + MAX_READ]
    if not piece:
        return "There are no words there."
    more = len(text) - start - len(piece)
    return "The page says:\n" + piece + (
        f"\n[{more} more characters: read again with value "
        f"{start + len(piece)}]" if more > 0 else "")


def _act_tab(page, selector: str, value: str) -> str:
    """Look at another tab, by its number in the list."""

    wanted = (value or selector).strip()
    pages = _session.pages
    if not wanted.isdigit() or not 1 <= int(wanted) <= len(pages):
        raise PageProblem(
            f"tab needs a number from 1 to {len(pages)}, in value.")
    _session.page = pages[int(wanted) - 1]
    _session.news = True

    return f"Now on tab {wanted}: {_session.page.url}."


def _act_close_tab(page, selector: str, value: str) -> str:
    if len(_session.pages) < 2:
        raise PageProblem("This is the only tab. close shuts the browser.")
    page.close()

    return f"Closed the tab. Back on {_session.page.url}."


def tabs() -> list[str]:
    """The open tabs, a line each, when there is more than one."""

    if not is_open() or len(_session.pages) < 2:
        return []
    return [f"{n}. {_short_url(p.url)}"
            + (" (the one you see)" if p is _session.page else "")
            for n, p in enumerate(_session.pages, 1)]


_ACTIONS = {
    "click": _act_click,
    "move": _act_move,
    "drag": _act_drag,
    "fill": _act_fill,
    "press": _act_press,
    "hover": _act_hover,
    "select": _act_select,
    "scroll": _act_scroll,
    "wait": _act_wait,
    "eval": _act_eval,
    "back": _act_back,
    "reload": _act_reload,
    "hold": _act_hold,
    "read": _act_read,
    "tab": _act_tab,
    "close_tab": _act_close_tab,
}

# Everything the model may put in the action argument. `close` is handled
# by the tool itself, since it ends the session rather than touching the
# page.
ACTIONS = (*sorted(_ACTIONS), "close")

MAX_EVAL_RESULT = 500


def _unsecret(text: str) -> str:
    """TEXT with every secret Flash holds hidden (vault.scrub), before it
    is cut short: a password cut in two would no longer be found."""

    try:
        from .vault import scrub

        return scrub(text)
    except Exception:  # noqa: BLE001  (no vault, nothing to hide)
        return text


def _short(result) -> str:
    """A JavaScript result the model can read without drowning in it."""

    text = " ".join(_unsecret(str(result)).split())

    if not text:
        return "nothing"

    if len(text) > MAX_EVAL_RESULT:
        return text[:MAX_EVAL_RESULT] + " ... (truncated)"

    return text


# --- Devtools ---------------------------------------------------------------
#
# What a browser's developer tools show, for the page that is open: the
# requests it made, everything it logged, JavaScript run in it with what
# that logged, and one element looked at closely. The requests and the
# log are kept from the moment the page opens; nothing is shown until
# the model asks.

MAX_NETWORK = 300
MAX_CONSOLE = 300
NETWORK_LIST = 40
CONSOLE_LIST = 60
MAX_BODY = 4000
MAX_RUN_RESULT = 4000
MAX_HTML = 2500
# What inspect reads of an element's computed style, unless asked for
# others: enough to say where it is and why it looks as it does.
STYLE_PROPERTIES = (
    "display", "position", "visibility", "opacity", "z-index", "width",
    "height", "margin", "padding", "color", "background-color",
    "font-family", "font-size", "font-weight", "line-height", "border",
    "overflow", "cursor", "pointer-events",
)


def _record(page, session: "_Session") -> None:
    """Keep what PAGE fetches and logs in SESSION, a few hundred of each."""

    by_request: dict[int, dict] = {}

    def on_request(request) -> None:
        session.seq += 1
        entry = {
            "n": session.seq, "method": request.method, "url": request.url,
            "type": request.resource_type, "status": None, "failure": "",
            "ms": None, "started": time.monotonic(),
        }
        session.network.append(entry)
        session.requests[session.seq] = request
        by_request[id(request)] = entry
        while len(session.network) > MAX_NETWORK:
            old = session.network.pop(0)
            gone = session.requests.pop(old["n"], None)
            by_request.pop(id(gone), None)

    def on_response(response) -> None:
        entry = by_request.get(id(response.request))
        if entry is not None:
            entry["status"] = response.status

    def on_done(request) -> None:
        entry = by_request.get(id(request))
        if entry is not None:
            entry["ms"] = round((time.monotonic() - entry["started"]) * 1000)

    def on_failed(request) -> None:
        entry = by_request.get(id(request))
        if entry is not None:
            entry["failure"] = str(request.failure or "failed")
            on_done(request)

    def on_console(message) -> None:
        try:
            where = message.location or {}
        except Exception:  # noqa: BLE001
            where = {}
        session.console.append({
            "type": message.type, "text": message.text, "at": time.time(),
            "where": (
                f"{where.get('url', '')}:{where.get('lineNumber', '')}"
                if where.get("url") else ""
            ),
        })
        del session.console[:-MAX_CONSOLE]

    page.on("request", on_request)
    page.on("response", on_response)
    page.on("requestfinished", on_done)
    page.on("requestfailed", on_failed)
    page.on("console", on_console)
    page.on("pageerror", lambda exc: session.console.append({
        "type": "pageerror", "text": str(exc), "at": time.time(), "where": "",
    }))


def _short_url(url: str, keep: int = 110) -> str:
    url = _unsecret(url)
    return url if len(url) <= keep else url[:keep - 3] + "..."


def network(
    match: str = "", failed_only: bool = False, limit: int = NETWORK_LIST,
) -> tuple[list[str], str]:
    """The requests the open page made, newest last: those whose address
    or type has MATCH in it, or that failed, if asked. `(lines, why)`."""

    if not is_open():
        return [], NO_PAGE
    match = match.strip().lower()
    found = [
        e for e in _session.network
        if (not match or match in e["url"].lower() or match == e["type"])
        and (not failed_only or e["failure"] or (e["status"] or 0) >= 400)
    ]
    failed = sum(
        1 for e in _session.network
        if e["failure"] or (e["status"] or 0) >= 400
    )
    lines = [
        f"{len(_session.network)} request"
        f"{'' if len(_session.network) == 1 else 's'} since the page opened"
        f", {failed} failed. request with a number shows one in full."
    ]
    if len(found) > limit:
        lines.append(f"(the last {limit} of {len(found)} that match)")
    for entry in found[-limit:]:
        status = (
            f"failed ({entry['failure']})" if entry["failure"]
            else str(entry["status"]) if entry["status"] is not None
            else "pending"
        )
        took = f" {entry['ms']}ms" if entry["ms"] is not None else ""
        lines.append(
            f"#{entry['n']} {entry['method']} {status} {entry['type']}"
            f"{took} {_short_url(entry['url'])}"
        )
    return lines, ""


def _headers(found: dict, keep: int = 30) -> str:
    return "\n".join(
        f"  {name}: {_unsecret(value)[:200]}"
        for name, value in list(found.items())[:keep]
    ) or "  (none)"


def request(number: int) -> tuple[str, str]:
    """One request in full: what was sent, and what came back, with the
    start of its body. `(text, why)`."""

    if not is_open():
        return "", NO_PAGE
    found = _session.requests.get(int(number))
    entry = next((e for e in _session.network if e["n"] == int(number)), None)
    if found is None or entry is None:
        return "", (
            f"There is no request #{number}. The network list numbers them."
        )
    from playwright.sync_api import Error as PlaywrightError

    try:
        sent = found.all_headers()
        parts = [
            f"#{entry['n']} {found.method} {found.url}",
            f"Type: {found.resource_type}",
            "Request headers:\n" + _headers(sent),
        ]
        body = found.post_data
        if body:
            parts.append("Request body:\n" + _unsecret(body)[:MAX_BODY])
        if entry["failure"]:
            parts.append(f"Failed: {entry['failure']}")
        response = found.response()
        if response is not None:
            parts.append(f"Status: {response.status} {response.status_text}")
            got = response.all_headers()
            parts.append("Response headers:\n" + _headers(got))
            kind = got.get("content-type", "")
            if any(t in kind for t in ("text", "json", "javascript", "xml",
                                       "html", "css", "svg")):
                try:
                    text = _unsecret(response.text())
                except PlaywrightError as exc:
                    text = f"(could not be read: {_first_line(exc)})"
                more = len(text) - MAX_BODY
                parts.append(
                    "Response body:\n" + text[:MAX_BODY]
                    + (f"\n... ({more} more characters)" if more > 0 else "")
                )
            elif kind:
                parts.append(f"Response body: {kind}, not shown as text.")
        if entry["ms"] is not None:
            parts.append(f"Took {entry['ms']} ms.")
    except PlaywrightError as exc:
        return "", _first_line(exc)
    return "\n".join(parts), ""


def console(
    level: str = "", limit: int = CONSOLE_LIST,
) -> tuple[list[str], str]:
    """What the open page logged, newest last: only LEVEL (log, info,
    warning, error) if asked. `(lines, why)`."""

    if not is_open():
        return [], NO_PAGE
    level = level.strip().lower()
    level = {"warn": "warning", "errors": "error"}.get(level, level)
    found = [
        m for m in _session.console
        if not level or m["type"] == level
        or (level == "error" and m["type"] == "pageerror")
    ]
    if not found:
        return ["The page has logged nothing" + (
            f" at the {level} level." if level else "."
        )], ""
    lines = [f"{len(found)} message{'' if len(found) == 1 else 's'}"
             + (f", the last {limit}" if len(found) > limit else "") + ":"]
    for message in found[-limit:]:
        where = f" ({message['where']})" if message["where"] else ""
        said = _unsecret(message["text"])[:500]
        lines.append(f"[{message['type']}] {said}{where}")
    return lines, ""


_RUN_JS = """
async () => {
  const logs = [];
  const kept = {};
  const shown = (x) => {
    if (typeof x === 'string') return x;
    if (x instanceof Element) return x.outerHTML.slice(0, 300);
    try { return JSON.stringify(x); } catch (_) { return String(x); }
  };
  for (const level of ['log', 'info', 'warn', 'error', 'debug']) {
    kept[level] = console[level];
    console[level] = (...args) => {
      logs.push(level + ': ' + args.map(shown).join(' '));
      kept[level].apply(console, args);
    };
  }
  try {
    const value = await (async () => { %s })();
    let text;
    let kind = typeof value;
    if (value === undefined) {
      text = 'undefined';
    } else if (value instanceof Element) {
      kind = 'element';
      text = value.outerHTML;
    } else if (value instanceof NodeList || value instanceof HTMLCollection) {
      kind = 'elements';
      text = Array.from(value)
        .map((e) => e.outerHTML.slice(0, 200)).join('\\n');
    } else {
      try { text = JSON.stringify(value, null, 2); }
      catch (_) { text = String(value); }
    }
    if (text === undefined) text = String(value);
    return { ok: true, kind, text, logs };
  } catch (error) {
    const said = error && error.name
      ? error.name + ': ' + error.message : String(error);
    return { ok: false, kind: 'error', text: said, logs };
  } finally {
    for (const level in kept) console[level] = kept[level];
  }
}
"""


_STATEMENT_WORDS = (
    "const ", "let ", "var ", "if ", "if(", "for ", "for(", "while ",
    "while(", "return", "function ", "class ", "throw ", "try ", "try{",
    "switch", "}", "//",
)


def _ways_to_run(code: str) -> list[str]:
    """CODE as a function body, the ways a console would read it: as one
    expression; as statements whose last one is the value, as in
    `await x(); y`; and as statements that `return` what they mean to."""

    ways = [f"return ({code}\n);"]
    trimmed = code.rstrip().rstrip(";")
    cut = max(trimmed.rfind(";"), trimmed.rfind("\n"))
    if cut > 0:
        head, last = trimmed[:cut + 1], trimmed[cut + 1:].strip()
        if last and not last.startswith(_STATEMENT_WORDS):
            ways.append(f"{head}\nreturn ({last}\n);")
    ways.append(code)
    return ways


def run_script(code: str) -> tuple[str, str]:
    """Run CODE in the open page, as the console would: an expression's
    value comes back, statements can `return` one, and `await` works.
    What it logged meanwhile comes with it. `(text, why)`."""

    if not is_open():
        return "", NO_PAGE
    code = code.strip()
    if not code:
        return "", "run needs the JavaScript to run, in value."
    from playwright.sync_api import Error as PlaywrightError

    found = None
    problem = ""
    for body in _ways_to_run(code):
        try:
            found = _session.page.evaluate(_RUN_JS % body)
            break
        except PlaywrightError as exc:
            # A way the code does not parse: the next way, then.
            problem = problem or _first_line(exc)
    if found is None:
        return "", problem
    text = _unsecret(str(found.get("text", "")))
    if len(text) > MAX_RUN_RESULT:
        more = len(text) - MAX_RUN_RESULT
        text = text[:MAX_RUN_RESULT] + f"\n... ({more} more)"
    parts = [
        ("Returned" if found.get("ok") else "Threw")
        + f" ({found.get('kind', '')}):\n{text}"
    ]
    if found.get("logs"):
        parts.append("Logged:\n" + _unsecret("\n".join(found["logs"][:50])))
    return "\n".join(parts), ""


_INSPECT_JS = """
([el, props]) => {
  const box = el.getBoundingClientRect();
  const style = getComputedStyle(el);
  const attrs = {};
  for (const a of el.attributes) {
    if (a.name !== 'data-flash-id') attrs[a.name] = a.value.slice(0, 200);
  }
  const styles = {};
  for (const p of props) styles[p] = style.getPropertyValue(p);
  const path = [];
  let n = el;
  while (n && n.nodeType === 1 && path.length < 6) {
    let part = n.tagName.toLowerCase();
    if (n.id) part += '#' + n.id;
    else if (n.classList.length) {
      part += '.' + [...n.classList].slice(0, 2).join('.');
    }
    path.unshift(part);
    n = n.parentElement;
  }
  return {
    tag: el.tagName.toLowerCase(), path: path.join(' > '), attrs, styles,
    box: {
      x: Math.round(box.x), y: Math.round(box.y),
      width: Math.round(box.width), height: Math.round(box.height),
    },
    text: (el.innerText || '').replace(/\\s+/g, ' ').trim().slice(0, 300),
    children: el.children.length,
    html: el.outerHTML,
    visible: !!(box.width && box.height) && style.visibility !== 'hidden'
      && style.display !== 'none',
  };
}
"""


def inspect(target: str, properties: Optional[list] = None) -> tuple[str, str]:
    """One element of the open page, closely: where it sits in the page,
    its attributes, its box, its computed style, and its HTML. TARGET is
    an element number, a CSS selector, or its text. `(text, why)`."""

    if not is_open():
        return "", NO_PAGE
    from playwright.sync_api import Error as PlaywrightError

    wanted = [
        str(p).strip() for p in (properties or []) if str(p).strip()
    ] or list(STYLE_PROPERTIES)
    try:
        located = _locate(_session.page, target.strip())
        found = located.evaluate(
            "(el, props) => (" + _INSPECT_JS.strip() + ")([el, props])",
            wanted,
        )
    except (PageProblem, PlaywrightError) as exc:
        return "", _first_line(exc)
    box = found["box"]
    html = _unsecret(found["html"])
    if len(html) > MAX_HTML:
        more = len(found["html"]) - MAX_HTML
        html = html[:MAX_HTML] + f"\n... ({more} more)"
    parts = [
        f"<{found['tag']}> at {found['path']}",
        f"Box: {box['width']}x{box['height']} at ({box['x']}, {box['y']})"
        + ("" if found["visible"] else ", not visible"),
        f"Children: {found['children']}",
    ]
    if found["text"]:
        parts.append(f"Text: {found['text']}")
    if found["attrs"]:
        parts.append("Attributes:\n" + "\n".join(
            f"  {k}: {v}" for k, v in found["attrs"].items()
        ))
    parts.append("Computed style:\n" + "\n".join(
        f"  {k}: {v}" for k, v in found["styles"].items() if v != ""
    ))
    parts.append("HTML:\n" + html)
    return "\n".join(parts), ""


# Real time --------------------------------------------------------------

# A game that moves sixty times a second cannot wait for a model to look
# and think between frames. So the model writes a reflex instead: a short
# JavaScript policy the page runs every frame, reading the canvas's
# pixels and pressing keys or clicking, faster than any person, for as
# long as it is asked. It watches how the run went, changes the policy,
# and runs again.
MOST_PLAY_SECONDS = 120


def _play_js() -> str:
    return (Path(__file__).parent / "web" / "play.js").read_text(
        encoding="utf-8")


MOST_ATTEMPTS = 50


def _play(policy: str, seconds: float = 20, until: str = "",
          canvas: str = "", start_keys: Optional[list] = None,
          record: str = "", attempts: int = 1, died: str = "",
          restart_keys: Optional[list] = None,
          progress: str = "") -> tuple[str, str]:
    """Run POLICY every frame for SECONDS, or until UNTIL is true.
    With ATTEMPTS, each time DIED is true the RESTART_KEYS are tapped and
    it plays again, its memory kept, until UNTIL or the attempts or the
    seconds run out; PROGRESS says how far each got. With RECORD, a path,
    the best attempt is filmed and saved there as WebM.
    Returns (what happened, "") or ("", why not)."""

    if not is_open():
        return "", NO_PAGE
    if taken():
        return "", TAKEN
    seconds = max(0.5, min(float(seconds or 20), MOST_PLAY_SECONDS))
    attempts = max(1, min(int(attempts or 1), MOST_ATTEMPTS))
    page = _session.page
    try:
        found = page.evaluate(
            _play_js(),
            [policy, seconds, until or "", canvas or "",
             [str(k) for k in start_keys or []], bool(record), attempts,
             died or "", [str(k) for k in restart_keys or []],
             progress or ""])
    except Exception as exc:  # noqa: BLE001
        return "", _first_line(exc)
    if found.get("error") and not found.get("frames"):
        return "", found["error"]
    return _played(found, record), ""


def _played(found: dict, record: str = "") -> str:
    """How a run went, in words, from what play.js handed back."""

    lines = [
        f"Ran {found['frames']} frames in {found['seconds']}s, "
        f"{found['actions']} actions"
        + (f"; stopped: {found['stopped']}" if found.get("stopped") else "")
        + ".",
        f"The page's title now: {found.get('title') or '(none)'}",
    ]
    tries = found.get("attempts") or []
    if len(tries) > 1 or (tries and tries[0].get("ended") == "died"):
        def said(t: dict) -> str:
            how = {"won": "won", "died": "died", "time": "ran out of time",
                   "error": "the policy threw"}.get(t.get("ended"), "")
            far = (f" at {t['progress']:g}%" if t.get("progress") is not None
                   else "")
            return f"#{t['attempt']}: {how}{far} after {t['seconds']}s"
        lines.append("Attempts: " + "; ".join(said(t) for t in tries) + ".")
        best = found.get("best") or {}
        if best:
            lines.append(f"Best: attempt {best.get('attempt')}"
                         + (f", {best['progress']:g}%"
                            if best.get("progress") is not None else "")
                         + (" (filmed)" if record else "") + ".")
    if not found.get("canvas"):
        lines.append("There is no canvas on the page: px and find see "
                     "nothing; act on the page with tap and click.")
    elif found.get("webgl"):
        lines.append("The canvas is WebGL: it is copied each frame to read "
                     "its pixels, so px, find and blobs work on it too.")
    if found.get("error"):
        lines.append(f"The policy threw: {found['error']}")
    if found.get("log"):
        lines.append("What it logged:\n" + "\n".join(found["log"]))
    video = str(found.get("video") or "")
    if record and "," in video:
        import base64

        try:
            Path(record).write_bytes(
                base64.b64decode(video.split(",", 1)[1]))
            lines.append(f"Recording: {record}")
        except (OSError, ValueError):
            pass
    lines.extend(_said_lines(found.get("said")))
    return "\n".join(lines)


def _said_lines(said: Any) -> list[str]:
    out = []
    for one in said or []:
        where = "in the game" if one.get("shown") else "in the chat"
        out.append(f"Said {where}: {one.get('text')}")
    return out


# Live: the reflex plays on in the page while the model thinks -------------

# A reflex alone plays fast but never thinks; a model alone thinks but is
# far too slow for a frame. Live runs are both: the reflex keeps playing
# every frame, and every few seconds the model looks in, at the screen and
# at what the reflex noticed, and decides: a new plan the reflex reads
# (api.plan), a new reflex, a word to whoever it is playing with. The game
# never waits for it.
MOST_LIVE_SECONDS = 600

_LIVE_START = """async (args) => {
  if (window.__flashPlay && !window.__flashPlay.done) { window.__flashPlay.stop(); await window.__flashPlay.promise; }
  window.__flashPlay = null;
  const going = (RUN)(args);
  if (!window.__flashPlay) { const r = await going; return r.error || "It did not start."; }
  window.__flashPlay.promise = going;
  return "";
}"""  # noqa: E501

_LIVE_LOOK = """async ([ms, plan, policy, say, stop]) => {
  const P = window.__flashPlay;
  if (!P) return { gone: true };
  let problem = "";
  if (!P.done) {
    if (plan !== null) P.api.plan = plan;
    if (policy) problem = P.setPolicy(policy);
    if (say) P.api.say(say);
    if (stop) P.stop();
    await Promise.race([P.promise, new Promise((r) => setTimeout(r, stop ? 0 : ms))]);
    if (stop) await P.promise;
  }
  if (P.done) { const result = P.result; window.__flashPlay = null; return { done: true, result, problem }; }
  let memory = "";
  try { memory = JSON.stringify(P.api.memory, (k, v) => typeof v === "number" ? Math.round(v * 10) / 10 : v); } catch { memory = "(not JSON)"; }
  return { done: false, problem, frames: P.api.frame, t: +P.api.t.toFixed(1), title: document.title,
    log: P.fresh.splice(0), said: P.said.splice(0), memory: memory.slice(0, 2500), plan: P.api.plan,
    actions: P.actions(), threw: P.threw() };
}"""  # noqa: E501


def _game_card() -> dict:
    """What a game made for playing with Flash says about itself, in its
    page: <meta name="flash-game"> (how to play it, for the model),
    <meta name="flash-invite"> (the address the user opens to join, made
    whole against the page's), and <script type="text/flash-reflex"> (a
    reflex to start from). Empty for any other page."""

    if not is_open():
        return {}
    try:
        return (
            _session.page.evaluate("""() => {
          const meta = (n) => document.querySelector(`meta[name="${n}"]`)?.content?.trim() || "";
          const invite = meta("flash-invite");
          let link = "";
          if (invite) { try { const u = new URL(invite, location.href); link = u.href; } catch { link = ""; } }
          const reflex = document.querySelector('script[type="text/flash-reflex"]')?.textContent?.trim() || "";
          return { about: meta("flash-game").slice(0, 3000), invite: link, reflex: reflex.slice(0, 20000) };
        }""")  # noqa: E501
            or {}
        )
    except Exception:  # noqa: BLE001
        return {}


def _live_running() -> bool:
    if not is_open():
        return False
    try:
        return bool(_session.page.evaluate(
            "() => !!(window.__flashPlay && !window.__flashPlay.done)"))
    except Exception:  # noqa: BLE001
        return False


def _play_live(policy: str = "", seconds: float = 120, until: str = "",
               canvas: str = "", start_keys: Optional[list] = None,
               record: str = "", look_every: float = 4, plan: Any = None,
               say: str = "", stop: bool = False) -> tuple[str, str]:
    """Start a live run of POLICY, or carry on the one going: set PLAN
    (what api.plan holds), swap in POLICY if given, SAY something, then
    let it play LOOK_EVERY seconds and say how it is going. STOP ends it.
    Returns (what happened, "") or ("", why not)."""

    if not is_open():
        return "", NO_PAGE
    if taken():
        return "", TAKEN
    page = _session.page
    going = _live_running()
    started = False
    if not going:
        if stop:
            return "", "There is no live run going to stop."
        if not str(policy or "").strip():
            return "", "Start a live run with a policy."
        seconds = max(1.0, min(float(seconds or 120), MOST_LIVE_SECONDS))
        args = [policy, seconds, until or "", canvas or "",
                [str(k) for k in start_keys or []], bool(record), 1, "",
                [], "", True]
        try:
            why = page.evaluate(
                _LIVE_START.replace("(RUN)", "(" + _play_js().strip() + ")"),
                args)
        except Exception as exc:  # noqa: BLE001
            return "", _first_line(exc)
        if why:
            return "", why
        started, policy = True, ""
    wait = max(0.0, min(float(look_every if look_every is not None else 4),
                        30.0))
    try:
        seen = page.evaluate(_LIVE_LOOK, [
            int(wait * 1000), plan if plan is not None else None,
            str(policy or ""), str(say or ""), bool(stop)])
    except Exception as exc:  # noqa: BLE001
        return "", _first_line(exc)
    if seen.get("gone"):
        return "", "The live run is gone: the page was left or reloaded."
    lines = []
    if seen.get("problem"):
        lines.append(seen["problem"] + " The old policy plays on.")
    if seen.get("done"):
        lines.append("The live run is over.")
        lines.append(_played(seen.get("result") or {}, record))
        return "\n".join(lines), ""
    lines.insert(0, (
        ("Started a live run: it plays on in the page between your looks. "
         if started else "Still playing. ")
        + f"{seen.get('t')}s in, {seen.get('frames')} frames, "
        f"{seen.get('actions')} actions."))
    lines.append(f"The page's title now: {seen.get('title') or '(none)'}")
    lines.append("api.plan: " + json.dumps(seen.get("plan"))[:600])
    lines.append("api.memory: " + str(seen.get("memory") or "{}"))
    if seen.get("threw"):
        lines.append(f"The policy is throwing: {seen['threw']}")
    if seen.get("log"):
        lines.append("Logged since you last looked:\n"
                     + "\n".join(seen["log"][-30:]))
    lines.extend(_said_lines(seen.get("said")))
    return "\n".join(lines), ""


play = None  # made below, on the browser's thread


# One thread for the browser ------------------------------------------------

# Playwright's objects answer only on the thread that made them, and the
# page outlives the turn that opened it: the user can take it over from
# the web page, on a thread of the server's. So every call that touches
# the browser runs on this one thread, whoever asks; between them, while
# somebody watches, the thread listens for the page's next picture.
view = View()


def _watched_page():
    return _session.page if view.watched() and is_open() else None


def _tend() -> None:
    """Between jobs: whoever watches gets the page as it is now."""

    session = _session
    if session is None or not is_open():
        view.tell({"open": False})
        return
    page = session.page
    cast = session.cast
    if cast is not None and (cast.page is not page or not view.watched()):
        cast.off()
        cast = session.cast = None
        if not view.watched():
            _resize(session)
    if not view.watched():
        return
    panel = (view.panel["width"], view.panel["height"])
    _resize(session, anew=session.panel not in (None, panel)
            and not taken_by_agent())
    shape = (_quality(), *session.size[2:])
    if cast is None or cast.shape != shape:
        cast = session.lens(page)
        if cast.shape:
            cast.off()
        cast.on(shape)
        session.cast, session.news = cast, True
    now = time.monotonic()
    if cast.unsure():
        cast.still()
    if session.news or now - session.looked > 1:
        session.news, session.looked = False, now
        _tell(session)


def taken_by_agent() -> bool:
    """Whether the agent is in the middle of something here: the page is
    not made another size under it."""

    return not taken() and time.monotonic() - _control["acted"] < 20


def _quality() -> int:
    return view.panel["quality"] if view.panel else 0


def _resize(session: "_Session", anew: bool = False) -> None:
    """The page's picture as sharp as the screen it is shown on. ANEW: the
    page itself as big as its panel too, which moves what is on it, so
    only as one is opened, or as the panel is made another size."""

    page, panel = session.page, view.panel
    if page is None:
        return
    fixed = session.fixed or (None if anew else session.size[:2])
    size = fitted(panel, fixed, session.size[:2])
    if anew and panel is None and view.last is not None:
        size = (*fitted(view.last, fixed, PLAIN_SIZE)[:2], 0, 0)
    session.size = size
    session.panel = panel and (panel["width"], panel["height"])
    was = session.sizes.get(id(page))
    if was == size:
        return
    if was is None or was[:2] != size[:2] or bool(was[2]) != bool(size[2]):
        page.set_viewport_size({"width": size[0], "height": size[1]})
        session.lens(page).resize(*size[:2],
                                  session.fine if size[2] else 1)
    session.sizes[id(page)] = size
    session.news = True


def _tell(session: "_Session") -> None:
    """Say what the page is, for the bar over its picture."""

    tabs = []
    for page in session.pages:
        tabs.append({"id": id(page), "url": page.url, "title": "",
                     "on": page is session.page,
                     "loading": session.loading.get(id(page), False)})
    here = session.lens(session.page).history()
    for tab in tabs:
        if tab["on"]:
            tab["title"] = session.titles[tab["id"]] = here.get("title", "")
        else:
            tab["title"] = session.titles.get(tab["id"], "")
    dialog = session.dialog
    view.tell({
        "open": True, "taken": taken(), "url": here.get("url", ""),
        "title": here.get("title", ""), "back": here.get("back", False),
        "forward": here.get("forward", False), "tabs": tabs,
        "loading": session.loading.get(id(session.page), False),
        "width": session.size[0], "height": session.size[1],
        "cursor": session.cursor, "list": session.list,
        "dialog": dialog and {
            "kind": dialog.type, "text": dialog.message[:2000],
            "value": dialog.default_value},
        "files": session.chooser and {
            "many": session.chooser.is_multiple()},
        "saved": session.saved[-3:],
    })


_worker = Worker(_watched_page, _tend)
view.changed = _worker.ring


def _on_browser_thread(fn):
    import functools

    @functools.wraps(fn)
    def run(*args, **kwargs):
        if _worker.here():
            return fn(*args, **kwargs)
        return _worker.submit(fn, *args, **kwargs).result()

    return run


# Signing in ------------------------------------------------------------------

# Where a sign-in form asks for the username, most likely first. Each
# is checked to be on screen and typable before it is used.
_USER_FIELDS = ", ".join(
    f'input{what}:not([type="password" i]):not([type="hidden" i])'
    for what in (
        '[autocomplete~="username" i]', '[autocomplete~="email" i]',
        '[type="email" i]', '[name*="user" i]', '[name*="email" i]',
        '[name*="login" i]', '[id*="user" i]', '[id*="email" i]',
        '[id*="login" i]',
    )
)
_PASSWORD_FIELDS = 'input[type="password" i]'
_SUBMITS = ('button[type="submit" i], input[type="submit" i], '
            'button:not([type])')
_SUBMIT_WORDS = re.compile(
    r"^\s*(sign ?in|log ?in|continue|next|submit)\b", re.IGNORECASE)
# How long a site that asks for the username first has to show the
# password field after it.
SECOND_STEP_MS = 10000
# Empties every password field still filled on the page, once the form
# has gone, so nothing that reads the page afterwards finds it there.
_FORGET_JS = """() => {
  for (const box of document.querySelectorAll('input[type="password" i]')) {
    if (box.value) {
      box.value = '';
    }
  }
}"""


def _shown(scope, selector: str, typable: bool = True):
    """The first element SELECTOR finds in SCOPE that is on screen (and,
    with TYPABLE, can be typed into), or None."""

    found = scope.locator(selector)
    for index in range(min(found.count(), 12)):
        item = found.nth(index)
        try:
            if item.is_visible() and (
                    item.is_editable() if typable else item.is_enabled()):
                return item
        except Exception:  # noqa: BLE001
            continue
    return None


def _wait_for_password(page, wait_ms: int):
    waited = 0
    while True:
        box = _shown(page, _PASSWORD_FIELDS)
        if box is not None or waited >= wait_ms:
            return box
        page.wait_for_timeout(250)
        waited += 250


def _send_button(page, box):
    """The button that sends the form BOX is in, or the page's sign-in
    button when it has no form."""

    form = box.locator("xpath=ancestor::form[1]")
    if form.count():
        button = _shown(form.first, _SUBMITS, typable=False)
        if button is not None:
            return button
    named = page.get_by_role("button", name=_SUBMIT_WORDS)
    for index in range(min(named.count(), 6)):
        item = named.nth(index)
        try:
            if item.is_visible() and item.is_enabled():
                return item
        except Exception:  # noqa: BLE001
            continue
    return None


# Notes on the page whether a form was sent, so a press of Enter that
# sent one is never followed by a click that sends it again.
_MARK_SENDING_JS = """() => {
  window.__flashSent = false;
  document.addEventListener('submit', () => { window.__flashSent = true; },
                            {capture: true, once: true});
}"""


def _requests() -> int:
    return len(getattr(_session, "network", None) or [])


def _mark_sending(page) -> tuple[str, int]:
    """Where the page is and how much it has fetched, before a press that
    may send its form."""

    try:
        page.evaluate(_MARK_SENDING_JS)
    except Exception:  # noqa: BLE001, S110
        pass
    return page.url, _requests()


def _was_sent(page, before: tuple[str, int]) -> bool:
    """Whether the page went somewhere, fetched something or sent a form
    since BEFORE: if so, the press did its work."""

    url, fetched = before
    if page.url != url or _requests() > fetched:
        return True
    try:
        return page.evaluate("() => window.__flashSent === true") is True
    except Exception:  # noqa: BLE001
        return False


def _sign_in(saved_host: str, username: str, password: str,
             wait_ms: int = 0) -> str:
    """Type a saved login into the open page and send it, only while the
    page is on https at SAVED_HOST or a part of it (signin.covers).
    Returns what was typed, never the password; raises PageProblem."""

    from playwright.sync_api import Error as PlaywrightError

    from . import signin

    if not is_open():
        raise PageProblem(NO_PAGE)
    page = _session.page

    def on_its_site() -> None:
        url = page.url
        here = signin.host_of(url) or "no site"
        if not signin.secure(url):
            raise PageProblem(
                f"The page ({here}) is not on https, so nothing was typed.")
        if not signin.covers(saved_host, url):
            raise PageProblem(
                f"The page is on {here}, not {saved_host}, where the login "
                "was saved, so nothing was typed.")

    typed = []
    try:
        on_its_site()
        user_box = _shown(page, _USER_FIELDS)
        password_box = _shown(page, _PASSWORD_FIELDS)
        if user_box is None and password_box is None:
            raise PageProblem(
                "There is no sign-in form on this page. Open the page where "
                "the site asks for the username or the password, and try "
                "again.")
        if user_box is not None and username:
            user_box.fill(username, timeout=ACTION_TIMEOUT_MS)
            typed.append("the username")
        if password_box is None:
            # The username first, then the password on the next step.
            before = _mark_sending(page)
            user_box.press("Enter", timeout=ACTION_TIMEOUT_MS)
            password_box = _wait_for_password(page, 3000)
            if password_box is None and not _was_sent(page, before):
                button = _send_button(page, user_box)
                if button is not None:
                    button.click(timeout=ACTION_TIMEOUT_MS)
            if password_box is None:
                password_box = _wait_for_password(page, SECOND_STEP_MS)
            if password_box is None:
                raise PageProblem(
                    "The site took the username but showed no password "
                    "field after it. Look at the page: it may want "
                    "something else first.")
            on_its_site()
        password_box.fill(password, timeout=ACTION_TIMEOUT_MS)
        typed.append("the password")
        before = _mark_sending(page)
        since = time.monotonic()
        password_box.press("Enter", timeout=ACTION_TIMEOUT_MS)
        _settle(page, wait_ms, ACTION_TIMEOUT_MS, since=since)
        if not _was_sent(page, before):
            # Enter sent nothing: the form's own button does.
            button = _send_button(page, password_box)
            if button is not None:
                button.click(timeout=ACTION_TIMEOUT_MS)
                _settle(page, 0, ACTION_TIMEOUT_MS, since=since)
    except PlaywrightError as exc:
        raise PageProblem(_first_line(exc)) from exc
    finally:
        try:
            page.evaluate(_FORGET_JS)
        except Exception:  # noqa: BLE001, S110
            pass
        _session.redraw_cursor()
    return "Typed " + " and ".join(typed) + " and sent the form."


# Taking it over --------------------------------------------------------------

# While the user has the browser, the agent's actions wait: each is told
# so, and to look again once it is handed back.
_control: dict[str, Any] = {
    "taken": False, "since": 0.0, "chat": "", "acted": 0.0,
    # The answer to a question the page has asked them, once they gave it.
    "answer": None,
    "quiet": False, "used": 0.0,
}
# How long the user leaves the page alone before it is not theirs any more,
# when they never took it in so many words.
LEFT_ALONE_SECONDS = 60
# As much as one paste puts in.
MAX_PASTE = 200_000
TAKEN = ("The user has taken control of the browser. Do nothing to it "
         "until they hand it back; then look again, as they may have "
         "changed the page.")


def taken() -> bool:
    return bool(_control["taken"])


def take_control(on: bool = True, chat: str = "",
                 quiet: bool = False) -> dict:
    """The user takes the browser (ON) or hands it back, from CHAT. Says
    where it is. QUIET: they only pressed something on a page Flash was not
    busy with, so it is Flash's again once they have left it alone."""

    if on and not is_open():
        raise PageProblem("There is no browser open to take over.")
    _control["taken"] = bool(on)
    _control["since"] = time.time() if on else 0.0
    _control["chat"] = chat if on else ""
    _control["quiet"], _control["used"] = quiet, time.monotonic()
    _show_whose(bool(on))
    url, title = where()
    size = viewport()
    return {"taken": taken(), "url": url, "title": title, **size}


def turn_began(chat: str) -> str:
    """The user has asked for something in CHAT: the browser they had there
    is Flash's again, with nothing to press. What to tell Flash of it: the
    site it is at, and no word of the page's own."""

    if not taken() or _control["chat"] != chat:
        return ""
    take_control(False)
    parts = urlparse(where()[0])
    if parts.scheme not in ("http", "https", "file"):
        return ""
    site = re.sub(r"[^\w.:-]", "", parts.netloc)[:100] or "a local file"
    return ("The user has your browser open beside this chat and was just "
            f"using it, at {site}. interact with action read or eval shows "
            "you the page as they left it; what they ask may be about it.")


def _show_whose(user: bool) -> None:
    """The user's own pointer over the page, or the agent's."""

    if not is_open():
        return
    _session.cursor, _session.list, _session.news = "default", None, True
    _session.at, _session.held = None, False
    if not user and _session.dialog is not None:
        _control["answer"] = {"accept": False}
    for frame in _session.page.frames:
        try:
            frame.evaluate(
                "(on) => window.__flashUser && window.__flashUser(on)", user)
        except Exception:  # noqa: BLE001  (a frame on its way out)
            continue


def _page_told(session: "_Session", source, what) -> bool:
    """What the page says while the user has it: how their pointer looks
    over it, or a list they opened. Whether they have it, when it asks."""

    if not isinstance(what, dict) or not taken():
        return False
    if "cursor" in what:
        session.cursor = str(what["cursor"])[:40]
        session.news = True
        _worker.ring()
    elif "list" in what:
        session.list = {"rows": what["list"], "at": what.get("at"),
                        "n": time.time()}
        session.list_frame = source["frame"]
        session.news = True
        _worker.ring()
    return True


def _follow(page, session: "_Session") -> None:
    """Keep up with a tab: where it goes, what it asks, what it saves."""

    def went(request) -> None:
        try:
            if request.is_navigation_request() \
                    and request.frame == page.main_frame:
                session.loading[id(page)] = session.news = True
        except Exception:  # noqa: BLE001, S110  (its frame has gone)
            pass

    def arrived(*_: Any) -> None:
        session.loading[id(page)] = False
        session.news = True

    def renewed(*_: Any) -> None:
        session.news = True

    page.on("request", went)
    page.on("load", arrived)
    page.on("domcontentloaded", renewed)
    page.on("framenavigated", renewed)
    page.on("requestfailed", lambda request: arrived()
            if request.is_navigation_request() else None)
    page.on("close", lambda *_: session.closed(page))
    page.on("dialog", lambda dialog: _asked(page, session, dialog))
    page.on("filechooser", lambda chooser: _wants_files(session, chooser))
    page.on("download", lambda download: _downloaded(session, download))


# How long a question on the page waits for the user.
DIALOG_SECONDS = 300


def _asked(page, session: "_Session", dialog) -> None:
    """The page asks something and stands still until it is answered: by
    the user while they have the browser, by a no otherwise, as before."""

    if not taken():
        if dialog.type == "beforeunload":
            dialog.accept()
            return
        session.problems.append(
            f"the page asked ({dialog.type}): {dialog.message[:300]} "
            "(it was dismissed)")
        dialog.dismiss()
        return
    _control["answer"] = None
    session.dialog = dialog
    _tell(session)
    until = time.monotonic() + DIALOG_SECONDS
    while _control["answer"] is None and time.monotonic() < until:
        page.wait_for_timeout(30)
    answer = _control["answer"] or {}
    session.dialog, session.news = None, True
    if answer.get("accept"):
        dialog.accept(str(answer.get("text") or ""))
    else:
        dialog.dismiss()


def answer_page(accept: bool, text: str = "") -> None:
    """What the user said to the question on the page."""

    _control["answer"] = {"accept": bool(accept), "text": text[:5000]}


def _wants_files(session: "_Session", chooser) -> None:
    if taken():
        session.chooser, session.news = chooser, True


def _downloads() -> Path:
    folder = Path.home() / "Downloads"
    return folder if folder.is_dir() else Path.home()


def _downloaded(session: "_Session", download) -> None:
    """Something the user pressed to download goes where they expect it."""

    if not taken():
        session.problems.append(
            f"the page offered a download, {download.suggested_filename}, "
            "which was not kept")
        return
    name = re.sub(r"[^\w. ()\[\]-]", "_",
                  Path(download.suggested_filename).name).lstrip(".")
    out = _downloads() / (name or "download")
    n = 1
    while out.exists():
        n += 1
        out = _downloads() / f"{Path(name).stem} ({n}){Path(name).suffix}"
    try:
        download.save_as(str(out))
        session.saved.append({"name": out.name, "n": time.time()})
    except Exception as exc:  # noqa: BLE001
        session.saved.append({"name": out.name, "n": time.time(),
                              "why": _first_line(exc)})
    session.news = True


def _viewport() -> dict:
    width, height = _session.size[:2] if is_open() else PLAIN_SIZE
    return {"width": width, "height": height}


def _live_frame(quality: int = 60) -> bytes:
    """What the page looks like now, as a JPEG, for the user to watch."""

    if not is_open():
        return b""
    try:
        return _session.page.screenshot(type="jpeg", quality=quality,
                                        scale="css")
    except Exception:  # noqa: BLE001
        return b""


# What is marked in the page, wherever it is: in a box being typed in
# (never one for a password), or anywhere else.
_MARKED_JS = """() => {
  let at = document.activeElement;
  while (at && at.shadowRoot && at.shadowRoot.activeElement) {
    at = at.shadowRoot.activeElement;
  }
  if (at && /^(input|textarea)$/i.test(at.tagName)) {
    if (String(at.type).toLowerCase() === 'password') return '';
    try {
      return at.value.slice(at.selectionStart, at.selectionEnd);
    } catch (e) { return ''; }
  }
  return String(getSelection() || '');
}"""


def _marked(page) -> str:
    for frame in page.frames:
        try:
            text = frame.evaluate(_MARKED_JS)
        except Exception:  # noqa: BLE001  (a frame on its way out)
            text = ""
        if text:
            return str(text)
    return ""


def _user_key(key: str) -> str:
    """KEY as the page's browser knows it: "Mod" is the key this
    computer's shortcuts are made with, whatever the user's own has."""

    return key[:40].replace(
        "Mod+", "Meta+" if sys.platform == "darwin" else "Control+")


def address(text: str, local: bool = True) -> str:
    """What was typed into the address bar, as an address: a site's name
    gets its https, this computer's its http, and words are looked up.
    LOCAL: the files on this computer are theirs to look at too."""

    text = text.strip()
    if re.match(r"^(https?:|about:blank$)", text, re.I):
        return text
    if re.match(r"^(file|view-source):", text, re.I):
        return text if local else SEARCH + quote_plus(text)
    # Treat local path syntax as a path on every platform, never as an
    # HTTPS host (Windows paths can contain dots and backslashes).
    if re.match(r"^(/|~[\\/]|[A-Za-z]:[\\/]|\\\\)", text):
        # Do not probe UNC shares as part of address-bar classification.
        if local and not text.startswith(("\\\\", "//")):
            found, _ = resolve_target(text)
            if found:
                return found
        return SEARCH + quote_plus(text)
    if re.match(r"^(localhost|127\.0\.0\.1|\[::1\]|0\.0\.0\.0"
                r"|[\w-]+\.local|10\.[\d.]+|192\.168\.[\d.]+)(:\d+)?(/|$|\?)",
                text, re.I) or re.match(r"^[\w.-]+:\d+(/|$)", text):
        return "http://" + text
    if not re.search(r"\s", text) and re.match(
            r"^[^\s/?#]+\.[^\W\d_][\w-]+(:\d+)?([/?#]|$)", text):
        return "https://" + text
    return SEARCH + quote_plus(text)


SEARCH = "https://duckduckgo.com/?q="
BUTTONS = ("left", "middle", "right")


def _point_at(session: "_Session", x: float, y: float) -> None:
    if session.at != (x, y):
        session.at = (x, y)
        session.page.mouse.move(x, y)


def _mouse(session: "_Session", kind: str, x: float, y: float,
           **more: float) -> None:
    """The pointer over the page, or its wheel, with no wait for the page
    to have dealt with it: they come faster than a page may answer."""

    session.at = None
    session.lens(session.page).post("Input.dispatchMouseEvent", {
        "type": kind, "x": x, "y": y, "pointerType": "mouse", **more})


def _user_act(kind: str, x: float = 0, y: float = 0, text: str = "",
              key: str = "", dx: float = 0, dy: float = 0,
              n: int = 1, button: str = "left",
              files: Optional[list] = None, local: bool = True) -> str:
    """Something the user did to the page while it is theirs. Says where
    the page is, or for a copy or a cut, what was marked."""

    if not taken():
        raise PageProblem("Take control of the browser first.")
    if not is_open():
        raise PageProblem(NO_PAGE)
    session, page = _session, _session.page
    _control["used"] = time.monotonic()
    button = button if button in BUTTONS else "left"
    if kind in ("down", "key", "click", "scroll"):
        session.list = None
    if kind == "click":
        page.mouse.click(x, y)
    elif kind == "dblclick":
        page.mouse.dblclick(x, y)
    elif kind == "move":
        # Something is held: it may be being dragged, which takes more.
        if session.held:
            _point_at(session, x, y)
        else:
            _mouse(session, "mouseMoved", x, y)
    elif kind == "down":
        _point_at(session, x, y)
        session.held = True
        page.mouse.down(button=button, click_count=max(1, min(int(n), 3)))
    elif kind == "up":
        _point_at(session, x, y)
        session.held = False
        page.mouse.up(button=button, click_count=max(1, min(int(n), 3)))
    elif kind == "scroll":
        _mouse(session, "mouseWheel", x, y, deltaX=dx, deltaY=dy)
    elif kind == "type":
        page.keyboard.type(text[:2000])
    elif kind == "key":
        page.keyboard.press(_user_key(key))
    elif kind == "paste":
        # Whole and at once, as a paste is: a line's end in it never
        # sends a form.
        page.keyboard.insert_text(text[:MAX_PASTE])
    elif kind in ("copy", "cut"):
        marked = _marked(page)
        if marked and kind == "cut":
            page.keyboard.press(_user_key("Mod+x"))
        return marked
    elif kind == "choose":
        frame, session.list, session.list_frame = \
            session.list_frame, None, None
        if frame is not None:
            frame.evaluate("(at) => window.__flashChoose(at)", int(n))
    elif kind == "files":
        chooser, session.chooser = session.chooser, None
        if chooser is not None and files:
            chooser.set_files([{
                "name": str(f.get("name") or "file")[:200],
                "mimeType": str(f.get("type") or "application/octet-stream"),
                "buffer": base64.b64decode(str(f.get("data") or "")),
            } for f in files[:20]])
    elif kind == "goto":
        session.loading[id(page)] = True
        session.fixed = None
        _resize(session, anew=True)
        page.goto(address(text, local), wait_until="commit",
                  timeout=NAVIGATION_TIMEOUT_MS)
    elif kind == "back":
        page.go_back(wait_until="commit", timeout=NAVIGATION_TIMEOUT_MS)
    elif kind == "forward":
        page.go_forward(wait_until="commit", timeout=NAVIGATION_TIMEOUT_MS)
    elif kind == "reload":
        page.reload(wait_until="commit", timeout=NAVIGATION_TIMEOUT_MS)
    elif kind == "stop":
        page.evaluate("window.stop()")
        session.loading[id(page)] = False
    elif kind == "newtab":
        session.fixed = None
        _new_tab(session)
        _resize(session, anew=True)
        if text:
            session.page.goto(address(text, local), wait_until="commit",
                              timeout=NAVIGATION_TIMEOUT_MS)
    elif kind in ("tab", "closetab"):
        tab = next((p for p in session.pages if id(p) == int(n)), None)
        if tab is not None and kind == "tab":
            session.page = tab
        elif tab is not None:
            if len(session.pages) == 1:
                _new_tab(session)
            tab.close()
    elif kind == "where":
        pass
    else:
        raise PageProblem(f"Unknown action {kind!r}.")
    if kind not in ("move", "scroll"):
        session.news = True
    return session.page.url


def _new_tab(session: "_Session") -> None:
    if len(session.pages) >= MOST_TABS:
        session.pages[0].close()
    session.add(session.context.new_page())


def _user_acts(acts: list[dict], local: bool = True) -> dict:
    """What the user did, in order: what came of the last of it."""

    said: dict[str, str] = {}
    for act in acts[:200]:
        kind = str(act.get("kind") or "")
        got = _user_act(
            kind, float(act.get("x") or 0), float(act.get("y") or 0),
            str(act.get("text") or ""), str(act.get("key") or ""),
            float(act.get("dx") or 0), float(act.get("dy") or 0),
            int(act.get("n") or 0), str(act.get("button") or "left"),
            act.get("files") if isinstance(act.get("files"), list) else None,
            local)
        said["text" if kind in ("copy", "cut") else "url"] = got
    if is_open():
        _session.lens(_session.page).touched()
    return said


def _show_page(text: str, chat: str, whose: tuple,
               local: bool = True) -> dict:
    if not is_open():
        why = open_page("about:blank", whose=whose)
        if why:
            raise PageProblem(why)
    take_control(True, chat, quiet=True)
    if text.strip():
        _user_act("goto", text=address(text, local))
    return {"url": _session.page.url}


viewport = _on_browser_thread(_viewport)
play = _on_browser_thread(_play)
play_live = _on_browser_thread(_play_live)
live_running = _on_browser_thread(_live_running)
game_card = _on_browser_thread(_game_card)
live_frame = _on_browser_thread(_live_frame)
user_act = _on_browser_thread(_user_act)
user_acts = _on_browser_thread(_user_acts)
_show_page = _on_browser_thread(_show_page)
_show_whose = _on_browser_thread(_show_whose)


def show_page(text: str, chat: str, local: bool = True) -> dict:
    """The user opens the browser themselves, at TEXT, an address or words
    to look up, or as it stands."""

    from . import incognito, people

    whose = (people.current() or people.OWNER,
             chat if incognito.is_on(chat) else "")
    return _show_page(text, chat, whose, local)


_interact = interact


def _interact_unless_taken(action: str, **kwargs) -> tuple[str, str]:
    if taken() and _control["quiet"] and \
            time.monotonic() - _control["used"] > LEFT_ALONE_SECONDS:
        take_control(False)
    if taken():
        return "", TAKEN
    _control["acted"] = time.monotonic()
    try:
        return _interact(action, **kwargs)
    finally:
        _control["acted"] = time.monotonic()


interact = _interact_unless_taken


def _open_page_for_them(url: str, **kwargs) -> str:
    # Asked on the thread that knows who it works for.
    return _open_page(url, **{"whose": _whose(), **kwargs})


_close_session = close_session
_open_page = _on_browser_thread(open_page)
open_page = _open_page_for_them

for _name in ("interact", "tabs", "snapshot", "elements", "where",
              "close_session", "network", "request", "console",
              "run_script", "inspect"):
    globals()[_name] = _on_browser_thread(globals()[_name])

sign_in = _on_browser_thread(_sign_in)
