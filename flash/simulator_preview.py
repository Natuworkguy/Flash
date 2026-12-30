"""Owner-paired phone access to an explicitly selected, booted simulator.

No host desktop, physical devices, arbitrary paths or network proxy. A
short-lived preview is bound to its authenticated phone and exact UDID.
XCUITest is started only after the phone chooses one installed app.
"""
from __future__ import annotations

import base64
import hashlib
import io
import math
import plistlib
import re
import secrets
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import computeruse, people, remoteagent, simhands, xcode

TTL = 45
MAX_PREVIEWS = 8
UDID = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
BUNDLE = re.compile(r"[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
_LOCK = threading.RLock()
_PREVIEWS: dict[str, Preview] = {}


@dataclass
class Preview:
    id: str
    session: Any
    phone: str
    where: dict
    revision: str = field(default_factory=remoteagent._revision)
    seen: float = field(default_factory=time.monotonic)
    stopped: bool = False
    control: str = "off"
    problem: str = ""
    bundle: str = ""
    hands: Any = None
    lock: Any = field(default_factory=threading.Lock)


def _permission() -> bool:
    return (sys.platform == "darwin" and
            remoteagent.setting() == "terminal" and computeruse.enabled())


def _phone(session, browser: str, extension: str) -> str:
    known = session.access.about(browser)
    if (not browser or extension or not known or people.device()
            or people.current() not in (None, people.OWNER)
            or known.get("person") or known.get("product") != "iOS"
            or not str(known.get("agent", "")).startswith("FlashDevice/")):
        raise ValueError("Simulator previews need the owner's paired iPhone "
                         "or iPad, not a shared device or member account.")
    return hashlib.sha256(browser.encode()).hexdigest()


def _targets() -> list[dict]:
    if sys.platform != "darwin":
        return []
    return [{"kind": "simulator", **s} for s in xcode.Xcode().sims()
            if s["state"] == "Booted" and s["runtime"].startswith("iOS")
            and UDID.fullmatch(s["udid"])]


def _target(udid: str) -> dict:
    found = next((s for s in _targets() if s["udid"] == udid), None)
    if found is None:
        raise ValueError("Choose a booted iPhone or iPad simulator "
                         "on the Mac.")
    return found


def _apps(where: dict) -> list[dict]:
    runner = xcode.Xcode()
    raw = runner._out(["xcrun", "simctl", "listapps", where["udid"]], 15)
    with tempfile.TemporaryDirectory(prefix="flash-sim-apps-") as temp:
        path = Path(temp) / "apps.plist"
        path.write_text(raw, encoding="utf-8")
        parsed = runner._out(["plutil", "-convert", "xml1", "-o", "-",
                              str(path)], 10)
    listing = plistlib.loads(parsed.encode())
    if not isinstance(listing, dict):
        raise ValueError("The simulator didn't return its app list.")
    return sorted([
        {"id": key, "name": str(app.get("CFBundleDisplayName")
                                or app.get("CFBundleName") or key)[:80]}
        for key, app in listing.items()
        if isinstance(key, str) and BUNDLE.fullmatch(key)
        and isinstance(app, dict) and app.get("ApplicationType") == "User"
    ], key=lambda app: app["name"].lower())[:200]


def _alive(p: Preview) -> bool:
    return (not p.stopped and _permission() and
            p.revision == remoteagent._revision() and
            time.monotonic() - p.seen < TTL)


def active(session) -> bool:
    with _LOCK:
        return any(p.session is session and _alive(p)
                   for p in _PREVIEWS.values())


def _cleanup(p: Preview) -> None:
    with p.lock:
        simhands.release(p.where["udid"], p.id)


def _stop(p: Preview) -> None:
    with _LOCK:
        if p.stopped:
            return
        p.stopped = True
        _PREVIEWS.pop(p.id, None)
    threading.Thread(target=_cleanup, args=(p,), daemon=True).start()


def _watch(p: Preview, browser: str) -> None:
    while _alive(p) and p.session.access.about(browser):
        time.sleep(2)
    _stop(p)


def _find(session, phone: str, ident: str) -> Preview:
    with _LOCK:
        p = _PREVIEWS.get(ident)
        if p is None or p.session is not session or p.phone != phone:
            raise ValueError("That simulator preview has ended.")
        if not _alive(p):
            _stop(p)
            raise ValueError("Simulator preview ended; check remote access.")
        p.seen = time.monotonic()
        return p


def _image(p: Preview) -> dict:
    from PIL import Image

    where = _target(p.where["udid"])
    with tempfile.TemporaryDirectory(prefix="flash-sim-preview-") as temp:
        path = str(Path(temp) / "screen.png")
        xcode.Xcode().screenshot(where, path)
        with Image.open(path) as original:
            original.thumbnail((900, 900))
            out = io.BytesIO()
            original.convert("RGB").save(out, "JPEG", quality=78)
            width, height = original.size
        if out.tell() > 1024 * 1024:
            raise ValueError("The simulator screenshot is too large.")
        if not _alive(p):
            raise ValueError("The simulator preview has ended.")
    return {"image": base64.b64encode(out.getvalue()).decode("ascii"),
            "width": width, "height": height, "control": p.control,
            "problem": p.problem}


def _begin_control(p: Preview) -> None:
    with p.lock:
        try:
            if not _alive(p):
                return
            runner = xcode.Xcode()
            simhands.reserve(p.where["udid"], p.id)
            p.hands = simhands.hands(p.where["udid"], runner.run,
                                     runner.version(), owner=p.id)
            if not _alive(p):
                return
            answer = p.hands.ask("open", 120, bundle=p.bundle, fresh=False)
            if answer.get("error") or answer.get("state") != "open":
                raise ValueError("The selected app couldn't be opened.")
            if _alive(p):
                p.control = "ready"
        except (ValueError, OSError, RuntimeError) as exc:
            p.control = "failed"
            p.problem = str(exc)[:300]
            simhands.release(p.where["udid"], p.id)


def _action(p: Preview, body: dict) -> dict:
    if p.control != "ready":
        raise ValueError("Choose an app and wait until control is ready.")
    with p.lock:
        if not _alive(p) or not simhands.owns(p.where["udid"], p.id) or \
                not p.hands.running():
            raise ValueError("Simulator control ended. Restart the preview.")
        _target(p.where["udid"])
        screen = p.hands.ask("look", 20)
        if screen.get("state") != "open":
            raise ValueError("The selected app is no longer in front.")
        width, height = screen["screen"]
        if not width > 0 or not height > 0:
            raise ValueError("The simulator screen isn't available.")
        kind = body.get("action")
        if kind in ("tap", "double_tap"):
            try:
                x, y = float(body["x"]), float(body["y"])
                aspect = float(body["aspect"])
            except (KeyError, TypeError, ValueError):
                raise ValueError("Tap within the live screen.") from None
            if (not all(map(math.isfinite, (x, y, aspect))) or
                    not 0 <= x < 1 or not 0 <= y < 1 or
                    abs(aspect - width / height) > 0.035):
                raise ValueError("The screen changed; wait for a new picture.")
            args = {"x": x * width, "y": y * height}
        elif kind == "swipe":
            way = body.get("way")
            if way not in ("up", "down", "left", "right"):
                raise ValueError("Choose a swipe direction.")
            args = {"way": way}
        elif kind == "type":
            text = body.get("text")
            if not isinstance(text, str) or not 0 < len(text) <= 500:
                raise ValueError("Type up to 500 characters at a time.")
            args = {"text": text}
        else:
            raise ValueError("Unknown simulator interaction.")
        if not _alive(p):
            raise ValueError("Simulator preview has ended.")
        answer = p.hands.ask(kind, 90, **args)
        if answer.get("error"):
            raise ValueError(str(answer["error"])[:300])
        return {"ok": True}


def command(session, name: str, body: dict, browser: str,
            extension: str = "") -> dict:
    phone = _phone(session, browser, extension)
    action = name.removeprefix("simulator-preview-")
    if action == "list":
        if sys.platform != "darwin":
            return {"available": False, "simulators": [],
                    "reason": "Simulator previews need a Mac with Xcode."}
        if not _permission():
            return {"available": False, "simulators": [],
                    "reason": "On the Mac enable Remote agent access "
                    "(Terminal) and Computer Use in Settings. "
                    "Then open a simulator on the Mac."}
        try:
            return {"available": True, "simulators": _targets()}
        except (OSError, ValueError, RuntimeError):
            return {"available": False, "simulators": [],
                    "reason": "Xcode simulators are unavailable on this Mac."}
    if not _permission():
        raise ValueError("Remote simulator access is off on the Mac.")
    if action == "start":
        where = _target(str(body.get("arg") or ""))
        with _LOCK:
            if len(_PREVIEWS) >= MAX_PREVIEWS:
                raise ValueError("Too many previews; stop one first.")
            p = Preview(secrets.token_urlsafe(24), session, phone, where)
            _PREVIEWS[p.id] = p
        threading.Thread(target=_watch, args=(p, browser), daemon=True).start()
        try:
            return {"id": p.id, **_image(p)}
        except Exception:
            _stop(p)
            raise
    p = _find(session, phone, str(body.get("arg") or ""))
    if action == "stop":
        _stop(p)
        return {"ok": True}
    if action == "frame":
        return _image(p)
    if action == "apps":
        return {"apps": _apps(_target(p.where["udid"]))}
    if action == "control":
        bundle = str(body.get("bundle") or "")
        if bundle not in {a["id"] for a in _apps(p.where)}:
            raise ValueError("Choose an installed app on this simulator.")
        with _LOCK:
            if p.control != "off":
                raise ValueError("Restart the preview to select another app.")
            p.bundle, p.control = bundle, "starting"
        threading.Thread(target=_begin_control, args=(p,),
                         daemon=True).start()
        return {"control": "starting"}
    if action == "action":
        return _action(p, body)
    raise ValueError("Unknown simulator preview request.")
