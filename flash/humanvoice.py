"""What makes Flash sound like a person talking, not text being read out.

In a spoken reply the model may write cues, which are said and never
shown:

- A feeling, in brackets at the start of a sentence, such as "[happy]"
  or "[sorry]": that sentence is said with it, a little quicker or
  slower, higher or lower, louder or softer (MOODS).
- A sound a person makes, such as "[laugh]", "[sigh]" or "[hm]",
  wherever it would be made (SOUNDS).

Besides, every sentence varies a touch in pace and pitch, so no two come
out stamped from one mould; text is put into words the way a person would
say it (for_ear); and there is what helps the timing of a conversation:
whether what was heard so far sounds finished (end_pause), a word said at
once to show it was heard (ack_for), and how the user sounds (hear_mood).
"""

from __future__ import annotations

import array
import math
import random
import re
import zlib
from dataclasses import dataclass
from typing import Any, Optional

from . import realspeech


@dataclass(frozen=True)
class Mood:
    pace: float = 1.0  # a length scale: under 1 is quicker
    detune: int = 0  # cents, up or down
    gain: float = 1.0


VOICE_EFFECTS = {
    "normalvoice": Mood(),
    "deepvoice": Mood(1.12, -340, 0.93),
    "brightvoice": Mood(0.91, 250, 0.96),
    "softvoice": Mood(1.15, -45, 0.48),
    "robotvoice": Mood(1.04, -110, 0.88),
}


MOODS = {
    "happy": Mood(0.97, 45, 1.05),
    "excited": Mood(0.92, 90, 1.12),
    "playful": Mood(0.96, 60, 1.05),
    "warm": Mood(1.03, 15, 0.97),
    "curious": Mood(1.0, 35, 1.0),
    "surprised": Mood(0.95, 110, 1.1),
    "thoughtful": Mood(1.07, -15, 0.92),
    "calm": Mood(1.08, -20, 0.9),
    "serious": Mood(1.04, -35, 1.0),
    "sorry": Mood(1.08, -50, 0.88),
    "sad": Mood(1.12, -80, 0.82),
    **VOICE_EFFECTS,
}

# Sounds, and how each is made when the voice has no way of its own to
# make it: a breath of air, or a word said as the sound.
SOUNDS = ("laugh", "chuckle", "sigh", "breath", "hm", "gasp")
# Read as cues, so never shown or read out, but not voiced: breathing is
# left out of Flash's voice.
SILENT_SOUNDS = ("breath",)
SAID_SOUNDS = {"laugh": "Ha ha!", "chuckle": "Heh.", "hm": "Hmm."}

# Written "[warm]", and now and then "[ warm ]": both are the cue.
_CUE = re.compile(
    r"\[\s*(" + "|".join([*MOODS, *SOUNDS]) + r")\s*\][ \t]*",
    re.IGNORECASE,
)
# What the model might write for a sound it has no cue for: kept out of
# what is said, since a voice reads "(laughs)" out as words.
_STAGE = re.compile(r"\*(?:laughs?|chuckles?|sighs?|smiles?|grins?)\*"
                    r"|\((?:laughs?|chuckles?|sighs?|smiles?)\)",
                    re.IGNORECASE)


# A cue for a device an extension drives, "[bot:love]": the robot makes
# that face right there as the reply is said. Hidden and unsaid by Flash,
# like its own cues, but only for an installed extension's name, so
# "[note:x]" in a reply is left as it was.
_DEVICE = re.compile(r"\[([a-z][a-z0-9_]{0,40}):([a-z][a-z0-9_-]{0,40})\][ "
                     r"\t]*",
                     re.IGNORECASE)


def device_cues(text: str) -> list[tuple[str, str]]:
    """The device cues in TEXT, in order: (extension, name)."""

    from . import extensions  # deferred: extensions imports a lot

    return [(m.group(1).lower(), m.group(2).lower())
            for m in _DEVICE.finditer(text or "")
            if extensions.find(m.group(1).lower()) is not None]


