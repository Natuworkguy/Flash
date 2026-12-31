"""The user's own shortcuts, run by Flash on a Mac.

Whatever Apple's Shortcuts can do, Flash can ask for by the shortcut's
name: a scene in the Home app, a Focus, a note, any app that gives
Shortcuts an action. It goes through macOS's own `shortcuts` command, so
Flash needs no way into those apps itself, and what the user builds for
Siri works here too.

A shortcut can do anything its maker built it to. So the user says yes to
each one before Flash first runs it, and that yes is kept: the next time
it just runs. A run that hands the shortcut words of Flash's own is asked
about every time, words and all.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import subprocess  # nosec B404 -- macOS's own shortcuts command, below
import tempfile
from pathlib import Path
from typing import Any, Optional

from . import paths, sysclock

SETTING = "FLASH_SHORTCUTS"
FILE = "shortcuts.json"
RUN_SECONDS = 120
MOST_OUT = 8000


class ShortcutsError(Exception):
    """Something Shortcuts would not do, in words."""


def usable() -> bool:
    return sysclock.system() == "mac" and bool(shutil.which("shortcuts"))


def enabled() -> bool:
    """On unless turned off (Settings, General, Siri and Apple's apps)."""

    return (os.environ.get(SETTING) or "").strip().lower() not in (
        "0", "off", "false", "no")


def _own() -> set[str]:
    """Flash's own ones, which it runs itself and never by hand."""

    from . import noise_shortcut

    return {sysclock.shortcut_name(), noise_shortcut.NAME}


def names() -> list[str]:
    """The user's shortcuts, by name."""

    if not usable():
        return []
    own = _own()
    return [n for n in sysclock.mac_shortcuts() if n and n not in own]


def find(name: str) -> str:
    """The shortcut NAME means: as it is written, whatever its case, or the
    only one whose name holds the words."""

    said = " ".join(str(name or "").split())
    if not said:
        raise ShortcutsError("Give the shortcut's name.")
    have = names()
    if said in have:
        return said
    low = said.casefold()
    same = [n for n in have if n.casefold() == low]
    if not same:
        same = [n for n in have if low in n.casefold()]
    if len(same) == 1:
        return same[0]
    if same:
        raise ShortcutsError(
            f"{len(same)} shortcuts match {said!r}: {', '.join(same[:10])}. "
            "Say which.")
    raise ShortcutsError(f"There is no shortcut called {said!r}.")


# What the user has said yes to ---------------------------------------------


def _file() -> Path:
    return paths.FLASH_DIR / FILE


def allowed() -> list[str]:
    """The shortcuts Flash may run without asking."""

    try:
        kept: Any = json.loads(_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    found = kept.get("allowed") if isinstance(kept, dict) else None
    return [str(n) for n in found] if isinstance(found, list) else []


def allow(name: str, on: bool = True) -> list[str]:
    kept = [n for n in allowed() if n != name] + ([name] if on else [])
    _file().parent.mkdir(parents=True, exist_ok=True)
    tmp = _file().with_suffix(".tmp")
    tmp.write_text(json.dumps({"allowed": kept}, indent=1), encoding="utf-8")
    tmp.replace(_file())
    return kept


def question(name: str, given: str = "") -> str:
    """What the user is asked before NAME runs, or "" when they have said
    yes to it already and it is handed nothing."""

    if given:
        return f"Run your shortcut “{name}” with: {given}"
    if name in allowed():
        return ""
    return (f"Run your shortcut “{name}”? Flash can run it without asking "
            "from then on (Settings, General, Siri and Apple's apps).")


# Running one ----------------------------------------------------------------


def run(name: str, given: str = "") -> str:
    """Run NAME, handed the words GIVEN; what it gives back, as text."""

    if not usable():
        raise ShortcutsError("Shortcuts are only on a Mac (macOS 12 and "
                             "later).")
    folder = Path(tempfile.mkdtemp(prefix="flash-shortcut-"))
    out = folder / "out.txt"
    command = ["shortcuts", "run", name, "--output-path", str(out),
               "--output-type", "public.plain-text"]
    if given:
        words = folder / "in.txt"
        words.write_text(given, encoding="utf-8")
        command += ["--input-path", str(words)]
    try:
        try:
            done = subprocess.run(  # nosec B603 B607 -- a fixed command
                command, capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=RUN_SECONDS, check=False,
                stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            raise ShortcutsError(
                f"“{name}” was still running after {RUN_SECONDS} seconds. It "
                "may be waiting for an answer on the Mac's screen.") from None
        except OSError as exc:
            raise ShortcutsError(f"Shortcuts could not run: {exc}") from None
        if done.returncode:
            raise ShortcutsError(
                f"“{name}” stopped: "
                + (done.stderr.strip()[-400:] or "Shortcuts gave no reason."))
        said = ""
        if out.is_file():
            with contextlib.suppress(OSError):
                said = out.read_text(encoding="utf-8", errors="replace")
        said = said.strip()
        return said[:MOST_OUT] + (" [...]" if len(said) > MOST_OUT else "")
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def status() -> dict:
    return {"usable": usable(), "on": enabled(), "allowed": allowed()}


SCHEMA: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "shortcuts",
        "description": (
            "The user's own shortcuts in Apple's Shortcuts app on this Mac. "
            "They reach what no other tool here does: scenes and accessories "
            "in Apple's Home app, a Focus, Notes, and any app with "
            "Shortcuts actions. When the user asks for something none of "
            "your other tools can do on this Mac or in their home, 'list' "
            "their shortcuts first and 'run' the one that fits. 'run' by "
            "name; input is text handed to it, only when it takes some. "
            "They are asked before one runs for the first time. If none "
            "fits, say which shortcut would do it and offer the steps to "
            "make it: Siri can run it by its name then too."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["list", "run"]},
                "name": {"type": "string",
                         "description": "run: the shortcut's name."},
                "input": {"type": "string", "description": (
                    "run: optional text to hand it.")},
            },
            "required": ["action"],
        },
    },
}


def offered() -> list[dict[str, Any]]:
    """The tool, where there are shortcuts at all. Which ones there are is
    only looked up once it is used: this is read before every turn."""

    return [SCHEMA] if enabled() and usable() else []


def listing(query: Optional[str] = "") -> str:
    low = " ".join(str(query or "").split()).casefold()
    have = [n for n in names() if low in n.casefold()]
    return "\n".join(have) or "No shortcuts" + (f" match {query!r}." if low
                                                else " yet.")
