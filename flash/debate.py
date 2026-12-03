"""Debates: /debate, two sides arguing a question out.

The first side takes the answer it finds strongest and argues for it;
the second argues the strongest case against, and each answers the
other, ROUNDS times. Then a third voice, the chat's own model, sums it
up: where they agreed, where they did not, which arguments held, and
what the answer turns on. Each side can be its own model
("/debate alpha:8b vs beta:8b: question"), or both the chat's.

No tools: they argue from what they know and what the conversation
holds. The question and the summary join the conversation, so it can
go on from there ("which side do you buy?").
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any, Optional

from . import btw

ROUNDS = 2
MOST_ROUNDS = 10
# Until settled: the sides go on until they agree or one wins, checked
# after every round, up to this many rounds in case they never do.
MOST_UNTIL = 12
# Until one side wins: agreeing does not end it, only a winner does.
MOST_WIN = 20
# How much of the chat comes along, as for a side question.
HISTORY_CHARS = 12_000

USAGE = ("Give a question after /debate, like /debate should I rewrite "
         "this in Rust? Two models and how long: /debate alpha:8b vs "
         "beta:8b; rounds 4; question, \"until settled\" to go on until "
         "they agree or one side wins, or \"until one side wins\" to go on "
         "until there is a winner")

SIDES = ("For", "Against")

SIDE_PROMPT = """
You are one side of a debate, in front of the user, who wants to see a
question argued out before they decide. You are {me}; the other side is
{them}.
{stance}
- Argue, do not hedge: make your case as strongly as it honestly goes.
  Never invent facts, figures or sources; say so when you are unsure.
- Answer what the other side last said, point by point, before adding
  anything new. Concede a point that is right: it makes you credible.
