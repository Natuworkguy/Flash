"""Flash's browser, live: the picture of the page as it changes, for
whoever is watching or driving it in the panel, and the one thread all of
the browser's work runs on.

The page sends a picture each time it is drawn differently, and none while
it stands still, so a watcher sees it move as it moves and a page at rest
costs nothing. `Worker` is the thread: Playwright's objects answer only on
the thread that made them, and tell their news (a picture, a new tab, a
question the page asks) only while that thread listens, so between jobs it
listens, and a job wakes it at once. `View` is what the watchers read, each
on a thread of its own, always the newest: a slow connection misses
pictures, never falls behind.
"""

import asyncio
import base64
import threading
import time
from collections import deque
from collections.abc import Callable
from concurrent.futures import Future
from inspect import signature
from typing import Any, Optional

# How long the thread listens before it looks around by itself.
LISTEN_SECONDS = 0.25
# The narrowest a page is drawn for a panel that is itself narrower, so a
# site made for a computer keeps its computer look; a phone's screen gets
# the page as a phone would.
LEAST_WIDTH = 960
PHONE_WIDTH = 600
# How finely the page is drawn while it is watched, before it is brought
# to the size of the screen it is shown on.
FINE = 2
# The page has stood still this long: one more look, in case the last of its
# pictures was one the browser let go.
STILL_SECONDS = 0.3
# How well the picture is kept: hard to tell from the page on this
# computer, a little lighter over a network.
QUALITY_HERE = 90
QUALITY_AWAY = 70


class Worker:
    """The browser's own thread. Listens to `page()`, when there is one to
    listen to, between jobs, and calls `tend` after each."""

    def __init__(self, page: Callable[[], Any],
                 tend: Callable[[], None]) -> None:
        self._page = page
        self._tend = tend
        self._cond = threading.Condition()
        self._jobs: deque = deque()
        self._bell: Optional[tuple] = None
        self._thread: Optional[threading.Thread] = None

    def here(self) -> bool:
        return threading.current_thread() is self._thread

    def submit(self, fn: Callable, *args, **kwargs) -> Future:
        done: Future = Future()
        with self._cond:
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(
                    target=self._run, name="flash-browser", daemon=True)
                self._thread.start()
            self._jobs.append((done, fn, args, kwargs))
        self.ring()
        return done

    def ring(self) -> None:
        """Wake the thread: a job came, or somebody began to watch."""

        with self._cond:
            bell = self._bell
            self._cond.notify_all()
        if bell is not None:
            loop, event = bell
            try:
                loop.call_soon_threadsafe(event.set)
            except RuntimeError:  # its browser has just closed
                pass

    def _run(self) -> None:
        while True:
            with self._cond:
                job = self._jobs.popleft() if self._jobs else None
            if job is not None:
                done, fn, args, kwargs = job
                try:
                    done.set_result(fn(*args, **kwargs))
                except BaseException as exc:  # noqa: BLE001  (its asker's)
                    done.set_exception(exc)
                continue
            try:
                self._tend()
                page = self._page()
            except Exception:  # noqa: BLE001  (a page on its way out)
                page = None
            if page is not None:
                self._listen(page)
                continue
            with self._cond:
                if not self._jobs:
                    # Looked at again now and then all the same.
                    self._cond.wait(5)

    def _listen(self, page) -> None:
        """Let the browser tell its news until the bell rings."""

        event = asyncio.Event()

        async def until_rung() -> None:
            try:
                await asyncio.wait_for(event.wait(), LISTEN_SECONDS)
            except asyncio.TimeoutError:
                pass

        try:
            with self._cond:
                if self._jobs:
                    return
                self._bell = (page._loop, event)
            page._sync(until_rung())
        except Exception:  # noqa: BLE001  (a Playwright made otherwise)
            try:
                page.wait_for_timeout(5)
            except Exception:  # noqa: BLE001  (the page has gone)
                time.sleep(0.05)
        finally:
            with self._cond:
                self._bell = None


class View:
    """The newest picture and what there is to say of the page, for its
    watchers."""

    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._watchers: dict[int, dict] = {}
        self._next = 0
        self.picture: tuple[int, bytes] = (0, b"")
        self.said: tuple[int, dict] = (0, {"open": False})
        # Rung when a watcher comes or goes.
        self.changed: Callable[[], None] = lambda: None
        # What the last panel asked for: its size in the user's own
        # pixels, and how many of the screen's go into one.
        self.panel: Optional[dict] = None
        # The last one there was, for a page opened before its panel is.
        self.last: Optional[dict] = None

    def join(self, width: float, height: float, scale: float,
             here: bool) -> int:
        with self._cond:
            self._next += 1
            me = self._next
            self._watchers[me] = {
                "width": max(1.0, width), "height": max(1.0, height),
                "scale": max(0.5, min(scale or 1.0, 4.0)),
                "quality": QUALITY_HERE if here else QUALITY_AWAY}
            self.panel = self.last = self._watchers[me]
        self.changed()
        return me

    def leave(self, me: int) -> None:
        with self._cond:
            self._watchers.pop(me, None)
            left = list(self._watchers.values())
            self.panel = left[-1] if left else None
        self.changed()

    def watched(self) -> bool:
        return bool(self._watchers)

    def show(self, picture: bytes) -> None:
        with self._cond:
            self.picture = (self.picture[0] + 1, picture)
            self._cond.notify_all()

    def tell(self, said: dict) -> None:
        with self._cond:
            if said != self.said[1]:
                self.said = (self.said[0] + 1, said)
                self._cond.notify_all()

    def wait(self, picture: int, said: int, seconds: float) -> tuple:
        """The newest (picture, said) once either is newer than the ones
        numbered PICTURE and SAID, or after SECONDS as they stand."""

        with self._cond:
            self._cond.wait_for(
                lambda: self.picture[0] != picture or self.said[0] != said,
                timeout=seconds)
            return self.picture, self.said


