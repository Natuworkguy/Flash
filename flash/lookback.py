"""Recall: the user's own messages, mail, calendar and past chats, looked
back through, so "where did I eat with Dylan last year?" is answered with
the message it was read from, and where to open it.

One index on this computer holds a passage for each stretch of a
conversation in Messages, each email in the inbox and in sent mail, each
calendar event, and each thing said in a past chat with Flash. A question
is answered in two passes: SQLite's full text search picks the passages
that share its words (or, without it, every passage in its time and with
its person), then filesearch ranks those by their words (BM25) and, when
an embedding model is set and served on this computer, by what they mean.

Nothing leaves the computer. The index is ~/.flash/recall.db, readable
only by its owner, and meaning is only asked of an Ollama on this
computer, never a hosted one. Messages are only read once the user has
let Flash read them (/computer on imessage_read). Recall can be turned
off, a source at a time or as a whole, and the index cleared, with
/recall or in Settings > Memory > Recall.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import sqlite3
import threading
import time
from dataclasses import dataclass, field
from email.utils import getaddresses, parseaddr
from typing import Any, Optional
from urllib.parse import quote, urlparse

from . import filesearch, pastchats
from .paths import FLASH_DIR

SETTING = "RECALL"
SOURCES_SETTING = "RECALL_SOURCES"
YEARS_SETTING = "RECALL_YEARS"
SOURCES = ("messages", "mail", "calendar", "chats")
NAMES = {"messages": "Messages", "mail": "Mail", "calendar": "Calendar",
         "chats": "Past chats"}
DB = FLASH_DIR / "recall.db"
YEARS = 2.0

# How old each source's part of the index may get before a search reads
# what came since: Messages and chats are read from this computer, at
# once; mail and calendars from their servers, in the background.
STALE = {"messages": 60, "chats": 60, "mail": 15 * 60, "calendar": 30 * 60}
# A calendar is read again whole this often, the weeks around now in
# between, since an event can be moved or deleted.
CALENDAR_WHOLE = 24 * 3600
CALENDAR_NEAR = (62, 180)        # days back, days on
SLOW = ("messages", "mail", "calendar")
# How long a search waits for a source being read for the first time.
FIRST_WAIT = 20

# A stretch of one conversation in Messages: until a quiet of GAP seconds
# or WINDOW messages, whichever comes first.
GAP = 3 * 3600
WINDOW = 10
MESSAGES_BATCH = 5000
MOST_MESSAGES = 200_000
MOST_MAIL = 1500                 # per folder, the first time
LINE_CHARS = 600
TEXT_CHARS = 2000

CANDIDATES = 300
MEANING_POOL = 60
LIMIT = 6
MOST = 12
CONTEXT = 1                      # messages either side of the one quoted

# A few words a question is asked in, and the words its answer is more
# likely written in: "where did I eat" is answered by "dinner at Nopa".
_ALSO = {
    "eat": "dinner lunch breakfast brunch restaurant reservation table food",
    "ate": "dinner lunch breakfast brunch restaurant reservation table food",
    "food": "dinner lunch restaurant",
    "drink": "drinks bar coffee",
    "fly": "flight boarding airline gate",
    "flew": "flight boarding airline gate",
    "flight": "flight boarding airline gate",
    "stay": "hotel booking reservation check",
    "stayed": "hotel booking reservation check",
    "buy": "order receipt purchase",
    "bought": "order receipt purchase",
    "pay": "paid payment invoice receipt",
    "paid": "payment invoice receipt",
    "meet": "meeting coffee call",
    "met": "meeting coffee call",
    "watch": "movie show tickets",
    "watched": "movie show tickets",
    "birthday": "bday party",
    "address": "street apt",
    "live": "address street apt",
}

_lock = threading.Lock()
_busy: set[str] = set()


# --- Settings ------------------------------------------------------------


def enabled() -> bool:
    """Whether recall is on (it is unless RECALL is 0, off, false or no)."""

    return (os.environ.get(SETTING) or "").strip().lower() not in (
        "0", "off", "false", "no")


def chosen() -> list[str]:
    """The sources the user keeps on, in order."""

    raw = os.environ.get(SOURCES_SETTING)
    if raw is None or not raw.strip():
        return list(SOURCES)
    picked = {s.strip().lower() for s in raw.split(",")}
    if picked & {"none", "-"}:
        return []
    return [s for s in SOURCES if s in picked]


def with_source(source: str, on: bool) -> str:
    """The RECALL_SOURCES value with SOURCE turned ON or off."""

    keep = set(chosen())
    if on:
        keep.add(source)
    else:
        keep.discard(source)
    return ",".join(s for s in SOURCES if s in keep) or "none"


def ago(stamp: float, now: Optional[float] = None) -> str:
    """How long ago STAMP was, for a person: "just now", "5 minutes ago"."""

    if not stamp:
        return "never"
    gone = max(0, int((now or time.time()) - stamp))
    if gone < 60:
        return "just now"
    for size, name in ((86400, "day"), (3600, "hour"), (60, "minute")):
        if gone >= size:
            n = gone // size
            return f"{n} {name}{'s' if n != 1 else ''} ago"
    return "just now"


def years() -> float:
    """How far back mail and Messages are read, in years."""

    try:
        value = float(os.environ.get(YEARS_SETTING) or YEARS)
    except ValueError:
        value = YEARS
    return max(0.1, min(value, 10.0))


def available(source: str) -> tuple[bool, str]:
    """Whether SOURCE can be read on this computer now, and if not, why
    and how to change it."""

    if source == "messages":
        from . import computer

        if computer.system() != "mac":
            return False, "Only on a Mac."
        if not computer.allowed("imessage_read"):
            return False, ("Needs Read iMessages on: Settings, or "
                           "/computer on imessage_read.")
        return True, ""
    if source == "mail":
        from . import mail

        if not mail.configured():
            return False, ("Connect your email first: Settings > Email, "
                           "or /email.")
        return True, ""
    return True, ""


def sources_on() -> list[str]:
    """The sources that are kept on and can be read."""

    return [s for s in chosen() if available(s)[0]]


def local_host(host: str) -> bool:
    """Whether the Ollama at HOST runs on this computer: only then is it
    asked what a message means."""

    name = (urlparse(host if "//" in str(host) else f"//{host}").hostname
            or "").lower()
    here = ("localhost", "::1", "0.0.0.0")  # nosec B104
    return name in here or name.startswith("127.")


# --- The index -----------------------------------------------------------

_SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
    n INTEGER PRIMARY KEY, id TEXT UNIQUE, source TEXT, at REAL,
    who TEXT, people TEXT, title TEXT, text TEXT, lines TEXT,
    open TEXT, ref TEXT, scope TEXT);
CREATE INDEX IF NOT EXISTS items_source_at ON items(source, at);
CREATE INDEX IF NOT EXISTS items_scope ON items(source, scope);
CREATE TABLE IF NOT EXISTS state (
    source TEXT PRIMARY KEY, data TEXT, updated REAL, whole REAL);
"""
_WORDS = """
CREATE VIRTUAL TABLE IF NOT EXISTS words USING fts5(
    who, people, title, text, content='items', content_rowid='n',
    tokenize='porter unicode61');
CREATE TRIGGER IF NOT EXISTS items_in AFTER INSERT ON items BEGIN
    INSERT INTO words(rowid, who, people, title, text)
    VALUES (new.n, new.who, new.people, new.title, new.text);
END;
CREATE TRIGGER IF NOT EXISTS items_out AFTER DELETE ON items BEGIN
    INSERT INTO words(words, rowid, who, people, title, text)
    VALUES ('delete', old.n, old.who, old.people, old.title, old.text);
END;
"""
_has_words: dict[str, bool] = {}


