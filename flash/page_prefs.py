"""Settings the web page once kept in each browser, now kept by Flash.

The look (theme, palette, accent, fonts and layout), voice mode's look,
chess pieces, the model picker's layout, listening for the wake word in
the page and developer mode. Kept here, every page and /settings in the
terminal see and change the same ones. Each value is the text the page
keeps for it; the page still caches them in its browser.
"""

from __future__ import annotations

import json
import re
import threading
from collections.abc import Callable
from typing import Any

from . import workspace

FILE = "page-prefs.json"

THEMES = ("system", "light", "dark")
VOICE_LOOKS = ("orb", "companion")
CHESS_STYLES = ("carved", "metal", "classic")

# The look's parts and what each may be. A palette can come from an
# extension, so any short id is kept, and the page falls back to Flash's.
LOOK_CHOICES = {
    "font": ("sans", "rounded", "serif", "mono", "system"),
    "size": ("s", "m", "l", "xl"),
    "width": ("narrow", "default", "wide", "full"),
    "density": ("compact", "default", "roomy"),
    "corners": ("square", "default", "round"),
}
LOOK_DEFAULT = {"palette": "flash", "accent": "", "font": "sans",
                "size": "m", "width": "default", "density": "default",
                "corners": "default"}

_lock = threading.Lock()

# What the headphones' case can do by itself (index.html, caseDoes).
CASE_DOES = ("off", "voice", "stop", "music", "show")


class PrefError(ValueError):
    """A key the page doesn't keep, or a value it can't use."""


def _one_of(*allowed: str) -> Callable[[str], str]:
    def check(value: str) -> str:
        if value not in allowed:
            raise PrefError("Pick one of: " + ", ".join(
                a or '""' for a in allowed) + ".")
        return value
    return check


def _id(value: Any) -> str:
    text = str(value or "").strip()
    if len(text) > 64 or not all(c.isalnum() or c in "-_." for c in text):
        raise PrefError(f"{text!r} isn't a palette name.")
    return text


def _color(value: Any) -> str:
    text = str(value or "").strip().lower()
    if text and not (len(text) == 7 and text[0] == "#" and all(
            c in "0123456789abcdef" for c in text[1:])):
        raise PrefError("An accent is a color like #4f8ef7, or empty for "
                        "the palette's own.")
    return text


def _look(value: str) -> str:
    try:
        given = json.loads(value or "{}")
    except ValueError:
        raise PrefError("The look is a JSON object.") from None
    if not isinstance(given, dict):
        raise PrefError("The look is a JSON object.")
    kept: dict[str, Any] = {}
    for key, part in given.items():
        if key in ("palette", "beforeScene"):
            kept[key] = _id(part)
        elif key == "accent":
            kept[key] = _color(part)
        elif key == "syncScene":
            kept[key] = bool(part)
        elif key in LOOK_CHOICES:
            if part not in LOOK_CHOICES[key]:
                raise PrefError(f"{key} is one of: "
                                + ", ".join(LOOK_CHOICES[key]) + ".")
            kept[key] = part
    return json.dumps(kept, separators=(",", ":"))


def _models(value: str) -> str:
    try:
        given = json.loads(value or "[]")
    except ValueError:
        raise PrefError("Hidden models are a JSON list of names.") from None
    if not isinstance(given, list) or not all(
            isinstance(m, str) and m.strip() for m in given):
        raise PrefError("Hidden models are a JSON list of names.")
    return json.dumps(sorted({m.strip() for m in given})[:500],
                      separators=(",", ":"))


def _music_service(value: str) -> str:
    from .music import SERVICES

    if value and value not in SERVICES:
        raise PrefError(f"A music service is one of {', '.join(SERVICES)}.")
    return value


def _music_out(value: str) -> str:
    value = " ".join(value.split())
    if re.fullmatch(
            r"|computer|(?:device|bot)(:[\w.-]{1,40})?|airplay:[^\n]{1,80}",
            value):
        return value
    raise PrefError("Music plays on computer, device:<id> or "
                    "airplay:<speaker>.")


def _timer_jingle(value: str) -> str:
    from .jingles import check

    try:
        return check(value)
    except ValueError as error:
        raise PrefError(str(error)) from None


def _case_does(value: str) -> str:
    """Something Flash does by itself, or "ask:" and the words it is sent."""

    if value in CASE_DOES:
        return value
    said = " ".join(value[4:].split()) if value.startswith("ask:") else ""
    if not said or len(said) > 500:
        raise PrefError("The case can do: " + ", ".join(CASE_DOES)
                        + ", or ask:<up to 500 characters>.")
    return "ask:" + said


# Each key the page keeps, by its own name, and how a value is checked.
KEYS: dict[str, Callable[[str], str]] = {
    "theme": _one_of(*THEMES),
    "look": _look,
    "voice-look": _one_of(*VOICE_LOOKS),
    "voice-sounds": _one_of("on", "off"),
    # Headphones: voices stay in place as the head turns; long work told.
    "head-room": _one_of("on", "off"),
    "head-news": _one_of("on", "off"),
    # The headphones' case as a button: watched or not, how near it has to
    # be, and what opening it, putting them away and snapping it shut and
    # open again does.
    "case-on": _one_of("on", "off"),
    "case-near": _one_of("near", "room"),
    "case-open": _case_does,
    "case-away": _case_does,
    "case-snap": _case_does,
    "press-voice": _one_of("mute", "interrupt", "off"),
    "press-calls": _one_of("mute", "off"),
    "chess-style": _one_of(*CHESS_STYLES),
    "model-tree": _one_of("0", "1"),
    "tree-bare": _one_of("0", "1"),
    "hidden-models": _models,
    "wake": _one_of("on", ""),
    "developer": _one_of("1", ""),
    # The first run's steps: left unfinished on purpose, or not.
    "onboarding": _one_of("skipped", ""),
    "music-service": _music_service,
    "timer-jingle": _timer_jingle,
    "music-out": _music_out,
    # When a song ends: "" or "next" (the next song), "loop" or "stop".
    "music-after": _one_of("", "next", "loop", "stop"),
}


def _path():
    # On a Flash shared by a team, each person's look is their own.
    from . import people

    own = people.home()
    return (own if own is not None else workspace.store()) / FILE


def read() -> dict[str, str]:
    """Every key that has been set, with its value."""

    try:
        found = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(found, dict):
        return {}
    return {k: v for k, v in found.items()
            if k in KEYS and isinstance(v, str)}


def put(key: str, value: Any) -> dict[str, str]:
    """Set KEY to VALUE, checked; returns them all."""

    if key not in KEYS:
        raise PrefError(f"The page keeps no setting called {key!r}.")
    checked = KEYS[key](str(value if value is not None else ""))
    with _lock:
        prefs = read()
        prefs[key] = checked
        path = _path()
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_suffix(".tmp")
        temp.write_text(json.dumps(prefs, indent=1), encoding="utf-8")
        temp.replace(path)
    return prefs


def look() -> dict[str, Any]:
    """The look, with every part filled in."""

    try:
        given = json.loads(read().get("look") or "{}")
    except ValueError:
        given = {}
    return {**LOOK_DEFAULT, **(given if isinstance(given, dict) else {})}


def set_look(**change: Any) -> dict[str, str]:
    return put("look", json.dumps({**look(), **change}))
