"""Installing and upgrading the programs Flash works with, from Settings.

Ollama runs models on this computer, and Docker runs the sandbox's
containers. Neither is a Python package, so the page's Install and
Upgrade buttons run fixed recipes for them, chosen by system: brew
on a Mac that has it (else the app, downloaded into Applications), the
makers' own scripts on Linux, winget on Windows. Every line goes to the
same log as a package install, and only one runs at a time.

Installing Ollama over an existing one is refused: a reinstall can wipe
the models already on the machine, so an Ollama that is here only gets
Upgrade. Docker Desktop shows its own terms the first time it opens,
for the person to read and accept there.
"""

import os
import platform
import re
import shutil
import subprocess  # nosec B404
from collections.abc import Callable
from typing import Optional

from .installer import InstallError

TOOLS = ("ollama", "docker")
ACTIONS = ("install", "upgrade")
NAMES = {"ollama": "Ollama", "docker": "Docker"}
VERSION_SECONDS = 10

OLLAMA_MAC_ZIP = "https://ollama.com/download/Ollama-darwin.zip"
OLLAMA_SCRIPT = "https://ollama.com/install.sh"
DOCKER_SCRIPT = "https://get.docker.com"
DOCKER_MAC_DMG = "https://desktop.docker.com/mac/main/{arch}/Docker.dmg"
DOCKER_APT = ("docker-ce docker-ce-cli containerd.io docker-buildx-plugin "
              "docker-compose-plugin")


def _sh(script: str) -> list[str]:
    return ["/bin/sh", "-c", script]


def _quit(app: str) -> str:
    """Shell that quits the Mac app APP if it is open, and waits for it,
    so its copy in Applications can be replaced."""

    return (f'osascript -e \'quit app "{app}"\' >/dev/null 2>&1 || true; '
            f'for i in 1 2 3 4 5 6 7 8 9 10; do pgrep -xq "{app}" || break; '
            'sleep 1; done; ')


def _swap_in(app: str) -> str:
    """Shell that puts "$t/new.app" in Applications as APP, quitting and
    moving aside the one there first, and putting that back if the new
    one cannot go in, so a failed upgrade never leaves no app."""

    path = f"/Applications/{app}.app"
    return (
        _quit(app)
        + f'if [ -e "{path}" ]; then mv "{path}" "$t/old.app"; fi; '
        f'if mv "$t/new.app" "{path}"; then rm -rf "$t"; else '
        f'if [ -e "$t/old.app" ]; then mv "$t/old.app" "{path}"; fi; '
        'exit 1; fi; '
        f'open -a "{path}"'
    )


def _mac_app_from_zip(url: str, app: str) -> list[str]:
    """Download URL, a zipped APP, into Applications, then open it. An
    APP that is there is quit and replaced: an upgrade."""

    return _sh(
        'set -e; t="$(mktemp -d)"; '
        f'curl -fL --progress-bar -o "$t/app.zip" "{url}"; '
        'ditto -xk "$t/app.zip" "$t/unzipped"; '
        f'mv "$t/unzipped/{app}.app" "$t/new.app"; '
        + _swap_in(app)
    )


def _mac_docker_dmg(arch: str) -> list[str]:
    """Docker Desktop's disk image for ARCH, copied into Applications and
    opened, where it asks for its terms itself. A Docker that is there is
    quit and replaced: its containers, images and settings are kept
    outside the app, so they stay."""

    url = DOCKER_MAC_DMG.format(arch=arch)
    return _sh(
        'set -e; t="$(mktemp -d)"; '
        f'curl -fL --progress-bar -o "$t/Docker.dmg" "{url}"; '
        'hdiutil attach -nobrowse -quiet -mountpoint "$t/mnt" '
        '"$t/Docker.dmg"; '
        'ditto "$t/mnt/Docker.app" "$t/new.app"; '
        'hdiutil detach -quiet "$t/mnt"; '
        + _swap_in("Docker")
    )


# What brew may have installed each as: (formulae, casks).
BREW_NAMES = {"ollama": (("ollama",), ("ollama-app", "ollama")),
              "docker": ((), ("docker-desktop", "docker"))}
# brew's own update and hints fill the log with lines about other
# things: off for these runs.
QUIET_BREW = {"HOMEBREW_NO_AUTO_UPDATE": "1", "HOMEBREW_NO_ENV_HINTS": "1",
              "HOMEBREW_NO_INSTALL_CLEANUP": "1"}


def _brew_has(brew: str, cask: bool, name: str) -> bool:
    """Whether brew installed NAME (a cask, or a formula)."""

    try:
        done = subprocess.run(  # nosec B603 -- brew, fixed arguments
            [brew, "list", "--cask" if cask else "--formula", name],
            capture_output=True, timeout=VERSION_SECONDS * 3,
            stdin=subprocess.DEVNULL, env={**os.environ, **QUIET_BREW},
            check=False)
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 0


def brew_owner(tool: str, brew: Optional[str],
               has: Callable[[str, bool, str], bool] = _brew_has,
               ) -> Optional[list[str]]:
    """How brew knows TOOL when it installed it: ["--cask", name] or
    [name]. None when brew did not install it, as with an app downloaded
    from its maker."""

    if not brew:
        return None
    formulae, casks = BREW_NAMES[tool]
    for name in casks:
        if has(brew, True, name):
            return ["--cask", name]
    for name in formulae:
        if has(brew, False, name):
            return [name]
    return None


def _winget(verb: str, package: str) -> list[str]:
    return ["winget", verb, "-e", "--id", package,
            "--accept-source-agreements", "--accept-package-agreements"]


