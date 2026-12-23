"""A whiteboard on paper: its sheets, the copy that was printed, and what
has changed since.

Each time a board is printed, the board remembers how it was split into
sheets and what was on each one. When Flash (or the user) goes on with it
later, updates() says which sheets are out of date, which are new and which
still stand, and what to change on the ones already on paper; only those
sheets are printed again, split the same way, so they fit in with the rest.

A board printed before Flash remembered this has no such record. Its copy
is worked out instead: from the PDF Flash printed it from, when that file
is still there (read_copy), or from when the user printed it (printed_at),
as every mark on a board keeps when it was made.
"""

from __future__ import annotations

import copy
import json
import re
import secrets
import time
import zlib
from pathlib import Path
from typing import Any, Optional

from . import handwriting
from . import whiteboard as wb

SIDE, EDGE = wb.MARGIN_X, 54.0   # an endless board's margins on paper
STEP = wb.PAGE_H + wb.PAGE_GAP   # from one paper sheet's top to the next
SLACK = 30.0                     # how far a mark may run into a margin
SHOWN = 12                       # changes spelled out for one sheet
SITTING = 240.0                  # a pause this long (seconds) ends a sitting
# In a PDF from Flash that is a file to keep: not taken for a printed copy.
KEPT_MARK = b"/Creator (Flash whiteboard)"


# --- Sheets ------------------------------------------------------------------


def _drawn(board: dict) -> list[dict]:
    return [i for i in board["items"] if any(i.get("strokes") or [])]


def layout_of(board: dict, breaks: bool = True) -> dict:
    """How BOARD goes onto sheets now: paper mode's own sheets, or an
    endless board fitted to a sheet's width and cut into rows, between
    lines of writing rather than through them (BREAKS)."""

    if board.get("paper"):
        return {"paper": True, "left": 0.0, "scale": 1.0, "rows": {},
                "cells": [[0, n] for n in range(wb.pages())]}
    items = _drawn(board)
    if not items:
        return {"paper": False, "left": 0.0, "scale": 1.0,
                "rows": {"0": [0.0, wb.PAGE_H - 2 * EDGE]}, "cells": [[0, 0]]}
    x0, y0, x1, y1 = wb.bounds(items)
    left, top = x0 - 10, y0 - 10
    scale = min(1.0, (wb.PAGE_W - 2 * SIDE) / (x1 - left + 10))
    tall = (wb.PAGE_H - 2 * EDGE) / scale
    boxes = [wb.bounds([i]) for i in items] if breaks else []
    rows: dict[str, list[float]] = {}
    n = 0
    while n == 0 or top < y1 + 10:
        end = top + tall
        if end < y1 and boxes:
            end = _between(boxes, top, end, tall)
        rows[str(n)] = [round(top, 2), round(end, 2)]
        top = end
        n += 1
    # The last sheet has room left to write on.
    last = rows[str(n - 1)]
    last[1] = round(last[0] + tall, 2)
    return {"paper": False, "left": round(left, 2), "scale": scale,
            "rows": rows, "cells": []}


def _between(boxes: list[tuple], top: float, end: float, tall: float) -> float:
    """A place to cut at or above END that no line of writing or small
    drawing runs across, or END when there is none in the lower half."""

    cut = end
    for _ in range(60):
        across = [
            b for b in boxes if b[1] < cut < b[3] and b[3] - b[1] < tall * 0.45
        ]
        if not across:
            return cut
        cut = min(b[1] for b in across) - 2
        if cut < top + tall * 0.5:
            return end
    return end


def _row(layout: dict, n: int) -> list[float]:
    """Sheet row N's top and bottom on the board, made when it is new."""

    if layout["paper"]:
        return [n * STEP, n * STEP + wb.PAGE_H]
    rows = layout["rows"]
    tall = (wb.PAGE_H - 2 * EDGE) / layout["scale"]
    while str(n) not in rows:
        known = sorted(int(k) for k in rows)
        if n > known[-1]:
            start = rows[str(known[-1])][1]
            rows[str(known[-1] + 1)] = [start, start + tall]
        else:
            end = rows[str(known[0])][0]
            rows[str(known[0] - 1)] = [end - tall, end]
    return rows[str(n)]


