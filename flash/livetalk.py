"""What is said to Flash out loud while something is already going on.

Two parts of a conversation that a plain "you talk, then I talk" leaves
out:

- Talking while Flash works (sort, side_messages): "make it blue
  instead" goes to the turn running now, "how's it going?" is answered
  at once without holding the work up, and "stop" stops it.
- Drawing while the user is still talking (Stretches, Line): with the
  whiteboard up, "draw a box, which is the head of a rocket" is cut
  into the stretches that can be acted on already. Each goes to Flash as
  it is said, and once the sentence is over the whole of it, heard
  properly, follows, so a word misheard on the way is put right.

The words come from the live listening model (voice.hear_live) or from a
phone that hears for itself; web.py runs the turns.
"""

from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass, field
from typing import Optional

from . import humanvoice

# While Flash works ----------------------------------------------------------

SETTING = "VOICE_ALONG"


def enabled() -> bool:
    """Whether Flash listens while it works, for more to add: off unless
    turned on. Talking over its answer stops it either way."""

    return (os.environ.get(SETTING) or "").strip().lower() in (
        "1", "on", "true", "yes")


_STOP = re.compile(
    r"^(?:(?:okay|ok|no|wait|hey|flash|please|oh|actually)[ ,]+)*"
    r"(?:stop(?: (?:it|that|this|now|there|working|please))*|cancel"
    r"(?: (?:it|that|this))?|never ?mind(?: (?:that|it))?|forget (?:it|that)|"
    r"(?:that's|thats) enough|abort)(?:[ ,]+(?:please|flash|now))*$")
_QUESTION = re.compile(
    r"^(?:(?:okay|ok|so|and|wait|hey|flash|um+|uh+|oh)[ ,]+)*"
    r"(?:what|what's|whats|how|how's|hows|why|when|when's|where|where's|"
    r"who|who's|is|are|do|does|did|have|has|was|were|any luck|"
    r"are we|you done|done yet)\b")


# Said to show they are listening, not to change anything.
_NODS = re.compile(
    r"^(?:(?:ok|okay|yeah|yes|yep|right|mm+|mhm|mm-?hm+|uh huh|cool|nice|"
    r"great|good|perfect|awesome|thanks|thank you|hm+|um+|uh+|oh|wow|sure|"
    r"got it|sounds good)[ ,]*)+$")


def sort(text: str) -> str:
    """What TEXT, said while a turn runs, is: "stop", "ask" (a question,
    which may have its answer at once), "steer" (anything else: it
    changes or adds to the work), or "" for nothing to act on, like an
    "okay"."""

    said = " ".join(re.sub(r"[^a-z0-9' ,]", " ", (text or "").lower())
                    .split()).strip(" ,")
    if not said or _NODS.match(said):
        return ""
    if _STOP.match(said):
        return "stop"
    if _QUESTION.match(said) or (text or "").rstrip().endswith("?"):
        return "ask"
    return "steer"


# Words that carry on a sentence, written small in the middle of one.
_JOINS = {"and", "but", "so", "or", "because", "that", "which", "who", "with",
          "to", "for", "from", "in", "on", "at", "of", "by", "about", "then",
          "when", "where", "if", "like", "the", "a", "an", "my", "your",
          "it", "is", "no", "wait", "actually", "also", "maybe", "please",
          "not", "just", "tomorrow", "today", "tonight", "what", "how",
          "can", "or", "as", "after", "before", "until", "into", "using"}


def join(first: str, rest: str) -> str:
    """Two halves of one sentence, heard apart because of a breath in the
    middle, as one."""

    first, rest = " ".join(first.split()), " ".join(rest.split())
    if not first or not rest:
        return first or rest
    word = re.sub(r"[^a-z']", "", rest.split()[0].lower())
    if word in _JOINS:
        rest = rest[0].lower() + rest[1:]
        first = first.rstrip(" .!?\u2026")
    return f"{first} {rest}"


