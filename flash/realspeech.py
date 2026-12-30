"""Telling somebody talking from the sounds around them.

A listening model always tries to hear words. Given a cough, a chair or a
fan it often finds some ("Fill my atmosphere"), and in voice mode those
would go to Flash as a message. Two things give them away:

- how sure the model was of them. Words really said score high, even
  short ones, even over a noisy room; words made out of a noise do not;
- whether there is a voice in the sound at all: a voice hums, at a pitch
  a throat can make, for much of the time it is loud. A knock, a rustle
  or running water does not. A whisper doesn't either, so sound without
  a voice in it is only noise when the words were not clear as well.

What is left is a cough heard as "uh-huh", and a real "um" or "mm-hm" to
somebody else: said alone, those are no message either (filler), unless
Flash had just asked something.
"""

from __future__ import annotations

import array
import math
import re
from operator import mul
from typing import Optional

RATE = 16000
# How sure the model has to be of a stretch of words, 0 to 1: under SURE
# they are taken for noise; under CLEAR, only with no voice in the sound;
# and under DOUBT, Flash is told that they may be.
SURE = 0.80
DOUBT = 0.87
CLEAR = 0.92
# The part of the loud moments that has to hum for there to be a voice,
# and for a model that doesn't say how sure it is.
VOICED = 0.25
VOICED_UNSURE = 0.10

_DOWN = 4                    # 16 kHz to 4: a pitch is far below that
_FRAME, _STEP = 160, 128     # 40 ms looked at, every 32
_LAGS = range(10, 54, 1)     # 400 Hz down to 75
_HUM = 0.6                   # how alike one wave is to the next
_LONGEST = 12 * RATE * 2     # as much of a recording as is looked at


def voiced(pcm: bytes) -> float:
    """The part of PCM's loud moments (16 kHz mono 16-bit) with a voice in
    them, 0 to 1. 0 for silence."""

    samples = array.array("h")
    samples.frombytes(pcm[:_LONGEST - _LONGEST % 2][:len(pcm) // 2 * 2])
    low = [sum(samples[i:i + _DOWN]) / _DOWN
           for i in range(0, len(samples) - _DOWN + 1, _DOWN)]
    frames = []
    for at in range(0, len(low) - _FRAME - _LAGS[-1], _STEP):
        frame = low[at:at + _FRAME + _LAGS[-1]]
        mean = sum(frame) / len(frame)
        frame = [v - mean for v in frame]
        frames.append((math.sqrt(sum(map(mul, frame, frame))
                                 / len(frame)), frame))
    if not frames:
        return 0.0
    loud = max(130.0, max(level for level, _ in frames) * 0.12)
    seen = hums = 0
    for level, frame in frames:
        if level < loud:
            continue
        seen += 1
        hums += _hums(frame)
    return hums / seen if seen else 0.0


def _hums(frame: list) -> bool:
    first = frame[:_FRAME]
    power = sum(map(mul, first, first))
    if not power:
        return False
    for lag in _LAGS:
        other = frame[lag:lag + _FRAME]
        alike = sum(map(mul, first, other))
        if alike > 0 and alike * alike > _HUM * _HUM * power * sum(
                map(mul, other, other)):
            return True
    return False


def noise(pcm: bytes, sure: Optional[float] = None, text: str = "") -> bool:
    """Whether TEXT, heard in PCM, was made out of a noise. SURE: how sure
    the model was of it, None when it doesn't say."""

    if sure is None:
        return voiced(pcm) < VOICED_UNSURE
    words = re.findall(r"[\w']+", text.lower())
    # A bark or an engine comes out as one word over and over.
    if sure < SURE or sure < CLEAR and len(words) > 2 and \
            len(set(words)) == 1:
        return True
    return sure < CLEAR and voiced(pcm) < VOICED


# Sounds made while listening or thinking, and what a cough is heard as.
_FILLER = re.compile(
    r"^(?:(?:u+h+|u+m+|e+r+m*|a+h+|o+h+|m+|h+m+|m+-?h+m+|uh-? ?huh|"
    r"uh-? ?uh|huh|phew|whoa|woo+)[ ,.!?\u2026-]*)+$", re.IGNORECASE)


def filler(text: str) -> bool:
    """Whether TEXT is only sounds, no words: "Um.", "Mm-hmm."."""

    return bool(_FILLER.match((text or "").strip()))


class Said(str):
    """Words heard, and how sure the model was of them (None: it doesn't
    say)."""

    sure: Optional[float] = None

    @classmethod
    def of(cls, text: str, tokens=()) -> Said:
        said = cls(text)
        known = [float(t.confidence) for t in tokens
                 if isinstance(getattr(t, "confidence", None), (int, float))]
        if known:
            said.sure = math.exp(sum(
                math.log(max(c, 1e-9)) for c in known) / len(known))
        return said


NOTE = (
    "What reached you may be misheard, or not meant for you: a noise or "
    "somebody else in the room. If it makes no sense as something said to "
    "you here, answer with only \u2026 and nothing is said."
)
