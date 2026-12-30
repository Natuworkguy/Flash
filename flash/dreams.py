"""Dreams: what Flash learns overnight from the day's chats and ratings.

Once a night, while the user sleeps, Flash looks back over what happened
since its last dream for what it says about how the user likes things
done: the replies they rated (/good, /bad, the page's thumbs, and why),
and the times they put it right ("no, shorter", "i said the other
file"). What that adds up to it keeps as a few short lessons, and every
chat starts with them, beside the profile and memory.

Nothing is retrained: the model's weights stay exactly as they are. A
dream changes the lessons and nothing else, and the user can read, edit
and clear them in Settings > Memory.

Off until the user turns it on (DREAMS, kept in ~/.flash/settings.env like
Flash's other settings). Made to cost little:

- What to dream about is picked out by plain code, not by the model.
- Dreams go by the day: Flash dreams about a day only when the user
  liked or disliked a reply that day. A day with no like or dislike is
  never dreamt about, so a night after one makes no call at all.
  Corrections and praise from a day with a rating ride along with it,
  but never start a dream by themselves.
- A dream is one call with no tools, shown at most INPUT_CHARS of the
  day (around 1,500 tokens) and allowed OUTPUT_TOKENS of answer.
- The lessons are kept short (MOST_LESSONS lines, PROMPT_CHARS in the
  prompt), and the prompt that carries them is frozen for a session, as
  memory is, so a local model's cache of it holds.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

from .paths import FLASH_DIR

SETTING = "DREAMS"
AT_SETTING = "DREAM_AT"
MODEL_SETTING = "DREAM_MODEL"
DEFAULT_AT = "03:00"
_ON = ("1", "on", "true", "yes")

# How long after its time a dream still runs: past this, it waits for
# the next night rather than starting while the user is at work.
LATE_HOURS = 5
# The furthest back a dream looks, however long since the last one.
LOOK_BACK = 3 * 24 * 3600

# What one dream may cost.
INPUT_CHARS = 6000
OUTPUT_TOKENS = 500
# What it keeps.
MOST_LESSONS = 8
LESSON_CHARS = 200
PROMPT_CHARS = 900
# Ratings kept for the next dream, newest last.
MOST_RATINGS = 200
# Moments already dreamt about, so a chat seen again is not learned from
# twice.
MOST_SEEN = 600
# How much of one moment it is shown.
SAID_CHARS = 260
REPLY_CHARS = 320
# A message longer than this is a new ask, not a correction.
CORRECTION_CHARS = 400
# How many of each chat's last messages are looked through.
TAIL_MESSAGES = 60
# How long a dream stopped for the user's own turn waits to try again.
PAUSE_AFTER_CANCEL = 30 * 60
# The moments that can start a dream: a like or a dislike. A day without
# one is not dreamt about, however many corrections or words of praise
# it held.
RATED = ("good", "bad")

NO_CHANGE = "No change."

# Guards the ratings file and the dream in progress.
_lock = threading.Lock()

# The user putting a reply right, at the start of their next message.
CORRECTION = re.compile(
    r"^\W*(?:no+\b|nope\b|nah\b|not (?:that|what|quite|like that)\b|"
    r"wrong\b|that'?s (?:wrong|not)\b|stop\b|don'?t\b|do not\b|never\b|"
    r"please don'?t\b|too (?:long|short|much|many|wordy|formal|casual|"
    r"verbose|vague|slow)\b|(?:much |way |a lot |a bit )?(?:shorter|"
    r"longer|simpler|less)\b|i (?:said|meant|asked|told you)\b|actually\b|"
    r"instead\b|why did you\b|you (?:forgot|missed|didn'?t|ignored)\b|"
    r"that'?s not what\b|again,? (?:you|it)\b)",
    re.IGNORECASE,
)
# A word of praise for the reply before it.
PRAISE = re.compile(
    r"^\W*(?:perfect|great|nice|exactly|love (?:it|this|that)|"
    r"that'?s (?:it|perfect|great|exactly)|much better|spot on|"
    r"thanks?,? (?:that'?s )?(?:perfect|great|exactly))\b",
    re.IGNORECASE,
)

SYSTEM = f"""\
You are Flash, looking back over a day of work with the user while they \
sleep, to learn how they like things done. Below are the lessons you keep \
now, then the moments from the day that showed something: replies they \
rated, times they corrected you, and replies they praised.

