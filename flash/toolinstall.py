"""Installing, upgrading and removing the programs Flash works with.

Ollama and llama.cpp run models on this computer, and Docker runs the
sandbox's containers and Home Assistant. None is a Python package, so
the page's buttons run fixed recipes for them, chosen by system: brew on
a Mac that has it (else the app, downloaded into Applications), the
makers' own scripts on Linux, winget on Windows. llama.cpp's own build,
from its releases, goes in ~/.flash/programs where nothing else brings
it. Every line goes to the same log as a package install, and only one
runs at a time.

Installing Ollama over an existing one is refused: a reinstall can wipe
the models already on the machine, so an Ollama that is here only gets
Upgrade. Docker Desktop shows its own terms the first time it opens,
for the person to read and accept there.

Removing goes the way the copy that is here came (find_copy), whoever
put it here: through brew, winget or the system's packages when they
own it, else by taking away what its maker's installer put in. A copy
that came some other way is left alone, and the person is told where it
is. What was made with a program stays unless they ask for it to go:
downloaded models, and Docker's containers, images and volumes. Docker
Desktop's own uninstaller on Windows always deletes those, so there
removing it needs that yes too.
"""

import json
import os
import platform
import re
import shlex
import shutil
import subprocess  # nosec B404
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from . import githubget, llamaserver, paths
from .installer import Command, Installer, InstallError, Job, Step

TOOLS = ("ollama", "llamacpp", "docker")
ACTIONS = ("install", "upgrade", "remove")
NAMES = {"ollama": "Ollama", "llamacpp": "llama.cpp", "docker": "Docker"}
# What the person may also have called it.
ALIASES = {"llama.cpp": "llamacpp", "llama-cpp": "llamacpp"}
SITES = {"ollama": "ollama.com", "llamacpp": "github.com/ggml-org/llama.cpp",
         "docker": "docker.com"}
# What each keeps that its removal leaves, unless it is asked to go too.
DATA = {"ollama": "downloaded models", "llamacpp": "downloaded models",
        "docker": "containers, images and volumes"}
VERSION_SECONDS = 10

OLLAMA_MAC_ZIP = "https://ollama.com/download/Ollama-darwin.zip"
OLLAMA_SCRIPT = "https://ollama.com/install.sh"
DOCKER_SCRIPT = "https://get.docker.com"
DOCKER_MAC_DMG = "https://desktop.docker.com/mac/main/{arch}/Docker.dmg"
DOCKER_APT = ("docker-ce docker-ce-cli containerd.io docker-buildx-plugin "
              "docker-compose-plugin")
LLAMACPP_REPO = "ggml-org/llama.cpp"
WINGET = {"ollama": "Ollama.Ollama", "llamacpp": "ggml.llamacpp",
          "docker": "Docker.DockerDesktop"}
# Docker's packages, its maker's and the systems' own. Only those that
# are here are removed.
DOCKER_PACKAGES = (
    "docker-desktop", "docker-ce", "docker-ce-cli",
    "docker-ce-rootless-extras", "docker-buildx-plugin",
    "docker-compose-plugin", "docker-model-plugin", "containerd.io",
    "docker.io", "docker-cli", "docker-buildx", "docker-compose-v2",
    "moby-engine", "moby-cli", "docker")
# Set for a run in a terminal, where sudo can ask for the password.
TERMINAL = "FLASH_TERMINAL"


def _sh(script: str) -> list[str]:
    return ["/bin/sh", "-c", script]


# Runs $1 as root: at once when it can, else asking for the password in
# the terminal or the system's own window. $2 is what to run in a
# terminal when neither can ask.
_AS_ROOT = """\
if [ "$(id -u)" -eq 0 ]; then exec /bin/sh -c "$1"; fi
if sudo -n true 2>/dev/null; then exec sudo -n /bin/sh -c "$1"; fi
if [ -n "${FLASH_TERMINAL:-}" ]; then exec sudo /bin/sh -c "$1"; fi
if command -v pkexec >/dev/null 2>&1 && \\
    [ -n "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ]; then
    exec pkexec /bin/sh -c "$1"
fi
echo "This needs your password, and Flash can't ask for it here."
echo "Run this in a terminal instead: $2"
exit 1
"""


def as_root(script: str, instead: str) -> list[str]:
    """SCRIPT, a fixed shell script, run as root. INSTEAD is the command
    to run in a terminal when nothing here can ask for the password."""

    return Command(["/bin/sh", "-c", _AS_ROOT, "flash", script, instead],
                   f"sudo sh -c {shlex.quote(script)}")


def _run_script(url: str) -> str:
    """Shell that downloads a maker's install script whole, then runs
    it: a download cut short never runs half of one."""

    return (f't="$(mktemp)" && curl -fsSL {url} -o "$t" && sh "$t"; '
            's=$?; rm -f "$t"; exit $s')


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
              "llamacpp": (("llama.cpp",), ()),
              "docker": ((), ("docker-desktop", "docker"))}
# brew's own update and hints fill the log with lines about other
# things: off for these runs.
QUIET_BREW = {"HOMEBREW_NO_AUTO_UPDATE": "1", "HOMEBREW_NO_ENV_HINTS": "1",
              "HOMEBREW_NO_INSTALL_CLEANUP": "1",
              # Removing one thing never removes others with it.
              "HOMEBREW_NO_AUTOREMOVE": "1"}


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


