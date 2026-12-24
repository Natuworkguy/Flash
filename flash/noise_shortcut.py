"""Noise control on headphones macOS and iOS control themselves.

No app may switch it, but the Shortcuts app has an action that does. So
Flash uses one shortcut, "Flash Noise Control", that sets the mode it is
given. It is made here with the headphones already picked, and Shortcuts
asks once to add it. The same shortcut serves an iPhone: through iCloud, or
sent to Flash's app there.
"""

from __future__ import annotations

import base64
import contextlib
import json
import os
import plistlib
import re
import shutil
import subprocess  # nosec B404 -- macOS's own Shortcuts, below
import tempfile
from pathlib import Path
from typing import Any

from . import paths, sysclock
from .headphone_models import NOISE

NAME = "Flash Noise Control"
STEPS = [
    "Open Shortcuts and make a new shortcut.",
    "Add the action Set Noise Control Mode, and pick your headphones in it.",
    "Set its mode to Shortcut Input.",
    f"Name the shortcut “{NAME}”.",
]
PICK = (f"Open “{NAME}” in the Shortcuts app and pick your headphones in it "
        "once.")


class NoiseError(ValueError):
    pass


def _file() -> Path:
    return paths.FLASH_DIR / "noise-control.json"


def last(address: str) -> int:
    """The mode Flash set last on them, 0 when it never did: nothing tells
    an app what they are on now."""

    with contextlib.suppress(OSError, ValueError, AttributeError):
        kept = json.loads(_file().read_text(encoding="utf-8")).get(address)
        return kept if kept in NOISE else 0
    return 0


def _keep(address: str, mode: int) -> None:
    kept: dict[str, Any] = {}
    with contextlib.suppress(OSError, ValueError):
        found = json.loads(_file().read_text(encoding="utf-8"))
        kept = found if isinstance(found, dict) else {}
    kept[address] = mode
    with contextlib.suppress(OSError):
        _file().parent.mkdir(parents=True, exist_ok=True)
        _file().write_text(json.dumps(kept), encoding="utf-8")


def usable() -> bool:
    return sysclock.system() == "mac" and bool(shutil.which("shortcuts"))


def ready() -> bool:
    """Whether the shortcut is in Shortcuts on this Mac."""

    return usable() and NAME in sysclock.mac_shortcuts()


def plist(name: str, address: str) -> dict:
    """The shortcut: Set Noise Control Mode, on the headphones NAME at the
    Bluetooth ADDRESS, to the mode it is given."""

    asked: dict[str, Any] = {"WFListeningMode": {
        "Value": {"Type": "ExtensionInput"},
        "WFSerializationType": "WFTextTokenAttachment"}}
    if re.fullmatch(r"(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}", address):
        asked["WFRoute"] = {
            "routeName": name, "isLocalDevice": False,
            "routeUID": address.upper().replace("-", ":") + "-tacl"}
    return {
        "WFWorkflowMinimumClientVersion": 900,
        "WFWorkflowMinimumClientVersionString": "900",
        "WFWorkflowIcon": {"WFWorkflowIconStartColor": 4282601983,
                           "WFWorkflowIconGlyphNumber": 59511},
        "WFWorkflowImportQuestions": [],
        "WFWorkflowTypes": [],
        "WFWorkflowHasShortcutInputVariables": True,
        "WFWorkflowInputContentItemClasses": ["WFStringContentItem"],
        "WFWorkflowActions": [{
            "WFWorkflowActionIdentifier":
                "is.workflow.actions.listeningmode.set",
            "WFWorkflowActionParameters": asked}],
    }


def _signed(name: str, address: str) -> Path:
    if not usable():
        raise NoiseError("Only a Mac with the Shortcuts app can make it.")
    folder = paths.FLASH_DIR / "noise-shortcut"
    folder.mkdir(parents=True, exist_ok=True)
    raw, done = folder / "unsigned.shortcut", folder / f"{NAME}.shortcut"
    raw.write_bytes(plistlib.dumps(plist(name, address),
                                   fmt=plistlib.FMT_BINARY))
    with contextlib.suppress(OSError):
        done.unlink()
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        subprocess.run(  # nosec B603 B607 -- macOS's own tool
            ["shortcuts", "sign", "--mode", "anyone", "--input", str(raw),
             "--output", str(done)], capture_output=True, timeout=60,
            stdin=subprocess.DEVNULL, check=False)
    if not done.exists():
        raise NoiseError("Shortcuts couldn't sign it. You can make it "
                         "yourself in four steps.")
    return done


def make(name: str, address: str) -> dict:
    """Make it and open it, so Shortcuts asks to add it: {"opened", "why",
    "steps"}."""

    try:
        done = _signed(name, address)
        opened = subprocess.run(  # nosec B603 -- macOS's own tool
            ["/usr/bin/open", str(done)], capture_output=True, timeout=20,
            stdin=subprocess.DEVNULL, check=False).returncode == 0
    except NoiseError as exc:
        return {"opened": False, "why": str(exc), "steps": STEPS}
    except (OSError, subprocess.SubprocessError):
        opened = False
    sysclock.forget()
    return {"opened": opened, "steps": STEPS,
            "why": "" if opened else "Couldn't open it in Shortcuts."}


def for_phone(name: str, address: str) -> dict:
    """The signed shortcut for an iPhone to add: {"name", "data"}."""

    done = _signed(name, address)
    return {"name": NAME,
            "data": base64.b64encode(done.read_bytes()).decode("ascii")}


def switch(mode: int, address: str) -> str:
    """Set MODE through the shortcut; what was done, in words."""

    named = NOISE.get(mode)
    if not named:
        raise NoiseError("There is no such noise control mode.")
    if not ready():
        sysclock.forget()
        if not ready():
            raise NoiseError(
                f"Noise control goes through a shortcut, “{NAME}”, that "
                "isn't added yet. Set it up once in Settings, Connectors, "
                "Headphones, or ask Flash to.")
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False,
                                     encoding="utf-8") as given:
        given.write(named)
    try:
        done = subprocess.run(  # nosec B603 B607 -- macOS's own tool
            ["shortcuts", "run", NAME, "--input-path", given.name],
            capture_output=True, text=True, timeout=25,
            stdin=subprocess.DEVNULL, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        raise NoiseError("The shortcut didn't finish. It may be waiting for "
                         "you in the Shortcuts app.") from exc
    finally:
        with contextlib.suppress(OSError):
            os.unlink(given.name)
    if done.returncode:
        why = " ".join((done.stderr or "").split())
        if re.search(r"route|device could not|not be found", why, re.I):
            raise NoiseError(PICK)
        raise NoiseError(f"The shortcut couldn't switch to {named}. "
                         + (why[:200] if why else PICK))
    _keep(address, mode)
    return f"Noise control is on {named} now."