Write your lessons out again as a list, one per line, each starting with \
"- ". Keep each lesson that still holds, fix any the day contradicts, add \
what the day taught, and drop any that only fit one task. A lesson is \
about how this user likes work done (length, tone, format, approach, what \
to check first), written as a short rule for yourself in under 25 words, \
with no chat titles, dates or quotes. Learn only what a moment shows; \
never guess. At most {MOST_LESSONS} lessons.

If the day taught nothing new and nothing needs fixing, answer exactly \
"{NO_CHANGE}" Answer with the list or that line, nothing else."""


# --- Settings ----------------------------------------------------------------


def _saved(name: str) -> str:
    from .notify import _saved as saved  # deferred: notify reads the env file

    return saved(name)


def enabled() -> bool:
    """Whether Flash dreams: off until the user turns it on. Read from the
    env file, so a keeper running elsewhere goes by what was set here."""

    return _saved(SETTING).strip().lower() in _ON


def _set(name: str, value: str) -> None:
    from .envfile import set_env_var
    from .paths import ENV_PATH

    os.environ[name] = value
    set_env_var(ENV_PATH, name, value)


def set_enabled(on: bool) -> bool:
    _set(SETTING, "1" if on else "0")
    refresh()
    return enabled()


def dream_at() -> str:
    """When a dream runs, as 'HH:MM'."""

    from . import mornings

    try:
        return mornings.parse_time(_saved(AT_SETTING)) or DEFAULT_AT
    except ValueError:
        return DEFAULT_AT


def set_dream_at(text: str) -> str:
    """Set when dreams run: '3', '3:30am', '02:15'. ValueError for
    anything that is not a time of day."""

    from . import mornings

    at = mornings.parse_time(text) or DEFAULT_AT
    _set(AT_SETTING, at)
    return at


# --- Where it is kept --------------------------------------------------------


def folder() -> Path:
    return FLASH_DIR / "dreams"


def lessons_path() -> Path:
    return folder() / "lessons.md"


def _state_path() -> Path:
    return folder() / "state.json"


def _ratings_path() -> Path:
    return folder() / "ratings.jsonl"


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.tmp")
    temp.write_text(text, encoding="utf-8")
    temp.replace(path)


def state() -> dict:
    with contextlib.suppress(OSError, ValueError):
        data = json.loads(_state_path().read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    return {}


def _save_state(data: dict) -> None:
    _write(_state_path(), json.dumps(data, indent=1))


def _clean(line: str) -> str:
    """One lesson as a plain line: no list mark, no markdown, cut short."""

    line = re.sub(r"^\s*(?:[-*+•]|\d+[.)])\s*", "", str(line or ""))
    line = line.replace("**", "").replace("__", "").replace("`", "")
    line = " ".join(line.split()).strip()
    if len(line) > LESSON_CHARS:
        cut = line[:LESSON_CHARS]
        line = (cut[:cut.rfind(" ")] if " " in cut else cut).rstrip(",;:")
    return line


def lessons() -> list[str]:
    """The lessons kept now, oldest first."""

    try:
        raw = lessons_path().read_text(encoding="utf-8")
    except OSError:
        return []
    out = []
    for line in raw.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        kept = _clean(line)
        if kept and kept not in out:
            out.append(kept)
    return out[:MOST_LESSONS]


def save_lessons(lines: Iterable[str]) -> list[str]:
    """Keep LINES as the lessons, cleaned and cut to MOST_LESSONS. The
    user's edit from Settings comes through here too."""

    kept: list[str] = []
    for line in lines:
        line = _clean(line)
        if line and line not in kept:
            kept.append(line)
    kept = kept[:MOST_LESSONS]
    if kept:
        _write(lessons_path(), "\n".join(f"- {line}" for line in kept) + "\n")
    else:
        lessons_path().unlink(missing_ok=True)
    refresh()
    return kept


