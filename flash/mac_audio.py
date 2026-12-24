"""This Mac's sound devices, through macOS's own Core Audio: which there
are, which one plays and which one listens, and how loud each is.

Called with ctypes, so nothing is compiled and nothing is asked of the
user: choosing where sound goes needs no permission.
"""

from __future__ import annotations

import contextlib
import ctypes
import struct
import sys
from functools import lru_cache
from typing import Any, Optional

SYSTEM = 1  # the sound system itself, as Core Audio numbers it
BLUETOOTH = ("blue", "blea")
KINDS = {"output": "dOut", "input": "dIn "}


class AudioError(ValueError):
    pass


def code(four: str) -> int:
    """Core Audio's names are four letters in one number."""

    return int.from_bytes(four.encode("ascii"), "big")


def letters(number: int) -> str:
    return number.to_bytes(4, "big").decode("ascii", "replace")


class _Where(ctypes.Structure):  # pylint: disable=too-few-public-methods
    _fields_ = [("selector", ctypes.c_uint32), ("scope", ctypes.c_uint32),
                ("element", ctypes.c_uint32)]


@lru_cache(maxsize=1)
def _libraries() -> tuple[Any, Any]:
    if sys.platform != "darwin":
        raise AudioError("Only a Mac has these sound settings.")
    base = "/System/Library/Frameworks/{0}.framework/{0}"
    return (ctypes.CDLL(base.format("CoreAudio")),
            ctypes.CDLL(base.format("CoreFoundation")))


def _get(thing: int, selector: str, scope: str = "glob",
         element: int = 0) -> Optional[bytes]:
    """The property's bytes, or None where THING has no such property."""

    audio, _core = _libraries()
    where = _Where(code(selector), code(scope), element)
    size = ctypes.c_uint32(0)
    if audio.AudioObjectGetPropertyDataSize(
            ctypes.c_uint32(thing), ctypes.byref(where), 0, None,
            ctypes.byref(size)) or not size.value:
        return None
    room = ctypes.create_string_buffer(size.value)
    if audio.AudioObjectGetPropertyData(
            ctypes.c_uint32(thing), ctypes.byref(where), 0, None,
            ctypes.byref(size), room):
        return None
    return room.raw[:size.value]


def _set(thing: int, selector: str, data: bytes, scope: str = "glob",
         element: int = 0) -> bool:
    audio, _core = _libraries()
    where = _Where(code(selector), code(scope), element)
    return not audio.AudioObjectSetPropertyData(
        ctypes.c_uint32(thing), ctypes.byref(where), 0, None,
        ctypes.c_uint32(len(data)), data)


def _words(thing: int, selector: str) -> str:
    """A property that is text, which macOS hands over to let go of."""

    raw = _get(thing, selector)
    if not raw or len(raw) < 8:
        return ""
    _audio, core = _libraries()
    text = ctypes.c_void_p(struct.unpack("=Q", raw[:8])[0])
    if not text.value:
        return ""
    room = ctypes.create_string_buffer(512)
    core.CFStringGetCString.restype = ctypes.c_bool
    try:
        done = core.CFStringGetCString(text, room, ctypes.c_long(512),
                                       ctypes.c_uint32(0x08000100))
    finally:
        core.CFRelease(text)
    return room.value.decode("utf-8", "replace") if done else ""


def _number(raw: Optional[bytes]) -> int:
    return struct.unpack("=I", raw[:4])[0] if raw and len(raw) >= 4 else 0


def _channels(thing: int, scope: str) -> int:
    raw = _get(thing, "slay", scope)
    if not raw or len(raw) < 8:
        return 0
    # A count, then for each stream its channels, its size and where it is.
    count = min(_number(raw), (len(raw) - 8) // 16)
    return sum(struct.unpack_from("=I", raw, 8 + 16 * i)[0]
               for i in range(count))


def devices() -> list[dict]:
    """Every sound device: {"id", "uid", "name", "way", "output",
    "input"}, the last two saying which it can be."""

    raw = _get(SYSTEM, "dev#") or b""
    found = []
    for (ident,) in struct.iter_unpack("=I", raw[:len(raw) // 4 * 4]):
        found.append({
            "id": ident, "uid": _words(ident, "uid "),
            "name": _words(ident, "lnam") or "Sound device",
            "way": letters(_number(_get(ident, "tran"))),
            "output": _channels(ident, "outp") > 0,
            "input": _channels(ident, "inpt") > 0})
    return found


def chosen(kind: str) -> int:
    """The device that plays ("output") or listens ("input") now."""

    return _number(_get(SYSTEM, KINDS[kind]))


def choose(kind: str, ident: int) -> None:
    if not _set(SYSTEM, KINDS[kind], struct.pack("=I", ident)):
        raise AudioError("macOS didn't switch to it.")


def plain(address: str) -> str:
    """A Bluetooth address with nothing between its numbers."""

    return "".join(c for c in address.upper() if c in "0123456789ABCDEF")


def at_address(address: str, kind: str = "output") -> Optional[dict]:
    """The sound device of the headphones with this Bluetooth ADDRESS."""

    wanted = plain(address)
    if len(wanted) != 12:
        return None
    return next((d for d in devices() if d[kind] and d["way"] in BLUETOOTH
                 and plain(d["uid"][:17]) == wanted), None)


# How loud a device is: its one volume, or each side's where it has two.
_LOUD = (("vmvc", 0), ("volm", 0), ("volm", 1), ("volm", 2))


def volume(ident: int) -> Optional[int]:
    for selector, element in _LOUD[:3]:
        raw = _get(ident, selector, "outp", element)
        if raw and len(raw) >= 4:
            return round(struct.unpack("=f", raw[:4])[0] * 100)
    return None


def set_volume(ident: int, level: int) -> None:
    loud = struct.pack("=f", max(0, min(100, level)) / 100)
    for selector, element in _LOUD[:2]:
        if _set(ident, selector, loud, "outp", element):
            return
    if not any([_set(ident, s, loud, "outp", e) for s, e in _LOUD[2:]]):
        raise AudioError("macOS didn't change its volume.")


def built_in(kind: str) -> Optional[dict]:
    return next((d for d in devices() if d[kind] and d["way"] == "bltn"),
                None)


def look() -> dict:
    """{"devices", "output", "input"}, or {} where it can't be read."""

    with contextlib.suppress(AudioError, OSError, AttributeError):
        return {"devices": devices(), "output": chosen("output"),
                "input": chosen("input")}
    return {}
