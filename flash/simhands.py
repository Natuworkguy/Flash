"""Using an app in the iPhone simulator like a person: seeing what is on
screen by name, tapping, typing, swiping, going back.

It is Apple's own UI testing (XCUITest), which comes with Xcode: a small
UI test of Flash's (ios_hands.swift) that opens any app by its bundle id
and does what Flash asks, one step at a time. The other ways were passed
over: the Mac's mouse on the simulator's window takes the computer from
the user and only knows pixels; tools made by others are one more thing
to install; and Apple's simctl can't touch the screen at all. This works
with the window shut, leaves the mouse alone, and knows a button by its
name.

The test is built once for each Xcode, kept in ~/.flash/xcode/hands, and
left running beside a simulator while Flash uses it (it ends by itself
after ten quiet minutes). Flash and the test pass notes through a folder:
programs in a simulator run on the Mac and read its files.
"""

from __future__ import annotations

import atexit
import contextlib
import hashlib
import json
import os
import shutil
import subprocess  # nosec B404 -- Apple's own tools, fixed argv
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, Optional

from . import iosapp

ROOT = Path.home() / ".flash" / "xcode" / "hands"
SOURCE = Path(__file__).with_name("ios_hands.swift")
NAME = "FlashHands"
IDLE_SECONDS = 600
BUILD_SECONDS = 600
START_SECONDS = 420
# A step past this means the app has stopped answering: Apple's testing
# waits on an app that is busy, and gives up long before this.
STEP_SECONDS = 120


class HandsError(RuntimeError):
    pass


class NotStarted(HandsError):
    """The hands never got going there: nothing the app did."""


class NotAnswering(HandsError):
    """The app, or the test working it, stopped answering."""


def _env(folder: str = "") -> dict:
    """What xcodebuild runs with. TEST_RUNNER_X reaches the test as X."""

    from . import xcode

    env = xcode.tool_env()
    if folder:
        env["TEST_RUNNER_HANDS_DIR"] = folder
        env["TEST_RUNNER_HANDS_IDLE"] = str(IDLE_SECONDS)
    return env


def build(run: Any, destination: str, version: str,
          root: Optional[Path] = None) -> Path:
    """The built test, made the first time and after an Xcode or a Flash
    update: the .xctestrun that starts it."""

    code = SOURCE.read_text(encoding="utf-8")
    key = hashlib.sha256((version + code).encode()).hexdigest()[:12]
    home = (root or ROOT) / key
    products = home / "built" / "Build" / "Products"
    ready = sorted(products.glob("*.xctestrun"))
    if ready and (home / "ok").exists():
        return ready[0]
    shutil.rmtree(home, ignore_errors=True)
    (home / NAME).mkdir(parents=True)
    (home / NAME / f"{NAME}.swift").write_text(code, encoding="utf-8")
    iosapp.write_project(home, NAME, [{
        "name": NAME, "kind": "uitests", "settings": {
            "CODE_SIGN_STYLE": "Automatic", "GENERATE_INFOPLIST_FILE": "YES",
            "PRODUCT_BUNDLE_IDENTIFIER": "flash.hands",
            "PRODUCT_NAME": "$(TARGET_NAME)"}}],
        {**iosapp.SHARED, "IPHONEOS_DEPLOYMENT_TARGET": "16.0",
         "SWIFT_VERSION": "5.0", "TARGETED_DEVICE_FAMILY": "1,2"})
    out, err, code_ = run(
        ["xcodebuild", "build-for-testing", "-project",
         str(home / f"{NAME}.xcodeproj"), "-scheme", NAME, "-destination",
         destination, "-derivedDataPath", str(home / "built")],
        BUILD_SECONDS)
    ready = sorted(products.glob("*.xctestrun"))
    if code_ or not ready:
        from . import xcode

        log = out + "\n" + err
        said = xcode.issues(log)["errors"] or log.strip().splitlines()[-12:]
        raise HandsError("Flash's hands for the simulator didn't build:\n"
                         + "\n".join(said[:8]))
    (home / "ok").write_text(version, encoding="utf-8")
    # The ones built for an older Xcode or an older Flash are not needed.
    for old in (root or ROOT).glob("*"):
        if old.is_dir() and old != home and (old / "built").exists():
            shutil.rmtree(old, ignore_errors=True)
    return ready[0]