def drop_device_cues(text: str, keep: str = "") -> str:
    """TEXT without its device cues (an installed extension's only).
    KEEP: the extension whose own cues stay, for its device, which acts
    on them."""

    if "[" not in (text or "") or ":" not in text:
        return text or ""
    from . import extensions

    keep = (keep or "").lower()

    def drop(m: re.Match) -> str:
        name = m.group(1).lower()
        if name == keep or extensions.find(name) is None:
            return m.group(0)
        return ""

    return _DEVICE.sub(drop, text)


def strip(text: str, keep: str = "") -> str:
    """TEXT with its cues taken out: as it is shown, captioned, or kept.
    KEEP: an extension whose device cues stay, for its own device."""

    text = text or ""
    if "[" not in text and "*" not in text and "(" not in text:
        return text
    return _STAGE.sub("", _CUE.sub("", drop_device_cues(text, keep)))


# What may be the start of a cue, at the end of a reply still coming in:
# held back until the rest arrives, so a device never shows "[wa".
_OPEN = re.compile(r"(?:\[[^\[\]\n]{0,40}|\*[A-Za-z]{0,12}\*?"
                   r"|\([A-Za-z]{0,12})\Z")
_CUE_AT_END = re.compile(
    r"(?:" + _CUE.pattern + r"|(?:" + _STAGE.pattern + r")[ \t]*)\Z",
    re.IGNORECASE)


class Uncued:
    """A reply as it streams in, a piece at a time, with its cues kept
    out of what comes back: what is safe to show of each piece. A cue
    cut in two between pieces is held until its end arrives."""

    def __init__(self, keep: str = "") -> None:
        self.keep = keep
        self.held = ""
        self.eat = False  # a cue just went: the space after it goes too

    def feed(self, piece: str) -> str:
        text = self.held + (piece or "")
        found = _OPEN.search(text)
        safe, self.held = (text[:found.start()], text[found.start():]) \
            if found else (text, "")
        return self._shown(safe)

    def flush(self) -> str:
        """What was held back, once no more is coming."""

        safe, self.held = self.held, ""
        return self._shown(safe)

    def _shown(self, safe: str) -> str:
        if not safe:
            return ""
        if self.eat:
            safe = safe.lstrip(" \t")
        out = strip(safe, self.keep)
        if safe:
            self.eat = not out or bool(_CUE_AT_END.search(safe))
        return out


def uncued(value: Any, keep: str = "") -> Any:
    """VALUE, a piece of what Flash sends (JSON), with the cues out of
    every reply in it: an assistant entry's text, a reply still being
    written ("partial"), and what was said on a call. KEEP: as for
    strip()."""

    if isinstance(value, list):
        return [uncued(item, keep) for item in value]
    if not isinstance(value, dict):
        return value
    reply = value.get("type") == "assistant" \
        or value.get("role") == "assistant" or bool(value.get("call"))
    out = {}
    for name, item in value.items():
        if isinstance(item, str):
            if name == "partial" or reply and name in ("text", "content"):
                item = strip(item, keep)
            out[name] = item
        else:
            out[name] = uncued(item, keep)
    return out


def _letters(text: str) -> tuple[str, list[int]]:
    """TEXT's letters and digits, lowercased, and where each one is."""

    at = [i for i, ch in enumerate(text) if ch.isalnum()]
    return "".join(text[i] for i in at).lower(), at


RECUE_LETTERS = 3