def fitted(panel: Optional[dict], fixed: Optional[tuple[int, int]],
           now: tuple[int, int]) -> tuple[int, int, int, int]:
    """How big to draw the page for PANEL, and how big its picture: as many
    pixels as the screen has there. The page's own size is FIXED when the
    agent asked for one, and as it is NOW when nobody is watching, which
    takes no picture."""

    if panel is None:
        return (*(fixed or now), 0, 0)
    if fixed:
        width, height = fixed
        shown = min(panel["width"], panel["height"] * width / height)
    else:
        shown = panel["width"]
        width = round(shown)
        if shown >= PHONE_WIDTH:
            width = max(LEAST_WIDTH, width)
        height = max(200, min(4000, round(width * panel["height"] / shown)))
    wide = min(shown * panel["scale"], width * FINE)
    return width, height, round(wide), round(wide * height / width)


class Lens:
    """One page seen through the browser's own protocol: its size, where
    it has been, and its pictures, going to a View while it is on."""

    def __init__(self, page, view: View) -> None:
        self.page = page
        self.view = view
        self.shape: tuple = ()
        self.seen = 0
        self.began = 0.0
        # When the newest picture came, and whether it has been looked at
        # again since.
        self.newest = 0.0
        self.sure = True
        self.cdp = page.context.new_cdp_session(page)
        self.cdp.on("Page.screencastFrame", self._drawn)

    def on(self, shape: tuple[int, int, int]) -> None:
        """Pictures from now on: how good, how wide and how high, SHAPE
        says. A page that stands still may send no first one: `still`
        takes it."""

        self.shape, self.seen = shape, 0
        self.cdp.send("Page.startScreencast", {
            "format": "jpeg", "quality": shape[0], "maxWidth": shape[1],
            "maxHeight": shape[2], "everyNthFrame": 1})
        self.began = time.monotonic()

    def off(self) -> None:
        self.shape = ()
        try:
            self.cdp.send("Page.stopScreencast")
        except Exception:  # noqa: BLE001, S110  (the page has gone)
            pass

    def post(self, method: str, params: dict) -> None:
        """Tell the browser something and go on, with no wait for it to
        have been done: what is told next still comes after."""

        try:
            send = self.cdp._impl_obj.send
            # Newer ones ask for more than older ones: all of it may be None.
            more = {name: None for name, one in signature(send).parameters
                    .items() if name not in ("method", "params")
                    and one.default is one.empty}
            task = self.cdp._loop.create_task(
                send(method=method, params=params, **more))
            task.add_done_callback(
                lambda done: done.cancelled() or done.exception())
        except (AttributeError, TypeError):  # a Playwright made otherwise
            self.cdp.send(method, params)

    def _drawn(self, frame: dict) -> None:
        # At once: with two unanswered the browser lets the next one go.
        self.post("Page.screencastFrameAck",
                  {"sessionId": frame["sessionId"]})
        if not self.shape:
            return
        self.seen += 1
        now = time.monotonic()
        # A look makes the page send a picture too: that is no news.
        self.sure = self.sure and now - self.newest < 0.2
        if not self.sure:
            self.newest = now
        self.view.show(base64.b64decode(frame["data"]))

    def touched(self) -> None:
        """Something was done to the page, so it may look different."""

        self.newest, self.sure = time.monotonic(), False

    def unsure(self) -> bool:
        """Whether what is shown may not be the page as it stands."""

        now = time.monotonic()
        return bool(self.shape) and (
            not self.seen and now - self.began > 0.15
            or not self.sure and now - self.newest > STILL_SECONDS)

    def still(self) -> None:
        got = self.cdp.send("Page.captureScreenshot", {
            "format": "jpeg", "quality": self.shape[0],
            "optimizeForSpeed": True})
        self.seen += 1
        self.newest, self.sure = time.monotonic(), True
        self.view.show(base64.b64decode(got["data"]))

    def resize(self, width: int, height: int, fine: int) -> None:
        self.cdp.send("Emulation.setDeviceMetricsOverride", {
            "width": width, "height": height, "deviceScaleFactor": fine,
            "mobile": False})

    def history(self) -> dict:
        """Where the page is and has been, from the browser itself, so a
        page that is busy is not asked."""

        got = self.cdp.send("Page.getNavigationHistory")
        entries, at = got["entries"], got["currentIndex"]
        now = entries[at] if 0 <= at < len(entries) else {}
        return {"url": now.get("url", ""), "title": now.get("title", ""),
                "back": at > 0, "forward": at < len(entries) - 1}
