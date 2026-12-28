"""Version checking and self-update for Flash CLI.

Flash has no package registry or release tags, so `main`'s version.py is
the single source of truth for "latest" -- this mirrors how the local
version is derived (see pyproject.toml). Update checks must never break or
noticeably delay the CLI, so every network failure here is swallowed and
reported as "unknown" rather than raised.
"""

import glob
import importlib.metadata
import importlib.util
import json
import os
import re
import shutil
import site
import subprocess  # nosec B404
import sys
import sysconfig
import tempfile
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from . import githubget, macapp, netenv
from .version import (
    INSTALL_SCRIPT_PS1_URL,
    INSTALL_SCRIPT_URL,
    REPO,
    REPO_URL,
    VERSION_URL,
    __version__,
)

_VERSION_RE = re.compile(r'__version__\s*=\s*"([^"]+)"')
_TIMEOUT_SECONDS = 3

# A failed update still has to be diagnosable, but pipx and git both
# print pages of progress, and only the end of it says what went wrong.
_MAX_ERROR_LINES = 12

# How long the deferred Windows install waits for flash to close before
# trying anyway. Long enough for a slow exit, short of hanging.
_WAIT_SECONDS = 300

# `pipx install --force` builds the venv again from scratch, so every
# package injected into the old one is gone by the time the update
# finishes. Voice mode is optional, so putting these back never decides
# whether the update succeeded. Kept in step with install.sh,
# install.ps1, and requirements-voice.txt.
VOICE_PACKAGES = ("sounddevice", "vosk", "piper-tts")
# Kokoro's and Phonon's voices' packages and Moonshine listening's, each
# put back too by an update, when it was in.
KOKORO_PACKAGE = "kokoro-onnx"
PHONON_PACKAGE = "ptts"
MOONSHINE_PACKAGE = "moonshine-voice"
# Parakeet listening's, on a Mac with Apple silicon, where it is what
# listens by default: always put in there, as install.sh does.
PARAKEET_PACKAGE = "parakeet-mlx"


def voice_packages() -> list[str]:
    """The voice packages an update puts back: Kokoro's and Moonshine's
    too, when the user had added them, and Parakeet's on a Mac with
    Apple silicon."""

    import importlib.util
    import platform

    packages = list(VOICE_PACKAGES)
    if platform.system() == "Darwin" and platform.machine() == "arm64":
        packages.append(PARAKEET_PACKAGE)
    for module, package in (("kokoro_onnx", KOKORO_PACKAGE),
                            ("ptts", PHONON_PACKAGE),
                            ("moonshine_voice", MOONSHINE_PACKAGE)):
        try:
            if importlib.util.find_spec(module) is not None:
                packages.append(package)
        except (ImportError, ValueError):
            pass
    return packages


_VOICE_FAILED = (
    "Voice packages could not be reinstalled, so voice mode stays "
    "unavailable until you run the installer again."
)


# Which branch Flash was installed from, and at which commit: written by
# the installers and by every update. The dev branch's version number
# doesn't change with each change, so it's kept up to date by commit.
INSTALLED = Path.home() / ".flash" / "install.json"