def forget() -> None:
    """Clear the lessons and what was kept for the next dream."""

    for path in (lessons_path(), _ratings_path()):
        path.unlink(missing_ok=True)
    data = state()
    data.pop("seen", None)
    data["lessons_at"] = 0
    _save_state(data)
    refresh()


# --- In every chat -----------------------------------------------------------


def prompt_block() -> str:
    """The lessons for the system prompt, while dreams are on: "" when
    off or none yet. Read into learning's snapshot, which holds it still
    for a session, as it does memory, so a model's cache of the start of
    the prompt holds."""

    found = lessons() if enabled() else []
    kept: list[str] = []
    used = 0
    for line in found:
        if used + len(line) + 3 > PROMPT_CHARS:
            break
        kept.append(f"- {line}")
        used += len(line) + 3
    if not kept:
        return ""
    return (
        "=== Learned overnight ===\n"
        "How this user likes things done, learned from their ratings and "
        "corrections. Follow them unless they say otherwise.\n"
        + "\n".join(kept)
    )


def refresh() -> None:
    """The next chat starts with the lessons as they are now."""

    with contextlib.suppress(Exception):
        from . import learning  # deferred: learning loads the model client

        learning.refresh()


# --- What a dream is about ---------------------------------------------------


def _key(*parts: str) -> str:
    joined = "\x1f".join(" ".join(str(p or "").split()).lower() for p in parts)
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()[:16]


def _short(text: Any, most: int) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= most else text[:most].rstrip() + " [...]"


def noted_rating(
    messages: list,
    reply: str,
    good: bool,
    why: str = "",
    now: Optional[float] = None,
) -> bool:
    """Keep a rating for the next dream, while dreams are on. MESSAGES is
    the conversation, for what the user asked before REPLY."""

    if not enabled():
        return False
    asked = ""
    for message in reversed(list(messages or [])):
        if isinstance(message, dict) and message.get("role") == "user" \
                and isinstance(message.get("content"), str) \
                and message["content"].strip():
            asked = message["content"]
            break
    entry = {
        "at": time.time() if now is None else now,
        "good": bool(good),
        "why": _short(why, SAID_CHARS),
        "asked": _short(asked, SAID_CHARS),
        "reply": _short(reply, REPLY_CHARS),
    }
    path = _ratings_path()
    with _lock:
        kept = _ratings()
        kept.append(entry)
        kept = kept[-MOST_RATINGS:]
        _write(path, "".join(json.dumps(e) + "\n" for e in kept))
    return True


def unrated(reply: str) -> None:
    """A rating taken back: the next dream does not learn from it."""

    reply = _short(reply, REPLY_CHARS)
    with _lock:
        kept = _ratings()
        left = [e for e in kept if e.get("reply") != reply]
        if len(left) != len(kept):
            _write(_ratings_path(),
                   "".join(json.dumps(e) + "\n" for e in left))


def _ratings() -> list[dict]:
    try:
        raw = _ratings_path().read_text(encoding="utf-8")
    except OSError:
        return []
    out = []
    for line in raw.splitlines():
        with contextlib.suppress(ValueError):
            entry = json.loads(line)
            if isinstance(entry, dict):
                out.append(entry)
    return out


@dataclass
class Moment:
    """One thing from the day worth learning from."""

    kind: str          # "good", "bad", "correction" or "praise"
    said: str          # what the user said: their ask, or their correction
    reply: str         # what Flash had said
    why: str = ""
    at: float = 0.0

    @property
    def key(self) -> str:
        return _key(self.kind, self.said, self.reply, self.why)

    @property
    def rated(self) -> bool:
        return self.kind in RATED


def _text(message: dict) -> str:
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(str(part.get("text") or "") for part in content
                        if isinstance(part, dict))
    return ""


