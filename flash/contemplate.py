"""Contemplate: several minds take on one question at once, then one answer.

Think harder has one model reason longer. Contemplating has several go
at it side by side instead, each from its own angle, none seeing the
others: one works it through from first principles, one looks for what
would make the obvious answer wrong, one tries a different way in
altogether. They run at once, so it takes about as long as one of them.

Their takes are handed to the model answering the turn, marked as
drafts to weigh, not words to repeat: it keeps what holds up, settles
where they disagree, and answers with its tools as usual. So the answer
is still one answer, from the chat's own model, with the takes behind it.

No tools for the takes: they reason from what the conversation holds.
The turn that follows has its tools, and checks what they could not.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Optional

from . import btw

# How many takes, unless CONTEMPLATE_TAKES says otherwise.
TAKES = 3
MOST_TAKES = 6
# What a take may run to, so the answering model is not handed a book.
TAKE_CHARS = 6_000

USAGE = ("Give a question after /contemplate, like /contemplate why does "
         "the login test fail only on CI? Several takes reason it through "
         "at once, from different angles, then one answer weighs them.")

ANGLES = (
    ("From first principles",
     "Work it through from first principles, step by step. Check each "
     "step before you build on it."),
    ("Against the obvious",
     "Find the answer most people would give first, then look hard for "
     "what would make it wrong: a hidden assumption, an edge case, a fact "
     "that does not fit. Say whether it survives."),
    ("Another way in",
     "Come at it from a different direction than the usual one: another "
     "method, another framing, or working backwards from what a good "
     "answer must satisfy."),
    ("The careful sceptic",
     "Say what you are sure of, what you are not, and what would settle "
     "it. Never guess a fact to fill a gap."),
    ("The simplest thing",
     "Look for the simplest answer that fully works, and say what it "
     "leaves out."),
    ("The expert",
     "Answer as the most experienced person in this field would, with "
     "the pitfalls they know to watch for."),
)

TAKE_PROMPT = """
You are one of several minds working on the same question at once, each
from its own angle, none seeing the others. Your angle: {angle}
{how}

- Reason it out fully, then give your answer plainly at the end, under
  "Answer:".
- You have no tools here and cannot look anything up or run anything.
  Work from what you know and the conversation below; say where a check
  is needed rather than inventing a result.
- Never invent facts, figures or sources.
- Keep it tight: the reasoning that matters, not every thought.
""".strip()

NOTE_HEAD = (
    "[The user asked you to contemplate this message. Before you, {n} "
    "independent takes worked on it at once, each from its own angle and "
    "without tools. They are drafts for you to weigh, not words to repeat "
    "and not the user's: keep what holds up, settle where they disagree "
    "(and say how, where it matters), check with your tools what they "
    "could only guess, and give one answer.]"
)


def takes_wanted() -> int:
    """CONTEMPLATE_TAKES, else TAKES, kept to 2..MOST_TAKES."""

    try:
        wanted = int(os.environ.get("CONTEMPLATE_TAKES") or TAKES)
    except ValueError:
        wanted = TAKES
    return max(2, min(MOST_TAKES, wanted))


def question_of(line: str) -> Optional[str]:
    """The question after /contemplate, or None when LINE is not one."""

    line = line.strip()
    if line != "/contemplate" and not line.startswith("/contemplate "):
        return None
    return line[len("/contemplate"):].strip()


def messages_for(history: list[dict], question: str, angle: tuple) -> list:
    """What one take is asked with: its angle, the conversation's words
    (as a side question gets them) and the question."""

    asked = btw.context(history, question)
    asked[0] = {"role": "system",
                "content": TAKE_PROMPT.format(angle=angle[0], how=angle[1])}
    return asked


def run(
    question: str,
    history: list[dict],
    client: Any,
    model: str,
    n: int = 0,
    on_take: Optional[Callable[[int, str, str], None]] = None,
    stopped: Optional[Callable[[], bool]] = None,
    asker: Optional[Callable[..., str]] = None,
) -> list[dict]:
    """The takes on QUESTION, each {"angle", "text"}, in the order of
    their angles. They run at once; ON_TAKE(i, angle, text) hears each
    as it finishes. A take that fails is left out, so one bad call never
    sinks the rest. ASKER stands in for btw.ask (tests)."""

    asker = asker or btw.ask
    n = n or takes_wanted()
    angles = ANGLES[:max(1, min(n, len(ANGLES)))]

    def one(i: int) -> Optional[dict]:
        angle = angles[i]
        try:
            text = asker(client, model,
                         messages_for(history, question, angle),
                         stopped=stopped)
        except Exception:  # noqa: BLE001 -- one failed take is left out
            return None
        text = str(text or "").strip()
        if not text:
            return None
        if len(text) > TAKE_CHARS:
            text = text[:TAKE_CHARS].rstrip() + "\n[cut short]"
        if on_take is not None:
            on_take(i, angle[0], text)
        return {"angle": angle[0], "text": text}

    with ThreadPoolExecutor(max_workers=len(angles)) as pool:
        done = list(pool.map(one, range(len(angles))))
    return [t for t in done if t]


def note(takes: list[dict]) -> str:
    """The takes, as the note the answering model reads before it
    answers: empty when there are none."""

    if not takes:
        return ""
    parts = [NOTE_HEAD.format(n=len(takes))]
    for i, take in enumerate(takes, 1):
        parts.append(f"--- Take {i}: {take['angle']} ---\n{take['text']}")
    return "\n\n".join(parts)


def summary(takes: list[dict], wanted: int) -> str:
    """One line for the user on what ran: "3 takes in", "2 of 3 in"."""

    got = len(takes)
    if got == wanted:
        return f"{got} takes in. Weighing them."
    if not got:
        return "No take came back. Answering on its own."
    return f"{got} of {wanted} takes in. Weighing them."