def installed() -> dict:
    """{"branch", "commit"} as Flash was last installed ("main" when
    nothing says otherwise)."""

    try:
        # utf-8-sig: Windows PowerShell writes a byte-order mark first.
        found = json.loads(INSTALLED.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        found = {}
    if not isinstance(found, dict):
        found = {}
    branch = str(found.get("branch") or "main")
    if not re.fullmatch(r"[A-Za-z0-9._/-]{1,60}", branch):
        branch = "main"
    return {"branch": branch, "commit": str(found.get("commit") or "")}


def record(branch: str, commit: str) -> None:
    try:
        INSTALLED.parent.mkdir(parents=True, exist_ok=True)
        INSTALLED.write_text(json.dumps({"branch": branch, "commit": commit}),
                             encoding="utf-8")
    except OSError:
        pass


# Dev builds: updates follow the dev branch, where changes land before a
# release, instead of releases. Kept in Flash's settings file; until it
# is set either way, it is on for a Flash installed from dev.
DEV_SETTING = "FLASH_DEV_BUILDS"
_ON = ("1", "true", "on", "yes")
_OFF = ("0", "false", "off", "no")
RELEASES = "main"
DEV = "dev"


def dev_builds() -> bool:
    """Whether updates follow the dev branch."""

    said = os.environ.get(DEV_SETTING, "").strip().lower()
    if said in _ON:
        return True
    if said in _OFF:
        return False
    return installed()["branch"] == DEV


def set_dev_builds(on: bool) -> None:
    """Follow the dev branch from now on, or releases."""

    from . import paths
    from .envfile import set_env_var, unset_env_var

    os.environ[DEV_SETTING] = "1" if on else "0"
    # Dev builds switched is dev or releases again, not a picked branch.
    os.environ.pop(BRANCH_SETTING, None)
    try:
        set_env_var(paths.ENV_PATH, DEV_SETTING, os.environ[DEV_SETTING])
        unset_env_var(paths.ENV_PATH, BRANCH_SETTING)
    except OSError:
        pass


# Any branch of Flash's repository to follow instead: picked from the
# ones that exist (Settings, General, Updates, or `/update <branch>`).
# Unset, updates follow dev or releases as Dev builds says.
AUTO_SETTING = "FLASH_AUTO_UPDATE"


def auto_update() -> bool:
    """Opt-in, shared with a long-running headless host."""
    from .notify import _saved

    return _saved(AUTO_SETTING).lower() in _ON


def set_auto_update(on: bool) -> None:
    from . import paths
    from .envfile import set_env_var

    value = "1" if on else "0"
    set_env_var(paths.ENV_PATH, AUTO_SETTING, value)
    os.environ[AUTO_SETTING] = value


def auto_update_reason() -> str:
    """The supported unattended path must be able to exec the new build."""
    if os.name == "nt":
        return "Windows updates need the manual installer handoff."
    target = current_installation()
    if target is None:
        return ("Automatic updates need a user-owned installed Flash "
                "(pipx, uv tool, a virtual environment or pip --user). "
                "Source checkouts and system installations are left alone.")
    return installation_reason(target)


def auto_cli(target: str) -> int:
    if target not in ("status", "on", "off"):
        print("Use flash auto-update status, on or off.")
        return 1
    if target == "on":
        reason = auto_update_reason()
        if reason:
            print(reason)
            return 1
        set_auto_update(True)
    elif target == "off":
        set_auto_update(False)
    print("Automatic updates are " + ("on" if auto_update() else "off") + ".")
    if auto_update():
        print("The standalone host checks for updates, downloads first, "
              "and installs only after ongoing work finishes.")
    return 0


BRANCH_SETTING = "FLASH_UPDATE_BRANCH"
_BRANCH_RE = re.compile(r"[A-Za-z0-9._/-]{1,60}")


def valid_branch(name: str) -> bool:
    """Whether NAME can be a branch to follow: no spaces, no `..`, and
    nothing git would read as an option."""

    return bool(_BRANCH_RE.fullmatch(name or "")) and ".." not in name \
        and not name.startswith(("-", "/", ".")) and not name.endswith(
            ("/", ".", ".lock"))


def picked_branch() -> str:
    """The branch picked to follow, or "" when Dev builds decides."""

    said = os.environ.get(BRANCH_SETTING, "").strip()
    return said if valid_branch(said) else ""


def channel() -> str:
    """The branch updates come from: the one picked, else dev with Dev
    builds on, else main."""

    return picked_branch() or (DEV if dev_builds() else RELEASES)


def set_branch(name: str) -> None:
    """Follow NAME from now on. dev and main also set Dev builds, so the
    switch and the picker always agree."""

    from . import paths
    from .envfile import set_env_var

    name = (name or "").strip()
    if name in ("releases", "release"):
        name = RELEASES
    if not valid_branch(name):
        raise ValueError(f"{name!r} is not a branch name.")
    if name in (DEV, RELEASES):
        set_dev_builds(name == DEV)
        return
    os.environ[BRANCH_SETTING] = name
    try:
        set_env_var(paths.ENV_PATH, BRANCH_SETTING, name)
    except OSError:
        pass


def _api_branches() -> Optional[list[str]]:
    request = urllib.request.Request(  # nosec B310 -- a fixed https URL
        f"https://api.github.com/repos/{REPO}/branches?per_page=100",
        headers={"Accept": "application/vnd.github+json",
                 "User-Agent": "flash-updater"},
    )
    try:
        with urllib.request.urlopen(  # nosec B310
            request, timeout=_TIMEOUT_SECONDS * 2
        ) as response:
            found = json.loads(response.read(400_000) or b"[]")
    except (OSError, ValueError):
        return None
    if not isinstance(found, list):
        return None
    return [str(b.get("name")) for b in found
            if isinstance(b, dict) and b.get("name")]


def order_branches(names: "list[str]") -> list[str]:
    """Releases first, then dev, then the rest by name."""

    kept = sorted({n for n in names if valid_branch(n)},
                  key=lambda n: (n != RELEASES, n != DEV, n.lower()))
    return kept


def remote_branches() -> Optional[list[str]]:
    """Every branch Flash's repository has now, releases and dev first,
    or None when neither git nor GitHub answers."""

    if _which("git"):
        try:
            done = subprocess.run(  # nosec B603 B607
                ["git", "ls-remote", "--heads", REPO_URL],
                capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=15, check=False,
                env=_child_env(),
            )
        except (OSError, subprocess.SubprocessError):
            done = None
        if done is not None and done.returncode == 0:
            names = [line.split("refs/heads/", 1)[1].strip()
                     for line in done.stdout.splitlines()
                     if "refs/heads/" in line]
            if names:
                return order_branches(names)
    found = _api_branches()
    return order_branches(found) if found else None


def _api_commit(branch: str) -> Optional[str]:
    """The newest commit on BRANCH, asked of GitHub's API: no git needed."""

    request = urllib.request.Request(  # nosec B310 -- a fixed https URL
        f"https://api.github.com/repos/{REPO}/commits/{branch}",
        headers={"Accept": "application/vnd.github.sha",
                 "User-Agent": "flash-updater"},
    )
    try:
        with urllib.request.urlopen(  # nosec B310
            request, timeout=_TIMEOUT_SECONDS
        ) as response:
            body = response.read(100).decode("ascii", "replace").strip()
    except (OSError, ValueError):
        return None
    return body if re.fullmatch(r"[0-9a-f]{40}", body) else None


def remote_commit(branch: str) -> Optional[str]:
    """The newest commit on BRANCH of Flash's repository, or None."""

    if not _which("git"):
        return _api_commit(branch)
    try:
        done = subprocess.run(  # nosec B603 B607
            ["git", "ls-remote", REPO_URL, f"refs/heads/{branch}"],
            capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=15, check=False,
            env=_child_env(),
        )
    except (OSError, subprocess.SubprocessError):
        return _api_commit(branch)
    words = done.stdout.split()
    if done.returncode == 0 and words:
        return words[0]
    return _api_commit(branch)


def short(commit: str) -> str:
    return (commit or "")[:7]


def label(branch: str, version: Optional[str] = None,
          commit: str = "") -> str:
    """How a build is named to the user: v0.5.12, or dev 1a2b3c4."""

    if branch == RELEASES:
        return f"v{version}" if version else "the latest release"
    return f"{branch} {short(commit)}".strip()


def status(wanted: Optional[str] = None) -> dict:
    """What is installed, what the channel has, and whether to update.

    `available` is true when the channel has something other than what
    is installed: a newer release, a newer dev commit, or the other
    channel altogether (Dev builds switched on or off). `ok` is false
    when the check could not reach GitHub.
    """

    wanted = wanted or channel()
    have = installed()
    found = {
        "channel": wanted,
        "installed": have,
        "latest": None,
        "commit": None,
        "available": False,
        "switching": have["branch"] != wanted,
        "label": "",
        "ok": False,
    }
    if wanted == RELEASES:
        latest = fetch_latest_version()
        found["latest"] = latest
        if latest is None:
            return found
        found["ok"] = True
        found["label"] = label(RELEASES, latest)
        found["available"] = found["switching"] or is_newer(latest)
        return found
    commit = remote_commit(wanted)
    found["commit"] = commit
    if commit is None:
        return found
    found["ok"] = True
    found["label"] = label(wanted, commit=commit)
    found["available"] = found["switching"] or commit != have["commit"]
    return found


# Where pipx puts itself, and the global `flash` command, when PATH
# doesn't say: an app opened outside a terminal, or a login agent,
# starts with a bare PATH that leaves them all out.
def _bin_dirs() -> list[str]:
    home = Path.home()
    dirs = [str(home / ".local" / "bin")]
    if os.name == "nt":
        for base in (os.environ.get("APPDATA"),
                     os.environ.get("LOCALAPPDATA")):
            if not base:
                continue
            for parts in (("Python", "*", "Scripts"),
                          ("Programs", "Python", "*", "Scripts")):
                dirs += sorted(glob.glob(os.path.join(base, *parts)),
                               reverse=True)
    else:
        dirs += ["/opt/homebrew/bin", "/usr/local/bin",
                 "/home/linuxbrew/.linuxbrew/bin", "/usr/bin"]
    return dirs


def _child_env() -> dict:
    """This environment, with the usual tool folders on PATH, so pipx
    and what it starts are found from an app as from a terminal."""

    env = dict(os.environ)
    have = env.get("PATH", "").split(os.pathsep)
    extra = [d for d in _bin_dirs() if d not in have and os.path.isdir(d)]
    env["PATH"] = os.pathsep.join([p for p in have if p] + extra)
    return env


def _which(name: str) -> Optional[str]:
    """NAME on PATH, or in one of the usual tool folders."""

    return shutil.which(name) or shutil.which(
        name, path=_child_env()["PATH"]
    )


def pipx_command() -> Optional[list[str]]:
    """How to run pipx here: `pipx` on PATH, pipx where it's usually put,
    or a Python with pipx in it. None when there is no pipx at all."""

    if shutil.which("pipx"):
        return ["pipx"]
    exe = "pipx.exe" if os.name == "nt" else "pipx"
    for folder in _bin_dirs():
        found = os.path.join(folder, exe)
        if os.path.isfile(found) and os.access(found, os.X_OK):
            return [found]
    seen = set()
    for name in ("python3", "python", "py"):
        python = _which(name)
        if not python or python in seen:
            continue
        seen.add(python)
        try:
            done = subprocess.run(  # nosec B603
                [python, "-m", "pipx", "--version"], capture_output=True,
                timeout=15, check=False, env=_child_env(),
            )
        except (OSError, subprocess.SubprocessError):
            continue
        if done.returncode == 0:
            return [python, "-m", "pipx"]
    return None


def _pipx_venvs() -> list[Path]:
    """Where pipx keeps its venvs, newest layout first."""

    home = Path.home()
    found = []
    given = os.environ.get("PIPX_HOME")
    if given:
        found.append(Path(given) / "venvs")
    data = os.environ.get("XDG_DATA_HOME")
    if data:
        found.append(Path(data) / "pipx" / "venvs")
    # The current pipx release uses platformdirs on macOS. Older
    # releases used ~/.local/share/pipx or ~/.local/pipx.
    found += [home / "Library" / "Application Support" / "pipx" / "venvs",
              home / ".local" / "share" / "pipx" / "venvs",
              home / ".local" / "pipx" / "venvs",
              home / "pipx" / "venvs"]
    if os.name == "nt" and os.environ.get("LOCALAPPDATA"):
        found.append(Path(os.environ["LOCALAPPDATA"]) / "pipx" / "pipx"
                     / "venvs")
    return found


def global_venv() -> Optional[Path]:
    """The pipx venv the global `flash` command runs from, if any."""

    prefix = Path(sys.prefix)
    # A custom PIPX_HOME need not be exported inside a launched app.
    if (prefix.name == "flash"
            and (prefix / "pipx_metadata.json").is_file()):
        return prefix
    found = [venvs / "flash" for venvs in _pipx_venvs()
             if (venvs / "flash").is_dir()]
    for venv in found:
        if prefix.resolve() == venv.resolve():
            return venv
    return found[0] if found else None


@dataclass(frozen=True)
class InstallTarget:
    """The actual package and interpreter of an installed Flash process."""

    kind: str
    prefix: Path
    package: Path
    python: str


def _owned_writable(path: Path) -> bool:
    """Do not let an unattended update mutate a system or root install."""

    try:
        uid = os.geteuid()
        return (uid != 0 and path.stat().st_uid == uid
                and os.access(path, os.W_OK))
    except (AttributeError, OSError):
        return False


def _user_destination(value: str) -> bool:
    """A pipx-configured destination must stay user-owned even if new."""

    path = Path(value).expanduser()
    if not path.is_absolute():
        return False
    while not path.exists() and path.parent != path:
        path = path.parent
    return _owned_writable(path)


def _inside(path: Path, parent: Path) -> bool:
    return path.resolve().is_relative_to(parent.resolve())


def current_installation() -> Optional[InstallTarget]:
    """Identify the distribution actually imported, not another flash on
    PATH. Only update non-editable packages in a user-owned environment."""

    if os.name == "nt":
        # The established Windows pipx handoff is a separate manual path.
        return None
    try:
        dist = importlib.metadata.distribution("flash")
        package = Path(__file__).resolve().parent
        if package != Path(dist.locate_file("flash")).resolve():
            return None
        origin = json.loads(dist.read_text("direct_url.json") or "{}")
        if not isinstance(origin, dict):
            return None
        directory = origin.get("dir_info", {})
        if isinstance(directory, dict) and directory.get("editable"):
            return None
        prefix = Path(sys.prefix).resolve()
        python = sys.executable
        # Site-packages and the installed distribution itself must be
        # writable by this account, not simply an arbitrary source path.
        if not _owned_writable(package) or not _owned_writable(package.parent):
            return None
        if sys.prefix != sys.base_prefix:
            if (not (prefix / "pyvenv.cfg").is_file()
                    or not _owned_writable(prefix)
                    or not _inside(package, prefix)
                    or not _inside(Path(python).absolute().parent, prefix)):
                return None
            sites = [sysconfig.get_path(k) for k in ("purelib", "platlib")]
            if not any(s and _inside(package, Path(s)) for s in sites):
                return None
            pipx = global_venv()
            if pipx is not None and pipx.resolve() == prefix:
                kind = "pipx"
            elif (prefix / "uv-receipt.toml").is_file():
                kind = "uv tool"
            else:
                kind = "virtual environment"
            return InstallTarget(kind, prefix, package, python)
        # Never write to a base interpreter's ordinary site-packages.
        # A genuine per-user install must be in its enabled user site.
        if site.ENABLE_USER_SITE:
            user = Path(site.getusersitepackages()).resolve()
            base = Path(site.getuserbase()).resolve()
            scripts = base / "bin"
            if (_owned_writable(user) and _owned_writable(base)
                    and _inside(user, base) and _inside(package, user)
                    and (not scripts.exists()
                         or (_owned_writable(scripts)
                             and _inside(scripts, base)))):
                return InstallTarget("pip --user", prefix, package, python)
    except (OSError, ValueError, TypeError, RuntimeError,
            importlib.metadata.PackageNotFoundError):
        pass
    return None


def _pip_available() -> bool:
    try:
        return importlib.util.find_spec("pip") is not None
    except (ImportError, ValueError):
        return False


def installation_reason(target: InstallTarget) -> str:
    """Why this particular installed package cannot safely self-update."""

    if target.kind == "pip --user":
        standard = sysconfig.get_path("stdlib")
        if standard and (Path(standard) / "EXTERNALLY-MANAGED").exists():
            return ("This Python is externally managed. Flash cannot "
                    "change it automatically; use a user-owned virtual "
                    "environment or its installer.")
        if not _pip_available():
            return "This user installation needs its own Python's pip."
    elif (target.kind != "pipx" and not _pip_available()
          and not _which("uv")):
        return "This virtual environment has neither pip nor uv available."
    return ""


def _direct_env() -> dict:
    """Keep network configuration, but never let pip/uv redirect the
    install into a different prefix or a system environment."""

    env = _child_env()
    for key in ("PYTHONPATH", "PYTHONHOME", "PIP_TARGET", "PIP_PREFIX",
                "PIP_ROOT", "PIP_USER", "PIP_BREAK_SYSTEM_PACKAGES",
                "UV_TARGET", "UV_PREFIX", "UV_SYSTEM_PYTHON", "UV_PYTHON",
                "UV_BREAK_SYSTEM_PACKAGES", "VIRTUAL_ENV",
                "PIP_DRY_RUN", "PIP_IGNORE_INSTALLED", "PIP_FORCE_REINSTALL",
                "PIP_REQUIREMENT", "PIP_NO_DEPS", "PIP_EDITABLE",
                "PIP_UPGRADE", "PIP_UPGRADE_STRATEGY", "PIP_PLATFORM",
                "PIP_PYTHON_VERSION", "PIP_IMPLEMENTATION", "PIP_ABI",
                "UV_DRY_RUN", "UV_NO_DEPS", "UV_REINSTALL",
                "UV_REINSTALL_PACKAGE", "UV_UPGRADE", "UV_UPGRADE_PACKAGE"):
        env.pop(key, None)
    # Neither global nor user pip config may silently change the target.
    env["PIP_CONFIG_FILE"] = os.devnull
    return env


def _direct_install(target: InstallTarget, folder: str) -> Optional[list[str]]:
    """Update exactly the current interpreter without recreating its venv.

    Local project paths are explicitly installed even for same-version
    dev builds. Keep compatible dependencies and optional voice packages.
    uv-created environments (including uv tool) often have no pip.
    """

    uv = _which("uv") if target.kind != "pip --user" else None
    if uv and (target.kind == "uv tool" or not _pip_available()):
        return [uv, "pip", "install", "--no-config", "--python",
                target.python, "--reinstall-package", "flash", folder]
    if _pip_available():
        flags = ["--user"] if target.kind == "pip --user" else []
        return [target.python, "-m", "pip", "install", *flags,
                "--upgrade", "--upgrade-strategy", "only-if-needed", folder]
    return None


def running_globally() -> bool:
    """Whether this Flash is the globally installed one (or there is no
    other to tell it from)."""

    if current_installation() is not None:
        return True
    venv = global_venv()
    if venv is None:
        return True
    try:
        return Path(sys.prefix).resolve() == venv.resolve()
    except OSError:
        return True


def restart_command() -> list[str]:
    """What runs the updated Flash: this Python when it is the global
    one, and the global `flash` when this Flash runs from somewhere else
    (a clone), so a restart after an update lands on the new version."""

    here = [sys.executable, "-m", "flash"]
    target = current_installation()
    if target is not None:
        # Avoid picking up another Flash from the working directory.
        return [sys.executable, *(["-P"] if sys.version_info >= (3, 11)
                                  else []), "-m", "flash"]
    if running_globally():
        return here
    venv = global_venv()
    assert venv is not None  # nosec B101 -- running_globally said so
    launcher = venv / ("Scripts/flash.exe" if os.name == "nt"
                       else "bin/flash")
    return [str(launcher)] if launcher.is_file() else here


def _cloned_commit(folder: str) -> str:
    """The commit a fresh clone in FOLDER is at, read from its files."""

    git = os.path.join(folder, ".git")

    def read(*parts: str) -> str:
        with open(os.path.join(git, *parts), encoding="utf-8") as file:
            return file.read()

    try:
        head = read("HEAD").strip()
        if not head.startswith("ref: "):
            return head
        ref = head[5:]
        try:
            return read(*ref.split("/")).strip()
        except OSError:
            pass
        for line in read("packed-refs").splitlines():
            if line.endswith(" " + ref):
                return line.split()[0]
    except OSError:
        pass
    return ""


def _cloned_version(folder: str) -> Optional[str]:
    """The version a fresh clone in FOLDER says it is."""

    try:
        text = Path(folder, "flash", "version.py").read_text(encoding="utf-8")
    except OSError:
        return None
    match = _VERSION_RE.search(text)
    return match.group(1) if match else None


def _parse_version(text: str) -> tuple[int, ...]:
    return tuple(int(part) for part in text.split("."))


def is_newer(latest: str, current: str = __version__) -> bool:
    """True if LATEST is a newer version than CURRENT."""

    try:
        return _parse_version(latest) > _parse_version(current)
    except ValueError:
        return latest != current


def fetch_latest_version() -> Optional[str]:
    """Return the version on the repo's main branch, or None on failure."""

    try:
        with urllib.request.urlopen(  # nosec B310
            VERSION_URL, timeout=_TIMEOUT_SECONDS
        ) as response:
            body = response.read().decode("utf-8", "replace")
    except (OSError, ValueError):
        return None

    match = _VERSION_RE.search(body)
    return match.group(1) if match else None


def check_for_update() -> Optional[str]:
    """What to update to, if there's something: the newer version on
    releases ("0.6.0"), or with Dev builds on, "dev 1a2b3c4"."""

    if channel() == RELEASES:
        latest = fetch_latest_version()
        return latest if latest and is_newer(latest) else None
    # Asked of GitHub's API, with the same short wait as a release
    # check: this runs as Flash starts.
    branch = channel()
    commit = _api_commit(branch)
    have = installed()
    if commit is None or (have["branch"] == branch
                          and commit == have["commit"]):
        return None
    return label(branch, commit=commit)


def _tail(*outputs: str) -> str:
    """The last few meaningful lines of a command that failed."""

    lines = [
        line.rstrip()
        for output in outputs
        for line in (output or "").splitlines()
        if line.strip()
    ]

    return "\n".join(lines[-_MAX_ERROR_LINES:])


def _failed(what: str, code: int, output: str) -> str:
    """Explain a failed step, ending with what the command itself said.

    The message is rendered as Markdown, so the command's own output goes
    in a fenced block; left bare, it would be reflowed into a paragraph.
    """

    detail = _tail(output)

    if not detail:
        return f"{what} (exit code {code})."

    return f"{what} (exit code {code}):\n\n```\n{detail}\n```"


def _stream(
    command: list[str],
    on_output: Optional[Callable[[str], None]] = None,
    env: Optional[dict] = None,
) -> tuple[int, str]:
    """Run `command`, handing each line it prints to `on_output`.

    git and pipx are chatty, and the caller draws a spinner while they
    work. Letting them write straight to the terminal shreds both, so
    their output is read here a line at a time and passed back out to be
    printed through the same console, in order. Returns `(exit code,
    everything it printed)`.
    """

    lines: list[str] = []

    with subprocess.Popen(  # nosec B603
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
        # pipx decorates its output with emoji, which a Windows console's
        # default encoding will not decode.
        encoding="utf-8",
        errors="replace",
        env=env or _child_env(),
    ) as running:
        for raw in running.stdout or ():
            line = raw.rstrip()
            lines.append(line)

            if on_output is not None and line.strip():
                on_output(line)

        code = running.wait()

    return code, "\n".join(lines)


def _voice_commands(pipx: Optional[list[str]] = None) -> list[list[str]]:
    """The two commands that put the voice packages back, in order.

    `inject` leaves a package that is already in the venv at whatever
    version it was, so the forced reinstall behind it is what actually
    moves one. `runpip` hands its arguments straight to pip, which is
    why the subcommand is `install` and not `pip install`.
    """

    packages = voice_packages()
    pipx = pipx or ["pipx"]

    return [
        pipx + ["inject", "flash"] + packages,
        pipx + [
            "runpip", "flash", "install",
            "--upgrade", "--force-reinstall",
        ] + packages,
    ]


def _install_voice(
    on_output: Optional[Callable[[str], None]] = None,
    pipx: Optional[list[str]] = None,
    env: Optional[dict] = None,
) -> bool:
    """Reinstall the voice packages the update wiped. True if they took."""

    for command in _voice_commands(pipx):
        code, _output = _stream(command, on_output,
                                **({"env": env} if env else {}))

        if code != 0:
            return False

    return True


def _quoted(value: str) -> str:
    """A PowerShell single-quoted literal, which only escapes quotes."""

    escaped = value.replace("'", "''")
    return f"'{escaped}'"


def _handoff_command(shell: str, pipx: list[str], tmp_dir: str) -> list[str]:
    """The command that installs the update once flash is gone.

    Waits out flash, gives Windows a moment to release the files,
    installs, then clears the clone away. It keeps its window open on
    failure so the error is still there to read. A wait that times out
    installs anyway, so the worst case is a visible pipx error rather
    than a window that hangs.
    """

    clone = _quoted(tmp_dir)
    packages = " ".join(voice_packages())
    run = "& " + " ".join(_quoted(part) for part in pipx)

    # The reinstall wipes the injected voice packages, and this window is
    # the only thing still running once flash is gone, so they go back
    # here. PowerShell 5.1 has no `&&`, so each step is its own
    # statement, and a voice failure never changes the install's own
    # exit code.
    voice = (
        "if ($code -eq 0) { "
        f"{run} inject flash {packages}; "
        f"{run} runpip flash install --upgrade "
        f"--force-reinstall {packages}; "
        "if ($LASTEXITCODE -ne 0) { "
        "Write-Host 'Voice packages failed to install. "
        "Voice mode stays unavailable.' } }; "
    )

    script = (
        # This process is the venv's python, and pipx replaces that.
        f"try {{ Wait-Process -Id {os.getpid()} -Timeout {_WAIT_SECONDS} "
        "-ErrorAction Stop } catch {}; "
        # `flash.exe` starts that python and outlives it, and any other
        # session holds the same two files open. Waiting by name covers
        # both without having to guess at which process is which.
        "Get-Process -Name flash -ErrorAction SilentlyContinue | "
        f"Wait-Process -Timeout {_WAIT_SECONDS} "
        "-ErrorAction SilentlyContinue; "
        "Start-Sleep -Milliseconds 500; "
        f"{run} install --force {clone}; "
        "$code = $LASTEXITCODE; "
        + voice +
        f"Remove-Item -Recurse -Force {clone} -ErrorAction SilentlyContinue; "
        "if ($code -ne 0) { "
        "Read-Host 'Update failed. Press Enter to close' } "
        "else { Write-Host 'Flash updated. Start flash again.' }"
    )

    return [
        shell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script
    ]


def _detached(command: list[str]) -> None:
    """Start `command` in a console of its own, outliving this process."""

    subprocess.Popen(  # nosec B603
        command,
        creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0),
        close_fds=True,
    )


