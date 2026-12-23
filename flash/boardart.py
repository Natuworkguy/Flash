"""Diagrams, graphs and sketches for the whiteboard, laid out by the board
and not by the model, and the changes made to what is already there.

Everything here is drawn in the same hand as the notes, stroke by stroke,
and placed in free space: beside what it belongs to (NEAR) or below
everything, never on top of what is written. A diagram's boxes know their
words and their arrows, so moving or rewording one keeps its arrows on it.
"""

from __future__ import annotations

import ast
import math
import random
import zlib
from typing import Any, Optional

from . import handwriting
from . import whiteboard as wb

GAP = 36.0          # Room kept between a new piece and what is there.
NODE_TEXT = 13.5    # Words in a diagram's boxes.
NODE_WRAP = 150.0   # How wide a box's words run before wrapping.
SMALL = 10.5        # Tick numbers, legends and labels on lines.
INKS = ("clay", "blue", "green", "red", "gray")


# --- Pieces in local space ---------------------------------------------------


class Art:
    """A drawing built at its own origin before it is placed: pieces in
    the order they are drawn, each {"kind", "strokes", "text", "color",
    "pen", "meta"} (meta: links between boxes and their words)."""

    def __init__(self) -> None:
        self.pieces: list[dict] = []

    def add(
        self,
        kind: str,
        strokes: list,
        color: str = "ink",
        pen: float = 1.6,
        text: str = "",
        **meta: Any,
    ) -> int:
        self.pieces.append({"kind": kind, "strokes": strokes, "color": color,
                            "pen": pen, "text": text, "meta": meta})
        return len(self.pieces) - 1

    def words(self, text: str, x: float, y: float, size: float,
              color: str = "ink", kind: str = "label", **meta: Any) -> int:
        """TEXT with its baseline starting at (X, Y)."""

        strokes, _ = handwriting.write(text, x, y, size,
                                       _seed(text, x, y))
        return self.add(kind, strokes, color, 1.3 if size < 12 else 1.4,
                        handwriting.plain(text), base=[x, y, size], **meta)

    def bounds(self) -> tuple[float, float, float, float]:
        xs = [p[0] for pc in self.pieces for s in pc["strokes"] for p in s]
        ys = [p[1] for pc in self.pieces for s in pc["strokes"] for p in s]
        return min(xs), min(ys), max(xs), max(ys)


def _seed(*parts: Any) -> int:
    # Not hash(): that differs from run to run, and a drawing must not.
    return (
        zlib.crc32("\x1f".join(str(p) for p in parts).encode("utf-8"))
        % 1_000_003
    )


def _line(points: list, seed: int, shake: float = 1.0) -> list:
    return handwriting.line(points, seed, shake)


def _head(a: list, b: list, seed: int, size: float = 11.0) -> list[list]:
    """The two short strokes of an arrowhead at B, coming from A."""

    ang = math.atan2(b[1] - a[1], b[0] - a[0])
    out = []
    for side in (-1, 1):
        t = ang + math.pi + side * 0.45
        out.append(
            _line(
                [b, [b[0] + size * math.cos(t), b[1] + size * math.sin(t)]],
                seed + side,
                0.4,
            )
        )
    return out


def _rect(x: float, y: float, w: float, h: float, seed: int) -> list:
    return _line(
        [[x, y], [x + w, y], [x + w, y + h], [x, y + h], [x, y + 1.5]],
        seed,
        0.9,
    )


def _round_rect(x: float, y: float, w: float, h: float, seed: int) -> list:
    r = min(14.0, h / 3, w / 4)
    pts = []
    for cx, cy, a0 in ((x + w - r, y + r, -90), (x + w - r, y + h - r, 0),
                       (x + r, y + h - r, 90), (x + r, y + r, 180)):
        for k in range(5):
            a = math.radians(a0 + k * 22.5)
            pts.append([cx + r * math.cos(a), cy + r * math.sin(a)])
    pts.append(pts[0])
    return _line(pts, seed, 0.6)


def _diamond(x: float, y: float, w: float, h: float, seed: int) -> list:
    cx, cy = x + w / 2, y + h / 2
    return _line(
        [[cx, y], [x + w, cy], [cx, y + h], [x, cy], [cx, y + 0.8]], seed, 0.8
    )


def _oval(x: float, y: float, w: float, h: float, seed: int) -> list:
    return wb._ellipse(x + w / 2, y + h / 2, w / 2, h / 2, seed)


SHAPES = {
    "box": _rect,
    "round": _round_rect,
    "diamond": _diamond,
    "circle": _oval,
}


def _wrap(text: str, size: float, room: float) -> list[str]:
    return [ln for ln in handwriting.wrap(text, size, room) if ln.strip()] or [
        ""
    ]


# --- Free space --------------------------------------------------------------


def _boxes(skip: set = frozenset()) -> list[tuple]:
    out = []
    for item in wb._load()["items"]:
        if item["id"] in skip or not item.get("strokes"):
            continue
        out.append(wb.bounds([item]))
    return out


def _hits(box: tuple, others: list[tuple], gap: float = 10.0) -> bool:
    x0, y0, x1, y1 = box
    return any(x0 < b[2] + gap and b[0] - gap < x1 and y0 < b[3] + gap
               and b[1] - gap < y1 for b in others)


def overlaps(skip: set = frozenset()) -> list[tuple[str, str]]:
    """Pairs of items drawn over each other: text on text, or a shape on
    text, leaving out what is meant to sit together (a box and its words,
    a highlight and its line, an underline and its title)."""

    items = [i for i in wb._load()["items"] if i.get("strokes")
             and i["id"] not in skip and i.get("kind") not in ("highlight",)]
    boxes = {i["id"]: wb.bounds([i]) for i in items}
    together = set()
    for i in items:
        for k in ("in", "under", "on", "inside"):
            if i.get(k):
                together.add(frozenset((i["id"], i[k])))
        for end in i.get("link") or []:
            together.add(frozenset((i["id"], end)))
    out = []
    texts = [i for i in items if i.get("text")]
    for a in texts:
        for b in items:
            if a is b or frozenset((a["id"], b["id"])) in together:
                continue
            ax0, ay0, ax1, ay1 = boxes[a["id"]]
            bx0, by0, bx1, by1 = boxes[b["id"]]
            if b.get("text"):
                cross = (
                    ax0 < bx1 - 2
                    and bx0 < ax1 - 2
                    and ay0 < by1 - 2
                    and by0 < ay1 - 2
                )
            elif b.get("kind") in (
                "box",
                "circle",
                "diamond",
                "round",
            ) and not b.get("link"):
                # A shape crosses words when its outline runs through them:
                # words wholly inside or outside it are fine.
                inside = (
                    ax0 >= bx0 and ax1 <= bx1 and ay0 >= by0 and ay1 <= by1
                )
                cross = not inside and _crosses(
                    b, (ax0 + 2, ay0 + 2, ax1 - 2, ay1 - 2)
                )
            else:
                cross = _crosses(b, (ax0 + 2, ay0 + 2, ax1 - 2, ay1 - 2))
            if cross:
                pair = tuple(
                    sorted((a["id"], b["id"]), key=lambda s: int(s[1:]))
                )
                if pair not in out:
                    out.append(pair)
    return out


def _crosses(item: dict, box: tuple) -> bool:
    """Whether any stroke of ITEM runs through BOX."""

    x0, y0, x1, y1 = box
    for stroke in item.get("strokes", []):
        for p in stroke:
            if x0 < p[0] < x1 and y0 < p[1] < y1:
                return True
    return False


def spot(w: float, h: float, near: Any = None, skip: set = frozenset()
         ) -> tuple[float, float, float]:
    """Where a W by H piece goes: (x, y, scale). Beside NEAR when it has
    room there (right, then below, then left), else below everything.
    On paper it stays inside a sheet's margins, shrunk to fit if it must."""

    board = wb._load()
    left, room = wb._room()
    scale = min(1.0, room / w) if board["paper"] or not near else 1.0
    w, h = w * scale, h * scale
    others = _boxes(skip)
    tries: list[tuple[float, float]] = []
    if near not in (None, "", []):
        nb = wb.bounds(wb._targets(near))
        tries += [(nb[2] + GAP * 1.4, nb[1]), (nb[0], nb[3] + GAP),
                  (nb[0] - GAP * 1.4 - w, nb[1])]
    if others:
        bottom = max(b[3] for b in others)
        tries.append((left, bottom + GAP))
    else:
        tries.append((left, 24.0))
    for x, y in tries:
        if board["paper"]:
            if x < wb.MARGIN_X - 1 or x + w > wb.PAGE_W - wb.MARGIN_X + 1:
                continue
            y = _onto_sheet(y, h)
        for _ in range(60):
            if not _hits((x, y, x + w, y + h), others):
                return x, y, scale
            y += 20
            if board["paper"]:
                y = _onto_sheet(y, h)
    bottom = max((b[3] for b in others), default=0.0)
    y = bottom + GAP
    return left, (_onto_sheet(y, h) if board["paper"] else y), scale


