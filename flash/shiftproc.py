"""Spark shifts as processes of their own, side by side.

The keeper (sparks.py) used to run each due shift on its own thread, one
after another, in the process that also serves the chats. That process has
one working folder, which a chat's turn changes while it runs (web.inside)
and which a shift's relative paths then read, and one System One request, one
set of running commands, one model. Two shifts at once in it would have
stepped on each other, so they waited in a line.

Now each shift is a Flash of its own, `python -m flash.spark_worker ID`
(spark_worker.py), the way a fleet's chats are (fleet_worker.py): its own
folder, its own tools, its own model. Everything a spark keeps is in its file,
read and written under the cross-process lock sparks.py already had, so the
keeper, an open Flash and the shifts all see the same sparks. This module is
how the keeper starts them, knows which are going, and hears one has ended.

A shift's process leaves a small file (shifts/ID.json: its pid and when it
began). That file is the keeper's whole memory of it, so a keeper started
later, in another Flash, still knows a shift is running and tells the user when
it ends."""

from __future__ import annotations

import contextlib
import json
import os
import signal
import subprocess  # nosec B404 -- this Python running Flash
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Optional

# Shifts at once, unless FLASH_PARALLEL_SHIFTS says another number.
MOST = 4
LIMIT_CEILING = 16
# A shift's process touches its file this often, to say it is still the
# shift and not some other process that got its number after a restart.
BEAT_SECONDS = 15.0
# A file left this long untouched, by a process this one did not start,
# is a shift that is gone, whatever process holds its number now.
STALE_SECONDS = 120.0


def home() -> Path:
    # Beside the sparks' files, read from sparks.FLASH_DIR each time, so
    # a test's temporary home holds them too.
    from . import sparks

    return sparks.FLASH_DIR / "shifts"


def enabled() -> bool:
    """Whether the keeper runs shifts as processes (the default).
    FLASH_SHIFT_PROCESSES=0 puts them back on its own thread, one at a
    time."""

    said = os.environ.get("FLASH_SHIFT_PROCESSES", "1").strip().lower()
    return said not in ("0", "no", "off", "false")


def limit() -> int:
    try:
        wanted = int(os.environ.get("FLASH_PARALLEL_SHIFTS", MOST))
    except ValueError:
        wanted = MOST
    return max(1, min(LIMIT_CEILING, wanted))


def _file(spark_id: str) -> Path:
    return home() / f"{spark_id}.json"


def _alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    # A child that has ended is a zombie until it is waited for: it does
    # not count.
    for child in list(_children.values()):
        if child.pid == pid and child.poll() is not None:
            return False
    return True


# The processes this process started, by spark id (to wait for them, so
# none lingers).
_children: dict[str, subprocess.Popen] = {}


def _going(spark_id: str, said: dict) -> bool:
    """Whether the shift SAID (its file) is still going: its process is
    there and is the shift. One this process started is known by its
    handle; another's by its file, which the shift keeps touching. A file
    from before a restart can name a number some other process now has."""

    pid = int(said.get("pid") or 0)
    if not _alive(pid):
        return False
    child = _children.get(spark_id)
    if child is not None and child.pid == pid:
        return True
    try:
        touched = _file(spark_id).stat().st_mtime
    except OSError:
        return False
    return time.time() - touched < STALE_SECONDS


def beat(spark_id: str, stop=None) -> None:
    """Keep SPARK_ID's file fresh while this process runs its shift (on a
    thread of its own, in the shift's process), until STOP is set."""

    while stop is None or not stop.is_set():
        with contextlib.suppress(OSError):
            os.utime(_file(spark_id))
        if stop is None:
            time.sleep(BEAT_SECONDS)
        elif stop.wait(BEAT_SECONDS):
            return


def package_root() -> str:
    """The folder that holds Flash's own package, for a child Python to
    find it wherever it starts: Flash run from its source folder is not
    installed anywhere a fresh Python looks."""

    return str(Path(__file__).resolve().parent.parent)


