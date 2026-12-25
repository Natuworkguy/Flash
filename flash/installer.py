"""Installing a package Flash needs, from a button in the web UI.

When something needs a package that is not installed (voice mode's, a
Kokoro voice's, the browser tools' Playwright...), the page offers to
install it. It goes into this Flash's own environment: with `pipx
inject` for a Flash installed with pipx, which keeps an environment of
its own that pip cannot reach, and with this Python's pip otherwise.
Some need a step after: Playwright its browser.

Only the packages Flash itself asks for can be installed this way, never
whatever a request names. One install runs at a time, on a thread of its
own; every line it prints goes to whoever is listening, and the latest
are kept, for a page that opens its logs later.
"""

import importlib
import os
import re
import shutil
import subprocess  # nosec B404
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional, Union

# What can be installed, each with what has to run after it.
PACKAGES: dict[str, list[list[str]]] = {
    "vosk": [],
    "piper-tts": [],
    "sounddevice": [],
    "kokoro-onnx": [],
    "ptts": [],
    "moonshine-voice": [],
    "parakeet-mlx": [],
    "playwright": [[sys.executable, "-m", "playwright", "install",
                    "chromium"]],
    "python-pptx": [],
    "pypdf": [],
    "python-docx": [],
}
KEPT_LINES = 400
# A package install's last line in its log, when it worked and when not.
DONE_LINES = ("Installed.", "Not installed.")
LINE_CHARS = 2000


# Flash's own requirements, beside a clone of it.
REQUIREMENTS = Path(__file__).resolve().parents[1] / "requirements.txt"
# Where a package's import name is not its name.
IMPORT_NAMES = {"dotenv": "python-dotenv", "docx": "python-docx",
                "yaml": "pyyaml", "PIL": "pillow",
                "dateutil": "python-dateutil", "pptx": "python-pptx",
                "IOBluetooth": "pyobjc-framework-IOBluetooth"}


def required() -> list[str]:
    """What Flash needs, as pip takes it: from requirements.txt beside a
    clone, else from the installed package's own record."""

    try:
        lines = REQUIREMENTS.read_text(encoding="utf-8").splitlines()
    except OSError:
        try:
            from importlib.metadata import requires

            lines = [r for r in requires("flash") or []
                     if "extra ==" not in r]
        except Exception:  # noqa: BLE001  (not installed as a package)
            lines = []
    return [line.strip() for line in lines
            if line.strip() and not line.strip().startswith("#")]


def _name(requirement: str) -> str:
    return re.split(r"[\s;<>=!~\[]", requirement, maxsplit=1)[0] \
        .lower().replace("_", "-")


def requirement_for(module: str) -> Optional[str]:
    """The requirement of Flash's that MODULE comes from, if one does."""

    top = (module or "").split(".")[0]
    wanted = IMPORT_NAMES.get(top, top).lower().replace("_", "-")
    return next((r for r in required() if _name(r) == wanted), None)


def repair(error: ModuleNotFoundError,
           say: Callable[[str], None] = print) -> bool:
    """ERROR is a package Flash needs, not installed: install everything
    Flash needs into this Python, as setting it up would have. Whether it
    did; False, doing nothing, for a module that is not Flash's."""

    if requirement_for(error.name or "") is None:
        return False
    packages = required()
    pipx = _pipx()
    command = ([pipx, "inject", "flash", *packages] if pipx
               else [sys.executable, "-m", "pip", "install", *packages])
    say(f"{error.name} isn't installed. Installing what Flash needs, then "
        "starting again.")
    say("$ " + " ".join(command))
    try:
        code = subprocess.call(command)  # nosec B603  (Flash's own list)
    except OSError as exc:
        say(f"Could not run it: {exc}")
        return False
    if code != 0:
        say(f"The install stopped with exit code {code}. Install them "
            "yourself with: pip install -r requirements.txt")
        return False
    importlib.invalidate_caches()
    return True


class InstallError(ValueError):
    """An install that cannot start, and why."""


@dataclass(frozen=True)
class Job:
    """A step Flash does itself rather than a command it runs. SAID is
    its line in the log; DO does it, given what says a line there and
    what runs a command into it (its exit code), and raises InstallError
    with why when it cannot."""

    said: str
    do: Callable[[Callable[[str], None], Callable[[list], int]], Any]


class Command(list):
    """A command, and what the log shows it as: SHOWN, in place of a long
    one's own words."""

    def __init__(self, words: list[str], shown: str) -> None:
        super().__init__(words)
        self.shown = shown


Step = Union[list[str], Job]
# The log's last line when it worked, and when not; or what says, given
# whether every step worked, whether it did and that line.
Said = Union[tuple[str, str], Callable[[bool], tuple[bool, str]]]


def _pipx() -> Optional[str]:
    """pipx, when this Flash is one pipx installed."""

    if "pipx" not in sys.prefix.lower():
        return None
    return shutil.which("pipx")


