"""Noise control from an iPhone, for headphones iOS controls itself.

No app there may switch it, but the Shortcuts app has an action that does. So
Flash uses one shortcut, "Flash Noise Control", that sets the mode it is
given. It is made and signed here, on a Mac, with the headphones already
picked, and the phone's app hands it to Shortcuts there, which asks once to
add it. The Mac's own Shortcuts app refuses the action: mac_noise.py is the
switch here.
"""

from __future__ import annotations

import base64
import contextlib
import plistlib
import re
import shutil
import subprocess  # nosec B404 -- macOS's own Shortcuts, below
from pathlib import Path
from typing import Any

from . import paths, sysclock

NAME = "Flash Noise Control"


class NoiseError(ValueError):
    pass


def usable() -> bool:
    return sysclock.system() == "mac" and bool(shutil.which("shortcuts"))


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
        raise NoiseError("Shortcuts couldn't sign it.")
    return done


def for_phone(name: str, address: str) -> dict:
    """The signed shortcut for an iPhone to add: {"name", "data"}."""

    done = _signed(name, address)
    return {"name": NAME,
            "data": base64.b64encode(done.read_bytes()).decode("ascii")}
