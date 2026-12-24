"""Headphones the Mac itself has controls for: the ones whose noise
cancellation, transparency and adaptive modes show under Sound in the menu
bar. And, for any Bluetooth headphones, the battery macOS knows of.

headphones.py speaks to headphones by a protocol of their own; these answer
to macOS, whoever made them, so none is known here by its name. What is
connected and its battery come from System Information. macOS has no public
way to read or change the listening mode, so that part asks for what the
Sound menu goes by: a property of the headphones as a sound output, then
the Bluetooth device's own setting. Neither is promised by Apple, so a
change counts only once it is read back, and where it can't be, Flash says
how to do it by hand.

As with headphones.py, it runs in a process of its own (python -m
flash.system_headphones), so a fault in it is only an answer that fails.
"""

from __future__ import annotations

import ctypes
import json
import subprocess  # nosec B404 -- this module, run again on its own
import sys
import threading
import time
from collections.abc import Callable
from typing import Any, Optional

from .headphones import HeadphoneError

# As macOS numbers them.
MODES = {2: "Noise Cancellation", 3: "Transparency", 4: "Adaptive", 1: "Off"}
BY_HAND = ("Press and hold them to switch, or pick it under Sound in the "
           "menu bar.")
KEEP = 20.0
TIMEOUT = 30
# How long a change may take to show.
SETTLE = 3.0

_lock = threading.Lock()
_kept: dict[str, Any] = {}


# What is connected -------------------------------------------------------


def _percent(value: Any) -> Optional[int]:
    digits = "".join(c for c in str(value or "") if c.isdigit())
    return int(digits) if digits and int(digits) <= 100 else None


def connected(report: Any) -> list[dict]:
    """The headphones in System Information's Bluetooth REPORT: each one's
    name, address and battery (left, right, case, or one for them all)."""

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
                found.append({"name": str(name), "battery": battery,
                              "address": str(about.get("device_address")
                                             or "")})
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


# The listening mode, as a sound output's own property ---------------------


def _code(four: str) -> int:
    return int.from_bytes(four.encode("ascii"), "big")


class _Address(ctypes.Structure):
    _fields_ = [("selector", ctypes.c_uint32), ("scope", ctypes.c_uint32),
                ("element", ctypes.c_uint32)]


class Outputs:
    """The Mac's Bluetooth sound outputs that have a listening mode."""

    MODE = _code("lstm")

    def __init__(self) -> None:
        folder = "/System/Library/Frameworks/"
        self.audio = ctypes.CDLL(folder + "CoreAudio.framework/CoreAudio")
        self.text = ctypes.CDLL(
            folder + "CoreFoundation.framework/CoreFoundation")
        self.text.CFStringGetCString.argtypes = [
            ctypes.c_void_p, ctypes.c_char_p, ctypes.c_long, ctypes.c_uint32]
        self.text.CFRelease.argtypes = [ctypes.c_void_p]

    def _get(self, thing: int, selector: int, into: Any,
             scope: str = "glob") -> bool:
        where = _Address(selector, _code(scope), 0)
        size = ctypes.c_uint32(ctypes.sizeof(into))
        return self.audio.AudioObjectGetPropertyData(
            ctypes.c_uint32(thing), ctypes.byref(where), ctypes.c_uint32(0),
            None, ctypes.byref(size), ctypes.byref(into)) == 0

    def _name(self, device: int) -> str:
        said = ctypes.c_void_p()
        if not self._get(device, _code("lnam"), said) or not said.value:
            return ""
        text = ctypes.create_string_buffer(512)
        fine = self.text.CFStringGetCString(said, text, 512, 0x08000100)
        self.text.CFRelease(said)
        return text.value.decode("utf-8", "replace") if fine else ""

    def every(self) -> list[dict]:
        """Each one's id, name, scope of the property and mode now."""

        many = (ctypes.c_uint32 * 128)()
        if not self._get(1, _code("dev#"), many):
            return []
        found = []
        for device in filter(None, many):
            way = ctypes.c_uint32()
            if not self._get(device, _code("tran"), way) or way.value not in (
                    _code("blue"), _code("blea")):
                continue
            for scope in ("glob", "outp"):
                mode = self.mode(device, scope)
                if mode is not None:
                    found.append({"id": device, "name": self._name(device),
                                  "scope": scope, "mode": mode})
                    break
        return found

    def mode(self, device: int, scope: str) -> Optional[int]:
        now = ctypes.c_uint32()
        fine = self._get(device, self.MODE, now, scope)
        return now.value if fine and now.value in MODES else None

    def set(self, device: int, scope: str, mode: int) -> bool:
        where = _Address(self.MODE, _code(scope), 0)
        to = ctypes.c_uint32(mode)
        return self.audio.AudioObjectSetPropertyData(
            ctypes.c_uint32(device), ctypes.byref(where), ctypes.c_uint32(0),
            None, ctypes.c_uint32(4), ctypes.byref(to)) == 0