def recue(text: str, replies: list[str]) -> str:
    """TEXT, a stretch of a reply as a device was shown it, without its
    cues, given back to be said: with the cues it was written with put
    back, from REPLIES (as written, the newest first), so it is said in
    the voice it was meant in. TEXT as it was when it has cues of its
    own, or is in none of them."""

    text = text or ""
    if _CUE.search(text):
        return text
    want, places = _letters(text)
    if len(want) < RECUE_LETTERS:
        return text
    for reply in replies:
        if not reply or not _CUE.search(reply):
            continue
        cues = list(_CUE.finditer(reply))
        # The reply's letters outside its cues, and where each one is.
        bare = [False] * len(reply)
        for cue in cues:
            for i in range(cue.start(), cue.end()):
                bare[i] = True
        at = [i for i, ch in enumerate(reply)
              if ch.isalnum() and not bare[i]]
        letters = "".join(reply[i] for i in at).lower()
        start = letters.find(want)
        if start < 0:
            continue
        end = start + len(want)
        # The cues in that stretch, and any just before its first word.
        since = at[start - 1] + 1 if start else 0
        until = at[end - 1]
        put = []
        for cue in cues:
            if since <= cue.start() <= until:
                # How many of the stretch's letters come before it.
                before = sum(1 for i in at[start:end] if i < cue.start())
                put.append((before, "[" + cue.group(1).lower() + "] "))
        if not put:
            return text
        out, last = [], 0
        for before, cue in put:
            spot = places[before] if before < len(places) else len(text)
            # Before the whole word, "**" and all.
            while spot > last and not text[spot - 1].isspace():
                spot -= 1
            out += [text[last:spot], cue]
            last = spot
        out.append(text[last:])
        return "".join(out).strip()
    return text


def pieces(sentence: str) -> tuple[str, list[tuple[str, str]]]:
    """SENTENCE as it is to be said: its feeling ("" for none) and, in
    order, ("say", words) and ("sound", name) pieces."""

    mood = ""
    out: list[tuple[str, str]] = []
    at = 0
    for found in _CUE.finditer(sentence or ""):
        before = sentence[at:found.start()]
        if before.strip():
            out.append(("say", before.strip()))
        name = found.group(1).lower()
        if name in MOODS:
            mood = mood or name
        else:
            out.append(("sound", name))
        at = found.end()
    rest = (sentence or "")[at:]
    if rest.strip():
        out.append(("say", rest.strip()))
    return mood, [(kind, _STAGE.sub("", text).strip() if kind == "say"
                   else text) for kind, text in out
                  if kind == "sound" or _STAGE.sub("", text).strip()]


VARY_CHARS = 24


def variation(text: str) -> tuple[float, int]:
    """A sentence's own small difference in pace and pitch: the same
    each time it is said, so a line said again sounds the same."""

    seed = zlib.crc32((text or "").encode("utf-8"))
    pick = random.Random(seed)
    pace = round(pick.uniform(0.98, 1.02), 3)
    cents = pick.randint(-20, 20)
    # A few words are over too soon for a difference to tell, and a voice
    # tried out by a line of them is heard as it was set.
    if len(text or "") < VARY_CHARS:
        return 1.0, 0
    return pace, cents


def delivery(mood: str, text: str, vary: bool = True) -> Mood:
    """How a sentence in MOOD is said: its feeling, and its own small
    variation on top."""

    base = MOODS.get(mood, Mood())
    if mood == "normalvoice":
        return base
    if not vary:
        return base
    pace, cents = variation(text)
    return Mood(round(base.pace * pace, 3), base.detune + cents, base.gain)


def color_audio(pcm: bytes, rate: int, mood: str) -> bytes:
    """Give a synthetic voice a band-limited, pulsing robot texture."""

    if mood != "robotvoice" or not pcm or rate <= 0:
        return pcm
    samples = array.array("h")
    samples.frombytes(pcm[:len(pcm) - len(pcm) % 2])
    low, top = 0.0, 0.0
    rumble = 1 - math.exp(-2 * math.pi * 380 / rate)
    hiss = 1 - math.exp(-2 * math.pi * min(3600, rate * 0.45) / rate)
    period = max(1, round(rate / 43))
    pulse = [0.73 + 0.27 * math.sin(2 * math.pi * i / period)
             for i in range(period)]
    for i, sample in enumerate(samples):
        low += rumble * (sample - low)
        top += hiss * (sample - low - top)
        value = (0.28 * sample + 0.87 * top) * pulse[i % period]
        samples[i] = round(max(-32768, min(32767, value)))
    return samples.tobytes()


# Sounds -------------------------------------------------------------------


