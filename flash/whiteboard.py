"""The whiteboard: an endless sheet that Flash and the user both write on.

Flash writes in its own handwriting (handwriting.py), turns messy ideas into
clean notes (a title, headings and short points), draws lines, arrows, boxes
and circles, and moves the view (the camera) to what it is working on. The
user draws on it with a finger or a mouse. In paper mode the board is a stack
of letter-size sheets, so what is written can be printed or saved as a PDF.

One board, kept in FLASH_DIR/whiteboard.json. Each change bumps "rev" and
tells every listener (the web page, the phone), which ask for what is new
and draw each new item's strokes at pen speed.
"""

from __future__ import annotations

import contextlib
import json
import threading
import time
import zlib
from pathlib import Path
from typing import Any, Callable, Optional

from . import handwriting, paths

# A letter-size sheet, in points, and the margins written inside.
PAGE_W, PAGE_H = 612.0, 792.0
MARGIN_X, MARGIN_TOP, MARGIN_BOTTOM = 54.0, 72.0, 64.0
PAGE_GAP = 40.0
# How wide notes run on the endless board.
BOARD_W = 760.0

# Sizes (cap height, points) and the gaps below each kind of line.
SIZES = {"title": 30.0, "heading": 19.0, "text": 13.5, "point": 13.5}
COLORS = ("ink", "clay", "gray", "blue", "green", "red")

_lock = threading.RLock()
_listeners: list[Callable[[dict], None]] = []
_board: Optional[dict] = None


class BoardError(ValueError):
    """Something asked of the board that it cannot do."""


def _file() -> Path:
    return paths.FLASH_DIR / "whiteboard.json"


def _empty() -> dict:
    return {"rev": 0, "open": False, "paper": False, "title": "",
            "camera": {"x": 380.0, "y": 300.0, "zoom": 1.0},
            "cursor": {"x": 0.0, "y": 0.0}, "next": 1, "items": [],
            "opened_by": ""}


def _load() -> dict:
    global _board
    if _board is None:
        try:
            _board = json.loads(_file().read_text(encoding="utf-8"))
            if not isinstance(_board, dict) or "items" not in _board:
                raise ValueError
        except (OSError, ValueError):
            _board = _empty()
        _board.setdefault("cursor", {"x": 0.0, "y": 0.0})
    return _board


def _save() -> None:
    board = _load()
    board["rev"] = int(board.get("rev", 0)) + 1
    target = _file()
    with contextlib.suppress(OSError):
        target.parent.mkdir(parents=True, exist_ok=True)
        part = target.with_suffix(".part")
        part.write_text(json.dumps(board, separators=(",", ":")),
                        encoding="utf-8")
        part.replace(target)
    news = {"type": "whiteboard", "rev": board["rev"],
            "open": bool(board.get("open")),
            "opened_by": board.get("opened_by", "")}
    for fn in list(_listeners):
        with contextlib.suppress(Exception):
            fn(news)


def on_change(fn: Callable[[dict], None]) -> None:
    """FN(news) each time the board changes: {"type": "whiteboard", "rev",
    "open", "opened_by"}."""

    if fn not in _listeners:
        _listeners.append(fn)


# --- What clients read --------------------------------------------------------


def state(since: int = 0) -> dict:
    """The board for a client: everything, or with SINCE only the items
    added after that rev (plus every item's id, so erased ones go)."""

    with _lock:
        board = _load()
        items = board["items"]
        newer = [i for i in items if int(i.get("rev", 0)) > since] \
            if since else items
        return {"rev": board["rev"], "open": board["open"],
                "paper": board["paper"], "title": board.get("title", ""),
                "camera": dict(board["camera"]),
                "page": {"w": PAGE_W, "h": PAGE_H, "gap": PAGE_GAP},
                "pages": pages(), "items": newer,
                "ids": [i["id"] for i in items], "since": since,
                "notes": notes_list(), "opened_by": board.get("opened_by", "")}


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
    """The board as words, for Flash to see what is on it."""

    board = _load()
    if not board["items"]:
        return "The board is empty."
    lines = []
    shown = notes_list()
    for item in board["items"]:
        if item.get("cont"):
            continue
        text = item.get("text", "")
        if text and shown and shown[0]["text"].startswith(text.rstrip("-")):
            text = shown.pop(0)["text"]
        kind = item.get("kind", "")
        if kind == "title":
            lines.append(f"# {text}")
        elif kind == "heading":
            lines.append(f"## {text}")
        elif kind == "point":
            lines.append(f"- {text}")
        elif text:
            lines.append(text)
        elif item.get("by") == "you":
            lines.append(f"[the user drew something, item {item['id']}]")
        else:
            lines.append(f"[{kind} {item['id']}]")
    where = "paper" if board["paper"] else "the board"
    return f"On {where} ({len(board['items'])} items):\n" + "\n".join(lines)