def tool_named(given: Any) -> str:
    """The tool GIVEN names, or InstallError."""

    tool = str(given or "").strip().lower()
    tool = ALIASES.get(tool, tool)
    if tool not in TOOLS:
        raise InstallError(f"{tool!r} is not something Flash installs.")
    return tool


def _brew(which: Callable[[str], Optional[str]]) -> Optional[str]:
    """brew, also for a Flash started from the Dock, whose PATH lacks
    it."""

    found = which("brew")
    if found or which is not shutil.which:
        return found
    for place in ("/opt/homebrew/bin/brew", "/usr/local/bin/brew",
                  "/home/linuxbrew/.linuxbrew/bin/brew"):
        if os.access(place, os.X_OK):
            return place
    return None


def steps(
    tool: str, action: str, system: Optional[str] = None,
    which: Callable[[str], Optional[str]] = shutil.which,
    machine: Optional[str] = None,
    has: Callable[[str, bool, str], bool] = _brew_has,
) -> list[Step]:
    """The steps that do ACTION (install or upgrade) for TOOL here, in
    order. InstallError when that cannot be done on this system.

    On a Mac, an upgrade goes the way the tool came: through brew when
    brew installed it, else as its maker's app, replaced with the newest
    one. HAS stands in for asking brew, for tests."""

    tool = tool_named(tool)
    action = str(action or "").strip().lower()
    if action not in ("install", "upgrade"):
        raise InstallError("Say install or upgrade.")
    system = system or platform.system()
    machine = (machine or platform.machine()).lower()
    brew = _brew(which)
    if tool == "llamacpp":
        return _llamacpp_steps(action, system, machine, brew, which, has)
    owner = brew_owner(tool, brew, has) \
        if system == "Darwin" and action == "upgrade" else None
    if owner:
        return [[brew, "upgrade", *owner]]
    terminal = f"flash setup {tool}"
    if tool == "ollama":
        if system == "Darwin":
            if brew and action == "install":
                # Running, now and after a restart, so Flash finds it.
                return [[brew, "install", "ollama"],
                        _sh(f'"{brew}" services start ollama || true')]
            return [_mac_app_from_zip(OLLAMA_MAC_ZIP, "Ollama")]
        if system == "Linux":
            if not which("curl"):
                raise InstallError("Installing Ollama here needs curl.")
            # The maker's script installs and upgrades alike, and keeps
            # the models.
            return [as_root(_run_script(OLLAMA_SCRIPT), terminal
                            if action == "install" else
                            f"curl -fsSL {OLLAMA_SCRIPT} | sh")]
    if tool == "docker":
        if system == "Darwin":
            if brew and action == "install":
                # Opened, as the downloaded app is, to show its terms.
                return [_sh(f'"{brew}" install --cask docker-desktop || '
                            f'"{brew}" install --cask docker'),
                        _sh("open -a Docker || true")]
            arch = "arm64" if machine in ("arm64", "aarch64") else "amd64"
            return [_mac_docker_dmg(arch)]
        if system == "Linux":
            if not which("curl"):
                raise InstallError("Installing Docker here needs curl.")
            if action == "upgrade" and which("apt-get"):
                return [as_root("apt-get update && apt-get install "
                                f"--only-upgrade -y {DOCKER_APT}",
                                "sudo apt-get install --only-upgrade "
                                + DOCKER_APT)]
            return [as_root(_run_script(DOCKER_SCRIPT), terminal
                            if action == "install" else
                            f"curl -fsSL {DOCKER_SCRIPT} | sudo sh")]
    if system == "Windows":
        return [_winget_step(tool, action, which)]
    raise InstallError(f"Flash can't {action} {NAMES[tool]} on {system}.")


def _winget_step(tool: str, action: str,
                 which: Callable[[str], Optional[str]]) -> list[str]:
    if not which("winget"):
        raise InstallError(f"Installing {NAMES[tool]} here needs winget. "
                           f"Get it from {SITES[tool]} instead.")
    return _winget(action, WINGET[tool])


def _llamacpp_steps(action: str, system: str, machine: str,
                    brew: Optional[str],
                    which: Callable[[str], Optional[str]],
                    has: Callable[[str, bool, str], bool]) -> list[Step]:
    """llama.cpp: brew's or winget's, else its makers' own build, kept in
    a folder of Flash's own."""

    if system == "Windows":
        return [_winget_step("llamacpp", action, which)]
    if system not in ("Darwin", "Linux"):
        raise InstallError(f"Flash can't {action} llama.cpp on {system}.")
    if action == "upgrade" and not own_llamacpp().exists():
        if not brew_owner("llamacpp", brew, has):
            raise InstallError("Flash didn't put this llama.cpp here, so it "
                               "is upgraded the way it was installed.")
        return [[str(brew), "upgrade", "llama.cpp"]]
    if brew and action == "install":
        return [[brew, "install", "llama.cpp"]]
    asset = _llamacpp_asset(system, machine)
    return [Job("Getting llama.cpp's newest build",
                lambda say, run: fetch_llamacpp(asset, say))]


# llama.cpp's own build, in a folder of Flash's own -----------------------


def own_llamacpp() -> Path:
    """Where Flash keeps a llama.cpp it downloaded itself."""

    return paths.FLASH_DIR / "programs" / "llama.cpp"