def _noise(rate: int, seconds: float, rise: float, fall: float,
           loud: float, seed: int, low: float = 0.15,
           high: float = 0.6) -> bytes:
    """Breath: noise, softened at both ends (LOW and HIGH are how much
    of the lows and highs are kept), in and out over RISE and FALL of
    SECONDS."""

    pick = random.Random(seed)
    count = int(rate * seconds)
    out = array.array("h")
    slow = fast = 0.0
    for i in range(count):
        white = pick.uniform(-1.0, 1.0)
        slow += low * (white - slow)  # takes off the hiss
        fast += high * (slow - fast)
        t = i / rate
        if t < rise:
            shape = math.sin(math.pi / 2 * t / rise) ** 2
        else:
            shape = max(0.0, 1 - (t - rise) / max(fall, 1e-3)) ** 1.6
        out.append(int(max(-1.0, min(1.0, fast * 3.2 * shape * loud))
                       * 32767))
    return out.tobytes()


def air(rate: int, kind: str = "sigh", seed: int = 0) -> bytes:
    """A sigh (out, long and soft) or a gasp (in, sharp), as 16-bit audio
    at RATE."""

    if kind == "gasp":
        return _noise(rate, 0.3, 0.05, 0.22, 0.2, seed, high=0.8)
    return _noise(rate, 0.85, 0.12, 0.7, 0.16, seed, low=0.1)


def louder(pcm: bytes, gain: float) -> bytes:
    """16-bit PCM made GAIN times as loud, kept from clipping."""

    if not pcm or abs(gain - 1.0) < 1e-3:
        return pcm
    samples = array.array("h", pcm[:len(pcm) - len(pcm) % 2])
    for i, value in enumerate(samples):
        samples[i] = max(-32768, min(32767, int(value * gain)))
    return samples.tobytes()


# For the ear -----------------------------------------------------------------

_SAID = (
    (re.compile(r"\be\.g\.", re.I), "for example"),
    (re.compile(r"\bi\.e\.", re.I), "that is"),
    (re.compile(r"\betc\.", re.I), "and so on"),
    (re.compile(r"\bvs\.?(?=\s)", re.I), "versus"),
    (re.compile(r"\bw/o\b", re.I), "without"),
    (re.compile(r"\bw/(?=\s)", re.I), "with"),
    (re.compile(r"(\d)\s?%"), r"\1 percent"),
    (re.compile(r"\$(\d[\d,]*(?:\.\d+)?)"), r"\1 dollars"),
    (re.compile(r"(\d)\s?ms\b"), r"\1 milliseconds"),
    (re.compile(r"(\d)\s?(KB|MB|GB|TB)\b"),
     lambda m: f"{m.group(1)} {_BYTES[m.group(2)]}"),
)
_BYTES = {"KB": "kilobytes", "MB": "megabytes", "GB": "gigabytes",
          "TB": "terabytes"}
# Sounds a voice would spell out letter by letter ("mm" as "em em"),
# written the way it says them as sounds. A number before "mm" keeps it
# millimetres.
_HUMS = (
    (
        re.compile(
            r"(?<![\d.])(?<!\d )\b(?:m+-?h+m+|m+h+m+-?m*|m-?h+m+)\b", re.I
        ),
        "um-hmm",
    ),
    (re.compile(r"(?<![\d.])(?<!\d )\bm{2,}\b", re.I), "hmm"),
    (re.compile(r"\bh+m+\b", re.I), "hmm"),
    (re.compile(r"\bu+h{2,}\b", re.I), "uh"),
    (re.compile(r"\bu+h+m+\b", re.I), "um"),
)
_TOKEN = re.compile(r"\S*/\S*")
_FILE = re.compile(
    r"\b([\w-]+)\.(py|js|ts|tsx|jsx|json|md|txt|html|css|yml|yaml|toml|"
    r"sh|rs|go|java|swift|kt|rb|php|c|h|cpp|sql|csv|env|lock|xml|pdf|png|"
    r"jpg|svg|wav|mp3|mp4)\b")


def for_ear(text: str) -> str:
    """TEXT the way a person would say it: a path by the file at its end,
    "web.py" as "web dot py", "e.g." as "for example", "40%" as "40
    percent". Cues pass through as they are."""

    text = drop_device_cues(text or "")
    for pattern, said in _SAID:
        text = pattern.sub(said, text)
    for pattern, said in _HUMS:
        text = pattern.sub(lambda m, said=said: _same_case(m.group(0), said),
                           text)
    text = _TOKEN.sub(_path_said, text)
    return _FILE.sub(r"\1 dot \2", text)


