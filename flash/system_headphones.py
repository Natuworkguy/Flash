"""Any Bluetooth headphones on this Mac: their name, and the battery macOS
knows of (left, right and case where they tell).

headphones.py speaks to headphones by a protocol of their own; these are
known only through what macOS says of them in System Information, whoever
made them. macOS gives apps no way to read or switch their noise control,
so Flash says how to do that by hand.
"""

from __future__ import annotations

import json
import subprocess  # nosec B404 -- macOS's own tool, below
import sys
import threading
import time
from typing import Any, Optional

from .headphones import HeadphoneError

BY_HAND = ("macOS lets no app switch these headphones' noise control. Press "
           "and hold them to switch, or pick it under Sound in the menu "
           "bar.")
KEEP = 20.0

_lock = threading.Lock()
_kept: dict[str, Any] = {}


# What is connected -------------------------------------------------------


def _percent(value: Any) -> Optional[int]:
    digits = "".join(c for c in str(value or "") if c.isdigit())
    return int(digits) if digits and int(digits) <= 100 else None


def connected(report: Any) -> list[dict]:
    """The headphones in System Information's Bluetooth REPORT: each one's
    name and battery (left, right, case, or one for them all)."""

    found = []
    for place in report if isinstance(report, list) else []:
        for entry in place.get("device_connected") or []:
            for name, about in (entry.items()
                                if isinstance(entry, dict) else []):
                if not isinstance(about, dict):
                    continue
                kind = str(about.get("device_minorType") or "").lower()
                if not any(k in kind for k in ("headphone", "headset")):
                    continue
                battery = {part: level for part, level in (
                    (part, _percent(about.get(f"device_batteryLevel{key}")))
                    for part, key in (("left", "Left"), ("right", "Right"),
                                      ("case", "Case"), ("all", "Main")))
                    if level is not None}
                found.append({"name": str(name), "battery": battery})
    return found


def _report() -> list[dict]:
    try:
        done = subprocess.run(  # nosec B603 -- macOS's own tool
            ["/usr/sbin/system_profiler", "SPBluetoothDataType", "-json"],
            capture_output=True, text=True, timeout=20,
            stdin=subprocess.DEVNULL, check=False)
        return connected(json.loads(done.stdout)["SPBluetoothDataType"])
    except (OSError, subprocess.SubprocessError, ValueError, KeyError):
        return []


def status(mode: Optional[int] = None, again: bool = False) -> dict:
    """The connected pair in the shape headphones.status has, with its
    battery, or {"connected": False}."""

    if sys.platform != "darwin":
        return {"connected": False, "available": False}
    if mode is not None:
        raise HeadphoneError(BY_HAND)
    with _lock:
        fresh = _kept and time.monotonic() - _kept["at"] < KEEP
        if fresh and not again:
            return dict(_kept["said"])
        found = _report()
        said: dict[str, Any] = {"connected": bool(found), "available": True}
        if found:
            said.update(name=found[0]["name"] or "Headphones", current=None,
                        system=True, battery=found[0]["battery"], modes=[])
        _kept.update(at=time.monotonic(), said=dict(said))
        return said


def details(found: dict) -> dict:
    """What Settings shows below the mode (headphones.control's details)."""

    battery = found.get("battery") or {}
    names = {"all": "Battery", "left": "Left", "right": "Right",
             "case": "Case"}
    return {"battery": {names[k]: v for k, v in battery.items()}}


# Whichever is on: the ones with a protocol of their own, else these --------

# Whose headphones were last seen on: "own" (headphones.py) or "system".
_whose = "own"


def any_status(mode: Optional[int] = None, again: bool = False) -> dict:
    from . import headphones

    global _whose  # pylint: disable=global-statement
    failed: Optional[HeadphoneError] = None
    try:
        own = headphones.status(again=again)
    except HeadphoneError as exc:
        own, failed = {}, exc
    if own.get("connected"):
        _whose = "own"
        return own if mode is None else headphones.status(mode)
    found = status(mode, again)
    if found.get("connected"):
        _whose = "system"
        return found
    _whose = "own"
    if failed:
        raise failed
    return own or found


def any_control(action: Any, value: Any = None, again: bool = False) -> dict:
    from . import headphones

    if action == "details" and _whose == "system":
        found = status(again=again)
        if found.get("connected"):
            return details(found)
    return headphones.control(action, value, again=again)


def any_live() -> dict:
    """The newest there is to show while Settings is open."""

    from . import headphones

    global _whose  # pylint: disable=global-statement
    gone = {"state": "disconnected"}
    if _whose != "system":
        gone = headphones.live()
        if gone.get("state") not in ("disconnected", "error"):
            return gone
    found = status()
    _whose = "system" if found.get("connected") else "own"
    if _whose == "own":
        return gone
    return {"state": "live", "basic": found, "details": details(found)}
