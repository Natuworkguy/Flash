"""The jingle a timer or alarm plays when it goes off.

A few of Flash's own, made here as notes, or a sound of your own added in
Settings (kept in Flash's folder, jingles/), or one an extension brings
("jingles" in its manifest). The page pref "timer-jingle" picks one:
a built-in name, "own:<file>" or "ext:<extension>/<name>". The
computer plays it over and over while anything rings; the watch fetches
it (the "jingle" command) and plays it too.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import math
import os
import re
import shutil
import struct
import subprocess  # nosec B404 -- fixed programs only
import sys
import time
import wave
from collections.abc import Callable
from pathlib import Path
from typing import Optional

from .paths import FLASH_DIR

RATE = 22050
DEFAULT = "chime"
PREF = "timer-jingle"
GAP = 1.4                # quiet between plays, in seconds
MOST_BYTES = 4 * 1024 * 1024
MOST_SECONDS = 15
SOUND_KINDS = (".wav", ".mp3", ".m4a", ".aiff", ".aif", ".caf")
_NAME = r"[a-z0-9][a-z0-9_-]{0,63}"
EXT_RE = re.compile(rf"^ext:({_NAME})/({_NAME})$")

# name: (title, voice, notes as (Hz, seconds), 0 Hz a rest). All its own.
BUILT_IN: dict[str, tuple[str, str, list[tuple[float, float]]]] = {
    "chime": ("Chime", "bell", [(1047, .16), (1319, .16), (1568, .16),
                                (2093, .7)]),
    "marimba": ("Marimba", "wood", [(784, .13), (988, .13), (1175, .13),
                                    (988, .13), (1568, .5)]),
    "bells": ("Bells", "bell", [(1319, .45), (1047, .7), (0, .2),
                                (1319, .45), (1047, .8)]),
    "sunrise": ("Sunrise", "soft", [(523, .3), (659, .3), (784, .3),
                                    (880, .3), (1047, .9)]),
    "arcade": ("Arcade", "square", [(988, .08), (1319, .5), (0, .08),
                                    (988, .08), (1319, .08), (1760, .5)]),
    "pop": ("Pop", "pop", [(660, .1), (0, .06), (880, .1), (0, .06),
                           (1100, .1), (0, .3), (660, .1), (0, .06),
                           (880, .1), (0, .06), (1100, .1)]),
}


def _folder() -> Path:
    return FLASH_DIR / "jingles"


def _made(name: str) -> Path:
    return _folder() / "made" / f"{name}.wav"


def _sample(voice: str, hz: float, t: float, length: float) -> float:
    """One instant of one note, T seconds in, of a note LENGTH long."""

    if hz <= 0:
        return 0.0
    attack = min(1.0, t / 0.008)
    tail = min(1.0, max(0.0, (length + 0.35 - t) / 0.05))
    w = 2 * math.pi * hz * t
    if voice == "bell":
        env = math.exp(-t * 3.2)
        v = (math.sin(w) + 0.4 * math.sin(2.76 * w) * math.exp(-t * 6)
             + 0.2 * math.sin(5.4 * w) * math.exp(-t * 10)) / 1.6
    elif voice == "wood":
        env = math.exp(-t * 9)
        v = (math.sin(w) + 0.3 * math.sin(4 * w) * math.exp(-t * 25)) / 1.3
    elif voice == "soft":
        env = math.exp(-t * 1.8)
        v = (math.sin(w) + 0.15 * math.sin(2 * w)) / 1.15
    elif voice == "square":
        env = 1.0 if t < length else math.exp(-(t - length) * 30)
        v = 0.45 * (1 if math.sin(w) >= 0 else -1)
    else:                                       # pop
        env = math.exp(-t * 22)
        v = math.sin(2 * math.pi * hz * (1 + 0.6 * math.exp(-t * 40)) * t)
    return v * env * attack * tail


def make(name: str) -> Path:
    """The wav of built-in jingle NAME, made once."""

    path = _made(name)
    if path.is_file():
        return path
    _title, voice, notes = BUILT_IN[name]
    total = sum(d for _, d in notes) + 0.4
    out = [0.0] * int(total * RATE)
    at = 0.0
    for hz, length in notes:
        if hz > 0:
            start = int(at * RATE)
            ring = length + 0.35                 # each note rings on a little
            for i in range(int(ring * RATE)):
                if start + i < len(out):
                    out[start + i] += _sample(voice, hz, i / RATE, length)
        at += length
    peak = max(1e-6, max(abs(x) for x in out))
    gain = 0.5 / peak
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".part")
    with wave.open(str(tmp), "wb") as f:
        f.setnchannels(1)
        f.setsampwidth(2)
        f.setframerate(RATE)
        f.writeframes(b"".join(struct.pack("<h", int(x * gain * 32767))
                               for x in out))
    os.replace(tmp, path)
    return path


# ----------------------------------------------------------- your own


def _own_name(value: str) -> str:
    """A safe file name for a sound of your own."""

    stem, ext = os.path.splitext(os.path.basename(str(value or "")))
    stem = re.sub(r"[^\w .-]+", "", stem).strip(" .")[:50]
    ext = ext.lower()
    if not stem or ext not in SOUND_KINDS:
        raise ValueError("A sound of your own is a .wav, .mp3, .m4a, .aiff "
                         "or .caf file.")
    return stem + ext


def own_sounds() -> list[str]:
    folder = _folder()
    if not folder.is_dir():
        return []
    return sorted(p.name for p in folder.iterdir()
                  if p.is_file() and p.suffix.lower() in SOUND_KINDS)


def add(name: str, data: bytes) -> str:
    """Keeps DATA as a sound of your own; its pref value ("own:<file>").
    With ffmpeg, it is kept as a short wav, so every player can play it."""

    if not data:
        raise ValueError("That sound file is empty.")
    if len(data) > MOST_BYTES:
        raise ValueError("A jingle can be up to 4 MB.")
    file = _own_name(name)
    folder = _folder()
    folder.mkdir(parents=True, exist_ok=True)
    raw = folder / ("." + file + ".part")
    raw.write_bytes(data)
    try:
        ffmpeg = shutil.which("ffmpeg")
        if ffmpeg:
            file = os.path.splitext(file)[0] + ".wav"
            made = folder / ("." + file + ".made.wav")
            done = subprocess.run(  # nosec B603 -- fixed program
                [ffmpeg, "-v", "error", "-y", "-i", str(raw), "-t",
                 str(MOST_SECONDS), "-ac", "1", "-ar", str(RATE),
                 "-f", "wav", str(made)],
                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                timeout=60, check=False)
            if done.returncode or not made.is_file():
                with contextlib.suppress(OSError):
                    made.unlink()
                raise ValueError("Flash couldn't read that sound file.")
            os.replace(made, folder / file)
        else:
            os.replace(raw, folder / file)
    finally:
        with contextlib.suppress(OSError):
            raw.unlink()
    return "own:" + file


def remove(value: str) -> None:
    if not str(value).startswith("own:"):
        raise ValueError("Only a sound of your own can be removed.")
    file = _own_name(value[4:])
    with contextlib.suppress(FileNotFoundError):
        (_folder() / file).unlink()


# ------------------------------------------------------------- choosing


def check(value: str) -> str:
    """VALUE as the page pref keeps it, or ValueError."""

    value = str(value or "").strip()
    if value in ("", *BUILT_IN):
        return value
    if value.startswith("own:"):
        return "own:" + _own_name(value[4:])
    if EXT_RE.match(value):
        return value
    raise ValueError("A jingle is one of " + ", ".join(BUILT_IN)
                     + ", own:<file> or ext:<extension>/<name>.")


def _from_extension(value: str) -> Optional[Path]:
    """The file an extension's jingle VALUE plays, if it is still there."""

    found = EXT_RE.match(value)
    if not found:
        return None
    with contextlib.suppress(Exception):
        from .extensions import find_jingle

        jingle = find_jingle(found.group(1), found.group(2))
        if jingle is not None and jingle.file.is_file():
            return jingle.file
    return None


