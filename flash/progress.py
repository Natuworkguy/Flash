"""A turn's milestones, for progress emails and for extensions that
want to follow along.

Flash's own progress emails (progress_mail.py) are sent from these, and
an extension can have them too.

An extension asks for them with "events" in its manifest:

    "events": {"run": ["python", "./events.py"],
               "on": ["turn-start", "plan", "ask", "turn-end"]}

and its program is run once for each, with the event as JSON on stdin:

    {"event": "turn-end", "turn": "3f2a9c1d", "source": "web",
     "chat": "8b1e", "title": "Fix the login tests",
     "request": "fix the login tests", "at": 1760100000.0,
     "ok": true, "summary": "All 14 pass now.", "error": "",
     "seconds": 252.4}

A quiet turn carries "quiet": true in each of its events: one the user
watches happen as it goes, like Flash's move in a game on a board in
the chat. There is nothing to tell them it began or finished, so a
program showing turns can leave it out; a question it waits on, or
an error, may still be worth showing. Progress emails leave it out.

"plan" carries "steps" ([{"text", "status"}]), "done", "total" and
"change" ("set", or "done" with the step's "index"), and "ask" the
"question" a step is waiting on the user for.

"mention" is a spark calling on the user with @user, in its report or
in its team's chat, whenever it happens, a turn or not (see pings.py):

    {"event": "mention", "spark": "k2", "name": "Scout",
     "handle": "@scout", "colour": "#d97757", "where": "team",
     "team": "t1", "text": "@user the deploy needs your sign-off",
     "at": 1760100000.0}

"case" is the user's headphones' case, as Flash's own app on their Mac
sees it (headphone_case.py): "did" is "open", "away" (closed with both
earbuds in it) or "snap" (shut and opened again at once), with "both" and
"battery" where it says them. It is no turn's either.

Only the turn the user is waiting on is reported: a turn is followed on
the thread it runs on, so a sub-agent's or a spark's work, on threads of
their own, is not. Events go out one at a time, in order, from a thread
of their own, so a slow program never holds a turn up; one that is too
slow to keep up has events dropped, not queued without end, though never
a turn-start or a turn-end.
"""

import json
import queue
import re
import subprocess  # nosec B404
import threading
import time
import uuid
from typing import Any, Optional

EVENTS = ("turn-start", "plan", "ask", "turn-end", "mention", "case")

QUEUE_SIZE = 64
SUMMARY_CHARS = 280

_turn = threading.local()
_queue: "queue.Queue[tuple[str, dict]]" = queue.Queue(maxsize=QUEUE_SIZE)
_worker: Optional[threading.Thread] = None
_worker_lock = threading.Lock()


def _subscribers(event: str) -> list:
    from . import extensions  # deferred: read on demand

    return [
        extension for extension in extensions.installed()
        if extension.events is not None and event in extension.events.on
    ]


def _deliver() -> None:
    from . import extensions, progress_mail

    while True:
        event, payload = _queue.get()
        if progress_mail.wants(event) and not payload.get("quiet"):
            progress_mail.handle(payload)
        for extension in _subscribers(event):
            try:
                subprocess.run(  # nosec B603 -- the user installed it
                    extensions.argv(extension, extension.events.run),
                    input=json.dumps(payload), text=True, encoding="utf-8",
                    errors="replace",
                    capture_output=True, timeout=extension.events.timeout,
                    env=extensions.environment(extension),
                    cwd=str(extension.path),
                )
            except (OSError, subprocess.SubprocessError):
                pass


def _shown(data: dict) -> dict:
    """DATA as an extension and a progress email are given it: a reply's
    voice cues ("[warm]") taken out, as it is shown anywhere else."""

    from .humanvoice import strip  # deferred: read on demand

    out = dict(data)
    for name in ("summary", "error", "question", "text"):
        if isinstance(out.get(name), str):
            out[name] = re.sub(r"[ \t]{2,}", " ", strip(out[name])).strip()
    if isinstance(out.get("steps"), list):
        out["steps"] = [{**step, "text": strip(step["text"]).strip()}
                        if isinstance(step, dict)
                        and isinstance(step.get("text"), str) else step
                        for step in out["steps"]]
    return out


