"""The user's health data, from a phone, a watch or any other paired
device's app: what may be read, the little that is kept, and answering
from it when asked.

Off until the owner turns it on. They pick the kinds, and a device sends
only those, as one total or average for each day, never single readings:

  - the command "health" says what is on and which kinds are picked;
  - the device sends its days with "device-health" ({"days": {"steps":
    {"2026-12-30": {"value": 8210}}}}), whenever it has news;
  - it hears the event "health-ask" ({id, kinds, from, until}) when somebody
    asks about them and what is kept may be old, and answers with the same
    "device-health", the ask's id in "ask".

Nothing here knows one app from another (docs/EXTENSIONS.md).

Where it may go. It is the owner's alone: nobody else on a shared Flash
can ask for it, and it is refused in a chat others can open, at a device
everyone uses, and to sparks, sub-agents and other agents, which work
where nobody is looking. A model that doesn't run on this computer never
gets it unless the owner said so (for_model, asked in providers.Client,
so Auto, a fallback or a chat moved to another model is held to it too).
A chat it was used in is kept out of notifications, progress reports,
Recall, dreams and learning, and can't be shared.

What is kept: ~/.flash/health/, readable only by its owner, for as many
days as they chose. Turning health off deletes it.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import math
import os
import re
import secrets
import shutil
import threading
import time
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any, Optional

from .paths import FLASH_DIR

# Each kind: its id, what it is called, the unit it is sent in, and what a
# day's value is: a "sum", an "average", the "latest" reading, a night's
# "sleep" or the day's "workouts".
KINDS: tuple[dict, ...] = (
    {"id": "steps", "label": "Steps", "unit": "steps", "how": "sum",
     "group": "Activity"},
    {"id": "distance", "label": "Walking and running distance",
     "unit": "km", "how": "sum", "group": "Activity"},
    {"id": "active_energy", "label": "Active energy", "unit": "kcal",
     "how": "sum", "group": "Activity"},
    {"id": "exercise", "label": "Exercise minutes", "unit": "min",
     "how": "sum", "group": "Activity"},
    {"id": "stairs", "label": "Flights climbed", "unit": "flights",
     "how": "sum", "group": "Activity"},
    {"id": "workouts", "label": "Workouts", "unit": "min",
     "how": "workouts", "group": "Activity"},
    {"id": "sleep", "label": "Sleep", "unit": "min", "how": "sleep",
     "group": "Rest"},
    {"id": "mindful", "label": "Mindful minutes", "unit": "min",
     "how": "sum", "group": "Rest"},
    {"id": "heart_rate", "label": "Heart rate", "unit": "bpm",
     "how": "average", "group": "Heart and breathing"},
    {"id": "resting_heart_rate", "label": "Resting heart rate",
     "unit": "bpm", "how": "average", "group": "Heart and breathing"},
    {"id": "hrv", "label": "Heart rate variability", "unit": "ms",
     "how": "average", "group": "Heart and breathing"},
    {"id": "blood_oxygen", "label": "Blood oxygen", "unit": "%",
     "how": "average", "group": "Heart and breathing"},
    {"id": "breathing_rate", "label": "Breathing rate",
     "unit": "breaths/min", "how": "average",
     "group": "Heart and breathing"},
    {"id": "cardio_fitness", "label": "Cardio fitness (VO2 max)",
     "unit": "mL/kg/min", "how": "latest", "group": "Heart and breathing"},
    {"id": "weight", "label": "Weight", "unit": "kg", "how": "latest",
     "group": "Body"},
    {"id": "water", "label": "Water", "unit": "mL", "how": "sum",
     "group": "Body"},
)
_KINDS = {k["id"]: k for k in KINDS}
STAGES = ("deep", "core", "rem", "awake")

KEEP_CHOICES = (30, 90, 365)
KEEP_DEFAULT = 90
MOST_DAYS_READ = 366
# A day by day list up to this long; week by week past it.
DAILY = 21
MOST_WORKOUTS = 20
# What came longer ago than this is asked for again before answering, for
# this long, from a device that is awake to hear it.
FRESH = 2 * 60
ASK_SECONDS = 6.0

# The first line of what the tool gives a model: what says, anywhere the
# conversation goes, that this is health data.
MARK = "[Health data: private to the user]"
LEFT_OUT = (
    "[Health data left out. The user keeps it to models that run on this "
    "computer, and you are {model}, which doesn't. Don't guess any "
    "numbers. Tell them they can switch this chat to a model on this "
    "computer, or allow other models in Settings, Memory, Health.]"
)
ANSWER_LEFT_OUT = ("[An answer about the user's health was here. They keep "
                   "that to models that run on this computer.]")
ELSEWHERE = ("[That chat has the user's health data in it, so what it says "
             "stays there. Tell them to open it.]")
# Shown where a reply's words would be, in a notification or a report.
QUIET_SUMMARY = "Your answer is in the chat."

# Set by the web server as it starts: how to tell the devices, and whether
# one is awake to hear.
publish: Optional[Callable[[dict], None]] = None
listening: Optional[Callable[[str], bool]] = None

_lock = threading.RLock()
_waits: dict[str, threading.Event] = {}
_turn = threading.local()


class HealthError(ValueError):
    """Something that can't be done with health data, in words."""


