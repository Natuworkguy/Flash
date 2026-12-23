"""Widgets: small views of the user's own for a phone's Home Screen and
Lock Screen, made by asking for them in a chat.

"A widget with my next three meetings", "a countdown to the trip", "the
bitcoin price, big": Flash designs it, and it stays here until removed.
A phone paired with Flash shows any of them with one widget of its own,
which asks Flash for what to draw; nothing in the phone knows what any
one widget is.

A widget is kept in ~/.flash/widgets/<id>.json:

- layout: what it shows, as a small tree of plain elements (a stack of
  text, a big value, a ring, a short list, bars, a countdown...) that a
  phone draws in its own controls. One layout may be given per size
  ("small", "medium", "large", and the Lock Screen's "circular",
  "rectangular" and "inline"); a size without one uses the nearest.
- data: what fills it in. Text in the layout may name it, as "{price}"
  or "{weather.temp|0}"; a value that is only one name ("{todos}") is
  that value itself, so a list or a number goes through whole.
- source: where new data comes from. Given in the chat (the widget tool
  writes it), a web address Flash reads itself when the data is older
  than it should be (with picks, like {"price": "bitcoin.usd"}), or a
  spark that keeps it fresh on its schedule, as any spark works.

A phone reads them at /api/widgets/feed with a key of its own (the
widget link), which reads widgets and nothing else: a widget can run
nowhere near the app that signed in, so it carries only that key.
"""

from __future__ import annotations

import hmac
import html
import json
import math
import re
import secrets
import threading
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlencode

from .paths import FLASH_DIR

NAME_CHARS = 40
ABOUT_CHARS = 200
LAYOUT_BYTES = 40_000
DATA_BYTES = 60_000
FETCH_BYTES = 400_000
MOST_WIDGETS = 60
MOST_ELEMENTS = 80
MOST_DEPTH = 6
MOST_ITEMS = 12

SIZES = ("small", "medium", "large", "circular", "rectangular", "inline",
         "corner")
HOME_SIZES = ("small", "medium", "large")
# The Lock Screen's, and the watch's: its face, its Smart Stack
# (rectangular), and the watch face's corners.
LOCK_SIZES = ("circular", "rectangular", "inline", "corner")
WATCH_SIZES = ("circular", "rectangular", "inline", "corner")
# The size to borrow a layout from when one has none of its own.
NEAREST = {
    "small": ("medium", "large", "rectangular", "circular"),
    "medium": ("large", "small", "rectangular"),
    "large": ("medium", "small", "rectangular"),
    "circular": ("small", "rectangular", "medium"),
    "rectangular": ("small", "medium", "inline", "circular"),
    "inline": ("rectangular", "small", "circular", "medium"),
    "corner": ("circular", "inline", "small"),
}

ELEMENTS = ("stack", "text", "value", "icon", "progress", "list", "bars",
            "countdown", "clock", "spacer", "divider")
STYLES = ("big", "title", "headline", "body", "caption", "mono")
COLOURS = ("primary", "secondary", "tint", "red", "orange", "yellow",
           "green", "mint", "teal", "blue", "indigo", "purple", "pink",
           "brown", "gray", "white", "black")
BACKGROUNDS = ("plain", "tint", "dark", "light")

# How often a phone asks again, at the least: the phone's own system
# keeps a widget to a few dozen fresh looks a day whatever is asked.
FASTEST_MINUTES = 15
DEFAULT_MINUTES = 30

_HEX = re.compile(r"#[0-9a-fA-F]{6}")
_NAME_IN = re.compile(r"\{([a-zA-Z_][\w.\[\]-]*)(?:\|([\w.%$,-]+))?\}")
_ONLY_NAME = re.compile(r"\s*\{([a-zA-Z_][\w.\[\]-]*)(?:\|([\w.%$,-]+))?\}\s*")
_SYMBOL = re.compile(r"[a-z0-9]+(?:\.[a-z0-9]+)*")


class WidgetError(ValueError):
    """A widget that cannot be made, found or changed as asked."""


_lock = threading.RLock()
_listeners: list[Callable[[str], None]] = []


def widgets_dir() -> Path:
    # Read here, not bound at import, so a test can point it elsewhere.
    return FLASH_DIR / "widgets"


def on_change(listener: Callable[[str], None]) -> None:
    """Call LISTENER(widget_id) whenever a widget is made, changed or
    removed."""

    _listeners.append(listener)


def _changed(widget_id: str = "") -> None:
    for listener in list(_listeners):
        try:
            listener(widget_id)
        except Exception:  # noqa: BLE001, S110 -- never stops a save
            pass


def _read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _write(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=1),
                    encoding="utf-8")
    temp.replace(path)


def _path(widget_id: str) -> Path:
    if not re.fullmatch(r"[0-9a-f]{8}", str(widget_id or "")):
        raise WidgetError(f"There is no widget {widget_id!r}.")
    return widgets_dir() / f"{widget_id}.json"


def _as_json(value: Any, most: int, what: str) -> Any:
    """VALUE as JSON: a string is read as JSON text."""

    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            value = json.loads(text)
        except ValueError:
            raise WidgetError(f"The {what} is not JSON.") from None
    if len(json.dumps(value, ensure_ascii=False).encode("utf-8")) > most:
        raise WidgetError(f"The {what} is too big (most {most // 1000} KB).")
    return value


# Layouts ----------------------------------------------------------------

def _colour(value: Any, what: str) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    if text.lower() in COLOURS:
        return text.lower()
    if _HEX.fullmatch(text):
        return text.upper()
    raise WidgetError(f"{what} is a colour name ({', '.join(COLOURS)}) "
                      "or #RRGGBB.")