def _open() -> sqlite3.Connection:
    """The index, made the first time, readable only by its owner."""

    DB.parent.mkdir(parents=True, exist_ok=True)
    fresh = not DB.exists()
    db = sqlite3.connect(str(DB), timeout=10)
    if fresh:
        with contextlib.suppress(OSError):
            os.chmod(DB, 0o600)
    db.execute("PRAGMA journal_mode=WAL")
    db.executescript(_SCHEMA)
    # Each time, not once: after Clear the index is made anew.
    if _has_words.get("ok") is not False:
        try:
            db.executescript(_WORDS)
            _has_words["ok"] = True
        except sqlite3.OperationalError:
            # A SQLite without full text search: every passage is ranked
            # in Python instead, which is slower but finds the same.
            _has_words["ok"] = False
    return db


def _words_on() -> bool:
    return bool(_has_words.get("ok"))


def _state(db: sqlite3.Connection, source: str) -> tuple[dict, float, float]:
    row = db.execute("SELECT data, updated, whole FROM state WHERE source = ?",
                     (source,)).fetchone()
    if not row:
        return {}, 0.0, 0.0
    try:
        data = json.loads(row[0] or "{}")
    except ValueError:
        data = {}
    return (data if isinstance(data, dict) else {}), float(row[1] or 0), \
        float(row[2] or 0)