def _conversations(since: float) -> Iterable[tuple[float, list]]:
    """Every kept chat, the page's and the terminal's, changed since
    SINCE: (when it changed, its messages)."""

    from . import health, people, sessions, workspace

    with contextlib.suppress(OSError):
        for chat in workspace.load_chats():
            if chat.get("health"):
                # What was said about their health isn't dreamt about.
                continue
            if not people.can_see(str(chat.get("owner") or ""),
                                  bool(chat.get("shared")), people.OWNER):
                # Someone else's, on a Flash shared by a team: a dream is
                # the owner's.
                continue
            at = float(chat.get("updated") or 0)
            if at > since:
                yield at, chat.get("messages") or []
    with contextlib.suppress(OSError):
        for path in sessions.folder().glob("*.json"):
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(raw, dict) and not health.in_messages(
                    raw.get("messages")):
                at = float(raw.get("updated") or 0)
                if at > since:
                    yield at, raw.get("messages") or []


def corrections(messages: list, at: float = 0.0) -> list[Moment]:
    """The times in MESSAGES the user corrected or praised the reply just
    before: plain code, no model."""

    said: list[tuple[str, str]] = []
    for message in list(messages or [])[-TAIL_MESSAGES:]:
        if not isinstance(message, dict) or message.get("role") not in (
                "user", "assistant"):
            continue
        text = _text(message).strip()
        if text:
            said.append((message["role"], text))
    found = []
    for (before, reply), (who, text) in zip(said, said[1:]):
        if before != "assistant" or who != "user" \
                or len(text) > CORRECTION_CHARS:
            continue
        if CORRECTION.match(text):
            kind = "correction"
        elif PRAISE.match(text):
            kind = "praise"
        else:
            continue
        found.append(Moment(kind, _short(text, SAID_CHARS),
                            _short(reply, REPLY_CHARS), at=at))
    return found


def day_of(at: float) -> str:
    """The user's own calendar day AT fell on, as 'YYYY-MM-DD'."""

    return datetime.fromtimestamp(at, tz=timezone.utc).astimezone() \
        .strftime("%Y-%m-%d")


def gather(now: Optional[float] = None,
           since: Optional[float] = None) -> list[Moment]:
    """What the next dream is about: ratings first, then corrections and
    praise, newest first, less what was dreamt about before. Only days
    with a like or dislike count: what else happened on a day with none
    is left out."""

    now = time.time() if now is None else now
    data = state()
    if since is None:
        since = float(data.get("last") or 0)
    since = max(since, now - LOOK_BACK)
    seen = set(data.get("seen") or [])
    rated = [Moment("good" if e.get("good") else "bad",
                    str(e.get("asked") or ""), str(e.get("reply") or ""),
                    str(e.get("why") or ""), float(e.get("at") or 0))
             for e in _ratings() if float(e.get("at") or 0) > since]
    told: list[Moment] = []
    rated_days = {day_of(m.at) for m in rated}
    for at, messages in _conversations(since):
        if day_of(at) in rated_days:
            told.extend(corrections(messages, at))
    out: list[Moment] = []
    keys: set[str] = set()
    for moment in sorted(rated, key=lambda m: -m.at) + sorted(
            told, key=lambda m: -m.at):
        if moment.key in seen or moment.key in keys:
            continue
        keys.add(moment.key)
        out.append(moment)
    return out


def worth(moments: list[Moment]) -> bool:
    """Whether MOMENTS are worth a dream: only when the user liked or
    disliked at least one reply among them."""

    return any(m.rated for m in moments)


LABELS = {"good": "Rated good", "bad": "Rated bad",
          "correction": "They corrected you", "praise": "They praised it"}


def _quote(text: str) -> str:
    return "\n".join(f"   > {line}" for line in text.splitlines() or [""])