def _clean(element: Any, depth: int, counted: list) -> dict:
    """ELEMENT as a phone may draw it: only known elements and keys, so
    nothing from a model reaches a phone that it doesn't know how to
    draw."""

    if isinstance(element, str):
        element = {"type": "text", "text": element}
    if not isinstance(element, dict):
        raise WidgetError("Each element is an object with a type.")
    counted[0] += 1
    if counted[0] > MOST_ELEMENTS:
        raise WidgetError(f"A layout has at most {MOST_ELEMENTS} elements.")
    if depth > MOST_DEPTH:
        raise WidgetError(f"Stacks go at most {MOST_DEPTH} deep.")
    kind = str(element.get("type") or "").strip().lower()
    if kind not in ELEMENTS:
        raise WidgetError(f"{kind or 'An element'} isn't one: the elements "
                          f"are {', '.join(ELEMENTS)}.")
    out: dict = {"type": kind}

    def words(key: str, most: int = 200) -> None:
        if key in element and element[key] is not None:
            value = element[key]
            out[key] = value if isinstance(value, (int, float)) \
                and not isinstance(value, bool) else str(value)[:most]

    def colour(key: str = "color") -> None:
        found = _colour(element.get(key), f"An element's {key}")
        if found:
            out[key] = found

    if kind == "stack":
        axis = str(element.get("axis") or "v").lower()[:1]
        out["axis"] = "h" if axis == "h" else "v"
        align = str(element.get("align") or "").lower()
        if align in ("leading", "center", "trailing", "top", "bottom"):
            out["align"] = align
        with_gap = element.get("spacing")
        if isinstance(with_gap, (int, float)) and not isinstance(
            with_gap, bool
        ):
            out["spacing"] = max(0, min(24, int(with_gap)))
        items = element.get("items") or []
        if not isinstance(items, list):
            raise WidgetError("A stack's items are a list of elements.")
        out["items"] = [_clean(item, depth + 1, counted) for item in items]
    elif kind == "text":
        words("text", 400)
        style = str(element.get("style") or "body").lower()
        out["style"] = style if style in STYLES else "body"
        lines = element.get("lines")
        if isinstance(lines, int) and not isinstance(lines, bool):
            out["lines"] = max(1, min(12, lines))
        colour()
    elif kind == "value":
        for key in ("value", "label", "unit", "trend"):
            words(key)
        colour()
    elif kind == "icon":
        symbol = str(element.get("symbol") or "").strip().lower()
        if not _SYMBOL.fullmatch(symbol):
            raise WidgetError("An icon's symbol is a system symbol name, "
                              "like flame.fill or cloud.sun.")
        out["symbol"] = symbol[:60]
        size = element.get("size")
        if isinstance(size, (int, float)) and not isinstance(size, bool):
            out["size"] = max(8, min(80, int(size)))
        colour()
    elif kind == "progress":
        for key in ("value", "total", "label"):
            words(key)
        shape = str(element.get("style") or "bar").lower()
        out["style"] = "ring" if shape == "ring" else "bar"
        colour()
    elif kind == "list":
        items = element.get("items")
        if isinstance(items, list):
            out["items"] = [_list_item(item) for item in items[:MOST_ITEMS]]
        else:
            words("items")
        most = element.get("max")
        if isinstance(most, int) and not isinstance(most, bool):
            out["max"] = max(1, min(MOST_ITEMS, most))
        out["checks"] = bool(element.get("checks"))
        colour()
    elif kind == "bars":
        for key in ("values", "labels"):
            given = element.get(key)
            if isinstance(given, list):
                out[key] = given[:24]
            else:
                words(key)
        colour()
    elif kind == "countdown":
        words("to", 40)
        words("label")
        shape = str(element.get("style") or "relative").lower()
        out["style"] = shape if shape in ("relative", "timer", "days",
                                          "date") else "relative"
        colour()
    elif kind == "clock":
        shape = str(element.get("style") or "time").lower()
        out["style"] = shape if shape in ("time", "date", "weekday") \
            else "time"
        colour()
    return out


def _list_item(item: Any) -> Any:
    if isinstance(item, dict):
        return {k: str(item[k])[:200] if not isinstance(item[k], bool)
                else item[k]
                for k in ("title", "detail", "done") if k in item}
    return str(item)[:200]


def clean_layouts(layout: Any = None, layouts: Any = None) -> dict:
    """The layouts by size, checked: LAYOUT is the one for every size,
    LAYOUTS one for each size named."""

    found: dict = {}
    layout = _as_json(layout, LAYOUT_BYTES, "layout") \
        if layout is not None else None
    layouts = _as_json(layouts, LAYOUT_BYTES, "layouts") \
        if layouts is not None else None
    if layout not in (None, {}, []):
        if isinstance(layout, list):
            layout = {"type": "stack", "items": layout}
        found["any"] = _clean(layout, 0, [0])
    if isinstance(layouts, dict):
        for size, tree in layouts.items():
            size = str(size).strip().lower()
            if size not in SIZES:
                raise WidgetError(f"{size} isn't a size: the sizes are "
                                  f"{', '.join(SIZES)}.")
            if isinstance(tree, list):
                tree = {"type": "stack", "items": tree}
            found[size] = _clean(tree, 0, [0])
    elif layouts not in (None, {}, []):
        raise WidgetError("layouts is an object of size: layout.")
    return found


# Filling in -------------------------------------------------------------

def _dig(data: Any, path: str) -> Any:
    """What PATH ("a.b[0].c" or "a.b.0.c") names in DATA, or None."""

    here = data
    for part in re.findall(r"[^.\[\]]+", path):
        if isinstance(here, dict):
            here = here.get(part)
        elif isinstance(here, list) and part.lstrip("-").isdigit():
            index = int(part)
            here = here[index] if -len(here) <= index < len(here) else None
        else:
            return None
        if here is None:
            return None
    return here


def _number(value: Any) -> Optional[float]:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value) if math.isfinite(value) else None
    try:
        found = float(str(value).replace(",", "").strip().rstrip("%"))
    except ValueError:
        return None
    return found if math.isfinite(found) else None


def _formatted(value: Any, how: str) -> str:
    """VALUE as text, the way HOW asks: "0".."4" decimals, "k" short
    (1.2k), "%" a share as a percent, "comma" with thousands, "upper",
    "lower"."""

    if value is None:
        return ""
    how = (how or "").lower()
    number = _number(value)
    if how in ("upper", "lower"):
        text = str(value)
        return text.upper() if how == "upper" else text.lower()
    if number is not None and how:
        if how.isdigit():
            return f"{number:,.{min(int(how), 6)}f}"
        if how == "comma":
            return f"{number:,.0f}" if number.is_integer() else f"{number:,}"
        if how == "%":
            return f"{number * 100:.0f}%"
        if how == "k":
            for size, mark in ((1e9, "B"), (1e6, "M"), (1e3, "k")):
                if abs(number) >= size:
                    return f"{number / size:.1f}".rstrip("0").rstrip(".") \
                        + mark
            return f"{number:g}"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)[:200]
    return str(value)