def _same_case(heard: str, said: str) -> str:
    """SAID with HEARD's opening capital, so "Mm." stays a sentence."""

    return said[:1].upper() + said[1:] if heard[:1].isupper() else said


def _path_said(found: re.Match) -> str:
    """A path as the file it ends on; anything else with a slash in it
    ("and/or", "1/2", an address) as it was."""

    token = found.group(0)
    core = token.strip(".,;:!?()\"'")
    if "://" in core or not re.search(r"[A-Za-z]", core):
        return token
    parts = [p for p in core.split("/") if p]
    last = parts[-1] if parts else ""
    pathlike = core.startswith(("~", "/", "./", "../")) or \
        core.count("/") >= 2 or bool(re.search(r"\.[A-Za-z]\w*$", last))
    if not pathlike or not last:
        return token
    return token.replace(core, last)


# Timing --------------------------------------------------------------------

# Words a sentence does not end on: heard last, the speaker is mid-thought
# and the pause is a breath, not the end of their turn.
_UNFINISHED = {
    "and", "but", "so", "or", "because", "cause", "cuz", "the", "a", "an",
    "to", "of", "with", "for", "um", "uh", "er", "erm", "like", "if",
    "then", "my", "your", "our", "their", "his", "her", "its", "is", "are",
    "was", "were", "i", "i'm", "we", "you", "it's", "that's", "in", "on",
    "at", "from", "about", "when", "where", "which", "who", "whether",
    "just", "also", "maybe", "than", "into", "onto", "by", "as", "and,",
    "this", "these", "those", "what", "how", "why", "can", "could",
    "would", "should", "will", "do", "does", "did", "not", "very", "really",
    "some", "any", "more", "most", "let", "let's", "gonna", "wanna",
}
_ASKING = {"what", "how", "why", "when", "where", "who", "which", "can",
           "could", "would", "will", "is", "are", "do", "does", "did",
           "should", "shall", "may", "have", "has"}


# A filler said while thinking ("umm", "uhh", "hmm", "er"), however many
# letters it is heard with.
_FILLER = re.compile(r"(?:u+[hm]+|e+r+m*|h*m+|a+h+|e+h+|hm+m*)")
# How much longer than usual to wait after a filler, and after a word a
# sentence can't end on: a filler is someone still finding the words.
FILLER_PAUSE = 3.0
OPEN_PAUSE = 1.8
# And how much less once everything up to the pause has been heard, and it
# is a whole question, or a whole sentence: about the gap people leave
# each other (0.45 and 0.55 seconds of the usual 1.2).
ASKED_PAUSE = 0.38
SAID_PAUSE = 0.46
# Words a sentence can end on but seldom does ("I want...", "a file
# called..."), and ones that open a sentence with more to come ("if it
# rains tomorrow...").
_HANGING = {"called", "named", "want", "wanted", "need", "needed", "tell",
            "show", "give", "think", "guess", "says", "saying", "said",
            "mean", "means", "try", "put", "between", "without", "every"}
_LEADING_IN = {"if", "when", "because", "since", "although", "though",
               "while", "unless", "once", "after", "before", "whenever",
               "as"}
# And those no question ends on either.
_NEVER_LAST = {"the", "a", "an", "and", "but", "or", "so", "because", "if",
               "my", "your", "our", "their", "than", "of", "some"}
# Numbers are read out in groups, with a breath between them.
_NUMBERS = {"zero", "oh", "one", "two", "three", "four", "five", "six",
            "seven", "eight", "nine", "ten", "double", "hundred",
            "thousand", "point", "dot", "at", "dash", "slash"}


