"""What makes a spoken answer start as soon as a person's would.

A turn said out loud is somebody waiting in silence. So while it is
spoken (Chat.heard) the model is asked for less before its first word:

- It answers straight away rather than reasoning at length first
  (quick_think). It still can: think_harder is offered as in any chat,
  and a chat told to think harder does.
- It is given the tools a conversation uses in full, and the long ones
  by name only (Kit). It asks for those it needs (more_tools) and has
  them for the rest of the conversation. Something that was said names
  most of them, and those are there from the start.
- A model running on this computer reads all that before anybody has
  spoken (warm), as voice mode opens, so only the words said are left.

Times keeps how long each spoken turn took, part by part, for the page to
show ("Reply times"). VOICE_QUICK=0 turns the first two off.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from collections import deque
from collections.abc import Callable, Iterable
from typing import Any, Optional

SETTING = "VOICE_QUICK"


def enabled() -> bool:
    """On unless turned off."""

    return (os.environ.get(SETTING) or "").strip().lower() not in (
        "0", "off", "false", "no",
    )


def quick_think(harder: Any) -> Any:
    """What to ask a model for to answer at once, from HARDER, what it
    takes to think longer (sysprompt.level_from): None for one that cannot
    reason apart from its answer, where there is nothing to ask."""

    if harder is None:
        return None
    # One that takes a level always reasons a little.
    return "low" if isinstance(harder, str) else False


# Tools --------------------------------------------------------------------

# Longer than this, as JSON, a tool waits by name unless a conversation
# uses it all the time.
LONG = 650
ALWAYS = {
    "shell", "read", "write", "edit", "open_page", "clock", "play_music",
    "calendar", "maps", "look_back", "search_chats", "smart_home",
    "screenshot", "agent", "headphones", "interact", "message_chat",
    "start_chat", "switch_model", "end_conversation", "think_harder",
    "wait_for", "guide_step", "remember", "remind_me", "ask_spark", "notes",
    "search_files", "web_search", "fetch", "read_email", "send_email",
    "messages", "reminders", "print", "computer_use", "find_document",
    "send_document",
}
# The most of others' tools (extensions', connected apps') offered in full:
# past this, theirs wait by name too, however short each is.
MOST_OTHERS = 24_000
MORE = "more_tools"
# Said in passing, what brings a tool along whose name isn't in the words.
_BRINGS = {
    "whiteboard": r"draw\w*|sketch\w*|doodle|board|diagram|graph|chart|"
                  r"write (?:it|that|this) (?:down|out)",
    "make_3d_model": r"3 ?d|model of|print(?:able)?",
    "test_3d_model": r"3 ?d",
    "play_chess": r"chess", "teach_chess": r"chess",
    "design_pcb": r"circuit|pcb|schematic",
    "make_midi": r"midi|melody|compose|tune|song",
    "tutor": r"teach|lesson|quiz|study|course|learn",
    "make_spark": r"spark", "flows": r"flows?|workflow",
    "table": r"table|spreadsheet", "canvas": r"canvas",
    "make_video": r"video",
    "music_video": r"music video|visuals?|film (?:this|it)",
    "image": r"image|picture|photo|draw",
    "play_realtime": r"games?", "debate": r"debate|argue",
    "science": r"molecule|protein|chemical|compound|dna",
    "widget": r"widget", "devtools": r"devtools|console",
}
_GENERIC = {"make", "play", "send", "test", "view", "find", "list", "open",
            "read", "your", "this", "that", "with", "from", "what", "have",
            "more", "tool", "tools", "user", "model", "chat", "file"}


def _name(tool: dict) -> str:
    return str((tool.get("function") or {}).get("name") or "")


def _about(tool: dict) -> str:
    """A tool in a few words, for the list of those that wait."""

    said = " ".join(str((tool.get("function") or {}).get("description")
                        or "").split())
    first = re.split(r"(?<=[.;:])\s", said, maxsplit=1)[0].rstrip(".;:")
    return first if len(first) <= 90 else first[:87].rsplit(" ", 1)[0] + "..."


def brought(names: Iterable[str], text: str) -> set[str]:
    """Those of the tools NAMES that what was said, TEXT, points at."""

    said = (text or "").lower()
    words = set(re.findall(r"[a-z0-9]{4,}", said)) - _GENERIC
    found = set()
    for name in names:
        parts = {p for p in re.split(r"[^a-z0-9]+", name.lower())
                 if len(p) >= 4} - _GENERIC
        asks = _BRINGS.get(name)
        if parts & words or asks and re.search(rf"\b(?:{asks})\b", said):
            found.add(name)
    return found


def used(messages: Iterable[dict]) -> set[str]:
    """The tools the model has called so far in MESSAGES."""

    found = set()
    for message in messages:
        for call in message.get("tool_calls") or []:
            function = call.get("function") if isinstance(call, dict) \
                else getattr(call, "function", None)
            name = function.get("name") if isinstance(function, dict) \
                else getattr(function, "name", "")
            if name:
                found.add(str(name))
    return found


class Kit:
    """The tools of one spoken conversation. The same ones in the same
    order each turn, those asked for added at the end: a model keeps what
    it has read of a conversation for as long as its start stays as it
    was."""

    def __init__(self) -> None:
        self.asked: list[str] = []
        self.waiting: dict[str, str] = {}

    def bring(self, names: Iterable[str]) -> None:
        for name in sorted(names):
            if name not in self.asked:
                self.asked.append(name)

    def offer(self, tools: list[dict], own: Iterable[str]) -> list[dict]:
        """Of TOOLS, those offered now, and more_tools for the rest. OWN:
        the names of Flash's own, not an extension's or an app's."""

        own = set(own)
        kept, waits, others = [], [], 0
        for tool in tools:
            name = _name(tool)
            size = len(json.dumps(tool, default=str))
            if name in ALWAYS:
                kept.append(tool)
            elif name in own:
                (waits if size > LONG else kept).append(tool)
            else:
                others += size
                (waits if size > LONG * 3 or others > MOST_OTHERS
                 else kept).append(tool)
        if not waits:
            return tools
        self.waiting = {_name(t): _about(t) for t in waits}
        by_name = {_name(t): t for t in waits}
        return [*kept, self._more(),
                *(by_name[n] for n in self.asked if n in by_name)]

    def _more(self) -> dict:
        listed = "; ".join(f"{n} ({about})" if about else n
                           for n, about in self.waiting.items())
        return {"type": "function", "function": {
            "name": MORE,
            "description": (
                "You can do more than the tools you see here: these are "
                "ready too, by name. Before you say that you can't do "
                "something, look here. Ask for the ones you need and you "
                "have them from your next step, for the rest of the "
                f"conversation: {listed}."),
            "parameters": {
                "type": "object",
                "properties": {"names": {
                    "type": "array", "items": {"type": "string"},
                    "description": "Their names, as listed."}},
                "required": ["names"],
            },
        }}

    def more(self, args: dict) -> str:
        """more_tools: those named are offered from the next step on."""

        names = args.get("names")
        if isinstance(names, str):
            names = re.split(r"[,\s]+", names)
        wanted = [str(n).strip() for n in names or [] if str(n).strip()] \
            if isinstance(names, list) else []
        there = [n for n in wanted if n in self.waiting]
        self.bring(there)
        gone = [n for n in wanted if n not in self.waiting]
        said = []
        if there:
            said.append(f"Ready now: {', '.join(there)}. Use them.")
        if gone:
            said.append(f"No tool called {', '.join(gone)} is waiting.")
        return " ".join(said) or "Name the tools you need."