def fill(value: Any, data: Any) -> Any:
    """VALUE with the names in it filled in from DATA: a string that is
    only one name becomes what it names, whole."""

    if isinstance(value, str):
        whole = _ONLY_NAME.fullmatch(value)
        if whole:
            found = _dig(data, whole.group(1))
            return _formatted(found, whole.group(2)) if whole.group(2) \
                else found
        return _NAME_IN.sub(
            lambda m: _formatted(_dig(data, m.group(1)), m.group(2) or ""),
            value)
    if isinstance(value, list):
        return [fill(item, data) for item in value]
    if isinstance(value, dict):
        return {key: fill(item, data) for key, item in value.items()}
    return value


def _settled(element: dict, data: Any) -> dict:
    """ELEMENT filled in, its values in the shapes a phone draws."""

    out = {k: v for k, v in element.items() if k != "items"}
    kind = element["type"]
    if kind == "stack":
        out["items"] = [_settled(item, data)
                        for item in element.get("items", [])]
        return out
    out = fill(out, data)
    if kind == "list":
        items = fill(element.get("items"), data)
        if isinstance(items, str):
            items = [line for line in items.splitlines() if line.strip()]
        if not isinstance(items, list):
            items = [] if items is None else [items]
        out["items"] = [_list_item(item) for item in items[:MOST_ITEMS]]
    elif kind == "bars":
        values = out.get("values")
        if not isinstance(values, list):
            values = []
        out["values"] = [_number(v) or 0.0 for v in values[:24]]
        labels = out.get("labels")
        out["labels"] = [str(x)[:8] for x in labels[:24]] \
            if isinstance(labels, list) else []
    elif kind == "progress":
        got, whole = _number(out.get("value")), _number(out.get("total"))
        out["value"] = got or 0.0
        out["total"] = whole if whole and whole > 0 else 1.0
    else:
        for key in ("text", "value", "label", "unit", "trend", "to"):
            if key in out and not isinstance(out[key], str):
                out[key] = _formatted(out[key], "")
    return out


def _main_layout(layouts: dict) -> Optional[dict]:
    for size in ("any", "small", "medium", "large"):
        if size in layouts:
            return layouts[size]
    return None


def _flat(element: dict) -> list[dict]:
    """ELEMENT's parts that show something, in order."""

    if element.get("type") == "stack":
        return [part for item in element.get("items", [])
                for part in _flat(item)]
    if element.get("type") in ("spacer", "divider"):
        return []
    return [element]


_HERO_ORDER = ("progress", "value", "countdown", "clock", "list", "bars",
               "text")


def _hero(parts: list[dict]) -> Optional[dict]:
    """The one part a glance is for: a ring or a number before words."""

    for kind in _HERO_ORDER:
        found = [p for p in parts if p.get("type") == kind]
        if kind == "text" and found:
            big = [p for p in found if p.get("style") in ("big", "title")]
            return (big or found)[0]
        if found:
            return found[0]
    return None


PREFIX_UNITS = ("$", "€", "£", "¥", "₹", "₩", "₿")


def with_unit(value: Any, unit: Any) -> str:
    """VALUE and its UNIT as read: "$12" but "12 km"."""

    value, unit = str(value or ""), str(unit or "")
    if not unit:
        return value
    if unit in PREFIX_UNITS:
        return unit + value
    return value + unit if unit in ("%", "°") else f"{value} {unit}"


def _words_of(element: dict) -> str:
    kind = element.get("type")
    if kind == "value":
        return with_unit(element.get("value", ""), element.get("unit", ""))
    if kind == "progress":
        total = element.get("total") or 1.0
        return f"{element.get('value', 0) / total * 100:.0f}%"
    if kind == "list":
        items = element.get("items") or []
        first = items[0] if items else ""
        return str(first.get("title", "") if isinstance(first, dict)
                   else first)
    if kind == "text":
        return str(element.get("text") or "")
    return ""


def compact(main: dict, size: str, widget: dict) -> dict:
    """A layout for SIZE, a Lock Screen's or a watch face's, made from
    MAIN, already filled in: its one big thing, kept big, with the
    widget's icon and name where they fit."""

    parts = _flat(main)
    hero = _hero(parts)
    icons = [p for p in parts if p.get("type") == "icon"]
    symbol = icons[0]["symbol"] if icons else (widget.get("icon") or "")
    colour = icons[0].get("color", "tint") if icons else "tint"
    name = str(widget.get("name") or "")
    icon = {"type": "icon", "symbol": symbol, "color": colour} \
        if symbol else None
    if hero is None:
        hero = {"type": "text", "text": name, "style": "headline"}
    kind = hero["type"]
    label = str(hero.get("label") or "")
    if size == "inline":
        if kind == "countdown":
            return {**hero, "label": label or name}
        said = _words_of(hero)
        return {"type": "text", "text": f"{label or name} {said}".strip()
                if said and said != (label or name) else said or name,
                "style": "body"}
    if size in ("circular", "corner"):
        if kind == "progress":
            shown = {**hero, "style": "ring", "label": ""}
            if symbol:
                shown["symbol"] = symbol
        elif kind == "countdown":
            shown = {**hero, "label": "",
                     "style": "timer" if hero.get("style") == "timer"
                     else "days"}
        elif kind == "value":
            shown = {"type": "value", "value": hero.get("value", ""),
                     "unit": "" if len(str(hero.get("value", ""))) > 4
                     else hero.get("unit", ""), "color":
                     hero.get("color", "primary")}
        elif kind == "list":
            shown = {"type": "value",
                     "value": str(len(hero.get("items") or []))}
        elif kind in ("clock", "bars"):
            shown = hero
        else:
            shown = {"type": "text", "text": _words_of(hero),
                     "style": "headline", "lines": 2}
        if size == "corner":
            # A small thing in the corner, and words or a gauge along
            # the edge of the face.
            edge = {"type": "progress", "value": hero.get("value", 0),
                    "total": hero.get("total", 1), "style": "bar"} \
                if kind == "progress" else {"type": "text", "text": (
                    f"{label or name} {_words_of(hero)}".strip()
                    if kind == "value" else label or name)}
            middle = icon if icon is not None and kind != "value" \
                else shown
            return {"type": "corner", "center": middle, "edge": edge}
        if icon is not None and kind in ("value", "list"):
            return {"type": "stack", "axis": "v", "align": "center",
                    "spacing": 1, "items": [{**icon, "size": 13}, shown]}
        return shown
    # Rectangular: the Lock Screen's, and the watch's Smart Stack.
    head_items = ([{**icon, "size": 12}] if icon is not None else []) + [
        {"type": "text", "text": label if kind in ("value", "progress")
         and label else name, "style": "headline", "lines": 1}]
    head = {"type": "stack", "axis": "h", "spacing": 4,
            "items": head_items}
    if kind == "value":
        body = {**hero, "label": ""}
    elif kind == "list":
        body = {**hero, "max": 2}
    elif kind == "progress":
        body = {**hero, "style": "bar", "label": ""}
    elif kind == "text":
        body = {**hero, "style": "body", "lines": 2}
    else:
        body = {**hero, "label": ""}
    return {"type": "stack", "axis": "v", "spacing": 2,
            "items": [head, body]}