def chosen() -> str:
    with contextlib.suppress(Exception):
        from .page_prefs import read

        value = check(read().get(PREF, "")) or DEFAULT
        # An extension's that has since gone: the chime, as path() plays.
        if value.startswith("ext:") and _from_extension(value) is None:
            return DEFAULT
        return value
    return DEFAULT


def path(value: str = "") -> Path:
    """The file to play for VALUE (default: the chosen one). A sound of
    your own, or an extension's, that's gone plays the chime."""

    value = value or chosen()
    if value.startswith("ext:"):
        found = _from_extension(value)
        if found is not None:
            return found
        value = DEFAULT
    if value.startswith("own:"):
        with contextlib.suppress(ValueError):
            found = _folder() / _own_name(value[4:])
            if found.is_file():
                return found
        value = DEFAULT
    return make(value if value in BUILT_IN else DEFAULT)


def choices() -> list[dict]:
    """Every jingle there is: {id, title, from}, from being "flash",
    "own" or the extension that brings it."""

    out = [{"id": k, "title": t, "from": "flash"}
           for k, (t, _v, _n) in BUILT_IN.items()]
    out += [{"id": "own:" + f, "title": os.path.splitext(f)[0],
             "from": "own"} for f in own_sounds()]
    with contextlib.suppress(Exception):
        from .extensions import jingles as brought

        out += [{"id": f"ext:{e.name}/{j.name}", "title": j.label,
                 "from": e.name} for e, j in brought()]
    return out