# Ready before anybody speaks ------------------------------------------------

_warming = threading.Lock()
_warmed: dict[str, float] = {}
WARM_AGAIN = 240.0


def warm(model: str, ask: Callable[[], Any], local: Callable[[], bool],
         again: bool = False) -> bool:
    """ASK MODEL to read what every turn of the conversation starts with,
    so it is read by the time somebody has spoken. Only for one on this
    computer (LOCAL): elsewhere reading costs money, and it is quick.
    Once per model every WARM_AGAIN seconds, unless AGAIN."""

    if not model or not local():
        return False
    now = time.monotonic()
    if not again and now - _warmed.get(model, -WARM_AGAIN) < WARM_AGAIN:
        return False
    if not _warming.acquire(blocking=False):
        return False
    try:
        _warmed[model] = now
        ask()
        return True
    except Exception:  # noqa: BLE001  (the first turn reads it, then)
        _warmed.pop(model, None)
        return False
    finally:
        _warming.release()


# How long each turn took ---------------------------------------------------

# The parts of the wait, in order, as the page and the phone send them (in
# milliseconds) and as they are named to the user.
PARTS = (
    ("quiet", "Making sure you'd finished"),
    ("hear", "Hearing you"),
    ("send", "Sending it"),
    ("prepare", "Getting the turn ready"),
    ("model", "The model's first word"),
    ("sentence", "Its first few words"),
    ("speech", "Making the speech"),
)
MOST_TIMES = 20