def child_env(extra: Optional[dict] = None) -> dict:
    """The environment for a Flash started as a process of its own: this
    one's, with Flash's own package first on its path."""

    env = {**os.environ, "FLASH_NO_LOADER": "1", **(extra or {})}
    root = package_root()
    parts = [p for p in env.get("PYTHONPATH", "").split(os.pathsep) if p]
    if root not in parts:
        parts.insert(0, root)
    env["PYTHONPATH"] = os.pathsep.join(parts)
    return env


def log_tail(spark_id: str, chars: int = 1500) -> str:
    """The end of what SPARK_ID's last shift process wrote, for when it
    ended without doing its shift."""

    try:
        text = (home() / f"{spark_id}.log").read_text(
            encoding="utf-8", errors="replace")
    except OSError:
        return ""
    return text[-chars:].strip()


def _read(spark_id: str) -> Optional[dict]:
    try:
        said = json.loads(_file(spark_id).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return said if isinstance(said, dict) else None


def _popen(spark_id: str, log: Path) -> subprocess.Popen:
    out = open(log, "a", encoding="utf-8")  # the child's
    try:
        return subprocess.Popen(  # nosec B603 -- this Python running Flash
            [sys.executable, "-m", "flash.spark_worker", spark_id],
            cwd=str(Path.home()), stdin=subprocess.DEVNULL, stdout=out,
            stderr=subprocess.STDOUT, start_new_session=True,
            env=child_env())
    finally:
        out.close()


def launch(
    spark_id: str,
    popen: Callable[[str, Path], subprocess.Popen] = _popen,
) -> bool:
    """Start SPARK_ID's shift as a process. False when it already has one
    going."""

    if running(spark_id):
        return False
    where = home()
    where.mkdir(parents=True, exist_ok=True)
    log = where / f"{spark_id}.log"
    # Each shift's own output: an old shift's lines are not this one's.
    with contextlib.suppress(OSError):
        log.unlink()
    proc = popen(spark_id, log)
    _children[spark_id] = proc
    started = time.time()
    _file(spark_id).write_text(
        json.dumps({"pid": int(proc.pid), "started": started}),
        encoding="utf-8")
    return True


def running(spark_id: str) -> bool:
    said = _read(spark_id)
    return bool(said) and _going(spark_id, said)


def busy() -> list[str]:
    """The sparks with a shift going now."""

    out = []
    try:
        names = sorted(p.stem for p in home().glob("*.json"))
    except OSError:
        return out
    for spark_id in names:
        if running(spark_id):
            out.append(spark_id)
    return out


def room() -> bool:
    return len(busy()) < limit()


def finished() -> list[tuple[str, float]]:
    """The shifts that have ended since the last look: [(spark id, when
    it began)]. Each is returned once."""

    out = []
    try:
        names = sorted(p.stem for p in home().glob("*.json"))
    except OSError:
        return out
    for spark_id in names:
        said = _read(spark_id)
        if said is None:
            with contextlib.suppress(OSError):
                _file(spark_id).unlink()
            continue
        if _going(spark_id, said):
            continue
        child = _children.pop(spark_id, None)
        if child is not None:
            with contextlib.suppress(OSError, subprocess.SubprocessError):
                child.wait(0)
        with contextlib.suppress(OSError):
            _file(spark_id).unlink()
        out.append((spark_id, float(said.get("started") or 0.0)))
    return out


def stop_commands(spark_id: str) -> bool:
    """Ask a running shift's process to end the command it is running now
    (SIGUSR1: spark_worker.py handles it).
    False when there is no such process, or no such signal here."""

    said = _read(spark_id)
    sig = getattr(signal, "SIGUSR1", None)
    if not said or sig is None:
        return False
    pid = int(said.get("pid") or 0)
    if not _going(spark_id, said):
        return False
    try:
        os.kill(pid, sig)
    except OSError:
        return False
    return True