def _today() -> dt.date:
    return dt.datetime.now().astimezone().date()


def _folder() -> Path:
    return FLASH_DIR / "health"


# --- What the owner chose -------------------------------------------------


def _read(name: str) -> dict:
    try:
        found = json.loads((_folder() / name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def _write(name: str, data: dict) -> None:
    """Whole or not at all, and for nobody else on this computer to
    read."""

    folder = _folder()
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    with contextlib.suppress(OSError):
        os.chmod(folder, 0o700)
    made = folder / f".{name}.{secrets.token_hex(4)}"
    fd = os.open(made, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            json.dump(data, out)
        os.replace(made, folder / name)
    except OSError:
        made.unlink(missing_ok=True)
        raise


def settings() -> dict:
    raw = _read("settings.json")
    keep = raw.get("keep_days")
    return {
        "on": raw.get("on") is True,
        "kinds": [k["id"] for k in KINDS
                  if k["id"] in (raw.get("kinds") or [])],
        "elsewhere": raw.get("on") is True and raw.get("elsewhere") is True,
        "keep_days": keep if keep in KEEP_CHOICES else KEEP_DEFAULT,
        # Nothing from before this day is taken: what was deleted stays so.
        "since": _day(raw.get("since")) or "",
    }


def on() -> bool:
    return settings()["on"]


def change(*, on: Optional[bool] = None, kinds: Any = None,
           elsewhere: Optional[bool] = None,
           keep_days: Any = None) -> dict:
    """Change what is on. Off, everything kept is deleted, and so is that
    of a kind no longer picked."""

    with _lock:
        now = settings()
        if on is False:
            shutil.rmtree(_folder(), ignore_errors=True)
            return settings()
        if on is True:
            now["on"] = True
        if kinds is not None:
            if not isinstance(kinds, (list, tuple)):
                raise HealthError("Say which kinds, as a list.")
            unknown = [str(k) for k in kinds if k not in _KINDS]
            if unknown:
                raise HealthError(
                    f"Flash knows no kind of health data called {unknown[0]}."
                )
            now["kinds"] = [k["id"] for k in KINDS if k["id"] in kinds]
        if elsewhere is not None:
            now["elsewhere"] = elsewhere is True
        if keep_days is not None:
            if keep_days not in KEEP_CHOICES:
                raise HealthError("Keep it for "
                                  + ", ".join(map(str, KEEP_CHOICES))
                                  + " days.")
            now["keep_days"] = keep_days
        if not now["on"]:
            raise HealthError("Turn health data on first.")
        _write("settings.json", now)
        _prune()
        return settings()


def delete(today: Optional[dt.date] = None) -> dict:
    """Everything kept, gone. Health stays on, and starts again from
    today."""

    with _lock:
        (_folder() / "days.json").unlink(missing_ok=True)
        now = settings()
        if now["on"]:
            now["since"] = (today or _today()).isoformat()
            _write("settings.json", now)
        return settings()


def _oldest(now: dict, today: Optional[dt.date] = None) -> str:
    """The first day that is kept."""

    first = (today or _today()) - dt.timedelta(
        days=now["keep_days"] - 1)
    return max(first.isoformat(), now["since"])


def _prune(today: Optional[dt.date] = None) -> None:
    held = _read("days.json")
    days = held.get("days") if isinstance(held.get("days"), dict) else {}
    if not days:
        return
    now = settings()
    oldest = _oldest(now, today)
    left = {kind: {d: v for d, v in found.items() if d >= oldest}
            for kind, found in days.items()
            if kind in now["kinds"] and isinstance(found, dict)}
    left = {kind: found for kind, found in left.items() if found}
    if left != days:
        _write("days.json", {**held, "days": left})


# --- What a device sends --------------------------------------------------


def _day(value: Any) -> Optional[str]:
    try:
        return dt.date.fromisoformat(str(value or "")).isoformat()
    except ValueError:
        return None


def _number(value: Any, most: float = 1e6) -> Optional[float]:
    if isinstance(value, bool):
        return None
    try:
        found = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(found) or not 0 <= found <= most:
        return None
    return round(found, 3)


def _clock(value: Any) -> str:
    """"23:41" as it is, or ""."""

    said = str(value or "")
    return said if re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", said) else ""


def _clean(kind: dict, raw: Any) -> Any:
    """One day of KIND as a device said it, kept to its known shape; None
    for one that says nothing."""

    if kind["how"] == "workouts":
        found = []
        for one in raw if isinstance(raw, list) else []:
            minutes = _number(one.get("minutes"), 2880) \
                if isinstance(one, dict) else None
            if minutes is None:
                continue
            what = " ".join(re.sub(r"[^\w /&-]", " ",
                                   str(one.get("type") or "")).split())[:40]
            kept: dict[str, Any] = {"type": what or "Workout",
                                    "minutes": minutes}
            if _clock(one.get("start")):
                kept["start"] = one["start"]
            for key in ("energy", "distance"):
                more = _number(one.get(key))
                if more:
                    kept[key] = more
            found.append(kept)
        return found[:MOST_WORKOUTS] or None
    if not isinstance(raw, dict):
        return None
    value = _number(raw.get("value"))
    if value is None:
        return None
    out: dict[str, Any] = {"value": value}
    if kind["how"] == "average":
        for key in ("min", "max"):
            more = _number(raw.get(key))
            if more is not None:
                out[key] = more
    if kind["how"] == "sleep":
        for key in STAGES:
            more = _number(raw.get(key), 2880)
            if more is not None:
                out[key] = more
        for key in ("start", "end"):
            if _clock(raw.get(key)):
                out[key] = raw[key]
    return out


def report(device: str, name: str, body: dict,
           today: Optional[dt.date] = None,
           now: Optional[float] = None) -> dict:
    """Keep the days DEVICE (its id, NAME as the user knows it) sent, of
    the kinds that are picked, and say what to send next time."""

    if not device:
        raise HealthError("Only a paired device can send health data.")
    with _lock:
        chosen = settings()
        if not chosen["on"]:
            raise HealthError("Health data is off in Flash's settings, so "
                              "nothing was kept.")
        held = _read("days.json")
        days = held.get("days")
        days = days if isinstance(days, dict) else {}
        oldest = _oldest(chosen, today)
        newest = ((today or _today())
                  + dt.timedelta(days=1)).isoformat()
        sent = body.get("days")
        came = False
        for kind_id, found in (sent if isinstance(sent, dict)
                               else {}).items():
            if kind_id not in chosen["kinds"] or not isinstance(found, dict):
                continue
            came = True
            kept = days.setdefault(kind_id, {})
            for day, raw in found.items():
                date = _day(day)
                if date is None or not oldest <= date <= newest:
                    continue
                clean = _clean(_KINDS[kind_id], raw)
                if clean is None:
                    # Nothing there any more: deleted on the device.
                    kept.pop(date, None)
                else:
                    kept[date] = clean
        us = body.get("measure")
        _write("days.json", {
            "days": {k: v for k, v in days.items() if v},
            "measure": us if us in ("us", "metric")
            else held.get("measure", "metric"),
            # One that couldn't read any now (a locked phone) brought no news.
            **({"device": device,
                "name": " ".join(str(name or "").split())[:40]
                or "Your device",
                "at": time.time() if now is None else now} if came else
               {k: held[k] for k in ("device", "name", "at") if k in held}),
        })
        _prune(today)
        waiting = _waits.get(str(body.get("ask") or ""))
    if waiting is not None:
        waiting.set()
    return {"on": True, "kinds": chosen["kinds"], "from": oldest}


def refresh(kinds: list[str], first: str, last: str,
            wait: float = ASK_SECONDS) -> bool:
    """Ask the device that last sent some to send KINDS again, when it is
    awake and what is kept is not from just now. Whether it did."""

    held = _read("days.json")
    device = str(held.get("device") or "")
    if (not device or publish is None or listening is None
            or time.time() - float(held.get("at") or 0) < FRESH
            or not listening(device)):
        return False
    ident = secrets.token_hex(4)
    done = threading.Event()
    with _lock:
        _waits[ident] = done
    try:
        publish({"type": "health-ask", "to": device, "id": ident,
                 "kinds": kinds, "from": first, "until": last})
        return done.wait(wait)
    except Exception:  # noqa: BLE001 -- answered from what is kept
        return False
    finally:
        with _lock:
            _waits.pop(ident, None)


# --- Where a model runs ---------------------------------------------------


def runs_here(model: str, host: str) -> bool:
    """Whether MODEL, asked at HOST, runs on this computer."""

    from .lookback import local_host  # deferred: it imports a lot

    name = str(model or "").strip().lower()
    if name.startswith("@"):
        return False
    # A model of Ollama's own cloud is asked for on this computer too.
    if name.endswith(("-cloud", ":cloud")):
        return False
    return local_host(host)


def _part(message: Any, key: str) -> Any:
    return message.get(key) if isinstance(message, dict) \
        else getattr(message, key, None)


def private(message: Any) -> bool:
    """Whether MESSAGE carries health data: what the tool gave, or an
    answer in a chat that used it."""

    if isinstance(message, dict) and message.get("health"):
        return True
    return _part(message, "role") == "tool" and \
        str(_part(message, "content") or "").startswith(MARK)


def in_messages(messages: Any) -> bool:
    return any(private(m) for m in messages or [])


def for_model(messages: Any, model: str, host: str) -> Any:
    """MESSAGES as MODEL, asked at HOST, may have them: with what says
    something of the user's health taken out, unless it runs on this
    computer or they let others have it."""

    if not in_messages(messages) or runs_here(model, host) \
            or settings()["elsewhere"]:
        return messages
    return without(messages, LEFT_OUT.format(model=model or "a model"))


def without(messages: Any, tool_said: str = "[Health data left out.]"
            ) -> list:
    """MESSAGES with every word of the user's health taken out."""

    out = []
    for message in messages or []:
        if private(message):
            said = tool_said if _part(message, "role") == "tool" \
                else ANSWER_LEFT_OUT
            if not isinstance(message, dict):
                message = message.model_dump(exclude_none=True)
            message = {**message, "content": said}
            message.pop("thinking", None)
        out.append(message)
    return out


def keep_in(messages: list) -> None:
    """In a conversation that used health data, Flash's own words may say
    some of it: marked, so they go no further than the data does."""

    since = next((i for i, m in enumerate(messages) if private(m)), None)
    for message in messages[since:] if since is not None else []:
        if isinstance(message, dict) and message.get("role") == "assistant":
            message["health"] = True


# --- For the settings page ------------------------------------------------


def _goes_to(model: str, host: str) -> dict:
    """Where health data would go with MODEL, in words."""

    if not model:
        return {"model": "", "here": True, "says": (
            "No model is picked yet. One that runs on this computer keeps "
            "health data on it.")}
    if runs_here(model, host):
        return {"model": model, "here": True, "says": (
            f"Your model, {model}, runs on this computer, so health data "
            "stays between this computer and your device.")}
    return {"model": model, "here": False, "says": (
        f"Your model, {model}, does not run on this computer. If you let it "
        "see health data, the numbers Flash reads to answer you, and its "
        "answers about them, are sent to whoever runs that model, under "
        "their terms. Flash can't take them back.")}


def status(model: str = "", host: str = "") -> dict:
    """What is on and how much is kept, never what it says."""

    now = settings()
    held = _read("days.json") if now["on"] else {}
    days = held.get("days") if isinstance(held.get("days"), dict) else {}
    every = sorted({d for found in days.values() for d in found})
    return {
        **now,
        "catalog": [{k: v for k, v in kind.items() if k != "how"}
                    for kind in KINDS],
        "keep_choices": list(KEEP_CHOICES),
        "from": _oldest(now),
        "goes_to": _goes_to(model, host),
        "kept": {
            "days": len(every), "first": every[0] if every else "",
            "last": every[-1] if every else "",
            "kinds": [k["id"] for k in KINDS if days.get(k["id"])],
            "device": str(held.get("name") or ""),
            "at": float(held.get("at") or 0),
        },
    }


# --- Answering ------------------------------------------------------------


@contextlib.contextmanager
def asked_in(chat: str = "", refuse: str = "", aloud_elsewhere: bool = False):
    """The turn on this thread is the user's own, where they read the
    answer. REFUSE: why it still can't have health data. ALOUD_ELSEWHERE:
    its answer is spoken by a voice that doesn't run on this computer."""

    before = getattr(_turn, "now", None)
    _turn.now = {"chat": chat, "refuse": refuse,
                 "aloud_elsewhere": aloud_elsewhere}
    try:
        yield
    finally:
        _turn.now = before


SHARED = ("Error: not read. Other people can open this chat, so health data "
          "stays out of it. Tell the user to ask in a chat of their own.")
NOT_ASKED = ("Error: not read. Health data is only for the user's own chat "
             "with Flash, not for work done on the side.")
OFF = ("Health data is off, and nothing was read. Tell the user how to turn "
       "it on: in the Flash app on their phone, Settings, Health, where they "
       "pick what Flash may read. Never guess any numbers.")


def _count(value: float) -> str:
    return f"{value:,.0f}" if value >= 100 or value == int(value) \
        else f"{value:.1f}"


def _minutes(value: float) -> str:
    hours, left = divmod(round(value), 60)
    if not hours:
        return f"{left} min"
    return f"{hours} h {left} min" if left else f"{hours} h"


def _shown(kind: dict, value: float, us: bool) -> str:
    """VALUE of KIND in the units the user goes by."""

    unit = kind["unit"]
    if us and unit == "km":
        value, unit = value / 1.609344, "mi"
    elif us and unit == "kg":
        value, unit = value * 2.2046226, "lb"
    elif us and unit == "mL":
        value, unit = value / 29.5735, "fl oz"
    if unit == "min":
        return _minutes(value)
    if unit in ("km", "mi", "kg", "lb"):
        return f"{value:.1f} {unit}"
    return f"{_count(value)}{'' if unit == '%' else ' '}{unit}"


def _workout(one: dict, us: bool) -> str:
    said = f"{one['type']}, {_minutes(one['minutes'])}"
    if one.get("start"):
        said += f" at {one['start']}"
    if one.get("distance"):
        said += ", " + _shown(_KINDS["distance"], one["distance"], us)
    if one.get("energy"):
        said += f", {_count(one['energy'])} kcal"
    return said


def _one_day(kind: dict, found: Any, us: bool) -> str:
    if kind["how"] == "workouts":
        return "; ".join(_workout(w, us) for w in found)
    said = _shown(kind, found["value"], us)
    if kind["how"] == "average" and "min" in found and "max" in found:
        said += f" ({_count(found['min'])} to {_count(found['max'])})"
    if kind["how"] == "sleep":
        more = []
        if found.get("start") and found.get("end"):
            more.append(f"{found['start']} to {found['end']}")
        more += [f"{key} {_minutes(found[key])}" for key in STAGES
                 if found.get(key)]
        if more:
            said += f" ({', '.join(more)})"
    return said


def _value(kind: dict, found: Any) -> float:
    return sum(w["minutes"] for w in found) if kind["how"] == "workouts" \
        else found["value"]


def _between(days: dict, first: dt.date, last: dt.date) -> list[tuple]:
    return [(d, days[d]) for d in sorted(days)
            if first.isoformat() <= d <= last.isoformat()]


def _mean(kind: dict, rows: Iterable[tuple]) -> Optional[float]:
    values = [_value(kind, found) for _, found in rows]
    return sum(values) / len(values) if values else None


def _name_day(day: str, today: dt.date) -> str:
    date = dt.date.fromisoformat(day)
    if date == today:
        return "today"
    return f"{date:%a} {date:%b} {date.day}"


def _describe(kind: dict, days: dict, first: dt.date, last: dt.date,
              today: dt.date, us: bool) -> list[str]:
    """KIND from FIRST to LAST in a few lines: the days, or the weeks of a
    long stretch, and how it compares with the stretch before."""

    rows = _between(days, first, last)
    head = kind["label"]
    if not rows:
        return [f"{head}: nothing for these days."]
    span = (last - first).days + 1
    # A day that isn't over would drag a daily total's average down.
    whole = [r for r in rows if not (
        r[0] == today.isoformat() and kind["how"] in ("sum", "workouts"))]
    lines = []
    if span <= DAILY:
        lines.append(f"{head}:")
        for day, found in rows:
            so_far = " so far" if day == today.isoformat() \
                and kind["how"] in ("sum", "workouts") else ""
            lines.append(f"- {_name_day(day, today)}{so_far}: "
                         f"{_one_day(kind, found, us)}")
    else:
        lines.append(f"{head}, week by week, "
                     + ("minutes in all:" if kind["how"] == "workouts"
                        else "a day on average:"))
        start = first
        while start <= last:
            end = min(start + dt.timedelta(days=6), last)
            week = _between(dict(whole), start, end)
            if week:
                total = sum(_value(kind, f) for _, f in week)
                value = total if kind["how"] == "workouts" \
                    else total / len(week)
                lines.append(
                    f"- {_name_day(start.isoformat(), today)} to "
                    f"{_name_day(end.isoformat(), today)}: "
                    f"{_shown(kind, value, us)} ({len(week)} "
                    f"{'day' if len(week) == 1 else 'days'})")
            start = end + dt.timedelta(days=1)
    if kind["how"] == "workouts":
        done = sum(len(found) for _, found in rows)
        lines.append(f"  In all: {done}, "
                     + _minutes(sum(_value(kind, f) for _, f in rows)))
        return lines
    mean = _mean(kind, whole)
    if len(whole) > 1 and mean is not None:
        said = f"  Average of {len(whole)} days: {_shown(kind, mean, us)}"
        earlier = _between(days, first - dt.timedelta(days=span),
                           first - dt.timedelta(days=1))
        was = _mean(kind, earlier)
        if was and len(earlier) >= max(2, span // 3):
            said += (f". The {span} days before: {_shown(kind, was, us)}"
                     f" ({(mean - was) / was * 100:+.0f}%)")
        lines.append(said)
    return lines


def _ago(seconds: float) -> str:
    if seconds < 120:
        return "just now"
    if seconds < 2 * 3600:
        return f"{int(seconds // 60)} minutes ago"
    if seconds < 2 * 86400:
        return f"{int(seconds // 3600)} hours ago"
    return f"{int(seconds // 86400)} days ago"


def _wanted(said: Any, chosen: list[str]) -> list[str]:
    """The kinds asked for, by id or by name; every picked one for none."""

    parts = said if isinstance(said, (list, tuple)) \
        else re.split(r"[,\n]", str(said or ""))
    found: list[str] = []
    for part in parts:
        word = " ".join(str(part).lower().replace("_", " ").split())
        if not word or word == "all":
            continue
        match = next(
            (k["id"] for k in KINDS if word in (
                k["id"].replace("_", " "), k["label"].lower())), "") or next(
            (k["id"] for k in KINDS if word in k["label"].lower()), "")
        if not match:
            raise HealthError(
                f"Flash knows no kind of health data called {word}. It "
                "knows: " + ", ".join(k["id"] for k in KINDS) + ".")
        if match not in found:
            found.append(match)
    return found or list(chosen)


def read(kinds: Any = "", days: Any = 7, end: str = "",
         today: Optional[dt.date] = None) -> str:
    """What is known of KINDS over the DAYS up to END (today by default),
    in words, for the model."""

    chosen = settings()
    if not chosen["on"]:
        return OFF
    today = today or _today()
    wanted = _wanted(kinds, chosen["kinds"])
    may = [k for k in wanted if k in chosen["kinds"]]
    closed = [_KINDS[k]["label"] for k in wanted if k not in may]
    try:
        span = max(1, min(MOST_DAYS_READ, int(days or 7)))
    except (TypeError, ValueError):
        raise HealthError("days is a number of days.") from None
    if end and not _day(end):
        raise HealthError("end is a date, like 2026-12-30.")
    last = min(dt.date.fromisoformat(_day(end) or today.isoformat()), today)
    first = last - dt.timedelta(days=span - 1)
    if may and last >= today - dt.timedelta(days=1):
        refresh(may, first.isoformat(), last.isoformat())
    held = _read("days.json")
    kept = held.get("days") if isinstance(held.get("days"), dict) else {}
    us = held.get("measure") == "us"
    lines = [MARK]
    empty = []
    for kind_id in may:
        if not kept.get(kind_id):
            empty.append(_KINDS[kind_id]["label"])
            continue
        lines += _describe(_KINDS[kind_id], kept[kind_id], first, last,
                           today, us)
    if empty:
        lines.append(
            "Nothing has come for: " + ", ".join(empty) + ". Either there "
            "is none, or the phone was not allowed to read it (on an "
            "iPhone: Settings, Privacy & Security, Health, Flash).")
    if closed:
        lines.append(
            "Not picked by the user, so not read: " + ", ".join(closed)
            + ". They can add it in the Flash app: Settings, Health.")
    if held.get("at"):
        lines.append(f"From {held.get('name') or 'their device'}, sent "
                     f"{_ago(time.time() - float(held['at']))}.")
    oldest = _oldest(chosen, today)
    if first.isoformat() < oldest:
        lines.append(f"Flash keeps nothing from before {oldest}.")
    lines.append(
        "Answer only what was asked, with these numbers and no others. You "
        "are not a doctor: say what the numbers show, never what illness "
        "they mean, and for something that worries them or is far from "
        "their usual, say to ask a doctor. Don't put them in a search, a "
        "file, a message, a widget, a memory or another chat unless the "
        "user asks for that.")
    return "\n".join(lines)


def used() -> None:
    """Health data was given to the turn on this thread: what is told of
    the turn elsewhere says none of it."""

    from . import progress

    progress.hush(QUIET_SUMMARY)


def tool(kinds: Any = "", days: Any = 7, end: str = "") -> str:
    """The "health" tool, on the user's own turn."""

    from . import access, people

    now = getattr(_turn, "now", None)
    if now is None or access.restricted() or (
            people.enabled() and people.current() not in (
                None, people.OWNER)):
        return NOT_ASKED
    if now["refuse"]:
        return now["refuse"]
    if not on():
        return OFF
    if now["aloud_elsewhere"] and not settings()["elsewhere"]:
        return ("Error: not read. Answers are spoken by a voice that doesn't "
                "run on this computer, and the user keeps health data on it. "
                "Tell them to ask by typing, or to allow it in Settings, "
                "Memory, Health.")
    said = read(kinds, days, str(end or "").strip())
    if said.startswith(MARK):
        used()
    return said


SCHEMA: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "health",
        "description": (
            "The user's own health data, from their phone and watch: "
            "steps, distance, energy, exercise, flights, workouts, sleep, "
            "heart rate, resting heart rate, heart rate variability, blood "
            "oxygen, breathing rate, cardio fitness, weight, water, mindful "
            "minutes. Gives each day (week by week past 3 weeks), the "
            "average, and how it compares with the stretch before. Call it "
            "only when they ask about themselves, for only the kinds and "
            "days they asked about, and never guess a number."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "kinds": {"type": "string", "description": (
                    "Which, by commas: " + ", ".join(k["id"] for k in KINDS)
                    + ". Empty: all they picked.")},
                "days": {"type": "integer", "description": (
                    "How many days back, today included. 1: today. Last "
                    "night's sleep counts as today's.")},
                "end": {"type": "string", "description": (
                    "The last day, YYYY-MM-DD. Empty: today.")},
            },
        },
    },
}

# Offered while health is off, so asking says how to turn it on.
SCHEMA_OFF: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "health",
        "description": (
            "The user's steps, sleep, heart rate and other health data. Off "
            "for now: call it when they ask about theirs, to tell them how "
            "to turn it on."),
        "parameters": {"type": "object", "properties": {}},
    },
}


def schema() -> dict[str, Any]:
    return SCHEMA if on() else SCHEMA_OFF