def _llamacpp_asset(system: str, machine: str) -> str:
    """The pattern of the release file for this computer."""

    arch = {"x86_64": "x64", "amd64": "x64", "arm64": "arm64",
            "aarch64": "arm64"}.get(machine)
    if arch is None:
        raise InstallError(f"llama.cpp has no ready build for {machine}. "
                           f"See {SITES['llamacpp']}.")
    return (r"llama-b\d+-bin-"
            + ("macos" if system == "Darwin" else "ubuntu")
            + f"-{arch}" + r"\.tar\.gz")


def fetch_llamacpp(asset: str, say: Callable[[str], None]) -> None:
    """Download the newest llama.cpp build named like ASSET, check that
    it runs here, then put it in place of any Flash had."""

    place = own_llamacpp()
    work = place.with_name("llama.cpp-new")
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    try:
        found = githubget.release_file(LLAMACPP_REPO, asset)
        say(f"Downloading {found['name']}"
            + (f" ({_size(found['size'])})" if found["size"] else ""))
        archive = work / "archive.tar.gz"
        githubget.fetch_file(found, archive)
        (work / "files").mkdir()
        githubget.unpack(archive, work / "files")
        server = next((p for p in sorted((work / "files").rglob(
            llamaserver.PROGRAM)) if p.is_file()), None)
        if server is None:
            raise InstallError("The download has no llama-server in it.")
        said = subprocess.run(  # nosec B603 -- what was just unpacked
            [str(server), "--version"], capture_output=True, text=True,
            encoding="utf-8",
            errors="replace", timeout=60, stdin=subprocess.DEVNULL,
            check=False)
        if said.returncode != 0:
            why = (said.stderr or said.stdout or "").strip()[-400:]
            raise InstallError("llama.cpp's build doesn't run on this "
                               f"computer: {why or 'it gave no reason'}")
        llamaserver.stop()
        old = place.with_name("llama.cpp-old")
        shutil.rmtree(old, ignore_errors=True)
        if place.exists():
            place.rename(old)
        # Its libraries sit beside it: the folder it is in goes whole.
        server.parent.rename(place)
        shutil.rmtree(old, ignore_errors=True)
        say(f"llama.cpp {found['tag']} is in {place}")
    except githubget.DownloadError as exc:
        raise InstallError(f"Couldn't get llama.cpp: {exc}.") from None
    except (OSError, subprocess.SubprocessError) as exc:
        raise InstallError(f"Couldn't put llama.cpp in: {exc}") from None
    finally:
        shutil.rmtree(work, ignore_errors=True)


# What is here, and how it came -------------------------------------------


def _command(tool: str,
             which: Callable[[str], Optional[str]]) -> Optional[str]:
    """Where TOOL's program is, also where a PATH read before it was
    installed doesn't reach; None when it is not here."""

    if tool == "llamacpp":
        if which is shutil.which:
            return llamaserver.program() or None
        return which(llamaserver.PROGRAM)
    found = which(tool)
    if found:
        return found
    if which is not shutil.which and platform.system() == "Windows":
        return None
    places = {
        "Darwin": {"ollama": ("/Applications/Ollama.app/Contents/Resources/"
                              "ollama", "/opt/homebrew/bin/ollama",
                              "/usr/local/bin/ollama"),
                   "docker": ("/Applications/Docker.app/Contents/Resources/"
                              "bin/docker",)},
        "Windows": {"ollama": (r"%LOCALAPPDATA%\Programs\Ollama\ollama.exe",),
                    "docker": (r"%ProgramFiles%\Docker\Docker\resources"
                               r"\bin\docker.exe",)},
    }.get(platform.system(), {}).get(tool, ())
    for place in places:
        place = os.path.expandvars(place)
        if os.path.exists(place):
            return place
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
                   encoding="utf-8", errors="replace",
                   timeout=VERSION_SECONDS, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return ""
    text = f"{said.stdout or ''} {said.stderr or ''}"
    if tool == "llamacpp":
        # Its versions are build numbers: "version: 6729 (3a1b2c)".
        match = re.search(r"version:\s*(\d+)", text)
        return f"b{match.group(1)}" if match else ""
    match = re.search(r"\d+\.\d+(?:\.\d+)?", text)
    return match.group(0) if match else ""


ASKPASS = """\
#!/bin/sh
exec /usr/bin/osascript -e 'text returned of (display dialog "Flash needs \
your password to install or remove a program." default answer "" with \
hidden answer with title "Flash" buttons {"Cancel", "OK"} default button \
"OK" cancel button "Cancel" giving up after 300)' 2>/dev/null
"""


def env(terminal: bool = False) -> dict:
    """What these runs add to the environment. In a TERMINAL, sudo asks
    there; else, on a Mac, in a window of the system's own, since brew
    needs it for some apps. Only sudo ever sees what is typed."""

    out = dict(QUIET_BREW)
    if terminal:
        out[TERMINAL] = "1"
    elif platform.system() == "Darwin":
        ask = paths.FLASH_DIR / "programs" / "askpass.sh"
        try:
            ask.parent.mkdir(parents=True, exist_ok=True)
            ask.write_text(ASKPASS, encoding="utf-8")
            ask.chmod(0o700)
            out["SUDO_ASKPASS"] = str(ask)
        except OSError:
            pass  # brew says it couldn't ask.
    return out