def _remake_app(pipx: "list[str] | str",
                on_step: Optional[Callable[[str], None]] = None,
                env: Optional[dict] = None) -> bool:
    """The Flash app (flash --shortcut's), made again by the Flash just
    installed, where there is one. On a Mac it is built from that Flash's
    own launcher and runs that Flash: without this an update reaches it
    only once Flash next runs from a terminal, and an app made by another
    copy of Flash (a clone) keeps running that copy and its old code.
    Quiet, and never what decides whether the update worked. True when
    it was made again."""

    from . import launcher

    try:
        if not launcher.place().exists():
            return False
        pipx = [pipx] if isinstance(pipx, str) else list(pipx)
        done = subprocess.run(  # nosec B603 -- pipx, as pipx_command found it
            [*pipx, "environment", "--value", "PIPX_BIN_DIR"],
            capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=30, check=False,
            env=env or _child_env())
        folder = done.stdout.strip() if done.returncode == 0 else ""
        flash = Path(folder or Path.home() / ".local" / "bin") / (
            "flash.exe" if os.name == "nt" else "flash")
        if not flash.is_file():
            return False
        if on_step is not None:
            on_step("Updating the Flash app")
        # Building the app's window can take a few minutes.
        done = subprocess.run(  # nosec B603 -- the Flash just installed
            [str(flash), "--shortcut"],
            capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=900, check=False,
            env=env or _child_env())
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 0


