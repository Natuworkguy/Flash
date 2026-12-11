"""Apple's own language model on a Mac, as Flash's provider @apple: the
model on the Mac itself (macOS 26 and later, with Apple Intelligence on).

They are reached through a small helper (apple_model.swift), built on this
Mac with swiftc the first time, that answers in the provider protocol
(providers.py). Started by Flash, it runs as Flash's own child, so on a Mac
with Flash.app what macOS lets it do is Flash.app's.
"""

from __future__ import annotations

import hashlib
import json
import platform
import shutil
import subprocess  # nosec B404 -- our own helper, built from our source
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Optional

NAME = "apple"
LABEL = "Apple"
PREFIX = f"@{NAME}/"
SOURCE = Path(__file__).with_name("apple_model.swift")
CHAT_TIMEOUT = 300
BUILD_SECONDS = 300
# The models it offers, by name, and the macOS each first came with.
MODELS = {"on-device": (26,)}
_built: Optional[Path] = None
_lock = threading.Lock()


class AppleModelError(Exception):
    pass


def _mac_version() -> tuple[int, ...]:
    release = platform.mac_ver()[0]
    try:
        return tuple(int(part) for part in release.split(".") if part)
    except ValueError:
        return ()


def offered() -> bool:
    """Whether Flash offers @apple here: a Mac on macOS 26 or later, with
    the helper built or Swift there to build it."""

    if platform.system() != "Darwin" or _mac_version() < (26,):
        return False
    try:
        return _target().exists() or bool(shutil.which("swiftc"))
    except AppleModelError:
        # Its source is not here (an install that left it out): still
        # listed, with why, but never in the way of another model.
        return True


def _target() -> Path:
    from . import paths

    try:
        source = SOURCE.read_bytes()
    except OSError:
        raise AppleModelError(
            "The helper for Apple's model is missing from this install of "
            "Flash. Update Flash to get it.") from None
    tag = hashlib.sha1(source, usedforsecurity=False).hexdigest()[:10]
    return paths.FLASH_DIR / "bin" / f"flash-apple-model-{tag}"


def build() -> Path:
    """The helper, compiled the first time."""

    global _built

    with _lock:
        if _built and _built.exists():
            return _built
        target = _target()
        if not target.exists():
            swiftc = shutil.which("swiftc")
            if not swiftc:
                raise AppleModelError(
                    "Apple's models need Xcode's command line tools: "
                    "xcode-select --install")
            target.parent.mkdir(parents=True, exist_ok=True)
            done = subprocess.run(  # nosec B603 -- our own source
                [swiftc, "-O", "-parse-as-library", str(SOURCE), "-o",
                 str(target)],
                capture_output=True, text=True, timeout=BUILD_SECONDS,
                check=False)
            if done.returncode != 0 or not target.exists():
                said = (done.stderr.strip().splitlines()
                        or ["swiftc failed"])[-1]
                raise AppleModelError(
                    f"Couldn't build the helper for Apple's models: {said}")
        _built = target
        return target


def unavailable(name: str, why: str) -> dict:
    """NAME as the menu lists it when it can't answer here, and WHY."""

    return {"name": name, "label": "Apple on-device",
            "capabilities": ["completion"], "platform": "macos",
            "available": False, "why": why}


def lines(request: dict, timeout: float = CHAT_TIMEOUT) -> Iterator[dict]:
    """REQUEST answered by the helper: each JSON object it prints."""

    try:
        helper = build()
    except AppleModelError as exc:
        if request.get("action") == "models":
            # Still listed, with why it can't answer: an empty list would
            # leave the model menu with no word of it at all.
            yield {"models": [unavailable(name, str(exc)) for name in MODELS]}
        else:
            yield {"error": str(exc), "status": 503}
        return
    try:
        done = subprocess.run(  # nosec B603 -- our own helper
            [str(helper)], input=json.dumps(request), capture_output=True,
            text=True, encoding="utf-8", errors="replace", timeout=timeout,
            check=False)
    except subprocess.TimeoutExpired:
        yield {"error": "Apple's model took too long to answer."}
        return
    except OSError as exc:
        yield {"error": f"Could not start the helper: {exc}"}
        return
    found = False
    for line in done.stdout.splitlines():
        try:
            answer = json.loads(line)
        except ValueError:
            continue
        if isinstance(answer, dict):
            found = True
            yield answer
    if not found:
        said = (done.stderr.strip().splitlines() or [""])[-1]
        yield {"error": "Apple's model gave no answer"
                        + (f": {said}" if said else ".")}


def platform_of(model: str) -> str:
    """"macos" for one of Apple's models, which only a Mac runs; else ""."""

    return "macos" if str(model).startswith(PREFIX) else ""