def view(widget: dict, size: str) -> dict:
    """What WIDGET draws at SIZE, filled in with its data."""

    layouts = widget.get("layouts") or {}
    tree = layouts.get(size)
    if tree is None and size in LOCK_SIZES:
        # Nothing drawn for this size: made from the main layout, for
        # the size, so a ring stays a ring and a number stays big.
        main = _main_layout(layouts)
        if main is not None:
            return compact(_settled(main, widget.get("data")), size, widget)
    if tree is None:
        tree = layouts.get("any")
    if tree is None:
        for other in NEAREST.get(size, ()):
            if other in layouts:
                tree = layouts[other]
                break
    if tree is None:
        tree = {"type": "text", "text": widget.get("name") or "Widget",
                "style": "headline"}
    return _settled(tree, widget.get("data"))


# Keeping them -----------------------------------------------------------

def all_widgets() -> list[dict]:
    folder = widgets_dir()
    if not folder.is_dir():
        return []
    found = []
    for path in folder.glob("*.json"):
        if not re.fullmatch(r"[0-9a-f]{8}", path.stem):
            continue
        widget = _read_json(path, None)
        if isinstance(widget, dict) and widget.get("id") == path.stem:
            found.append(widget)
    found.sort(key=lambda w: w.get("made") or 0)
    return found


def find(key: str) -> Optional[dict]:
    """A widget by its id, or by its name, case aside."""

    key = str(key or "").strip()
    if not key:
        return None
    if re.fullmatch(r"[0-9a-f]{8}", key):
        found = _read_json(widgets_dir() / f"{key}.json", None)
        if isinstance(found, dict):
            return found
    lowered = key.lower()
    for widget in all_widgets():
        if str(widget.get("name") or "").lower() == lowered:
            return widget
    return None


def must_find(key: str) -> dict:
    found = find(key)
    if found is None:
        names = ", ".join(w["name"] for w in all_widgets()) or "none yet"
        raise WidgetError(f"There's no widget {key!r} (widgets: {names}).")
    return found


def _save(widget: dict) -> dict:
    with _lock:
        _write(_path(widget["id"]), widget)
    _changed(widget["id"])
    return widget


def _sizes(value: Any) -> list[str]:
    if value in (None, "", []):
        return list(SIZES)
    words = (
        value if isinstance(value, list) else re.split(r"[\s,]+", str(value))
    )
    picked: list[str] = []
    for word in words:
        word = str(word).strip().lower()
        if not word:
            continue
        if word in ("home", "home screen"):
            picked += [s for s in HOME_SIZES if s not in picked]
        elif word in ("lock", "lock screen"):
            picked += [s for s in LOCK_SIZES if s not in picked]
        elif word in ("watch", "watch face", "smart stack"):
            picked += [s for s in WATCH_SIZES if s not in picked]
        elif word in SIZES:
            if word not in picked:
                picked.append(word)
        else:
            raise WidgetError(f"{word} isn't a size: the sizes are "
                              f"{', '.join(SIZES)}, or home, lock or "
                              "watch.")
    return picked or list(SIZES)


def _source(url: Any = None, pick: Any = None) -> dict:
    url = str(url or "").strip()
    if not url:
        return {}
    if not re.match(r"https?://[^\s/]+", url, re.I) or len(url) > 2000:
        raise WidgetError("A source is an http:// or https:// address.")
    source: dict = {"url": url}
    pick = _as_json(pick, 8_000, "pick") if pick not in (None, "") else None
    if isinstance(pick, dict):
        source["pick"] = {str(k)[:40]: str(v)[:200] for k, v in pick.items()}
    elif pick is not None:
        raise WidgetError('pick is an object of name: path, like '
                          '{"price": "bitcoin.usd"}.')
    return source


def _every(value: Any) -> int:
    """Minutes, from 30, "30", "30m", "2h", "hourly", "daily"."""

    if value in (None, ""):
        return DEFAULT_MINUTES
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        minutes = int(value)
    else:
        text = str(value).strip().lower()
        if text in ("hourly", "every hour"):
            minutes = 60
        elif text in ("daily", "every day"):
            minutes = 24 * 60
        else:
            found = re.fullmatch(
                r"(?:every\s+)?(\d+)\s*(m|min|mins|minutes?|h|hrs?|hours?)?",
                text)
            if not found:
                raise WidgetError("every is minutes: 30, 2h, hourly, daily.")
            minutes = int(found.group(1))
            if (found.group(2) or "m").startswith("h"):
                minutes *= 60
    return max(FASTEST_MINUTES, min(24 * 60, minutes))


def _open(value: Any) -> str:
    """Where a tap goes: "app" (Flash), "new" (a new chat), "ask: words"
    (a new chat with WORDS in its box), a chat's id, or a web address."""

    text = str(value or "").strip()
    if not text or text.lower() in ("app", "flash"):
        return "app"
    if text.lower() in ("new", "new chat", "chat"):
        return "new"
    if text.lower().startswith("ask:"):
        return "ask:" + text[4:].strip()[:300]
    if re.match(r"https?://[^\s]+$", text, re.I):
        return text[:2000]
    if re.fullmatch(r"[\w-]{4,64}", text):
        return "chat:" + text
    raise WidgetError('open is app, new, "ask: words", a chat id or a web '
                      "address.")