def messages(moments: list[Moment], kept: list[str]) -> tuple[list[dict],
                                                              list[Moment]]:
    """What the model is sent for a dream over MOMENTS, with the lessons
    KEPT now, cut to INPUT_CHARS: the messages, and the moments in them."""

    now_kept = "\n".join(f"- {line}" for line in kept) or "(none yet)"
    parts: list[str] = []
    used = len(now_kept)
    shown: list[Moment] = []
    for moment in moments:
        lines = [f"{len(shown) + 1}. {LABELS.get(moment.kind, moment.kind)}"
                 + (f" (why: {moment.why})" if moment.why else "")]
        if moment.kind in ("correction", "praise"):
            lines += ["   You had said:", _quote(moment.reply),
                      "   They answered:", _quote(moment.said)]
        else:
            if moment.said:
                lines += ["   They had asked:", _quote(moment.said)]
            lines += ["   Your reply:", _quote(moment.reply)]
        block = "\n".join(lines)
        if used + len(block) > INPUT_CHARS:
            break
        parts.append(block)
        used += len(block) + 1
        shown.append(moment)
    user = ("=== Lessons you keep now ===\n" + now_kept
            + "\n\n=== The day ===\n" + "\n".join(parts))
    return [{"role": "system", "content": SYSTEM},
            {"role": "user", "content": user}], shown


def parse(answer: str) -> Optional[list[str]]:
    """The lessons in the model's ANSWER; None when it said there is no
    change, or wrote no list."""

    found = []
    for line in (answer or "").splitlines():
        if re.match(r"^\s*(?:[-*+•]|\d+[.)])\s+\S", line):
            cleaned = _clean(line)
            if cleaned and cleaned not in found:
                found.append(cleaned)
    return found[:MOST_LESSONS] or None


# --- Dreaming ----------------------------------------------------------------


@dataclass
class Dream:
    """One night's dream, and what came of it."""

    started: float = field(default_factory=time.time)
    moments: int = 0
    before: list[str] = field(default_factory=list)
    after: list[str] = field(default_factory=list)
    called: bool = False
    error: str = ""
    done: bool = False

    @property
    def learned(self) -> list[str]:
        return [line for line in self.after if line not in self.before]

    @property
    def dropped(self) -> list[str]:
        return [line for line in self.before if line not in self.after]

    def summary(self) -> str:
        if self.error:
            return f"The dream failed: {self.error}"
        if not self.called:
            return ("No reply was liked or disliked that day, so Flash "
                    "didn't dream.")
        if not self.learned and not self.dropped:
            return "Dreamt, and nothing needed changing."
        said = []
        if self.learned:
            said.append(f"learned {len(self.learned)} new "
                        f"lesson{'s' if len(self.learned) != 1 else ''}")
        if self.dropped:
            said.append(f"let go of {len(self.dropped)}")
        return "Dreamt: " + " and ".join(said) + "."


_running: list[Dream] = []
_cancel = threading.Event()
# Set by ai.py, so a dream asks for the same context window as chats do:
# Ollama reloads a model whenever that changes.
chat_options: Callable[[], dict] = dict


def running() -> bool:
    with _lock:
        return bool(_running)


def cancel() -> None:
    """Stop a dream in progress, so the user's turn is not kept waiting
    behind it. It runs again on the next look."""

    _cancel.set()


def _model() -> tuple[str, str]:
    """The host and model a dream asks: DREAM_MODEL, else the chat's."""

    host = _saved("OLLAMA_HOST") or "http://localhost:11434"
    return host, _saved(MODEL_SETTING) or _saved("MODEL")


def _answer(client: Any, model: str, sent: list[dict]) -> str:
    """The model's answer, streamed so a cancel can cut it off."""

    options = {**(chat_options() or {}), "num_predict": OUTPUT_TOKENS}
    said: list[str] = []
    for chunk in client.chat(model=model, messages=sent, options=options,
                             stream=True):
        if _cancel.is_set():
            raise InterruptedError("dream cancelled")
        message = getattr(chunk, "message", None)
        if message is None and isinstance(chunk, dict):
            message = chunk.get("message")
        said.append(str((message.get("content") if isinstance(message, dict)
                         else getattr(message, "content", "")) or ""))
    return "".join(said)