def pages() -> int:
    """How many sheets paper mode has (1 at least)."""

    board = _load()
    bottom = 0.0
    for item in board["items"]:
        for stroke in item.get("strokes", []):
            for _, y in stroke:
                bottom = max(bottom, y)
    return max(1, int(bottom // (PAGE_H + PAGE_GAP)) + 1)


# --- Changing it ---------------------------------------------------------------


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
    for n, part in enumerate(handwriting.wrap(text, size, room - (18 if bullet else 0))):
        y = _line_y(size)
        x = left + (18 if bullet else 0)
        strokes, end = handwriting.write(part, x, y, size, _seed(part))
        if bullet and n == 0:
            dot_y = y - size * 0.45
            strokes = [_circle(left + 6, dot_y, 1.7, _seed(part) + 1)] + strokes
        pen = 2.2 if kind == "title" else 1.8 if kind == "heading" else 1.4
        item = _add(kind, strokes, text=part, color=color, pen=pen)
        if n:
            item["cont"] = True
        made.append(item)
        if kind == "title":
            under = handwriting.line([[x - 2, y + 7], [min(end + 6, left + room), y + 9]],
                                     _seed(part) + 7, 0.8)
            made.append(_add("underline", [under], color="clay", pen=1.6))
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


def _set_paper(on: bool) -> None:
    board = _load()
    board["paper"] = on
    if not board["items"]:
        board["cursor"] = {"x": 0.0, "y": MARGIN_TOP - 20 if on else 0.0}
    elif on:
        bottom = max((y for i in board["items"] for s in i["strokes"]
                      for _, y in s), default=0.0)
        board["cursor"] = {"x": 0.0, "y": _top_of_page(bottom + 30) - 20}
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


def write(text: str, color: str = "ink", kind: str = "text") -> str:
    """Write TEXT on the next lines, wrapped, in Flash's hand."""

    text = str(text or "").strip()
    if not text:
        raise BoardError("Nothing to write.")
    with _lock:
        board = _load()
        board["open"] = True
        if board["items"]:
            _gap(6)
        made = []
        for para in text.split("\n"):
            if para.strip():
                made += _write_lines(para.strip(), kind if kind in SIZES else "text",
                                     color)
        _follow(0, board["cursor"]["y"])
        _save()
        return f"Wrote {len(made)} line{'s' if len(made) != 1 else ''}."


def notes(title: str = "", sections: Any = None, points: Any = None) -> str:
    """Clean notes: a title, then sections of a heading and short points,
    laid out with room between them."""

    groups: list[tuple[str, list[str]]] = []
    for sec in sections or []:
        if isinstance(sec, dict):
            heading = str(sec.get("heading") or "").strip()
            items = sec.get("points") or sec.get("items") or []
        else:
            heading, items = str(sec).strip(), []
        if isinstance(items, str):
            items = [items]
        groups.append((heading, [str(p).strip() for p in items if str(p).strip()]))
    if points:
        loose = [points] if isinstance(points, str) else list(points)
        groups.insert(0, ("", [str(p).strip() for p in loose if str(p).strip()]))
    if not title and not groups:
        raise BoardError("Give a title, sections or points.")
    with _lock:
        board = _load()
        board["open"] = True
        if board["items"]:
            _gap(26)
        lines = 0
        if title:
            board["title"] = board.get("title") or handwriting.plain(title)[:80]
            lines += len(_write_lines(str(title).strip(), "title", "ink"))
            _gap(16)
        for heading, items in groups:
            if heading:
                lines += len(_write_lines(heading, "heading", "clay"))
                _gap(4)
            for point in items:
                lines += len(_write_lines(point, "point", "ink", indent=6,
                                          bullet=True))
                _gap(3)
            _gap(14)
        _follow(0, board["cursor"]["y"])
        _save()
        return (f"Wrote the notes: {len(groups)} part"
                f"{'s' if len(groups) != 1 else ''}, {lines} lines.")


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
         label: str = "", by: str = "flash") -> str:
    """A hand-drawn shape: line, arrow, box, circle, path or underline."""

    shape = str(shape or "").strip().lower()
    num = lambda v, d: float(v) if v not in (None, "") else d  # noqa: E731
    with _lock:
        board = _load()
        board["open"] = True
        left, room = _room()
        cx, cy = left, board["cursor"]["y"] + 24
        seed = _seed(shape + str(points))
        strokes: list = []
        if shape in ("line", "arrow", "path", "underline"):
            given = [[float(p[0]), float(p[1])] for p in (points or [])
                     if isinstance(p, (list, tuple)) and len(p) >= 2]
            if shape == "underline" and len(given) < 2:
                last = next((i for i in reversed(board["items"]) if i.get("text")), None)
                if last is None:
                    raise BoardError("Nothing written to underline.")
                xs = [p[0] for s in last["strokes"] for p in s]
                ys = [p[1] for s in last["strokes"] for p in s]
                given = [[min(xs), max(ys) + 4], [max(xs), max(ys) + 5]]
            if len(given) < 2:
                raise BoardError(f"A {shape} needs at least two points.")
            strokes.append(handwriting.line(given, seed))
            if shape == "arrow":
                import math
                (x0, y0), (x1, y1) = given[-2], given[-1]
                ang = math.atan2(y1 - y0, x1 - x0)
                for side in (-1, 1):
                    a = ang + math.pi + side * 0.45
                    strokes.append(handwriting.line(
                        [[x1, y1], [x1 + 12 * math.cos(a), y1 + 12 * math.sin(a)]],
                        seed + side, 0.5))
        elif shape in ("box", "rect", "rectangle"):
            bx, by_, bw, bh = num(x, cx), num(y, cy), num(w, 200.0), num(h, 90.0)
            strokes.append(handwriting.line(_box(bx, by_, bw, bh), seed))
        elif shape == "circle":
            rr = num(r, 50.0)
            strokes.append(_circle(num(x, cx + rr), num(y, cy + rr), rr, seed))
        else:
            raise BoardError(f"No shape {shape!r}: line, arrow, box, circle, "
                             "path or underline.")
        _add(shape, strokes, by=by, color=color, pen=1.6)
        if label:
            xs = [p[0] for s in strokes for p in s]
            ys = [p[1] for s in strokes for p in s]
            size = SIZES["text"]
            text_strokes, _ = handwriting.write(
                label, min(xs) + 10, (min(ys) + max(ys)) / 2 + size / 2,
                size, _seed(label))
            _add("label", text_strokes, by=by, text=handwriting.plain(label),
                 color=color, pen=1.4)
        bottom = max(p[1] for s in strokes for p in s)
        if bottom > board["cursor"]["y"]:
            board["cursor"] = {"x": 0.0, "y": bottom + 10}
        _save()
        return f"Drew the {shape}" + (f" with {label!r} in it." if label else ".")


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
            cam = {"x": (min(xs) + max(xs)) / 2, "y": (min(ys) + max(ys)) / 2,
                   "zoom": max(0.2, min(2.0, 700 / max(1.0, max(xs) - min(xs),
                                                       (max(ys) - min(ys)) * 0.6)))}
        elif to == "top":
            left, room = _room()
            cam.update({"x": left + room / 2, "y": 300.0})
        elif to.startswith("i") and any(i["id"] == to for i in items):
            item = next(i for i in items if i["id"] == to)
            xs = [p[0] for s in item["strokes"] for p in s]
            ys = [p[1] for s in item["strokes"] for p in s]
            cam.update({"x": (min(xs) + max(xs)) / 2, "y": (min(ys) + max(ys)) / 2})
        if x not in (None, ""):
            cam["x"] = float(x)
        if y not in (None, ""):
            cam["y"] = float(y)
        if zoom not in (None, ""):
            cam["zoom"] = max(0.1, min(4.0, float(zoom)))
        board["camera"] = {k: round(float(v), 2) for k, v in cam.items()}
        _save()
        c = board["camera"]
        return f"The view is at {c['x']:.0f}, {c['y']:.0f}, zoom {c['zoom']:.2f}."


def erase(item_id: str = "", last: bool = False) -> str:
    with _lock:
        board = _load()
        items = board["items"]
        if last:
            if not items:
                raise BoardError("The board is empty.")
            gone = items.pop()
        else:
            found = [i for i in items if i["id"] == str(item_id)]
            if not found:
                raise BoardError(f"No item {item_id!r} on the board.")
            gone = found[0]
            items.remove(gone)
        _save()
        return f"Erased {gone.get('text') or gone['kind']}."


def clear(by: str = "flash") -> str:
    with _lock:
        board = _load()
        keep = {k: board[k] for k in ("rev", "open", "paper")}
        board.clear()
        board.update(_empty())
        board.update(keep)
        board["opened_by"] = by
        if board["paper"]:
            _set_paper(True)
        _save()
        return "Cleared the board."


# --- PDF ------------------------------------------------------------------------


_INK = {"ink": (0.12, 0.11, 0.10), "clay": (0.64, 0.31, 0.18),
        "gray": (0.42, 0.40, 0.36), "blue": (0.18, 0.33, 0.62),
        "green": (0.22, 0.47, 0.30), "red": (0.72, 0.20, 0.18)}


def pdf() -> bytes:
    """The board as a PDF: each sheet a page in paper mode, or the whole
    board fitted onto letter-size pages otherwise. Strokes stay vectors."""

    with _lock:
        board = _load()
        items = [i for i in board["items"] if i.get("strokes")]
        page_streams: list[str] = []
        if board["paper"]:
            step = PAGE_H + PAGE_GAP
            for page in range(pages()):
                top = page * step
                ops = []
                for item in items:
                    for stroke in item["strokes"]:
                        if not any(top <= p[1] <= top + PAGE_H for p in stroke):
                            continue
                        ops.append(_path(item, stroke, 0.0, top, 1.0))
                page_streams.append("\n".join(ops))
        else:
            if not items:
                page_streams.append("")
            else:
                xs = [p[0] for i in items for s in i["strokes"] for p in s]
                ys = [p[1] for i in items for s in i["strokes"] for p in s]
                left, top = min(xs) - 10, min(ys) - 10
                w, h = max(xs) - left + 10, max(ys) - top + 10
                scale = min(1.0, (PAGE_W - 2 * MARGIN_X) / w)
                room = (PAGE_H - 2 * 54) / scale
                y = top
                while y < top + h:
                    ops = []
                    for item in items:
                        for stroke in item["strokes"]:
                            if not any(y <= p[1] <= y + room for p in stroke):
                                continue
                            ops.append(_path(item, stroke, left - MARGIN_X / scale,
                                             y - 54 / scale, scale))
                    page_streams.append("\n".join(ops))
                    y += room
        return _pdf_document(page_streams, board.get("title") or "Notes")


def _path(item: dict, stroke: list, dx: float, dy: float, scale: float) -> str:
    r, g, b = _INK.get(item.get("color", "ink"), _INK["ink"])
    pts = [((p[0] - dx) * scale, PAGE_H - (p[1] - dy) * scale) for p in stroke]
    move = f"{pts[0][0]:.1f} {pts[0][1]:.1f} m"
    lines = " ".join(f"{x:.1f} {y:.1f} l" for x, y in pts[1:])
    return (f"{r:.2f} {g:.2f} {b:.2f} RG {float(item.get('w', 1.5)) * scale:.2f} w "
            f"{move} {lines} S")


def _pdf_document(streams: list[str], title: str) -> bytes:
    objects: list[bytes] = []

    def obj(body: bytes) -> int:
        objects.append(body)
        return len(objects)

    catalog = obj(b"")
    pages_ref = obj(b"")
    kids = []
    for stream in streams:
        data = zlib.compress(("1 J 1 j\n" + stream).encode("latin-1"))
        content = obj(b"<< /Length %d /Filter /FlateDecode >>\nstream\n" % len(data)
                      + data + b"\nendstream")
        kids.append(obj(b"<< /Type /Page /Parent %d 0 R /MediaBox [0 0 %d %d] "
                        b"/Contents %d 0 R /Resources << >> >>"
                        % (pages_ref, PAGE_W, PAGE_H, content)))
    objects[catalog - 1] = b"<< /Type /Catalog /Pages %d 0 R >>" % pages_ref
    objects[pages_ref - 1] = (b"<< /Type /Pages /Kids [" + b" ".join(
        b"%d 0 R" % k for k in kids) + b"] /Count %d >>" % len(kids))
    safe = handwriting.plain(title).replace("\\", "").replace("(", "").replace(")", "")
    info = obj(b"<< /Title (" + safe.encode("latin-1") + b") /Producer (Flash) >>")
    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for n, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % n + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    for off in offsets:
        out += b"%010d 00000 n \n" % off
    out += (b"trailer\n<< /Size %d /Root %d 0 R /Info %d 0 R >>\nstartxref\n%d\n%%%%EOF\n"
            % (len(objects) + 1, catalog, info, xref))
    return bytes(out)


def save_pdf() -> Path:
    """The board's PDF written under ~/Documents/Flash (or home), where a
    person finds it and printing may read it."""

    home = Path.home()
    folder = home / "Documents" / "Flash"
    if not (home / "Documents").is_dir():
        folder = home / "Flash"
    folder.mkdir(parents=True, exist_ok=True)
    name = handwriting.plain(_load().get("title") or "Notes").strip() or "Notes"
    name = "".join(ch for ch in name if ch.isalnum() or ch in " -_")[:60].strip() or "Notes"
    target = folder / f"{name}.pdf"
    target.write_bytes(pdf())
    return target


# --- The tool -------------------------------------------------------------------


SCHEMA = {
    "type": "function",
    "function": {
        "name": "whiteboard",
        "description": (
            "A whiteboard you and the user share, shown on their phone and "
            "computer (in voice mode too) and listed on CarPlay. You write "
            "on it in handwriting, draw, and move the view like a camera "
            "over an endless sheet; the user draws on it too. Use it when "
            "they say 'write this down', 'take notes', 'sketch it', 'put it "
            "on the board' or 'print it'. For notes, turn what they said, "
            "however messy, into clean notes: a short title, a few headings, "
            "and short points under each (action 'notes'), not their words "
            "as said. Paper mode is a letter-size sheet for printing or a "
            "PDF. Board coordinates are points, x right, y down; notes run "
            "760 wide on the board, 504 on paper. Read it to see what is "
            "there, including what the user drew."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "action": {"type": "string",
                           "enum": ["open", "close", "notes", "write", "draw",
                                    "camera", "erase", "clear", "paper",
                                    "read", "pdf", "print"]},
                "title": {"type": "string",
                          "description": "notes: the title; open: the board's name."},
                "sections": {
                    "type": "array",
                    "description": "notes: each part's heading and points.",
                    "items": {"type": "object", "properties": {
                        "heading": {"type": "string"},
                        "points": {"type": "array", "items": {"type": "string"}}}},
                },
                "points": {"type": "array",
                           "description": "notes: points with no heading; "
                                          "draw: [[x, y], ...] for a line, "
                                          "arrow, path or underline.",
                           "items": {}},
                "text": {"type": "string", "description": "write: the words."},
                "shape": {"type": "string",
                          "enum": ["line", "arrow", "box", "circle", "path",
                                   "underline"]},
                "x": {"type": "number"}, "y": {"type": "number"},
                "w": {"type": "number"}, "h": {"type": "number"},
                "r": {"type": "number", "description": "circle: radius."},
                "label": {"type": "string",
                          "description": "draw: words written inside it."},
                "color": {"type": "string", "enum": list(COLORS)},
                "zoom": {"type": "number",
                         "description": "camera: 1 is actual size."},
                "to": {"type": "string",
                       "description": "camera: 'fit', 'top' or an item id."},
                "id": {"type": "string", "description": "erase: which item."},
                "on": {"type": "boolean",
                       "description": "paper: on for a sheet, off for the board; "
                                      "open: start on paper."},
                "printer": {"type": "string",
                            "description": "print: which printer; the "
                                           "default if left out."},
            },
            "required": ["action"],
        },
    },
}


def tool(**args: Any) -> str:
    """What the whiteboard tool does with ARGS, in words for the model.
    print is left to tools.py, which asks the user first."""

    action = str(args.get("action") or "read").strip().lower()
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
            return notes(str(args.get("title") or ""), args.get("sections"), pts)
        if action == "write":
            return write(str(args.get("text") or ""),
                         str(args.get("color") or "ink"))
        if action == "draw":
            return draw(str(args.get("shape") or ""), args.get("points"),
                        args.get("x"), args.get("y"), args.get("w"),
                        args.get("h"), args.get("r"),
                        str(args.get("color") or "ink"),
                        str(args.get("label") or ""))
        if action == "camera":
            return camera(args.get("x"), args.get("y"), args.get("zoom"),
                          str(args.get("to") or ""))
        if action == "erase":
            return erase(str(args.get("id") or ""), last=not args.get("id"))
        if action == "clear":
            return clear()
        if action == "paper":
            on = args.get("on")
            return paper(True if on is None else bool(on))
        if action == "pdf":
            return f"Saved the board as a PDF: {save_pdf()}"
        if action == "read":
            return read()
        raise BoardError(f"No whiteboard action {action!r}.")
    except BoardError as exc:
        return f"Error: {exc}"