def _look(widget: dict, tint: Any, background: Any, icon: Any) -> None:
    if tint is not None:
        widget["tint"] = _colour(tint, "tint") or "blue"
    if background is not None:
        found = str(background or "plain").strip().lower()
        if found not in BACKGROUNDS:
            raise WidgetError(
                f"background is one of {', '.join(BACKGROUNDS)}."
            )
        widget["background"] = found
    if icon is not None:
        symbol = str(icon or "").strip().lower()
        if symbol and not _SYMBOL.fullmatch(symbol):
            raise WidgetError("icon is a system symbol name, like "
                              "bitcoinsign.circle.")
        widget["icon"] = symbol[:60]


def create(name: str, layout: Any = None, layouts: Any = None,
           data: Any = None, about: str = "", sizes: Any = None,
           tint: Any = None, background: Any = None, icon: Any = None,
           url: Any = None, pick: Any = None, every: Any = None,
           open_to: Any = None, chat: str = "") -> dict:
    """Make a widget, and keep it."""

    name = re.sub(r"\s+", " ", str(name or "")).strip()[:NAME_CHARS]
    if not name:
        raise WidgetError("A widget needs a name, a few words.")
    if find(name) is not None:
        raise WidgetError(f"There is already a widget called {name}: "
                          "change that one, or pick another name.")
    if len(all_widgets()) >= MOST_WIDGETS:
        raise WidgetError(f"There are {MOST_WIDGETS} widgets already: "
                          "remove one first.")
    found = clean_layouts(layout, layouts)
    if not found:
        raise WidgetError("A widget needs a layout (see action guide).")
    widget: dict = {
        "id": uuid.uuid4().hex[:8],
        "name": name,
        "about": str(about or "").strip()[:ABOUT_CHARS],
        "sizes": _sizes(sizes),
        "tint": "blue",
        "background": "plain",
        "icon": "",
        "layouts": found,
        "data": _as_json(data, DATA_BYTES, "data")
        if data is not None else {},
        "source": _source(url, pick),
        "every": _every(every),
        "open": _open(open_to if open_to is not None else
                      (chat or "app")),
        "made": time.time(),
        "updated": time.time(),
    }
    _look(widget, tint, background, icon)
    return _save(widget)


def change(key: str, **changes: Any) -> dict:
    """Change what CHANGES names on a widget; None leaves a thing as it
    is."""

    with _lock:
        widget = must_find(key)
        name = changes.get("name")
        if name is not None:
            name = re.sub(r"\s+", " ", str(name)).strip()[:NAME_CHARS]
            other = find(name)
            if not name:
                raise WidgetError("A widget needs a name.")
            if other is not None and other["id"] != widget["id"]:
                raise WidgetError(f"There is already a widget called {name}.")
            widget["name"] = name
        if changes.get("about") is not None:
            widget["about"] = str(changes["about"]).strip()[:ABOUT_CHARS]
        if changes.get("layout") is not None or \
                changes.get("layouts") is not None:
            found = clean_layouts(changes.get("layout"),
                                  changes.get("layouts"))
            if changes.get("layout") is not None:
                widget["layouts"] = found
            else:
                widget["layouts"] = {**widget.get("layouts", {}), **found}
        if changes.get("data") is not None:
            widget["data"] = _as_json(changes["data"], DATA_BYTES, "data")
            widget["updated"] = time.time()
            widget.pop("error", None)
        if changes.get("sizes") is not None:
            widget["sizes"] = _sizes(changes["sizes"])
        if changes.get("url") is not None:
            widget["source"] = _source(changes["url"], changes.get("pick"))
            widget.pop("fetched", None)
        if changes.get("every") is not None:
            widget["every"] = _every(changes["every"])
        if changes.get("open_to") is not None:
            widget["open"] = _open(changes["open_to"])
        _look(widget, changes.get("tint"), changes.get("background"),
              changes.get("icon"))
        return _save(widget)


def set_data(key: str, data: Any) -> dict:
    if data is None:
        raise WidgetError("Give the data, as JSON.")
    return change(key, data=data)


def set_keeper(key: str, spark_id: str) -> dict:
    with _lock:
        widget = must_find(key)
        widget["keeper"] = spark_id
        return _save(widget)


def remove(key: str) -> dict:
    with _lock:
        widget = must_find(key)
        try:
            _path(widget["id"]).unlink()
        except FileNotFoundError:
            pass
    _changed(widget["id"])
    return widget


# Fresh data from a web address -----------------------------------------

def _fetch(source: dict) -> Any:
    """What SOURCE's address answers, picked as it says."""

    import httpx  # deferred: only a widget with a web source needs it

    with httpx.Client(timeout=6.0, follow_redirects=True,
                      headers={"User-Agent": "Flash widgets"}) as client:
        answer = client.get(source["url"])
        answer.raise_for_status()
        body = answer.content[:FETCH_BYTES]
    text = body.decode(answer.encoding or "utf-8", errors="replace")
    try:
        got: Any = json.loads(text)
    except ValueError:
        got = text.strip()[:4000]
    picks = source.get("pick")
    if picks:
        return {name: _dig(got, path) for name, path in picks.items()}
    return got if isinstance(got, dict) else {"value": got}


def fresh(widget: dict, now: Optional[float] = None,
          fetcher: Optional[Callable[[dict], Any]] = None) -> dict:
    """WIDGET, with its web source read again first when its data is
    older than its every. A failed read keeps what it had, and says so."""

    source = widget.get("source") or {}
    if not source.get("url"):
        return widget
    now = time.time() if now is None else now
    if now - float(widget.get("fetched") or 0) < widget.get(
            "every", DEFAULT_MINUTES) * 60:
        return widget
    with _lock:
        current = find(widget["id"]) or widget
        if now - float(current.get("fetched") or 0) < current.get(
                "every", DEFAULT_MINUTES) * 60:
            return current
        current["fetched"] = now
        try:
            got = (fetcher or _fetch)(source)
        except Exception as exc:  # noqa: BLE001 -- any failure is the same
            current["error"] = f"{exc.__class__.__name__}: {exc}"[:200]
        else:
            data = current.get("data")
            current["data"] = {**data, **got} \
                if isinstance(data, dict) and isinstance(got, dict) else got
            current["updated"] = now
            current.pop("error", None)
        with _lock:
            _write(_path(current["id"]), current)
        return current


# What a phone gets ------------------------------------------------------

def _feed_path() -> Path:
    return widgets_dir() / "feed.json"


