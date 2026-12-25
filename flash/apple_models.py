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
                capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=BUILD_SECONDS,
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


# The on-device model reads and writes 4,096 tokens in all. What Flash
# sends it is cut to fit, leaving room for the answer: counted at three
# characters a token, on the safe side of what its tokenizer gives.
CONTEXT_TOKENS = 4096
ANSWER_TOKENS = 1000
CHARS_PER_TOKEN = 3
# Flash's own system prompt is far longer than the whole window: in its
# place, these words.
SHORT_SYSTEM = (
    "You are Flash, a helpful assistant running on the user's Mac. Answer "
    "plainly and briefly. You can't run tools or look anything up here.")
SYSTEM_MOST = 1200
# A tool's result, at most, as the chat before the question.
TOOL_MOST = 600
_TOO_LONG = "exceeded the model's context size"


def _said(message: dict) -> str:
    content = message.get("content")
    if isinstance(content, list):
        return "\n".join(str(p.get("text") or "") for p in content
                         if isinstance(p, dict))
    return str(content or "")


def _cut(text: str, most: int) -> str:
    """TEXT in at most MOST characters: its start and its end, which
    hold what a long message asks."""

    if len(text) <= most:
        return text
    half = max(0, most // 2 - 10)
    return f"{text[:half]}\n[…]\n{text[-half:]}"


def fit(messages: list, chars: int) -> list:
    """MESSAGES cut to CHARS characters: a short system prompt, the
    newest message whole if it can be, and as much of the chat before
    it as fits, newest first. Nothing in it is changed but its length."""

    system = [m for m in messages if m.get("role") == "system"]
    chat = [m for m in messages if m.get("role") != "system"
            and _said(m).strip()]
    words = "\n\n".join(_said(m) for m in system).strip()
    words = words if len(words) <= SYSTEM_MOST else SHORT_SYSTEM
    left = chars - len(words)
    kept: list = []
    for index, message in enumerate(reversed(chat)):
        text = _said(message)
        if message.get("role") == "tool":
            text = _cut(text, TOOL_MOST)
        if index == 0:
            # The question itself always goes, cut if it must be.
            text = _cut(text, max(200, left - 20))
        elif len(text) + 20 > left:
            break
        left -= len(text) + 20
        kept.append({"role": message.get("role") or "user", "content": text})
    return ([{"role": "system", "content": words}] if words else []) \
        + list(reversed(kept))


def lines(request: dict, timeout: float = CHAT_TIMEOUT) -> Iterator[dict]:
    """REQUEST answered by the helper: each JSON object it prints. A
    chat is cut to fit the model's window first; one it still finds too
    long is cut to half and asked once more, never sent again as it was."""

    if request.get("action") != "chat":
        yield from _ask(request, timeout)
        return
    budget = (CONTEXT_TOKENS - ANSWER_TOKENS) * CHARS_PER_TOKEN
    for tries in range(2):
        fitted = {**request,
                  "messages": fit(list(request.get("messages") or []),
                                  budget)}
        said = list(_ask(fitted, timeout))
        if tries == 0 and any(_TOO_LONG in str(a.get("error") or "")
                              for a in said):
            budget //= 2
            continue
        for answer in said:
            if _TOO_LONG in str(answer.get("error") or ""):
                # Not something asking again fixes.
                answer = {**answer, "status": 413}
            yield answer
        return


def _ask(request: dict, timeout: float) -> Iterator[dict]:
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
        out, err = _run_helper(helper, request, timeout)
    except subprocess.TimeoutExpired:
        yield {"error": "Apple's model took too long to answer."}
        return
    except OSError as exc:
        yield {"error": f"Could not start the helper: {exc}"}
        return
    found = False
    for line in out.splitlines():
        try:
            answer = json.loads(line)
        except ValueError:
            continue
        if isinstance(answer, dict):
            found = True
            yield answer
    if not found:
        said = (err.strip().splitlines() or [""])[-1]
        yield {"error": "Apple's model gave no answer"
                        + (f": {said}" if said else ".")}


def _run_helper(helper, request: dict, timeout: float) -> tuple[str, str]:
    """The helper's answer to REQUEST: (what it printed, its errors). It
    runs as the turn's, so Stop ends it mid-answer. Raises TimeoutExpired,
    after ending it, when it takes longer than TIMEOUT."""

    from . import tools  # deferred: tools imports half of Flash

    process = subprocess.Popen(  # nosec B603 -- our own helper
        [str(helper)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, text=True, encoding="utf-8",
        errors="replace", **tools.own_group())
    with tools.owned_process(process):
        try:
            out, err = process.communicate(json.dumps(request),
                                           timeout=timeout)
        except BaseException:
            process.kill()
            process.wait()
            raise
    return out or "", err or ""


def platform_of(model: str) -> str:
    """"macos" for one of Apple's models, which only a Mac runs; else ""."""

    return "macos" if str(model).startswith(PREFIX) else ""