def outcome(tool: str, action: str) -> tuple[str, str]:
    """The log's last line when ACTION on TOOL worked, and when not. A
    failed upgrade leaves the one that was there."""

    name = NAMES.get(tool, tool)
    if action == "upgrade":
        return (f"Upgraded {name}.",
                f"{name} was not upgraded. The one you have is still "
                "installed.")
    return f"Installed {name}.", f"{name} was not installed."


def ending(tool: str, data: bool = False, kept: bool = False,
           which: Callable[[str], Optional[str]] = shutil.which,
           ) -> Callable[[bool], tuple[bool, str]]:
    """Says how a removal of TOOL went, by what is here after it. DATA
    went too; KEPT is that there was some, and it stayed."""

    name = NAMES[tool]

    def said(ok: bool) -> tuple[bool, str]:
        left = _command(tool, which)
        if left and ok:
            return False, (f"That {name} was removed, and another one is "
                           f"still here, at {left}.")
        if left:
            return False, (f"{name} was not removed. The lines above say "
                           "why.")
        if not ok:
            return False, (f"{name} is gone, but not everything it left "
                           "could be cleaned up. The lines above say what.")
        if data:
            return True, f"Removed {name} and its {DATA[tool]}."
        return True, f"Removed {name}." + (
            f" Its {DATA[tool]} are still here." if kept else "")

    return said


@dataclass(frozen=True)
class Copy:
    """The copy of a tool that is here, and how it came: HOW is brew,
    app, script, flash, deb, rpm, pacman, winget, or other for one Flash
    leaves alone, with HINT saying what to do instead."""

    path: str
    how: str
    names: tuple[str, ...] = ()
    hint: str = ""


def _ask(command: list[str], run: Callable = subprocess.run,
         seconds: float = VERSION_SECONDS) -> Optional[str]:
    """What COMMAND, fixed, prints; None when it fails."""

    try:
        done = run(command, capture_output=True, text=True,
                   encoding="utf-8", errors="replace",
                   timeout=seconds, stdin=subprocess.DEVNULL, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return (done.stdout or "") if done.returncode == 0 else None


# Each system's package manager: how it lists a package that is here, says
# which package a file is from, and removes packages without ever taking
# another that needs them along (each refuses instead).
PACKAGERS = {
    "deb": ("dpkg", ["dpkg-query", "-W", "-f=${db:Status-Status}"],
            ["dpkg", "-S"], "dpkg --remove"),
    "rpm": ("rpm", ["rpm", "-q"],
            ["rpm", "-qf", "--qf", "%{NAME}\\n"], "rpm -e"),
    "pacman": ("pacman", ["pacman", "-Q"], ["pacman", "-Qoq"],
               "pacman -R --noconfirm"),
}


def _package_of(path: str, which: Callable[[str], Optional[str]],
                run: Callable) -> tuple[str, str]:
    """The packager and package PATH is from, or two empty strings."""

    for kind, (program, _, owns, _) in PACKAGERS.items():
        if not which(program):
            continue
        for place in dict.fromkeys((path, os.path.realpath(path))):
            said = _ask([*owns, place], run)
            if not said or not said.strip():
                continue
            name = said.strip().splitlines()[0]
            if kind == "deb":
                name = name.split(":", 1)[0].split(",", 1)[0]
            if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.+_-]*", name):
                return kind, name
    return "", ""


def _packages_here(names: tuple[str, ...],
                   which: Callable[[str], Optional[str]],
                   run: Callable) -> tuple[str, tuple[str, ...]]:
    """The packager here, and which of NAMES it has installed."""

    for kind, (program, has_it, _, _) in PACKAGERS.items():
        if not which(program):
            continue
        here = []
        for name in names:
            said = _ask([*has_it, name], run)
            if said is None or (kind == "deb"
                                and said.strip() != "installed"):
                continue
            here.append(name)
        if here:
            return kind, tuple(here)
    return "", ()


def find_copy(tool: str, system: Optional[str] = None,
              which: Callable[[str], Optional[str]] = shutil.which,
              has: Callable[[str, bool, str], bool] = _brew_has,
              run: Callable = subprocess.run) -> Optional[Copy]:
    """The copy of TOOL here and how it came, whoever put it here; None
    when it is not here."""

    path = _command(tool, which)
    if not path:
        return None
    system = system or platform.system()
    name = NAMES[tool]
    real = os.path.realpath(path)
    if tool == "llamacpp" and own_llamacpp().resolve() in Path(real).parents:
        return Copy(path, "flash")
    if system == "Windows":
        if which("winget") and _ask(
                ["winget", "list", "-e", "--id", WINGET[tool],
                 "--accept-source-agreements"], run, 60) is not None:
            return Copy(path, "winget", (WINGET[tool],))
        return Copy(path, "other", hint=(
            f"This {name} is at {path}, and winget doesn't know it. Remove "
            "it in Windows Settings, Apps, or delete it where it is."))
    owner = brew_owner(tool, _brew(which), has)
    if owner:
        return Copy(path, "brew", tuple(owner))
    app = {"ollama": "Ollama", "docker": "Docker"}.get(tool)
    if system == "Darwin":
        if app and real.startswith(f"/Applications/{app}.app/"):
            return Copy(path, "app", (app,))
        return Copy(path, "other", hint=(
            f"This {name} is at {path}, and Flash can't tell how it came, "
            "so it leaves it alone. Remove it the way you installed it."))
    if "/snap/" in path or real == "/usr/bin/snap":
        return Copy(path, "other", hint=(
            f"This {name} is a snap. To remove it, run: sudo snap remove "
            f"{tool}. That takes its {DATA[tool]} with it."))
    if tool == "docker":
        kind, here = _packages_here(DOCKER_PACKAGES, which, run)
        if here:
            return Copy(path, kind, here)
    else:
        kind, package = _package_of(path, which, run)
        if package:
            return Copy(path, kind, (package,))
        if tool == "ollama" and real in ("/usr/local/bin/ollama",
                                         "/usr/bin/ollama", "/bin/ollama"):
            return Copy(real, "script")
    return Copy(path, "other", hint=(
        f"This {name} is at {path}, and Flash can't tell how it came, so it "
        "leaves it alone. Remove it the way you installed it."))


