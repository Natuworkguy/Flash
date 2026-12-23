"""The whiteboard: an endless sheet that Flash and the user both write on.

Flash writes in its own handwriting (handwriting.py), turns messy ideas into
clean notes (a title, headings and short points), draws lines, arrows, boxes
and circles, and moves the view (the camera) to what it is working on. The
user draws on it with a finger or a mouse. In paper mode the board is a stack
of letter-size sheets, so what is written can be printed or saved as a PDF.

Each chat has its own board, kept in FLASH_DIR/whiteboards/<chat>.json;
work outside any chat uses one shared board, FLASH_DIR/whiteboard.json.
A team's board is "team-<team>"; a spark's own, in its private chat with
you, is "dm-<spark>" and opens only while you are on a call with it.
Which board a call means is set with using(chat). Each change bumps "rev"
and tells every listener (the web page, the phone), with the chat, and they
ask for what is new and draw each new item's strokes at pen speed.
"""

from __future__ import annotations

import contextlib
import contextvars
import difflib
import json
import re
import shutil
import subprocess  # nosec B404
import tempfile
import threading
import time
import zlib
from collections.abc import Callable
from pathlib import Path
from typing import Any, Optional

from . import handwriting, paths

# A letter-size sheet, in points, and the margins written inside.
PAGE_W, PAGE_H = 612.0, 792.0
MARGIN_X, MARGIN_TOP, MARGIN_BOTTOM = 54.0, 72.0, 64.0
PAGE_GAP = 40.0
# How wide notes run on the endless board.
BOARD_W = 760.0
# How long each thing Flash writes or draws takes to appear, in seconds,
# short or long: the screens set the pen's speed from its length.
PACE = 2.4

# Sizes (cap height, points) and the gaps below each kind of line.
SIZES = {"title": 30.0, "heading": 19.0, "text": 13.5, "point": 13.5}
COLORS = ("ink", "clay", "gray", "blue", "green", "red")

_lock = threading.RLock()
_listeners: list[Callable[[dict], None]] = []
_boards: dict[str, dict] = {}
# Undo: each board's earlier states (as JSON), newest last, and the state
# last saved, so a change can be taken back whoever made it.
_history: dict[str, list[str]] = {}
_committed: dict[str, str] = {}
UNDO_DEPTH = 40
# "gen" counts the times the user cleared it: a printed copy belongs to
# the board it was printed from (boardprint.py).
_KEPT = ("items", "cursor", "groups", "title", "paper", "gen")
# The chat whose board calls on this thread mean; "" for the shared one.
_chat: contextvars.ContextVar[str] = contextvars.ContextVar(
    "board_chat", default=""
)


class BoardError(ValueError):
    """Something asked of the board that it cannot do."""


def _clean(chat: Any) -> str:
    """A chat id safe as a file name; anything else means the shared board."""

    text = str(chat or "").strip()
    return text if text and len(text) <= 80 and all(
        ch.isalnum() or ch in "-_" for ch in text) else ""


@contextlib.contextmanager
def using(chat: Any, hand: str = ""):
    """Calls on this thread meanwhile mean CHAT's board ("" for the shared
    one), written in HAND's handwriting ("" for Flash's own)."""

    token = _chat.set(_clean(chat))
    written = handwriting.hand(hand)
    try:
        yield
    finally:
        handwriting._hand.reset(written)
        _chat.reset(token)


def team_board(team: str) -> str:
    """The board a team's sparks and its people share: "team-<id>"."""

    return _clean(f"team-{team}")


# A spark's own board, in its private chat with you: "dm-<spark>", the
# same key as that chat. It is no team's, and it is open only while you
# are on a call with the spark (teamchat keeps the calls).
SPARK_PREFIX = "dm-"
# Where those boards were kept before, as if they were a team's.
_OLD_SPARK_PREFIX = "team-dm-"


def spark_board(spark_id: str) -> str:
    """The board of your private chat with the spark SPARK_ID."""

    return _clean(f"{SPARK_PREFIX}{spark_id}")


def board_kind(chat: Any) -> str:
    """What a board is, for the screens that list or show one: "team"
    (a team's), "spark" (a spark's, in its chat with you), "chat" (a
    chat's) or "shared" (outside any chat)."""

    key = _clean(chat)
    if not key:
        return "shared"
    if key.startswith(SPARK_PREFIX):
        return "spark"
    if key.startswith("team-"):
        return "team"
    return "chat"


_moved: set[str] = set()


def _move_old_spark_boards() -> None:
    """Boards made as "team-dm-<spark>" become "dm-<spark>", once: they
    were never a team's."""

    folder = str(_folder())
    if folder in _moved:
        return
    _moved.add(folder)
    with contextlib.suppress(OSError):
        for old in _folder().glob(f"{_OLD_SPARK_PREFIX}*.json"):
            new = old.with_name(old.name[len("team-"):])
            if not new.exists():
                with contextlib.suppress(OSError):
                    old.rename(new)


def current() -> str:
    """The chat whose board calls mean now, or "" for the shared one."""

    return _chat.get()


def _folder() -> Path:
    return paths.FLASH_DIR / "whiteboards"


def _file(chat: Optional[str] = None) -> Path:
    key = _chat.get() if chat is None else chat
    return (
        _folder() / f"{key}.json"
        if key
        else paths.FLASH_DIR / "whiteboard.json"
    )


def _empty() -> dict:
    return {"rev": 0, "open": False, "paper": False, "title": "",
            "camera": {"x": 380.0, "y": 300.0, "zoom": 1.0},
            "cursor": {"x": 0.0, "y": 0.0}, "next": 1, "items": [],
            "opened_by": ""}


def _load() -> dict:
    key = _chat.get()
    board = _boards.get(key)
    if board is None:
        _move_old_spark_boards()
        try:
            board = json.loads(_file().read_text(encoding="utf-8"))
            if not isinstance(board, dict) or "items" not in board:
                raise ValueError
        except (OSError, ValueError):
            board = _empty()
        board.setdefault("cursor", {"x": 0.0, "y": 0.0})
        _boards[key] = board
        _committed[key] = _snapshot(board)
        _history[key] = []
    return board


def _snapshot(board: dict) -> str:
    return json.dumps({k: board.get(k) for k in _KEPT}, separators=(",", ":"))


def undo(by: str = "flash") -> str:
    """Take back the last change to the board, whoever made it."""

    with _lock:
        board = _load()
        key = _chat.get()
        past = _history.get(key) or []
        if not past:
            raise BoardError("Nothing to undo.")
        before = json.loads(past.pop())
        now = {(i["id"], i.get("rev")) for i in board["items"]}
        fresh = int(board.get("rev", 0)) + 1
        for item in before.get("items") or []:
            # Back as it was: clients that dropped or changed it fetch it
            # again, drawn at once (its time is old).
            if (item["id"], item.get("rev")) not in now:
                item["rev"] = fresh
        for k in _KEPT:
            if k in before:
                board[k] = before[k]
        _save(remember=False)
        return "Undid the last change."


def exists(chat: Any = None) -> bool:
    """Whether CHAT (or the board in use) has a board yet."""

    _move_old_spark_boards()
    key = _chat.get() if chat is None else _clean(chat)
    return key in _boards or _file(key).is_file()


