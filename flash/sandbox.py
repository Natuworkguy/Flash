"""The OS sandbox: shell commands run walled in by the system itself.

Off unless the user turns it on (SANDBOX). On, every command Flash runs
goes through the sandbox: it may read the computer, but write only in
the folder it works in and the temporary folders, and never see the
places keys and passwords live (~/.ssh, ~/.aws, ~/.gnupg, Flash's own
settings). On a Mac that is the system's own sandbox (sandbox-exec, the
Seatbelt profiles macOS itself uses); on Linux, bubblewrap (bwrap). The
network stays open, so installs and downloads still work.

With it off, Flash can still choose the sandbox for one command, a
risky script or something it does not trust, as a tool argument.

The sandbox can be a Docker container instead (SANDBOX_BACKEND=docker):
each command runs in a fresh container of SANDBOX_IMAGE that sees only
the folder it works in, which it may write, and nothing else of the
computer at all. It needs Docker running; Flash can install and upgrade
Docker itself (tool_installs.py).

In Ask first mode a command still waits for a yes, sandboxed or not;
SANDBOX_AUTO_ALLOW (off unless turned on) lets a sandboxed one run
without asking, since what it can do is walled in.
"""

import contextlib
import os
import shutil
import subprocess  # nosec B404 -- docker, by name
import sys
import threading
import time
from pathlib import Path, PurePath
from typing import Optional

SETTING = "SANDBOX"
AUTO_ALLOW_SETTING = "SANDBOX_AUTO_ALLOW"
# Which sandbox: "system" (the system's own, the default) or "docker".
BACKEND_SETTING = "SANDBOX_BACKEND"
BACKENDS = ("system", "docker")
# The image a Docker sandbox runs commands in.
IMAGE_SETTING = "SANDBOX_IMAGE"
DEFAULT_IMAGE = "python:3.12-slim"
# How long Docker's answer to "are you running?" is trusted.
DOCKER_CHECK_SECONDS = 30.0

# Where secrets live: hidden from a sandboxed command, read or write.
SECRET_PLACES = (".ssh", ".aws", ".gnupg", ".kube", ".docker",
                 ".config/gcloud", ".azure", ".netrc", ".npmrc", ".pypirc",
                 ".git-credentials", ".flash.env", ".flash/settings.env",
                 ".flash/profile-migration-conflicts", ".flash-backups",
                 ".flash/vault")


class SandboxError(Exception):
    """The sandbox cannot run here, and why."""


def _on(name: str) -> bool:
    from .notify import _saved

    return _saved(name).strip().lower() in ("1", "on", "true", "yes")


def enabled() -> bool:
    """Whether every command runs in the sandbox: off unless turned on."""

    return _on(SETTING)


def auto_allow() -> bool:
    """Whether, in Ask first mode, a sandboxed command runs without
    asking: off unless turned on."""

    return _on(AUTO_ALLOW_SETTING)


def set_setting(name: str, on: bool) -> None:
    _set(name, "1" if on else "0")


def _set(name: str, value: str) -> None:
    from .envfile import set_env_var
    from .paths import ENV_PATH

    os.environ[name] = value
    set_env_var(ENV_PATH, name, value)


def backend() -> str:
    """Which sandbox commands go in: "system" unless set to "docker"."""

    from .notify import _saved

    said = _saved(BACKEND_SETTING).strip().lower()
    return said if said in BACKENDS else "system"


def set_backend(name: str) -> None:
    name = str(name or "").strip().lower()
    if name not in BACKENDS:
        raise SandboxError(f"The sandbox is one of: {', '.join(BACKENDS)}.")
    _set(BACKEND_SETTING, name)


def image() -> str:
    from .notify import _saved

    return _saved(IMAGE_SETTING).strip() or DEFAULT_IMAGE


def set_image(name: str) -> None:
    name = str(name or "").strip()
    if not name or any(c.isspace() for c in name) or name.startswith("-"):
        raise SandboxError("Name one image, such as python:3.12-slim.")
    _set(IMAGE_SETTING, name)


_docker_seen: dict = {"at": 0.0, "why": ""}
_docker_lock = threading.Lock()


def forget_docker() -> None:
    """Ask Docker afresh next time: it was just installed or upgraded."""

    with _docker_lock:
        _docker_seen["at"] = 0.0


def docker_missing() -> str:
    """What stops a Docker sandbox here: "" when Docker is installed and
    running. Asked of Docker at most every DOCKER_CHECK_SECONDS."""

    if not shutil.which("docker"):
        return ("The Docker sandbox needs Docker: install it in Settings "
                "(Tools on this computer), or from docker.com.")
    with _docker_lock:
        if time.monotonic() - _docker_seen["at"] < DOCKER_CHECK_SECONDS:
            return _docker_seen["why"]
    try:
        done = subprocess.run(  # nosec B603 B607 -- docker, by name
            ["docker", "info", "--format", "{{.ServerVersion}}"],
            capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=10,
            stdin=subprocess.DEVNULL)
        why = "" if done.returncode == 0 and done.stdout.strip() else (
            "Docker is installed but not running: start Docker, then "
            "try again.")
    except (OSError, subprocess.SubprocessError):
        why = "Docker didn't answer: start Docker, then try again."
    with _docker_lock:
        _docker_seen.update(at=time.monotonic(), why=why)
    return why


def missing() -> str:
    """What this computer lacks for the sandbox: "" when it has it."""

    if backend() == "docker":
        return docker_missing()
    if sys.platform == "darwin":
        return "" if shutil.which("sandbox-exec") else (
            "macOS's sandbox-exec is missing.")
    if os.name == "nt":
        return "The sandbox is not available on Windows yet."
    return "" if shutil.which("bwrap") else (
        "The sandbox needs bubblewrap: install the bubblewrap package "
        "(sudo apt install bubblewrap, or your system's equivalent).")