def feed_key(new: bool = False) -> str:
    """The key a phone's widgets read with: made the first time, and
    made again (the old one stops working) when NEW."""

    with _lock:
        kept = _read_json(_feed_path(), {})
        key = str(kept.get("key") or "") if isinstance(kept, dict) else ""
        if new or not key:
            key = secrets.token_urlsafe(24)
            _write(_feed_path(), {"key": key, "made": time.time()})
        return key


def key_matches(given: str) -> bool:
    kept = _read_json(_feed_path(), {})
    key = str(kept.get("key") or "") if isinstance(kept, dict) else ""
    return bool(key) and bool(given) and hmac.compare_digest(
        key.encode(), str(given).encode())


def link(addresses: list[str], widget_id: str = "") -> str:
    """The widget link a phone takes: every address this Flash has, the
    key, and the widget, when it is for one."""

    pairs = [("a", a) for a in addresses[:8]] + [("k", feed_key())]
    if widget_id:
        pairs.append(("w", widget_id))
    return "flash://widgets?" + urlencode(pairs)


def _refresh_minutes(widget: dict) -> int:
    if (widget.get("source") or {}).get("url") or widget.get("keeper"):
        return max(FASTEST_MINUTES, int(widget.get("every")
                                        or DEFAULT_MINUTES))
    # Data only changes when asked: the phone looks now and then anyway.
    return 60


def served(widget: dict, now: Optional[float] = None) -> dict:
    """WIDGET as a phone draws it: each of its sizes filled in."""

    widget = fresh(widget, now)
    return {
        "id": widget["id"],
        "name": widget.get("name") or "",
        "about": widget.get("about") or "",
        "sizes": widget.get("sizes") or list(SIZES),
        "tint": widget.get("tint") or "blue",
        "background": widget.get("background") or "plain",
        "icon": widget.get("icon") or "",
        "open": widget.get("open") or "app",
        "updated": widget.get("updated") or 0,
        "refresh": _refresh_minutes(widget),
        "views": {size: view(widget, size)
                  for size in (widget.get("sizes") or SIZES)},
    }


def feed(widget_id: str = "", now: Optional[float] = None) -> dict:
    """Every widget as a phone draws it, or only WIDGET_ID's."""

    if widget_id:
        found = find(widget_id)
        return {"widgets": [served(found, now)] if found else []}
    return {"widgets": [served(w, now) for w in all_widgets()]}


def listing() -> list[dict]:
    """The widgets for a list: names and sizes, no data."""

    return [{"id": w["id"], "name": w.get("name") or "",
             "about": w.get("about") or "",
             "sizes": w.get("sizes") or list(SIZES),
             "tint": w.get("tint") or "blue",
             "icon": w.get("icon") or "",
             "updated": w.get("updated") or 0,
             "kept_fresh": bool((w.get("source") or {}).get("url")
                                or w.get("keeper"))}
            for w in all_widgets()]


def describe(widget: dict) -> str:
    how = []
    source = widget.get("source") or {}
    if source.get("url"):
        how.append(f"reads {source['url']} every {widget.get('every')} min")
    if widget.get("keeper"):
        how.append("a spark keeps it fresh")
    if widget.get("error"):
        how.append(f"last read failed: {widget['error']}")
    return (f"{widget['name']} (id {widget['id']}; sizes "
            f"{', '.join(widget.get('sizes') or SIZES)}"
            + (f"; {'; '.join(how)}" if how else "") + ")"
            + (f": {widget['about']}" if widget.get("about") else ""))


def keeper_goal(widget: dict, what: str) -> str:
    """The goal of the spark that keeps a widget fresh."""

    return (
        f"Keep the widget \"{widget['name']}\" (id {widget['id']}) up to "
        f"date: {what.strip()}\n\nEach shift, read what it holds now with "
        f"the widget tool (action \"view\", widget \"{widget['id']}\"), "
        "find what changed, and write the whole of its new data with the "
        f"widget tool (action \"data\", widget \"{widget['id']}\"), keeping "
        "its shape. Never change its layout. Say nothing when nothing the "
        "user would want to know about changed."
    )


# A look in the chat -----------------------------------------------------

_CSS_COLOURS = {
    "red": "#FF3B30", "orange": "#FF9500", "yellow": "#FFCC00",
    "green": "#34C759", "mint": "#00C7BE", "teal": "#30B0C7",
    "blue": "#007AFF", "indigo": "#5856D6", "purple": "#AF52DE",
    "pink": "#FF2D55", "brown": "#A2845E", "gray": "#8E8E93",
    "white": "#FFFFFF", "black": "#000000",
}
_FRAMES = {"small": (170, 170), "medium": (364, 170), "large": (364, 382),
           "circular": (76, 76), "rectangular": (172, 76),
           "inline": (240, 26), "corner": (76, 76)}


def _css(colour: str, tint: str, fg: str) -> str:
    if colour in ("", "primary"):
        return fg
    if colour == "secondary":
        return "color-mix(in srgb, " + fg + " 60%, transparent)"
    if colour == "tint":
        return _css(tint, "blue", fg) if tint != "tint" else "#007AFF"
    return _CSS_COLOURS.get(colour, colour if _HEX.fullmatch(colour)
                            else fg)