# What it keeps -----------------------------------------------------------


def _size(count: float) -> str:
    for unit in ("bytes", "KB", "MB"):
        if count < 1000:
            return f"{count:.0f} {unit}"
        count /= 1000
    return f"{count:.1f} GB"


def _weigh(folder: Path) -> Optional[int]:
    """How much FOLDER holds, or None when Flash may not look."""

    total = 0
    blind = []
    for root, _, files in os.walk(folder, onerror=blind.append):
        for name in files:
            try:
                total += os.lstat(os.path.join(root, name)).st_size
            except OSError:
                continue
    return None if blind else total


def _is_folder(path: Path) -> Optional[bool]:
    """Whether PATH is a folder; None when Flash may not look."""

    try:
        return path.is_dir() if os.stat(path) else False
    except PermissionError:
        return None
    except OSError:
        return False


def ollama_models(system: Optional[str] = None,
                  run: Callable = subprocess.run) -> list[Path]:
    """The folders Ollama keeps models in here: each has Ollama's own
    blobs and manifests in it, or can't be looked into."""

    system = system or platform.system()
    places = [os.environ.get("OLLAMA_MODELS", "").strip()]
    if system == "Linux":
        service = _ask(["systemctl", "show", "ollama", "-p", "Environment"],
                       run) or ""
        match = re.search(r"OLLAMA_MODELS=([^\s\"]+)", service)
        places += [match.group(1) if match else "",
                   "/usr/share/ollama/.ollama/models",
                   "/var/lib/ollama/models", "/var/lib/ollama"]
    places.append(str(Path.home() / ".ollama" / "models"))
    out: list[Path] = []
    for place in places:
        path = Path(os.path.expanduser(place)) if place else None
        if path is None or not path.is_absolute() or path in out:
            continue
        looked = [_is_folder(path / part) for part in MODEL_PARTS]
        # /var/lib/ollama is only said when it can be seen to be one.
        if all(looked) or (None in looked and False not in looked
                           and place.endswith("models")):
            out.append(path)
    return out


# What Ollama's own models folder holds. Only these go, never the folder
# with whatever else someone may keep in it.
MODEL_PARTS = ("blobs", "manifests")


def llamacpp_models(system: Optional[str] = None) -> list[Path]:
    """The model files llama.cpp downloaded itself, in its own cache.
    Files the person put somewhere are theirs, and never listed."""

    system = system or platform.system()
    home = Path.home()
    given = os.environ.get("LLAMA_CACHE", "").strip()
    folder = Path(os.path.expanduser(given)) if given else (
        home / "Library" / "Caches" / "llama.cpp" if system == "Darwin"
        else Path(os.environ.get("LOCALAPPDATA") or home) / "llama.cpp"
        if system == "Windows"
        else Path(os.environ.get("XDG_CACHE_HOME") or home / ".cache")
        / "llama.cpp")
    try:
        files = sorted(p for p in folder.iterdir()
                       if p.is_file() and not p.is_symlink())
    except OSError:
        return []
    return [p for p in files if re.search(
        r"\.gguf(\.(json|etag|lastModified|downloadInProgress))?$", p.name)
        or p.name.startswith("manifest=")]


DOCKER_DATA = Path("/var/lib/docker")
CONTAINERD_DATA = Path("/var/lib/containerd")


def _docker_root() -> str:
    """The folder Docker was told to keep its data in, when it isn't the
    usual one."""

    try:
        said = json.loads(Path("/etc/docker/daemon.json").read_text(
            encoding="utf-8"))
        root = str(said.get("data-root") or "")
    except (OSError, ValueError, AttributeError):
        return ""
    return "" if root.rstrip("/") in ("", str(DOCKER_DATA)) else root


def _containers(path: str, run: Callable) -> list[str]:
    """The containers running in Docker now."""

    said = _ask([path, "ps", "--format", "{{.Names}}"], run)
    return [n for n in (said or "").split() if n]


FROM = {"brew": "Homebrew", "app": "its app", "script": "its own installer",
        "flash": "Flash", "deb": "your system's packages",
        "rpm": "your system's packages", "pacman": "your system's packages",
        "winget": "winget"}