def commands(packages: list[str]) -> list[list[str]]:
    """What installs PACKAGES into this Flash's environment, in order."""

    pipx = _pipx()
    first = (
        [pipx, "inject", "flash", *packages] if pipx
        else [sys.executable, "-m", "pip", "install", *packages]
    )
    after = [step for package in packages for step in PACKAGES[package]]
    return [first, *after]


class Installer:
    """The one install that runs at a time, and what it has said.

    TOLD hears each line as it comes, and the end: {"line"} or
    {"state", "ok"}. RUN stands in for subprocess.Popen, for tests.
    """

    def __init__(
        self, told: Callable[[dict], None],
        run: Optional[Callable] = None,
    ) -> None:
        self._told = told
        self._run = run or subprocess.Popen
        self._lock = threading.Lock()
        self.packages: list[str] = []
        self.action = "install"
        self.lines: list[str] = []
        self.running = False
        self.ok: Optional[bool] = None
        self.started = 0.0

    def snapshot(self) -> dict:
        return {
            "packages": self.packages, "action": self.action,
            "running": self.running,
            "ok": self.ok, "lines": list(self.lines),
            "started": self.started,
        }

    def start(self, packages: list[str]) -> dict:
        """Install PACKAGES, of those Flash installs, into its own
        environment."""

        wanted = []
        for package in packages:
            name = str(package or "").strip().lower()
            if name not in PACKAGES:
                raise InstallError(f"{package!r} is not a package Flash "
                                   "installs.")
            if name not in wanted:
                wanted.append(name)
        if not wanted:
            raise InstallError("Say which package to install.")
        return self.run_steps(wanted, commands(wanted))

    def run_steps(self, names: list[str], steps: list[Step],
                  env: Optional[dict] = None,
                  said: Said = DONE_LINES, wait: bool = False,
                  action: str = "install",
                  ) -> dict:
        """Run STEPS, fixed commands and Flash's own jobs, one after
        another, as the install of NAMES: what the page shows it as. ENV
        is added to the environment they run in; SAID is the log's last
        line when they worked, and when not. WAIT stays until they are
        done, for a terminal. ACTION is what the page says it is doing:
        install, upgrade or remove."""

        with self._lock:
            if self.running:
                raise InstallError(
                    f"{', '.join(self.packages)} is being worked on "
                    "already. Wait for it to finish."
                )
            self.running = True
            self.ok = None
            self.packages = list(names)
            self.action = action
            self.lines = []
            self.started = time.time()
            # As it starts: a quick one may be over before this returns.
            begun = self.snapshot()
        going = threading.Thread(target=self._go,
                                 args=(list(names), steps, env, said),
                                 daemon=True)
        going.start()
        if wait:
            going.join()
            return self.snapshot()
        return begun

    def _say(self, line: str) -> None:
        line = line.rstrip()[:LINE_CHARS]
        self.lines.append(line)
        del self.lines[:-KEPT_LINES]
        self._told({"line": line})

    def _command(self, command: list[str], env: Optional[dict]) -> int:
        """Run COMMAND into the log: its exit code, -1 when it could not
        start."""

        try:
            # Fixed commands: PACKAGES' or a tool's recipe.
            running = self._run(  # nosec B603
                command, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                text=True, encoding="utf-8", errors="replace", bufsize=1,
                **({"env": {**os.environ, **env}} if env else {}),
            )
        except OSError as exc:
            self._say(f"Could not run it: {exc}")
            return -1
        for line in running.stdout:
            self._say(line)
        return running.wait()

    def _go(self, packages: list[str], steps: list[Step],
            env: Optional[dict] = None, said: Said = DONE_LINES,
            ) -> None:
        ok = True
        try:
            for step in steps:
                if isinstance(step, Job):
                    self._say(step.said)
                    try:
                        step.do(self._say,
                                lambda command: self._command(command, env))
                    except InstallError as exc:
                        self._say(str(exc))
                        ok = False
                        break
                    continue
                self._say("$ " + (step.shown if isinstance(step, Command)
                                  else " ".join(step)))
                code = self._command(step, env)
                if code != 0:
                    if code != -1:
                        self._say(f"It stopped with exit code {code}.")
                    ok = False
                    break
        except Exception as exc:  # noqa: BLE001
            self._say(f"It failed: {exc}")
            ok = False
        # What was just installed is importable from now on.
        importlib.invalidate_caches()
        if callable(said):
            try:
                ok, last = said(ok)
            except Exception as exc:  # noqa: BLE001 -- said, never raised
                ok, last = False, f"Flash couldn't check how it went: {exc}"
        else:
            last = said[0] if ok else said[1]
        self._say(last)
        with self._lock:
            self.running = False
            self.ok = ok
        done = {"state": "done", "ok": ok, "packages": packages}
        if said != DONE_LINES:
            done["said"] = last
        self._told(done)
