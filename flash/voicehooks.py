"""Extensions in the middle of a voice conversation.

An extension asks for them with "voice" in its manifest:

    "voice": {"run": ["python", "./voice.py"],
              "on": ["wake", "start", "state", "words", "heard",
                     "reply", "end"],
              "timeout": 5}

and its program is run once for each moment of a conversation held in
voice mode, with the moment as JSON on stdin. "source" says where:
"web" for the page's voice mode, "server" for a conversation Flash held
on its own microphone after "Hey Flash" with no page open (heyflash):

    {"event": "heard", "conversation": "k3j9x0aa2q", "source": "web",
     "at": 1760100000.0, "text": "what's on my calendar"}

Some moments are the extension's to change. For these Flash waits for
the program, and reads what it prints as JSON:

- wake: "Hey Flash" was heard. {"ignore": true} keeps voice mode off.
- heard: what the user said ("text"). {"text": ...} changes what Flash
  is asked; {"reply": ...} answers it instead, read aloud, and Flash is
  never asked; {"end": true} ends voice mode.
- reply: what Flash is about to say ("text"), as it is shown: tone and
  sound cues such as [warm] or [laugh] are kept for the voice and left
  out. {"text": ...} is read out instead.

An extension that only shows the conversation says so with "follows":
true beside "on". It is told of heard and reply with the rest, in the
background, and never waited for, so it costs no time before the answer.
It is given each reply as it grows: "text" is all of it so far, and
"final" is true once that is the whole.

Others are given a reply a stretch at a time, a sentence or so, as each
is about to be said: "text" is that stretch.

Several extensions are asked in turn, in the order they are installed,
each seeing the text as the one before left it; once one answers a
"heard", the rest are not asked. A program that fails, prints nothing,
or takes longer than its timeout changes nothing.

The others it is only told of, one at a time, in order, from a thread of
its own, so a slow program never holds the conversation up:

- start: voice mode began ("how": "wake" or "button").
- state: what voice mode is doing ("state": listening, hearing,
  thinking, speaking, paused or asking).
- words: what the user is saying, as they say it ("text"), and then,
  "final" true, what the listening model heard in its place.
- end: voice mode ended.

A conversation that goes on is told its "state" again every
ALIVE_SECONDS, the same state, so an extension showing it can tell it
from one left behind. The page keeps its conversation open by saying
so ("alive") as often; one whose page goes quiet for GONE_SECONDS, as
when it was closed, is ended for it. "start" and "end" are never
dropped, however slow the programs are.
"""

import json
import queue
import subprocess  # nosec B404
import threading
import time
from typing import Any, Optional

ASKED = ("wake", "heard", "reply")
TOLD = ("start", "state", "words", "end")
EVENTS = ASKED + TOLD
# What is said both ways: asked of those that may change it, and only told
# to those that just follow.
DECIDED = ("heard", "reply")
STATES = ("listening", "hearing", "thinking", "speaking", "paused",
          "asking", "setup")
HOWS = ("wake", "button")
SOURCES = ("web", "server")

DEFAULT_TIMEOUT = 5
QUEUE_SIZE = 64
TEXT_CHARS = 8000
# How often a conversation still going is told again, and how long a
# page's can go unheard from before it is taken to have gone.
ALIVE_SECONDS = 30.0
GONE_SECONDS = 90.0
KEEPER_SECONDS = 5.0

_queue: "queue.Queue[dict]" = queue.Queue(maxsize=QUEUE_SIZE)
_worker: Optional[threading.Thread] = None
_worker_lock = threading.Lock()
# Each conversation going on: its last state, where it is held, and
# when it was last heard from and last told.
_open: dict[str, dict] = {}
_open_lock = threading.Lock()
_keeper: Optional[threading.Thread] = None


