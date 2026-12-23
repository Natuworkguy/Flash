"""The small sounds of voice mode: Flash is listening, it heard you, it
took in what you said while it worked, it is done, voice mode closed,
something went wrong.

All made here, as sums of sines, so they belong to Flash and need no
files: felt-soft mallets with a little air above them, all from one chord
(D, A, E and F sharp, so any two sound right together). Rising means it
is your turn, falling that it is Flash's, and none lasts a second, so
they never stand in the way of talking. The page and the phone play these
same recordings (the phone's app carries copies, made by write()).

A page setting, "voice-sounds", turns them off.
"""

from __future__ import annotations

import array
import functools
import io
import math
import wave
from pathlib import Path

RATE = 44100
# D5, E5, A5, D6 and F sharp 6, and the D below.
D4, D5, E5, A5, D6, FS6 = 293.66, 587.33, 659.26, 880.0, 1174.66, 1479.98

# name: (loudness, notes), a note being (when it starts, Hz, how long it
# rings, its own loudness, Hz it glides in from or 0).
SOUNDS: dict[str, tuple[float, tuple]] = {
    # Your turn: two mallets up, and a breath of the note above.
    "listening": (0.34, ((0.0, D5, 0.30, 0.8, 0.0),
                         (0.085, A5, 0.46, 1.0, 0.0),
                         (0.10, FS6, 0.30, 0.18, 0.0))),
    # Heard: one short, low, closed tap.
    "heard": (0.26, ((0.0, E5, 0.16, 1.0, 740.0),)),
    # Taken in while it works: a tiny drop into the pocket.
    "taken": (0.22, ((0.0, A5, 0.09, 0.8, 0.0),
                     (0.055, D5, 0.18, 1.0, 0.0))),
    # A longer piece of work is done.
    "done": (0.36, ((0.0, D5, 0.30, 0.8, 0.0), (0.09, A5, 0.34, 0.9, 0.0),
                    (0.18, D6, 0.62, 1.0, 0.0),
                    (0.18, FS6, 0.40, 0.25, 0.0))),
    # Voice mode closes: the first one, turned round.
    "closed": (0.30, ((0.0, A5, 0.26, 0.9, 0.0),
                      (0.095, D5, 0.44, 1.0, 0.0),
                      (0.095, D4, 0.40, 0.35, 0.0))),
    # Something went wrong: two soft knocks that don't go anywhere.
    "trouble": (0.32, ((0.0, 311.13, 0.16, 1.0, 0.0),
                       (0.15, 293.66, 0.26, 1.0, 0.0))),
}


def _mallet(t: float, hz: float, ring: float, glide: float) -> float:
    """A felt mallet on a bar, T seconds after it lands."""

    attack = min(1.0, t / 0.006)
    fade = math.exp(-t * 5.2 / ring)
    phase = 2 * math.pi * hz * t
    if glide:
        # Slides in from GLIDE to HZ within the first moments.
        k = 45.0
        phase += 2 * math.pi * (glide - hz) * (1 - math.exp(-k * t)) / k
    body = math.sin(phase) + 0.22 * math.sin(2 * phase) * math.exp(-t * 18)
    knock = 0.16 * math.sin(3.93 * phase) * math.exp(-t * 60)
    air = 0.05 * math.sin(phase * 1.003 + 0.5)
    return (body + knock + air) * attack * fade


@functools.cache
def make(name: str) -> bytes:
    """The sound NAME as a WAV."""

    if name not in SOUNDS:
        raise ValueError(f"no voice sound {name!r}")
    loud, notes = SOUNDS[name]
    seconds = max(at + ring for at, _, ring, _, _ in notes) + 0.06
    out = [0.0] * int(seconds * RATE)
    for at, hz, ring, own, glide in notes:
        start = int(at * RATE)
        for i in range(start, len(out)):
            out[i] += own * _mallet((i - start) / RATE, hz, ring, glide)
    peak = max(1e-6, max(abs(x) for x in out))
    tail = int(0.05 * RATE)
    samples = array.array("h")
    for i, x in enumerate(out):
        # Down to nothing at the end, so it never clicks.
        end = min(1.0, (len(out) - i) / tail)
        samples.append(int(x * loud * end / peak * 32767))
    held = io.BytesIO()
    with wave.open(held, "wb") as f:
        f.setnchannels(1)
        f.setsampwidth(2)
        f.setframerate(RATE)
        f.writeframes(samples.tobytes())
    return held.getvalue()


def write(folder: Path) -> list[Path]:
    """Every sound as voice-<name>.wav in FOLDER, for an app to carry."""

    folder.mkdir(parents=True, exist_ok=True)
    made = []
    for name in SOUNDS:
        path = folder / f"voice-{name}.wav"
        path.write_bytes(make(name))
        made.append(path)
    return made


if __name__ == "__main__":
    import sys

    for made in write(Path(sys.argv[1] if len(sys.argv) > 1 else ".")):
        print(made)