def _html_of(element: dict, tint: str, fg: str) -> str:
    kind = element.get("type")
    colour = _css(str(element.get("color") or ""), tint, fg)
    esc = html.escape
    if kind == "stack":
        row = element.get("axis") == "h"
        gap = element.get("spacing", 6)
        align = {"leading": "flex-start", "trailing": "flex-end",
                 "center": "center", "top": "flex-start",
                 "bottom": "flex-end"}.get(element.get("align") or "",
                                           "flex-start" if not row
                                           else "center")
        inner = "".join(_html_of(e, tint, fg) for e in element["items"])
        return (f'<div style="display:flex;flex-direction:'
                f'{"row" if row else "column"};gap:{gap}px;'
                f'align-items:{align};min-width:0;flex:1">{inner}</div>')
    if kind == "text":
        sizes = {
            "big": "34px;font-weight:700",
            "title": "22px;font-weight:700",
            "headline": "15px;font-weight:600",
            "body": "14px",
            "caption": "11px;opacity:.7",
            "mono": "13px;font-family:ui-monospace,monospace",
        }
        return (f'<div style="font-size:{sizes[element.get("style", "body")]};'
                f'color:{colour};overflow:hidden;text-overflow:ellipsis">'
                f'{esc(str(element.get("text", "")))}</div>')
    if kind == "value":
        trend = str(element.get("trend") or "")
        return (
            '<div style="display:flex;flex-direction:column;gap:2px">'
            + (
                f'<div style="font-size:11px;opacity:.7">'
                f"{esc(str(element.get('label', '')))}</div>"
                if element.get("label")
                else ""
            )
            + f'<div style="font-size:30px;font-weight:700;color:{colour}">'
            f"{esc(with_unit(element.get('value', ''), element.get('unit', '')))}"  # noqa: E501
            "</div>"
            + (
                f'<div style="font-size:12px;color:'
                f'{"#FF3B30" if trend.startswith("-") else "#34C759"}">'
                f"{esc(trend)}</div>"
                if trend
                else ""
            )
            + "</div>"
        )
    if kind == "icon":
        return (f'<div style="font-size:{element.get("size", 18)}px;'
                f'color:{colour}" title="{esc(element["symbol"])}">'
                "&#9679;</div>")
    if kind == "progress":
        share = max(0.0, min(1.0, element["value"] / element["total"]))
        label = esc(str(element.get("label", "")))
        if element.get("style") == "ring":
            return (f'<div style="width:52px;height:52px;border-radius:50%;'
                    f'background:conic-gradient({colour} {share * 360:.0f}deg,'
                    f' color-mix(in srgb, {fg} 15%, transparent) 0);'
                    'display:grid;place-items:center"><div style="width:'
                    '40px;height:40px;border-radius:50%;background:var(--bg);'
                    'display:grid;place-items:center;font-size:11px">'
                    f'{share * 100:.0f}%</div></div>')
        return (f'<div style="width:100%"><div style="font-size:11px;'
                f'opacity:.7;margin-bottom:4px">{label}</div><div style="'
                f'height:6px;border-radius:3px;background:color-mix(in srgb,'
                f' {fg} 15%, transparent)"><div style="height:6px;'
                f'border-radius:3px;width:{share * 100:.0f}%;'
                f'background:{colour}"></div></div></div>')
    if kind == "list":
        rows = []
        for item in element.get("items", [])[:element.get("max", 5)]:
            title = item.get("title", "") if isinstance(item, dict) else item
            done = isinstance(item, dict) and item.get("done") in (
                True, "true", "yes")
            mark = ("&#9745; " if done else "&#9744; ") \
                if element.get("checks") else ""
            rows.append(f'<div style="font-size:13px;white-space:nowrap;'
                        f'overflow:hidden;text-overflow:ellipsis">{mark}'
                        f'{esc(str(title))}</div>')
        return ('<div style="display:flex;flex-direction:column;gap:4px;'
                f'width:100%">{"".join(rows)}</div>')
    if kind == "bars":
        values = element.get("values") or [0]
        top = max(max(values), 1e-9)
        bars = "".join(
            f'<div style="flex:1;background:{colour};border-radius:2px;'
            f'height:{max(4, v / top * 48):.0f}px"></div>' for v in values)
        return ('<div style="display:flex;align-items:flex-end;gap:3px;'
                f'height:50px;width:100%">{bars}</div>')
    if kind == "countdown":
        return (f'<div style="color:{colour}"><div style="font-size:11px;'
                f'opacity:.7">{esc(str(element.get("label", "")))}</div>'
                f'<div style="font-size:22px;font-weight:700">until '
                f'{esc(str(element.get("to", "")))}</div></div>')
    if kind == "clock":
        return (f'<div style="font-size:22px;font-weight:700;'
                f'color:{colour}">{time.strftime("%H:%M")}</div>')
    if kind == "corner":
        return (_html_of(element.get("center") or {}, tint, fg)
                + '<div style="font-size:10px;opacity:.7">'
                + _html_of(element.get("edge") or {}, tint, fg) + "</div>")
    if kind == "spacer":
        return '<div style="flex:1"></div>'
    if kind == "divider":
        return ('<div style="height:1px;width:100%;background:'
                f'color-mix(in srgb, {fg} 20%, transparent)"></div>')
    return ""


def preview_html(widget: dict) -> str:
    """A page that shows WIDGET at each of its sizes, roughly as a phone
    draws it, for the chat it was made in."""

    shown = served(widget)
    tint = shown["tint"]
    background = shown["background"]
    tiles = []
    for size in shown["sizes"]:
        width, height = _FRAMES[size]
        lock = size in LOCK_SIZES
        if lock:
            bg, fg = "#1C1C1E", "#FFFFFF"
        elif background == "tint":
            bg, fg = _css(tint, "blue", "#000"), "#FFFFFF"
        elif background == "dark":
            bg, fg = "#1C1C1E", "#FFFFFF"
        else:
            bg, fg = "#FFFFFF", "#111111"
        radius = 38 if size == "circular" else 10 if lock else 22
        inner = _html_of(shown["views"][size], tint, fg)
        tiles.append(
            f'<figure><div class="tile" style="--bg:{bg};width:{width}px;'
            f'height:{height}px;background:{bg};color:{fg};'
            f'border-radius:{radius}px;padding:{6 if lock else 16}px">'
            f'{inner}</div><figcaption>{size}</figcaption></figure>')
    return (
        "<!doctype html><html><head><meta charset='utf-8'><title>"
        f"{html.escape(shown['name'])}</title><style>"
        "body{margin:0;padding:20px;font:14px -apple-system,system-ui,"
        "sans-serif;background:#E9E6E0;color:#111}"
        "h1{font-size:17px;margin:0 0 4px}p{margin:0 0 16px;opacity:.7}"
        ".tiles{display:flex;flex-wrap:wrap;gap:20px;align-items:flex-start}"
        "figure{margin:0;display:flex;flex-direction:column;gap:8px}"
        "figcaption{font-size:12px;opacity:.6}"
        ".tile{box-sizing:border-box;display:flex;overflow:hidden;"
        "box-shadow:0 2px 12px rgba(0,0,0,.12)}"
        "</style></head><body>"
        f"<h1>{html.escape(shown['name'])}</h1>"
        "<p>On the phone: hold the Home Screen, tap +, pick Flash, then "
        "Made by Flash, and choose this one.</p>"
        f"<div class='tiles'>{''.join(tiles)}</div></body></html>")