def available() -> bool:
    return not missing()


def writable(folder: Optional[str] = None) -> list[Path]:
    """Where a sandboxed command may write: the folder it runs in, unless
    that is the home folder or the top of the disk, and the temporary
    folders."""

    places: list[Path] = []
    try:
        here = Path(folder or os.getcwd()).resolve()
        home = Path.home().resolve()
    except OSError:
        here, home = None, None
    if here is not None and here != home and here.parent != here and \
            here not in home.parents:
        places.append(here)
    # Named, not created: the system's temp folders, which sandboxed
    # commands may write in like any other program.
    tmp = Path("/tmp")  # nosec B108
    for temp in {tmp, Path(os.environ.get("TMPDIR") or tmp)}:
        try:
            places.append(temp.resolve())
        except OSError:
            pass
    return places


def secrets() -> list[Path]:
    home = Path.home()
    return [home / place for place in SECRET_PLACES
            if (home / place).exists()]


def _quote_sb(path: Path) -> str:
    return '"' + str(path).replace("\\", "\\\\").replace('"', '\\"') + '"'


def mac_profile(folder: Optional[str] = None) -> str:
    """The Seatbelt profile: everything allowed but writes outside the
    working folder and the temporary ones, and any look at secrets."""

    rules = ["(version 1)", "(allow default)", "(deny file-write*)",
             "(allow file-write*"]
    for place in writable(folder):
        rules.append(f"  (subpath {_quote_sb(place)})")
    rules += ['  (subpath "/private/tmp")',
              '  (subpath "/private/var/folders")',
              '  (literal "/dev/null") (literal "/dev/stdout")',
              '  (literal "/dev/stderr") (literal "/dev/tty")',
              '  (regex #"^/dev/fd/"))']
    hidden = secrets()
    if hidden:
        rules.append("(deny file-read* file-write*")
        for place in hidden:
            kind = "subpath" if place.is_dir() else "literal"
            rules.append(f"  ({kind} {_quote_sb(place.resolve())})")
        rules.append(")")
    return "\n".join(rules)


def bwrap_args(folder: Optional[str] = None) -> list[str]:
    """bubblewrap's arguments: the whole disk read-only, the working
    folder and the temporary ones writable, secrets hidden."""

    args = ["bwrap", "--ro-bind", "/", "/", "--dev", "/dev",
            "--proc", "/proc", "--die-with-parent", "--unshare-pid",
            "--new-session"]
    for place in writable(folder):
        args += ["--bind", str(place), str(place)]
    for place in secrets():
        target = str(place.resolve())
        if place.is_dir():
            args += ["--tmpfs", target]
        else:
            args += ["--ro-bind", "/dev/null", target]
    return args


def _mounted(folder: Optional[str] = None) -> Optional[Path]:
    """The folder a Docker sandbox sees: the one it works in, of the
    places it may write; not a temp folder, as the container has its
    own."""

    temps = set()
    for temp in ("/tmp", os.environ.get("TMPDIR") or "/tmp"):  # nosec B108
        with contextlib.suppress(OSError):
            temps.add(Path(temp).resolve())
    return next((p for p in writable(folder) if p not in temps), None)


def _inside(path: PurePath, windows: bool = os.name == "nt") -> str:
    """Where PATH is in the container: the same path, or on Windows the
    same folder written the Linux way (C:\\work\\app is /c/work/app), as a
    Linux container has no drive letters."""

    if not windows:
        return str(path)
    drive = path.drive.rstrip(":").lower()
    parts = list(path.parts[1:])
    if drive and len(drive) == 1:
        parts.insert(0, drive)
    return "/" + "/".join(parts)


def docker_args(folder: Optional[str] = None) -> list[str]:
    """docker run's arguments: a fresh container that is gone after, the
    working folder mounted at the same path and writable, nothing else of
    the computer, the user's own ids where there are any, so files it
    makes are theirs."""

    args = ["docker", "run", "--rm", "-i", "--init",
            "--security-opt", "no-new-privileges",
            "-e", "HOME=/tmp"]
    here = _mounted(folder)
    if here is not None:
        inside = _inside(here)
        args += ["-v", f"{here}:{inside}", "-w", inside]
    if hasattr(os, "getuid") and sys.platform != "darwin":
        args += ["--user", f"{os.getuid()}:{os.getgid()}"]
    return [*args, image()]


def wrap(command: str, folder: Optional[str] = None) -> list[str]:
    """COMMAND, as the argv that runs it in the sandbox. SandboxError
    where there is none."""

    why = missing()
    if why:
        raise SandboxError(why)
    if backend() == "docker":
        return [*docker_args(folder), "/bin/sh", "-c", command]
    if sys.platform == "darwin":
        return ["sandbox-exec", "-p", mac_profile(folder),
                "/bin/sh", "-c", command]
    return [*bwrap_args(folder), "/bin/sh", "-c", command]


def describe(folder: Optional[str] = None) -> str:
    """Where a sandboxed command may write, said for the model."""

    if backend() == "docker":
        here = str(_mounted(folder) or "")
        return ("It ran in a Docker container of " + image() + ": "
                + (f"it could see and write only {here}, "
                   if here else "it could see none of your files, ")
                + "and nothing else of this computer. Tools the image "
                "lacks are not there, even if this computer has them.")
    places = ", ".join(str(p) for p in writable(folder))
    return (f"It ran in the sandbox: it could write only in {places}, "
            "and could not see keys or passwords.")