def dream(
    now: Optional[float] = None,
    client: Any = None,
    model: str = "",
    night: str = "",
) -> Dream:
    """Dream once, now: gather the day, and only when it holds enough to
    learn from, ask the model once for the lessons, and keep them. NIGHT:
    the night it is the dream of, when the schedule started it; one asked
    for from Settings leaves that night's own still to come."""

    now = time.time() if now is None else now
    done = Dream(started=now, before=lessons())
    with _lock:
        if _running:
            done.error = "a dream is already running"
            done.done = True
            return done
        _running.append(done)
        _cancel.clear()
    data = state()
    try:
        moments = gather(now)
        done.moments = len(moments)
        done.after = list(done.before)
        if worth(moments):
            if client is None or not model:
                host, found = _model()
                model = model or found
                if not model:
                    raise ValueError("no model is set to dream with")
                if client is None:
                    from . import providers

                    client = providers.client(host)
            sent, shown = messages(moments, done.before)
            done.called = True
            answer = _answer(client, model, sent)
            fresh = parse(answer)
            if fresh is None and NO_CHANGE.rstrip(".").lower() \
                    not in answer.lower():
                raise ValueError("the model's answer held no lessons")
            if fresh is not None:
                done.after = save_lessons(fresh)
            seen = list(data.get("seen") or []) + [m.key for m in shown]
            data["seen"] = seen[-MOST_SEEN:]
            # Only a dream that ran moves on. A day with no rating is
            # never dreamt about, so nothing of it waits.
            data["last"] = now
    except InterruptedError:
        done.error = "cancelled"
    except Exception as exc:  # noqa: BLE001  (a dream never takes Flash down)
        done.error = str(exc) or exc.__class__.__name__
    finally:
        done.done = True
        if done.error == "cancelled":
            # Stopped for the user's own turn: tried again once they have
            # been quiet a while, not at the next look.
            data["paused_until"] = now + PAUSE_AFTER_CANCEL
        else:
            if night:
                data["day"] = night
            data["said"] = done.summary()
            data["at"] = now
            data["learned"] = done.learned
        with contextlib.suppress(OSError):
            _save_state(data)
        with _lock:
            if done in _running:
                _running.remove(done)
    return done


def tonight(now: Optional[float] = None) -> str:
    """The night whose dream is due at NOW, as the date its dream time
    fell on: "" when no dream time is near (it came LATE_HOURS ago, or
    more)."""

    stamp = time.time() if now is None else now
    when = datetime.fromtimestamp(stamp, tz=timezone.utc).astimezone()
    hour, minute = (int(x) for x in dream_at().split(":"))
    start = when.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if start > when:
        start -= timedelta(days=1)
    if when >= start + timedelta(hours=LATE_HOURS):
        return ""
    return start.strftime("%Y-%m-%d")


def due(now: Optional[float] = None) -> bool:
    """Whether tonight's dream is due: dreams are on, its time has come
    and is not long past, and tonight's has not run yet."""

    if not enabled():
        return False
    now = time.time() if now is None else now
    night = tonight(now)
    data = state()
    if not night or data.get("day") == night:
        return False
    return now >= float(data.get("paused_until") or 0)


def tick(now: Optional[float] = None,
         start: Callable[..., Any] = threading.Thread) -> bool:
    """Start tonight's dream when it is due, on a thread of its own. Run
    by the sparks keeper, beside good mornings and briefs."""

    if not due(now) or running():
        return False
    worker = start(target=dream, kwargs={"now": now, "night": tonight(now)},
                   daemon=True)
    worker.start()
    return True


def status() -> dict:
    """What Settings shows."""

    data = state()
    waiting = gather() if enabled() else []
    return {
        "on": enabled(),
        "at": dream_at(),
        "lessons": lessons(),
        "last": float(data.get("at") or 0),
        "said": str(data.get("said") or ""),
        "learned": list(data.get("learned") or []),
        "running": running(),
        "waiting": len(waiting) if waiting else 0,
        "rated": sum(1 for m in waiting if m.rated),
        "path": str(lessons_path()),
    }