def _keep_state(db: sqlite3.Connection, source: str, data: dict,
                whole: Optional[float] = None) -> None:
    _, _, was = _state(db, source)
    db.execute("INSERT OR REPLACE INTO state VALUES (?, ?, ?, ?)",
               (source, json.dumps(data), time.time(),
                was if whole is None else whole))


def _add(db: sqlite3.Connection, item: dict) -> None:
    db.execute("DELETE FROM items WHERE id = ?", (item["id"],))
    db.execute(
        "INSERT INTO items (id, source, at, who, people, title, text, lines,"
        " open, ref, scope) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (item["id"], item["source"], float(item.get("at") or 0),
         item.get("who", ""), item.get("people", ""), item.get("title", ""),
         str(item.get("text", ""))[:TEXT_CHARS],
         json.dumps(item.get("lines") or []),
         json.dumps(item.get("open") or {}), json.dumps(item.get("ref") or {}),
         item.get("scope", "")))


def _drop(db: sqlite3.Connection, source: str, scope: Optional[str] = None,
          before: Optional[float] = None,
          between: Optional[tuple[float, float]] = None) -> None:
    sql, args = "DELETE FROM items WHERE source = ?", [source]
    if scope is not None:
        sql += " AND scope = ?"
        args.append(scope)
    if before is not None:
        sql += " AND at < ?"
        args.append(before)
    if between is not None:
        sql += " AND at >= ? AND at < ?"
        args += list(between)
    db.execute(sql, args)


# --- Reading each source ------------------------------------------------


def _messages(db: sqlite3.Connection, since: float) -> str:
    from . import computer

    kept, _, _ = _state(db, "messages")
    after = int(kept.get("after") or 0)
    if float(kept.get("since") or since) > since + 86400:
        after = 0               # looking further back than before: again
    taken = 0
    while taken < MOST_MESSAGES:
        rows = computer.imessages_since(after, since, MESSAGES_BATCH)
        if not rows:
            break
        for item in windows([r for r in rows if not r.get("skip")]):
            _add(db, item)
        after = rows[-1]["rowid"]
        taken += len(rows)
        _keep_state(db, "messages", {"after": after, "since": since})
        db.commit()
        if len(rows) < MESSAGES_BATCH:
            break
    _keep_state(db, "messages", {"after": after, "since": since})
    return f"{taken} new messages"


def windows(rows: list[dict]) -> list[dict]:
    """ROWS (oldest first, as computer.imessages_since gives them) as
    passages: each a stretch of one conversation."""

    open_: dict[str, list[dict]] = {}
    out: list[dict] = []

    def close(chat: str) -> None:
        lines = open_.pop(chat, [])
        if lines:
            out.append(_window(lines))

    for row in rows:
        chat = row.get("chat") or row.get("handle") or ""
        held = open_.get(chat)
        if held and (row["at"] - held[-1]["at"] > GAP or len(held) >= WINDOW):
            close(chat)
        open_.setdefault(chat, []).append(row)
    for chat in list(open_):
        close(chat)
    out.sort(key=lambda i: i["at"])
    return out


def _window(lines: list[dict]) -> dict:
    first = lines[0]
    group = first.get("group") or ""
    other = first.get("with") or next(
        (r["who"] for r in lines if not r["mine"]), "") \
        or first.get("handle", "")
    title = group or f"Messages with {other}"
    people = sorted({r["who"] for r in lines if r["who"] != "You"}
                    | ({other, first.get("handle", "")} - {""}))
    handle = first.get("handle", "")
    opens = {}
    if handle and not group:
        opens = {"link": f"imessage://{quote(handle, safe='+@.')}",
                 "service": "Messages"}
    return {
        "id": f"m:{first.get('chat', '')}:{first['rowid']}",
        "source": "messages",
        "at": first["at"],
        "who": group or other,
        "people": " ".join(people + ([group] if group else [])),
        "title": title,
        "text": "\n".join(f"{r['who']}: {r['text'][:LINE_CHARS]}"
                          for r in lines),
        "lines": [{"who": r["who"], "at": r["at"],
                   "text": r["text"][:LINE_CHARS]} for r in lines],
        "open": opens,
        "ref": {"with": other if not group else group, "handle": handle,
                "group": group},
        "scope": first.get("chat", ""),
    }