# The listening mode, as the Bluetooth device's own setting ----------------


class Peer:
    """The same, asked of the Bluetooth device with ADDRESS."""

    def __init__(self, address: str) -> None:
        from .headphones import _bluetooth_allowed

        self.device = None
        if not address or not _bluetooth_allowed():
            return
        from IOBluetooth import IOBluetoothDevice

        device = IOBluetoothDevice.deviceWithAddressString_(address)
        if device is None:
            return
        # Newer systems keep it on the device's peer, older on the device.
        for thing in (lambda: device.valueForKey_("classicPeer"),
                      lambda: device):
            try:
                there = thing()
                if there is not None and int(
                        there.valueForKey_("listeningMode")) in MODES:
                    self.device = there
                    return
            except Exception:  # noqa: BLE001 -- not on this system
                continue

    def mode(self) -> Optional[int]:
        if self.device is None:
            return None
        now = int(self.device.valueForKey_("listeningMode"))
        return now if now in MODES else None

    def set(self, mode: int) -> None:
        self.device.setValue_forKey_(mode, "listeningMode")


def _settled(read: Callable[[], Optional[int]], mode: int,
             wait: float = SETTLE) -> bool:
    until = time.monotonic() + wait
    while True:
        if read() == mode:
            return True
        if time.monotonic() >= until:
            return False
        time.sleep(0.15)


def _same(a: str, b: str) -> bool:
    return a.strip().casefold() == b.strip().casefold()


def look(mode: Optional[int] = None, *, report: Callable = _report,
         outputs: Callable = Outputs, peer: Callable = Peer) -> dict:
    """What is connected, its listening mode changed to MODE first when one
    is given: {} for nothing."""

    pairs = report()
    if not pairs:
        return {}
    try:
        there = outputs().every()
    except (OSError, AttributeError):
        there = []
    # The pair with a mode to change, over one that has none.
    pairs.sort(key=lambda p: not any(_same(p["name"], o["name"])
                                     for o in there))
    pair = pairs[0]
    output = next((o for o in there if _same(o["name"], pair["name"])), None)
    device = None
    now = output["mode"] if output else None
    if output is None or mode not in (None, now):
        try:
            device = peer(pair["address"])
            now = now or device.mode()
        except Exception:  # noqa: BLE001 -- its setting isn't there to read
            device = None
    if mode is not None and mode != now:
        if now is None:
            raise HeadphoneError(
                f"macOS has no listening mode for {pair['name']}.")
        ways = []
        if output:
            board = outputs()
            ways.append((lambda: board.set(output["id"], output["scope"],
                                           mode),
                         lambda: board.mode(output["id"], output["scope"])))
        if device is not None and device.mode() is not None:
            ways.append((lambda: device.set(mode), device.mode))
        for change, read in ways:
            try:
                change()
                if _settled(read, mode):
                    now = mode
                    break
            except Exception:  # noqa: BLE001 -- the other way, then
                continue
        else:
            raise HeadphoneError(f"{pair['name']} didn't switch. {BY_HAND}")
    return {"name": pair["name"], "battery": pair["battery"], "current": now}


# Asked by Flash -----------------------------------------------------------


def _ask(mode: Optional[int]) -> dict:
    from .headphones import _helper_env

    try:
        done = subprocess.run(  # nosec B603 -- this module, with a number
            [sys.executable, "-m", "flash.system_headphones",
             json.dumps(mode)],
            capture_output=True, text=True, env=_helper_env(),
            timeout=TIMEOUT, stdin=subprocess.DEVNULL, check=False)
        said = json.loads(done.stdout.strip().splitlines()[-1])
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        said = {}
    if not isinstance(said, dict):
        return {}
    if said.get("error"):
        raise HeadphoneError(str(said["error"]))
    return said


def status(mode: Optional[int] = None, again: bool = False) -> dict:
    """The connected pair in the shape headphones.status has, with its
    battery, or {"connected": False}."""

    if sys.platform != "darwin":
        return {"connected": False, "available": False}
    if mode is not None and mode not in MODES:
        raise HeadphoneError("That headphone mode isn't available.")
    with _lock:
        fresh = _kept and time.monotonic() - _kept["at"] < KEEP
        if mode is None and fresh and not again:
            return dict(_kept["said"])
        _kept.clear()
        found = _ask(mode)
        said: dict[str, Any] = {"connected": bool(found), "available": True}
        if found:
            current = found.get("current")
            said.update(
                name=found.get("name") or "Headphones", current=current,
                system=True, battery=found.get("battery") or {},
                modes=[{"id": key, "name": name}
                       for key, name in MODES.items()] if current else [])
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


def main(argv: Optional[list[str]] = None) -> None:
    args = sys.argv[1:] if argv is None else argv
    try:
        print(json.dumps(look(json.loads(args[0]) if args else None)))
    except HeadphoneError as exc:
        print(json.dumps({"error": str(exc)}))


if __name__ == "__main__":
    main()
