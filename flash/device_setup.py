"""Setting up a device plugged into this computer: its Wi-Fi and a sign-in.

The Devices page (or the device's own panel) asks for it with the Wi-Fi's
name and password. Flash makes a pairing code for the device's extension
and keeps all of it here under a key; the extension hears only the key
(signal "usb-setup"), takes the rest once (take, with Flash's own token,
never a device's or a page's), writes it to the device over its cable,
and says how it went (report), which the page reads (status).

The password is kept in memory only, and only until it is taken: never
written to disk, logged, or put in an event. With "from this computer",
Flash reads the saved password itself when asked (the system asks first),
so it never passes through a page at all.
"""

from __future__ import annotations

import secrets
import threading
import time
from typing import Optional

LASTS = 10 * 60
_lock = threading.Lock()
_setups: dict[str, dict] = {}


def _prune(now: float) -> None:
    for key, rec in list(_setups.items()):
        if now - rec["at"] > LASTS:
            _setups.pop(key, None)


def check(wifi: str, password: str, server: str) -> None:
    """Raises ValueError, with what to do, unless a setup can be made."""

    wifi = str(wifi or "").strip()
    if not wifi:
        raise ValueError("Type the Wi-Fi's name.")
    if len(wifi) > 32:
        raise ValueError("A Wi-Fi's name is up to 32 characters.")
    if len(str(password or "")) > 64:
        raise ValueError("A Wi-Fi password is up to 64 characters.")
    if not server:
        raise ValueError(
            "Flash isn't on your network yet. Turn on Settings, General, "
            "Network, then try again.")


def offer(extension: str, wifi: str, password: str, server: str,
          code: str, pending: bool = False) -> dict:
    """A setup for EXTENSION's device: join WIFI (PASSWORD; "" keeps the
    one it has for that Wi-Fi) and pair with Flash at SERVER using CODE.
    PENDING: the password comes later (fill), read from this computer."""

    check(wifi, password, server)
    wifi = str(wifi or "").strip()
    key = secrets.token_hex(16)
    now = time.time()
    with _lock:
        _prune(now)
        _setups[key] = {"extension": str(extension or ""), "wifi": wifi,
                        "password": str(password or ""), "server": server,
                        "code": str(code or ""), "taken": False,
                        "ready": not pending,
                        "state": "waiting", "line": "", "at": now}
    return {"key": key}


def take(key: str) -> Optional[dict]:
    """The setup for KEY, once: its Wi-Fi, password, Flash's address and
    the code. None when there is none, or it was taken already."""

    with _lock:
        _prune(time.time())
        rec = _setups.get(str(key or ""))
        if rec is None or rec["taken"] or not rec["ready"]:
            return None
        rec["taken"] = True
        given = {"wifi": rec["wifi"], "password": rec["password"],
                 "server": rec["server"], "code": rec["code"]}
        rec["password"] = ""
        rec["code"] = ""
        rec["state"] = "working"
        return given


def fill(key: str, password: str) -> bool:
    """The password read from this computer for KEY: ready to be taken."""

    with _lock:
        rec = _setups.get(str(key or ""))
        if rec is None or rec["taken"]:
            return False
        rec["password"] = str(password or "")
        rec["ready"] = True
        return True


def report(key: str, state: str, line: str = "") -> None:
    """How it is going: "working", "done" or "failed", with a line."""

    if state not in ("working", "done", "failed"):
        raise ValueError("A setup is working, done or failed.")
    with _lock:
        rec = _setups.get(str(key or ""))
        if rec is not None:
            rec["state"] = state
            rec["line"] = str(line or "")[:300]
            rec["at"] = time.time()
            if state != "working":
                # Over: nothing secret stays, only how it went.
                rec["password"] = rec["code"] = ""
                rec["taken"] = True


def status(key: str) -> dict:
    """{known, state, line} for the page."""

    with _lock:
        _prune(time.time())
        rec = _setups.get(str(key or ""))
        if rec is None:
            return {"known": False, "state": "", "line": ""}
        return {"known": True, "state": rec["state"], "line": rec["line"]}
