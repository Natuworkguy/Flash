"""What Flash plays itself, on the Mac's Now Playing (Control Center and
the lock screen), with the keyboard's media keys and a press on the
headphones playing, pausing and skipping it.

A reply the page reads aloud on this computer has them while it is read:
pause and go on, a sentence forward, a sentence back. After it they are the
music's again, or whichever app's had them before. Voice mode takes no hold
of them: there a press is the microphone's.

A small helper (nowplaying.swift, built the first time with Xcode's command
line tools) holds Now Playing; Flash hands it what plays as it changes and
takes the keys it hears. Where it plays (this computer, AirPlay or a paired
device) changes nothing: the keys move Flash's player wherever it is.

Elsewhere there is no such helper yet: on Windows and Linux the page's own
player and the media keys of the browser it is open in are the controls.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import queue
import shutil
import subprocess  # nosec B404
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, Optional

SOURCE = Path(__file__).with_name("nowplaying.swift")
BUILD_SECONDS = 180
VERBS = ("pause", "resume", "next", "previous", "stop", "seek")

_lock = threading.Lock()
_wanted: queue.Queue[dict] = queue.Queue()
_worker: Optional[threading.Thread] = None
_failed = ""
_music: dict = {}
_reading: dict = {}
# How long a reading holds the keys with no word from its page, which says
# where it is at every sentence: a page that was closed says nothing more.
READING_SECONDS = 120
PAUSED_SECONDS = 1800


def usable() -> bool:
    """On a Mac with the helper built, or Xcode's tools to build it."""

    return sys.platform == "darwin" and (
        _target().exists() or bool(shutil.which("swiftc")))


def _target() -> Path:
    from . import paths

    tag = hashlib.sha1(SOURCE.read_bytes(),
                       usedforsecurity=False).hexdigest()[:10]
    return paths.FLASH_DIR / "bin" / f"flash-now-playing-{tag}"


def _build() -> Path:
    target = _target()
    if target.exists():
        return target
    swiftc = shutil.which("swiftc")
    if not swiftc:
        raise OSError("Now Playing needs Xcode's command line tools: "
                      "xcode-select --install")
    target.parent.mkdir(parents=True, exist_ok=True)
    done = subprocess.run(  # nosec B603 -- swiftc on our own source
        [swiftc, "-O", str(SOURCE), "-o", str(target)], capture_output=True,
        text=True,
        encoding="utf-8", errors="replace", timeout=BUILD_SECONDS, check=False)
    if done.returncode != 0 or not target.exists():
        raise OSError("couldn't build the Now Playing helper: " + (
            done.stderr.strip().splitlines() or ["swiftc failed"])[-1])
    return target


def shown(now: dict) -> dict:
    """What the helper is told of NOW (player.now()): {} when nothing."""

    if not now.get("title"):
        return {}
    return {k: now.get(k) for k in (
        "title", "artist", "art", "position", "duration", "paused",
        "has_next", "has_previous", "can_seek", "spoken")}


def show(now: dict) -> None:
    """Hand NOW (player.now()) to Now Playing, starting the helper the
    first time something plays. Never waits and never fails."""

    global _music

    with _lock:
        _music = dict(now)
        if not _read_now():
            _tell(_music)


def reading(page: str, title: str, paused: bool = False,
            asked: Optional[Callable[[str, str], None]] = None) -> None:
    """PAGE reads TITLE aloud, or holds it when PAUSED; no TITLE when it is
    over. A key pressed meanwhile goes to ASKED, with PAGE and the verb."""

    global _reading

    with _lock:
        if title:
            _reading = {"page": page, "title": title[:200], "paused": paused,
                        "asked": asked, "at": time.monotonic()}
            _tell({"title": title[:200], "artist": "Read aloud by Flash",
                   "paused": paused, "spoken": True,
                   "has_next": True, "has_previous": True})
        elif _reading.get("page") == page:
            _reading = {}
            _tell(_music)


def _read_now() -> bool:
    """Something is read aloud, by a page that is still there (_lock)."""

    global _reading

    lasts = PAUSED_SECONDS if _reading.get("paused") else READING_SECONDS
    if _reading and time.monotonic() - _reading["at"] > lasts:
        _reading = {}
    return bool(_reading)


def _tell(now: dict) -> None:
    global _worker

    if sys.platform != "darwin" or "PYTEST_CURRENT_TEST" in os.environ:
        return
    if _failed or (_worker is None and not now.get("title")):
        return
    _wanted.put(shown(now))
    if _worker is None or not _worker.is_alive():
        _worker = threading.Thread(target=_run, daemon=True,
                                   name="now-playing")
        _worker.start()


def heard(line: str, control: Any) -> None:
    """A key the helper heard (one LINE of its output), done by CONTROL
    (player.control), or by the page that reads aloud."""

    with contextlib.suppress(ValueError, TypeError):
        said = json.loads(line)
        verb = str(said.get("do") or "")
        if verb not in VERBS:
            return
        with _lock:
            held = bool(_reading)
            read = dict(_reading) if _read_now() else {}
            if held and not read:
                _tell(_music)
        if held and not read:
            return
        with contextlib.suppress(Exception):
            if read:
                if read["asked"]:
                    read["asked"](read["page"], verb)
            else:
                control(verb, said.get("value") or 0)


def _run() -> None:
    global _failed

    from . import player

    try:
        helper = _build()
        process = subprocess.Popen(  # nosec B603 -- our own helper
            [str(helper)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, text=True,
            encoding="utf-8", errors="replace", bufsize=1)
    except (OSError, subprocess.SubprocessError) as exc:
        _failed = str(exc)
        player._note("Now Playing", _failed)  # pylint: disable=W0212
        return

    def keys() -> None:
        for line in process.stdout:  # type: ignore[union-attr]
            heard(line, player.control)

    threading.Thread(target=keys, daemon=True, name="now-playing-keys").start()
    while process.poll() is None:
        said = _wanted.get()
        with contextlib.suppress(Exception):
            process.stdin.write(json.dumps(said) + "\n")  # type: ignore
            process.stdin.flush()  # type: ignore[union-attr]