PASS = "PASS"
SIDE_PROMPT = (
    "You are in a spoken conversation. While you work on something for "
    "the user, they have just said something else out loud. If you can "
    "answer it right now, from the conversation below, from what the work "
    "has done so far, or from what anybody knows, answer in one or two "
    "short spoken sentences, plainly, with no lists or markdown. How the "
    "work is going is one such question: say what has been done and what "
    "is being done, never how long it will take. "
    f"Reply with only the word {PASS} when it asks for or changes "
    "work, when answering needs something looked up, opened or run, or "
    "when you are not sure. It then goes to the work itself."
)
STEER_NOTE = (
    "[Said out loud while you were working. Take it into account from "
    "here, and carry on with the rest of the work. If it was plainly said "
    "to someone else in the room, leave it.]"
)


def side_messages(messages: list[dict], steps: list[str]) -> list[dict]:
    """A side question's MESSAGES (btw.context) asked the spoken way, with
    the last STEPS the work took, so "how is it going?" has an answer."""

    out = [{"role": "system", "content": SIDE_PROMPT}, *messages[1:-1]]
    done = [" ".join(str(s).split())[:120] for s in steps if str(s).strip()]
    if done:
        out.append({"role": "system", "content":
                    "Steps taken so far, the newest last: "
                    + "; ".join(done[-8:])})
    return [*out, messages[-1]]


def passed(answer: str) -> bool:
    """Whether a side ANSWER hands the words on to the work instead."""

    words = re.sub(r"[^a-z]", " ", (answer or "").lower()).split()
    return not words or words[0] == PASS.lower() and len(words) < 4 \
        or PASS in (answer or "").split()


# Drawing while they talk ----------------------------------------------------

# Something to draw is asked for in so many words, or, with the board up,
# by naming what goes on it.
_DRAW = re.compile(r"\b(?:draw|sketch|doodle)\b|"
                   r"\b(?:on|to|onto) the (?:white ?)?board\b")
_ON_BOARD = re.compile(
    r"\b(?:draw|sketch|doodle|write|put|add|make|label|circle|underline|"
    r"highlight|connect|join|link|erase|remove|move|colou?r|box|square|"
    r"arrow|line|triangle|title|heading|graph|chart|diagram)\b")
# Words a new part of the drawing starts with: what came before them is
# whole enough to act on.
_TURNS = {"which", "that's", "thats", "then", "and", "with", "now", "next",
          "inside", "under", "underneath", "above", "below", "around",
          "beside", "behind", "between", "plus"}
# "connect the box and the circle" has its "and" inside it.
_PAIRED = re.compile(r"\b(?:connect|between|join|link|both|from)\b")
_THING = re.compile(r"\b(?:it|this|that|here|there|one|them|the|a|an|two|"
                    r"three|four|five|some|another)\b \w+")
_OPEN_END = {"the", "a", "an", "of", "to", "in", "on", "at", "my", "its",
             "it's", "is", "and", "with", "which", "or", "by", "as", "called",
             "um", "uh", "like", "draw", "add", "make", "put", "write"}
FEWEST = 3          # words in a stretch cut while they go on talking
FEWEST_PAUSED = 2   # and in one they paused after
PAUSED = 0.35       # seconds of quiet that make a pause
MOST_STRETCHES = 24


def drawing(text: str, board: bool) -> bool:
    """Whether TEXT asks for something on the whiteboard. BOARD: one is up."""

    said = (text or "").lower()
    return bool(_DRAW.search(said) or board and _ON_BOARD.search(said))


def _bare(word: str) -> str:
    return re.sub(r"[^a-z0-9']", "", word.lower())