def _mail(db: sqlite3.Connection, since: float) -> str:
    from . import mail

    kept, _, _ = _state(db, "mail")
    problems: list = []
    found, cursors, stale = mail.look_back(kept.get("cursors") or {}, since,
                                           MOST_MAIL, problems)
    for scope in stale:
        _drop(db, "mail", scope=scope)
    for message in found:
        _add(db, email_item(message))
    _keep_state(db, "mail", {"cursors": cursors})
    said = f"{len(found)} new emails"
    if problems:
        said += "; " + "; ".join(f"{who}: {why}" for who, why in problems)
    return said


def email_item(message: dict) -> dict:
    """An email from mail.look_back as a passage."""

    sender = parseaddr(message.get("from", ""))
    named = sender[0] or sender[1]
    everyone = getaddresses([message.get("from", ""), message.get("to", ""),
                             message.get("cc", "")])
    people = " ".join(f"{n} {a}".strip() for n, a in everyone)
    subject = message.get("subject") or "(no subject)"
    sent = bool(message.get("sent"))
    to = ", ".join(n or a for n, a in getaddresses([message.get("to", "")]))
    return {
        "id": f"e:{message['key']}",
        "source": "mail",
        "at": float(message.get("at") or 0),
        "who": "You" + (f" to {to}" if to else "") if sent else named,
        "people": people,
        "title": subject,
        "text": f"{subject}\n{message.get('text', '')}",
        "open": {"link": message.get("link", ""),
                 "service": message.get("service", "")},
        "ref": {"uid": message.get("uid", ""),
                "folder": message.get("folder", "INBOX"),
                "account": message.get("account", "")},
        "scope": "|".join(str(message["key"]).split("|")[:2]),
    }


def _calendar(db: sqlite3.Connection, since: float) -> str:
    from datetime import datetime, timedelta

    from . import calendars

    _, _, whole = _state(db, "calendar")
    now = datetime.now().astimezone()
    if time.time() - whole > CALENDAR_WHOLE:
        start, end, is_whole = datetime.fromtimestamp(since).astimezone(), \
            now + timedelta(days=CALENDAR_NEAR[1]), True
    else:
        start, end, is_whole = now - timedelta(days=CALENDAR_NEAR[0]), \
            now + timedelta(days=CALENDAR_NEAR[1]), False
    problems: list = []
    found: dict[str, dict] = {}
    # A month at a time: a calendar hands back so many events at most.
    step = start
    while step < end:
        stop = min(step + timedelta(days=31), end)
        for event in calendars.events(step.isoformat(), stop.isoformat(),
                                      problems=problems):
            item = event_item(event)
            if item:
                found[item["id"]] = item
        step = stop
    if problems and not found:
        return "; ".join(dict.fromkeys(problems))
    _drop(db, "calendar", between=(start.timestamp(), end.timestamp()))
    for item in found.values():
        _add(db, item)
    _keep_state(db, "calendar", {}, time.time() if is_whole else None)
    return f"{len(found)} events"


def event_item(event: Any) -> Optional[dict]:
    """A calendars.Event as a passage."""

    from . import calendars

    try:
        moment = calendars.parse_time(event.start)
    except calendars.CalendarError:
        return None
    text = "\n".join(x for x in (event.title, event.where, event.notes) if x)
    return {
        "id": f"c:{event.id}:{event.start}",
        "source": "calendar",
        "at": moment.timestamp(),
        "who": "",
        "people": "",
        "title": event.title,
        "text": text,
        "open": {},
        "ref": {"event_id": event.id, "where": event.where,
                "all_day": bool(event.all_day), "start": event.start,
                "end": event.end},
        "scope": event.calendar,
    }


def _chats(db: sqlite3.Connection, since: float) -> str:
    kept, _, _ = _state(db, "chats")
    seen: dict[str, float] = {}
    changed = 0
    for chat_id, where, title, updated, project, messages in \
            pastchats._chats():
        seen[chat_id] = updated
        if kept.get(chat_id) == updated:
            continue
        changed += 1
        _drop(db, "chats", scope=chat_id)
        for n, (who, text) in enumerate(pastchats.turns(messages)):
            _add(db, {
                "id": f"f:{chat_id}:{n}", "source": "chats", "at": updated,
                "who": who, "people": "", "title": title or "Untitled",
                "text": text,
                "open": {"chat": chat_id, "where": where},
                "ref": {"chat_id": chat_id, "where": where,
                        "project": project},
                "scope": chat_id,
            })
    for gone in set(kept) - set(seen):
        _drop(db, "chats", scope=gone)
    _keep_state(db, "chats", seen)
    return f"{changed} chats changed"


