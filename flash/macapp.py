"""Whether this Flash was started by Flash.app on a Mac, and so which app
macOS gives what Flash does to.

macOS keeps each permission (Full Disk Access, Accessibility, Screen
Recording, the microphone and the rest) with the app that started the
process asking: Flash.app when it started Flash, or Terminal, iTerm and the
like when Flash runs in one. Flash.app says so with FLASH_MAC_APP.
"""

from __future__ import annotations

import os
import sys

ENV = "FLASH_MAC_APP"


def path() -> str:
    """Flash.app's own path when it started this Flash, else ""."""

    return os.environ.get(ENV, "") if sys.platform == "darwin" else ""


def inside() -> bool:
    return bool(path())


def holder() -> str:
    """The app macOS gives Flash's permissions to, in words."""

    if inside():
        return "Flash.app"
    return "the app Flash runs in (Terminal, iTerm and the like)"


def where(pane: str) -> str:
    """How to turn Flash on in Privacy & Security's PANE list."""

    if inside():
        return (f"System Settings > Privacy & Security > {pane}: turn on "
                "Flash. Settings, Health check, Request permissions in the "
                "Flash app opens it.")
    return (f"System Settings > Privacy & Security > {pane}: turn on the "
            "app Flash runs in, or open Flash.app, which keeps Flash's "
            "permissions with it.")