def _onto_sheet(y: float, h: float) -> float:
    step = wb.PAGE_H + wb.PAGE_GAP
    page = int(y // step)
    top = page * step + wb.MARGIN_TOP
    end = page * step + wb.PAGE_H - wb.MARGIN_BOTTOM
    if y < top:
        y = top
    if y + h > end and h <= end - top:
        y = (page + 1) * step + wb.MARGIN_TOP
    return y


def place(art: Art, near: Any = None, by: str = "flash", what: str = "drawing",
          max_w: Optional[float] = None, at: Optional[tuple] = None
          ) -> tuple[str, list[dict]]:
    """Put ART on the board in free space, or with its top left at AT
    exactly; its pieces become items, one group. Returns the group's
    name and the items."""

    x0, y0, x1, y1 = art.bounds()
    w, h = x1 - x0, y1 - y0
    board = wb._load()
    left, room = wb._room()
    limit = max_w or room
    shrink = min(1.0, limit / max(w, 1.0))
    if at is not None:
        x, y, s = float(at[0]), float(at[1]), 1.0
    else:
        x, y, s = spot(w * shrink, h * shrink, near)
        s *= shrink
    made: list[dict] = []
    ids: dict[int, str] = {}
    for n, pc in enumerate(art.pieces):
        strokes = [
            [
                [round(x + (p[0] - x0) * s, 1), round(y + (p[1] - y0) * s, 1)]
                for p in st
            ]
            for st in pc["strokes"]
        ]
        item = wb._add(pc["kind"], strokes, by=by, text=pc["text"],
                       color=pc["color"], pen=pc["pen"])
        ids[n] = item["id"]
        meta = pc["meta"]
        if "base" in meta:
            bx, by_, size = meta["base"]
            item["base"] = [
                round(x + (bx - x0) * s, 1),
                round(y + (by_ - y0) * s, 1),
                round(size * s, 2),
            ]
        for k in ("shape", "head", "words", "name"):
            if k in meta:
                item[k] = meta[k]
        if "alpha" in meta:
            item["a"] = meta["alpha"]
        made.append(item)
    for n, pc in enumerate(art.pieces):
        meta, item = pc["meta"], made[n]
        if "in_" in meta:
            item["in"] = ids[meta["in_"]]
        if "on_" in meta:
            item["on"] = ids[meta["on_"]]
        if "inside_" in meta:
            item["inside"] = ids[meta["inside_"]]
        if "link_" in meta:
            item["link"] = [ids[meta["link_"][0]], ids[meta["link_"][1]]]
    group = wb._group(made)
    for item in made:
        item["art"] = what
    gb = wb.bounds(made)
    if gb[3] > board["cursor"]["y"]:
        board["cursor"] = {"x": 0.0, "y": gb[3] + 10}
    board["camera"] = {"x": round((gb[0] + gb[2]) / 2, 1),
                       "y": round((gb[1] + gb[3]) / 2, 1),
                       "zoom": board["camera"].get("zoom", 1.0)}
    return group, made


# --- Diagrams ----------------------------------------------------------------


def _node_list(nodes: Any) -> list[dict]:
    out = []
    for raw in nodes or []:
        if isinstance(raw, dict):
            text = str(
                raw.get("text") or raw.get("label") or raw.get("id") or ""
            ).strip()
            key = str(raw.get("id") or text).strip()
            out.append(
                {
                    "key": key,
                    "text": text,
                    "shape": str(raw.get("shape") or ""),
                    "color": str(raw.get("color") or ""),
                    "when": str(raw.get("when") or raw.get("date") or ""),
                    "parent": str(raw.get("parent") or ""),
                }
            )
        elif str(raw).strip():
            out.append({"key": str(raw).strip(), "text": str(raw).strip(),
                        "shape": "", "color": "", "when": "", "parent": ""})
    seen, unique = set(), []
    for n in out:
        if n["key"].lower() not in seen:
            seen.add(n["key"].lower())
            unique.append(n)
    return unique


def _edge_list(edges: Any, nodes: list[dict]) -> list[dict]:
    keys = {n["key"].lower(): n for n in nodes}
    texts = {n["text"].lower(): n for n in nodes}
    out = []

    def find(name: str) -> dict:
        low = str(name or "").strip().lower()
        hit = keys.get(low) or texts.get(low)
        if hit is None:
            hit = {
                "key": str(name).strip(),
                "text": str(name).strip(),
                "shape": "",
                "color": "",
                "when": "",
                "parent": "",
            }
            nodes.append(hit)
            keys[low] = hit
        return hit

    for raw in edges or []:
        if isinstance(raw, dict):
            a, b, label = (
                raw.get("from"),
                raw.get("to"),
                raw.get("label") or "",
            )
        elif isinstance(raw, (list, tuple)) and len(raw) >= 2:
            a, b = raw[0], raw[1]
            label = raw[2] if len(raw) > 2 else ""
        else:
            continue
        if a in (None, "") or b in (None, ""):
            continue
        out.append({"a": find(a), "b": find(b), "label": str(label or "")})
    for n in list(nodes):
        if n["parent"]:
            out.append({"a": find(n["parent"]), "b": n, "label": ""})
    return out


def _size(node: dict, size: float, wrap: float) -> None:
    lines = _wrap(node["text"], size, wrap)
    tw = max(handwriting.width(ln, size) for ln in lines)
    node["lines"] = lines
    node["w"] = max(70.0, tw + 30)
    node["h"] = len(lines) * size * 1.55 + 22
    if node["shape"] == "diamond":
        node["w"] *= 1.45
        node["h"] *= 1.55
    elif node["shape"] == "circle":
        node["w"] *= 1.3
        node["h"] *= 1.35


def _levels(nodes: list[dict], edges: list[dict]) -> None:
    kids: dict[int, list[dict]] = {id(n): [] for n in nodes}
    into = {id(n): 0 for n in nodes}
    for e in edges:
        kids[id(e["a"])].append(e["b"])
        into[id(e["b"])] += 1
    for n in nodes:
        n["level"] = 0
    order = [n for n in nodes if into[id(n)] == 0] or nodes[:1]
    # Longest path from a root, each node pushed down at most len(nodes)
    # times so a loop can't run forever.
    for _ in range(len(nodes)):
        moved = False
        for e in edges:
            if e["a"] is e["b"]:
                continue
            want = e["a"]["level"] + 1
            if want > e["b"]["level"] and want < len(nodes):
                e["b"]["level"] = want
                moved = True
        if not moved:
            break
    del order


def _layered(nodes: list[dict], edges: list[dict], down: bool,
             tree: bool = False) -> None:
    _levels(nodes, edges)
    rows: dict[int, list[dict]] = {}
    for n in nodes:
        rows.setdefault(n["level"], []).append(n)
    parents: dict[int, list[dict]] = {id(n): [] for n in nodes}
    for e in edges:
        parents[id(e["b"])].append(e["a"])
    across = "w" if down else "h"
    along = "h" if down else "w"
    gap_across, gap_along = (30.0, 60.0) if down else (22.0, 80.0)
    for _ in range(3):
        for lv in sorted(rows):
            pos = {}
            for k, n in enumerate(rows[lv]):
                ps = [
                    p.get("mid", 0.0)
                    for p in parents[id(n)]
                    if p["level"] < lv
                ]
                pos[id(n)] = sum(ps) / len(ps) if ps else k * 1000.0
            if lv:
                rows[lv].sort(key=lambda n: pos[id(n)])
            run = 0.0
            for n in rows[lv]:
                n["mid"] = run + n[across] / 2
                run += n[across] + gap_across
    widest = max(sum(n[across] for n in r) + gap_across * (len(r) - 1)
                 for r in rows.values())
    depth = 0.0
    for lv in sorted(rows):
        row = rows[lv]
        span = sum(n[across] for n in row) + gap_across * (len(row) - 1)
        run = (widest - span) / 2
        thick = max(n[along] for n in row)
        for n in row:
            a = run
            if down:
                n["x"], n["y"] = a, depth + (thick - n["h"]) / 2
            else:
                n["x"], n["y"] = depth + (thick - n["w"]) / 2, a
            run += n[across] + gap_across
        depth += thick + gap_along


def _mind(nodes: list[dict], edges: list[dict]) -> None:
    root = nodes[0]
    kids: dict[int, list[dict]] = {id(n): [] for n in nodes}
    seen = {id(root)}
    queue = [root]
    while queue:
        n = queue.pop(0)
        for e in edges:
            for a, b in ((e["a"], e["b"]), (e["b"], e["a"])):
                if a is n and id(b) not in seen:
                    seen.add(id(b))
                    kids[id(n)].append(b)
                    queue.append(b)
    for n in nodes:
        if id(n) not in seen:
            kids[id(root)].append(n)
            seen.add(id(n))

    def tall(n: dict) -> float:
        ks = kids[id(n)]
        inner = sum(tall(k) for k in ks) + 14.0 * max(0, len(ks) - 1)
        n["tall"] = max(n["h"], inner)
        return n["tall"]

    def lay(n: dict, side: int, x_edge: float, top: float) -> None:
        n["y"] = top + (n["tall"] - n["h"]) / 2
        n["x"] = x_edge if side > 0 else x_edge - n["w"]
        out_edge = n["x"] + n["w"] + 56 if side > 0 else n["x"] - 56
        ks = kids[id(n)]
        inner = sum(k["tall"] for k in ks) + 14.0 * max(0, len(ks) - 1)
        y = top + (n["tall"] - inner) / 2
        for k in ks:
            lay(k, side, out_edge, y)
            y += k["tall"] + 14

    first = kids[id(root)]
    right = first[: (len(first) + 1) // 2]
    left = first[(len(first) + 1) // 2:]
    for k in first:
        tall(k)
    root["x"], root["y"] = 0.0, 0.0
    for side, group in ((1, right), (-1, left)):
        inner = sum(k["tall"] for k in group) + 14.0 * max(0, len(group) - 1)
        y = root["h"] / 2 - inner / 2
        for k in group:
            lay(k, side, root["w"] + 56 if side > 0 else -56, y)
            y += k["tall"] + 14


def _box_of(n: dict) -> tuple[float, float, float, float]:
    return n["x"], n["y"], n["x"] + n["w"], n["y"] + n["h"]


def _exit(box: tuple, toward: list, gap: float = 5.0) -> list[float]:
    return wb._edge(box, (toward[0], toward[1]), gap)


def _seg_hits(a: list, b: list, box: tuple) -> bool:
    """Whether the segment A to B passes through BOX."""

    x0, y0, x1, y1 = box
    for k in range(1, 40):
        t = k / 40
        x, y = a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t
        if x0 < x < x1 and y0 < y < y1:
            return True
    return False


def _route(
    a: dict, b: dict, others: list[tuple], down: bool
) -> list[list[float]]:
    """A path from box A's edge to box B's that keeps off the OTHERS."""

    ab, bb = _box_of(a), _box_of(b)
    ac = [(ab[0] + ab[2]) / 2, (ab[1] + ab[3]) / 2]
    bc = [(bb[0] + bb[2]) / 2, (bb[1] + bb[3]) / 2]
    straight = [_exit(ab, bc), _exit(bb, ac)]
    grown = [(o[0] - 6, o[1] - 6, o[2] + 6, o[3] + 6) for o in others]
    if not any(_seg_hits(straight[0], straight[1], o) for o in grown):
        return straight
    if down:
        mid = bb[1] - 22
        bends = [
            [ac[0], ab[3] + 5],
            [ac[0], mid],
            [bc[0], mid],
            [bc[0], bb[1] - 5],
        ]
    else:
        mid = bb[0] - 26
        bends = [
            [ab[2] + 5, ac[1]],
            [mid, ac[1]],
            [mid, bc[1]],
            [bb[0] - 5, bc[1]],
        ]
    if not any(
        _seg_hits(p, q, o) for p, q in zip(bends, bends[1:]) for o in grown
    ):
        return bends
    # Round the outside of the whole drawing.
    edge = max(o[2] for o in others + [ab, bb]) + 24
    return [
        [ab[2] + 5, ac[1]],
        [edge, ac[1]],
        [edge, bc[1]],
        [bb[2] + 5, bc[1]],
    ]


def diagram(kind: str = "flowchart", nodes: Any = None, edges: Any = None,
            title: str = "", direction: str = "", near: Any = None,
            by: str = "flash") -> str:
    """A flowchart, mind map, tree, timeline, or boxes and arrows, laid out
    from NODES and EDGES (no coordinates), in free space."""

    kind = str(kind or "flowchart").strip().lower().replace(" ", "")
    kind = {
        "flow": "flowchart",
        "mindmap": "mind",
        "map": "mind",
        "graph": "boxes",
        "concept": "boxes",
        "org": "tree",
        "hierarchy": "tree",
    }.get(kind, kind)
    if kind not in ("flowchart", "mind", "tree", "timeline", "boxes"):
        raise wb.BoardError(f"No diagram {kind!r}: flowchart, mind, tree, "
                            "timeline or boxes.")
    items = _node_list(nodes)
    links = _edge_list(edges, items)
    if not items:
        raise wb.BoardError("A diagram needs nodes: the things in it.")
    with wb._lock:
        board = wb._load()
        board["open"] = True
        art = Art()
        if kind == "timeline":
            _timeline(art, items)
        else:
            for n in items:
                if not n["shape"]:
                    n["shape"] = (
                        "round" if kind in ("mind", "boxes") else "box"
                    )
                    if kind == "mind" and n is items[0]:
                        n["shape"] = "circle"
                _size(n, NODE_TEXT, NODE_WRAP)
            if kind == "mind":
                _mind(items, links)
                down = False
            else:
                down = (
                    direction
                    or (
                        "right"
                        if kind == "boxes" and len(items) <= 4
                        else "down"
                    )
                ).lower() not in ("right", "across")
                _layered(items, links, down, tree=(kind == "tree"))
            for k, n in enumerate(items):
                color = n["color"] if n["color"] in wb.COLORS else (
                    "blue" if k == 0 and kind in ("mind", "boxes") else "ink")
                n["piece"] = art.add(n["shape"], [SHAPES[n["shape"]](
                    n["x"], n["y"], n["w"], n["h"], _seed(n["key"], k))],
                    color, 1.7, shape=n["shape"], words=n["text"])
                lh = NODE_TEXT * 1.55
                top = n["y"] + n["h"] / 2 - lh * len(n["lines"]) / 2
                for j, ln in enumerate(n["lines"]):
                    lw = handwriting.width(ln, NODE_TEXT)
                    art.words(
                        ln,
                        n["x"] + (n["w"] - lw) / 2,
                        top + j * lh + NODE_TEXT * 1.18,
                        NODE_TEXT,
                        color if color != "ink" else "ink",
                        in_=n["piece"],
                    )
            boxes = [_box_of(n) for n in items]
            arrows = kind != "mind"
            for k, e in enumerate(links):
                a, b = e["a"], e["b"]
                others = [
                    _box_of(n) for n in items if n is not a and n is not b
                ]
                path = _route(a, b, others, down)
                strokes = [_line(path, _seed("edge", k), 0.8)]
                if arrows:
                    strokes += _head(path[-2], path[-1], _seed("head", k))
                piece = art.add(
                    "arrow" if arrows else "line",
                    strokes,
                    "gray",
                    1.5,
                    link_=(a["piece"], b["piece"]),
                    head=arrows,
                )
                if e["label"]:
                    _edge_label(art, e["label"], path, boxes, piece)
        if title:
            x0, y0, x1, _ = art.bounds()
            art.words(
                title, x0, y0 - 18, wb.SIZES["heading"], "clay", kind="heading"
            )
        group, made = place(art, near, by, kind)
        wb._save()
        nodes_said = ", ".join(f"{i['words']!r} {i['id']}" for i in made
                               if i.get("words"))
        clash = overlaps()
        said = f"Drew the {kind} as {group} {wb._where(made)}"
        if nodes_said:
            said += f"; boxes: {nodes_said}"
        if clash:
            said += f". It overlaps {_pairs(clash)}: move it with change"
        return said + "."


def _pairs(clash: list[tuple[str, str]]) -> str:
    return ", ".join(f"{a} and {b}" for a, b in clash[:6])


def _edge_label(art: Art, text: str, path: list, boxes: list, on: int) -> None:
    best = max(zip(path, path[1:]), key=lambda s: math.dist(s[0], s[1]))
    (ax, ay), (bx, by_) = best
    mx, my = (ax + bx) / 2, (ay + by_) / 2
    length = math.dist(best[0], best[1]) or 1
    nx, ny = -(by_ - ay) / length, (bx - ax) / length
    w = handwriting.width(text, SMALL)
    for side in (1, -1):
        cx, cy = mx + nx * 12 * side, my + ny * 12 * side
        x = cx - w / 2 if abs(nx) < 0.5 else (cx if nx * side > 0 else cx - w)
        box = (x, cy - SMALL, x + w, cy + 3)
        if not _hits(box, boxes, 3):
            break
    art.words(text, x, cy, SMALL, "gray", on_=on)


def _timeline(art: Art, items: list[dict]) -> None:
    size = NODE_TEXT
    width = max(
        150.0,
        *(
            min(220.0, handwriting.width(n["text"], size) * 0.6 + 40)
            for n in items
        ),
    )
    y = 40.0
    end = width * len(items)
    art.add(
        "arrow",
        [_line([[0, y], [end + 20, y]], _seed("axis"), 0.6)]
        + _head([end, y], [end + 20, y], _seed("axis-head")),
        "ink",
        1.7,
        head=True,
    )
    for k, n in enumerate(items):
        x = width * k + width / 2
        art.add(
            "line",
            [_line([[x, y - 7], [x, y + 7]], _seed("tick", k), 0.3)],
            "ink",
            1.6,
        )
        if n["when"]:
            ww = handwriting.width(n["when"], SMALL + 1)
            art.words(n["when"], x - ww / 2, y - 14, SMALL + 1, "clay")
        for j, ln in enumerate(_wrap(n["text"], size, width - 22)):
            lw = handwriting.width(ln, size)
            art.words(ln, x - lw / 2, y + 30 + j * size * 1.5, size)


# --- Graphs ------------------------------------------------------------------


def _nice(lo: float, hi: float, count: int = 5) -> list[float]:
    if hi <= lo:
        hi = lo + 1
    raw = (hi - lo) / count
    mag = 10 ** math.floor(math.log10(raw))
    step = next(m * mag for m in (1, 2, 2.5, 5, 10) if m * mag >= raw)
    start = math.floor(lo / step) * step
    ticks = []
    v = start
    while v <= hi + step * 0.001:
        ticks.append(round(v, 10))
        v += step
    if ticks[-1] < hi:
        ticks.append(round(ticks[-1] + step, 10))
    return ticks


def _num(v: float) -> str:
    if abs(v) >= 1000:
        return f"{v / 1000:g}k"
    return f"{v:g}"


_FUNCS = {
    name: getattr(math, name)
    for name in (
        "sin",
        "cos",
        "tan",
        "asin",
        "acos",
        "atan",
        "sinh",
        "cosh",
        "tanh",
        "sqrt",
        "log",
        "log10",
        "log2",
        "exp",
        "floor",
        "ceil",
    )
}
_FUNCS.update({"abs": abs, "ln": math.log, "pi": math.pi, "e": math.e})


def _formula(text: str):
    """A function of x from TEXT like "x^2 - 3*sin(x)", checked so that it
    can only do arithmetic."""

    src = str(text or "").replace("^", "**").strip()
    if "=" in src:
        src = src.split("=", 1)[1]
    tree = ast.parse(src, mode="eval")
    ok = (
        ast.Expression,
        ast.BinOp,
        ast.UnaryOp,
        ast.Constant,
        ast.Name,
        ast.Load,
        ast.Call,
        ast.Add,
        ast.Sub,
        ast.Mult,
        ast.Div,
        ast.Pow,
        ast.Mod,
        ast.USub,
        ast.UAdd,
        ast.FloorDiv,
    )
    for node in ast.walk(tree):
        if not isinstance(node, ok):
            raise wb.BoardError(
                f"Can't plot {text!r}: use x, numbers, + - * / ^ "
                "and functions like sin, sqrt, log."
            )
        if (
            isinstance(node, ast.Name)
            and node.id != "x"
            and node.id not in _FUNCS
        ):
            raise wb.BoardError(
                f"Can't plot {text!r}: {node.id!r} isn't x or a "
                "known function."
            )
        if isinstance(node, ast.Call) and not isinstance(node.func, ast.Name):
            raise wb.BoardError(f"Can't plot {text!r}.")
    code = compile(tree, "<formula>", "eval")

    def fn(x: float) -> float:
        # Only the nodes and names checked above are in CODE.
        return float(eval(  # nosec B307
            code, {"__builtins__": {}}, {**_FUNCS, "x": x}))

    return fn


def _series(series: Any, values: Any) -> list[dict]:
    out = []
    for k, raw in enumerate(series or []):
        if isinstance(raw, dict):
            vals = [float(v) for v in raw.get("values") or [] if _is_num(v)]
            out.append({"name": str(raw.get("name") or ""), "values": vals,
                        "color": str(raw.get("color") or "")})
        elif isinstance(raw, (list, tuple)):
            out.append(
                {
                    "name": "",
                    "values": [float(v) for v in raw if _is_num(v)],
                    "color": "",
                }
            )
    if values and not out:
        out.append(
            {
                "name": "",
                "values": [float(v) for v in values if _is_num(v)],
                "color": "",
            }
        )
    for k, s in enumerate(out):
        if s["color"] not in wb.COLORS:
            s["color"] = INKS[k % len(INKS)]
    return [s for s in out if s["values"]]


def _is_num(v: Any) -> bool:
    try:
        float(v)
        return True
    except (TypeError, ValueError):
        return False


def graph(
    kind: str = "line",
    labels: Any = None,
    series: Any = None,
    values: Any = None,
    fn: Any = None,
    x_min: Any = None,
    x_max: Any = None,
    title: str = "",
    x_label: str = "",
    y_label: str = "",
    near: Any = None,
    by: str = "flash",
) -> str:
    """A line, bar or pie chart, a scatter, or a plotted function, with
    axes, ticks and labels, in free space."""

    kind = str(kind or "line").strip().lower()
    kind = {
        "plot": "function",
        "fn": "function",
        "bars": "bar",
        "column": "bar",
        "donut": "pie",
    }.get(kind, kind)
    if kind not in ("line", "bar", "pie", "scatter", "function"):
        raise wb.BoardError(
            f"No graph {kind!r}: line, bar, pie, scatter or function."
        )
    labels = [str(v) for v in (labels or [])]
    with wb._lock:
        board = wb._load()
        board["open"] = True
        art = Art()
        top = 0.0
        if title:
            art.words(
                title,
                0,
                wb.SIZES["heading"],
                wb.SIZES["heading"],
                "clay",
                kind="heading",
            )
            top = wb.SIZES["heading"] + 18
        if kind == "pie":
            data = _series(series, values)
            if not data:
                raise wb.BoardError("A pie needs values.")
            _pie(art, data[0], labels, top)
        elif kind == "function":
            fns = [fn] if isinstance(fn, str) else list(fn or [])
            if not fns:
                raise wb.BoardError(
                    "Say the function to plot, like 'x^2 - 2'."
                )
            lo = float(x_min) if _is_num(x_min) else -10.0
            hi = float(x_max) if _is_num(x_max) else 10.0
            if hi <= lo:
                lo, hi = hi, lo + (lo - hi or 10)
            _plot(art, fns, lo, hi, top, x_label or "x", y_label or "y")
        else:
            data = _series(series, values)
            if not data:
                raise wb.BoardError(f"A {kind} chart needs values.")
            _chart(art, kind, data, labels, top, x_label, y_label)
        group, made = place(art, near, by, f"{kind} graph")
        wb._save()
        clash = overlaps()
        said = f"Drew the {kind} graph as {group} {wb._where(made)}"
        if clash:
            said += f". It overlaps {_pairs(clash)}: move it with change"
        return said + "."


PLOT_W, PLOT_H = 420.0, 230.0


def _axes(
    art: Art,
    x0: float,
    y0: float,
    ys: list[float],
    xs: Optional[list] = None,
    x_label: str = "",
    y_label: str = "",
    zero_y: Optional[float] = None,
) -> None:
    lo, hi = ys[0], ys[-1]
    to_y = lambda v: y0 + PLOT_H - (v - lo) / (hi - lo) * PLOT_H  # noqa: E731
    base = (
        to_y(zero_y)
        if zero_y is not None and lo <= zero_y <= hi
        else y0 + PLOT_H
    )
    art.add(
        "arrow",
        [_line([[x0, y0 + PLOT_H + 4], [x0, y0 - 14]], _seed("y"), 0.5)]
        + _head([x0, y0], [x0, y0 - 14], _seed("yh"), 8),
        "ink",
        1.6,
        head=True,
    )
    art.add(
        "arrow",
        [_line([[x0 - 4, base], [x0 + PLOT_W + 14, base]], _seed("x"), 0.5)]
        + _head([x0 + PLOT_W, base], [x0 + PLOT_W + 14, base], _seed("xh"), 8),
        "ink",
        1.6,
        head=True,
    )
    for v in ys:
        y = to_y(v)
        art.add(
            "line",
            [_line([[x0 - 5, y], [x0, y]], _seed("t", v), 0.2)],
            "ink",
            1.2,
        )
        t = _num(v)
        art.words(
            t,
            x0 - 9 - handwriting.width(t, SMALL),
            y + SMALL / 2,
            SMALL,
            "gray",
        )
    if xs:
        for x, t in xs:
            art.add(
                "line",
                [_line([[x, base], [x, base + 5]], _seed("u", x), 0.2)],
                "ink",
                1.2,
            )
            t = str(t)
            lines = _wrap(t, SMALL, 80)
            for j, ln in enumerate(lines[:2]):
                art.words(ln, x - handwriting.width(ln, SMALL) / 2,
                          y0 + PLOT_H + 20 + j * SMALL * 1.4, SMALL, "gray")
    if x_label:
        art.words(x_label, x0 + PLOT_W - handwriting.width(x_label, SMALL + 1),
                  y0 + PLOT_H + 48, SMALL + 1)
    if y_label:
        art.words(y_label, x0 + 8, y0 - 6, SMALL + 1)


def _chart(
    art: Art,
    kind: str,
    data: list[dict],
    labels: list[str],
    top: float,
    x_label: str,
    y_label: str,
) -> None:
    count = max(len(s["values"]) for s in data)
    every = [v for s in data for v in s["values"]]
    lo = min(0.0, min(every))
    ticks = _nice(lo, max(every) if max(every) > lo else lo + 1)
    x0, y0 = 48.0, top + 18
    to_y = lambda v: (  # noqa: E731
        y0 + PLOT_H - (v - ticks[0]) / (ticks[-1] - ticks[0]) * PLOT_H
    )
    slot = PLOT_W / max(1, count)
    xs = [(x0 + slot * (k + 0.5), labels[k] if k < len(labels) else str(k + 1))
          for k in range(count)]
    _axes(art, x0, y0, ticks, xs, x_label, y_label, zero_y=0.0)
    if kind == "bar":
        bw = slot * 0.7 / len(data)
        for j, s in enumerate(data):
            for k, v in enumerate(s["values"]):
                left = x0 + slot * k + slot * 0.15 + bw * j
                y_top, y_base = sorted((to_y(v), to_y(max(0.0, ticks[0]))))
                art.add("box", [_rect(left, y_top, bw - 3, y_base - y_top,
                                      _seed("bar", j, k))], s["color"], 1.6)
                fill = _scribble(
                    left + 3,
                    y_top + 3,
                    bw - 9,
                    y_base - y_top - 6,
                    _seed("fill", j, k),
                )
                if fill:
                    piece = art.add("highlight", [fill], s["color"], 2.2)
                    art.pieces[piece]["meta"]["alpha"] = 0.35
    else:
        for j, s in enumerate(data):
            pts = [
                [x0 + slot * (k + 0.5), to_y(v)]
                for k, v in enumerate(s["values"])
            ]
            if kind == "line" and len(pts) > 1:
                art.add(
                    "line", [_line(pts, _seed("ln", j), 0.5)], s["color"], 2.0
                )
            for k, p in enumerate(pts):
                art.add(
                    "circle",
                    [wb._circle(p[0], p[1], 3.0, _seed("pt", j, k))],
                    s["color"],
                    1.8,
                )
    _legend(art, data, x0 + PLOT_W, y0)


def _scribble(x: float, y: float, w: float, h: float, seed: int) -> list:
    """A hand's colouring-in of a box: a zigzag from top to bottom."""

    if w < 3 or h < 3:
        return []
    rnd = random.Random(seed)
    pts, yy, side = [], y, 0
    while yy <= y + h:
        pts.append([x + (w if side else 0) + rnd.uniform(-1, 1), yy])
        yy += 5.5
        side ^= 1
    return [[round(a, 1), round(b, 1)] for a, b in pts]


def _legend(art: Art, data: list[dict], right: float, top: float) -> None:
    if len(data) < 2 and not data[0]["name"]:
        return
    named = [s for s in data if s["name"]]
    if not named:
        return
    widest = max(handwriting.width(s["name"], SMALL) for s in named)
    x = right - widest - 30
    for k, s in enumerate(named):
        y = top + k * (SMALL + 8)
        art.add(
            "line",
            [_line([[x, y - 4], [x + 18, y - 4]], _seed("lg", k), 0.2)],
            s["color"],
            2.4,
        )
        art.words(s["name"], x + 24, y, SMALL, s["color"])


def _pie(art: Art, data: dict, labels: list[str], top: float) -> None:
    vals = [max(0.0, v) for v in data["values"]]
    total = sum(vals) or 1.0
    r = 100.0
    cx, cy = 150.0, top + r + 20
    art.add("circle", [wb._circle(cx, cy, r, _seed("pie"))], "ink", 1.8)
    angle = -math.pi / 2
    for k, v in enumerate(vals):
        sweep = 2 * math.pi * v / total
        color = INKS[k % len(INKS)]
        arc = [
            [
                cx + (r - 5) * math.cos(angle + sweep * t / 16),
                cy + (r - 5) * math.sin(angle + sweep * t / 16),
            ]
            for t in range(17)
        ]
        art.add("arc", [_line(arc, _seed("arc", k), 0.2)], color, 3.2)
        art.add("line", [_line([[cx, cy], [cx + r * math.cos(angle),
                                           cy + r * math.sin(angle)]],
                               _seed("rad", k), 0.3)], "ink", 1.4)
        mid = angle + sweep / 2
        name = labels[k] if k < len(labels) else f"#{k + 1}"
        text = f"{name} {v / total * 100:.0f}%"
        lx, ly = cx + (r + 16) * math.cos(mid), cy + (r + 16) * math.sin(mid)
        w = handwriting.width(text, SMALL + 1)
        art.words(text, lx - w if math.cos(mid) < -0.1 else
                  (lx - w / 2 if abs(math.cos(mid)) <= 0.1 else lx),
                  ly + SMALL / 2, SMALL + 1, color)
        angle += sweep


def _plot(art: Art, fns: list, lo: float, hi: float, top: float,
          x_label: str, y_label: str) -> None:
    curves = []
    for text in fns:
        f = _formula(text)
        pts = []
        for k in range(161):
            x = lo + (hi - lo) * k / 160
            try:
                y = f(x)
            except (ValueError, ZeroDivisionError, OverflowError):
                y = float("nan")
            pts.append((x, y))
        curves.append((str(text), pts))
    ys = sorted(y for _, pts in curves for _, y in pts if math.isfinite(y))
    if not ys:
        raise wb.BoardError("That function has no values to plot there.")
    # Leave out the far ends of a curve that shoots off (like tan or 1/x).
    cut = len(ys) // 50
    y_lo, y_hi = ys[cut], ys[-1 - cut]
    if y_hi - y_lo < 1e-9:
        y_lo, y_hi = y_lo - 1, y_hi + 1
    ticks = _nice(y_lo, y_hi)
    x0, y0 = 48.0, top + 18
    to_x = lambda v: x0 + (v - lo) / (hi - lo) * PLOT_W  # noqa: E731
    to_y = lambda v: (  # noqa: E731
        y0 + PLOT_H - (v - ticks[0]) / (ticks[-1] - ticks[0]) * PLOT_H
    )
    xt = _nice(lo, hi)
    xs = [(to_x(v), _num(v)) for v in xt if lo <= v <= hi]
    _axes(art, x0, y0, ticks, xs, x_label, y_label,
          zero_y=0.0 if ticks[0] <= 0 <= ticks[-1] else None)
    for j, (text, pts) in enumerate(curves):
        color = INKS[j % len(INKS)]
        run: list = []
        strokes = []
        for x, y in pts:
            if math.isfinite(y) and ticks[0] <= y <= ticks[-1]:
                run.append([to_x(x), to_y(y)])
            elif run:
                strokes.append(run)
                run = []
        if run:
            strokes.append(run)
        drawn = [
            _line(s, _seed("fn", j, n), 0.25)
            for n, s in enumerate(strokes)
            if len(s) > 1
        ]
        if drawn:
            art.add("path", drawn, color, 2.0)
    if len(curves) > 1 or fns:
        _legend(
            art,
            [
                {
                    "name": f"y = {t}",
                    "color": INKS[j % len(INKS)],
                    "values": [1],
                }
                for j, (t, _) in enumerate(curves)
            ],
            x0 + PLOT_W,
            y0,
        )


# --- Sketches ----------------------------------------------------------------


def _preset(name: str) -> list[list[list[float]]]:
    """A simple drawing in a 100 by 100 frame."""

    name = name.lower()
    ring = lambda cx, cy, r, n=24: [[cx + r * math.cos(2 * math.pi * k / n),  # noqa: E731
                                     cy + r * math.sin(2 * math.pi * k / n)]
                                    for k in range(n + 1)]
    if name == "star":
        return [
            [
                [
                    50
                    + (48 if k % 2 == 0 else 20)
                    * math.cos(-math.pi / 2 + k * math.pi / 5),
                    52
                    + (48 if k % 2 == 0 else 20)
                    * math.sin(-math.pi / 2 + k * math.pi / 5),
                ]
                for k in range(11)
            ]
        ]
    if name == "heart":
        pts = []
        for k in range(41):
            t = 2 * math.pi * k / 40
            pts.append([50 + 3 * 16 * math.sin(t) ** 3,
                        45 - 3 * (13 * math.cos(t) - 5 * math.cos(2 * t)
                                  - 2 * math.cos(3 * t) - math.cos(4 * t))])
        return [pts]
    if name == "triangle":
        return [[[50, 5], [95, 90], [5, 90], [50, 5]]]
    if name == "cloud":
        pts = []
        for cx, cy, r, a0, a1 in (
            (25, 60, 20, 90, 270),
            (45, 38, 24, 180, 330),
            (72, 45, 22, 230, 380),
            (80, 68, 16, 290, 450),
        ):
            for k in range(9):
                a = math.radians(a0 + (a1 - a0) * k / 8)
                pts.append([cx + r * math.cos(a), cy + r * math.sin(a)])
        pts.append(pts[0])
        return [pts]
    if name in ("person", "stick figure", "figure"):
        return [
            ring(50, 15, 12),
            [[50, 27], [50, 65]],
            [[50, 38], [28, 52]],
            [[50, 38], [72, 52]],
            [[50, 65], [32, 96]],
            [[50, 65], [68, 96]],
        ]
    if name == "house":
        return [
            [[12, 45], [50, 10], [88, 45]],
            [[20, 40], [20, 95], [80, 95], [80, 40]],
            [[42, 95], [42, 68], [58, 68], [58, 95]],
        ]
    if name == "sun":
        rays = [[[50 + 30 * math.cos(a), 50 + 30 * math.sin(a)],
                 [50 + 46 * math.cos(a), 50 + 46 * math.sin(a)]]
                for a in (k * math.pi / 4 for k in range(8))]
        return [ring(50, 50, 20)] + rays
    if name in ("check", "tick"):
        return [[[10, 55], [38, 85], [92, 15]]]
    if name in ("cross", "x"):
        return [[[12, 12], [88, 88]], [[88, 12], [12, 88]]]
    if name in ("lightning", "bolt"):
        return [
            [
                [58, 2],
                [22, 55],
                [50, 55],
                [38, 98],
                [80, 38],
                [52, 38],
                [58, 2],
            ]
        ]
    if name in ("smile", "smiley", "face"):
        mouth = [[50 + 24 * math.cos(a), 52 + 24 * math.sin(a)]
                 for a in (math.radians(20 + 140 * k / 10) for k in range(11))]
        return [
            ring(50, 50, 46),
            ring(35, 38, 4, 10),
            ring(65, 38, 4, 10),
            mouth,
        ]
    if name in ("arrow", "right arrow"):
        return [[[5, 50], [90, 50]], [[68, 30], [92, 50], [68, 70]]]
    raise wb.BoardError(
        f"No sketch {name!r}: star, heart, triangle, cloud, person, "
        "house, sun, check, cross, lightning, smile or arrow; or give "
        "strokes."
    )


def sketch(
    shape: str = "",
    strokes: Any = None,
    w: Any = None,
    label: str = "",
    color: str = "ink",
    near: Any = None,
    by: str = "flash",
    parts: Any = None,
    x: Any = None,
    y: Any = None,
) -> str:
    """A freehand drawing: a simple named one, STROKES (lists of [x, y]
    in any units, scaled to W wide), or PARTS, a drawing of as many shapes
    and paths as it needs, each its own item and named if given a name.
    It goes in free space, or with its top left at X, Y exactly."""

    at = (float(x), float(y)) if _is_num(x) and _is_num(y) else None
    color = color if color in wb.COLORS else "ink"
    if parts:
        if not isinstance(parts, list):
            raise wb.BoardError("parts is a list of shapes.")
        with wb._lock:
            board = wb._load()
            board["open"] = True
            art = _drawing(parts, w, color, label)
            group, made = place(art, near, by, "drawing", at=at)
            wb._save()
            named = [f"{i['name']} {i['id']}" for i in made if i.get("name")]
            said = f"Drew it as {group} {wb._where(made)}, {len(made)} items"
            if named:
                said += ". Parts: " + ", ".join(named[:24])
            clash = [
                p
                for p in overlaps()
                if p[0] in _ids(made) or p[1] in _ids(made)
            ]
            if clash:
                said += f". It overlaps {_pairs(clash)}"
            return said + "."

    raw = []
    for st in strokes or []:
        pts = [
            [float(p[0]), float(p[1])]
            for p in st
            if isinstance(p, (list, tuple))
            and len(p) >= 2
            and _is_num(p[0])
            and _is_num(p[1])
        ]
        if len(pts) >= 2:
            raw.append(pts)
    if not raw:
        if not shape:
            raise wb.BoardError(
                "Name a sketch (like star or house) or give strokes."
            )
        raw = _preset(shape)
    xs = [p[0] for st in raw for p in st]
    ys = [p[1] for st in raw for p in st]
    span = max(max(xs) - min(xs), max(ys) - min(ys), 1.0)
    size = float(w) if _is_num(w) else 120.0
    k = max(20.0, min(600.0, size)) / span
    with wb._lock:
        board = wb._load()
        board["open"] = True
        art = Art()
        drawn = [
            _line(
                [[(p[0] - min(xs)) * k, (p[1] - min(ys)) * k] for p in st],
                _seed("sk", n, shape),
                0.7,
            )
            for n, st in enumerate(raw)
        ]
        art.add("sketch", drawn, color, 1.9)
        if label:
            x0, _, x1, y1 = art.bounds()
            lw = handwriting.width(label, NODE_TEXT)
            art.words(label, (x0 + x1) / 2 - lw / 2, y1 + 24, NODE_TEXT, color)
        group, made = place(art, near, by, "sketch", at=at)
        wb._save()
        return f"Drew the sketch as {group} {wb._where(made)}."


# --- Words inside a shape ----------------------------------------------------


ROUND = ("circle", "ellipse", "round", "oval", "arc")


def _is_round(items: list[dict]) -> bool:
    return len(items) == 1 and (items[0].get("shape") in ROUND
                                or items[0].get("kind") == "circle")


def fit(
    text: str, box: tuple, round_: bool = False, size: Optional[float] = None
) -> tuple[list[tuple[str, float, float]], float]:
    """TEXT laid out in the middle of BOX (left, top, right, bottom),
    wrapped to its width and made smaller until it fits: each line with
    the x and baseline it starts at, and the size used. A round shape
    keeps the words to the square inside it."""

    x0, y0, x1, y1 = box
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    w, h = x1 - x0, y1 - y0
    if round_:
        w, h = w * 0.7, h * 0.7
    w, h = max(8.0, w - 8), max(6.0, h - 6)
    size = float(size) if _is_num(size) else wb.SIZES["text"]
    size = max(4.0, min(size, h / 1.35))
    while True:
        lines = handwriting.wrap(text, size, w) or [text]
        tw = max(handwriting.width(ln, size) for ln in lines)
        th = len(lines) * size * 1.4
        if (tw <= w and th <= h) or size <= 4.0:
            break
        size = max(4.0, size * 0.9)
    top = cy - th / 2
    out = []
    for j, ln in enumerate(lines):
        lw = handwriting.width(ln, size)
        out.append((ln, cx - lw / 2, top + j * size * 1.4 + size * 1.1))
    return out, size


def words_inside(target: list[dict], text: str, color: str = "ink",
                 by: str = "flash", size: Optional[float] = None,
                 group: Optional[str] = None) -> tuple[list[dict], float]:
    """TEXT written in the middle of TARGET (a shape, a drawing's part or
    a whole drawing), sized to fit. The words ride along when it moves."""

    text = handwriting.plain(str(text or "").strip())
    if not text:
        raise wb.BoardError("Nothing to write.")
    laid, used = fit(text, wb.bounds(target), _is_round(target), size)
    made = []
    for ln, x, y in laid:
        strokes, _ = handwriting.write(ln, x, y, used, wb._seed(ln))
        item = wb._add("label", strokes, by=by, text=ln, color=color,
                       pen=1.4 if used >= 11 else 1.1)
        item["base"] = [round(x, 1), round(y, 1), round(used, 2)]
        if len(target) == 1:
            item["inside"] = target[0]["id"]
        if group:
            item["group"] = group
        made.append(item)
    return made, used


# --- Drawings built from parts -----------------------------------------------


def _curve(points: list, closed: bool = False) -> list[list[float]]:
    """A smooth curve through POINTS."""

    pts = list(points) + (
        [points[0], points[1], points[2]] if closed and len(points) > 2 else []
    )
    if len(pts) < 3:
        return [list(p) for p in pts]
    ext = [pts[0]] + pts + [pts[-1]]
    out = []
    for i in range(1, len(ext) - 2):
        p0, p1, p2, p3 = ext[i - 1], ext[i], ext[i + 1], ext[i + 2]
        for k in range(8):
            t = k / 8
            out.append(
                [
                    0.5
                    * (
                        (2 * p1[j])
                        + (-p0[j] + p2[j]) * t
                        + (2 * p0[j] - 5 * p1[j] + 4 * p2[j] - p3[j]) * t * t
                        + (-p0[j] + 3 * p1[j] - 3 * p2[j] + p3[j]) * t**3
                    )
                    for j in (0, 1)
                ]
            )
    out.append(list(pts[-2] if closed else pts[-1]))
    return out


def _arc(cx: float, cy: float, rx: float, ry: float, a0: float, a1: float
         ) -> list[list[float]]:
    steps = max(6, int(abs(a1 - a0) / 8))
    return [[cx + rx * math.cos(math.radians(a0 + (a1 - a0) * k / steps)),
             cy + ry * math.sin(math.radians(a0 + (a1 - a0) * k / steps))]
            for k in range(steps + 1)]


def _part_shape(part: dict) -> tuple[str, list[list[list[float]]]]:
    """A part's shape and its outline in the drawing's own units: one or
    more lists of [x, y]."""

    shape = (
        str(part.get("shape") or part.get("kind") or "path").strip().lower()
    )
    shape = {
        "rect": "box",
        "rectangle": "box",
        "square": "box",
        "oval": "ellipse",
        "polyline": "path",
        "triangle": "polygon",
        "ring": "circle",
        "dot": "circle",
    }.get(shape, shape)
    num = lambda k, d=0.0: float(part[k]) if _is_num(part.get(k)) else d  # noqa: E731
    pts = [[float(p[0]), float(p[1])] for p in part.get("points") or []
           if isinstance(p, (list, tuple)) and len(p) >= 2
           and _is_num(p[0]) and _is_num(p[1])]
    closed = bool(part.get("closed"))
    if shape in ("box", "round"):
        x, y, w, h = num("x"), num("y"), num("w", 40), num("h", 30)
        if shape == "round":
            r = min(h / 3, w / 4)
            path = []
            for cx, cy, a0 in (
                (x + w - r, y + r, -90),
                (x + w - r, y + h - r, 0),
                (x + r, y + h - r, 90),
                (x + r, y + r, 180),
            ):
                path += _arc(cx, cy, r, r, a0, a0 + 90)
            return shape, [path + [path[0]]]
        return shape, [
            [[x, y], [x + w, y], [x + w, y + h], [x, y + h], [x, y]]
        ]
    if shape in ("circle", "ellipse", "arc"):
        cx, cy = num("x"), num("y")
        rx = num("r", 20) if not _is_num(part.get("w")) else num("w") / 2
        ry = num("r", 20) if not _is_num(part.get("h")) else num("h") / 2
        if shape == "arc":
            return shape, [
                _arc(cx, cy, rx, ry, num("from", 0), num("to", 180))
            ]
        return shape, [_arc(cx, cy, rx, ry, 0, 360)]
    if len(pts) < 2:
        raise wb.BoardError(
            f"The part {part.get('name') or shape!r} needs points "
            "[[x, y], ...], or x, y with w, h or r."
        )
    if shape == "curve":
        return shape, [_curve(pts, closed)]
    if shape == "polygon" or closed:
        return shape, [pts + [pts[0]]]
    if shape in ("line", "arrow", "path"):
        return shape, [pts]
    raise wb.BoardError(f"No part shape {shape!r}: line, arrow, path, curve, "
                        "polygon, box, round, circle, ellipse or arc.")


def _drawing(parts: list, w: Any, color: str, label: str) -> Art:
    """An Art of PARTS, each its own piece, sized to W wide."""

    built = []
    for n, part in enumerate(parts):
        if not isinstance(part, dict):
            raise wb.BoardError("Each part is an object: {name, shape, points "
                                "or x, y, w, h, r, color, text}.")
        shape, outline = _part_shape(part)
        built.append((part, shape, outline))
    xs = [p[0] for _, _, o in built for st in o for p in st]
    ys = [p[1] for _, _, o in built for st in o for p in st]
    span = max(max(xs) - min(xs), max(ys) - min(ys), 1.0)
    size = float(w) if _is_num(w) else 260.0
    k = max(30.0, min(700.0, size)) / span
    ox, oy = min(xs), min(ys)
    art = Art()
    for n, (part, shape, outline) in enumerate(built):
        ink = str(part.get("color") or color)
        ink = ink if ink in wb.COLORS else "ink"
        pen = float(part["width"]) if _is_num(part.get("width")) else 1.9
        strokes = [_line([[(p[0] - ox) * k, (p[1] - oy) * k] for p in st],
                         _seed("part", n, part.get("name"), shape), 0.6)
                   for st in outline]
        if shape == "arrow":
            a, b = strokes[0][-2], strokes[0][-1]
            strokes += _head(a, b, _seed("parth", n))
        meta = {"shape": shape}
        if part.get("name"):
            meta["name"] = str(part["name"]).strip().lower()[:40]
        at = art.add(
            shape if shape in ("line", "arrow", "box", "circle") else "part",
            strokes,
            ink,
            max(0.6, min(8.0, pen)),
            **meta,
        )
        words = str(part.get("text") or part.get("label") or "").strip()
        if words:
            box = (
                min(p[0] for st in strokes for p in st),
                min(p[1] for st in strokes for p in st),
                max(p[0] for st in strokes for p in st),
                max(p[1] for st in strokes for p in st),
            )
            laid, used = fit(handwriting.plain(words), box, shape in ROUND)
            for ln, lx, ly in laid:
                art.words(ln, lx, ly, used, ink, inside_=at)
    if label:
        x0, _, x1, y1 = art.bounds()
        lw = handwriting.width(label, NODE_TEXT)
        art.words(label, (x0 + x1) / 2 - lw / 2, y1 + 24, NODE_TEXT, color)
    return art


# --- Changing what is there --------------------------------------------------


def _ids(items: list[dict]) -> set:
    return {i["id"] for i in items}


def _with_parts(found: list[dict]) -> list[dict]:
    """FOUND plus what rides with it: a box's words, an arrow's label,
    a title's underline, a line's continuation."""

    items = wb._load()["items"]
    ids = _ids(found)
    grew = True
    while grew:
        grew = False
        for i in items:
            if i["id"] in ids:
                continue
            if (
                i.get("in") in ids
                or i.get("on") in ids
                or i.get("under") in ids
                or i.get("inside") in ids
            ):
                ids.add(i["id"])
                grew = True
    out = [i for i in items if i["id"] in ids]
    # A wrapped line's other lines.
    for item in list(out):
        k = items.index(item)
        for later in items[k + 1:]:
            if not later.get("cont"):
                break
            if later["id"] not in ids:
                ids.add(later["id"])
                out.append(later)
    return out


def _move(items: list[dict], dx: float, dy: float) -> None:
    for item in items:
        item["strokes"] = [
            [[round(p[0] + dx, 1), round(p[1] + dy, 1)] for p in st]
            for st in item["strokes"]
        ]
        if item.get("base"):
            item["base"] = [round(item["base"][0] + dx, 1),
                            round(item["base"][1] + dy, 1), item["base"][2]]
        wb._touch(item)


def _scale(items: list[dict], k: float, ox: float, oy: float) -> None:
    for item in items:
        item["strokes"] = [
            [
                [
                    round(ox + (p[0] - ox) * k, 1),
                    round(oy + (p[1] - oy) * k, 1),
                ]
                for p in st
            ]
            for st in item["strokes"]
        ]
        if item.get("base"):
            bx, by_, size = item["base"]
            item["base"] = [
                round(ox + (bx - ox) * k, 1),
                round(oy + (by_ - oy) * k, 1),
                round(size * k, 2),
            ]
        wb._touch(item)


def _reroute(moved: set) -> None:
    """Arrows and lines tied to boxes that moved or changed size, drawn
    again from edge to edge, their labels brought along."""

    items = wb._load()["items"]
    by_id = {i["id"]: i for i in items}
    for item in items:
        link = item.get("link")
        if not link or item["id"] in moved:
            continue
        if not (link[0] in moved or link[1] in moved):
            continue
        a, b = by_id.get(link[0]), by_id.get(link[1])
        if a is None or b is None:
            continue
        ab, bb = wb.bounds([a]), wb.bounds([b])
        ac = ((ab[0] + ab[2]) / 2, (ab[1] + ab[3]) / 2)
        bc = ((bb[0] + bb[2]) / 2, (bb[1] + bb[3]) / 2)
        path = [wb._edge(ab, bc, 5), wb._edge(bb, ac, 5)]
        old = wb.bounds([item])
        strokes = [_line(path, _seed("re", item["id"]), 0.8)]
        if item.get("head", item.get("kind") == "arrow"):
            strokes += _head(path[0], path[1], _seed("reh", item["id"]))
        item["strokes"] = strokes
        wb._touch(item)
        new = wb.bounds([item])
        for label in items:
            if label.get("on") == item["id"]:
                _move([label], (new[0] + new[2] - old[0] - old[2]) / 2,
                      (new[1] + new[3] - old[1] - old[3]) / 2)


def _shift_below(y: float, dy: float, x0: float, x1: float, skip: set) -> None:
    """Move down by DY what starts at or below Y in the column X0 to X1."""

    if abs(dy) < 0.5:
        return
    items = wb._load()["items"]
    below = [i for i in items if i["id"] not in skip and i.get("strokes")
             and wb.bounds([i])[1] >= y - 1
             and wb.bounds([i])[0] < x1 and wb.bounds([i])[2] > x0]
    _move(below, 0, dy)
    board = wb._load()
    board["cursor"]["y"] = board["cursor"]["y"] + dy


def _rewrite(item: dict, text: str) -> list[dict]:
    """ITEM's words changed to TEXT where they are, in the same hand and
    size; a box they sit in grows to hold them, and a long line wraps,
    moving what is under it down."""

    board = wb._load()
    items = board["items"]
    text = handwriting.plain(str(text or "").strip())
    if not text:
        raise wb.BoardError("Say the new words.")
    old = wb.bounds([item])
    base = item.get("base") or [
        old[0],
        old[1] + float(wb.SIZES.get(item.get("kind"), wb.SIZES["text"])),
        float(wb.SIZES.get(item.get("kind"), wb.SIZES["text"])),
    ]
    x, y, size = base
    dots = item["strokes"][: int(item.get("dot", 0))]
    # The line and the lines it wrapped onto go; the new words take their
    # place.
    k = items.index(item)
    gone = []
    for later in items[k + 1:]:
        if not later.get("cont"):
            break
        gone.append(later)
    old_all = wb.bounds([item] + gone)
    for g in gone:
        items.remove(g)
    box = next((i for i in items if i["id"] == item.get("in")), None)
    if box is not None:
        return _rewrite_in_box(item, box, text, size)
    left, room = wb._room()
    lines = handwriting.wrap(text, size, max(60.0, left + room - x))
    strokes, end = handwriting.write(lines[0], x, y, size, wb._seed(lines[0]))
    item["strokes"] = dots + strokes
    item["text"] = lines[0]
    item["at"] = round(__import__("time").time(), 2)
    wb._touch(item)
    made = [item]
    at = items.index(item)
    for n, ln in enumerate(lines[1:], 1):
        yy = y + n * size * 1.8
        st, _ = handwriting.write(ln, x, yy, size, wb._seed(ln))
        extra = wb._add(item.get("kind", "text"), st, text=ln,
                        color=item.get("color", "ink"), pen=item.get("w", 1.4))
        items.remove(extra)
        at += 1
        items.insert(at, extra)
        extra["cont"] = True
        extra["base"] = [x, round(yy, 1), size]
        for key in ("group", "part"):
            if key in item:
                extra[key] = item[key]
        made.append(extra)
    new = wb.bounds(made)
    # By whole lines, so a line that takes as many as before moves nothing.
    _shift_below(
        old_all[3] + 1,
        (len(made) - 1 - len(gone)) * size * 1.8,
        old_all[0],
        max(old_all[2], new[2]),
        _ids(made) | {i["id"] for i in items if i.get("under") == item["id"]},
    )
    for under in items:
        if under.get("under") == item["id"]:
            under["strokes"] = [
                handwriting.line(
                    [[x - 2, y + 7], [end + 6, y + 9]], wb._seed(text) + 7, 0.8
                )
            ]
            wb._touch(under)
    if item.get("kind") == "title":
        board["title"] = text[:80]
    return made


def _rewrite_in_box(
    item: dict, box: dict, text: str, size: float
) -> list[dict]:
    items = wb._load()["items"]
    inside = [i for i in items if i.get("in") == box["id"]]
    for i in inside:
        if i is not item:
            items.remove(i)
    bx0, by0, bx1, by1 = wb.bounds([box])
    lines = _wrap(text, size, NODE_WRAP)
    tw = max(handwriting.width(ln, size) for ln in lines)
    need_w, need_h = tw + 30, len(lines) * size * 1.55 + 22
    shape = box.get("shape", "box")
    if shape == "diamond":
        need_w, need_h = need_w * 1.45, need_h * 1.55
    elif shape == "circle":
        need_w, need_h = need_w * 1.3, need_h * 1.35
    w, h = max(bx1 - bx0, need_w), max(by1 - by0, need_h)
    cx, cy = (bx0 + bx1) / 2, (by0 + by1) / 2
    if (w, h) != (bx1 - bx0, by1 - by0):
        box["strokes"] = [
            SHAPES.get(shape, _rect)(
                cx - w / 2, cy - h / 2, w, h, _seed(box["id"], text)
            )
        ]
        wb._touch(box)
    box["words"] = text
    wb._touch(box)
    lh = size * 1.55
    top = cy - lh * len(lines) / 2
    made = []
    at = items.index(item)
    for j, ln in enumerate(lines):
        lw = handwriting.width(ln, size)
        x, y = cx - lw / 2, top + j * lh + size * 1.18
        strokes, _ = handwriting.write(ln, x, y, size, wb._seed(ln))
        if j == 0:
            target = item
            target["strokes"], target["text"] = strokes, ln
            target["at"] = round(__import__("time").time(), 2)
            wb._touch(target)
        else:
            target = wb._add(
                "label",
                strokes,
                text=ln,
                color=item.get("color", "ink"),
                pen=item.get("w", 1.4),
            )
            items.remove(target)
            at += 1
            items.insert(at, target)
            target["in"] = box["id"]
            if "group" in item:
                target["group"] = item["group"]
        target["base"] = [round(x, 1), round(y, 1), size]
        made.append(target)
    _reroute({box["id"]})
    return made


def change(what: Any, text: Any = None, color: Any = None, width: Any = None,
           dx: Any = None, dy: Any = None, x: Any = None, y: Any = None,
           scale: Any = None, near: Any = None, by: str = "flash",
           inside: Any = None, points: Any = None) -> str:
    """Change what is on the board where it is: new words (one line, a
    whole piece of writing, or the words inside a shape), a line or arrow
    drawn again through new POINTS, a color, a pen width, a move (by DX,
    DY, to X, Y, beside NEAR, or into the middle of INSIDE, made smaller
    to fit), or a size. Each keeps its id and its place."""

    with wb._lock:
        board = wb._load()
        found = wb._targets(what)
        said = []
        if text not in (None, ""):
            items = board["items"]
            texts = [i for i in found if i.get("text")]
            for shape in found:
                if shape.get("words") and not texts:
                    texts = [
                        next(i for i in items if i.get("in") == shape["id"])
                    ]
            # A shape or part with words written inside it: those words.
            if not texts and len(found) == 1:
                texts = [
                    i
                    for i in items
                    if i.get("inside") == found[0]["id"] and i.get("text")
                ]
            texts = [t for t in texts if not t.get("cont")] or texts
            holder = {t.get("inside") for t in texts}
            if texts and len(holder) == 1 and None not in holder:
                # Words inside a shape: all of them, written again to fit.
                target = [i for i in items if i["id"] == texts[0]["inside"]]
                every = [
                    i
                    for i in items
                    if i.get("inside") == target[0]["id"] and i.get("text")
                ]
                at = items.index(every[0])
                keep = {
                    k: every[0][k] for k in ("group", "part") if k in every[0]
                }
                size = (every[0].get("base") or [0, 0, None])[2]
                ink = every[0].get("color", "ink")
                for i in every:
                    items.remove(i)
                made, used = words_inside(target, str(text), ink, by, size)
                for n, m in enumerate(made):
                    items.remove(m)
                    items.insert(at + n, m)
                    m.update(keep)
                said.append(f"rewrote the words inside {target[0]['id']} as "
                            f"{str(text)!r} {wb._where(made)}")
                found = [
                    i for i in items if i in found or i in made or i in target
                ]
            else:
                if (
                    len(texts) > 1
                    and len({t.get("group") for t in texts}) == 1
                    and not any(t.get("in") for t in texts)
                ):
                    # Several lines of one piece of writing: the new words
                    # take the first line's place, the rest go.
                    for t in texts[1:]:
                        items.remove(t)
                    texts = texts[:1]
                if len(texts) != 1:
                    raise wb.BoardError(
                        "New words go on one piece of writing or "
                        "label at a time: name its id (like i4)."
                    )
                made = _rewrite(texts[0], str(text))
                said.append(
                    f"rewrote {texts[0]['id']} as {str(text)!r} "
                    f"{wb._where(made)}"
                )
                found = [
                    i for i in wb._load()["items"] if i in found or i in made
                ]
        if points not in (None, "", []):
            given = [[float(p[0]), float(p[1])] for p in points
                     if isinstance(p, (list, tuple)) and len(p) >= 2
                     and _is_num(p[0]) and _is_num(p[1])]
            lines = [i for i in found if not i.get("text")]
            if len(lines) != 1 or len(given) < 2:
                raise wb.BoardError(
                    "New points redraw one line, arrow or path: "
                    "name it by id and give [[x, y], [x, y], ...]."
                )
            line = lines[0]
            strokes = [_line(given, _seed("redo", line["id"], given), 0.8)]
            if (
                line.get("kind") == "arrow"
                or line.get("head")
                or line.get("shape") == "arrow"
            ):
                strokes += _head(
                    given[-2], given[-1], _seed("redoh", line["id"])
                )
            line["strokes"] = strokes
            line.pop("link", None)
            wb._touch(line)
            said.append(
                f"drew {line['id']} again through the new points "
                f"{wb._where([line])}"
            )
        parts = _with_parts(found)
        if color not in (None, ""):
            if str(color) not in wb.COLORS:
                raise wb.BoardError(f"Colors: {', '.join(wb.COLORS)}.")
            for i in found + [p for p in parts if p.get("in") or p.get("on")]:
                i["color"] = str(color)
                wb._touch(i)
            said.append(f"made it {color}")
        if _is_num(width):
            for i in found:
                i["w"] = round(max(0.6, min(8.0, float(width))), 2)
                wb._touch(i)
            said.append(f"pen {float(width):g}")
        if _is_num(scale) and float(scale) > 0:
            k = max(0.2, min(5.0, float(scale)))
            x0, y0, _, _ = wb.bounds(parts)
            _scale(parts, k, x0, y0)
            said.append(f"sized it {k:g}x")
        mx = my = 0.0
        if _is_num(dx) or _is_num(dy):
            mx, my = float(dx or 0), float(dy or 0)
        if _is_num(x) or _is_num(y):
            x0, y0, _, _ = wb.bounds(parts)
            mx = float(x) - x0 if _is_num(x) else mx
            my = float(y) - y0 if _is_num(y) else my
        if near not in (None, "", []):
            x0, y0, x1, y1 = wb.bounds(parts)
            sx, sy, _ = spot(x1 - x0, y1 - y0, near, skip=_ids(parts))
            mx, my = sx - x0, sy - y0
        moved_in = None
        if inside not in (None, "", []):
            target = wb._targets(inside)
            if _ids(target) & _ids(parts):
                raise wb.BoardError("Something can't go inside itself.")
        if inside not in (None, "", []) and parts and all(
                i.get("text") and not i.get("in") for i in parts):
            # Words moved into a shape: written again there, wrapped and
            # sized to fit, the first line keeping its id.
            items = board["items"]
            first = parts[0]
            at = items.index(first)
            size = (first.get("base") or [0, 0, None])[2]
            for i in parts:
                items.remove(i)
            made, used = words_inside(
                target,
                " ".join(i["text"] for i in parts),
                first.get("color", "ink"),
                by,
                size,
            )
            made[0]["id"] = first["id"]
            for n, m in enumerate(made):
                items.remove(m)
                items.insert(at + n, m)
                for k in ("group", "part"):
                    if k in first:
                        m[k] = first[k]
            said.append(
                f"wrote it inside {_where_name(target)} at size {used:.1f}, "
                f"{wb._where(made)}"
            )
            found, parts, moved_in = made, made, made
        elif inside not in (None, "", []):
            tx0, ty0, tx1, ty1 = wb.bounds(target)
            room_w, room_h = tx1 - tx0, ty1 - ty0
            if _is_round(target):
                room_w, room_h = room_w * 0.7, room_h * 0.7
            x0, y0, x1, y1 = wb.bounds(parts)
            k = min(
                1.0,
                (room_w - 8) / max(1.0, x1 - x0),
                (room_h - 6) / max(1.0, y1 - y0),
            )
            if k < 1.0:
                _scale(parts, max(0.15, k), x0, y0)
                said.append(f"made it {max(0.15, k):.2f}x to fit")
            x0, y0, x1, y1 = wb.bounds(parts)
            mx = (tx0 + tx1) / 2 - (x0 + x1) / 2
            my = (ty0 + ty1) / 2 - (y0 + y1) / 2
            if not (mx or my):
                said.append(f"it sits inside {_where_name(target)}")
        if mx or my:
            _move(parts, mx, my)
            said.append(
                f"moved it to {wb._where(parts)}"
                + (
                    f", inside {_where_name(wb._targets(inside))}"
                    if inside not in (None, "", []) and not moved_in
                    else ""
                )
            )
        moved = _ids(parts)
        _reroute(moved)
        if not said:
            raise wb.BoardError(
                "Say what to change: text, points, color, width, "
                "scale, or where to move it (dx/dy, x/y, near or "
                "inside)."
            )
        wb.settle()
        wb._save()
        clash = [p for p in overlaps() if p[0] in moved or p[1] in moved]
        out = (
            "Changed "
            + ", ".join(str(i["id"]) for i in found[:6])
            + ": "
            + "; ".join(said)
        )
        if clash:
            out += f". It now overlaps {_pairs(clash)}"
        return out + "."


def _where_name(items: list[dict]) -> str:
    one = items[0] if len(items) == 1 else None
    name = f" ({one['name']})" if one and one.get("name") else ""
    return f"{one['id'] if one else 'them'}{name} {wb._where(items)}"


def tidy(what: Any = "all", by: str = "flash") -> str:
    """Pull apart what overlaps: each piece of WHAT (a group stays whole)
    moved down or beside until nothing sits on anything else."""

    with wb._lock:
        found = wb._targets(what)
        chunks: dict[str, list[dict]] = {}
        for item in _with_parts(found):
            chunks.setdefault(item.get("group") or item["id"], []).append(item)
        order = sorted(
            chunks.values(), key=lambda c: (wb.bounds(c)[1], wb.bounds(c)[0])
        )
        placed: list[tuple] = []
        others_skip = _ids([i for c in order for i in c])
        fixed = _boxes(others_skip)
        moved = 0
        for chunk in order:
            x0, y0, x1, y1 = wb.bounds(chunk)
            nx, ny = x0, y0
            while _hits(
                (nx, ny, nx + x1 - x0, ny + y1 - y0), fixed + placed, 14
            ):
                ny += 16
            if (nx, ny) != (x0, y0):
                _move(chunk, nx - x0, ny - y0)
                moved += 1
            placed.append(wb.bounds(chunk))
        _reroute(_ids([i for c in order for i in c]))
        wb._save()
        left = overlaps()
        said = (
            f"Tidied {len(order)} piece{'s' if len(order) != 1 else ''}, "
            f"moved {moved}."
        )
        if left:
            said += f" Still overlapping: {_pairs(left)}."
        return said