_READERS = {"messages": _messages, "mail": _mail, "calendar": _calendar,
            "chats": _chats}


def refresh(sources: Optional[list[str]] = None, force: bool = False
            ) -> dict[str, str]:
    """Read what came since into the index: each of SOURCES (every source
    that is on) that is older than it may be, or all of them with FORCE.
    What each did, or why it could not, by source. A source that is off,
    or can no longer be read, is taken out of the index."""

    said: dict[str, str] = {}
    since = time.time() - years() * 365.25 * 86400
    wanted = [s for s in (sources or SOURCES) if s in SOURCES]
    with contextlib.closing(_open()) as db:
        for source in wanted:
            if source not in chosen() or not available(source)[0]:
                _forget_source(db, source)
                db.commit()
                continue
            _, updated, _ = _state(db, source)
            if not force and time.time() - updated < STALE[source]:
                continue
            with _lock:
                if source in _busy:
                    said[source] = "already being read"
                    continue
                _busy.add(source)
            try:
                said[source] = _READERS[source](db, since)
                if source != "chats":
                    _drop(db, source, before=since - 30 * 86400)
                db.commit()
            # One source failing costs only it.
            except Exception as exc:  # noqa: BLE001
                db.rollback()
                said[source] = f"could not be read: {exc}"
                # Kept, so a search says why rather than waiting for it,
                # and it is tried again once it is stale.
                kept, _, _ = _state(db, source)
                _keep_state(db, source, {**kept, "error": str(exc)[:300]})
                db.commit()
            finally:
                with _lock:
                    _busy.discard(source)
    return said


def refresh_soon(sources: Optional[list[str]] = None,
                 force: bool = False) -> threading.Thread:
    """refresh() in the background."""

    worker = threading.Thread(target=lambda: _quietly(refresh, sources, force),
                              name="recall", daemon=True)
    worker.start()
    return worker


def _quietly(func, *args) -> None:
    with contextlib.suppress(Exception):
        func(*args)


def warm() -> None:
    """At start: the index brought up to date in the background, when
    recall is on."""

    if enabled() and sources_on():
        refresh_soon(sources_on())


def reading() -> list[str]:
    """The sources being read right now."""

    with _lock:
        return sorted(_busy)


def _forget_source(db: sqlite3.Connection, source: str) -> None:
    _drop(db, source)
    db.execute("DELETE FROM state WHERE source = ?", (source,))


def forget(source: str = "") -> None:
    """SOURCE taken out of the index, or, with none, the whole index
    deleted."""

    if source:
        with contextlib.closing(_open()) as db:
            _forget_source(db, source)
            db.commit()
        return
    for path in (DB, DB.with_name(DB.name + "-wal"),
                 DB.with_name(DB.name + "-shm")):
        with contextlib.suppress(OSError):
            path.unlink()


def status() -> dict:
    """What the index holds, for /recall and Settings: on or off, how far
    back, and each source's count, when it was last read, and whether it
    can be read."""

    counts: dict[str, int] = {}
    times: dict[str, float] = {}
    errors: dict[str, str] = {}
    if DB.exists():
        with contextlib.suppress(sqlite3.Error), \
                contextlib.closing(_open()) as db:
            for source, n in db.execute(
                    "SELECT source, COUNT(*) FROM items GROUP BY source"):
                counts[source] = int(n)
            for source, data, updated in db.execute(
                    "SELECT source, data, updated FROM state"):
                times[source] = float(updated or 0)
                with contextlib.suppress(ValueError, TypeError,
                                         AttributeError):
                    kept = json.loads(data or "{}")
                    errors[source] = str(kept.get("error") or "")
    busy = reading()
    on = chosen()
    return {
        "on": enabled(),
        "years": years(),
        "path": str(DB),
        "sources": [{
            "id": s, "name": NAMES[s], "on": s in on,
            "available": available(s)[0], "why": available(s)[1],
            "count": counts.get(s, 0), "updated": times.get(s, 0.0),
            "reading": s in busy,
            "error": errors.get(s, ""),
        } for s in SOURCES],
    }


# --- Searching ----------------------------------------------------------


@dataclass
class Result:
    id: str
    source: str
    at: float
    who: str
    title: str
    quote: str
    quote_who: str = ""
    quote_at: float = 0.0
    context: list[str] = field(default_factory=list)
    open: dict = field(default_factory=dict)
    ref: dict = field(default_factory=dict)