def removal(tool: str, system: Optional[str] = None,
            which: Callable[[str], Optional[str]] = shutil.which,
            has: Callable[[str, bool, str], bool] = _brew_has,
            run: Callable = subprocess.run) -> dict:
    """What removing TOOL here would do, to say before it is asked for:
    {"can", "why", "path", "from", "data", "size", "places", "must",
    "also"}. DATA is what it keeps ("" when there is none), MUST whether
    that goes whatever is chosen, ALSO what else changes."""

    tool = tool_named(tool)
    system = system or platform.system()
    name = NAMES[tool]
    copy = find_copy(tool, system, which, has, run)
    if copy is None:
        raise InstallError(f"{name} isn't installed.")
    out: dict = {"tool": tool, "name": name, "path": copy.path,
                 "from": FROM.get(copy.how, ""), "can": copy.how != "other",
                 "why": copy.hint, "data": "", "size": "", "places": [],
                 "must": False, "also": []}
    if not out["can"]:
        return out
    if tool == "docker":
        out["data"] = DATA[tool]
        out["must"] = system == "Windows"
        if system == "Linux":
            out["places"] = [str(p) for p in _docker_places(copy)]
            custom = _docker_root()
            if custom:
                out["also"].append(f"Docker's data in {custom} stays either "
                                   "way: delete that folder yourself.")
        going = _containers(copy.path, run)
        if going:
            out["also"].append(
                f"{len(going)} running container"
                f"{'' if len(going) == 1 else 's'} will stop: "
                + ", ".join(going[:5]) + ("..." if len(going) > 5 else "."))
        from . import sandbox

        if sandbox.backend() == "docker":
            out["also"].append("Flash's sandbox is set to Docker, so its "
                               "commands won't run until you set it back.")
        return out
    found = ollama_models(system, run) if tool == "ollama" \
        else llamacpp_models(system)
    if found:
        out["data"] = DATA[tool]
        weights = [_weigh(p) if tool == "ollama" else p.lstat().st_size
                   for p in found]
        if None not in weights:
            out["size"] = _size(sum(w or 0 for w in weights))
        out["places"] = [str(p) for p in found] if tool == "ollama" \
            else [str(found[0].parent)]
    if tool == "ollama":
        out["also"].append("Chats on its models need another model after "
                           "this.")
    elif llamaserver.running():
        out["also"].append("The model Flash is serving with it stops.")
    return out


def _docker_places(copy: Copy) -> list[Path]:
    """Where Docker on Linux keeps its data: the system's own folders,
    and Docker Desktop's in the person's home."""

    out = [DOCKER_DATA] if copy.names != ("docker-desktop",) else []
    if "containerd.io" in copy.names:
        out.append(CONTAINERD_DATA)
    if "docker-desktop" in copy.names:
        out.append(Path.home() / ".docker" / "desktop")
    return out


# Removing ----------------------------------------------------------------


def _delete_parts(places: list[Path], say: Callable[[str], None]) -> None:
    """Delete Ollama's models in PLACES, and nothing else there."""

    for place in places:
        for part in MODEL_PARTS:
            inside = place / part
            if inside.is_symlink() or not inside.is_dir():
                continue
            try:
                shutil.rmtree(inside)
            except OSError as exc:
                raise InstallError(f"Couldn't delete the models in {place}: "
                                   f"{exc}") from None
        say(f"Deleted the models in {place}")


def _delete_files(files: list[Path], say: Callable[[str], None]) -> None:
    for path in files:
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:
            raise InstallError(f"Couldn't delete {path}: {exc}") from None
    say(f"Deleted {len(files)} model files in {files[0].parent}")


def _trash_app(app: str) -> list[str]:
    """Quit the Mac app APP and move it to the Trash, with the links to
    it that lead nowhere after."""

    path = f"/Applications/{app}.app"
    links = {"Ollama": ("ollama",),
             "Docker": ("docker", "docker-compose", "kubectl.docker",
                        "docker-credential-desktop",
                        "docker-credential-osxkeychain", "hub-tool",
                        "com.docker.cli")}[app]
    return _sh(
        _quit(app)
        + f'pkill -x "{app}" >/dev/null 2>&1; '
        f'to="$HOME/.Trash/{app} $(date +%Y-%m-%d-%H%M%S).app"; '
        f'mv "{path}" "$to" || osascript -e \'tell application "Finder" to '
        f'delete POSIX file "{path}"\' >/dev/null || exit 1; '
        + "".join(
            f'l="/usr/local/bin/{link}"; if [ -L "$l" ] && [ ! -e "$l" ]; '
            'then rm -f "$l" 2>/dev/null; fi; ' for link in links)
        + f'echo "{app} is in the Trash."')


def _mine(path: Path) -> bool:
    """Whether Flash's own user can delete what is in PATH."""

    return os.access(path, os.W_OK) and all(
        os.access(path / p, os.W_OK) for p in MODEL_PARTS)


def _remove_ollama(copy: Copy, data: bool, system: str,
                   brew: Optional[str], run: Callable) -> list[Step]:
    models = ollama_models(system, run) if data else []
    if copy.how == "winget":
        return [Job("Removing Ollama",
                    lambda say, go: _windows_ollama(models, data, say, go))]
    mine = [p for p in models if _mine(p)]
    others = [p for p in models if p not in mine]
    after: list[Step] = [Job(
        "Deleting its downloaded models",
        lambda say, go: _delete_parts(mine, say))] if mine else []
    wipe = "".join(
        f"rm -rf -- {shlex.quote(str(p / part))}; "
        for p in others for part in MODEL_PARTS)
    if copy.how == "brew":
        first = [] if "--cask" in copy.names else [
            _sh(f'"{brew}" services stop ollama || true')]
        return [*first, [str(brew), "uninstall", *copy.names], *after]
    if copy.how == "app":
        return [_trash_app("Ollama"), *after]
    stop = ("if command -v systemctl >/dev/null 2>&1; then "
            "systemctl disable --now ollama 2>/dev/null || true; fi; ")
    if copy.how == "script":
        prefix = os.path.dirname(os.path.dirname(copy.path))
        take = (stop + "rm -f /etc/systemd/system/ollama.service; "
                "if command -v systemctl >/dev/null 2>&1; then "
                "systemctl daemon-reload 2>/dev/null || true; fi; "
                "pkill -x ollama 2>/dev/null || true; "
                f"rm -rf -- {shlex.quote(prefix + '/lib/ollama')}; "
                f"rm -f -- {shlex.quote(copy.path)}; ")
    else:
        take = stop + _take_packages(copy) + "; "
    return [as_root("set -e; " + take + wipe,
                    "flash setup ollama --remove"
                    + (" --purge" if data else "")), *after]


