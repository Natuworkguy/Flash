"""Noise control on headphones macOS controls itself, on this Mac: the switch
the Sound menu in the menu bar has, read and set.

macOS has no public way for an app to do this, and its Shortcuts app refuses
the action on a Mac. So this asks for what the Sound menu goes by: two
properties of the headphones as a sound device (the mode, and the ones they
have), or, where macOS doesn't show those, the Bluetooth device's own setting
(bluetooth_link.py). Neither is promised by Apple, and an update of macOS may
end it: then there is no mode to read, nothing is offered, and Flash says so.

A change counts once it is read back, and still so a moment later, since the
sound system answers with what it was asked before the headphones agree.
"""

from __future__ import annotations

import struct
import threading
import time
from collections.abc import Callable
from typing import Any, Optional

from . import bluetooth_link, mac_audio
from .headphone_models import NOISE
from .headphones import HeadphoneError

MODE, HAS = "lstm", "lsms"
# The ones they have, a bit for each; every pair can be Off where its own
# settings allow it, which nothing here can tell.
BITS = {1: 2, 2: 3, 4: 4}
OFF = 1
SETTLE = 4.0
HOLD = 1.2
# How long the Bluetooth side's answer is kept: it is a process each time.
KEEP = 20.0

BY_HAND = ("Press and hold them to switch, or pick it under Sound in the "
           "menu bar.")
CLOSED = ("macOS isn't letting Flash reach their noise control, maybe since "
          "an update. " + BY_HAND)
NO_OFF = ("They didn't turn noise control off. Many only allow that with Off "
          "Listening Mode on, in System Settings under the headphones' name.")

_lock = threading.Lock()
_kept: dict[str, tuple[float, Optional[int]]] = {}


def _number(ident: int, selector: str) -> Optional[int]:
    raw = mac_audio._get(ident, selector)  # pylint: disable=W0212
    return struct.unpack("=I", raw[:4])[0] if raw and len(raw) == 4 else None


def _there(address: str, name: str) -> Optional[dict]:
    """The headphones as a sound device with a mode: {"id", "mode",
    "modes"}. One pair can be several devices, and not all have it."""

    wanted = mac_audio.plain(address)
    try:
        every = mac_audio.devices()
    except (mac_audio.AudioError, OSError, AttributeError):
        return None
    for one in every:
        if one["way"] not in mac_audio.BLUETOOTH:
            continue
        theirs = mac_audio.plain(one["uid"][:17])
        same = (theirs == wanted if len(theirs) == 12 and wanted else
                one["name"].strip().casefold() == name.strip().casefold())
        mode = _number(one["id"], MODE) if same else None
        if mode is None:
            continue
        has = _number(one["id"], HAS)
        modes = [m for bit, m in BITS.items() if has and has & bit]
        return {"id": one["id"], "mode": mode if mode in NOISE else None,
                "modes": [*modes, OFF] if modes else []}
    return None


def _peer(address: str, again: bool = False) -> Optional[int]:
    with _lock:
        kept = _kept.get(address)
        if kept and not again and time.monotonic() - kept[0] < KEEP:
            return kept[1]
        mode = bluetooth_link.noise(address)
        _kept[address] = (time.monotonic(), mode)
        return mode


def read(address: str, name: str) -> Optional[dict]:
    """{"mode": the one they are on, None when macOS doesn't know yet,
    "modes": the ones they have, [] when it doesn't say}; None when their
    noise control can't be reached."""

    there = _there(address, name)
    if there:
        return {"mode": there["mode"], "modes": there["modes"]}
    mode = _peer(address)
    return {"mode": mode, "modes": []} if mode else None


def _settled(now: Callable[[], Optional[int]], mode: int) -> bool:
    until = time.monotonic() + SETTLE
    while now() != mode:
        if time.monotonic() >= until:
            return False
        time.sleep(0.15)
    time.sleep(HOLD)
    return now() == mode


def switch(address: str, name: str, mode: int) -> str:
    """Set MODE; what was done, in words, once the headphones are on it."""

    if mode not in NOISE:
        raise HeadphoneError("There is no such noise control mode.")
    done = f"Noise control is on {NOISE[mode]} now."
    there = _there(address, name)
    if there and there["mode"] == mode:
        return done
    if there and there["modes"] and mode not in there["modes"]:
        raise HeadphoneError(f"{name} have no {NOISE[mode]} mode.")
    reached = False

    def now() -> Optional[Any]:
        found = _there(address, name)
        return found["mode"] if found else None

    if there and mac_audio._set(  # pylint: disable=W0212
            there["id"], MODE, struct.pack("=I", mode)):
        reached = True
        if _settled(now, mode):
            return done
    if not there and _peer(address, again=True):
        reached = True
        bluetooth_link.noise(address, mode)
        if _settled(lambda: _peer(address, again=True), mode):
            return done
    if not reached:
        raise HeadphoneError(CLOSED)
    if mode == OFF:
        raise HeadphoneError(NO_OFF)
    raise HeadphoneError(f"{name} didn't switch to {NOISE[mode]}. {BY_HAND}")