GUIDE = """\
A widget is a small view for the user's phone (Home Screen, Lock
Screen) and watch (watch face and Smart Stack), and a Mac's desktop
through the phone. One design shows on all of them: the phone and the
watch draw it in their own controls, and Flash makes the Lock Screen's
and the watch's small sizes from the main layout by itself, keeping its
one big thing big. So design the main layout well and give small sizes
only when they should differ.

What looks good: one idea, one big thing (a number, a ring, a
countdown) with a short caption above it, the widget's icon beside the
caption, the tint used once or twice, nothing that needs reading
closely. A header row is a stack axis h of an icon and caption text.
Small is about 3 short lines; medium is twice as wide (put the big
thing left, a list or bars right); large fits a header, the big thing
and a short list.

Elements (each an object with "type"):
- stack: {"axis": "v"|"h", "spacing": 6, "align": "leading"|"center"|
  "trailing", "items": [elements]}
- text: {"text": "...", "style": "big"|"title"|"headline"|"body"|
  "caption"|"mono", "color": ..., "lines": 2}
- value: a big number: {"value": "{price|0}", "unit": "$", "label":
  "BTC", "trend": "{change}"}  (a trend starting with - shows red;
  $ and other money signs go before the number)
- icon: {"symbol": "flame.fill", "size": 20, "color": "orange"}
  (system symbol names)
- progress: {"value": "{done}", "total": "{goal}", "label": "Steps",
  "style": "bar"|"ring"}
- list: {"items": "{todos}" or ["a", {"title": "b", "detail": "c",
  "done": true}], "max": 4, "checks": true}
- bars: {"values": "{week}", "labels": ["M","T","W","T","F","S","S"]}
- countdown: {"to": "2026-12-25T00:00", "label": "Christmas", "style":
  "relative"|"timer"|"days"|"date"}  (ticks on the phone by itself)
- clock: {"style": "time"|"date"|"weekday"}
- spacer, divider
Colours: primary, secondary, tint, or red, orange, yellow, green, mint,
teal, blue, indigo, purple, pink, brown, gray, white, black, or #RRGGBB.
background: plain (the system's), tint (its colour, white text), dark
or light.

Text and values may name the data: "{name}", "{weather.temp|0}" (0
decimals), "{n|k}" (1.2k), "{share|%}", "{items[0].title}". A value
that is only a name ("{todos}") is that value whole, so a list fills a
list. Give "layout" for every size, or "layouts" with one per size
({"small": ..., "medium": ..., "circular": ...}); a size without one
borrows the nearest, and the small ones are made for it. Sizes: small,
medium, large (Home Screen), circular, rectangular, inline (Lock Screen
and watch), corner (watch face); "home", "lock" or "watch" pick a set.
Default: all.

Fresh data, when the user wants it to change by itself:
- url (+ pick): Flash reads a JSON address itself every "every"
  minutes when a phone or watch looks: {"price": "bitcoin.usd"} picks
  paths. Best when a public address has the numbers.
- keep_fresh (+ every): a spark checks and writes new data with action
  data, for anything that needs looking up, a tool, or the user's mail.
- countdown and clock need neither.
Otherwise give data now; change it later with action data.

After making it, tell the user how to add it. Phone: hold the Home
Screen or Lock Screen, Edit, Add Widget, Flash, Made by Flash, then
hold it, Edit Widget, and pick this one (the Flash app's Settings,
Widgets has the link the first one asks for). Watch: the watch app
brings Flash's widgets over by itself; edit the face or the Smart
Stack, add Flash's Made by Flash, and pick this one.
"""


SCHEMA = {
    "type": "function",
    "function": {
        "name": "widget",
        "description": (
            "Widgets for the user's phone and watch: small views on the "
            "Home Screen, Lock Screen, watch face and Smart Stack (and the "
            "Mac's desktop through the phone), "
            "like a countdown, a price, today's list or a goal ring, made "
            "when they ask for one. Read action guide before the first "
            "one you make. Actions: list; guide; view (its layout and "
            "data); create (name, layout or layouts, data, sizes, tint, "
            "background, icon, url, pick, every, keep_fresh, open); "
            "change (widget and any of those); data (widget, data: "
            "replaces what fills it); keep_fresh (widget, keep_fresh, "
            "every: a spark checks and updates it); preview (shows it in "
            "the chat); link (the link a phone's widget takes); remove."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "description": (
                    "list, guide, view, create, change, data, keep_fresh, "
                    "preview, link or remove.")},
                "widget": {"type": "string", "description":
                           "The widget, by id or name."},
                "name": {"type": "string", "description":
                         "Its name, a few words (create, or change to "
                         "rename)."},
                "about": {"type": "string", "description":
                          "What it is for, in a line."},
                "layout": {"description": (
                    "What it shows at every size: an element tree as "
                    "JSON (see guide).")},
                "layouts": {"description": (
                    "One layout per size, as JSON: {\"small\": ..., "
                    "\"circular\": ...}.")},
                "data": {"description": (
                    "What fills it in, as JSON; text in the layout names "
                    "it as {key}.")},
                "sizes": {"type": "string", "description": (
                    "Where it can go: home, lock, watch, or any of small, "
                    "medium, large, circular, rectangular, inline, corner. "
                    "Default all.")},
                "tint": {"type": "string", "description":
                         "Its colour: a name like orange, or #RRGGBB."},
                "background": {"type": "string", "description":
                               "plain (default), tint, dark or light."},
                "icon": {"type": "string", "description":
                         "A system symbol for it in lists, like "
                         "bitcoinsign.circle."},
                "url": {"type": "string", "description": (
                    "A JSON address Flash reads itself for fresh data.")},
                "pick": {"description": (
                    "With url: data names to paths in its answer, like "
                    "{\"price\": \"bitcoin.usd\"}.")},
                "every": {"type": "string", "description": (
                    "How often it is fresh: 30 (minutes), 2h, hourly, "
                    "daily. At least 15 minutes.")},
                "keep_fresh": {"type": "string", "description": (
                    "Only when the user wants it to update by itself and "
                    "no url has it: what a spark checks, like \"my next "
                    "three meetings\".")},
                "open": {"type": "string", "description": (
                    "Where a tap goes: app (default: this chat), new, "
                    "\"ask: words\" or a web address.")},
            },
            "required": ["action"],
        },
    },
}