def boards() -> list[dict]:
    """The chats that have a board: each {"chat", "title", "rev"}."""

    found: dict[str, dict] = {}
    _move_old_spark_boards()
    with contextlib.suppress(OSError):
        for path in _folder().glob("*.json"):
            found[path.stem] = {}
    for key, board in _boards.items():
        if key:
            found[key] = board
    listed = []
    for key in sorted(found):
        board = found[key]
        if not board:
            try:
                board = json.loads(_file(key).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
        if isinstance(board, dict):
            listed.append({"chat": key, "title": str(board.get("title") or ""),
                           "rev": int(board.get("rev") or 0),
                           "kind": board_kind(key)})
    return listed


def _save(remember: bool = True) -> None:
    from . import boardprint

    board = _load()
    key = _chat.get()
    snap = _snapshot(board)
    if remember and _committed.get(key) not in (None, snap):
        past = _history.setdefault(key, [])
        past.append(_committed[key])
        del past[:-UNDO_DEPTH]
    _committed[key] = snap
    board["rev"] = int(board.get("rev", 0)) + 1
    target = _file()
    with contextlib.suppress(OSError):
        target.parent.mkdir(parents=True, exist_ok=True)
        part = target.with_suffix(".part")
        part.write_text(json.dumps(board, separators=(",", ":")),
                        encoding="utf-8")
        part.replace(target)
    news = {"type": "whiteboard", "rev": board["rev"],
            "chat": _chat.get(), "open": bool(board.get("open")),
            "opened_by": board.get("opened_by", ""),
            "kind": board_kind(_chat.get())}
    copy = boardprint.updates()
    if copy is not None:
        # The sheets of the printed copy that are out of date.
        news["stale"] = copy["print"]
    tell(news)


def tell(news: dict) -> None:
    """NEWS to every listener: the screens, through the web server."""

    for fn in list(_listeners):
        with contextlib.suppress(Exception):
            fn(news)


def on_change(fn: Callable[[dict], None]) -> None:
    """FN(news) each time a board changes: {"type": "whiteboard", "rev",
    "chat", "open", "opened_by", and "stale": the printed sheets it left
    out of date, when there is a printed copy}."""

    if fn not in _listeners:
        _listeners.append(fn)


# --- What clients read -------------------------------------------------------


def state(since: int = 0) -> dict:
    """The board for a client: everything, or with SINCE only the items
    added after that rev (plus every item's id, so erased ones go)."""

    from . import boardprint

    with _lock:
        board = _load()
        if not since:
            boardprint.find_copy()
        items = board["items"]
        newer = [i for i in items if int(i.get("rev", 0)) > since] \
            if since else items
        copy = boardprint.updates()
        if copy is not None and not (copy["print"] or copy["gone"]):
            copy = {**copy, "pages": []}
        return {
            "rev": board["rev"],
            "chat": _chat.get(),
            "open": board["open"],
            "paper": board["paper"],
            "title": board.get("title", ""),
            "camera": dict(board["camera"]),
            "page": {"w": PAGE_W, "h": PAGE_H, "gap": PAGE_GAP},
            "pages": pages(),
            "items": newer,
            "ids": [i["id"] for i in items],
            "since": since,
            "notes": notes_list(),
            "opened_by": board.get("opened_by", ""),
            "pace": PACE,
            "print": copy,
            "kind": board_kind(_chat.get()),
        }


def notes_list() -> list[dict]:
    """What is written, in order, as plain lines: for CarPlay's list and
    for reading aloud. Each {"kind", "text"}."""

    out: list[dict] = []
    for item in _load()["items"]:
        if not item.get("text"):
            continue
        if item.get("cont") and out:
            out[-1]["text"] = out[-1]["text"].rstrip("-") + (
                "" if out[-1]["text"].endswith("-") else " ") + item["text"]
            continue
        out.append({"kind": item.get("kind", "text"), "text": item["text"]})
    return out


def read() -> str:
    """The board for Flash: what is on it and where. Each line has its id
    and its measured box [left,top to right,bottom] in board points (x
    right, y down), and each group of notes (g1) and its parts (g1.2) have
    theirs, so a shape can be drawn around, under or between them."""

    board = _load()
    items = board["items"]
    if not items:
        return "The board is empty."
    shown = notes_list()
    lines = []
    seen_groups: set = set()
    seen_parts: set = set()
    for item in items:
        if item.get("cont"):
            continue
        group = item.get("group")
        if group and group not in seen_groups:
            seen_groups.add(group)
            members = [i for i in items if i.get("group") == group]
            what = (
                "notes"
                if any(
                    i.get("part") or i.get("kind") == "title" for i in members
                )
                else members[0].get("art") or "writing"
            )
            lines.append(f"{group} ({what}) {_where(members)}:")
        part = item.get("part")
        if group and part and (group, part) not in seen_parts:
            seen_parts.add((group, part))
            members = [i for i in items if i.get("group") == group
                       and i.get("part") == part]
            lines.append(
                f"  {group}.{part} (a heading and its points) "
                f"{_where(members)}"
            )
        text = item.get("text", "")
        if text and shown and shown[0]["text"].startswith(text.rstrip("-")):
            text = shown.pop(0)["text"]
        kind = item.get("kind", "")
        if item.get("name"):
            kind += f" {item['name']!r}"
        whole = [item]
        for later in items[items.index(item) + 1:]:
            if not later.get("cont"):
                break
            whole.append(later)
        where = _where(whole if text else [item])
        indent = "    " if group else ""
        held = item.get("words") or " ".join(
            i.get("text", "") for i in items if i.get("in") == item["id"])
        if held:
            lines.append(
                f"{indent}{item['id']} {kind} {where} holding {held!r}"
            )
            continue
        if item.get("in"):
            continue
        if item.get("link"):
            a, b = item["link"]
            lines.append(
                f"{indent}{item['id']} {kind} {where} from {a} to {b}"
            )
            continue
        if text:
            inside = f" inside {item['inside']}" if item.get("inside") else ""
            lines.append(
                f"{indent}{item['id']} {kind} {where} {text!r}{inside}"
            )
        elif item.get("by") == "you":
            lines.append(f"{indent}{item['id']} drawn by the user {where}")
        else:
            lines.append(f"{indent}{item['id']} {kind} {where}")
    where = "paper" if board["paper"] else "the board"
    room = (f"Paper sheets are {PAGE_W:.0f} wide and {PAGE_H:.0f} tall, "
            f"{PAGE_GAP:.0f} apart." if board["paper"] else
            f"Notes run from x 0 to {BOARD_W:.0f}.")
    from . import boardart

    clash = boardart.overlaps()
    drawn = [bounds([i]) for i in items if i.get("strokes")]
    tail = ""
    if drawn:
        right = max(b[2] for b in drawn)
        bottom = max(b[3] for b in drawn)
        tail += (
            f"\nFree space: everything below y {bottom + 30:.0f}"
            + ("" if board["paper"] else f", and right of x {right + 40:.0f}")
            + ". diagram, graph and sketch find free space themselves."
        )
    if clash:
        tail += ("\nOverlapping now (fix with change or tidy): "
                 + boardart._pairs(clash) + ".")
    return (f"On {where} ({len(items)} items). Boxes are [left,top to "
            f"right,bottom] in points, x right and y down. {room}\n"
            + "\n".join(lines) + tail)


def pages() -> int:
    """How many sheets paper mode has (1 at least)."""

    board = _load()
    bottom = 0.0
    for item in board["items"]:
        for stroke in item.get("strokes", []):
            for _, y in stroke:
                bottom = max(bottom, y)
    return max(1, int(bottom // (PAGE_H + PAGE_GAP)) + 1)


# --- Changing it -------------------------------------------------------------


def _add(kind: str, strokes: list, by: str = "flash", text: str = "",
         color: str = "ink", pen: float = 1.6) -> dict:
    board = _load()
    item = {"id": f"i{board['next']}", "kind": kind, "by": by,
            "strokes": strokes, "color": color if color in COLORS else "ink",
            "w": round(float(pen), 2), "at": round(time.time(), 2),
            "rev": int(board.get("rev", 0)) + 1}
    if text:
        item["text"] = text
    board["next"] = int(board["next"]) + 1
    board["items"].append(item)
    return item


def _touch(item: dict) -> None:
    """Mark ITEM changed, so clients that have it draw it again."""

    item["rev"] = int(_load().get("rev", 0)) + 1


def _seed(text: str) -> int:
    return zlib.crc32(text.encode("utf-8")) ^ int(_load()["next"])


def _room() -> tuple[float, float]:
    """Where lines start and how wide they may run."""

    board = _load()
    if board["paper"]:
        return MARGIN_X, PAGE_W - 2 * MARGIN_X
    return 0.0, BOARD_W


def _top_of_page(y: float) -> float:
    """Y moved onto a sheet's writing area when it falls in a gap or below
    a sheet's bottom margin."""

    step = PAGE_H + PAGE_GAP
    page = int(y // step)
    within = y - page * step
    if within < MARGIN_TOP:
        return page * step + MARGIN_TOP
    if within > PAGE_H - MARGIN_BOTTOM:
        return (page + 1) * step + MARGIN_TOP
    return y


def _line_y(size: float) -> float:
    """The baseline for the next line of SIZE, at the cursor."""

    board = _load()
    y = board["cursor"]["y"] + size * 1.25
    if board["paper"]:
        y = _top_of_page(y - size) + size
    return y


def _follow(x: float, y: float) -> None:
    """Point the camera at what was just written."""

    board = _load()
    left, room = _room()
    board["camera"] = {"x": round(left + room / 2, 1),
                       "y": round(max(y - 180, 300.0), 1),
                       "zoom": board["camera"].get("zoom", 1.0)}


def _write_lines(text: str, kind: str, color: str, indent: float = 0.0,
                 bullet: bool = False) -> list[dict]:
    board = _load()
    size = SIZES.get(kind, SIZES["text"])
    left, room = _room()
    left += indent
    room -= indent
    made = []
    for n, part in enumerate(
        handwriting.wrap(text, size, room - (18 if bullet else 0))
    ):
        y = _line_y(size)
        x = left + (18 if bullet else 0)
        strokes, end = handwriting.write(part, x, y, size, _seed(part))
        if bullet and n == 0:
            dot_y = y - size * 0.45
            strokes = [
                _circle(left + 6, dot_y, 1.7, _seed(part) + 1)
            ] + strokes
        pen = 2.2 if kind == "title" else 1.8 if kind == "heading" else 1.4
        item = _add(kind, strokes, text=part, color=color, pen=pen)
        item["base"] = [round(x, 1), round(y, 1), size]
        if bullet and n == 0:
            item["dot"] = 1
        if n:
            item["cont"] = True
        made.append(item)
        if kind == "title":
            under = handwriting.line(
                [[x - 2, y + 7], [min(end + 6, left + room), y + 9]],
                _seed(part) + 7,
                0.8,
            )
            line_item = _add("underline", [under], color="clay", pen=1.6)
            line_item["under"] = item["id"]
            made.append(line_item)
        board["cursor"] = {"x": end, "y": y + size * 0.55}
    return made


def _gap(points: float) -> None:
    board = _load()
    board["cursor"]["y"] = board["cursor"]["y"] + points


def open_board(paper: Optional[bool] = None, by: str = "flash",
               title: str = "") -> str:
    with _lock:
        board = _load()
        board["open"] = True
        board["opened_by"] = by
        if paper is not None and bool(paper) != board["paper"]:
            _set_paper(bool(paper))
        if title:
            board["title"] = handwriting.plain(title)[:80]
        _save()
        kind = "paper" if board["paper"] else "the board"
        return f"Opened {kind}. " + read()


def close_board(by: str = "flash") -> str:
    with _lock:
        _load()["open"] = False
        _load()["opened_by"] = by
        _save()
        return "Closed the board. What is on it stays."


def _onto_paper() -> None:
    """What was on the endless board, on the sheet: what runs off its
    sides is made to fit between the margins, and nothing sits across the
    edge between two sheets."""

    from . import boardart

    board = _load()
    items = [i for i in board["items"] if i.get("strokes")]
    if not items:
        return
    x0, y0, x1, _ = bounds(items)
    if x0 < 20 or x1 > PAGE_W - 20:
        small = min(1.0, (PAGE_W - 2 * MARGIN_X) / max(1.0, x1 - x0))
        if small < 1.0:
            boardart._scale(items, small, x0, y0)
        boardart._move(items, MARGIN_X - x0, MARGIN_TOP - y0)
    settle()
    board["cursor"] = {"x": 0.0, "y": _top_of_page(bounds(items)[3] + 30) - 20}


def settle() -> None:
    """On paper, whatever a change left across the edge between two sheets
    goes to the top of the next one, with what came after it on its sheet;
    the next sheet makes room only when it has to."""

    from . import boardart

    board = _load()
    if not board["paper"]:
        return
    step, room = PAGE_H + PAGE_GAP, PAGE_H - MARGIN_TOP - MARGIN_BOTTOM
    pieces: dict[str, list[dict]] = {}
    for item in board["items"]:
        if item.get("strokes"):
            owner = item.get("in") or item.get("under") or item.get("on") \
                or item.get("inside")
            key = item["group"] if item.get("art") and item.get("group") else \
                owner if owner in pieces else item["id"]
            pieces.setdefault(key, []).append(item)
    chunks = list(pieces.values())
    for page in range(200):
        top, end = page * step, page * step + PAGE_H - MARGIN_BOTTOM + 34
        boxes = [(bounds(c), c) for c in chunks]
        if max(b[3] for b, _ in boxes) <= end:
            break
        over = [b for b, _ in boxes if top <= b[1] < top + step and b[3] > end
                and b[3] - b[1] <= room and b[3] < top + step + MARGIN_TOP]
        if not over:
            continue
        first = min(b[1] for b in over)
        going = [(b, c) for b, c in boxes if first - 1 <= b[1] < top + step
                 and b[3] - b[1] <= room]
        after = [(b, c) for b, c in boxes if b[1] >= top + step]
        down = top + step + MARGIN_TOP - first
        low = max(b[3] for b, _ in going) + down + 18
        high = min((b[1] for b, _ in after), default=low)
        for b, c in after:
            if high < low:
                boardart._move(c, 0, low - high)
        for b, c in going:
            boardart._move(c, 0, down)
        boardart._reroute({i["id"] for _, c in going + after for i in c})


def _set_paper(on: bool) -> None:
    board = _load()
    board["paper"] = on
    if not board["items"]:
        board["cursor"] = {"x": 0.0, "y": MARGIN_TOP - 20 if on else 0.0}
    if on and board["items"]:
        _onto_paper()
    if on:
        board["camera"] = {"x": PAGE_W / 2, "y": PAGE_H / 2 - 40,
                           "zoom": board["camera"].get("zoom", 1.0)}


def paper(on: bool = True) -> str:
    with _lock:
        board = _load()
        board["open"] = True
        _set_paper(bool(on))
        _save()
        return ("Paper mode: a letter-size sheet, ready to print."
                if on else "Back to the endless board.")


# How a note that corrects the board begins. The board is changed where it
# is wrong; a correction is never written on it as one more line.
_CORRECTS = re.compile(
    r"^\W*(?:(?:clarification|clarifying|clarified|correction|correcting|corrected|erratum"
    r"|errata|disregard|scratch that|strike that|i meant|ignore (?:the "
    r")?(?:above|previous|last))"
    r"\b|(?:clarifications?|corrections?)\W*$)",
    re.I,
)
_MAY_CORRECT = re.compile(
    r"^\W*(?:update|updated|edit|edited|revised|revision|actually|fix|fixed|note|not|instead)"
    r"\b\s*[:,\-(]", re.I)


_SMALL = {
    "the",
    "and",
    "for",
    "are",
    "was",
    "that",
    "this",
    "with",
    "you",
    "not",
    "now",
}


def _check_words(texts: list[str]) -> None:
    """Refuse writing that corrects the board instead of changing it."""

    lines = [
        ln for ln in _written(_load()["items"]) if ln[0].get("by") != "you"
    ]
    if not lines:
        return
    for text in texts:
        sure = _CORRECTS.match(text or "")
        if not sure and not _MAY_CORRECT.match(text or ""):
            continue
        said = {w for w in re_words(" ".join(texts) if sure else text)
                if len(w) > 2 and w not in _SMALL}
        near = sorted(
            lines,
            key=lambda ln: (
                -len(
                    said
                    & {
                        w
                        for w in re_words(_words(ln))
                        if len(w) > 2 and w not in _SMALL
                    }
                )
            ),
        )
        shared = len(
            said
            & {
                w
                for w in re_words(_words(near[0]))
                if len(w) > 2 and w not in _SMALL
            }
        )
        if not sure and shared < 2:
            continue
        closest = "; ".join(
            f"{ln[0]['id']} {_words(ln)[:70]!r}" for ln in near[:3]
        )
        raise BoardError(
            f"Not written: {text[:80]!r} is a correction, and the board is "
            f"put right in "
            "place, never with a note about it. change the line that is "
            "wrong (id and its "
            "new text), or erase it (id). Closest on the board: "
            + closest
            + ". If the "
            "user asked for exactly these words, send it again with as_is "
            "true."
        )


def write(text: str, color: str = "ink", kind: str = "text", x: Any = None,
          y: Any = None, inside: Any = None, size: Any = None,
          by: str = "flash") -> str:
    """Write TEXT in Flash's hand: on the next lines, wrapped; with its top
    left at X, Y exactly; or in the middle of INSIDE (a shape, a drawing's
    part or a whole drawing), wrapped and made smaller until it fits."""

    text = str(text or "").strip()
    if not text:
        raise BoardError("Nothing to write.")
    num = lambda v: (  # noqa: E731
        v not in (None, "")
        and str(v).replace(".", "", 1).lstrip("-").isdigit()
    )
    with _lock:
        board = _load()
        board["open"] = True
        if inside not in (None, "", []):
            from . import boardart
            target = _targets(inside)
            made, used = boardart.words_inside(
                target, text, color, by, float(size) if num(size) else None
            )
            group = _group(made)
            _save()
            name = target[0].get("name") if len(target) == 1 else None
            said = (
                f"Wrote {text!r} inside "
                f"{target[0]['id'] if len(target) == 1 else 'them'}"
                + (f" ({name})" if name else "")
                + f" as {group} {_where(made)}, size {used:.1f}"
            )
            if used < 7:
                said += (
                    ": small to fit, so a bigger shape or fewer words would "
                    "read better"
                )
            return said + "."
        if num(x) and num(y):
            size_ = (
                float(size) if num(size) else SIZES.get(kind, SIZES["text"])
            )
            left, room = _room()
            x0, top = float(x), float(y)
            wide = (
                max(80.0, left + room - x0)
                if board["paper"]
                else max(80.0, BOARD_W - x0, 240.0)
            )
            made = []
            for n, part in enumerate(
                handwriting.wrap(text.replace("\n", " "), size_, wide)
            ):
                base = top + size_ + n * size_ * 1.3
                strokes, _ = handwriting.write(
                    part, x0, base, size_, _seed(part)
                )
                item = _add(
                    kind if kind in SIZES else "text",
                    strokes,
                    by=by,
                    text=part,
                    color=color,
                    pen=1.4 if size_ < 18 else 2.0,
                )
                item["base"] = [round(x0, 1), round(base, 1), round(size_, 2)]
                if n:
                    item["cont"] = True
                made.append(item)
            group = _group(made)
            bottom = bounds(made)[3]
            if bottom > board["cursor"]["y"]:
                board["cursor"] = {"x": 0.0, "y": bottom + 10}
            _save()
            from . import boardart
            ids = {i["id"] for i in made}
            clash = [
                p for p in boardart.overlaps() if p[0] in ids or p[1] in ids
            ]
            said = (
                f"Wrote {len(made)} line{'s' if len(made) != 1 else ''} as "
                f"{group} {_where(made)}"
            )
            if clash:
                said += f". It overlaps {boardart._pairs(clash)}"
            return said + "."
        if board["items"]:
            _gap(6)
        made = []
        for para in text.split("\n"):
            if para.strip():
                made += _write_lines(
                    para.strip(), kind if kind in SIZES else "text", color
                )
        group = _group(made)
        _follow(0, board["cursor"]["y"])
        _save()
        return (f"Wrote {len(made)} line{'s' if len(made) != 1 else ''} as "
                f"{group} {_where(made)}.")


def notes(title: str = "", sections: Any = None, points: Any = None,
          replace: Any = None) -> str:
    """Clean notes: a title, then sections of a heading and short points,
    laid out with room between them. REPLACE names notes already on the
    board (a group like g1, or 'title') to write these in their place, so
    a change never leaves two copies."""

    groups: list[tuple[str, list[str]]] = []
    for sec in sections or []:
        if isinstance(sec, dict):
            heading = str(sec.get("heading") or "").strip()
            items = sec.get("points") or sec.get("items") or []
        else:
            heading, items = str(sec).strip(), []
        if isinstance(items, str):
            items = [items]
        groups.append(
            (heading, [str(p).strip() for p in items if str(p).strip()])
        )
    if points:
        loose = [points] if isinstance(points, str) else list(points)
        groups.insert(
            0, ("", [str(p).strip() for p in loose if str(p).strip()])
        )
    if not title and not groups:
        raise BoardError("Give a title, sections or points.")
    with _lock:
        board = _load()
        board["open"] = True
        if replace in (None, "", []):
            replace = _same_notes(title, groups)
        old_title = next(
            (i for i in board["items"] if i.get("kind") == "title"), None
        )
        if (
            title
            and not groups
            and old_title is not None
            and replace in (None, "", [])
        ):
            # Only a title, and the board has one: a new title, in place.
            from . import boardart
            made = boardart._rewrite(old_title, title)
            _save()
            return (f"Changed the title to {handwriting.plain(title)!r} "
                    f"{_where(made)}, where the old one was.")
        old_box, gone = None, []
        if replace not in (None, "", []):
            hit = _targets(replace)
            names = {i.get("group") for i in hit if i.get("group")}
            gone = [
                i
                for i in board["items"]
                if i in hit or (i.get("group") and i.get("group") in names)
            ]
            old_group = next(iter(names)) if len(names) == 1 else ""
            old_box = bounds(gone)
            for i in gone:
                board["items"].remove(i)
            first = SIZES[
                "title"
                if title
                else "heading"
                if groups and groups[0][0]
                else "point"
            ]
            board["cursor"] = {"x": 0.0, "y": old_box[1] - first * 0.25}
            top = next((i for i in gone if i.get("text")), None)
            if top is not None and top.get("base") and top["base"][2] == first:
                # On the very line the old ones began.
                board["cursor"]["y"] = top["base"][1] - first * 1.25
        elif board["items"]:
            _gap(26)
        made: list[dict] = []
        if title:
            if old_box is not None or not board.get("title"):
                board["title"] = handwriting.plain(title)[:80]
            made += _write_lines(str(title).strip(), "title", "ink")
            _gap(16)
        parts: list[list[dict]] = []
        for heading, items in groups:
            part: list[dict] = []
            if heading:
                part += _write_lines(heading, "heading", "clay")
                _gap(4)
            for point in items:
                part += _write_lines(point, "point", "ink", indent=6,
                                     bullet=True)
                _gap(3)
            _gap(14)
            parts.append(part)
            made += part
        if old_box is not None:
            from . import boardart
            top = next((i for i in gone if i.get("text")), None)
            if top is not None and top.get("base") and made[0].get("base") \
                    and top.get("kind") == made[0].get("kind"):
                # Notes that were moved aside are written over where they are.
                aside = round(top["base"][0] - made[0]["base"][0], 1)
                if aside:
                    boardart._move(made, aside, 0)
            _keep_lines(gone, made)
        if old_box is not None and old_group:
            group = old_group
            for item in made:
                item["group"] = group
        else:
            group = _group(made)
        for n, part in enumerate(parts, 1):
            for item in part:
                item["part"] = n
        if old_box is not None and made:
            from . import boardart
            new_box = bounds(made)
            boardart._shift_below(old_box[3] + 1, new_box[3] - old_box[3],
                                  old_box[0], max(old_box[2], new_box[2]),
                                  {i["id"] for i in made})
            settle()
            board["cursor"] = {"x": 0.0, "y": max(
                (bounds([i])[3] for i in board["items"] if i.get("strokes")),
                default=0.0) + 4}
        _follow(0, bounds(made)[3] if made else board["cursor"]["y"])
        _save()
        said = [
            f"{'Rewrote' if old_box else 'Wrote'} the notes as {group} "
            f"{_where(made)}"
        ]
        for n, part in enumerate(parts, 1):
            if part:
                said.append(f"{group}.{n} {_where(part)}")
        return "; ".join(said) + "."


def _same_notes(title: str, groups: list) -> str:
    """The notes already on the board that these are a newer version of:
    most of their lines are in them. "" when there are none."""

    fresh = {
        _plainly(w)
        for heading, points in groups
        for w in [heading, *points]
        if w
    }
    found: dict[str, list[str]] = {}
    for line in _written(_load()["items"]):
        if line[0].get("part") and line[0].get("group"):
            found.setdefault(line[0]["group"], []).append(
                _plainly(_words(line))
            )
    for group, lines in reversed(found.items()):
        if len(lines) > 1 and sum(w in fresh for w in lines) >= 0.75 * len(
            lines
        ):
            return group
    return ""


def _plainly(text: str) -> str:
    return " ".join(re_words(handwriting.plain(text)))


def _written(items: list[dict]) -> list[list[dict]]:
    """The lines of writing in ITEMS, each with the lines it wrapped onto."""

    lines: list[list[dict]] = []
    for item in items:
        if not item.get("text"):
            continue
        if item.get("cont") and lines:
            lines[-1].append(item)
        else:
            lines.append([item])
    return lines


def _words(line: list[dict]) -> str:
    text = ""
    for item in line:
        text = text[:-1] + item["text"] if text.endswith("-") else \
            f"{text} {item['text']}".strip()
    return text


def _keep_lines(gone: list[dict], made: list[dict]) -> None:
    """MADE is GONE written over: a line that says the same keeps its id
    and its very strokes (moved to its new place if it has one), and a
    line with new words keeps the id of the one it replaces. So a screen
    rubs out and writes only what is different."""

    old, new = _written(gone), _written(made)
    key = lambda line: (line[0].get("kind"), _words(line))  # noqa: E731
    match = difflib.SequenceMatcher(
        None, [key(o) for o in old], [key(n) for n in new], autojunk=False
    )
    rules = {i["under"]: i for i in made if i.get("under")}
    old_rules = {i["under"]: i for i in gone if i.get("under")}
    for what, a0, a1, b0, b1 in match.get_opcodes():
        if what not in ("equal", "replace"):
            continue
        for was, now in zip(old[a0:a1], new[b0:b1]):
            if was[0].get("kind") != now[0].get("kind"):
                continue
            same = what == "equal" and len(was) == len(now)
            for o, n in zip(was, now):
                rule, old_rule = rules.get(n["id"]), old_rules.get(o["id"])
                n["id"] = o["id"]
                stays = same and _keep_strokes(o, n)
                if rule is not None:
                    rule["under"] = o["id"]
                    if old_rule is not None:
                        rule["id"] = old_rule["id"]
                        if stays:
                            rule.update(
                                strokes=old_rule["strokes"],
                                at=old_rule["at"],
                                rev=old_rule["rev"],
                            )


def _keep_strokes(o: dict, n: dict) -> bool:
    """N, the same words as O, takes O's strokes to where N goes. True
    when that is where they were, so nothing about it changed."""

    if (
        not o.get("base")
        or o["base"][2] != n["base"][2]
        or o.get("color") != n.get("color")
    ):
        return False
    dx = round(n["base"][0] - o["base"][0], 1)
    dy = round(n["base"][1] - o["base"][1], 1)
    n["at"] = o.get("at", n["at"])
    if dx or dy:
        n["strokes"] = [
            [[round(p[0] + dx, 1), round(p[1] + dy, 1)] for p in st]
            for st in o["strokes"]
        ]
        return False
    n["strokes"], n["rev"] = o["strokes"], o.get("rev", n["rev"])
    return True


def _group(made: list[dict]) -> str:
    """Mark MADE as one group (one call's notes or writing) and name it."""

    board = _load()
    name = f"g{int(board.get('groups', 0)) + 1}"
    board["groups"] = int(board.get("groups", 0)) + 1
    for item in made:
        item["group"] = name
    return name


def bounds(items: list[dict]) -> tuple[float, float, float, float]:
    """The box that holds every stroke of ITEMS: left, top, right, bottom."""

    xs = [p[0] for i in items for s in i.get("strokes", []) for p in s]
    ys = [p[1] for i in items for s in i.get("strokes", []) for p in s]
    if not xs:
        raise BoardError("Those items have nothing drawn.")
    return min(xs), min(ys), max(xs), max(ys)


def _where(items: list[dict]) -> str:
    if not items:
        return "[empty]"
    x0, y0, x1, y1 = bounds(items)
    return f"[{x0:.0f},{y0:.0f} to {x1:.0f},{y1:.0f}]"


def _targets(what: Any) -> list[dict]:
    """The items WHAT names: item ids (i4), groups (g1), parts of a group's
    notes (g1.2, its second heading and points), "all", "last" (the last
    group or item), or words written on the board (a heading names its
    part)."""

    items = _load()["items"]
    names = [what] if isinstance(what, str) else list(what or [])
    found: list[dict] = []
    for raw in names:
        name = str(raw or "").strip()
        low = name.lower()
        if not name:
            continue
        if low in ("all", "everything", "board"):
            hit = [i for i in items if i.get("kind") not in ("highlight",)]
        elif low == "title":
            title = next((i for i in items if i.get("kind") == "title"), None)
            hit = [title] if title else []
        elif low == "last":
            last = items[-1] if items else None
            hit = [
                i
                for i in items
                if last
                and last.get("group")
                and i.get("group") == last["group"]
            ] or ([last] if last else [])
        elif (
            low.startswith("g")
            and "." in low
            and low.partition(".")[0][1:].isdigit()
        ):
            group, _, part = low.partition(".")
            hit = [i for i in items if i.get("group") == group
                   and (str(i.get("part", "")) == part
                        or str(i.get("name", "")).lower() == part)]
        elif low.startswith("g") and low[1:].isdigit():
            hit = [i for i in items if i.get("group") == low]
        elif low.startswith("i") and low[1:].isdigit():
            hit = [i for i in items if i["id"] == low]
        elif any(str(i.get("name", "")).lower() == low for i in items):
            # A named part of a drawing, from the newest drawing that has it.
            named = [i for i in items if str(i.get("name", "")).lower() == low]
            newest = named[-1].get("group")
            hit = [i for i in named if i.get("group") == newest] or named[-1:]
        else:
            # Words on the board: the line, or the whole part for a heading,
            # or the whole notes for their title.
            shape = next((i for i in items if i.get("words")
                          and low in str(i["words"]).lower()), None)
            if shape is not None:
                found += [shape] if shape not in found else []
                continue
            line = next((i for i in items if i.get("text")
                         and low in str(i["text"]).lower()), None)
            hit = []
            if line is not None:
                if line.get("kind") == "heading" and line.get("group"):
                    hit = [i for i in items if i.get("group") == line["group"]
                           and i.get("part") == line.get("part")]
                elif line.get("kind") == "title" and line.get("group"):
                    hit = [i for i in items if i.get("group") == line["group"]]
                else:
                    hit = [line]
        if not hit:
            raise BoardError(f"Nothing on the board is {name!r}. Read the "
                             "board for its ids (like i4), groups (g1) and "
                             "parts (g1.2).")
        found += [i for i in hit if i not in found]
    if not found:
        raise BoardError("Say what to draw around: ids, groups or words on "
                         "the board.")
    return found


def _ellipse(cx: float, cy: float, rx: float, ry: float,
             seed: int) -> list[list[float]]:
    import math
    import random

    rnd = random.Random(seed)
    start = rnd.uniform(0, 6.3)
    points = []
    for k in range(57):
        t = start + 2 * math.pi * k / 54
        wob = 1 + 0.015 * math.sin(t * 3 + start)
        points.append([round(cx + rx * wob * math.cos(t), 1),
                       round(cy + ry * wob * math.sin(t), 1)])
    return points


def _edge(box: tuple, toward: tuple, gap: float) -> list[float]:
    """Where a line from BOX's middle toward TOWARD leaves BOX, GAP beyond."""

    x0, y0, x1, y1 = box
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    dx, dy = toward[0] - cx, toward[1] - cy
    if dx == 0 and dy == 0:
        return [cx, cy]
    hw, hh = (x1 - x0) / 2 + gap, (y1 - y0) / 2 + gap
    t = min(hw / abs(dx) if dx else float("inf"),
            hh / abs(dy) if dy else float("inf"))
    return [round(cx + dx * t, 1), round(cy + dy * t, 1)]


def _box(x: float, y: float, w: float, h: float) -> list[list[float]]:
    return [[x, y], [x + w, y], [x + w, y + h], [x, y + h], [x, y + 1.5]]


def _circle(x: float, y: float, r: float, seed: int) -> list[list[float]]:
    import math
    import random

    rnd = random.Random(seed)
    start = rnd.uniform(0, 6.3)
    squash = 1 + rnd.gauss(0, 0.05)
    points = []
    for k in range(49):
        t = start + 2 * math.pi * k / 46
        wob = 1 + 0.02 * math.sin(t * 3 + start)
        points.append([round(x + r * wob * math.cos(t), 1),
                       round(y + r * wob * squash * math.sin(t), 1)])
    return points


def draw(shape: str, points: Any = None, x: Any = None, y: Any = None,
         w: Any = None, h: Any = None, r: Any = None, color: str = "ink",
         label: str = "", by: str = "flash", around: Any = None,
         between: Any = None, padding: Any = None) -> str:
    """A hand-drawn shape: line, arrow, box, circle, path, underline or
    highlight. AROUND names what is on the board (ids, groups, parts or
    words) and the shape is fitted to its measured bounds: a box or circle
    enclosing it with PADDING, an underline under it, a highlight behind
    it. BETWEEN names two things for a line or arrow from one to the other.
    Without them, coordinates (points, or x, y, w, h, r) place it."""

    shape = str(shape or "").strip().lower()
    if shape in ("rect", "rectangle", "square"):
        shape = "box"
    if shape in ("ellipse", "oval", "ring"):
        shape = "circle"
    num = lambda v, d: float(v) if v not in (None, "") else d  # noqa: E731
    pad = max(0.0, min(80.0, num(padding, 12.0)))
    with _lock:
        board = _load()
        board["open"] = True
        seed = _seed(shape + str(points) + str(around) + str(between))
        strokes: list = []
        width, alpha, before = 1.6, None, None
        target = _targets(around) if around not in (None, "", []) else None
        box = bounds(target) if target else None

        ends = None
        if (
            shape in ("line", "arrow")
            and not points
            and between in (None, "", [])
            and x not in (None, "")
            and y not in (None, "")
            and (w not in (None, "") or h not in (None, ""))
        ):
            # From (x, y) across by w and down by h.
            points = [[num(x, 0), num(y, 0)],
                      [num(x, 0) + num(w, 0), num(y, 0) + num(h, 0)]]
        if between not in (None, "", []):
            pair = [between] if isinstance(between, str) else list(between)
            if len(pair) != 2:
                raise BoardError("between takes two things: from and to.")
            a_box, b_box = bounds(_targets(pair[0])), bounds(_targets(pair[1]))
            a_mid = ((a_box[0] + a_box[2]) / 2, (a_box[1] + a_box[3]) / 2)
            b_mid = ((b_box[0] + b_box[2]) / 2, (b_box[1] + b_box[3]) / 2)
            ends = [_edge(a_box, b_mid, 8), _edge(b_box, a_mid, 8)]

        if shape in ("line", "arrow", "path", "underline"):
            given = [[float(p[0]), float(p[1])] for p in (points or [])
                     if isinstance(p, (list, tuple)) and len(p) >= 2]
            if ends:
                given = ends
            elif shape == "underline" and box:
                x0, _, x1, y1 = box
                given = [[x0 - 2, y1 + 5], [x1 + 2, y1 + 6]]
            elif shape == "underline" and len(given) < 2:
                last = next(
                    (i for i in reversed(board["items"]) if i.get("text")),
                    None,
                )
                if last is None:
                    raise BoardError("Nothing written to underline.")
                x0, _, x1, y1 = bounds([last])
                given = [[x0, y1 + 4], [x1, y1 + 5]]
            elif box and shape in ("line", "arrow") and len(given) < 2:
                raise BoardError(f"A {shape} next to something needs between "
                                 "(from and to) or points.")
            if len(given) < 2:
                raise BoardError(
                    f"{_a(shape).capitalize()} needs two ends: give "
                    "between (from and to, like ['i4', 'g2']) or "
                    "points [[x, y], [x, y]]."
                )
            strokes.append(handwriting.line(given, seed))
            if shape == "arrow":
                import math
                (x0, y0), (x1, y1) = given[-2], given[-1]
                ang = math.atan2(y1 - y0, x1 - x0)
                for side in (-1, 1):
                    a = ang + math.pi + side * 0.45
                    strokes.append(
                        handwriting.line(
                            [
                                [x1, y1],
                                [x1 + 12 * math.cos(a), y1 + 12 * math.sin(a)],
                            ],
                            seed + side,
                            0.5,
                        )
                    )
        elif shape == "box":
            if box:
                x0, y0, x1, y1 = box
                bx, by_, bw, bh = (
                    x0 - pad,
                    y0 - pad,
                    x1 - x0 + 2 * pad,
                    y1 - y0 + 2 * pad,
                )
            else:
                bw, bh = num(w, 200.0), num(h, 90.0)
                if label:
                    # Big enough for its words, which go inside it.
                    lines = handwriting.wrap(label, SIZES["text"], 160)
                    bw = max(bw, max(handwriting.width(ln, SIZES["text"])
                                     for ln in lines) + 30)
                    bh = max(bh, len(lines) * SIZES["text"] * 1.55 + 22)
                bx, by_ = _free(num(x, None), num(y, None), bw, bh)
            strokes.append(handwriting.line(_box(bx, by_, bw, bh), seed))
        elif shape == "circle":
            if box:
                # An ellipse through the box's corners holds all of it:
                # its half-widths are the box's times the square root of 2.
                x0, y0, x1, y1 = box
                rx = ((x1 - x0) / 2 + pad) * 1.415
                ry = ((y1 - y0) / 2 + pad) * 1.415
                strokes.append(
                    _ellipse((x0 + x1) / 2, (y0 + y1) / 2, rx, ry, seed)
                )
            else:
                rr = num(r, 50.0)
                left_x = num(x, None)
                top_y = num(y, None)
                fx, fy = _free(
                    None if left_x is None else left_x - rr,
                    None if top_y is None else top_y - rr,
                    2 * rr,
                    2 * rr,
                )
                strokes.append(_circle(fx + rr, fy + rr, rr, seed))
        elif shape == "highlight":
            if not box:
                raise BoardError("Say what to highlight with around.")
            x0, y0, x1, y1 = box
            # Broad soft strokes, one per line of writing, under the ink.
            rows = sorted({(round(bounds([i])[1]), round(bounds([i])[3]))
                           for i in target if i.get("text")}) or [(y0, y1)]
            width = max(8.0, min(30.0, min(b - a for a, b in rows) + 4))
            for a_, b_ in rows:
                mid = (a_ + b_) / 2
                strokes.append(handwriting.line([[x0 - 4, mid], [x1 + 4, mid]],
                                                seed + int(mid), 0.3))
            alpha = 0.28
            color = color if color != "ink" else "clay"
            before = min(board["items"].index(i) for i in target)
        else:
            raise BoardError(f"No shape {shape!r}: line, arrow, box, circle, "
                             "path, underline or highlight.")
        item = _add(shape, strokes, by=by, color=color, pen=width)
        if alpha is not None:
            item["a"] = alpha
        if before is not None:
            board["items"].remove(item)
            board["items"].insert(before, item)
        if label:
            xs = [p[0] for st in strokes for p in st]
            ys = [p[1] for st in strokes for p in st]
            size = SIZES["text"]
            if box and shape in ("box", "circle"):
                # Beside what it marks, not over it.
                lx, ly = max(xs) + 12, min(ys) + size + 4
                text_strokes, _ = handwriting.write(
                    label, lx, ly, size, _seed(label)
                )
                lab = _add("label", text_strokes, by=by,
                           text=handwriting.plain(label), color=color, pen=1.4)
                lab["base"] = [lx, ly, size]
            elif shape in ("box", "circle"):
                # Inside, in the middle, wrapped to fit.
                lines = handwriting.wrap(label, size, 160)
                cx_, cy_ = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2
                lh = size * 1.55
                top = cy_ - lh * len(lines) / 2
                item["shape"] = "circle" if shape == "circle" else "box"
                for j, ln in enumerate(lines):
                    lw = handwriting.width(ln, size)
                    lx, ly = cx_ - lw / 2, top + j * lh + size * 1.18
                    text_strokes, _ = handwriting.write(
                        ln, lx, ly, size, _seed(ln)
                    )
                    lab = _add(
                        "label",
                        text_strokes,
                        by=by,
                        text=handwriting.plain(ln),
                        color=color,
                        pen=1.4,
                    )
                    lab["base"] = [round(lx, 1), round(ly, 1), size]
                    lab["in"] = item["id"]
            else:
                lx, ly = min(xs) + 10, (min(ys) + max(ys)) / 2 - 8
                text_strokes, _ = handwriting.write(
                    label, lx, ly, size, _seed(label)
                )
                lab = _add("label", text_strokes, by=by,
                           text=handwriting.plain(label), color=color, pen=1.4)
                lab["base"] = [lx, ly, size]
                lab["on"] = item["id"]
        if ends:
            item["link"] = (
                [_targets(pair[0])[0]["id"], _targets(pair[1])[0]["id"]]
                if len(_targets(pair[0])) == 1 and len(_targets(pair[1])) == 1
                else None
            )
            if not item["link"]:
                item.pop("link")
            item["head"] = shape == "arrow"
        bottom = max(p[1] for st in strokes for p in st)
        if bottom > board["cursor"]["y"]:
            board["cursor"] = {"x": 0.0, "y": bottom + 10}
        _save()
        place = (
            f" around {_where(target)}"
            if target and shape != "underline"
            else ""
        )
        said = (f"Drew the {shape} {item['id']}{place} "
                f"{_where([item])}" + (f" with {label!r}" if label else ""))
        from . import boardart
        others = sorted({o for p in boardart.overlaps() if item["id"] in p
                         for o in p if o != item["id"]})
        if others:
            said += (
                f". It crosses {', '.join(others[:6])}: move it with change, "
                "or use diagram, which finds free space"
            )
        return said + "."


def _a(word: str) -> str:
    return ("an " if word[:1].lower() in "aeiou" else "a ") + word


def _free(x: Optional[float], y: Optional[float], w: float, h: float
          ) -> tuple[float, float]:
    """Where a new W by H shape goes: at X, Y when that place is empty,
    else the nearest free space below it (or below everything)."""

    from . import boardart

    others = boardart._boxes()
    if x is not None and y is not None:
        yy = y
        for _ in range(80):
            if not boardart._hits((x, yy, x + w, yy + h), others):
                return x, yy
            yy += 20
    sx, sy, _ = boardart.spot(w, h)
    return (x if x is not None else sx), sy


def pen(strokes: Any, color: str = "ink", width: Any = 2.0) -> dict:
    """The user's own drawing, from a finger or a mouse."""

    clean = []
    for stroke in strokes or []:
        pts = [[round(float(p[0]), 1), round(float(p[1]), 1)]
               for p in stroke if isinstance(p, (list, tuple)) and len(p) >= 2]
        if pts:
            clean.append(pts[:4000])
    if not clean:
        raise BoardError("No strokes to add.")
    with _lock:
        _load()["open"] = True
        item = _add("pen", clean[:200], by="you", color=color,
                    pen=max(0.5, min(12.0, float(width or 2.0))))
        _save()
        return item


def camera(x: Any = None, y: Any = None, zoom: Any = None,
           to: str = "") -> str:
    """Move the view: to a place, to an item, to the top, or to fit it all."""

    with _lock:
        board = _load()
        cam = dict(board["camera"])
        to = str(to or "").strip().lower()
        items = board["items"]
        if to in ("fit", "all") and items:
            xs = [p[0] for i in items for s in i["strokes"] for p in s]
            ys = [p[1] for i in items for s in i["strokes"] for p in s]
            cam = {
                "x": (min(xs) + max(xs)) / 2,
                "y": (min(ys) + max(ys)) / 2,
                "zoom": max(
                    0.2,
                    min(
                        2.0,
                        700
                        / max(
                            1.0, max(xs) - min(xs), (max(ys) - min(ys)) * 0.6
                        ),
                    ),
                ),
            }
        elif to == "top":
            left, room = _room()
            cam.update({"x": left + room / 2, "y": 300.0})
        elif to and to != "top" and items:
            x0, y0, x1, y1 = bounds(_targets(to))
            cam.update({"x": (x0 + x1) / 2, "y": (y0 + y1) / 2})
        if x not in (None, ""):
            cam["x"] = float(x)
        if y not in (None, ""):
            cam["y"] = float(y)
        if zoom not in (None, ""):
            cam["zoom"] = max(0.1, min(4.0, float(zoom)))
        board["camera"] = {k: round(float(v), 2) for k, v in cam.items()}
        _save()
        c = board["camera"]
        return (
            f"The view is at {c['x']:.0f}, {c['y']:.0f}, zoom {c['zoom']:.2f}."
        )


def _names(what: Any) -> Any:
    """"i4, g1.2 and i7" as a list; anything else as it is."""

    if isinstance(what, str):
        parts = [
            p for p in re.split(r"\s*(?:,|\band\b)\s*", what.strip()) if p
        ]
        if len(parts) > 1 and all(
            re.fullmatch(r"i\d+|g\d+(?:\.\w+)?", p) for p in parts
        ):
            return parts
    return what


def erase(item_id: Any = "", last: bool = False) -> str:
    with _lock:
        board = _load()
        items = board["items"]
        if last:
            if not items:
                raise BoardError("The board is empty.")
            # The newest, wherever it sits (a highlight goes under its ink).
            gone = max(items, key=lambda i: int(str(i["id"])[1:] or 0))
            items.remove(gone)
        else:
            found = _targets(_names(item_id))
            for item in found:
                items.remove(item)
            if len(found) > 1:
                _save()
                return f"Erased {len(found)} items."
            gone = found[0]
        _save()
        return f"Erased {gone.get('text') or gone['kind']}."


def clear(by: str = "flash") -> str:
    with _lock:
        board = _load()
        # Ids go on from where they were, so nothing new is ever taken for
        # something old by a screen or a printed copy.
        keep = {k: board[k] for k in ("rev", "open", "paper", "next", "groups",
                                      "print", "gen") if k in board}
        board.clear()
        board.update(_empty())
        board.update(keep)
        if by == "you":
            # A new start: a copy on paper is of the old board. When Flash
            # clears to write it over, the copy still counts.
            board["gen"] = int(board.get("gen") or 0) + 1
        board["opened_by"] = by
        if board["paper"]:
            _set_paper(True)
        _save()
        return "Cleared the board."


# --- Boards in other chats ---------------------------------------------------


def _read_board(chat: str) -> Optional[dict]:
    key = _clean(chat)
    if not key:
        return None
    if key in _boards:
        return _boards[key]
    try:
        board = json.loads(_file(key).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return board if isinstance(board, dict) and "items" in board else None


def find_boards(query: str, titles: dict, exclude: str = "",
                limit: int = 5) -> list[dict]:
    """Other chats' boards that fit QUERY, best first, by the chat's title
    (TITLES: chat id to title), the board's title and what is written on it.
    Each {"chat", "chat_title", "title", "lines", "score"}."""

    from .pastchats import stem, terms

    words = terms(query)
    found = []
    for entry in boards():
        chat = entry["chat"]
        if chat == exclude:
            continue
        board = _read_board(chat)
        if not board or not board.get("items"):
            continue
        texts = [str(i.get("text") or "") for i in board["items"]]
        name = str(titles.get(chat) or "")
        title = str(board.get("title") or "")
        heads = [stem(w) for w in re_words(" ".join([name, title]))]
        body = [stem(w) for w in re_words(" ".join(texts))]
        score = sum(3 * heads.count(w) + min(body.count(w), 3) for w in words)
        if words and not score:
            continue
        found.append({"chat": chat, "chat_title": name, "title": title,
                      "lines": sum(1 for t in texts if t), "score": score,
                      "rev": int(board.get("rev") or 0)})
    found.sort(key=lambda f: (-f["score"], -f["rev"]))
    return found[:limit]


def re_words(text: str) -> list[str]:
    return re.findall(r"[\w'-]+", text.lower())


def bring(chat: str) -> str:
    """A copy of CHAT's board put on the board in use, below what is
    there, as new groups: changing one never changes the other."""

    source = _read_board(chat)
    if source is None or not source.get("items"):
        raise BoardError("That chat has no board, or it is empty.")
    if _clean(chat) == _chat.get():
        raise BoardError("That is this chat's own board.")
    import copy as _copy

    with _lock:
        board = _load()
        board["open"] = True
        theirs = _copy.deepcopy(source["items"])
        top = min((p[1] for i in theirs for st in i["strokes"] for p in st),
                  default=0.0)
        shift = 0.0
        if board["items"]:
            _, _, _, bottom = bounds(board["items"])
            shift = bottom + 60 - top
            if board["paper"]:
                shift = _top_of_page(bottom + 60) - top
        names: dict = {}
        made = []
        for item in theirs:
            item["id"] = f"i{board['next']}"
            board["next"] = int(board["next"]) + 1
            item["rev"] = int(board.get("rev", 0)) + 1
            item["at"] = round(time.time(), 2)
            item["strokes"] = [[[p[0], round(p[1] + shift, 1)] for p in st]
                               for st in item["strokes"]]
            old = item.get("group")
            if old:
                if old not in names:
                    board["groups"] = int(board.get("groups", 0)) + 1
                    names[old] = f"g{board['groups']}"
                item["group"] = names[old]
            board["items"].append(item)
            made.append(item)
        if not board.get("title") and source.get("title"):
            board["title"] = source["title"]
        _, _, _, bottom = bounds(board["items"])
        board["cursor"] = {"x": 0.0, "y": bottom + 10}
        x0, y0, x1, y1 = bounds(made)
        board["camera"] = {"x": round((x0 + x1) / 2, 1),
                           "y": round((y0 + y1) / 2, 1),
                           "zoom": board["camera"].get("zoom", 1.0)}
        _save()
        groups = ", ".join(sorted(set(names.values()))) or "loose items"
        return (f"Brought over {len(made)} items as {groups} {_where(made)}. "
                "They are a copy: changing them leaves the other chat's "
                "board as it was.")


# --- PDF ---------------------------------------------------------------------


INK = {"ink": (0.12, 0.11, 0.10), "clay": (0.64, 0.31, 0.18),
       "gray": (0.42, 0.40, 0.36), "blue": (0.18, 0.33, 0.62),
       "green": (0.22, 0.47, 0.30), "red": (0.72, 0.20, 0.18)}


def pdf() -> bytes:
    """The board as a PDF: each sheet a page in paper mode, or the whole
    board fitted onto letter-size pages otherwise. Strokes stay vectors."""

    from . import boardprint

    return boardprint.whole_pdf()


def pdf_document(streams: list[str], title: str,
                 size: tuple[float, float] = (PAGE_W, PAGE_H),
                 keep: bool = False) -> bytes:
    """A PDF of STREAMS, a page each, all of SIZE. KEEP marks a file the
    user saves, so it is never taken for a copy that was printed."""

    objects: list[bytes] = []

    def obj(body: bytes) -> int:
        objects.append(body)
        return len(objects)

    catalog = obj(b"")
    pages_ref = obj(b"")
    kids = []
    for stream in streams:
        data = zlib.compress(("1 J 1 j\n" + stream).encode("latin-1"))
        content = obj(
            b"<< /Length %d /Filter /FlateDecode >>\nstream\n" % len(data)
            + data
            + b"\nendstream"
        )
        kids.append(obj(b"<< /Type /Page /Parent %d 0 R /MediaBox [0 0 %d %d] "
                        b"/Contents %d 0 R /Resources << >> >>"
                        % (pages_ref, size[0], size[1], content)))
    objects[catalog - 1] = b"<< /Type /Catalog /Pages %d 0 R >>" % pages_ref
    objects[pages_ref - 1] = (b"<< /Type /Pages /Kids [" + b" ".join(
        b"%d 0 R" % k for k in kids) + b"] /Count %d >>" % len(kids))
    safe = (
        handwriting.plain(title)
        .replace("\\", "")
        .replace("(", "")
        .replace(")", "")
    )
    info = obj(b"<< /Title (" + safe.encode("latin-1") + b") /Producer (Flash)"
               + (b" /Creator (Flash whiteboard)" if keep else b"") + b" >>")
    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for n, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % n + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    for off in offsets:
        out += b"%010d 00000 n \n" % off
    out += (
        b"trailer\n<< /Size %d /Root %d 0 R /Info %d 0 R "
        b">>\nstartxref\n%d\n%%%%EOF\n"
        % (len(objects) + 1, catalog, info, xref)
    )
    return bytes(out)


def file_name() -> str:
    """The board's title as a file name, with no ending."""

    name = (
        handwriting.plain(_load().get("title") or "Notes").strip() or "Notes"
    )
    return (
        "".join(ch for ch in name if ch.isalnum() or ch in " -_")[:60].strip()
        or "Notes"
    )


def _keep_folder() -> Path:
    """~/Documents/Flash (or ~/Flash), where a person finds a saved board."""

    home = Path.home()
    folder = home / "Documents" / "Flash" if (home / "Documents").is_dir() \
        else home / "Flash"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def save_pdf() -> Path:
    """The board's PDF, saved for the user to keep."""

    target = _keep_folder() / f"{file_name()}.pdf"
    target.write_bytes(pdf())
    return target


def save_png() -> Path:
    """The whole board as one picture, saved for the user to keep. The
    computer turns the board's PDF into it (pdftoppm, or sips on a Mac)."""

    from . import boardprint

    data = boardprint.one_page_pdf()
    target = _keep_folder() / f"{file_name()}.png"
    with tempfile.TemporaryDirectory() as folder:
        page = Path(folder) / "board.pdf"
        page.write_bytes(data)
        if shutil.which("pdftoppm"):
            command = [
                "pdftoppm",
                "-png",
                "-singlefile",
                "-r",
                "144",
                str(page),
                str(Path(folder) / "board"),
            ]
        elif shutil.which("sips"):
            command = [
                "sips",
                "-s",
                "format",
                "png",
                "-s",
                "dpiWidth",
                "144",
                "-s",
                "dpiHeight",
                "144",
                str(page),
                "--out",
                str(Path(folder) / "board.png"),
            ]
        else:
            raise BoardError(
                "This computer can't make the picture itself. The user can: "
                "Save, then Picture (PNG), at the top of the board."
            )
        try:
            subprocess.run(
                command, capture_output=True, timeout=60, check=True
            )  # nosec B603
            made = (Path(folder) / "board.png").read_bytes()
        except (OSError, subprocess.SubprocessError) as exc:
            raise BoardError(f"Could not make the picture: {exc}") from None
        target.write_bytes(made)
    return target


# --- The tool ----------------------------------------------------------------


SCHEMA = {
    "type": "function",
    "function": {
        "name": "whiteboard",
        "description": (
            "A whiteboard you and the user share, shown on their phone and "
            "computer (in voice mode too) and listed on CarPlay. Each chat "
            "has its own board; a team of sparks shares one, each writing in "
            "its own hand. You write in handwriting and draw; the board lays "
            "things out in free space for you. Read the use-the-whiteboard "
            "guide (skill_view) the first time you use it in a chat.\n\n"
            "Pick the action: notes for words (one title per board), diagram "
            "for structure (nodes and edges, no coordinates: flowchart, mind, "
            "tree, timeline, boxes), graph for numbers (line, bar, pie, "
            "scatter, function), sketch for a picture: a named figure, or "
            "parts for anything more complex (a rocket, a room, a machine), "
            "built from as many named shapes and paths as it needs, each "
            "its own item you can name later (like 'window'). draw with "
            "around or between/from-to to mark what is there. Words go in "
            "a shape with write and inside (a part's name, an id or a "
            "group): centred and sized to fit, never moved elsewhere; at an "
            "exact spot with write and x, y. Change things in place, keeping "
            "their ids, with change (also called replace): text for new "
            "words (a line, a whole piece of writing, or the words inside a "
            "shape), points to draw a line or arrow again, inside to move "
            "something into a shape, near, dx/dy, x/y, scale, color, width "
            "to move or restyle; notes with replace to rewrite a set of "
            "notes (the lines that stay are left alone), erase to remove (one "
            "id or several), tidy to pull apart what overlaps, undo to take "
            "back the last change. Never erase and write again to change "
            "something; change it. When something on the board is wrong or "
            "out of date, put it right there: never write a clarification, "
            "correction or update as text on the board. Never guess "
            "coordinates: name "
            "things by id (i4), group (g1), part (g1.2 or g1.window), a "
            "part's name, 'title', 'last', 'all' or words on the board.\n\n"
            "Every result gives ids, boxes [left,top to right,bottom] and "
            "anything that overlaps; read lists everything with its box and "
            "the free space. Fix any overlap before you answer, and say only "
            "what the results show is there.\n\n"
            "Other chats' boards: for 'bring over the board from our chat "
            "about X', find with X, then bring with the chat id; if more than "
            "one fits, ask which (by chat title). Bringing copies it.\n\n"
            "Paper: print prints the board (they say yes first), or with "
            "window true opens the print window on their screen. The board "
            "remembers each print. When it changes after that, print again "
            "prints only the pages that changed, and the result says what to "
            "change on the paper they have: tell them, page by page, in a "
            "few words. A result that says their printed copy is out of date "
            "means do that once you have finished changing the board. If a "
            "board was printed before prints were remembered, ask when they "
            "printed it and give printed_at. pdf and png save a file."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": [
                        "read",
                        "notes",
                        "diagram",
                        "graph",
                        "sketch",
                        "draw",
                        "write",
                        "change",
                        "replace",
                        "erase",
                        "tidy",
                        "undo",
                        "open",
                        "close",
                        "camera",
                        "clear",
                        "paper",
                        "pdf",
                        "png",
                        "print",
                        "find",
                        "bring",
                    ],
                },
                "kind": {
                    "type": "string",
                    "description": "diagram: flowchart, mind, tree, timeline "
                    "or boxes; graph: line, bar, pie, "
                    "scatter or function.",
                },
                "nodes": {
                    "type": "array",
                    "description": "diagram: the things in it, as short "
                    "words, or {id, text, shape (box, round, "
                    "diamond, circle), color, when (timeline), "
                    "parent (tree)}. The first is the centre "
                    "of a mind map.",
                    "items": {},
                },
                "edges": {
                    "type": "array",
                    "description": "diagram: links, each [from, to] or "
                    "[from, to, label], naming nodes by id "
                    "or words.",
                    "items": {},
                },
                "direction": {
                    "type": "string",
                    "enum": ["down", "right"],
                    "description": "diagram: which way a flowchart runs.",
                },
                "near": {
                    "type": "string",
                    "description": "diagram, graph, sketch, change: put it "
                    "beside this (an id, group or words), in "
                    "free space.",
                },
                "replace": {
                    "type": "string",
                    "description": "notes: the notes to write these in "
                    "place of (a group like g1).",
                },
                "labels": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "graph: the names along the bottom, or "
                    "of a pie's slices.",
                },
                "values": {
                    "type": "array",
                    "items": {"type": "number"},
                    "description": "graph: one set of numbers.",
                },
                "series": {
                    "type": "array",
                    "description": "graph: several sets, each {name, values}.",
                    "items": {"type": "object"},
                },
                "fn": {
                    "type": "string",
                    "description": "graph function: y in terms of x, like "
                    "'x^2 - 2' or 'sin(x)'.",
                },
                "x_min": {"type": "number"},
                "x_max": {"type": "number"},
                "x_label": {"type": "string"},
                "y_label": {"type": "string"},
                "figure": {
                    "type": "string",
                    "description": "sketch: star, heart, triangle, cloud, "
                    "person, house, sun, check, cross, "
                    "lightning, smile or arrow.",
                },
                "parts": {
                    "type": "array",
                    "description": "sketch: a drawing built from parts, in "
                    "the drawing's own units (it is sized by "
                    "w, 260 if left out). Each part: name "
                    "(to find it later, like 'window'), shape "
                    "(line, arrow, path, curve, polygon, box, "
                    "round, circle, ellipse, arc), points "
                    "[[x, y], ...] for line, arrow, path, "
                    "curve and polygon (closed: true closes a "
                    "path or curve), x, y, w, h for box and "
                    "round (top left), x, y and r, or w and h, "
                    "for circle, ellipse and arc (centre; arc "
                    "from and to in degrees, 0 right, 90 "
                    "down), color, width, and text to write "
                    "inside it.",
                    "items": {"type": "object"},
                },
                "inside": {
                    "type": "string",
                    "description": "write: put the words in the middle "
                    "of this (a part's name like "
                    "'window', an id, a group), sized "
                    "to fit; change: move it into the "
                    "middle of this, made smaller to "
                    "fit.",
                },
                "size": {
                    "type": "number",
                    "description": "write: how big the letters are; 13.5 "
                    "if left out (made smaller to fit "
                    "inside a shape).",
                },
                "strokes": {
                    "type": "array",
                    "description": "sketch: your own drawing, lists of "
                    "[x, y] in any units; it is sized by w.",
                    "items": {},
                },
                "from": {
                    "type": "string",
                    "description": "draw arrow or line: from this (id or "
                                   "words).",
                },
                "to": {
                    "type": "string",
                    "description": "draw arrow or line: to this; camera: "
                    "'fit', 'top', or an id.",
                },
                "dx": {"type": "number"},
                "dy": {"type": "number"},
                "scale": {
                    "type": "number",
                    "description": "change: 2 is twice as big.",
                },
                "width": {
                    "type": "number",
                    "description": "change: pen width.",
                },
                "query": {
                    "type": "string",
                    "description": "find: what the other chat or its "
                    "board was about.",
                },
                "chat": {
                    "type": "string",
                    "description": "bring: the chat id that find gave, "
                    "whose board to copy onto this one.",
                },
                "title": {
                    "type": "string",
                    "description": "notes: the title; open: the board's name.",
                },
                "sections": {
                    "type": "array",
                    "description": "notes: each part's heading and points.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "heading": {"type": "string"},
                            "points": {
                                "type": "array",
                                "items": {"type": "string"},
                            },
                        },
                    },
                },
                "points": {
                    "type": "array",
                    "description": "notes: points with no heading; "
                    "draw: [[x, y], ...] for a line, "
                    "arrow, path or underline; change: "
                    "new points for a line, arrow or "
                    "path, drawn again in place.",
                    "items": {},
                },
                "text": {
                    "type": "string",
                    "description": "write: the words; change: the new words.",
                },
                "shape": {
                    "type": "string",
                    "enum": [
                        "line",
                        "arrow",
                        "box",
                        "circle",
                        "path",
                        "underline",
                        "highlight",
                    ],
                },
                "around": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "draw: what the box, circle, "
                    "underline or highlight is for: "
                    "ids (i4), groups (g1), parts "
                    "(g1.2), 'last', 'all' or words "
                    "on the board. Fitted to their "
                    "real bounds.",
                },
                "between": {
                    "type": "array",
                    "items": {"type": "string"},
                    "minItems": 2,
                    "maxItems": 2,
                    "description": "draw: an arrow or line from the "
                    "first thing to the second, named "
                    "as for around; it runs edge to "
                    "edge.",
                },
                "padding": {
                    "type": "number",
                    "description": "draw: room left between a box or "
                    "circle and what it is around; 12 "
                    "if left out.",
                },
                "x": {
                    "type": "number",
                    "description": "write, sketch, draw, change: an exact "
                    "spot, x right and y down (the top left).",
                },
                "y": {"type": "number"},
                "w": {"type": "number"},
                "h": {"type": "number"},
                "r": {"type": "number", "description": "circle: radius."},
                "label": {
                    "type": "string",
                    "description": "draw: words written inside it.",
                },
                "color": {"type": "string", "enum": list(COLORS)},
                "zoom": {
                    "type": "number",
                    "description": "camera: 1 is actual size.",
                },
                "id": {
                    "type": "string",
                    "description": "change, erase, tidy: which item, group or "
                    "part (i4, g1, g1.2, 'title', or words); "
                    "erase takes several: 'i4, i7'.",
                },
                "on": {
                    "type": "boolean",
                    "description": "paper: on for a sheet, off for the board; "
                    "open: start on paper.",
                },
                "printer": {
                    "type": "string",
                    "description": "print: which printer; the "
                    "default if left out.",
                },
                "pages": {
                    "type": "string",
                    "description": "print: 'changed' (what differs from "
                    "the copy they have, the default when "
                    "there is one out of date), 'all', or "
                    "numbers like '2,4'.",
                },
                "window": {
                    "type": "boolean",
                    "description": "print: open the print window on "
                    "their screen instead of printing.",
                },
                "printed_at": {
                    "type": "string",
                    "description": "print: when they printed the "
                    "copy they have, for a board "
                    "with no print on record, like "
                    "'2026-03-04 21:40' or '9:40 PM'.",
                },
                "as_is": {
                    "type": "boolean",
                    "description": "write, notes: the user asked for "
                    "exactly these words.",
                },
            },
            "required": ["action"],
        },
    },
}


