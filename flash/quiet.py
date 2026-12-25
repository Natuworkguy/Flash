"""No console windows from the programs Flash starts on Windows.

Opened from its shortcut, or at login, Flash has no console: it runs on
pythonw. Windows then gives every console program such a Flash starts (git,
docker, ffmpeg, powershell, a command of an extension's) a console of its
own, and a console comes with a window: Settings alone, which asks what is
installed, opened seven of them.

Telling each call to stay quiet only lasts until the next call that doesn't,
and says nothing to the packages Flash uses. So it is done once, for the
whole process, as Flash is imported (start(), from flash/__init__.py):

- A program is started with its console hidden, unless Flash is in a
  terminal, whose console the program shares, or the call asks for a
  window (CREATE_NEW_CONSOLE, as the updater does).
- Flash's own Python, for the programs it runs with it, is python.exe and
  not pythonw.exe. What such a program starts in turn shares its hidden
  console. pythonw has none to share, so each would open a window again.

apart() is what a program that is to outlive Flash is started with. Not
DETACHED_PROCESS: that leaves the program with no console at all, and the
first one it starts opens a window.

Elsewhere than on Windows none of this does anything.
"""

from __future__ import annotations

import functools
import os
import subprocess  # nosec B404 -- how programs are started, not one of them
import sys
from pathlib import Path

# By number: subprocess only has the names on Windows.
NEW_CONSOLE = 0x00000010
DETACHED = 0x00000008
NEW_GROUP = 0x00000200
NO_WINDOW = 0x08000000

# Popen's arguments up to creationflags, which hardly anything gives in
# place rather than by name.
_FLAGS_AT = 13


def in_terminal() -> bool:
    """Whether this process has a console with a window, which what it
    starts shares. One whose console is hidden has none, either."""

    try:
        import ctypes

        return bool(ctypes.windll.kernel32.GetConsoleWindow())
    except (AttributeError, OSError):
        return False


def flags(given: int = 0) -> int:
    """The creation flags for a program started with GIVEN."""

    if given & (NEW_CONSOLE | DETACHED | NO_WINDOW) or in_terminal():
        return given
    return given | NO_WINDOW


def apart() -> dict:
    """What Popen takes to start a program that goes on without Flash,
    and without a window."""

    if os.name == "nt":
        return {"creationflags": NO_WINDOW | NEW_GROUP}
    return {"start_new_session": True}


def console_python(python: str) -> str:
    """python.exe for a pythonw.exe that has one beside it; else PYTHON."""

    path = Path(python)
    if path.name.lower() != "pythonw.exe":
        return python
    beside = path.with_name("python.exe")
    return str(beside) if beside.is_file() else python


# The Python this process was started on, when start() put another in its
# place: pythonw, whose Flash says what it has to say in a log.
_started_on = ""


def same_python() -> str:
    """The Python to start this same Flash again on, as it is now."""

    return _started_on or sys.executable


def start() -> None:
    """From here on, no console windows from this process (Windows)."""

    global _started_on

    if os.name != "nt" or getattr(subprocess.Popen.__init__, "quiet", False):
        return
    if sys.executable:
        _started_on = sys.executable
        sys.executable = console_python(sys.executable)
    begin = subprocess.Popen.__init__

    @functools.wraps(begin)
    def quietly(self, *args, **kwargs):
        if len(args) <= _FLAGS_AT:
            kwargs["creationflags"] = flags(kwargs.get("creationflags") or 0)
        begin(self, *args, **kwargs)

    quietly.quiet = True  # type: ignore[attr-defined]
    subprocess.Popen.__init__ = quietly  # type: ignore[method-assign]