def _take_packages(copy: Copy) -> str:
    return (PACKAGERS[copy.how][3] + " "
            + " ".join(shlex.quote(n) for n in copy.names))


def _windows_ollama(models: list[Path], data: bool,
                    say: Callable[[str], None],
                    go: Callable[[list[str]], int],
                    sleep: Callable[[float], None] = time.sleep) -> None:
    """Ollama's uninstaller on Windows deletes the models in their usual
    folder. Kept, they wait beside it while it runs, then go back."""

    folder = Path.home() / ".ollama"
    usual, aside = folder / "models", folder.with_name(".ollama-models-kept")
    program = _command("ollama", shutil.which)
    for name in ("ollama app.exe", "ollama.exe"):
        go(["taskkill", "/f", "/im", name])
    sleep(1)
    moved = False
    if not data and usual.exists():
        if aside.exists():
            raise InstallError(f"There are models kept in {aside} from "
                               "before. Move or delete that folder first.")
        try:
            usual.rename(aside)
        except OSError as exc:
            raise InstallError("Ollama's models couldn't be set aside, so "
                               f"nothing was removed: {exc}") from None
        moved = True
        say(f"Its models wait in {aside} while it goes")
    try:
        code = go(["winget", "uninstall", "-e", "--id", WINGET["ollama"],
                   "--silent", "--accept-source-agreements"])
        # The uninstaller can go on for a moment after winget is done.
        for _ in range(60 if code == 0 else 0):
            if not program or not os.path.exists(program):
                break
            sleep(1)
        sleep(3)
    finally:
        if moved:
            try:
                folder.mkdir(exist_ok=True)
                if usual.is_dir() and not any(usual.iterdir()):
                    usual.rmdir()
                aside.rename(usual)
                say(f"Its models are back in {usual}")
            except OSError as exc:
                say(f"Its models are safe in {aside}, but couldn't be moved "
                    f"back to {usual}: {exc}")
    if code != 0:
        raise InstallError(f"winget stopped with exit code {code}.")
    if data:
        _delete_parts([p for p in models if p.is_dir()], say)


def _remove_llamacpp(copy: Copy, data: bool, system: str,
                     brew: Optional[str]) -> list[Step]:
    def stop(_say: Callable, _go: Callable) -> None:
        llamaserver.stop()

    def own(say: Callable[[str], None], _go: Callable) -> None:
        shutil.rmtree(own_llamacpp())
        say(f"Deleted {own_llamacpp()}")

    out: list[Step] = [Job("Stopping its server, if Flash runs it", stop)]
    if copy.how == "flash":
        out.append(Job("Removing llama.cpp", own))
    elif copy.how == "brew":
        out.append([str(brew), "uninstall", *copy.names])
    elif copy.how == "winget":
        out.append(["winget", "uninstall", "-e", "--id", copy.names[0],
                    "--silent", "--accept-source-agreements"])
    else:
        out.append(as_root(_take_packages(copy),
                           "flash setup llama.cpp --remove"
                           + (" --purge" if data else "")))
    files = llamacpp_models(system) if data else []
    if files:
        out.append(Job("Deleting its downloaded models",
                       lambda say, go: _delete_files(files, say)))
    return out


def _remove_docker(copy: Copy, data: bool, system: str,
                   brew: Optional[str],
                   which: Callable[[str], Optional[str]]) -> list[Step]:
    if copy.how == "winget":
        return [["winget", "uninstall", "-e", "--id", copy.names[0],
                 "--silent", "--accept-source-agreements"]]
    if system == "Darwin":
        # Docker's own uninstaller deletes its data and leaves the app.
        # It complains of files macOS guards, which do no harm.
        clear: list[Step] = [_sh(
            "/Applications/Docker.app/Contents/MacOS/uninstall || "
            'echo "Docker\'s uninstaller could not clear everything."')] \
            if data else []
        if copy.how == "brew":
            return [*clear, [str(brew), "uninstall", *copy.names]]
        return [*clear, _trash_app("Docker")]
    if which("kubelet"):
        # Kubernetes here runs on the same containerd: it stays.
        copy = Copy(copy.path, copy.how, tuple(
            n for n in copy.names if n != "containerd.io"))
    script = ("set -e; if command -v systemctl >/dev/null 2>&1; then "
              "systemctl stop docker.socket docker.service 2>/dev/null "
              "|| true; fi; " + _take_packages(copy))
    if data:
        script += "".join(
            f"; rm -rf --one-file-system -- {shlex.quote(str(place))}"
            for place in _docker_places(copy))
    return [as_root(script, "flash setup docker --remove"
                    + (" --purge" if data else ""))]