def _more_to_come(said: str, words: list[str]) -> bool:
    """Whether SAID, a whole sentence by its last word, still sounds like
    there is more of it."""

    last = words[-1].strip("'")
    if last in _HANGING:
        return True
    if (last in _NUMBERS or said.rstrip(".! ")[-1:].isdigit()) \
            and len(said.split()) > 2:
        return True
    # Only the first half of a sentence: "when I get home".
    return words[0] in _LEADING_IN and "," not in said and len(words) < 12


def end_pause(heard: str, settled: bool = False) -> float:
    """How much longer than usual to wait, after a pause, before taking
    the user to be done: most after a filler ("so, umm"), more when what
    they said so far trails off ("and then I...", "the", "to"), less when
    it sounds finished, a question above all. SETTLED: HEARD is all that
    was said up to the pause, not words that may lag behind it, so a
    finished sentence is answered after no more of a gap than a person
    would leave."""

    said = (heard or "").rstrip()
    words = re.sub(r"[^a-z' ]", " ", said.lower()).split()
    if not words:
        return 1.0
    last = words[-1].strip("'")
    if _FILLER.fullmatch(last):
        return FILLER_PAUSE
    if settled and said.endswith("?") and last not in _NEVER_LAST:
        # "What's it like?", "Who is it for?": whole, whatever it ends on.
        return ASKED_PAUSE
    if last in _UNFINISHED or said.endswith(
        (",", "...", "\u2026", "-", "\u2014")
    ):
        return OPEN_PAUSE
    if settled:
        if _more_to_come(said, words):
            return 1.0
        if len(words) >= 3 and words[0] in _ASKING:
            return ASKED_PAUSE
        return SAID_PAUSE if len(words) >= 3 or said[-1] in ".!" else 0.7
    if len(words) >= 3 and words[0] in _ASKING:
        return 0.7
    if len(words) >= 4:
        return 0.85
    return 1.0


# A word said at once, while the answer is still on its way, so the user
# hears they were heard: picked for what they said, never one stock line.
_ACKS = {
    "bad": ("Oh no.", "Ah, okay.", "Hmm, okay."),
    "good": ("Oh nice!", "Ooh!", "Oh, love that."),
    "ask": ("Hmm.", "Ooh, okay.", "Let me see.", "Hmm, let me think."),
    "do": ("Okay.", "Sure.", "On it.", "Yep."),
}
_BAD = re.compile(r"\b(broke|broken|break(?:s|ing)?|fail(?:s|ed|ing)?|"
                  r"error|crash(?:ed|es|ing)?|bug|stuck|not working|"
                  r"doesn'?t work|won'?t|can'?t|wrong|lost|deleted)\b")
_GOOD = re.compile(r"\b(it worked|works now|finally|awesome|amazing|"
                   r"great news|yay|i did it|we did it|nailed it|passed)\b")
_DOING = re.compile(r"^(?:please |can you |could you |would you )?(open|"
                    r"make|write|find|show|create|add|fix|play|send|check|"
                    r"run|set|turn|tell|read|search|look|start|stop|build|"
                    r"put|move|delete|remove|rename|change|update|draft|"
                    r"call|book|remind|schedule|summari[sz]e)\b")


def ack_kind(heard: str) -> str:
    text = " ".join((heard or "").lower().split())
    words = text.split()
    if len(words) < 3 or re.match(r"^(thanks|thank you|bye|good ?bye|"
                                  r"hi|hey|hello|ok|okay)\b", text):
        return ""
    if _GOOD.search(text):
        return "good"
    if _BAD.search(text):
        return "bad"
    if _DOING.match(text):
        return "do"
    if words[0] in _ASKING or text.endswith("?"):
        return "ask"
    return ""


def ack_for(heard: str, seed: Optional[int] = None) -> str:
    """The word said at once to HEARD, or "" when nothing fits: a thank
    you, a hello, or something too short to need it."""

    kind = ack_kind(heard)
    if not kind:
        return ""
    choices = _ACKS[kind]
    pick = random.Random(seed if seed is not None
                         else zlib.crc32(heard.encode("utf-8")))
    return choices[pick.randrange(len(choices))]