def _all_words(value: Any) -> list[str]:
    """Every piece of writing in VALUE, however notes were given."""

    if isinstance(value, dict):
        return [w for v in value.values() for w in _all_words(v)]
    if isinstance(value, (list, tuple)):
        return [w for v in value for w in _all_words(v)]
    return [str(value)] if value else []


def _there_already(args: dict) -> str:
    """What to say when the very words to write are on the board."""

    text = _plainly(str(args.get("text") or ""))
    if len(text) < 12 or args.get("inside") or args.get("x") not in (None, ""):
        return ""
    for line in _written(_load()["items"]):
        if _plainly(_words(line)) == text:
            return (
                f"That is on the board already, as {line[0]['id']} "
                f"{_where(line)}: "
                "not written twice."
            )
    return ""


_CHANGES = (
    "notes",
    "write",
    "draw",
    "diagram",
    "graph",
    "sketch",
    "change",
    "edit",
    "move",
    "replace",
    "tidy",
    "undo",
    "erase",
    "clear",
    "bring",
)


def _paper_note() -> str:
    """For Flash, after a change: the printed copy the user has, and what
    is out of date on it."""

    from . import boardprint

    up = boardprint.updates()
    if up is None or not (up["print"] or up["gone"]):
        return ""
    return (
        f"\nThe user has this board on paper, printed "
        f"{boardprint.when(up['at'])}, and "
        f"it is out of date now: {up['say']} Once you are done changing the "
        f"board, print "
        "the pages that changed (action print, pages 'changed') and tell "
        "them what to "
        "change on paper."
    )


