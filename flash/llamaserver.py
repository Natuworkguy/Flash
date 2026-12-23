"""llama.cpp's server, run by Flash: a model file picked, and served.

llamacpp.py talks to a llama-server that is already running. This module
starts one: it finds the llama-server program and the .gguf model files
on this computer, starts the server on a model file, on this computer
alone, waits until the model is loaded, and stops it again. The file it
runs is kept (LLAMACPP_MODEL_FILE), so the next start of Flash serves it
again.
"""

from __future__ import annotations

import atexit
import os
import re
import shutil
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Optional

from . import llamacpp
from .paths import FLASH_DIR

PROGRAM = "llama-server"
FILE_SETTING = "LLAMACPP_MODEL_FILE"
PROGRAM_SETTING = "LLAMACPP_SERVER"
FOLDER_SETTING = "LLAMACPP_MODELS"
HOST = "127.0.0.1"
PORT = 8080
# A big model takes a while to load before the server answers.
LOAD_SECONDS = 180
# Places a program installed from the command line usually lands, for a
# Flash started from the Dock, whose PATH has none of them.
PROGRAM_DIRS = ("/opt/homebrew/bin", "/usr/local/bin", "~/.local/bin",
                "~/llama.cpp/build/bin", "~/llama.cpp/bin",
                # One Flash installed itself (toolinstall.py), then where
                # winget links what it installs.
                str(FLASH_DIR / "programs" / "llama.cpp"),
                r"%LOCALAPPDATA%\Microsoft\WinGet\Links")
# Where .gguf files are usually kept, besides the folder set in Settings.
MODEL_DIRS = ("~/models", "~/Models", "~/.cache/llama.cpp",
              "~/Library/Caches/llama.cpp", "~/Downloads")
SEARCH_DEPTH = 4
MOST_FILES = 200
# A vision model's projector, and every part of a split model but its
# first, are not models to run by themselves.
_PROJECTOR = re.compile(r"mmproj", re.I)
_PART = re.compile(r"-(\d{5})-of-(\d{5})\.gguf$", re.I)


class ServerError(Exception):
    """The server could not be started, or did not come up."""


_lock = threading.Lock()
_running: dict[str, Any] = {}


def _log() -> Path:
    return FLASH_DIR / "llamacpp" / "server.log"


def program() -> str:
    """Where llama-server is, or "" when it is not on this computer."""

    given = os.getenv(PROGRAM_SETTING, "").strip()
    if given:
        path = Path(os.path.expanduser(given))
        return str(path) if path.is_file() else ""
    found = shutil.which(PROGRAM)
    if found:
        return found
    name = PROGRAM + (".exe" if os.name == "nt" else "")
    for place in PROGRAM_DIRS:
        path = Path(os.path.expandvars(os.path.expanduser(place))) / name
        if path.is_file() and os.access(path, os.X_OK):
            return str(path)
    return ""


def folders() -> list[Path]:
    """The folders searched for model files: the one set first."""

    out: list[Path] = []
    given = os.getenv(FOLDER_SETTING, "").strip()
    for place in ([given] if given else []) + list(MODEL_DIRS):
        path = Path(os.path.expanduser(place))
        if path.is_dir() and path not in out:
            out.append(path)
    return out


def runnable(path: Path) -> bool:
    """Whether PATH is a model file to run by itself."""

    name = path.name
    if not name.lower().endswith(".gguf") or _PROJECTOR.search(name):
        return False
    part = _PART.search(name)
    return part is None or int(part.group(1)) == 1


def model_files(places: Optional[list[Path]] = None) -> list[dict]:
    """The .gguf models found, newest first: each {"path", "name",
    "size"}."""

    found: dict[str, dict] = {}
    for top in folders() if places is None else places:
        base = len(top.parts)
        for root, dirs, files in os.walk(top):
            here = Path(root)
            if len(here.parts) - base >= SEARCH_DEPTH:
                dirs[:] = []
            dirs[:] = [d for d in dirs if not d.startswith(".")]
            for name in files:
                path = here / name
                if not runnable(path):
                    continue
                try:
                    info = path.stat()
                except OSError:
                    continue
                found.setdefault(str(path.resolve()), {
                    "path": str(path), "name": name,
                    "size": info.st_size, "at": info.st_mtime})
            if len(found) >= MOST_FILES:
                break
    listed = sorted(found.values(), key=lambda f: -f["at"])
    return [{k: f[k] for k in ("path", "name", "size")} for f in listed]