- Keep each turn short: a few tight paragraphs or bullets at most.
- Do not address the user, sum up, or call it a tie; that is not yours.
""".strip()

UNTIL_STANCE = (" This debate goes on until you two agree or one of you "
                "wins. When the other side has convinced you, say so "
                "plainly (concede, or say you now agree) rather than "
                "arguing on for the sake of it.")
WIN_STANCE = (" This debate goes on until one of you wins; agreeing does not "
              "end it. Where you find you agree, move to the strongest point "
              "on which you still differ. Concede only when you truly have no "
              "answer left to the other side's case, and then say plainly "
              "that you concede.")

REFEREE_PROMPT = """
You referee a debate between {a} and {b}. Read where it has got to and
say whether it is settled, with exactly one word:
AGREED if the two sides now agree on the answer,
FOR if {a} has won: {b} conceded, or has no answer left to {a}'s case,
AGAINST if {b} has won the same way,
GOING if neither: they still disagree and both still have a case.
Reply with the one word and nothing else.
""".strip()

SETTLED = {"agreed": "the sides came to agree", "0": "{a} won",
           "1": "{b} won"}

FIRST = ("Open the debate: take the answer to the question you find most "
         "defensible, say it in one line, and argue for it.")
SECOND = ("Argue the strongest case against the other side's answer: a "
          "different answer, or why theirs fails.")

JUDGE_PROMPT = """
You have watched a debate between {a} and {b} on the user's question,
which the user may have steered along the way: weigh what they asked
for.
Sum it up for the user, plainly, with these headings:
**Where they agree**, **Where they disagree**, **What held up** (the
strongest arguments on each side, and any that fell apart),
**What it turns on** (the facts or priorities that decide it, so the
user can decide for themselves), and **My take**, in a sentence or two:
which way you lean and why, or what you would need to know.
Do not take a side in the other sections. Be brief.
""".strip()


VS_RE = re.compile(r"^(\S+)\s+vs\.?\s+(\S+)$", re.I)
ROUNDS_RE = re.compile(r"^rounds?\s*[:=]?\s*(\d{1,2})$", re.I)
UNTIL_RE = re.compile(
    r"^(?:(?:rounds?\s+)?(?:until|till)\s+(?:it\s+is\s+|it's\s+)?"
    r"(?:settled|agreed|(?:they|the\s+sides)\s+agree))$", re.I)
# Until a winner: agreeing is not an end.
WIN_RE = re.compile(
    r"^(?:(?:rounds?\s+)?(?:until|till)\s+(?:(?:someone|one(?:\s+side)?|a\s+side)"
    r"\s+wins?|(?:there\s+is\s+)?a\s+winner|one\s+of\s+them\s+wins|the\s+end)"
    r"|to\s+the\s+end|no\s+limit|winner\s+takes\s+all|fight\s+to\s+the\s+end)$",
    re.I,
)


def parse_full(text: str) -> dict:
    """What "/debate ..." asks for: {"question", "models", "rounds",
    "until"}. Parts go between semicolons, in any order: "a vs b" names a
    model for each side, "rounds N" how many times each speaks, "until
    settled" goes on until they agree or one wins ("settled"), "until one
    side wins" only until there is a winner ("win"), and the rest is the
    question: "/debate a vs b; rounds 4; Should I rewrite this in C?".
    "a vs b: question" still names the models, as it used to."""

    text = re.sub(r"^/debate\b", "", str(text or "").strip()).strip()
    models: list[str] = []
    rounds = 0
    until = ""
    asked: list[str] = []
    for part in text.split(";") if ";" in text else [text]:
        part = part.strip()
        vs = VS_RE.match(part)
        many = ROUNDS_RE.match(part)
        if vs and not models:
            models = [vs.group(1), vs.group(2)]
        elif many and not rounds:
            rounds = int(many.group(1))
        elif WIN_RE.match(part) and not until:
            until = "win"
        elif UNTIL_RE.match(part) and not until:
            until = "settled"
        elif part:
            asked.append(part)
    question = "; ".join(asked)
    if not models:
        # Model names have colons in them: a colon and a space ends them.
        found = re.match(r"^(\S+)\s+vs\.?\s+(\S+?):\s+(.+)$", question,
                         re.S)
        if found:
            question = found.group(3).strip()
            models = [found.group(1), found.group(2)]
    return {"question": question, "models": models,
            "rounds": max(1, min(rounds, MOST_ROUNDS)) if rounds else 0,
            "until": until or False}


def suggest(typed: str, models: list[str]) -> list[tuple[str, int, str]]:
    """What can come next in TYPED, what follows "/debate ": each as
    (text, how much of the end of TYPED it replaces, what it is). MODELS
    are the ones to offer for the sides."""

    done, _, seg = typed.rpartition(";")
    lead = seg.lstrip()
    found = re.match(r"^(\S+)\s+vs\.?\s+(\S*)$", lead, re.I)
    if found:
        q = found.group(2)
        return [(m, len(q), "the second side's model") for m in models
                if q.lower() in m.lower() and m != found.group(1)][:12]
    found = re.match(r"^(\S+)\s+(\S*)$", lead)
    if found and found.group(1) in models and \
            "vs".startswith(found.group(2).lower()):
        return [("vs ", len(found.group(2)), "then the second side's model")]
    found = re.match(r"^rounds?\s+(\d*)$", lead, re.I)
    if found:
        q = found.group(1)
        return [(f"{n}; ", len(q), "each side speaks this many times"
                 + (" (the usual)" if n == ROUNDS else ""))
                for n in range(1, MOST_ROUNDS + 1) if str(n).startswith(q)]
    if " " in lead:
        return []  # the question, being written
    word = lead.lower()
    out: list[tuple[str, int, str]] = []
    if not done and word and "more".startswith(word):
        out.append(("more", len(lead), "keep the last debate going"))
    if not re.search(r"(^|;)\s*rounds?\b", done, re.I) and \
            "rounds".startswith(word):
        out.append(("rounds ", len(lead), "how many times each side speaks "
                    f"({ROUNDS} if not said)"))
    if word and not re.search(r"(^|;)\s*until\b", done, re.I) and \
            "until".startswith(word):
        out.append(("until settled; ", len(lead),
                    "go on until they agree or one side wins"))
        out.append(
            (
                "until one side wins; ",
                len(lead),
                "go on until there is a winner (agreeing does not end it)",
            )
        )
    if not any(VS_RE.match(p.strip()) for p in done.split(";")):
        out += [(f"{m} ", len(lead), "the first side's model")
                for m in models if word in m.lower()][:12]
    return out


def parse(text: str) -> tuple[str, list[str]]:
    """The question in "/debate ..." or after it, and the models named
    for the sides, if any (parse_full has the rounds too)."""

    found = parse_full(text)
    return found["question"], found["models"]


def _history(messages: list[dict]) -> list[dict]:
    kept: list[dict] = []
    room = HISTORY_CHARS
    for message in reversed(messages):
        content = message.get("content")
        text = content.strip() if isinstance(content, str) else ""
        if message.get("role") not in ("user", "assistant") or not text:
            continue
        if len(text) > room:
            break
        kept.append({"role": message["role"], "content": text})
        room -= len(text)
    kept.reverse()
    return kept


# A turn the user put in to steer it, among the sides' turns.
USER = -1


def _transcript(turns: list[dict], names: list[str]) -> str:
    def who(side: int) -> str:
        return "The user, steering the debate" if side == USER \
            else names[side]

    return "\n\n".join(f"{who(t['side'])}:\n{t['text']}" for t in turns)


def run(
    question: str,
    client: Any,
    models: list[str],
    judge: str,
    history: Optional[list[dict]] = None,
    rounds: int = ROUNDS,
    options: Optional[dict] = None,
    say: Optional[Callable[[dict], None]] = None,
    stopped: Callable[[], bool] = lambda: False,
    turns: Optional[list[dict]] = None,
    steers: Callable[[], list[str]] = lambda: [],
    until: bool | str = False,
) -> dict:
    """Argue QUESTION out. MODELS are the two sides' (one for both, or
    two); JUDGE sums it up. TURNS goes on from a debate already had, for
    ROUNDS more. STEERS gives what the user has said to steer it since
    it last asked, taken in before each turn as a turn of theirs.

    SAY hears each piece as it comes: {"turn": n, "side": 0 or 1, "text":
    piece}, {"turn": n, "side": -1, "text": steer}, then {"summary":
    piece}. The whole debate, at the end: question, sides, turns,
    summary, and whether it was stopped.

    UNTIL goes on past ROUNDS until the sides agree or one wins, as the
    judge sees it after each round (up to MOST_UNTIL rounds): SAY hears
    {"settled": how} then, and the debate has "settled": "agreed", "0"
    or "1" (the side that won), or "" when it never was."""

    question = " ".join(str(question or "").split())
    if not question:
        raise ValueError(USAGE)
    models = (list(models) + list(models))[:2] if models else [judge] * 2
    same = models[0] == models[1]
    names = list(SIDES) if same else \
        [f"{SIDES[0]} ({models[0]})", f"{SIDES[1]} ({models[1]})"]
    say = say or (lambda event: None)
    until = until_mode(until)
    rounds = MOST_WIN if until == "win" else MOST_UNTIL if until else \
        max(1, min(int(rounds or ROUNDS), MOST_ROUNDS))
    settled = ""
    context = _history(history or [])
    turns = [dict(t) for t in turns or []]

    def take_steers() -> None:
        for steer in steers():
            steer = " ".join(str(steer or "").split())
            if steer:
                say({"turn": len(turns), "side": USER, "text": steer})
                turns.append({"side": USER, "text": steer})

    for _ in range(rounds):
        if settled or stopped():
            break
        for side in (0, 1):
            if stopped():
                break
            take_steers()
            spoken = sum(1 for t in turns if t["side"] != USER)
            stance = FIRST if not spoken else SECOND if spoken == 1 \
                else "Carry on: answer their last turn, and press your case."
            if turns and turns[-1]["side"] == USER:
                stance += (" The user has just steered the debate: take "
                           "what they said into account first.")
            if until:
                stance += WIN_STANCE if until == "win" else UNTIL_STANCE
            system = SIDE_PROMPT.format(me=names[side], them=names[1 - side],
                                        stance=stance)
            asked = [{"role": "system", "content": system}, *context,
                     {"role": "user", "content": f"The question: {question}"
                      + (f"\n\nThe debate so far:\n\n"
                         f"{_transcript(turns, names)}" if turns else "")
                      + f"\n\nYour turn, {names[side]}."}]
            n = len(turns)
            text = btw.ask(client, models[side], asked, options,
                           on_text=lambda piece, n=n, side=side: say(
                               {"turn": n, "side": side, "text": piece}),
                           stopped=stopped)
            if text:
                turns.append({"side": side, "text": text})
        if until and not stopped():
            settled = _referee(client, judge, question, turns, names,
                               options, stopped)
            # only a winner ends this one: agreeing is not the end of it
            if until == "win" and settled == "agreed":
                settled = ""
            if settled:
                say({"settled": settled_text(settled, names)})
    summary = ""
    if not stopped():
        take_steers()
    if any(t["side"] != USER for t in turns) and not stopped():
        ending = ""
        if until:
            ending = (f"\n\nIt ended because {settled_text(settled, names)}."
                      if settled else f"\n\nIt went {rounds} rounds and "
                      "never settled: say so.")
        asked = [{"role": "system",
                  "content": JUDGE_PROMPT.format(a=names[0], b=names[1])},
                 {"role": "user", "content": f"The question: {question}"
                  f"\n\nThe debate:\n\n{_transcript(turns, names)}"
                  + ending}]
        summary = btw.ask(client, judge, asked, options,
                          on_text=lambda piece: say({"summary": piece}),
                          stopped=stopped)
    return {"question": question, "sides": names, "models": models,
            "turns": turns, "summary": summary,
            "stopped": bool(stopped()),
            **({"until": until, "settled": settled} if until else {})}


def until_mode(until: Any) -> str:
    """How long a debate goes: "" its rounds, "settled" until the sides
    agree or one wins, "win" until one wins. True is "settled"."""

    if isinstance(until, str):
        word = until.strip().lower()
        if word in ("win", "winner", "wins"):
            return "win"
        return "settled" if word and word not in ("0", "false", "no",
                                                  "off") else ""
    return "settled" if until else ""


def settled_text(settled: str, names: list[str]) -> str:
    """How a debate settled, said: "the sides came to agree", "For won"."""

    return SETTLED.get(settled, "").format(a=names[0], b=names[1])


def _referee(client: Any, judge: str, question: str, turns: list[dict],
             names: list[str], options: Optional[dict],
             stopped: Callable[[], bool]) -> str:
    """Whether the debate has settled: "agreed", "0" or "1" for the side
    that won, or "" while it goes on (or when the judge cannot say)."""

    asked = [{"role": "system",
              "content": REFEREE_PROMPT.format(a=names[0], b=names[1])},
             {"role": "user", "content": f"The question: {question}"
              f"\n\nThe debate:\n\n{_transcript(turns, names)}"}]
    try:
        said = btw.ask(client, judge, asked, options, stopped=stopped)
    except Exception:  # noqa: BLE001 -- unsure is going on
        return ""
    word = re.sub(r"[^A-Z]", "", (said or "").strip().split("\n")[0]
                  .split(" ")[0].upper())
    return {"AGREED": "agreed", "FOR": "0", "AGAINST": "1"}.get(word, "")


def note(debate: dict) -> list[dict]:
    """What the conversation keeps of DEBATE, for it to go on from: the
    question, and the summary as the answer; stopped before one, what
    each side said."""

    head = (f"(A debate between {debate['sides'][0]} and "
            f"{debate['sides'][1]}, {len(debate['turns'])} turns")
    if debate.get("settled"):
        how = settled_text(debate["settled"], debate["sides"])
        head += f", ended when {how}"
    if debate.get("summary"):
        said = f"{head}. The summary:)\n\n{debate['summary']}"
    else:
        said = (f"{head}, stopped by the user before the end:)\n\n"
                + _transcript(debate["turns"], debate["sides"]))
    return [
        {"role": "user", "content": f"Debate this: {debate['question']}"},
        {"role": "assistant", "content": said},
    ]