def tool(**args: Any) -> str:
    """What the whiteboard tool does with ARGS, in words for the model.
    print is left to tools.py, which asks the user first."""

    said = _tool(args)
    action = str(args.get("action") or "read").strip().lower()
    if action in _CHANGES + ("read",) and not said.startswith("Error"):
        said += _paper_note()
    return said


def _tool(args: dict) -> str:

    action = str(args.get("action") or "read").strip().lower()
    by = str(args.get("by") or "flash")
    from . import boardart
    try:
        if action == "open":
            on = args.get("on")
            return open_board(None if on is None else bool(on),
                              title=str(args.get("title") or ""))
        if action == "close":
            return close_board()
        if action == "notes":
            pts = args.get("points")
            if pts and all(isinstance(p, (list, tuple)) for p in pts):
                pts = None
            if not args.get("as_is"):
                _check_words(
                    _all_words([args.get("title"), pts, args.get("sections")])
                )
            return notes(
                str(args.get("title") or ""),
                args.get("sections"),
                pts,
                replace=args.get("replace"),
            )
        if action == "write":
            if not args.get("as_is"):
                _check_words([str(args.get("text") or "")])
                again = _there_already(args)
                if again:
                    return again
            return write(str(args.get("text") or ""),
                         str(args.get("color") or "ink"), x=args.get("x"),
                         y=args.get("y"), inside=args.get("inside"),
                         size=args.get("size"), by=by)
        if action == "draw":
            return draw(str(args.get("shape") or ""), args.get("points"),
                        args.get("x"), args.get("y"), args.get("w"),
                        args.get("h"), args.get("r"),
                        str(args.get("color") or "ink"),
                        str(args.get("label") or ""),
                        by=by, around=args.get("around"),
                        between=args.get("between") or (
                            [args["from"], args["to"]]
                            if args.get("from") and args.get("to") else None),
                        padding=args.get("padding"))
        if action == "diagram":
            return boardart.diagram(str(args.get("kind") or "flowchart"),
                                    args.get("nodes"), args.get("edges"),
                                    str(args.get("title") or ""),
                                    str(args.get("direction") or ""),
                                    args.get("near"), by)
        if action == "graph":
            return boardart.graph(str(args.get("kind") or "line"),
                                  args.get("labels"), args.get("series"),
                                  args.get("values"), args.get("fn"),
                                  args.get("x_min"), args.get("x_max"),
                                  str(args.get("title") or ""),
                                  str(args.get("x_label") or ""),
                                  str(args.get("y_label") or ""),
                                  args.get("near"), by)
        if action == "sketch":
            return boardart.sketch(
                str(args.get("figure") or args.get("kind") or ""),
                args.get("strokes"),
                args.get("w"),
                str(args.get("label") or ""),
                str(args.get("color") or "ink"),
                args.get("near"),
                by,
                parts=args.get("parts"),
                x=args.get("x"),
                y=args.get("y"),
            )
        if action in ("change", "edit", "move", "replace"):
            what = args.get("id") or args.get("around")
            if not what:
                raise BoardError("Say what to change with id (i4, g1, g1.2, "
                                 "'title' or words on the board).")
            return boardart.change(
                what,
                args.get("text"),
                args.get("color"),
                args.get("width"),
                args.get("dx"),
                args.get("dy"),
                args.get("x"),
                args.get("y"),
                args.get("scale"),
                args.get("near"),
                by,
                inside=args.get("inside"),
                points=args.get("points"),
            )
        if action == "tidy":
            return boardart.tidy(args.get("id") or "all", by)
        if action == "undo":
            return undo(by)
        if action == "camera":
            return camera(args.get("x"), args.get("y"), args.get("zoom"),
                          str(args.get("to") or ""))
        if action == "erase":
            what = args.get("id") or args.get("around")
            return erase(what or "", last=not what)
        if action == "clear":
            return clear()
        if action == "paper":
            on = args.get("on")
            return paper(True if on is None else bool(on))
        if action == "pdf":
            return f"Saved the board as a PDF: {save_pdf()}"
        if action == "png":
            return f"Saved the board as a picture: {save_png()}"
        if action == "read":
            return read()
        raise BoardError(f"No whiteboard action {action!r}.")
    except BoardError as exc:
        return f"Error: {exc}"