@dataclass
class Found:
    query: str
    results: list[Result]
    how: str = "words"
    notes: list[str] = field(default_factory=list)
    window: Optional[tuple[float, float]] = None


def terms(query: str) -> list[str]:
    """QUERY's words that say something, and the words its answer is more
    likely written in. As written, not stemmed: the full text search
    stems them the way it stemmed what it holds."""

    words = [w.strip("'-")
             for w in re.findall(r"[\w'-]+", (query or "").lower())]
    words = [w for w in words if len(w) > 1 and w not in pastchats.STOP]
    more = []
    for word in words:
        more += _ALSO.get(word, _ALSO.get(pastchats.stem(word), "")).split()
    return list(dict.fromkeys(words + more))


def _fts(words: list[str]) -> str:
    """WORDS as a full text search that finds any of them."""

    clean = [re.sub(r"[^\w'-]", "", w).replace('"', "") for w in words]
    return " OR ".join(f'"{w}"' for w in clean if w)


def _rows(db: sqlite3.Connection, words: list[str], who: str,
          window: Optional[tuple[float, float]], sources: list[str],
          exclude_chat: str) -> list[sqlite3.Row]:
    marks = ",".join("?" * len(sources))
    where = [f"i.source IN ({marks})"]
    args: list[Any] = list(sources)
    if window:
        where.append("i.at >= ? AND i.at < ?")
        args += list(window)
    if who:
        where.append("(i.people LIKE ? OR i.who LIKE ? OR "
                     "(i.source IN ('chats', 'calendar') AND i.text LIKE ?))")
        args += [f"%{who}%"] * 3
    if exclude_chat:
        where.append("NOT (i.source = 'chats' AND i.scope = ?)")
        args.append(exclude_chat)
    columns = ("i.id, i.source, i.at, i.who, i.title, i.text, i.lines, "
               "i.open, i.ref")
    if words and _words_on():
        # Fixed SQL pieces; every value is a ? parameter.
        sql = (f"SELECT {columns} FROM words "  # nosec B608
               "JOIN items i ON i.n = words.rowid "
               f"WHERE words MATCH ? AND {' AND '.join(where)} "
               "ORDER BY bm25(words, 2.0, 1.0, 3.0, 1.0) LIMIT ?")
        return db.execute(sql, [_fts(words), *args, CANDIDATES]).fetchall()
    sql = (f"SELECT {columns} FROM items i WHERE {' AND '.join(where)} "  # nosec B608
           "ORDER BY i.at DESC LIMIT ?")
    return db.execute(sql, [*args, CANDIDATES * (1 if not words else 20)]
                      ).fetchall()