def perform_update(
    on_step: Optional[Callable[[str], None]] = None,
    on_output: Optional[Callable[[str], None]] = None,
    branch: Optional[str] = None,
    before_install: Optional[Callable[[str, str], bool]] = None,
) -> tuple[bool, str]:
    """Reinstall the actual installed Flash, the one the `flash` command runs
    everywhere on this computer, from the latest of BRANCH (the update
    channel unless given: `main` for releases, `dev` with Dev builds on).

    Clone the branch to a temp dir, then install in this user-owned
    environment. The existing pipx path mirrors install.sh: `pipx install
    --force` it, then put the voice packages that reinstall wiped back
    in. pipx is found off PATH too, so this works from an app opened
    outside a terminal. Returns (success, message).

    `on_step` is called with a short label before each step, and
    `on_output` with every line git and pipx print, so the caller can
    show the log as it happens instead of letting those commands write
    over its spinner.
    """

    def step(label: str) -> None:
        if on_step is not None:
            on_step(label)

    git = _which("git")
    if not git:
        return False, "git is required to update but was not found."

    if os.name != "nt" and os.geteuid() == 0:
        return False, "Flash will not update software as root."
    target = current_installation()
    if before_install is not None and target is None:
        return False, auto_update_reason() or "No supported installation."
    reason = installation_reason(target) if target is not None else ""
    if reason:
        return False, reason

    pipx = (pipx_command() if target is None or target.kind == "pipx"
            else None)
    pipx_env = None
    if pipx and target is not None and target.kind == "pipx":
        home = target.prefix.parent.parent
        bin_dir = os.environ.get("PIPX_BIN_DIR", "")
        if not (_owned_writable(home)
                and _owned_writable(target.prefix.parent)
                and (not bin_dir or _user_destination(bin_dir))):
            pipx = None
        else:
            pipx_env = _direct_env()
            pipx_env["PIPX_HOME"] = str(home)

    if pipx and target is None and os.name != "nt":
        existing = global_venv()
        if existing is not None and not _owned_writable(existing):
            return False, "The installed pipx environment is not user-owned."
        for name in ("PIPX_HOME", "PIPX_BIN_DIR"):
            value = os.environ.get(name, "")
            if value and not _user_destination(value):
                return False, f"{name} is not a user-owned destination."
    direct = target is not None and pipx is None
    if direct and _direct_install(target, ".") is None:
        return False, ("The current installation has no supported installer "
                       "(pip or uv); no files were changed.")
    if not direct and pipx is None:
        if os.name == "nt":
            reinstall = f"irm {INSTALL_SCRIPT_PS1_URL} | iex"
        else:
            reinstall = f"curl -fsSL {INSTALL_SCRIPT_URL} | bash"
        return False, (
            "This copy cannot update itself. A source checkout is left alone. "
            f"To use the standard installer:\n\n```\n{reinstall}\n```"
        )

    tmp_dir = tempfile.mkdtemp(prefix="flash-update-")
    # Windows hands the clone off to a second process, which needs it to
    # still be there long after this function has returned.
    keep_clone = False

    try:
        step("Downloading the latest version")
        branch = branch or channel()
        clone = ["clone", "--depth", "1", "--branch", branch, REPO_URL]
        code, output = _stream(["git", *clone, tmp_dir], on_output)
        if code and macapp.inside() and macapp.github_dns_failed(output):
            # Same download, branch and app permissions, but a different
            # Git build may use a different DNS resolver.
            for other in macapp.alternate_git(git):
                shutil.rmtree(tmp_dir, ignore_errors=True)
                tmp_dir = tempfile.mkdtemp(prefix="flash-update-")
                if on_output is not None:
                    on_output(f"GitHub lookup failed. Retrying with {other}.")
                try:
                    code, output = _stream([other, *clone, tmp_dir], on_output)
                except (FileNotFoundError, PermissionError):
                    continue
                if not code or not macapp.github_dns_failed(output):
                    break
        commit = ""
        terminal = (netenv.like_terminal(_child_env())
                    if code and githubget.git_lookup_failed(output)
                    else None)
        if terminal is not None:
            # Flash.app has none of what the login shell sets up (a
            # proxy, say), which is why the same clone works in Terminal.
            shutil.rmtree(tmp_dir, ignore_errors=True)
            tmp_dir = tempfile.mkdtemp(prefix="flash-update-")
            if on_output is not None:
                on_output("GitHub lookup failed. Retrying with your "
                          "shell's network settings.")
            code, output = _stream(["git", *clone, tmp_dir], on_output,
                                   env=terminal)
        if code and githubget.git_lookup_failed(output):
            # git could not find GitHub at all, as when Flash.app starts
            # it, while Flash itself is online: the same branch comes
            # over Flash's own connection instead.
            shutil.rmtree(tmp_dir, ignore_errors=True)
            tmp_dir = tempfile.mkdtemp(prefix="flash-update-")
            if on_output is not None:
                on_output("git could not look GitHub up. Downloading over "
                          "Flash's own connection instead.")
            try:
                commit = githubget.commit(REPO, branch)
                githubget.download(REPO, commit, Path(tmp_dir))
                code = 0
            except githubget.DownloadError as exc:
                commit = ""
                output += (f"\nFlash's own download failed too: {exc}. "
                           + netenv.report())
        if code:
            message = _failed("Could not download the update", code, output)
            if macapp.inside() and macapp.github_dns_failed(output):
                message += "\n\nTry running the update from Terminal."
            return False, message
        commit = commit or _cloned_commit(tmp_dir)
        got = label(branch, _cloned_version(tmp_dir), commit)
        # Automatic updates keep the source downloaded without altering
        # the running installation; wait for a safe maintenance window.
        if before_install is not None and not before_install(branch, commit):
            return False, "Automatic update deferred; no install was started."

        if target is not None and current_installation() != target:
            return False, ("Automatic update deferred; no install was "
                           "started. The installation changed.")
        if direct:
            assert target is not None  # nosec B101
            command = _direct_install(target, tmp_dir)
            if command is None:
                return False, ("The current installation has no supported "
                               "installer; no files were changed.")
            step(f"Installing in this {target.kind}")
            code, output = _stream(command, on_output, env=_direct_env())
            if code != 0:
                return False, _failed("Could not install the update",
                                      code, output)
            record(branch, commit)
            # Unlike a rebuilt pipx venv, optional voice packages and the
            # app/CLI launcher remain at the same interpreter path.
            return True, (f"Flash updated to {got} in this {target.kind}. "
                          "Restart flash to use the new version.")

        # Windows locks every running executable, and reinstalling means
        # deleting two of them: the venv's python, which is this very
        # process, and flash's own launcher. pipx cannot do that from
        # here at all -- neither uninstall nor `install --force` -- so
        # the install waits for flash to exit and runs on its own.
        if os.name == "nt":
            shell = shutil.which("powershell") or shutil.which("pwsh")

            if shell is None:
                return False, (
                    "PowerShell is needed to finish an update on Windows "
                    "but was not found. Reinstall with this command "
                    f"instead:\n\n```\nirm {INSTALL_SCRIPT_PS1_URL} | "
                    "iex\n```"
                )

            step("Scheduling the install")
            _detached(_handoff_command(shell, pipx, tmp_dir))
            keep_clone = True
            record(branch, commit)

            return True, (
                f"Flash ({got}) will finish installing for the whole "
                "computer in a window of its own as soon as you quit "
                "this one. Windows will not let it replace flash while "
                "flash is running."
            )

        # `--force` reinstalls over whatever is already there, which is
        # why this never uninstalls first: on Windows that would mean
        # deleting the running executable, and everywhere else it is
        # simply a step that buys nothing.
        step("Installing")
        code, output = _stream(
            pipx + ["install", "--force", tmp_dir],
            on_output, **({"env": pipx_env} if pipx_env else {}),
        )
        if code != 0:
            return False, _failed(
                "Could not install the update", code, output
            )
        record(branch, commit)
        if pipx_env:
            _remake_app(pipx, step, pipx_env)
        else:
            _remake_app(pipx, step)

        # The reinstall took the injected voice packages with it. Voice
        # is optional, so this reports and moves on rather than calling
        # a working update a failure.
        step("Restoring voice mode")

        done = (f"Flash updated to {got}, for the flash command "
                "everywhere on this computer. Restart flash to use the "
                "new version.")
        if not (_install_voice(on_output, pipx, pipx_env)
                if pipx_env else _install_voice(on_output, pipx)):
            return True, f"{done} {_VOICE_FAILED}"
        return True, done
    except OSError as exc:
        return False, f"Update failed: {exc}"
    finally:
        if not keep_clone:
            shutil.rmtree(tmp_dir, ignore_errors=True)