class Times:
    """The last spoken turns, and how long each part of the wait was."""

    def __init__(self) -> None:
        self.rows: deque = deque(maxlen=MOST_TIMES)
        # What the server saw of each chat's turn running now.
        self._turns: dict[str, dict] = {}
        self._lock = threading.Lock()

    def sent(self, chat: str) -> None:
        with self._lock:
            while len(self._turns) > 32:
                del self._turns[next(iter(self._turns))]
            self._turns[chat] = {"sent": time.monotonic()}

    def asked(self, chat: str, model: str, tools: int, size: int) -> None:
        """The model was asked, with TOOLS tools and SIZE characters."""

        with self._lock:
            turn = self._turns.get(chat)
            if turn is not None and "asked" not in turn:
                turn.update(asked=time.monotonic(), model=model,
                            tools=tools, size=size)

    def word(self, chat: str, thinking: bool = False) -> None:
        """Its first word came, or the first of its reasoning."""

        key = "thought" if thinking else "first"
        with self._lock:
            turn = self._turns.get(chat)
            if turn is not None and "asked" in turn:
                turn.setdefault(key, time.monotonic())

    def tool(self, chat: str) -> None:
        """It used a tool before it said anything."""

        with self._lock:
            turn = self._turns.get(chat)
            if turn is not None and "first" not in turn:
                turn["used"] = turn.get("used", 0) + 1

    def done(self, chat: str, row: dict) -> dict:
        """ROW, a turn as the page or the phone timed it, with what was
        seen here added, and kept."""

        kept: dict = {"at": time.time(), "chat": chat,
                      "where": " ".join(str(row.get("where") or "page")
                                        .split())[:20]}
        for key in ("quiet", "hear", "send", "line", "speech", "total",
                    "filled"):
            try:
                kept[key] = max(0, min(600_000, round(float(row[key]))))
            except (KeyError, TypeError, ValueError):
                pass
        with self._lock:
            turn = self._turns.pop(chat, None) or {}
            if "asked" in turn:
                kept["prepare"] = round((turn["asked"] - turn["sent"]) * 1000)
                kept["model_name"] = turn["model"]
                kept["tools"] = turn["tools"]
                kept["size"] = turn["size"]
                kept["used"] = turn.get("used", 0)
                if "first" in turn:
                    kept["model"] = round(
                        (turn["first"] - turn["asked"]) * 1000)
                    if turn.get("thought", turn["first"]) < turn["first"]:
                        kept["thinking"] = round(
                            (turn["first"] - turn["thought"]) * 1000)
            # From sending it to having words to say: what of that was
            # neither the turn being got ready nor the model's.
            line = kept.pop("line", None)
            if line is not None:
                kept["sentence"] = max(
                    0, line - kept.get("prepare", 0) - kept.get("model", 0))
            self.rows.append(kept)
        return kept

    def listed(self, chats: Optional[Callable[[str], bool]] = None) -> dict:
        """The turns kept, newest first, in the chats CHATS allows."""

        with self._lock:
            rows = [r for r in self.rows if chats is None or chats(r["chat"])]
        return {"parts": [{"key": k, "label": label} for k, label in PARTS],
                "rows": list(reversed(rows)),
                "text": as_text(list(reversed(rows)))}


def as_text(rows: list[dict]) -> str:
    """ROWS to copy and send on: no words that were said are in them."""

    if not rows:
        return "No spoken turns timed yet."
    out = []
    for row in rows:
        head = time.strftime("%H:%M:%S", time.localtime(row["at"]))
        size = row.get("size")
        out.append(
            f"{head}  {row.get('total', 0) / 1000:.2f} s  on the "
            f"{row['where']}"
            + (f", {row['model_name']}" if row.get("model_name") else "")
            + (f", {row['tools']} tools, about {round(size / 4000)}k tokens"
               if size else "")
            + (f", {row['used']} tools used first" if row.get("used") else ""))
        out.append("    " + ", ".join(
            f"{label.lower()} {row[key]} ms"
            for key, label in PARTS if key in row)
            + (f" (of the model's, {row['thinking']} ms thinking)"
               if row.get("thinking") else ""))
    return "\n".join(out)