def remove_steps(tool: str, data: bool = False,
                 system: Optional[str] = None,
                 which: Callable[[str], Optional[str]] = shutil.which,
                 has: Callable[[str, bool, str], bool] = _brew_has,
                 run: Callable = subprocess.run) -> list[Step]:
    """The steps that remove TOOL the way the copy here came. DATA also
    deletes what it keeps. InstallError when Flash should leave it."""

    tool = tool_named(tool)
    system = system or platform.system()
    copy = find_copy(tool, system, which, has, run)
    if copy is None:
        raise InstallError(f"{NAMES[tool]} isn't installed.")
    if copy.how == "other":
        raise InstallError(copy.hint)
    if tool == "docker" and system == "Windows" and not data:
        raise InstallError(
            "On Windows, removing Docker always deletes its containers, "
            "images and volumes. Say yes to that too, or back them up "
            "first.")
    brew = _brew(which)
    if tool == "ollama":
        return _remove_ollama(copy, data, system, brew, run)
    if tool == "llamacpp":
        return _remove_llamacpp(copy, data, system, brew)
    return _remove_docker(copy, data, system, brew, which)


def status(which: Callable[[str], Optional[str]] = shutil.which,
           run: Callable = subprocess.run) -> list[dict]:
    """Each tool: whether it is here, its version, and what can be done
    for it on this system."""

    out = []
    for tool in TOOLS:
        have = version(tool, which, run)
        can = []
        for action in ("install", "upgrade"):
            try:
                # Which way an upgrade goes is asked of brew only when
                # it runs.
                steps(tool, action, which=which, has=lambda *_: True)
            except InstallError:
                continue
            can.append(action)
        # Whether Flash can take this copy away is found when it's asked.
        if have is not None and platform.system() in ("Darwin", "Linux",
                                                      "Windows"):
            can.append("remove")
        out.append({"tool": tool, "name": NAMES[tool],
                    "installed": have is not None, "version": have or "",
                    "can": can, "data": DATA[tool],
                    # Whether removing it can leave that here.
                    "keeps": not (tool == "docker"
                                  and platform.system() == "Windows")})
    return out


def check(tool: str, action: str,
          which: Callable[[str], Optional[str]] = shutil.which) -> None:
    """Refuse an install over what is here, and an upgrade of what is
    not."""

    tool = tool_named(tool)
    here = _command(tool, which) is not None
    if action == "install" and here:
        raise InstallError(f"{NAMES.get(tool, tool)} is installed already: "
                           "upgrade it instead.")
    if action in ("upgrade", "remove") and not here:
        raise InstallError(f"{NAMES.get(tool, tool)} isn't installed yet.")


def start(installer: Installer, given: Any, action: str, data: bool = False,
          sure: bool = False, terminal: bool = False) -> dict:
    """Do ACTION for the tool GIVEN names, in INSTALLER: the one install
    that runs at a time. A removal needs SURE, said once the person has
    been asked, and DATA only when they chose that too."""

    tool = tool_named(given)
    check(tool, action)
    if action == "remove":
        if not sure:
            raise InstallError(f"Removing {NAMES[tool]} needs a yes first.")
        todo = remove_steps(tool, data)
        has_some = tool == "docker" or bool(
            ollama_models() if tool == "ollama" else llamacpp_models())
        said = ending(tool, data and has_some, has_some)
    else:
        todo, said = steps(tool, action), outcome(tool, action)
    from . import sandbox

    sandbox.forget_docker()
    return installer.run_steps([NAMES[tool]], todo, env=env(terminal),
                               said=said, wait=terminal, action=action)


def in_terminal(given: Any, remove: bool, data: bool,
                ask: Callable[[str], bool], say: Callable[[str], None],
                ) -> bool:
    """flash setup ollama, llama.cpp or docker, and with REMOVE taking it
    away: said first, asked with ASK, then done here, where sudo can ask
    for a password. Whether it worked."""

    installer = Installer(lambda event: say(event["line"])
                          if "line" in event else None)
    try:
        tool = tool_named(given)
        name = NAMES[tool]
        if not remove:
            have = version(tool)
            if have is not None:
                say(f"{name}{' ' + have if have else ''} is here already. "
                    f"To take it away: flash setup {given} --remove")
                return True
            if not ask(f"Install {name} on this computer?"):
                return False
            return bool(start(installer, tool, "install",
                              terminal=True)["ok"])
        plan = removal(tool)
        if not plan["can"]:
            say(plan["why"])
            return False
        say(f"{name} is at {plan['path']}, from {plan['from']}.")
        for line in plan["also"]:
            say(line)
        size = f" ({plan['size']})" if plan["size"] else ""
        if plan["must"]:
            question = (f"Remove {name}? On Windows this always deletes its "
                        f"{plan['data']} too, for good.")
            data = True
        elif data and plan["data"]:
            question = (f"Remove {name} and delete its {plan['data']}{size}, "
                        "for good?")
        else:
            data = False
            question = f"Remove {name}?" + (
                f" Its {plan['data']}{size} stay (--purge deletes them)."
                if plan["data"] else "")
        if not ask(question):
            say("Nothing was removed.")
            return False
        return bool(start(installer, tool, "remove", data, sure=True,
                          terminal=True)["ok"])
    except InstallError as exc:
        say(str(exc))
        return False
