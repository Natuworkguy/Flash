"""Any Bluetooth headphones on this Mac: their name, and the battery macOS
knows of (left, right and case where they tell).

headphones.py speaks to headphones by a protocol of their own; these are
known only through what macOS says of them in System Information, whoever
made them. Their noise control is the Sound menu's own switch (mac_noise.py),
there for as long as macOS lets Flash reach it.
"""

from __future__ import annotations

import json
import subprocess  # nosec B404 -- macOS's own tool, below
import sys
import threading
import time
from typing import Any, Optional

from . import headphone_models as models
from . import mac_noise
from .headphones import HeadphoneError

BY_HAND = ("These headphones have no noise control Flash can switch.")
KEEP = 20.0

_lock = threading.Lock()
_kept: dict[str, Any] = {}


# What is connected -------------------------------------------------------


def _percent(value: Any) -> Optional[int]:
    digits = "".join(c for c in str(value or "") if c.isdigit())
    return int(digits) if digits and int(digits) <= 100 else None


def _code(value: Any) -> int:
    try:
        return int(str(value or "0"), 16)
    except ValueError:
        return 0


def connected(report: Any, where: str = "device_connected") -> list[dict]:
    """The headphones in System Information's Bluetooth REPORT: each one's
    name, address, numbers and battery (left, right, case, or one for them
    all). WHERE "device_not_connected" for the paired ones that are off."""

    found = []
    for place in report if isinstance(report, list) else []:
        for entry in place.get(where) or []:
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
                found.append({
                    "name": str(name), "battery": battery,
                    "address": str(about.get("device_address") or ""),
                    "vendor": _code(about.get("device_vendorID")),
                    "product": _code(about.get("device_productID"))})
    return found


def _report() -> Any:
    try:
        done = subprocess.run(  # nosec B603 -- macOS's own tool
            ["/usr/sbin/system_profiler", "SPBluetoothDataType", "-json"],
            capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=20,
            stdin=subprocess.DEVNULL, check=False)
        return json.loads(done.stdout)["SPBluetoothDataType"]
    except (OSError, subprocess.SubprocessError, ValueError, KeyError):
        return []


def _look(again: bool = False) -> dict:
    """{"on": the connected ones, "off": the paired ones that aren't}."""

    if sys.platform != "darwin":
        return {"on": [], "off": []}
    with _lock:
        if again or not _kept or time.monotonic() - _kept["at"] >= KEEP:
            report = _report()
            _kept.update(at=time.monotonic(), said={
                "on": connected(report),
                "off": connected(report, "device_not_connected")})
        return dict(_kept["said"])


def forget() -> None:
    with _lock:
        _kept.clear()


def on(again: bool = False) -> list[dict]:
    """Every connected pair, whoever made it."""

    return _look(again)["on"]


def off() -> list[dict]:
    """Paired with this Mac, and not connected."""

    return _look()["off"]


def status(mode: Optional[int] = None, again: bool = False) -> dict:
    """The connected pair in the shape headphones.status has, with its
    battery, or {"connected": False}. MODE switches its noise control."""

    if sys.platform != "darwin":
        return {"connected": False, "available": False}
    found = on(again)
    if not found:
        return {"connected": False, "available": True}
    one = found[0]
    if mode is not None:
        if mode not in [m["id"] for m in modes(one)[0]]:
            raise HeadphoneError(why_not(one))
        mac_noise.switch(one["address"], one["name"], mode)
    able, current = modes(one)
    said: dict[str, Any] = {
        "connected": True, "available": True, "system": True,
        "name": one["name"] or "Headphones", "current": current,
        "battery": one["battery"], "address": one["address"], "modes": able}
    if not able and models.noise_modes(one["vendor"], one["product"]):
        said["why"] = mac_noise.CLOSED
    return said


def modes(one: dict) -> tuple[list[dict], Optional[int]]:
    """The noise control modes of a connected pair Flash can switch now, and
    the one it is on: ([], None) without any."""

    listed = models.noise_modes(one["vendor"], one["product"])
    if one["vendor"] != models.APPLE:
        return [], None
    now = mac_noise.read(one["address"], one["name"])
    if now is None or not (listed or now["modes"]):
        return [], None
    # What macOS says they have, over what the list has of the model.
    return ([{"id": k, "name": v} for k, v in models.NOISE.items()
             if k in now["modes"]] or listed), now["mode"]


def why_not(one: dict) -> str:
    return (mac_noise.CLOSED
            if models.noise_modes(one["vendor"], one["product"]) else BY_HAND)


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