@dataclass
class Stretches:
    """Cuts one sentence, as it is heard, into what can be drawn already.

    feed() is given the words so far each time they change; live models
    change their mind about the last word or two, so those are left until
    more has been said, or the user pauses."""

    board: bool = False
    sent: int = 0                      # words handed out so far
    given: list[str] = field(default_factory=list)

    def feed(self, text: str, quiet: float = 0.0) -> str:
        """The next stretch to act on, or "" while there is none yet."""

        words = (text or "").split()
        if len(self.given) >= MOST_STRETCHES or len(words) <= self.sent:
            return ""
        rest = words[self.sent:]
        paused = quiet >= PAUSED
        end = 0
        if paused:
            end = len(rest)
            while end and _bare(rest[end - 1]) in _OPEN_END:
                end -= 1
            if end < min(FEWEST_PAUSED, len(rest)) or end < 1:
                end = 0
        else:
            # A word past the turn is there, so the turn itself is settled.
            for i in range(len(rest) - 2, FEWEST - 1, -1):
                if _bare(rest[i]) not in _TURNS:
                    continue
                before = " ".join(rest[:i])
                if _bare(rest[i]) == "and" and _PAIRED.search(before.lower()):
                    continue
                if _bare(rest[i - 1]) in _OPEN_END or \
                        not _THING.search(before.lower()):
                    continue
                end = i
                break
        if not end:
            return ""
        stretch = " ".join(rest[:end]).strip(" ,;")
        if not self.given and not drawing(stretch, self.board):
            return ""
        self.sent += end
        self.given.append(stretch)
        return stretch

    @property
    def said(self) -> str:
        return " ".join(self.given)


LIVE_NOTE = (
    "(You are hearing them live, while they are still talking, with the "
    "whiteboard in front of you both. What is above is only the beginning "
    "of what they are saying. Draw what is certain already, now, with the "
    "whiteboard tool, in as few calls as you can. Name the parts you draw, "
    "leave room around them for what may come next, and leave everything "
    "already on the board as it is. Say nothing yet: once it is drawn, "
    "answer with only \u2026 and you will hear the rest.)"
)
MORE_NOTE = (
    "[Still talking, and this comes straight after the words before it. "
    "Add it to what is on the board now: build on what you have drawn, by "
    "its name, and do not draw any of it again. Then answer with only "
    "\u2026 until you have heard the end.]"
)


def end_note(whole: str, said: str) -> str:
    """The end of a sentence heard live: all of it, heard properly."""

    return (
        "[They have finished that sentence. All of it, heard properly: "
        f"\"{whole.strip()}\". You have had this much of it so far: "
        f"\"{said.strip()}\". Draw what is left of it, if anything is, "
        "and change what you drew only where a word was misheard. Then "
        "say in one short sentence what is on the board, or answer what "
        "they asked.]"
    )


def silent(text: str) -> bool:
    """Whether a reply says nothing: the "\u2026" asked for above."""

    return not re.search(r"\w", humanvoice.strip(text or ""))


@dataclass
class Line:
    """One sentence being heard live for a chat's board."""

    id: str
    chat: str = ""
    cut: Stretches = field(default_factory=Stretches)
    pcm: bytearray = field(default_factory=bytearray)
    started: bool = False    # a stretch of it has gone to Flash
    refused: bool = False    # not to be drawn from as it is heard
    over: bool = False
    at: float = field(default_factory=time.monotonic)


# How long a turn waits for more words while the user is still talking.
WAIT = 12.0
MOST_LINES = 16


class Lines:
    """The sentences being heard now, by the id their recording has."""

    def __init__(self) -> None:
        self.lines: dict[str, Line] = {}

    def get(self, stream: str, chat: str = "", board: bool = False) -> Line:
        line = self.lines.get(stream)
        if line is None:
            while len(self.lines) >= MOST_LINES:
                del self.lines[next(iter(self.lines))]
            line = self.lines[stream] = Line(
                stream, chat, Stretches(board=board))
        line.at = time.monotonic()
        return line

    def take(self, stream: str) -> Optional[Line]:
        """The line STREAM was, over now, or None when nothing of it went
        to Flash."""

        line = self.lines.pop(stream, None)
        if line is None or not line.started:
            return None
        line.over = True
        return line

    def talking(self, chat: str) -> bool:
        """Whether a sentence for CHAT that Flash has begun on is still
        being said."""

        now = time.monotonic()
        return any(line.chat == chat and line.started and not line.over
                   and now - line.at < WAIT for line in list(
                       self.lines.values()))