def _listeners(event: str, follows: Optional[bool] = None) -> list:
    """The extensions that want EVENT: all of them, or only those that
    do (or do not) just follow the conversation."""

    from . import extensions  # deferred: read on demand

    return [
        extension for extension in extensions.installed()
        if extension.voice is not None and event in extension.voice.on
        and (follows is None or extension.voice.follows is follows)
    ]


def _followers(event: str) -> list:
    """Those told of EVENT in the background, waiting for nothing."""

    return _listeners(event, True if event in DECIDED else None)


def _run(extension: Any, payload: dict) -> str:
    """What EXTENSION's program printed for PAYLOAD; "" if it failed."""

    from . import extensions

    try:
        result = subprocess.run(  # nosec B603 -- the user installed it
            extensions.argv(extension, extension.voice.run),
            input=json.dumps(payload), text=True, encoding="utf-8",
            errors="replace", capture_output=True,
            timeout=extension.voice.timeout,
            env=extensions.environment(extension),
            cwd=str(extension.path), check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return result.stdout if result.returncode == 0 else ""


def _answer(printed: str) -> dict:
    """The JSON object a program printed, or {} for anything else."""

    printed = printed.strip()
    if not printed:
        return {}
    try:
        found = json.loads(printed)
    except ValueError:
        return {}
    return found if isinstance(found, dict) else {}


def _payload(event: str, conversation: str, data: dict) -> dict:
    source = str(data.get("source") or "")
    payload: dict = {
        "event": event, "conversation": str(conversation or "")[:32],
        "source": source if source in SOURCES else "web", "at": time.time(),
    }
    if "text" in data:
        payload["text"] = str(data.get("text") or "")[:TEXT_CHARS]
    if event == "state":
        state = str(data.get("state") or "")
        payload["state"] = state if state in STATES else "listening"
    if event == "start":
        how = str(data.get("how") or "")
        payload["how"] = how if how in HOWS else "button"
    if event == "words" or event == "reply" and "final" in data:
        payload["final"] = bool(data.get("final"))
    # Who said it, when Flash knows voices: "owner", a name, "guest" or
    # "unsure".
    if event == "heard" and data.get("speaker"):
        payload["speaker"] = str(data["speaker"])[:40]
    return payload


def wanted() -> bool:
    """Whether any extension follows voice mode at all, so the page need
    not tell Flash of every moment when none does."""

    return any(_listeners(event) for event in EVENTS)


def deciding() -> list[str]:
    """Which of the moments an extension may change are waited for: those
    one that does more than follow wants."""

    return [event for event in DECIDED if _listeners(event, False)]


def ask(event: str, conversation: str = "", **data: Any) -> dict:
    """EVENT, one of ASKED, put to every extension that wants it, in
    turn. Returns what they decided, between them:

    - wake: {"ignore": bool}
    - heard: {"text": str, "reply": str or None, "end": bool}
    - reply: {"text": str}
    """

    if event not in ASKED:
        raise ValueError(f"{event!r} is not asked of extensions")
    _touch(str(conversation or "")[:32])
    text = str(data.get("text") or "")[:TEXT_CHARS]
    decided: dict = {"ignore": False} if event == "wake" else {"text": text}
    if event == "heard":
        decided.update(reply=None, end=False)
    from .humanvoice import strip  # deferred: read on demand

    if event in DECIDED and data.pop("told", True):
        # The ones that only follow it hear of it too.
        tell(event, conversation, **data)
    for extension in _listeners(
            event, False if event in DECIDED else None):
        # A reply's tone and sound cues are for the voice alone: the
        # extension sees the words as shown, and handing those back
        # unchanged keeps the cues.
        shown = (" ".join(strip(text).split()) if event == "reply"
                 else text)
        answer = _answer(_run(
            extension, _payload(event, conversation, {**data, "text": shown}),
        ))
        if event == "reply" and answer.get("text") == shown:
            continue
        if event == "wake":
            if answer.get("ignore") is True:
                decided["ignore"] = True
                break
            continue
        if isinstance(answer.get("text"), str):
            text = answer["text"][:TEXT_CHARS]
            decided["text"] = text
        if event == "heard":
            if answer.get("end") is True:
                decided["end"] = True
                break
            if isinstance(answer.get("reply"), str) and answer["reply"]:
                decided["reply"] = answer["reply"][:TEXT_CHARS]
                break
    return decided


def _deliver() -> None:
    while True:
        payload = _queue.get()
        for extension in _followers(payload["event"]):
            _run(extension, payload)


def _queue_payload(payload: dict) -> None:
    """PAYLOAD, for the programs, in the background. When they cannot
    keep up a moment is dropped, not queued without end, but never a
    start or an end: an older moment makes room for those."""

    global _worker

    with _worker_lock:
        if _worker is None or not _worker.is_alive():
            _worker = threading.Thread(target=_deliver, daemon=True)
            _worker.start()
    while True:
        try:
            _queue.put_nowait(payload)
            return
        except queue.Full:
            if payload["event"] not in ("start", "end"):
                return
        try:
            _queue.get_nowait()
        except queue.Empty:
            pass


def _follow(event: str, conversation: str, data: dict) -> None:
    """What is known of CONVERSATION once EVENT is told of it."""

    now = time.monotonic()
    with _open_lock:
        if event == "end":
            _open.pop(conversation, None)
            return
        held = _open.get(conversation)
        if held is None:
            if event != "start" and event != "state":
                return
            held = _open[conversation] = {
                "state": "listening",
                "source": str(data.get("source") or "web"),
            }
        if event == "state":
            held["state"] = _payload(event, conversation, data)["state"]
        held["heard"] = held["told"] = now
    _keep()


def alive(conversation: str) -> None:
    """The page holding CONVERSATION is still there."""

    with _open_lock:
        held = _open.get(str(conversation or "")[:32])
        if held is not None:
            held["heard"] = time.monotonic()


def _touch(conversation: str) -> None:
    """CONVERSATION was heard from, and its extensions told of it."""

    with _open_lock:
        held = _open.get(conversation)
        if held is not None:
            held["heard"] = held["told"] = time.monotonic()


def _keep() -> None:
    global _keeper

    with _worker_lock:
        if _keeper is None or not _keeper.is_alive():
            _keeper = threading.Thread(target=_keeping, daemon=True)
            _keeper.start()


def _keeping() -> None:
    while True:
        time.sleep(KEEPER_SECONDS)
        _look_after()


def _look_after(now: Optional[float] = None) -> None:
    """Each conversation going on told again that it still is, and a
    page's that has gone quiet ended for it."""

    now = time.monotonic() if now is None else now
    ended, kept = [], []
    with _open_lock:
        for conversation, held in list(_open.items()):
            if (held["source"] != "server"
                    and now - held["heard"] > GONE_SECONDS):
                _open.pop(conversation)
                ended.append((conversation, held["source"]))
            elif now - held["told"] >= ALIVE_SECONDS:
                held["told"] = now
                kept.append((conversation, held["source"], held["state"]))
    for conversation, source in ended:
        if _listeners("end"):
            _queue_payload(_payload("end", conversation, {"source": source}))
    for conversation, source, state in kept:
        if _listeners("state"):
            _queue_payload(_payload("state", conversation,
                                    {"source": source, "state": state}))


def tell(event: str, conversation: str = "", **data: Any) -> None:
    """EVENT, one of TOLD, sent to every extension that wants it, in the
    background. Dropped, not queued without end, when they cannot keep
    up, except a start or an end."""

    if event not in TOLD + DECIDED:
        raise ValueError(f"{event!r} is not told to extensions")
    if not _followers(event):
        return
    if event == "reply":
        from .humanvoice import strip  # deferred: read on demand

        data["text"] = " ".join(strip(str(data.get("text") or "")).split())
    payload = _payload(event, conversation, data)
    _follow(
        event, payload["conversation"], {**data, "source": payload["source"]}
    )
    _queue_payload(payload)