def search(query: str, who: str = "", when: str = "",
           sources: Optional[list[str]] = None, limit: int = LIMIT,
           exclude_chat: str = "", client: Any = None,
           embed_model: Optional[str] = None) -> Found:
    """The passages that best answer QUERY, from SOURCES (every one that
    is on): only those with WHO in them, and from WHEN ("last year", "in
    March"), or a time QUERY names, when given. A source that has not
    been read lately is read first, Messages and chats at once, mail and
    calendars in the background."""

    on = sources_on()
    wanted = [s for s in (sources or on) if s in on]
    notes: list[str] = []
    if not wanted:
        return Found(query, [], notes=["Recall has no source to look in: "
                                       + _none_on()])
    fast = [s for s in wanted if s not in SLOW]
    if fast:
        refresh(fast)
    slow = [s for s in wanted if s in SLOW]
    if slow:
        with contextlib.closing(_open()) as db:
            never = not all(_state(db, s)[1] for s in slow)
        worker = refresh_soon(slow)
        if never:
            # The first time, Messages at least is read in a few seconds.
            worker.join(FIRST_WAIT)
    window, rest = pastchats.timeframe(query)
    if when:
        window = pastchats.timeframe(str(when))[0] or window
    who = " ".join(str(who or "").split())
    words = terms(rest)
    with contextlib.closing(_open()) as db:
        first = {s: _state(db, s)[1] for s in wanted}
        errors = {s: str(_state(db, s)[0].get("error") or "") for s in wanted}
        rows = _rows(db, words, who, window, wanted, exclude_chat)
        if not rows and who:
            # The name may be how they are written of, not who wrote.
            rows = _rows(db, words + terms(who), "", window, wanted,
                         exclude_chat)
            if rows:
                notes.append(f"Nothing is from or to {who} by that name, so "
                             f"these only mention {who}.")
        if not rows and window:
            rows = _rows(db, words, who, None, wanted, exclude_chat)
            if rows:
                notes.append("Nothing matches in that stretch of time; these "
                             "are from other times.")
                window = None
    for source in slow:
        if errors.get(source):
            notes.append(f"{NAMES[source]} could not be read just now: "
                         f"{errors[source]}")
        elif not first.get(source):
            notes.append(f"{NAMES[source]} is still being read for the first "
                         "time, so it is not in these yet: ask again in a "
                         "minute or two.")
    if not rows:
        return Found(query, [], notes=notes, window=window)
    passages = [{"text": f"{r[3]} {r[4]}\n{r[5]}"} for r in rows]
    asked = " ".join(words + terms(who)) or rest
    scored = filesearch.bm25(asked, passages)
    if words and not _words_on():
        # Without full text search every passage in the time came back:
        # those that share a word, best first.
        keep = [i for i, _ in scored[:CANDIDATES]]
        rows = [rows[i] for i in keep]
        passages = [passages[i] for i in keep]
        if not rows:
            return Found(query, [], notes=notes, window=window)
        scored = filesearch.bm25(asked, passages)
    rankings = [list(enumerate([0.0] * len(rows))), scored]
    how = "words"
    model = embed_model if embed_model is not None else \
        os.getenv("EMBED_MODEL", "")
    if model and client is not None:
        try:
            rankings.append(filesearch.by_meaning(
                client, model, f"{who} {query}".strip(), passages,
                keep=MEANING_POOL))
            how = "words and meaning"
        except Exception:  # noqa: BLE001  (words alone, then)
            how = "words (the embedding model did not answer)"
    most = max(1, min(int(limit or LIMIT), MOST))
    picked = filesearch.fuse(*rankings)[:most]
    quoted = [_result(rows[i], words + terms(who)) for i, _ in picked]
    return Found(query, quoted, how, notes, window)


def _none_on() -> str:
    off = [NAMES[s] for s in SOURCES if s not in chosen()]
    cannot = [f"{NAMES[s]} ({available(s)[1]})" for s in chosen()
              if not available(s)[0]]
    said = []
    if off:
        said.append("turned off: " + ", ".join(off))
    if cannot:
        said.append("not readable: " + ", ".join(cannot))
    return "; ".join(said) + "." if said else "none."


def _hits(text: str, words: list[str]) -> int:
    low = text.lower()
    return sum(low.count(pastchats.stem(w)) for w in words if w)


def _result(row: sqlite3.Row, words: list[str]) -> Result:
    rid, source, at, who, title, text, lines, opens, ref = row
    try:
        lines = json.loads(lines or "[]")
        opens = json.loads(opens or "{}")
        ref = json.loads(ref or "{}")
    except ValueError:
        lines, opens, ref = [], {}, {}
    found = Result(rid, source, float(at or 0), who or "", title or "", "",
                   open=opens, ref=ref)
    if source == "messages" and lines:
        best = max(range(len(lines)), key=lambda i: (
            _hits(lines[i]["text"], words), -i))
        line = lines[best]
        found.quote, found.quote_who = line["text"], line["who"]
        found.quote_at = float(line.get("at") or at or 0)
        found.context = [f"{x['who']}: {x['text']}" for x in
                         lines[max(0, best - CONTEXT):best + CONTEXT + 1]
                         if x is not line]
    elif source == "mail":
        body = str(text or "").split("\n", 1)[-1]
        found.quote = _sentence(body, words) or title
        found.quote_who, found.quote_at = who, float(at or 0)
    elif source == "calendar":
        found.quote = title
        if ref.get("where"):
            found.quote += f", at {ref['where']}"
        found.quote_at = float(at or 0)
    else:
        found.quote = _sentence(text, words, 320)
        found.quote_who, found.quote_at = who, float(at or 0)
    return found