def check_file(given: Any) -> Path:
    """GIVEN as a model file to run, or ServerError saying why not."""

    text = str(given or "").strip().strip('"').strip("'")
    if not text:
        raise ServerError("Pick a model file first.")
    path = Path(os.path.expanduser(text))
    if not path.name.lower().endswith(".gguf"):
        raise ServerError("llama.cpp runs .gguf model files.")
    if not path.is_file():
        raise ServerError(f"There is no file at {path}.")
    if not runnable(path):
        raise ServerError(f"{path.name} is part of a model, not one to "
                          "run by itself.")
    return path


def _free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        try:
            probe.bind((HOST, port))
        except OSError:
            return False
    return True


def free_port() -> int:
    """PORT when nothing uses it, else any port that is free."""

    if _free(PORT):
        return PORT
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind((HOST, 0))
        return int(probe.getsockname()[1])


def command(binary: str, path: Path, port: int) -> list[str]:
    """How the server is started: on this computer alone, with the
    model's own chat template, so it can call tools."""

    return [binary, "-m", str(path), "--host", HOST, "--port", str(port),
            "--jinja"]


def _healthy(where: str) -> bool:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        # Only ever this computer's own server, over http.
        with opener.open(where + "/health", timeout=2) as answer:  # nosec B310
            return answer.status == 200
    except (OSError, urllib.error.URLError):
        return False


def _tail(path: Path, keep: int = 600) -> str:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    lines = [ln for ln in text.splitlines() if ln.strip()]
    return "\n".join(lines[-6:])[-keep:]


def running() -> dict:
    """The server Flash started, if it is still running: {"file",
    "url", "pid"}; {} otherwise."""

    with _lock:
        proc = _running.get("proc")
        if proc is None or proc.poll() is not None:
            return {}
        return {"file": _running["file"], "url": _running["url"],
                "pid": proc.pid}


def stop() -> bool:
    """Stops the server Flash started. Whether one was running."""

    with _lock:
        proc = _running.pop("proc", None)
        _running.clear()
    if proc is None or proc.poll() is not None:
        return False
    proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)
    return True


def start(given: Any, wait: float = LOAD_SECONDS) -> dict:
    """Serves the model file GIVEN, in place of any server Flash started
    before: {"file", "url"} once the model is loaded."""

    path = check_file(given)
    binary = program()
    if not binary:
        raise ServerError("llama-server is not on this computer. Install "
                          "llama.cpp, then try again.")
    stop()
    port = free_port()
    where = f"http://{HOST}:{port}"
    log = _log()
    log.parent.mkdir(parents=True, exist_ok=True)
    with open(log, "wb") as out:
        # The user's own program and model file, as a list, no shell.
        proc = subprocess.Popen(  # nosec B603
            command(binary, path, port), stdout=out,
            stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
            start_new_session=os.name != "nt")
    with _lock:
        _running.update(proc=proc, file=str(path), url=where)
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            stop()
            said = _tail(log)
            raise ServerError("llama-server stopped before the model was "
                              "loaded." + (f" It said:\n{said}" if said
                                           else ""))
        if _healthy(where):
            return {"file": str(path), "url": where}
        time.sleep(0.5)
    stop()
    raise ServerError(f"{path.name} did not finish loading in "
                      f"{int(wait)} seconds.")


def start_kept() -> Optional[dict]:
    """At Flash's start: serves the model file kept from last time,
    unless the server set already answers. None when there is nothing
    to start."""

    kept = os.getenv(FILE_SETTING, "").strip()
    if not kept or running():
        return None
    where = llamacpp.url()
    if where and _healthy(where):
        return None
    try:
        return start(kept)
    except ServerError:
        return None


atexit.register(stop)