def tag(value: str = "") -> str:
    """Changes whenever what plays changes: the watch refetches on it."""

    file = path(value)
    with contextlib.suppress(OSError):
        st = file.stat()
        return hashlib.sha1(f"{file.name}:{st.st_size}:{st.st_mtime_ns}"
                            .encode(), usedforsecurity=False
                            ).hexdigest()[:12]
    return ""


def for_device(value: str = "") -> dict:
    """The chosen jingle for a watch or phone: its audio as base64."""

    file = path(value)
    return {"jingle": value or chosen(), "tag": tag(value),
            "kind": file.suffix.lstrip(".").lower(),
            "audio": base64.b64encode(file.read_bytes()).decode()}


# ------------------------------------------------------------- playing


def _player(file: Path) -> Optional[list[str]]:
    if sys.platform == "darwin" and shutil.which("afplay"):
        return ["afplay", str(file)]
    if file.suffix.lower() == ".wav":
        for name in ("paplay", "pw-play", "aplay"):
            if shutil.which(name):
                return [name, str(file)]
    if shutil.which("ffplay"):
        return ["ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet",
                str(file)]
    return None


def play_once(value: str = "",
              going: Callable[[], bool] = lambda: True) -> bool:
    """Plays it once through the computer's speakers; False if it can't."""

    file = path(value)
    if os.name == "nt":
        if file.suffix.lower() != ".wav":
            file = make(DEFAULT)
        with contextlib.suppress(Exception):
            import winsound

            winsound.PlaySound(str(file), winsound.SND_FILENAME)
            return True
        return False
    args = _player(file)
    if args is None and file.suffix.lower() != ".wav":
        args = _player(make(DEFAULT))
    if args is None:
        return False
    try:
        proc = subprocess.Popen(  # nosec B603 -- fixed program
            args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        return False
    while proc.poll() is None:
        if not going():
            with contextlib.suppress(OSError):
                proc.terminate()
            break
        time.sleep(0.1)
    return True


def ring(going: Callable[[], bool], most: float = 600) -> None:
    """The jingle over and over, with a little quiet between, while GOING
    says so, for at most MOST seconds."""

    end = time.time() + most
    while going() and time.time() < end:
        if not play_once("", going):
            return
        stop = time.time() + GAP
        while time.time() < stop:
            if not going():
                return
            time.sleep(0.1)