Starter = Callable[[list, dict, Any], Any]


def _start(argv: list, env: dict, log: Any) -> subprocess.Popen:
    return subprocess.Popen(  # nosec B603
        argv, env=env, stdin=subprocess.DEVNULL, stdout=log,
        stderr=subprocess.STDOUT, start_new_session=True)


class Hands:
    """One simulator's: started when first used, and kept."""

    def __init__(self, udid: str, runner: Path,
                 starter: Starter = _start) -> None:
        self.udid, self.runner, self.starter = udid, runner, starter
        self.folder: Optional[Path] = None
        self.proc: Any = None
        self.count = 0
        self.lock = threading.Lock()

    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def start(self) -> None:
        import tempfile

        self.stop()
        talk = self.runner.parents[3] / "talk"
        talk.mkdir(parents=True, exist_ok=True)
        self.folder = Path(tempfile.mkdtemp(prefix=f"{self.udid[:8]}-",
                                            dir=talk))
        self.count = 0
        argv = ["xcodebuild", "test-without-building", "-xctestrun",
                str(self.runner), "-destination",
                f"platform=iOS Simulator,id={self.udid}",
                "-parallel-testing-enabled", "NO",
                "-collect-test-diagnostics", "never"]
        with (self.folder / "log.txt").open("w", encoding="utf-8") as log:
            self.proc = self.starter(argv, _env(str(self.folder)), log)
        self._until("ready.json", START_SECONDS,
                    "Flash's hands didn't start in the simulator",
                    NotStarted)

    def _log_end(self) -> str:
        with contextlib.suppress(OSError):
            text = (self.folder / "log.txt").read_text(encoding="utf-8",
                                                       errors="replace")
            return "\n".join(text.strip().splitlines()[-12:])
        return ""

    def _until(self, name: str, seconds: float, trouble: str,
               fault: type[HandsError] = NotAnswering) -> dict:
        """What the test wrote as NAME, once it has, or a FAULT."""

        path = self.folder / name
        until = time.monotonic() + seconds
        while time.monotonic() < until:
            with contextlib.suppress(OSError, ValueError):
                return json.loads(path.read_text(encoding="utf-8"))
            if not self.running():
                end = self._log_end()
                self.stop()
                raise (NotStarted if fault is NotStarted else HandsError)(
                    f"{trouble}: it ended.\n{end}".strip())
            time.sleep(0.05)
        end = self._log_end()
        self.stop()
        raise fault(f"{trouble} in {seconds:.0f} seconds.\n"
                    f"{end}".strip())

    def ask(self, do: str, limit: float = STEP_SECONDS, /,
            **what: Any) -> dict:
        """One step, and what is on screen after it, given LIMIT seconds.
        A step's own keys go as they are, its "seconds" too."""

        with self.lock:
            if not self.running():
                self.start()
            self.count += 1
            n = self.count
            draft = self.folder / f"ask-{n}.tmp"
            draft.write_text(json.dumps({"do": do, **what}),
                             encoding="utf-8")
            os.replace(draft, self.folder / f"ask-{n}.json")
            answer = self._until(f"answer-{n}.json", limit,
                                 "The app stopped answering")
            with contextlib.suppress(OSError):
                (self.folder / f"answer-{n}.json").unlink()
            return answer

    def stop(self) -> None:
        folder, proc = self.folder, self.proc
        self.folder = self.proc = None
        if folder is not None:
            with contextlib.suppress(OSError):
                (folder / "stop").write_text("", encoding="utf-8")
        if proc is not None and proc.poll() is None:
            try:
                proc.wait(timeout=3)
            except (subprocess.TimeoutExpired, TypeError):
                _end(proc)
        if folder is not None:
            shutil.rmtree(folder, ignore_errors=True)


def _end(proc: Any) -> None:
    import signal

    for sig in (signal.SIGTERM, getattr(signal, "SIGKILL", signal.SIGTERM)):
        with contextlib.suppress(OSError, AttributeError):
            os.killpg(proc.pid, sig)
        try:
            proc.wait(timeout=4)
            return
        except subprocess.TimeoutExpired:
            continue