def _emit(event: str, **data: Any) -> None:
    from . import progress_mail

    current = getattr(_turn, "now", None)
    if current is None or not (
        progress_mail.wants(event) or _subscribers(event)
    ):
        return
    _queue_event(event, {"event": event, **current, "at": time.time(),
                         **_shown(data)})


def tell(event: str, **data: Any) -> None:
    """EVENT, whatever turn this thread is in or not: for news that is
    no turn's, as a spark's @user."""

    if not _subscribers(event):
        return
    _queue_event(event, {"event": event, "at": time.time(),
                         **_shown(data)})


def _queue_event(event: str, payload: dict) -> None:
    global _worker

    with _worker_lock:
        if _worker is None or not _worker.is_alive():
            _worker = threading.Thread(target=_deliver, daemon=True)
            _worker.start()
    # When the programs cannot keep up an event is dropped, but never a
    # turn's start or end: an older event makes room for those, so what
    # follows a turn always hears that it ended.
    while True:
        try:
            _queue.put_nowait((event, payload))
            return
        except queue.Full:
            if event not in ("turn-start", "turn-end"):
                return
        try:
            _queue.get_nowait()
        except queue.Empty:
            pass


def begin(source: str, chat: str = "", title: str = "", request: str = "",
          quiet: bool = False) -> None:
    """A turn starts on this thread. One still open here is over: it
    ended without saying so. A QUIET one is watched as it happens (a
    move in a game on a board): its events say so."""

    end(False, error="Stopped.")
    _turn.now = {
        "turn": uuid.uuid4().hex[:8], "source": source, "chat": chat,
        "title": " ".join(str(title or "").split())[:120],
        "request": str(request or "").strip()[:SUMMARY_CHARS],
        **({"quiet": True} if quiet else {}),
    }
    _turn.started = time.monotonic()
    _turn.error = ""
    _turn.hushed = ""
    _emit("turn-start")


def failed(error: str) -> None:
    """What went wrong, for when this thread's turn ends."""

    if getattr(_turn, "now", None) is not None and not _turn.error:
        _turn.error = str(error or "").strip()[:SUMMARY_CHARS]


def end(ok: bool, summary: str = "", error: str = "") -> None:
    """This thread's turn is over: done, or not, and why. Nothing when
    no turn is open, so it is safe to call twice."""

    if getattr(_turn, "now", None) is None:
        return
    error = getattr(_turn, "error", "") or error
    ok = ok and not error
    # A spoken reply's first line may be only its cue: what is shown of
    # it counts.
    from .humanvoice import strip

    hushed = getattr(_turn, "hushed", "")
    if hushed:
        summary = hushed if ok else ""
    lines = [line for line in strip(str(summary or "")).splitlines()
             if line.strip()]
    _emit(
        "turn-end", ok=ok, summary=lines[0].strip()[:SUMMARY_CHARS]
        if lines else "", error="" if ok else (error or "Stopped."),
        seconds=round(time.monotonic() - _turn.started, 1),
    )
    _turn.now = None


def hush(summary: str) -> None:
    """This thread's turn read something private (health.py): SUMMARY is
    all that is told of its answer, its steps and its questions."""

    if getattr(_turn, "now", None) is not None:
        _turn.hushed = summary


def plan(steps: list[dict], change: str, index: int = 0) -> None:
    """The checklist was set out, or a step of it ticked."""

    if getattr(_turn, "hushed", ""):
        return
    done = sum(1 for step in steps if step.get("status") == "done")
    _emit(
        "plan", steps=[dict(step) for step in steps], done=done,
        total=len(steps), change=change, index=index,
    )


def ask(question: str) -> None:
    """The turn is waiting on the user's yes or no."""

    if getattr(_turn, "hushed", ""):
        question = "Flash has a question for you in the chat."
    _emit("ask", question=str(question or "").strip()[:SUMMARY_CHARS])