def _sentence(text: str, words: list[str], most: int = 280) -> str:
    """The sentence of TEXT with the most of WORDS in it, cut to MOST
    characters around them."""

    text = " ".join(str(text or "").split())
    if not text:
        return ""
    parts = re.split(r"(?<=[.!?])\s+", text)
    best = max(parts, key=lambda p: _hits(p, words))
    if len(best) <= most:
        return best
    low = best.lower()
    at = min((low.find(pastchats.stem(w)) for w in words
              if pastchats.stem(w) in low), default=0)
    start = max(0, at - most // 3)
    cut = best[start:start + most]
    more = "…" if start + most < len(best) else ""
    return ("…" if start else "") + cut + more


# --- Saying what was found ----------------------------------------------


def when(stamp: float, exact: bool = False) -> str:
    """STAMP for a person: "Mar 14, 2025", with its time when EXACT."""

    if not stamp:
        return ""
    moment = time.localtime(stamp)
    day = time.strftime("%b %d, %Y", moment).replace(" 0", " ")
    return day + (time.strftime(" %H:%M", moment) if exact else "")


def _kind(result: Result) -> str:
    if result.source == "messages":
        return "Message"
    if result.source == "mail":
        return "Email"
    if result.source == "calendar":
        return "Event"
    return "Chat"


def _how_to_act(result: Result) -> str:
    ref = result.ref
    if result.source == "messages":
        if ref.get("group"):
            return f"read the rest with read_imessages with={ref['group']!r}"
        other = ref.get("with") or ref.get("handle")
        return (f"read the rest with read_imessages with={other!r}; "
                f"answer with send_imessage to {ref.get('handle')!r}")
    if result.source == "mail":
        return (f"read it whole with read_email uid={ref.get('uid')!r} "
                f"folder={ref.get('folder')!r} account={ref.get('account')!r}")
    if result.source == "calendar":
        return f"calendar event {ref.get('event_id')!r}"
    return f"read the chat with search_chats chat_id={ref.get('chat_id')!r}"


def items(found: Found) -> list[dict]:
    """The results as the sources block's items, for the page and the
    terminal to show."""

    out = []
    for r in found.results:
        item = {
            "kind": r.source,
            "label": _kind(r),
            "who": r.quote_who or r.who,
            "title": r.title,
            "when": when(r.quote_at or r.at),
            "quote": r.quote[:400],
        }
        link = str(r.open.get("link") or "")
        if link and re.match(r"^(https?|imessage|message):", link):
            item["link"] = link
            item["service"] = str(r.open.get("service") or "")
        if r.source == "chats" and r.open.get("chat"):
            item["chat"] = str(r.open["chat"])
            item["find"] = r.quote.strip("…")[:80]
            if r.open.get("where") == "terminal":
                item["where"] = "terminal"
        out.append(item)
    return out


def describe(found: Found) -> str:
    """FOUND for the model: each numbered [rN], said in full where it was
    read, the words to quote, how to act on it, and the sources block to
    end the reply with."""

    lines = list(found.notes)
    if not found.results:
        lines.append(f"Nothing in the user's own messages, mail, calendar or "
                     f"chats matches {found.query!r}. Try other words the "
                     "answer would be written in, fewer of them, or no time.")
        return "\n".join(lines)
    lines.insert(0, f"{len(found.results)} found by {found.how}, the best "
                    "first. Answer from the one that answers, quoting its "
                    "words exactly, and cite it as [r1], [r2]. Only what "
                    "these say is known: do not fill in more.")
    for n, r in enumerate(found.results, 1):
        where = r.title
        head = f"[r{n}] {_kind(r)}"
        if r.quote_who or r.who:
            head += f" from {r.quote_who or r.who}"
        said_at = when(r.quote_at or r.at, r.source != "calendar")
        head += f", {said_at} ({where})"
        lines.append("")
        lines.append(head)
        lines.append(f"  \"{r.quote}\"")
        if r.context:
            lines.append("  Around it: " + " / ".join(r.context))
        lines.append(f"  To act on it: {_how_to_act(r)}.")
    block = json.dumps({"type": "sources", "items": items(found)},
                       ensure_ascii=False)
    lines.append("")
    lines.append("End the reply with this block, so the user sees where it "
                 "came from (keep the ones the answer used, in order):\n"
                 f"```ui\n{block}\n```")
    return "\n".join(lines)


def terminal(found: Found) -> str:
    """FOUND for /recall in the terminal: each quote, who, when and where."""

    out = list(found.notes)
    if not found.results:
        out.append(f"Nothing matches {found.query!r}.")
        return "\n".join(out)
    for n, r in enumerate(found.results, 1):
        who = r.quote_who or r.who
        said_at = when(r.quote_at or r.at, r.source != "calendar")
        top = f"{n}. {_kind(r)}" + (f" from {who}" if who else "") \
            + f" · {said_at} · {r.title}"
        out.append(top)
        out.append(f"   “{r.quote}”")
        link = str(r.open.get("link") or "")
        if link:
            out.append(f"   {link}")
        out.append("")
    return "\n".join(out).rstrip()