_open: dict[str, Hands] = {}
_lock = threading.Lock()
_claims: dict[str, str] = {}


def reserve(udid: str, owner: str) -> None:
    """Keep another UI test from taking over a live phone preview."""
    with _lock:
        if udid in _claims or (udid in _open and _open[udid].running()):
            raise HandsError("That simulator is already being controlled.")
        _claims[udid] = owner


def owns(udid: str, owner: str) -> bool:
    with _lock:
        return _claims.get(udid) == owner


def release(udid: str, owner: str) -> None:
    with _lock:
        if _claims.get(udid) != owner:
            return
        _claims.pop(udid)
        one = _open.pop(udid, None)
    if one is not None:
        one.stop()


def hands(udid: str, run: Any, version: str,
          root: Optional[Path] = None, *, owner: str = "") -> Hands:
    """The hands on simulator UDID, built and started as needed."""

    with _lock:
        if _claims.get(udid, "") != owner:
            raise HandsError("That simulator is in use by a live preview.")
        kept = _open.get(udid)
        if kept is None:
            kept = _open[udid] = Hands(udid, build(
                run, f"platform=iOS Simulator,id={udid}", version, root))
    return kept


def let_go(udid: str = "") -> None:
    """Stop using a simulator, or every one: its own UI tests, or its
    being shut down, need it free."""

    with _lock:
        gone = [_open.pop(u) for u in list(_open) if udid in ("", u)]
        for u in list(_claims):
            if udid in ("", u):
                _claims.pop(u)
    for one in gone:
        one.stop()


atexit.register(let_go)


# ----- a step, as Flash writes it -----
# {"tap": "Add"}, {"type": "Milk", "into": "Item"}, {"swipe": "up"} ...
# A step names one thing to do; the rest of its keys say how.
STEPS = ("tap", "double_tap", "press", "type", "set", "key", "swipe",
         "scroll_to", "back", "wait_for", "gone", "expect", "expect_not",
         "turn", "home", "relaunch", "open_url", "look")


def _spot(value: Any) -> dict:
    """What a step names: a label, "#4", or {"x", "y"}."""

    if isinstance(value, dict):
        return {k: value[k] for k in ("x", "y") if k in value} \
            if "x" in value else {"what": str(value.get("what")
                                              or value.get("label") or "")}
    return {"what": f"#{value}" if isinstance(value, int)
            and not isinstance(value, bool) else str(value)}


def asked(step: Any) -> tuple[str, dict, str]:
    """STEP as (what the test is asked to do, with what, in words)."""

    if isinstance(step, str):
        step = {step: True} if step in STEPS else {"tap": step}
    if not isinstance(step, dict):
        raise HandsError(f"A step is an object like {{\"tap\": \"Add\"}}, "
                         f"not {step!r}.")
    kinds = [k for k in STEPS if k in step]
    if not kinds:
        raise HandsError(f"No such step: {json.dumps(step)}. A step has one "
                         "of: " + ", ".join(STEPS) + ".")
    kind = kinds[0]
    value = step[kind]
    if kind in ("tap", "double_tap", "press"):
        what = _spot(value)
        if "seconds" in step:
            what["seconds"] = step["seconds"]
        word = {"tap": "Tap", "double_tap": "Double-tap",
                "press": "Hold"}[kind]
        return kind, what, f"{word} {what.get('what') or 'the spot'}"
    if kind == "type":
        what = {"text": str(value), "clear": bool(step.get("clear")),
                "submit": bool(step.get("submit"))}
        if step.get("into") not in (None, ""):
            what.update(_spot(step["into"]))
        where = f" into {what['what']}" if what.get("what") else ""
        return "type", what, f"Type \"{str(value)[:60]}\"{where}"
    if kind == "set":
        return "set", {
            **_spot(value), "to": str(step.get("to", ""))}, \
            f"Set {value} to {step.get('to', '')}"
    if kind == "key":
        return "key", {"what": str(value)}, f"Press {value}"
    if kind == "swipe":
        what = {"way": str(value)}
        if step.get("on"):
            what.update(_spot(step["on"]))
        return "swipe", what, f"Swipe {value}"
    if kind == "scroll_to":
        return "scroll_to", _spot(value), f"Scroll to {value}"
    if kind == "turn":
        return "turn", {"way": str(value)}, f"Turn to {value}"
    if kind in ("wait_for", "gone", "expect", "expect_not"):
        gone = kind in ("gone", "expect_not")
        most = step.get("seconds", 10 if kind in ("wait_for", "gone") else 3)
        words = {"wait_for": "Wait for", "gone": "Wait until gone:",
                 "expect": "See", "expect_not": "Don't see"}[kind]
        return "wait", {**_spot(value), "gone": gone, "seconds":
                        max(0.0, min(60.0, float(most)))}, f"{words} {value}"
    return kind, {"url": str(value)} if kind == "open_url" else {}, {
        "back": "Go back", "home": "Go to the Home Screen",
        "relaunch": "Close it and open it again",
        "open_url": f"Open {value}", "look": "Look"}[kind]