def steps(
    tool: str, action: str, system: Optional[str] = None,
    which: Callable[[str], Optional[str]] = shutil.which,
    machine: Optional[str] = None,
    has: Callable[[str, bool, str], bool] = _brew_has,
) -> list[list[str]]:
    """The commands that do ACTION (install or upgrade) for TOOL here,
    in order. InstallError when that cannot be done on this system.

    On a Mac, an upgrade goes the way the tool came: through brew when
    brew installed it, else as its maker's app, replaced with the newest
    one. HAS stands in for asking brew, for tests."""

    tool = str(tool or "").strip().lower()
    action = str(action or "").strip().lower()
    if tool not in TOOLS:
        raise InstallError(f"{tool!r} is not something Flash installs.")
    if action not in ACTIONS:
        raise InstallError("Say install or upgrade.")
    system = system or platform.system()
    machine = (machine or platform.machine()).lower()
    brew = which("brew")
    owner = brew_owner(tool, brew, has) \
        if system == "Darwin" and action == "upgrade" else None
    if owner:
        return [[brew, "upgrade", *owner]]
    if tool == "ollama":
        if system == "Darwin":
            if brew and action == "install":
                return [[brew, "install", "ollama"]]
            return [_mac_app_from_zip(OLLAMA_MAC_ZIP, "Ollama")]
        if system == "Linux":
            if not which("curl"):
                raise InstallError("Installing Ollama here needs curl.")
            # The maker's script installs and upgrades alike, and keeps
            # the models.
            return [_sh(f"curl -fsSL {OLLAMA_SCRIPT} | sh")]
        if system == "Windows":
            if not which("winget"):
                raise InstallError("Installing Ollama here needs winget. "
                                   "Get Ollama from ollama.com instead.")
            return [_winget(action, "Ollama.Ollama")]
    if tool == "docker":
        if system == "Darwin":
            if brew and action == "install":
                return [_sh(f'"{brew}" install --cask docker-desktop || '
                            f'"{brew}" install --cask docker')]
            arch = "arm64" if machine in ("arm64", "aarch64") else "amd64"
            return [_mac_docker_dmg(arch)]
        if system == "Linux":
            if not which("curl"):
                raise InstallError("Installing Docker here needs curl.")
            if action == "upgrade" and which("apt-get"):
                return [["sudo", "-n", "apt-get", "update"],
                        ["sudo", "-n", "apt-get", "install",
                         "--only-upgrade", "-y", *DOCKER_APT.split()]]
            # Docker's script needs root: sudo -n stops at once, with a
            # line saying so, where it would ask for a password.
            return [_sh(f"curl -fsSL {DOCKER_SCRIPT} | sudo -n sh")]
        if system == "Windows":
            if not which("winget"):
                raise InstallError("Installing Docker here needs winget. "
                                   "Get Docker Desktop from docker.com "
                                   "instead.")
            return [_winget(action, "Docker.DockerDesktop")]
    raise InstallError(f"Flash can't {action} {NAMES[tool]} on {system}.")


def _command(tool: str,
             which: Callable[[str], Optional[str]]) -> Optional[str]:
    found = which(tool)
    if found:
        return found
    if platform.system() == "Darwin":
        inside = {"ollama": "/Applications/Ollama.app/Contents/Resources/"
                            "ollama",
                  "docker": "/Applications/Docker.app/Contents/Resources/"
                            "bin/docker"}[tool]
        if os.path.exists(inside):
            return inside
    return None


def version(tool: str, which: Callable[[str], Optional[str]] = shutil.which,
            run: Callable = subprocess.run) -> Optional[str]:
    """TOOL's version here, or None when it is not installed. "" when it
    is here but would not say."""

    found = _command(tool, which)
    if not found:
        return None
    try:
        said = run([found, "--version"], capture_output=True, text=True,
                   timeout=VERSION_SECONDS, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return ""
    text = f"{said.stdout or ''} {said.stderr or ''}"
    match = re.search(r"\d+\.\d+(?:\.\d+)?", text)
    return match.group(0) if match else ""


def env() -> dict:
    """What these runs add to the environment."""

    return dict(QUIET_BREW)


def outcome(tool: str, action: str) -> tuple[str, str]:
    """The log's last line when ACTION on TOOL worked, and when not. A
    failed upgrade leaves the one that was there."""

    name = NAMES.get(tool, tool)
    if action == "upgrade":
        return (f"Upgraded {name}.",
                f"{name} was not upgraded. The one you have is still "
                "installed.")
    return f"Installed {name}.", f"{name} was not installed."


def status(which: Callable[[str], Optional[str]] = shutil.which,
           run: Callable = subprocess.run) -> list[dict]:
    """Each tool: whether it is here, its version, and what can be done
    for it on this system."""

    out = []
    for tool in TOOLS:
        have = version(tool, which, run)
        can = []
        for action in ACTIONS:
            try:
                # Which way an upgrade goes is asked of brew only when
                # it runs.
                steps(tool, action, which=which,
                      has=lambda *_: False)
            except InstallError:
                continue
            can.append(action)
        out.append({"tool": tool, "name": NAMES[tool],
                    "installed": have is not None, "version": have or "",
                    "can": can})
    return out


def check(tool: str, action: str,
          which: Callable[[str], Optional[str]] = shutil.which) -> None:
    """Refuse an install over what is here, and an upgrade of what is
    not."""

    here = _command(tool, which) is not None
    if action == "install" and here:
        raise InstallError(f"{NAMES.get(tool, tool)} is installed already: "
                           "upgrade it instead.")
    if action == "upgrade" and not here:
        raise InstallError(f"{NAMES.get(tool, tool)} isn't installed yet.")