def _spans(layout: dict, box: tuple) -> list[list[int]]:
    """The cells [column, row] a mark with BOX is drawn on: the one its
    middle is in, and any other it runs well into."""

    x0, y0, x1, y1 = box
    slack = 0.0 if layout["paper"] else SLACK / layout["scale"]
    middle = (y0 + y1) / 2
    if layout["paper"]:
        found = [
            n
            for n in range(
                max(0, int(y0 // STEP)), max(0, int(y1 // STEP)) + 1
            )
            if min(y1, n * STEP + wb.PAGE_H) >= max(y0, n * STEP)
        ]
        return [[0, n] for n in found]
    known = sorted(int(k) for k in layout["rows"])
    first, last = known[0], known[-1]
    while middle >= _row(layout, last)[1]:
        last += 1
    while middle < _row(layout, first)[0]:
        first -= 1
    rows = []
    for n in range(first, last + 1):
        top, end = _row(layout, n)
        if top <= middle < end or min(y1, end) - max(y0, top) > slack:
            rows.append(n)
    wide = (wb.PAGE_W - 2 * SIDE) / layout["scale"]
    at = (x0 + x1) / 2 - layout["left"]
    cols = {int(at // wide)}
    for n in range(
        int((x0 - layout["left"]) // wide),
        int((x1 - layout["left"]) // wide) + 1,
    ):
        start = layout["left"] + n * wide
        if min(x1, start + wide) - max(x0, start) > slack:
            cols.add(n)
    return [[c, r] for r in rows for c in sorted(cols)]


def _spread(board: dict, layout: dict) -> list[list[dict]]:
    """The marks on each sheet of LAYOUT, in the order they are drawn.
    LAYOUT gains the sheets that are new since it was made, at its end."""

    where = [(i, _spans(layout, wb.bounds([i]))) for i in _drawn(board)]
    if layout["paper"]:
        need = (
            [[0, n] for n in range(wb.pages())] if board.get("paper") else []
        )
        need += [c for _, cells in where for c in cells]
    else:
        need = [c for _, cells in where for c in cells]
    known = {tuple(c) for c in layout["cells"]}
    for cell in sorted(
        {tuple(c) for c in need} - known, key=lambda c: (c[1], c[0])
    ):
        layout["cells"].append(list(cell))
    if not layout["cells"]:
        layout["cells"].append([0, 0])
    sheets: list[list[dict]] = [[] for _ in layout["cells"]]
    at = {tuple(c): n for n, c in enumerate(layout["cells"])}
    for item, cells in where:
        for c in cells:
            sheets[at[tuple(c)]].append(item)
    return sheets


def _ink(item: dict) -> tuple[float, float, float]:
    r, g, b = wb.INK.get(item.get("color", "ink"), wb.INK["ink"])
    if item.get("a") is not None:
        # See-through ink on white paper: the colour mixed with the paper.
        a = float(item["a"])
        r, g, b = (1 - a + a * r, 1 - a + a * g, 1 - a + a * b)
    return r, g, b


def _place(layout: dict, cell: list) -> tuple[float, float, float]:
    """What to take off a board point, and the scale after, to put it on
    the sheet CELL (y down from the sheet's top)."""

    s = layout["scale"]
    top = _row(layout, cell[1])[0]
    if layout["paper"]:
        return 0.0, top, 1.0
    wide = (wb.PAGE_W - 2 * SIDE) / s
    return layout["left"] + cell[0] * wide - SIDE / s, top - EDGE / s, s


def _marks(layout: dict, cell: list, items: list[dict]) -> list[dict]:
    """ITEMS as lines on the sheet CELL: each {"rgb", "w", "points",
    "cut"} in points from its top left. A mark that runs over several
    sheets is cut at this one's edge."""

    dx, dy, s = _place(layout, cell)
    out = []
    for item in items:
        cut = (
            not layout["paper"] and len(_spans(layout, wb.bounds([item]))) > 1
        )
        for stroke in item["strokes"]:
            if stroke:
                out.append(
                    {
                        "rgb": _ink(item),
                        "w": float(item.get("w", 1.5)) * s,
                        "points": [
                            ((p[0] - dx) * s, (p[1] - dy) * s) for p in stroke
                        ],
                        "cut": cut,
                    }
                )
    return out


def _foot(text: str) -> list[dict]:
    """TEXT small in the sheet's bottom margin, at the right."""

    size = 7.5
    x = wb.PAGE_W - SIDE - handwriting.width(text, size)
    strokes, _ = handwriting.write(text, x, wb.PAGE_H - 26, size,
                                   zlib.crc32(text.encode("utf-8")))
    return [{"rgb": wb.INK["gray"], "w": 0.8, "points": s, "cut": False}
            for s in strokes]


def _pdf_page(marks: list[dict]) -> str:
    ops = []
    for m in marks:
        pts = [(x, wb.PAGE_H - y) for x, y in m["points"]]
        path = (f"{pts[0][0]:.1f} {pts[0][1]:.1f} m "
                + " ".join(f"{x:.1f} {y:.1f} l" for x, y in pts[1:]))
        r, g, b = m["rgb"]
        op = f"{r:.2f} {g:.2f} {b:.2f} RG {m['w']:.2f} w {path} S"
        if m["cut"]:
            op = (f"q 0 {EDGE - 8:.0f} {wb.PAGE_W:.0f} "
                  f"{wb.PAGE_H - 2 * EDGE + 16:.0f} re W n {op} Q")
        ops.append(op)
    return "\n".join(ops)


def _svg_page(marks: list[dict]) -> str:
    """One sheet as a drawing a web page can print."""

    out = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 '
        f'{wb.PAGE_W:.0f} '
        f'{wb.PAGE_H:.0f}" fill="none" stroke-linecap="round" '
        f'stroke-linejoin="round">'
        f'<clipPath id="sheet"><rect x="0" y="{EDGE - 8:.0f}" '
        f'width="{wb.PAGE_W:.0f}" '
        f'height="{wb.PAGE_H - 2 * EDGE + 16:.0f}"/></clipPath>'
    ]
    for m in marks:
        r, g, b = (round(v * 255) for v in m["rgb"])
        points = " ".join(f"{x:.1f},{y:.1f}" for x, y in m["points"])
        cut = ' clip-path="url(#sheet)"' if m["cut"] else ""
        out.append(f'<polyline points="{points}" stroke="rgb({r},{g},{b})" '
                   f'stroke-width="{m["w"]:.2f}"{cut}/>')
    return "".join(out) + "</svg>"


def whole_pdf() -> bytes:
    """The whole board as a PDF to keep, every sheet, with no page notes."""

    with wb._lock:
        board = wb._load()
        layout = layout_of(board)
        sheets = _spread(board, layout)
        pages = [_pdf_page(_marks(layout, cell, items))
                 for cell, items in zip(layout["cells"], sheets)]
        return wb.pdf_document(pages, board.get("title") or "Notes", keep=True)


def one_page_pdf() -> bytes:
    """The whole board on one page of its own size, for making a picture."""

    with wb._lock:
        board = wb._load()
        items = _drawn(board)
        if not items:
            raise wb.BoardError("The board is empty.")
        x0, y0, x1, y1 = wb.bounds(items)
        w, h = x1 - x0 + 80, y1 - y0 + 80
        ops = []
        for item in items:
            r, g, b = _ink(item)
            for stroke in item["strokes"]:
                if stroke:
                    pts = [
                        (p[0] - x0 + 40, h - (p[1] - y0 + 40)) for p in stroke
                    ]
                    ops.append(
                        f"{r:.2f} {g:.2f} {b:.2f} RG "
                        f"{float(item.get('w', 1.5)):.2f} w "
                        f"{pts[0][0]:.1f} {pts[0][1]:.1f} m "
                        + " ".join(f"{x:.1f} {y:.1f} l" for x, y in pts[1:])
                        + " S"
                    )
        return wb.pdf_document(["\n".join(ops)], board.get("title") or "Notes",
                               size=(w, h), keep=True)


# --- What is on a sheet, piece by piece --------------------------------------


def _hash(items: list[dict]) -> int:
    return zlib.crc32(
        json.dumps(
            [
                [i["strokes"], i.get("color"), i.get("w"), i.get("a")]
                for i in items
            ],
            separators=(",", ":"),
        ).encode("utf-8")
    )


def _pieces(items: list[dict]) -> list[dict]:
    """ITEMS (one sheet's) as the pieces a person sees: a line of writing
    with the lines it wrapped onto, a box with its words, a drawing.
    Each {"id", "k" kind, "t" words, "b" box, "h" hash, "c" color, and for
    a drawing "g" its group and "art" what it is}."""

    here = {i["id"]: i for i in items}
    held: dict[str, list[dict]] = {}
    lines: list[list[dict]] = []
    for item in items:
        owner = item.get("in") or item.get("under")
        if owner in here:
            held.setdefault(owner, []).append(item)
        elif item.get("cont") and lines and lines[-1][-1].get("text") \
                and lines[-1][0].get("group") == item.get("group"):
            lines[-1].append(item)
        else:
            lines.append([item])
    out = []
    for line in lines:
        first = line[0]
        words = _joined([i.get("text") or "" for i in line])
        whole = line + [h for i in line for h in held.get(i["id"], [])]
        if not words and first.get("words"):
            words = str(first["words"])
        piece = {"id": first["id"], "k": first.get("kind", ""), "t": words,
                 "b": [round(v, 1) for v in wb.bounds(whole)],
                 "h": _hash(whole), "c": first.get("color", "ink"),
                 "all": [i["id"] for i in whole]}
        if first.get("art"):
            piece["g"], piece["art"] = first.get("group", ""), first["art"]
        if first.get("by") == "you":
            piece["you"] = 1
        if first.get("name"):
            piece["n"] = first["name"]
        out.append(piece)
    return out


def _joined(parts: list[str]) -> str:
    text = ""
    for part in parts:
        text = text[:-1] + part if text.endswith("-") and part else \
            f"{text} {part}".strip()
    return text


_ART = {"mind": "mind map", "boxes": "diagram"}


def _said(piece: dict, cut: int = 60) -> str:
    """How to name PIECE to a person: its words, or what it is."""

    if piece.get("t"):
        text = piece["t"]
        return (
            f"“{text if len(text) <= cut else text[: cut - 1].rstrip() + '…'}”"
        )
    if piece.get("n"):
        return f"the {piece['n']}"
    if piece.get("you"):
        return "your drawing"
    kind = {"pen": "drawing", "path": "line"}.get(
        piece.get("k", ""), piece.get("k") or "mark"
    )
    return f"the {kind}"


# --- The printed copy, and what changed since --------------------------------


def _record(board: dict) -> Optional[dict]:
    """The copy on paper that this board still belongs to, or None."""

    kept = board.get("print")
    if not isinstance(kept, dict) or not kept.get("pages"):
        return None
    if int(kept.get("gen") or 0) != int(board.get("gen") or 0):
        return None     # the user cleared the board since: another board now
    return kept


_seen: dict[tuple, Optional[dict]] = {}


def updates() -> Optional[dict]:
    """What a copy on paper needs now: None with no copy known, else
    {"at", "known", "pages": [{"n", "what": same, changed, new or gone,
    "changes": [words], "more", "starts", "place", "check"}], "count",
    "print": [sheet numbers to print again], "gone", "same", "say"}."""

    with wb._lock:
        board = wb._load()
        kept = _record(board)
        if kept is None:
            return None
        key = (str(wb._file()), id(board), board["rev"], kept["stamp"])
        if key not in _seen:
            if len(_seen) > 60:
                _seen.clear()
            _seen[key] = _compare(board, kept)
        return copy.deepcopy(_seen[key])


def _compare(board: dict, kept: dict) -> dict:
    layout = copy.deepcopy(kept["layout"])
    sheets = [_pieces(items) for items in _spread(board, layout)]
    old = {int(n): page["pieces"] for n, page in kept["pages"].items()}
    match = _matched(old, sheets)
    pages = []
    for n, now in enumerate(sheets):
        if n not in old:
            if now:
                pages.append(
                    {
                        "n": n + 1,
                        "what": "new",
                        "changes": [],
                        "more": 0,
                        "place": _goes(layout, n),
                    }
                )
            continue
        page = {"n": n + 1, "at": kept["pages"][str(n)]["at"], "place": ""}
        changes, check = _changes(n, old[n], now, match)
        page["what"] = ("gone" if old[n] and not now else
                        "changed" if changes else "same")
        if page["what"] == "gone":
            changes = []
        page["changes"], page["more"] = (
            changes[:SHOWN],
            max(0, len(changes) - SHOWN),
        )
        if check:
            page["check"] = check
        pages.append(page)
    for page in pages:
        shown = (
            sheets[page["n"] - 1]
            if page["what"] != "gone"
            else old[page["n"] - 1]
        )
        words = [
            p
            for p in sorted(shown, key=lambda p: (p["b"][1], p["b"][0]))
            if p.get("t")
        ]
        page["starts"] = _said(words[0], 40) if words else ""
    out = {
        "at": kept["at"],
        "known": kept.get("known", "print"),
        "pages": pages,
        "count": len(sheets),
        "print": [p["n"] for p in pages if p["what"] in ("changed", "new")],
        "gone": [p["n"] for p in pages if p["what"] == "gone"],
        "same": [p["n"] for p in pages if p["what"] == "same"],
    }
    out["say"] = _summary(out)
    return out


def _matched(old: dict[int, list[dict]], sheets: list[list[dict]]) -> dict:
    """Which piece now is which piece on paper: {"now": {(sheet, at):
    (sheet, piece on paper)}, "old": {(sheet, at): (sheet, piece now)}}.
    By id, then by the same words, then by the place it is in."""

    before = [(n, k, p) for n, ps in old.items() for k, p in enumerate(ps)]
    after = [
        (n, k, p) for n, ps in enumerate(sheets) for k, p in enumerate(ps)
    ]
    now: dict = {}
    was: dict = {}

    def pair(a: tuple, b: tuple) -> None:
        now[(b[0], b[1])] = (a[0], a[2])
        was[(a[0], a[1])] = (b[0], b[2])

    def sweep(fits: Any, same_sheet: bool) -> None:
        for a in before:
            if (a[0], a[1]) in was:
                continue
            for b in after:
                if (b[0], b[1]) not in now and (a[0] == b[0]) >= same_sheet \
                        and fits(a[2], b[2]):
                    pair(a, b)
                    break

    by_id = lambda a, b: a["id"] and a["id"] == b["id"]  # noqa: E731
    words = lambda a, b: bool(a["t"]) and a["t"] == b["t"] and a["k"] == b["k"]  # noqa: E731
    sweep(by_id, True)
    sweep(by_id, False)
    sweep(words, True)
    sweep(words, False)
    sweep(
        lambda a, b: not a["id"] and bool(b["t"]) and _over(a["b"], b["b"]),
        True,
    )
    return {"now": now, "old": was}


def _over(a: list, b: list) -> bool:
    """Whether two boxes share most of a line's height and some width."""

    tall = min(a[3], b[3]) - max(a[1], b[1])
    return (tall > 0.5 * min(a[3] - a[1], b[3] - b[1])
            and min(a[2], b[2]) > max(a[0], b[0]))


def _still(a: dict, b: dict) -> bool:
    """The same marks, wherever they sit; the same words, though written
    again, as no two times look quite alike."""

    if a["t"] and a["t"] == b["t"] and a["k"] == b["k"] and a["c"] == b["c"]:
        wide = max(1.0, a["b"][2] - a["b"][0])
        return abs((b["b"][2] - b["b"][0]) / wide - 1) < 0.15
    return (a["t"] == b["t"] and a["c"] == b["c"]
            and abs((a["b"][2] - a["b"][0]) - (b["b"][2] - b["b"][0])) < 2.5
            and abs((a["b"][3] - a["b"][1]) - (b["b"][3] - b["b"][1])) < 2.5)


def _nudged(a: dict, b: dict) -> bool:
    """An arrow or line drawn again because a box it joins grew a little."""

    return (not a["t"] and not b["t"] and a["k"] == b["k"] and a["c"] == b["c"]
            and a["k"] in ("arrow", "line", "path")
            and all(abs(p - q) < 14 for p, q in zip(a["b"], b["b"])))


def _reads(piece: dict) -> tuple[float, float]:
    return piece["b"][1], piece["b"][0]


def _changes(n: int, old: list[dict], now: list[dict], match: dict
             ) -> tuple[list[str], int]:
    """What to do to sheet N's printed copy, in words, in the order it
    reads; and how many lines may have changed with no way to tell."""

    said: list[tuple[float, str]] = []
    # Runs of whole lines to add or cross out, told as one.
    runs: list[dict] = []
    drawn: dict[str, list[tuple[dict, str]]] = {}
    shifted: list[tuple[dict, dict]] = []
    check = 0
    anchor = ""

    def note(piece: dict, words: str) -> None:
        if piece.get("art"):
            drawn.setdefault(piece["g"], []).append((piece, words))
        else:
            said.append((piece["b"][1], words))

    for k in sorted(range(len(now)), key=lambda k: _reads(now[k])):
        piece = now[k]
        where, was = match["now"].get((n, k), (None, None))
        spot = f"under {anchor}" if anchor else "at the top"
        if was is None and piece["t"] and not piece.get("art"):
            if runs and runs[-1]["spot"] == spot:
                runs[-1]["lines"].append(piece)
            else:
                runs.append({"do": "Add", "spot": spot, "lines": [piece]})
        elif was is None:
            note(piece, f"Add {_said(piece)} {spot}.")
        elif where != n:
            note(
                piece,
                f"Add {_said(piece)} {spot}: it was on page {where + 1}.",
            )
        elif was.get("q") == "maybe":
            check += 1
        elif was.get("q") == "changed":
            note(
                piece,
                f"One line now reads {_said(piece)}, {spot}: fix the old one."
                if piece["t"]
                else f"Draw {_said(piece)} again.",
            )
        elif was["h"] == piece["h"] or _nudged(was, piece):
            pass
        elif not was["id"] and not was["t"]:
            note(
                piece,
                f"The line {spot} now reads {_said(piece)}."
                if piece["t"]
                else f"Draw {_said(piece)} again.",
            )
        elif was["t"] != piece["t"]:
            note(piece, f"Change {_said(was)} to {_said(piece)}." if was["t"]
                 else f"Write {_said(piece)} on {_said(was)}.")
        elif _still(was, piece):
            shifted.append((was, piece))
        elif was["c"] != piece["c"] and _still(
            {**was, "c": piece["c"]}, piece
        ):
            note(piece, f"{_cap(_said(piece))} is {piece['c']} now.")
        else:
            note(piece, f"Draw {_said(piece)} again.")
        if (
            piece["t"]
            and not piece.get("art")
            and was is not None
            and where == n
        ):
            anchor = _said(piece, 40)
    last = None
    for k in sorted(range(len(old)), key=lambda k: _reads(old[k])):
        piece = old[k]
        got = match["old"].get((n, k))
        if got is not None and got[0] == n:
            last = None if piece["t"] else last
            continue
        if got is not None:
            note(
                piece,
                f"Cross out {_said(piece)}: it is on page {got[0] + 1} now.",
            )
        elif piece["t"] and not piece.get("art"):
            if last is None:
                last = {"do": "Cross out", "spot": "", "lines": []}
                runs.append(last)
            last["lines"].append(piece)
        elif piece["id"]:
            note(piece, f"Cross out {_said(piece)}.")
        else:
            above = [p for p in old if p["t"] and _reads(p) < _reads(piece)
                     and bool(p.get("art")) == bool(piece.get("art"))]
            note(
                piece,
                "Cross out the line "
                + (
                    f"under {_said(max(above, key=_reads), 40)}."
                    if above
                    else "at the top."
                ),
            )
    for run in runs:
        lines, spot = run["lines"], f" {run['spot']}" if run["spot"] else ""
        top = lines[0]["b"][1]
        if len(lines) > 3:
            said.append(
                (
                    top,
                    f"{run['do']} {len(lines)} lines{spot}, from "
                    f"{_said(lines[0], 40)} to {_said(lines[-1], 40)}.",
                )
            )
        else:
            said += [
                (p["b"][1], f"{run['do']} {_said(p)}{spot}.") for p in lines
            ]
    for group, notes in drawn.items():
        every = [p for p in now if p.get("g") == group]
        what = _ART.get(notes[0][0]["art"], notes[0][0]["art"])
        top = min(p["b"][1] for p, _ in notes)
        if (
            every
            and len(notes) >= len(every)
            and all(w.startswith("Add") for _, w in notes)
        ):
            named = [p["t"] for p in every if p["t"]][:3]
            said.append((top, f"Add the {what}" + (
                f" ({', '.join(named)})" if named else "") + "."))
        elif not every:
            said.append((top, f"Cross out the {what}."))
        elif len(notes) > 3:
            said.append(
                (
                    top,
                    f"The {what} was drawn again: take it from the new page.",
                )
            )
        else:
            said += [(p["b"][1], w) for p, w in notes]
    # Pushed down or up together, in the same order, the sheet still reads
    # the same; only a piece that went somewhere else is worth a word.
    before = [p["id"] for p, _ in sorted(shifted, key=lambda s: _reads(s[0]))]
    after = [p["id"] for _, p in sorted(shifted, key=lambda s: _reads(s[1]))]
    for was, piece in shifted:
        if abs(piece["b"][0] - was["b"][0]) > 12 \
                or before.index(was["id"]) != after.index(piece["id"]):
            said.append(
                (piece["b"][1], f"Move {_said(piece)} to its new place.")
            )
    said.sort(key=lambda s: s[0])
    return [w for _, w in said], check


def _cap(text: str) -> str:
    return text[:1].upper() + text[1:]


def _goes(layout: dict, n: int) -> str:
    """Where sheet N+1 lies among the others, when not simply after them."""

    col, row = layout["cells"][n]
    others = {tuple(c): k + 1 for k, c in enumerate(layout["cells"][:n])}
    if (col - 1, row) in others and col > 0:
        return f"to the right of page {others[(col - 1, row)]}"
    if (col + 1, row) in others and col < 0:
        return f"to the left of page {others[(col + 1, row)]}"
    if (col, row + 1) in others and (col, row - 1) not in others:
        return f"above page {others[(col, row + 1)]}"
    if (col, row - 1) in others and others[(col, row - 1)] != n:
        return f"after page {others[(col, row - 1)]}"
    return ""


def numbers(found: list[int]) -> str:
    """[2] as "page 2", [2, 3, 5] as "pages 2, 3 and 5"."""

    names = [str(n) for n in found]
    if len(names) == 1:
        return f"page {names[0]}"
    return "pages " + ", ".join(names[:-1]) + " and " + names[-1]


def _summary(up: dict) -> str:
    parts = []
    changed = [p["n"] for p in up["pages"] if p["what"] == "changed"]
    new = [p["n"] for p in up["pages"] if p["what"] == "new"]
    if changed:
        parts.append(f"{numbers(changed)} changed")
    if new:
        parts.append(f"{numbers(new)} {'is' if len(new) == 1 else 'are'} new")
    if up["gone"]:
        parts.append(f"{numbers(up['gone'])} can go")
    if not parts:
        return "Your printed copy is up to date."
    said = (
        _cap(
            ", ".join(parts[:-1])
            + (" and " if len(parts) > 1 else "")
            + parts[-1]
        )
        + "."
    )
    if up["same"]:
        said += f" Keep {numbers(up['same'])}."
    return said


def when(at: float) -> str:
    """AT as "today at 9:41 PM" or "Dec 22 at 9:41 PM"."""

    t, now = time.localtime(at), time.localtime()
    clock = (
        f"{t.tm_hour % 12 or 12}:{t.tm_min:02d} "
        f"{'AM' if t.tm_hour < 12 else 'PM'}"
    )
    if t[:3] == now[:3]:
        return f"today at {clock}"
    year = f", {t.tm_year}" if t.tm_year != now.tm_year else ""
    return f"{time.strftime('%b', t)} {t.tm_mday}{year} at {clock}"


def to_do(up: Optional[dict] = None) -> str:
    """What the user does with their paper copy, sheet by sheet, in words
    for Flash to pass on."""

    up = up or updates()
    if up is None:
        return ""
    lines = []
    for page in up["pages"]:
        starts = (
            f" (it starts with {page['starts']})" if page["starts"] else ""
        )
        if page["what"] == "changed":
            more = f" And {page['more']} more." if page["more"] else ""
            lines.append(
                f"Page {page['n']}{starts}: swap it for the new one, or fix "
                f"it by "
                f"hand: {' '.join(page['changes'])}{more}"
            )
        elif page["what"] == "new":
            goes = page["place"]
            lines.append(
                f"Page {page['n']}{starts}: new"
                + (f", it goes {goes}." if goes else ".")
            )
        elif page["what"] == "gone":
            lines.append(
                f"Page {page['n']}{starts}: throw it away, nothing on it is "
                f"left."
            )
        else:
            lines.append(f"Page {page['n']}: keep it.")
        if page.get("check"):
            lines.append(
                f"  Page {page['n']} has {page['check']} shape(s) that may "
                f"have been "
                "moved or drawn again since: compare them."
            )
    if up["known"] == "time":
        lines.append(
            "This board was printed before Flash kept track of prints, so "
            "anything "
            "erased since then can't be named."
        )
    return "\n".join(lines)


# --- Printing ----------------------------------------------------------------


# Sheets made for a printer or a print window, until it says they printed:
# token -> {"file", "record", "before"}.
_made: dict[str, dict] = {}


def ask_window(found: Any = "") -> None:
    """Ask the screens showing this board to open the system's print
    window with the sheets FOUND ("" lets the board choose)."""

    news = {
        "type": "whiteboard-print",
        "chat": wb.current(),
        "pages": found
        if isinstance(found, str)
        else ",".join(str(n) for n in found),
    }
    wb.tell(news)


def _wanted(which: Any, count: int) -> list[int]:
    """"2, 4-5" as [2, 4, 5], each a sheet there is."""

    text = (
        ",".join(str(w) for w in which)
        if isinstance(which, (list, tuple))
        else str(which)
    )
    found: list[int] = []
    for part in re.split(r"[\s,]+", text.strip()):
        m = re.fullmatch(r"(\d+)(?:-(\d+))?", part)
        if not m:
            raise wb.BoardError(
                f"{text!r} are not pages: give changed, all, or numbers "
                "like 2,3."
            )
        found += range(int(m[1]), min(int(m[2] or m[1]), count + 1) + 1)
    found = sorted(set(found))
    if not found or found[0] < 1 or found[-1] > count:
        raise wb.BoardError(
            f"The board has {count} page{'s' if count != 1 else ''}."
        )
    return found


def sheets(which: Any = "") -> dict:
    """The sheets to print: WHICH "" for the changed ones when a copy on
    paper is out of date, else all; "changed", "all", or numbers. Each
    {"token", "name", "pdf", "svg": [one a sheet], "numbers", "count",
    "again" (sheets that replace old ones), "after" (what to do with
    them, in a line), "todo" (sheet by sheet), "say"}; printed(token)
    once they are on paper."""

    with wb._lock:
        board = wb._load()
        if not _drawn(board):
            raise wb.BoardError(
                "The board is empty, so there is nothing to print."
            )
        which = "" if which in (None, [], ()) else which
        name = which.strip().lower() if isinstance(which, str) else which
        up = updates()
        if name == "" and up is not None and up["print"]:
            name = "changed"
        if name in ("changed", "updated", "new"):
            if up is None:
                raise wb.BoardError(
                    "No print of this board is on record. " + _ask_when())
            if not up["print"]:
                raise wb.BoardError("Nothing to print again: " + up["say"]
                                    + " Say all for another copy.")
            wanted = up["print"]
        elif name in ("", "all"):
            wanted, up = [], None
        else:
            wanted = _wanted(which, up["count"] if up else 10_000)
        kept = _record(board)
        layout = (
            copy.deepcopy(kept["layout"]) if up and kept else layout_of(board)
        )
        spread = _spread(board, layout)
        count = len(spread)
        if not wanted:
            wanted = list(range(1, count + 1))
        elif wanted[-1] > count:
            wanted = _wanted(which, count)
        replaced = [
            n for n in wanted if up and kept and str(n - 1) in kept["pages"]
        ]
        day = time.localtime()
        date = f"{time.strftime('%b', day)} {day.tm_mday}"
        pages = []
        for n in wanted:
            marks = _marks(layout, layout["cells"][n - 1], spread[n - 1])
            foot = f"{n} of {count}" if count > 1 or up else ""
            if up:
                foot += f"  ·  {date}" + (
                    f", instead of the old page {n}"
                    if n in replaced
                    else ", new"
                )
            pages.append(marks + (_foot(foot) if foot else []))
        now = time.time()
        record = {
            "gen": int(board.get("gen") or 0),
            "at": now,
            "known": "print",
            "stamp": secrets.token_hex(4),
            "layout": layout,
            "pages": copy.deepcopy(kept["pages"]) if up and kept else {},
        }
        for n in wanted:
            record["pages"][str(n - 1)] = {
                "at": now,
                "pieces": _pieces(spread[n - 1]),
            }
        if up and set(up["print"]) <= set(wanted):
            for n in up["gone"]:
                record["pages"].pop(str(n - 1), None)
        token = secrets.token_hex(8)
        while len(_made) > 20:
            _made.pop(next(iter(_made)))
        _made[token] = {
            "file": str(wb._file()),
            "record": record,
            "before": None,
        }
        title = board.get("title") or "Notes"
        return {
            "token": token,
            "name": f"{title}.pdf",
            "pdf": wb.pdf_document([_pdf_page(p) for p in pages], title),
            "svg": [_svg_page(p) for p in pages],
            "numbers": wanted,
            "count": count,
            "again": replaced,
            "after": _swap(wanted, replaced, up) if up else "",
            "todo": to_do(up) if up else "",
            "say": up["say"] if up else "",
        }


def _swap(wanted: list[int], replaced: list[int], up: dict) -> str:
    """What to do with the sheets that just came out, in a line."""

    parts = []
    new = [n for n in wanted if n not in replaced]
    if replaced:
        parts.append(f"swap out your old {numbers(replaced)}")
    if new:
        parts.append(f"add {numbers(new)}")
    if up["gone"] and set(up["print"]) <= set(wanted):
        parts.append(f"throw away {numbers(up['gone'])}")
    said = (
        ", ".join(parts[:-1]) + (" and " if len(parts) > 1 else "") + parts[-1]
    )
    keep = [n for n in up["same"] if n not in wanted]
    return _cap(said) + "." + (f" Keep {numbers(keep)}." if keep else "")


def printed(token: str) -> bool:
    """The sheets TOKEN named are on paper now: later changes are held up
    against them. False when it names none of this board's."""

    with wb._lock:
        made = _made.get(str(token or ""))
        if made is None or made["file"] != str(wb._file()):
            return False
        board = wb._load()
        if made["before"] is None:
            made["before"] = [board.get("print")]
        board["print"] = made["record"]
        wb._save(remember=False)
        return True


def not_printed(token: str) -> bool:
    """TOKEN's sheets never came out: the copy known before counts again."""

    with wb._lock:
        made = _made.pop(str(token or ""), None)
        if (
            made is None
            or not made["before"]
            or made["file"] != str(wb._file())
        ):
            return False
        board = wb._load()
        if made["before"][0] is None:
            board.pop("print", None)
        else:
            board["print"] = made["before"][0]
        wb._save(remember=False)
        return True


def forget() -> None:
    """No copy on paper any more: nothing is compared until the next print."""

    with wb._lock:
        wb._load()["print"] = {"none": True}
        wb._save(remember=False)


# --- Boards printed before this was kept -------------------------------------


def _ask_when() -> str:
    spots = sittings()
    if not spots:
        return "Nothing is on the board."
    listed = "; ".join(
        f"{when(s['at'])} ({s['marks']} marks, last {s['last']})"
        for s in spots[-6:]
    )
    return (
        "Ask the user when they printed it, then print again with printed_at "
        "set to "
        f"that time. It was written in these sittings, each ending: {listed}."
    )


def sittings() -> list[dict]:
    """The board's writing, sitting by sitting (a pause ends one), oldest
    first: {"at" its last mark, "marks" on the board by then, "last"}."""

    with wb._lock:
        items = sorted((i for i in _drawn(wb._load()) if i.get("at")),
                       key=lambda i: i["at"])
        out: list[dict] = []
        for n, item in enumerate(items):
            if not out or item["at"] - out[-1]["at"] > SITTING:
                out.append({})
            out[-1].update(
                {
                    "at": item["at"],
                    "marks": n + 1,
                    "last": _said(
                        {
                            "t": item.get("text") or "",
                            "k": item.get("kind"),
                            "you": item.get("by") == "you",
                        },
                        40,
                    ),
                }
            )
        return out


def moment(text: Any) -> float:
    """When the user says they printed it, as a time: "2026-03-04 21:40",
    "Mar 4 9:40 PM", or just "9:40 PM" (the last one there was)."""

    said = re.sub(
        r"\s+",
        " ",
        str(text or "").strip().replace("T", " ").replace(" at ", " "),
    )
    said = re.sub(r"(?i)(\d)\s*([ap])\.?m\.?$", r"\1 \2M", said).strip()
    now = time.localtime()
    for day, dated in (
        ("%Y-%m-%d ", ""),
        ("%b %d %Y ", ""),
        ("%b %d, %Y ", ""),
        ("%Y %b %d ", f"{now.tm_year} "),
        ("%Y %m/%d ", f"{now.tm_year} "),
        ("%Y-%m-%d ", time.strftime("%Y-%m-%d ", now)),
    ):
        for clock in ("%H:%M:%S", "%H:%M", "%I:%M %p", "%I %p"):
            try:
                at = time.mktime(
                    time.strptime(dated + said, day + clock)[:8] + (-1,)
                )
            except (ValueError, OverflowError):
                continue
            if at > time.time() + 60 and dated:
                back = time.localtime(at)
                at = (at - 86400 if "-" in dated else time.mktime(
                    (back.tm_year - 1,) + tuple(back)[1:8] + (-1,)))
            return at
    raise wb.BoardError(
        f"{text!r} is not a time: give it like 2026-03-04 21:40."
    )


def printed_at(at: float) -> dict:
    """The user printed this board at AT, before prints were kept: the
    copy they have, worked out from when each mark was made. What was
    erased since can't be known, and is not guessed at."""

    with wb._lock:
        board = wb._load()
        items = _drawn(board)
        at = float(at) + 1
        later = [i for i in items if float(i.get("at") or 0) > at]
        if len(later) == len(items):
            raise wb.BoardError(
                "Everything on the board was written after that. "
                + _ask_when()
            )
        order = lambda i: int(str(i["id"])[1:] or 0)  # noqa: E731
        first_after = min(
            (int(i.get("rev") or 0) for i in later), default=None
        )
        newest_before = max(order(i) for i in items if i not in later)
        there: dict[str, str] = {}  # id -> how it stood: "", changed, maybe
        for item in items:
            if item in later:
                # New words in place: its number is from before, its time
                # after.
                if order(item) < newest_before:
                    there[item["id"]] = "changed"
            elif not item.get("text") and first_after is not None \
                    and int(item.get("rev") or 0) >= first_after:
                # A shape touched since: moved, or drawn again.
                there[item["id"]] = "maybe"
            else:
                there[item["id"]] = ""
        then = {**board, "items": [i for i in items if i["id"] in there]}
        layout = layout_of(then, breaks=False)
        if layout["paper"]:
            end = max(wb.bounds([i])[3] for i in then["items"])
            layout["cells"] = [[0, n] for n in range(int(end // STEP) + 1)]
        pages = {}
        for n, sheet in enumerate(_spread({**then, "paper": False}, layout)):
            pieces = _pieces(sheet)
            for piece in pieces:
                stood = {there.get(ident) for ident in piece["all"]}
                if stood & {"changed", "maybe"}:
                    piece["q"] = "changed" if "changed" in stood else "maybe"
            pages[str(n)] = {"at": at, "pieces": pieces}
        _keep_old(board, layout, pages, at, "time")
        return updates() or {}


def _keep_old(board: dict, layout: dict, pages: dict, at: float, known: str,
              quiet: bool = False) -> None:
    board["print"] = {
        "gen": int(board.get("gen") or 0),
        "at": at,
        "known": known,
        "stamp": secrets.token_hex(4),
        "layout": layout,
        "pages": pages,
    }
    if not quiet:
        wb._save(remember=False)


_looked: set = set()


def find_copy() -> None:
    """Once a board and a run: a board with no print on record, whose
    printed PDF is still where Flash used to leave it, gets its copy back."""

    with wb._lock:
        board = wb._load()
        key = (str(wb._file()), id(board))
        if key in _looked or board.get("print") or not _drawn(board):
            return
        _looked.add(key)
        for folder in (
            Path.home() / "Documents" / "Flash",
            Path.home() / "Flash",
        ):
            path = folder / f"{wb.file_name()}.pdf"
            try:
                data = path.read_bytes() if path.is_file() else b""
                if data and read_copy(data, path.stat().st_mtime, quiet=True):
                    return
            except (OSError, ValueError, zlib.error):
                continue


_OP = re.compile(
    r"([\d.]+) ([\d.]+) ([\d.]+) RG ([\d.]+) w (-?[\d.]+ -?[\d.]+ m[^S]*)S"
)


def _pdf_strokes(data: bytes) -> list[list[tuple]]:
    """Each page of a PDF Flash made from a board: its strokes as (rgb
    text, pen, points), y down from the page's top. [] when it is not one."""

    if (
        b"/Producer (Flash)" not in data
        or KEPT_MARK in data
        or len(data) > 60_000_000
    ):
        return []
    pages = []
    for m in re.finditer(
        rb"/Length (\d+) /Filter /FlateDecode >>\nstream\n", data
    ):
        raw = zlib.decompressobj().decompress(
            data[m.end():m.end() + int(m[1])], 80_000_000).decode("latin-1")
        page = []
        for op in _OP.finditer(raw):
            nums = [float(v) for v in re.findall(r"-?\d+(?:\.\d+)?", op[5])]
            points = [
                (x, wb.PAGE_H - y) for x, y in zip(nums[::2], nums[1::2])
            ]
            page.append((" ".join(op.group(1, 2, 3)), float(op[4]), points))
        pages.append(page)
    return pages


def _tag(item: dict) -> str:
    return " ".join(f"{v:.2f}" for v in _ink(item))


def read_copy(data: bytes, at: float, quiet: bool = False) -> bool:
    """Take a PDF Flash printed this board from (at AT) as the copy on
    paper. Its strokes are matched with the board's, so what is still as
    printed is known exactly, and so is every line that is not. False
    when the file is another board's, or none Flash printed."""

    with wb._lock:
        board = wb._load()
        pages = _pdf_strokes(data)
        total = sum(len(p) for p in pages)
        if not total:
            return False
        marks: dict[tuple, list[tuple]] = {}
        for item in _drawn(board):
            for n, stroke in enumerate(item["strokes"]):
                marks.setdefault((_tag(item), len(stroke)), []).append(
                    (item["id"], n, stroke, float(item.get("w", 1.5))))
        fit = _fit(pages, marks)
        if fit is None:
            return False
        left, scale, tops = fit
        found: set = set()
        lost: list[_Strokes] = []
        there = _Strokes(0.45 / scale)
        for item in _drawn(board):
            for n, stroke in enumerate(item["strokes"]):
                if stroke:
                    there.add((item["id"], n), _tag(item), stroke)
        for n, page in enumerate(pages):
            lost.append(_Strokes(0.45 / scale))
            for k, (tag, _, points) in enumerate(page):
                stroke = [
                    [p[0] / scale + left, p[1] / scale + tops[n]]
                    for p in points
                ]
                hit = there.find(tag, stroke)
                if hit is None:
                    lost[n].add(k, tag, stroke)
                else:
                    found.add(hit)
        if len(found) < 0.25 * total and len(found) < 12:
            return False
        paper = scale == 1.0 and left == 0.0 and all(
            abs(t - n * STEP) < 0.5 for n, t in enumerate(tops))
        if paper:
            layout: dict = {
                "paper": True,
                "left": 0.0,
                "scale": 1.0,
                "rows": {},
                "cells": [[0, n] for n in range(len(pages))],
            }
        else:
            tall = (wb.PAGE_H - 2 * EDGE) / scale
            layout = {
                "paper": False,
                "left": left + SIDE / scale,
                "scale": scale,
                "rows": {
                    str(n): [t + EDGE / scale, t + EDGE / scale + tall]
                    for n, t in enumerate(tops)
                },
                "cells": [[0, n] for n in range(len(pages))],
            }
        whole = {
            i["id"]
            for i in _drawn(board)
            if all(
                (i["id"], k) in found
                for k, st in enumerate(i["strokes"])
                if st
            )
        }
        art: dict[str, list[dict]] = {}
        for item in _drawn(board):
            if item.get("art"):
                art.setdefault(item.get("group", ""), []).append(item)
        areas = [
            (group, items[0]["art"], wb.bounds(items))
            for group, items in art.items()
        ]
        count, kept = len(pages), {}
        by_id = {i["id"]: i for i in _drawn(board)}
        every, moved = _pieces(_drawn(board)), set()
        for n, sheet in enumerate(
            _spread({**board, "paper": False}, layout)[:count]
        ):
            pieces = [p for p in _pieces(sheet) if set(p["all"]) <= whole]
            gone = lost[n]
            for piece in every:
                # The same strokes a little higher or lower: only pushed along.
                by = (
                    None
                    if set(piece["all"]) <= whole or piece["id"] in moved
                    else gone.pushed(piece, by_id)
                )
                if by is not None:
                    moved.add(piece["id"])
                    box = piece["b"]
                    pieces.append({**piece, "h": 0, "b": [
                        round(v + by[k % 2], 1) for k, v in enumerate(box)]})
            for box in _lines([[min(p[0] for p in s), min(p[1] for p in s),
                                max(p[0] for p in s), max(p[1] for p in s)]
                               for _, s in gone.held.values()]):
                piece = {
                    "id": "",
                    "k": "text",
                    "t": "",
                    "b": box,
                    "h": 0,
                    "c": "ink",
                    "all": [],
                }
                x, y = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
                for group, what, area in areas:
                    if (
                        area[0] - 9 < x < area[2] + 9
                        and area[1] - 9 < y < area[3] + 9
                    ):
                        piece["g"], piece["art"] = group, what
                pieces.append(piece)
            kept[str(n)] = {"at": at, "pieces": pieces}
        layout["cells"] = layout["cells"][:count]
        _keep_old(board, layout, kept, at, "file", quiet)
        return True


class _Strokes:
    """Strokes found by where they start and what they look like."""

    def __init__(self, slack: float) -> None:
        self.slack = slack
        self.held: dict[Any, tuple[str, list]] = {}
        self.at: dict[tuple, list] = {}
        self.alike: dict[tuple, list] = {}
        self.steps: list[tuple[float, float]] = []

    def add(self, key: Any, tag: str, stroke: list) -> None:
        self.held[key] = (tag, stroke)
        self.at.setdefault((tag, len(stroke), int(stroke[0][0] // 4),
                            int(stroke[0][1] // 4)), []).append(key)
        self.alike.setdefault((tag, len(stroke)), []).append(key)

    def find(self, tag: str, stroke: list, dx: float = 0.0, dy: float = 0.0,
             but: Any = ()) -> Any:
        """The one that is STROKE moved by DX, DY, or None."""

        x, y = stroke[0][0] + dx, stroke[0][1] + dy
        for cx in {int((x - self.slack) // 4), int((x + self.slack) // 4)}:
            for cy in {int((y - self.slack) // 4), int((y + self.slack) // 4)}:
                for key in self.at.get((tag, len(stroke), cx, cy), []):
                    if key in self.held and key not in but \
                            and self._same(stroke, self.held[key][1], dx, dy):
                        return key
        return None

    def _same(self, a: list, b: list, dx: float, dy: float) -> bool:
        every = max(1, len(a) // 6)
        return all(
            abs(p[0] + dx - q[0]) < self.slack
            and abs(p[1] + dy - q[1]) < self.slack
            for p, q in zip(a[::every], b[::every])
        )

    def pushed(
        self, piece: dict, by_id: dict
    ) -> Optional[tuple[float, float]]:
        """How far off the whole of PIECE is here, taken out if it is;
        None when it is not. What was pushed along with others comes
        first, as a change pushes everything under it the same way."""

        mine = [(_tag(by_id[ident]), stroke) for ident in piece["all"]
                for stroke in by_id[ident]["strokes"] if stroke]
        if not mine or not self.held:
            return None
        tag, first = max(mine, key=lambda m: len(m[1]))
        tries = list(self.steps)
        for key in self.alike.get((tag, len(first)), []):
            if key in self.held:
                other = self.held[key][1]
                step = (other[0][0] - first[0][0], other[0][1] - first[0][1])
                if self._same(first, other, *step):
                    tries.append(step)
        for dx, dy in tries[:40]:
            took: set = set()
            for tag, stroke in mine:
                hit = self.find(tag, stroke, dx, dy, took)
                if hit is None:
                    break
                took.add(hit)
            else:
                for key in took:
                    del self.held[key]
                if (dx, dy) not in self.steps:
                    self.steps.insert(0, (dx, dy))
                    del self.steps[6:]
                return dx, dy
        return None


def _lines(boxes: list[list]) -> list[list]:
    """Loose strokes' boxes gathered into the lines they made up: beside
    each other at the same height."""

    out: list[list] = []
    for box in sorted(boxes, key=lambda b: b[0]):
        for line in out:
            if (
                min(line[3], box[3]) >= max(line[1], box[1]) - 1
                and box[0] < line[2] + 30
            ):
                line[:] = [min(line[0], box[0]), min(line[1], box[1]),
                           max(line[2], box[2]), max(line[3], box[3])]
                break
        else:
            out.append(list(box))
    return [[round(v, 1) for v in b] for b in sorted(out, key=lambda b: b[1])]


def _fit(pages: list[list[tuple]], marks: dict) -> Optional[tuple]:
    """How the printed PAGES lie over the board: (left, scale, [each
    page's top]), so that board x is page x / scale + left. None when
    the strokes are not this board's."""

    # The pens say about how much it was shrunk: 1.4 wide drawn as 1.21.
    widths: dict[float, int] = {}
    for page in pages:
        for tag, pen, points in page[:400]:
            for w in {m[3] for m in marks.get((tag, len(points)), [])}:
                s = round(pen / w, 2)
                if 0.02 < s <= 1.01:
                    widths[s] = widths.get(s, 0) + 1
    for rough in sorted(widths, key=lambda s: -widths[s])[:4]:
        fit = _fit_at(pages, marks, rough)
        if fit is not None:
            return fit
    return None


def _fit_at(
    pages: list[list[tuple]], marks: dict, rough: float
) -> Optional[tuple]:
    """_fit with the board shrunk by about ROUGH: every stroke votes for
    where its page lies, and the votes that agree give it finely."""

    agreed: list[list[tuple]] = []
    for page in pages:
        votes: dict[tuple, list[tuple]] = {}
        # The strokes fewest others look like say the most.
        tell = sorted((m for m in page if (m[0], len(m[2])) in marks),
                      key=lambda m: len(marks[(m[0], len(m[2]))]))[:120]
        for tag, _, points in tell:
            for _, _, stroke, _ in marks.get((tag, len(points)), []):
                p, q = points[0], stroke[0]
                if (
                    abs(
                        (stroke[-1][0] - q[0]) * rough - (points[-1][0] - p[0])
                    )
                    > 0.8
                    or abs(
                        (stroke[-1][1] - q[1]) * rough - (points[-1][1] - p[1])
                    )
                    > 0.8
                ):
                    continue
                at = (
                    round((q[0] - p[0] / rough) / 8),
                    round((q[1] - p[1] / rough) / 8),
                )
                votes.setdefault(at, []).append((p, q))
        best = max(votes, key=lambda k: len(votes[k]), default=None)
        if best is None:
            agreed.append([])
            continue
        # The buckets beside it too: a true fit can straddle two.
        got = [v for k, vs in votes.items() for v in vs
               if abs(k[0] - best[0]) <= 1 and abs(k[1] - best[1]) <= 1]
        agreed.append(got if len(got) >= max(3, 0.2 * len(tell)) else [])
    most = max(agreed, key=len, default=[])
    if not most:
        return None
    middle = lambda vs: sorted(vs)[len(vs) // 2]  # noqa: E731
    scale = 1.0
    if rough < 0.995:
        # Marks far apart on a sheet give the scale finely.
        slopes = []
        for axis in (0, 1):
            order = sorted(most, key=lambda v: v[0][axis])
            third = max(1, len(order) // 3)
            for a, b in zip(order[:third], order[-third:]):
                if b[1][axis] - a[1][axis] > 150:
                    slopes.append(
                        (b[0][axis] - a[0][axis]) / (b[1][axis] - a[1][axis])
                    )
        scale = middle(slopes) if slopes else rough
    left = middle([q[0] - p[0] / scale for p, q in most])
    if scale == 1.0 and abs(left) < 0.3:
        left = 0.0
    tops = [
        middle([q[1] - p[1] / scale for p, q in got]) if got else None
        for got in agreed
    ]
    # Its sheets were cut at even heights: the surest one places the rest.
    known = max(range(len(agreed)), key=lambda n: len(agreed[n]))
    first = tops[known] or 0.0
    paper = scale == 1.0 and left == 0.0 and abs(first - known * STEP) < 1
    step = STEP if paper else (wb.PAGE_H - 2 * EDGE) / scale
    return left, scale, [first + (n - known) * step for n in range(len(pages))]