def in_words(answer: dict, most: int = 80) -> str:
    """What is on screen, a line for each thing, numbered as #4 is."""

    state = answer.get("state", "")
    if state and state != "open":
        head = {"not running": "The app is not running.",
                "in the background": "The app is in the background: "
                                     "something else is in front."
                }.get(state, f"The app is {state}.")
    else:
        head = "On screen:"
    lines = []
    things = answer.get("things") or []
    for n, thing in enumerate(things, 1):
        words = [f"#{n} {thing.get('kind', '')}"]
        if thing.get("label"):
            words.append(json.dumps(thing["label"][:160],
                                    ensure_ascii=False))
        if thing.get("value"):
            words.append(f"= {json.dumps(thing['value'][:160], ensure_ascii=False)}")  # noqa: E501
        if thing.get("hint"):
            words.append(f"(empty shows {thing['hint'][:60]!r})")
        if thing.get("id"):
            words.append(f"[{thing['id'][:60]}]")
        for key, word in (("over", "on top of the app"),
                          ("selected", "selected"), ("off", "disabled"),
                          ("away", "off screen")):
            if thing.get(key):
                words.append(word)
        lines.append(" ".join(words))
    if len(lines) > most:
        lines = lines[:most] + [f"... and {len(things) - most} more"]
    if answer.get("keyboard"):
        lines.append("The keyboard is up.")
    if not things and state == "open":
        lines.append("Nothing with a name: a blank screen, or one drawn "
                     "without labels.")
    return "\n".join([head, *lines])


# Things too small for a finger, by Apple's own measure (44 points).
FINGER = 44


def layout_faults(answer: dict) -> list[str]:
    """What is plainly wrong with where things are, from their frames:
    off the side of the screen, on top of each other, with no name."""

    screen = answer.get("screen") or [0, 0]
    wide = float(screen[0] or 0)
    said = []
    acts = []
    for n, thing in enumerate(answer.get("things") or [], 1):
        if thing.get("away") or thing.get("over"):
            continue
        x, y, w, h = (float(v) for v in thing.get("at") or (0, 0, 0, 0))
        name = thing.get("label") or thing.get("id") or f"#{n}"
        kind = thing.get("kind", "")
        if wide and kind in ("text", "button", "field", "link", "switch") \
                and (x < -2 or x + w > wide + 2):
            said.append(f"{kind} {name[:60]!r} runs off the side of the "
                        "screen")
        if kind in ("button", "link", "switch", "field", "slider"):
            if kind == "button" and not thing.get("label"):
                said.append(f"a button ({name[:40]}) has no name, so "
                            "VoiceOver can't say what it does")
            acts.append((name, x, y, w, h))
    for i, (one, x, y, w, h) in enumerate(acts):
        for two, x2, y2, w2, h2 in acts[i + 1:]:
            across = min(x + w, x2 + w2) - max(x, x2)
            down = min(y + h, y2 + h2) - max(y, y2)
            small = min(w * h, w2 * h2)
            if across > 0 and down > 0 and small and one != two and \
                    0.3 < across * down / small < 0.98:
                said.append(f"{one[:40]!r} and {two[:40]!r} are on top of "
                            "each other")
    return list(dict.fromkeys(said))[:8]