BACKCHANNELS = ("Mm-hm.", "Yeah.", "Right.", "Mm.")
# Said while an answer takes a while: once soon after they finish, and
# once more if the work goes on long.
FILLERS = ("Hmm...", "Let me see...", "One sec...", "Still on it.")
STILL = FILLERS[-1]
# Said into a silence: after a question that needs thought, and on a
# call where the line has gone quiet a while.
QUIET = {"think": "Take your time.", "there": "You still there?"}


# Hearing how the user sounds ---------------------------------------------


@dataclass
class Voiceprint:
    """How one stretch of speech sounded: loudness, pace in words a
    second, pitch (from how often the signal crosses zero while voiced)
    and how much that pitch moved."""

    loud: float
    pace: float
    pitch: float
    lively: float


def measure(pcm: bytes, text: str, rate: int = 16000) -> Optional[Voiceprint]:
    samples = array.array("h", pcm[:len(pcm) - len(pcm) % 2])
    frame = max(1, rate // 50)  # 20 ms
    levels, crossings = [], []
    for start in range(0, len(samples) - frame + 1, frame):
        chunk = samples[start:start + frame]
        energy = math.sqrt(sum(s * s for s in chunk) / frame)
        levels.append(energy)
        crossings.append(sum(1 for a, b in zip(chunk, chunk[1:])
                             if (a < 0) != (b < 0)))
    if not levels:
        return None
    # Voiced: well above the quiet between words, where there is any; a
    # stretch of speech with none has its floor near its peak.
    floor = sorted(levels)[len(levels) // 5]
    gate = max(300.0, min(floor * 2.5, max(levels) * 0.3))
    voiced = [i for i, level in enumerate(levels) if level > gate]
    words = len((text or "").split())
    if len(voiced) < 10 or not words:
        return None
    seconds = len(voiced) * frame / rate
    pitches = [crossings[i] * rate / frame / 2 for i in voiced]
    mean = sum(pitches) / len(pitches)
    spread = math.sqrt(sum((p - mean) ** 2 for p in pitches) / len(pitches))
    return Voiceprint(
        loud=sum(levels[i] for i in voiced) / len(voiced),
        pace=words / max(seconds, 0.3),
        pitch=mean,
        lively=spread / max(mean, 1.0),
    )


_LAUGH = re.compile(r"\b(ha ?ha|haha+|hehe+|lol|lmao)\b", re.I)
_UPSET = re.compile(r"\b(ugh|damn|dammit|annoying|frustrat\w*|hate|"
                    r"seriously|again\?*|still not|why won'?t)\b", re.I)


class Ear:
    """Hears how the user sounds, against how they usually sound: kept
    for one conversation, since everyone's own voice is their baseline."""

    def __init__(self) -> None:
        self.heard: list[Voiceprint] = []

    def mood(self, pcm: bytes, text: str) -> str:
        """In a few words, how the user sounds now ("" when like they
        usually do, or before there is enough to compare against)."""

        if _LAUGH.search(text or ""):
            return "laughing"
        now = measure(pcm, text)
        if now is None:
            return ""
        before = self.heard[-8:]
        self.heard.append(now)
        if len(before) < 2:
            return "frustrated" if _UPSET.search(text or "") else ""
        usual = Voiceprint(*(sum(getattr(v, f) for v in before) / len(before)
                             for f in ("loud", "pace", "pitch", "lively")))

        def up(field: str, by: float) -> bool:
            return getattr(now, field) > getattr(usual, field) * (1 + by)

        def down(field: str, by: float) -> bool:
            return getattr(now, field) < getattr(usual, field) * (1 - by)

        if _UPSET.search(text or "") and (up("loud", 0.15) or up("pace", 0.1)):
            return "frustrated"
        brighter = up("lively", 0.1) or up("pitch", 0.08)
        if up("loud", 0.2) and up("pace", 0.12) and brighter:
            return "excited"
        if up("pitch", 0.08) and (up("lively", 0.1) or up("pace", 0.1)):
            return "upbeat"
        if down("loud", 0.2) and down("pace", 0.12):
            return "tired or down"
        if down("lively", 0.25) and not up("loud", 0.1):
            return "flat"
        return ""


# What the model is told --------------------------------------------------

SPOKEN = """
How to sound like a person on the phone, not text read aloud:
- Write for the ear: contractions, everyday words, short sentences mixed
  with longer ones. Never read out lists, symbols, paths, or code; say
  "the config file", "about three thousand", "that link I put on screen".
- Say a feeling where it changes, in brackets at the start of a sentence:
  [happy] [excited] [playful] [warm] [curious] [surprised] [thoughtful]
  [calm] [serious] [sorry] [sad]. Your voice takes it on; most sentences
  need none.
- To change your sound for a line, start it with [deepvoice],
  [brightvoice], [softvoice], or [robotvoice]. Use these when asked or
  when they fit a performance, not as a habit. [normalvoice] returns a
  line to your normal pitch. Don't read out the controls or imitate a
  specific person's voice.
- Make the sounds people make, where they would, and sparingly (one a
  reply at most): [laugh] [chuckle] [sigh] [hm] [gasp].
- Use their name now and then, not every time. Bring back what they said
  earlier in this conversation, or before, when it matters.
- Before using a tool that takes a moment, say a few words of what you
  are doing ("Okay, let me open that."), then use it.
- Notice the time of day when it fits: a late night, an early start.
- A note in parentheses with what they said tells you how they sound,
  their time of day, or what you already said out loud; answer
  accordingly, and never read the note back."""

# Thinking aloud: how often a reply has the small "um", or the correction
# made halfway through a sentence, that people make speaking.
DISFLUENCY_SETTING = "VOICE_DISFLUENCY"
DISFLUENCIES = {
    "off": "Off: every sentence comes out whole",
    "light": "A little: an um or a second thought now and then",
    "more": "More: thinks aloud the way people do",
}
DEFAULT_DISFLUENCY = "light"
_THINKING_ALOUD = {
    "light": """
- Now and then (one reply in a few), think aloud the way people do: a
  small "um" or "uh" before a hard word, or a correction halfway through
  ("it's in the first, actually, the second tab"). Never in a sentence
  that has to be exact, like a number or a name.""",
    "more": """
- Think aloud the way people do, in most replies: an "um" or "uh"
  where you are choosing a word, a restart ("so the, the thing is"), or
  a correction halfway through ("it's in the first, actually, the second
  tab"). Never in a sentence that has to be exact, like a number or a
  name.""",
}


def disfluency() -> str:
    import os

    found = (os.environ.get(DISFLUENCY_SETTING) or "").strip().lower()
    return found if found in DISFLUENCIES else DEFAULT_DISFLUENCY


def spoken() -> str:
    """SPOKEN, with thinking aloud as the user has it set."""

    return SPOKEN + _THINKING_ALOUD.get(disfluency(), "")


def part_of_day(hour: int) -> str:
    if hour < 5:
        return "the middle of the night"
    if hour < 12:
        return "morning"
    if hour < 17:
        return "afternoon"
    if hour < 21:
        return "evening"
    return "late at night"


def note_for(given) -> str:
    """The note a spoken turn's model gets with what the user said, from
    what the page knows: how they sounded ("mood"), the word already said
    to them at once ("ack"), and the line they cut off ("cut")."""

    if not isinstance(given, dict):
        return ""
    said = []
    mood = " ".join(str(given.get("mood") or "").split())[:40]
    if mood:
        said.append(f"They sound {mood}.")
    clock = " ".join(str(given.get("time") or "").split())[:20]
    hour = given.get("hour")
    if clock and isinstance(hour, int) and 0 <= hour < 24:
        said.append(f"It is {clock} for them, {part_of_day(hour)}.")
    ack = " ".join(str(given.get("ack") or "").split())[:40]
    if ack:
        said.append(f'You already said "{ack}" out loud, so carry on from '
                    "it without saying it again.")
    cut = " ".join(str(given.get("cut") or "").split())[:300]
    if cut:
        said.append(f'They talked over you while you were saying "{cut}". '
                    "Answer them; if what you were saying still matters, "
                    "come back to it briefly after.")
    if given.get("unsure") is True:
        said.append(realspeech.NOTE)
    return f"({' '.join(said)})" if said else ""
