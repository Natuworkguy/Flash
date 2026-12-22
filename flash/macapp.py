"""Whether this Flash was started by Flash.app on a Mac, and so which app
macOS gives what Flash does to.

macOS keeps each permission (Full Disk Access, Accessibility, Screen
Recording, the microphone and the rest) with the app that started the
process asking: Flash.app when it started Flash, or Terminal, iTerm and the
like when Flash runs in one. Flash.app says so with FLASH_MAC_APP.
"""

from __future__ import annotations

import os
import re
import shutil
import sys
from collections.abc import Iterator

ENV = "FLASH_MAC_APP"

# A BROWSER that opens nothing: what Flash.app set (before it said so with
# FLASH_MAC_APP alone) so that Flash opened no tab beside its window.
NOTHING = ("/usr/bin/true", "/bin/true", "true", ":")



def path() -> str:
    """Flash.app's own path when it started this Flash, else ""."""

    return os.environ.get(ENV, "") if sys.platform == "darwin" else ""


def inside() -> bool:
    return bool(path())


def github_dns_failed(output: str) -> bool:
    """Git could not resolve GitHub itself, not a proxy or another host."""
    return bool(re.search(
        r"Could not resolve host: github\.com(?:\s|$)",
        output, re.IGNORECASE,
    ))


def alternate_git(primary: str) -> Iterator[str]:
    """Other installed Mac Git builds, under the same app and environment."""
    seen = {os.path.realpath(primary)}
    for candidate in ("/usr/bin/git", "/opt/homebrew/bin/git",
                      "/usr/local/bin/git"):
        other = shutil.which(candidate)
        if other:
            identity = os.path.realpath(other)
            if identity not in seen:
                seen.add(identity)
                yield other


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


def opens_nothing(browser: str) -> bool:
    """Whether BROWSER (the variable's value) opens no browser at all."""

    return browser.strip() in NOTHING


def free_browser() -> None:
    """At start, in Flash started by Flash.app: the app shows Flash's page
    itself, and said so by setting BROWSER to a program that opens
    nothing. Everything Flash and its extensions started inherited it, so
    no sign-in link or other page ever reached the browser. Flash knows
    the window is its page from FLASH_MAC_APP; everything else gets the
    system's own browser."""

    if inside() and opens_nothing(os.environ.get("BROWSER", "")):
        os.environ.pop("BROWSER", None)


def window_shows_page() -> bool:
    """Whether Flash.app's window shows Flash's page, so Flash opens no
    browser tab for it at start."""

    return inside()
