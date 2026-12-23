"""What the Mac's own Now Playing shows: a song in any app, or a tab in any
browser, as Control Center's player has it. Read and moved through the
system's media framework.

macOS stopped letting apps use that framework in 15.4, but lets its own
/usr/bin/perl: so a small library (system_playing.m, built the first time
with Xcode's command line tools) is loaded into perl, run once, and prints
one line of JSON. Nothing else on other systems.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess  # nosec B404
import sys
import threading
import time
from pathlib import Path
from typing import Any, Optional

SOURCE = Path(__file__).with_name("system_playing.m")
PERL = "/usr/bin/perl"
BUILD_SECONDS = 180
ASK_SECONDS = 5
# A look is kept this long: the page and the 4 s watch both ask.
KEEP = 2.0
VERBS = ("play", "pause", "toggle", "stop", "next", "previous", "seek")

# Loads the library and runs one of its two entry points as a perl sub.
_RUN = (
    "use DynaLoader;"
    "my $lib = DynaLoader::dl_load_file($ARGV[0], 0) or die 'load';"
    "my $sym = DynaLoader::dl_find_symbol($lib, $ARGV[1]) or die 'symbol';"
    "DynaLoader::dl_install_xsub('main::run', $sym); &main::run();"
)

_lock = threading.Lock()
_kept: dict[str, Any] = {}
_failed = ""


def usable() -> bool:
    """On a Mac with the library built, or the tools to build it."""

    return sys.platform == "darwin" and os.path.exists(PERL) and (
        _target().exists() or bool(shutil.which("clang")))


def _target() -> Path:
    from . import paths

    tag = hashlib.sha1(SOURCE.read_bytes(),
                       usedforsecurity=False).hexdigest()[:10]
    return paths.FLASH_DIR / "bin" / f"flash-system-playing-{tag}.dylib"


def _build() -> Path:
    target = _target()
    if target.exists():
        return target
    clang = shutil.which("clang")
    if not clang:
        raise OSError("Reading what plays elsewhere on this Mac needs "
                      "Xcode's command line tools: xcode-select --install")
    target.parent.mkdir(parents=True, exist_ok=True)
    done = subprocess.run(  # nosec B603 -- clang on our own source
        [clang, "-dynamiclib", "-fobjc-arc", "-O2", "-framework",
         "Foundation", "-framework", "AppKit", str(SOURCE), "-o",
         str(target)], capture_output=True, text=True,
        timeout=BUILD_SECONDS, check=False)
    if done.returncode != 0 or not target.exists():
        raise OSError("couldn't build the Now Playing reader: " + (
            done.stderr.strip().splitlines() or ["clang failed"])[-1])
    return target


def _ask(entry: str, env: Optional[dict] = None) -> Any:
    library = _build()
    done = subprocess.run(  # nosec B603 -- the system's perl, our library
        [PERL, "-e", _RUN, str(library), entry], capture_output=True,
        text=True, timeout=ASK_SECONDS, check=False,
        env={**os.environ, **(env or {})}, stdin=subprocess.DEVNULL)
    lines = done.stdout.strip().splitlines()
    if done.returncode != 0 or not lines:
        raise OSError((done.stderr.strip().splitlines()
                       or ["the Now Playing reader stopped"])[-1])
    said = json.loads(lines[-1])
    if isinstance(said, dict) and said.get("error"):
        raise OSError(str(said["error"]))
    return said


def failure() -> str:
    """Why the last look didn't work, or ""."""

    return _failed


def now(fresh: bool = False) -> dict:
    """What the Mac's Now Playing shows: title, artist, album, duration,
    position, playing, pid, path (the program), bundle and app (its name,
    the browser's for a tab); {} when nothing, or not on a Mac."""

    global _failed
    if not usable():
        return {}
    with _lock:
        if not fresh and _kept and time.monotonic() - _kept["at"] < KEEP:
            return dict(_kept["said"])
        try:
            said = _ask("flash_playing_get")
            _failed = ""
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            _failed = str(exc)
            said = None
        found = said if isinstance(said, dict) and said.get("title") else {}
        _kept.update(at=time.monotonic(), said=found)
        return dict(found)


def forget() -> None:
    """The next now() asks the Mac, whatever it said a moment ago."""

    with _lock:
        _kept.clear()


def send(verb: str, at: float = 0.0) -> None:
    """play, pause, toggle, stop, next, previous, or seek to AT seconds,
    for whatever the Mac's Now Playing shows."""

    if verb not in VERBS:
        raise ValueError(f"Can't {verb} what plays.")
    if not usable():
        raise OSError("Only a Mac can control what plays elsewhere on it.")
    env = {"FLASH_PLAYING_DO": verb}
    if verb == "seek":
        env["FLASH_PLAYING_AT"] = str(max(0.0, float(at)))
    _ask("flash_playing_send", env)
    with _lock:
        _kept.clear()
