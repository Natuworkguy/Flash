"""Automations: when something happens, Flash does things by itself.

An automation is a name, its triggers and its blocks. Any one trigger
starts it: a time of day, a schedule, Flash starting, the tunnel going on
or off, the network changing, the charger, an app opening, a file
changing, a new email or iMessage, a call, a device at home, someone
coming home, a timer ringing, a message to Flash, or an event any app
sends. Then its blocks run, top to bottom, the way a phone's shortcuts
do: an action (turn the tunnel on, say something, ask Flash, run a
command, a device at home...), a wait, a repeat, a stop, or an if block
that checks conditions and runs its "then" blocks or its "otherwise"
ones. Blocks nest: an if inside a repeat inside an if.

Every kind of trigger, condition and action is kept in one registry,
open to the rest of Flash and to extensions alike: register_trigger,
register_condition and register_action add one, and emit() tells the
automations that something happened. An extension declares its own in
its manifest under "automations" (docs/EXTENSIONS.md): its actions and
conditions are programs it runs, its triggers either a program looked at
every so often or an event it sends Flash (the "automation-event"
command, with its FLASH_WEB_TOKEN). Nothing here knows any app by name.

Text in a block can carry {trigger.<key>} (what the trigger said, like
{trigger.text} for a new email), {time}, {date}, {automation} and
{repeat} (the turn of the repeat it is in).

Kept in ~/.flash/automations.json. Nothing runs until the engine is
started (by the web server), and an automation that is off never runs.
"""

from __future__ import annotations

import copy
import datetime as dt
import json
import os
import re
import shlex
import socket
import subprocess  # nosec B404
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from . import cron, paths

MOST_AUTOMATIONS = 100
MOST_TRIGGERS = 10
MOST_BLOCKS = 150          # in one automation, nested ones counted
MOST_DEPTH = 8             # ifs and repeats inside each other
MOST_STEPS = 2000          # blocks one run may go through, repeats counted
MOST_REPEAT = 500
MOST_WAIT = 24 * 3600      # one wait, in seconds
MOST_RUNS = 10             # kept per automation
LOG_LINES = 120            # kept per run
LINE_CHARS = 400
TEXT_CHARS = 4000
NAME_CHARS = 80
TICK = 10.0                # seconds between looks at the clock and polls
CHAIN_DEPTH = 5            # automations starting automations, at most
DAYS = ("sun", "mon", "tue", "wed", "thu", "fri", "sat")
DAY_WORDS = ("Sundays", "Mondays", "Tuesdays", "Wednesdays", "Thursdays",
             "Fridays", "Saturdays")
FIELD_TYPES = ("text", "long", "number", "select", "switch", "time", "days")
GROUPS = ("Time", "Flash", "Network", "Device", "Home", "Messages", "Apps",
          "Logic", "Extensions")

_lock = threading.RLock()


class AutomationError(ValueError):
    pass


class _Stopped(Exception):
    """The run was stopped, by its Stop block or by the user."""


# The registry ----------------------------------------------------------------


@dataclass
class Field:
    """One thing the user fills in on a block: its id, what it is called,
    and what kind of control it is (FIELD_TYPES). OPTIONS for a select
    are (value, label) pairs, or a function giving them when asked."""

    id: str
    label: str
    type: str = "text"
    options: Any = ()
    default: Any = ""
    placeholder: str = ""
    help: str = ""
    low: Optional[float] = None
    high: Optional[float] = None

    def choices(self) -> list[tuple[str, str]]:
        given = self.options() if callable(self.options) else self.options
        found = []
        for item in given or ():
            if isinstance(item, (tuple, list)) and len(item) == 2:
                found.append((str(item[0]), str(item[1])))
            else:
                found.append((str(item), str(item)))
        return found

    def clean(self, value: Any) -> Any:
        if self.type == "switch":
            if isinstance(value, str):
                return value.strip().lower() in ("1", "true", "yes", "on")
            return bool(value) if value is not None else bool(self.default)
        if self.type == "number":
            if value in (None, ""):
                value = self.default
            try:
                number = float(value)
            except (TypeError, ValueError):
                raise AutomationError(
                    f"{self.label} has to be a number.") from None
            if self.low is not None and number < self.low:
                number = self.low
            if self.high is not None and number > self.high:
                number = self.high
            return int(number) if number == int(number) else number
        if self.type == "days":
            return _days(value if value not in (None, "") else self.default)
        if self.type == "time":
            text = str(value if value not in (None, "") else
                       self.default or "").strip()
            if not text:
                return ""
            hour, minute = _clock_time(text)
            return f"{hour:02d}:{minute:02d}"
        text = "" if value is None else str(value)
        if self.type == "select":
            text = text.strip() or str(self.default or "")
            known = [v for v, _ in self.choices()]
            # A list that is made when asked (the routines, say) may not
            # have it yet: kept, and said at the run if it is gone.
            if known and text not in known and not callable(self.options):
                raise AutomationError(
                    f"{self.label}: {text!r} is not one of "
                    + ", ".join(repr(v) for v in known) + ".")
            return text
        limit = TEXT_CHARS if self.type == "long" else 600
        return text.strip()[:limit]

    def summary(self) -> dict:
        found = {"id": self.id, "label": self.label, "type": self.type,
                 "default": self.default, "placeholder": self.placeholder,
                 "help": self.help}
        if self.type == "select":
            found["options"] = [{"value": v, "label": label}
                                for v, label in self.choices()]
        if self.low is not None:
            found["low"] = self.low
        if self.high is not None:
            found["high"] = self.high
        return found


@dataclass
class Kind:
    """A kind of trigger, condition or action.

    WORDS says a block of it in a few words, from its values. AVAILABLE
    says why it can't be used here ("" when it can).

    A trigger is one of three MODEs. "clock": CRON gives its cron line,
    from its values, and it starts on each time that line names. "poll":
    READ is called every EVERY seconds with its values and a dict of its
    own to keep things in, and gives where things stand; FIRED, given its
    values, the last state and the new one, gives what to tell the run
    (a dict) when it should start, else None. The first look only
    learns. "event": it starts when emit(EVENT, data) is called and
    MATCHES, given its values and the data, says yes.

    A condition's CHECK, given its values and the run, says yes or no.
    An action's RUN, given its values and the run, does it and says what
    it did in a few words, or raises to stop the run."""

    name: str
    title: str
    group: str = "Flash"
    about: str = ""
    fields: list[Field] = field(default_factory=list)
    icon: str = "bolt"
    words: Optional[Callable[[dict], str]] = None
    available: Optional[Callable[[], str]] = None
    extension: str = ""
    # triggers
    mode: str = ""
    cron: Optional[Callable[[dict], str]] = None
    read: Optional[Callable[[dict, dict], Any]] = None
    fired: Optional[Callable[[dict, Any, Any], Optional[dict]]] = None
    every: float = 30.0
    event: str = ""
    matches: Optional[Callable[[dict, dict], bool]] = None
    # conditions
    check: Optional[Callable[[dict, Run], bool]] = None
    # actions
    run: Optional[Callable[[dict, Run], str]] = None

    def say(self, values: dict) -> str:
        if self.words is not None:
            try:
                said = self.words(values)
            except Exception:  # noqa: BLE001 (a summary, never a failure)
                said = ""
            if said:
                return said
        return self.title

    def why_not(self) -> str:
        if self.available is None:
            return ""
        try:
            return self.available() or ""
        except Exception as exc:  # noqa: BLE001
            return str(exc)

    def clean(self, given: Any) -> dict:
        given = given if isinstance(given, dict) else {}
        return {f.id: f.clean(given.get(f.id)) for f in self.fields}

    def summary(self) -> dict:
        return {"name": self.name, "title": self.title, "group": self.group,
                "about": self.about, "icon": self.icon,
                "extension": self.extension, "mode": self.mode,
                "available": self.why_not(),
                "fields": [f.summary() for f in self.fields]}


TRIGGERS: dict[str, Kind] = {}
CONDITIONS: dict[str, Kind] = {}
ACTIONS: dict[str, Kind] = {}
_changed: list[Callable[[], None]] = []


def _register(table: dict, kind: Kind) -> Kind:
    if not re.fullmatch(r"[a-z][a-z0-9_.-]{0,63}", kind.name):
        raise AutomationError(f"{kind.name!r} is not a name for a kind.")
    for f in kind.fields:
        if f.type not in FIELD_TYPES:
            raise AutomationError(f"{kind.name}: {f.type!r} is not a field "
                                  "type.")
    table[kind.name] = kind
    return kind


def register_trigger(kind: Kind) -> Kind:
    """Add a kind of trigger: any part of Flash, or an extension through
    its manifest. One with the same name is replaced."""

    if kind.mode not in ("clock", "poll", "event"):
        raise AutomationError(f"{kind.name}: a trigger's mode is clock, "
                              "poll or event.")
    if kind.mode == "clock" and kind.cron is None:
        raise AutomationError(f"{kind.name}: a clock trigger needs cron.")
    if kind.mode == "poll" and (kind.read is None or kind.fired is None):
        raise AutomationError(f"{kind.name}: a poll trigger needs read and "
                              "fired.")
    if kind.mode == "event" and not kind.event:
        kind.event = kind.name
    return _register(TRIGGERS, kind)


def register_condition(kind: Kind) -> Kind:
    if kind.check is None:
        raise AutomationError(f"{kind.name}: a condition needs check.")
    return _register(CONDITIONS, kind)


def register_action(kind: Kind) -> Kind:
    if kind.run is None:
        raise AutomationError(f"{kind.name}: an action needs run.")
    return _register(ACTIONS, kind)


def unregister(name: str) -> None:
    for table in (TRIGGERS, CONDITIONS, ACTIONS):
        table.pop(name, None)


def catalog() -> dict:
    """Every kind there is, for the editor's library, extensions' own
    brought up to date first."""

    load_extensions()
    return {
        "triggers": [k.summary() for k in TRIGGERS.values()],
        "conditions": [k.summary() for k in CONDITIONS.values()],
        "actions": [k.summary() for k in ACTIONS.values()],
        "groups": list(GROUPS),
    }


# The host: what only the running web server can do ---------------------------


class Host:
    """What an action reaches through the server that runs Flash: the
    tunnel, a chat, the page's notes. Each is None until the server
    sets it (set_host); an action needing one that isn't set says so."""

    tunnel_set: Optional[Callable[[str, str], str]] = None
    tunnel_state: Optional[Callable[[], dict]] = None
    ask: Optional[Callable[[str, str], str]] = None
    note: Optional[Callable[[str, str], None]] = None
    publish: Optional[Callable[[dict], None]] = None


host = Host()


def set_host(**given: Optional[Callable]) -> None:
    for name, fn in given.items():
        if not hasattr(Host, name):
            raise AttributeError(name)
        setattr(host, name, fn)


def _needs(name: str) -> Callable:
    fn = getattr(host, name, None)
    if fn is None:
        raise AutomationError("That needs Flash's web server running.")
    return fn


def _tell(title: str, text: str) -> None:
    """A note for the user: on the page and the desktop."""

    if host.note is not None:
        try:
            host.note(title, text)
            return
        except Exception:  # noqa: BLE001, S110  # nosec B110
            pass
    try:
        from .notify import desktop

        desktop(title, text)
    except Exception:  # noqa: BLE001, S110  # nosec B110
        pass


def _news() -> None:
    if host.publish is not None:
        try:
            host.publish({"type": "automations"})
        except Exception:  # noqa: BLE001, S110  # nosec B110
            pass
    for fn in list(_changed):
        try:
            fn()
        except Exception:  # noqa: BLE001, S110  # nosec B110
            pass


def on_change(fn: Callable[[], None]) -> None:
    _changed.append(fn)


# Keeping them ----------------------------------------------------------------


def _path() -> Path:
    return paths.FLASH_DIR / "automations.json"


def _read() -> list[dict]:
    try:
        data = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(data, list):
        return []
    return [a for a in data if isinstance(a, dict) and a.get("id")]


def _write(every: list[dict]) -> None:
    target = _path()
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_suffix(".json.tmp")
    temp.write_text(json.dumps(every, indent=1), encoding="utf-8")
    paths.replace(temp, target)


def all_automations() -> list[dict]:
    with _lock:
        return _read()


def find(key: str) -> Optional[dict]:
    """The automation with id KEY, else the one named KEY (any case)."""

    key = str(key or "").strip()
    every = all_automations()
    for found in every:
        if found["id"] == key:
            return found
    low = key.lower()
    return next((a for a in every if str(a.get("name", "")).lower() == low),
                None)


def _plain(text: Any, limit: int) -> str:
    return " ".join(str(text or "").split())[:limit]


def _clean_trigger(given: Any) -> dict:
    if not isinstance(given, dict):
        raise AutomationError("A trigger has to be an object.")
    name = str(given.get("kind") or given.get("trigger") or "").strip()
    kind = TRIGGERS.get(name)
    if kind is None:
        raise AutomationError(f"There is no trigger called {name!r}.")
    return {"kind": name, "with": kind.clean(given.get("with"))}


def _clean_condition(given: Any) -> dict:
    if not isinstance(given, dict):
        raise AutomationError("A condition has to be an object.")
    name = str(given.get("kind") or given.get("condition") or "").strip()
    kind = CONDITIONS.get(name)
    if kind is None:
        raise AutomationError(f"There is no condition called {name!r}.")
    return {"kind": name, "with": kind.clean(given.get("with")),
            "not": bool(given.get("not"))}


def _clean_blocks(given: Any, depth: int, count: list[int]) -> list[dict]:
    if given in (None, ""):
        return []
    if not isinstance(given, list):
        raise AutomationError("Blocks have to be a list.")
    if depth > MOST_DEPTH:
        raise AutomationError(f"Blocks go at most {MOST_DEPTH} deep.")
    found = []
    for block in given:
        count[0] += 1
        if count[0] > MOST_BLOCKS:
            raise AutomationError(f"An automation has at most {MOST_BLOCKS} "
                                  "blocks.")
        if not isinstance(block, dict):
            raise AutomationError("A block has to be an object.")
        what = str(block.get("kind") or "action").strip()
        # Kept or made anew: the editor keys its drag and drop by it.
        made = {"id": _block_id(block.get("id")), "kind": what}
        if what == "action":
            name = str(block.get("action") or "").strip()
            kind = ACTIONS.get(name)
            if kind is None:
                raise AutomationError(f"There is no action called {name!r}.")
            made.update(action=name, **{"with": kind.clean(block.get("with"))})
        elif what == "if":
            conditions = block.get("conditions") or []
            if not isinstance(conditions, list) or not conditions:
                raise AutomationError("An if block needs a condition.")
            made.update(
                match="any" if block.get("match") == "any" else "all",
                conditions=[_clean_condition(c) for c in conditions[:12]],
                then=_clean_blocks(block.get("then"), depth + 1, count),
                **{"else": _clean_blocks(block.get("else"), depth + 1,
                                         count)},
            )
        elif what == "wait":
            seconds = _wait_seconds(block)
            made.update(amount=block.get("amount", seconds),
                        unit=_unit(block.get("unit")), seconds=seconds)
        elif what == "repeat":
            try:
                times = int(float(block.get("times") or 2))
            except (TypeError, ValueError):
                raise AutomationError("Repeat takes a number of times."
                                      ) from None
            made.update(times=max(1, min(MOST_REPEAT, times)),
                        blocks=_clean_blocks(block.get("blocks"), depth + 1,
                                             count))
        elif what == "stop":
            pass
        else:
            raise AutomationError(f"There is no block called {what!r}.")
        found.append(made)
    return found


def _block_id(given: Any) -> str:
    text = str(given or "")
    return text if re.fullmatch(r"[a-z0-9]{4,16}", text) else \
        uuid.uuid4().hex[:8]


_UNITS = {"seconds": 1, "minutes": 60, "hours": 3600}


def _unit(given: Any) -> str:
    unit = str(given or "seconds").strip().lower()
    return unit if unit in _UNITS else "seconds"


def _wait_seconds(block: dict) -> float:
    if "amount" in block:
        try:
            amount = float(block.get("amount") or 0)
        except (TypeError, ValueError):
            raise AutomationError("Wait takes a number.") from None
        seconds = amount * _UNITS[_unit(block.get("unit"))]
    else:
        try:
            seconds = float(block.get("seconds") or 0)
        except (TypeError, ValueError):
            raise AutomationError("Wait takes a number.") from None
    return max(0.0, min(float(MOST_WAIT), seconds))


def save(given: dict, key: str = "") -> dict:
    """Make an automation (no KEY) or change the one KEY names, from what
    the editor or Flash gave: name, on, triggers, blocks."""

    if not isinstance(given, dict):
        raise AutomationError("An automation has to be an object.")
    load_extensions()
    name = _plain(given.get("name"), NAME_CHARS)
    triggers = given.get("triggers") or []
    if not isinstance(triggers, list):
        raise AutomationError("Triggers have to be a list.")
    if len(triggers) > MOST_TRIGGERS:
        raise AutomationError(f"An automation has at most {MOST_TRIGGERS} "
                              "triggers.")
    cleaned = [_clean_trigger(t) for t in triggers]
    blocks = _clean_blocks(given.get("blocks"), 1, [0])
    with _lock:
        every = _read()
        found = next((a for a in every if a["id"] == key), None) \
            if key else None
        if key and found is None:
            found = next((a for a in every
                          if a.get("name", "").lower() == key.lower()), None)
            if found is None:
                raise AutomationError(f"No automation called {key!r}.")
        if found is None:
            if len(every) >= MOST_AUTOMATIONS:
                raise AutomationError("There are too many automations.")
            found = {"id": uuid.uuid4().hex[:8], "made": time.time(),
                     "on": True, "runs": []}
            every.append(found)
        if not name:
            name = found.get("name") or "Automation"
        clash = next((a for a in every if a is not found and
                      a.get("name", "").lower() == name.lower()), None)
        if clash is not None:
            raise AutomationError(f"There is already an automation called "
                                  f"{name!r}.")
        found.update(name=name, triggers=cleaned, blocks=blocks,
                     changed=time.time())
        if "on" in given:
            found["on"] = bool(given["on"])
        _write(every)
        made = copy.deepcopy(found)
    _news()
    return made


def set_on(key: str, on: bool) -> dict:
    with _lock:
        every = _read()
        found = _pick(every, key)
        found["on"] = bool(on)
        _write(every)
        made = copy.deepcopy(found)
    _news()
    return made


def remove(key: str) -> bool:
    with _lock:
        every = _read()
        found = next((a for a in every if a["id"] == key), None) or \
            next((a for a in every
                  if a.get("name", "").lower() == str(key).lower()), None)
        if found is None:
            return False
        _write([a for a in every if a is not found])
    stop(found["id"])
    _news()
    return True


def _pick(every: list[dict], key: str) -> dict:
    found = next((a for a in every if a["id"] == key), None) or \
        next((a for a in every
              if a.get("name", "").lower() == str(key).lower()), None)
    if found is None:
        raise AutomationError(f"No automation called {key!r}.")
    return found


def _keep_run(key: str, run: dict) -> None:
    with _lock:
        every = _read()
        found = next((a for a in every if a["id"] == key), None)
        if found is None:
            return
        runs = [r for r in found.get("runs") or []
                if isinstance(r, dict) and r.get("id") != run["id"]]
        found["runs"] = [run, *runs][:MOST_RUNS]
        if run.get("chat"):
            found["chat"] = run["chat"]
        _write(every)


# Words -----------------------------------------------------------------------


def _days(given: Any) -> list[str]:
    if isinstance(given, str):
        text = given.strip().lower()
        if text in ("", "every day", "daily", "everyday", "all"):
            return []
        if text in ("weekdays", "weekday"):
            return ["mon", "tue", "wed", "thu", "fri"]
        if text in ("weekends", "weekend"):
            return ["sat", "sun"]
        given = re.split(r"[\s,]+", text)
    found = []
    for item in given or ():
        word = str(item).strip().lower()[:3]
        if word in DAYS and word not in found:
            found.append(word)
    found.sort(key=DAYS.index)
    return [] if len(found) == 7 else found


def days_words(days: list[str]) -> str:
    if not days:
        return "every day"
    if days == ["mon", "tue", "wed", "thu", "fri"]:
        return "on weekdays"
    if days == ["sun", "sat"]:
        return "on weekends"
    names = [DAY_WORDS[DAYS.index(d)] for d in days]
    return "on " + (names[0] if len(names) == 1 else
                    ", ".join(names[:-1]) + " and " + names[-1])


def _clock_time(text: str) -> tuple[int, int]:
    """'8', '8:00', '17:30', '5pm', '5:30 pm', '8 am' as hour and minute."""

    found = re.fullmatch(
        r"\s*(\d{1,2})(?:[:.](\d{2}))?\s*(am|pm|a\.m\.|p\.m\.)?\s*",
        str(text).lower())
    if not found:
        raise AutomationError(f"{text!r} is not a time of day, like 8:00 "
                              "or 5:30 pm.")
    hour, minute = int(found.group(1)), int(found.group(2) or 0)
    half = (found.group(3) or "").replace(".", "")
    if half:
        if not 1 <= hour <= 12:
            raise AutomationError(f"{text!r} is not a time of day.")
        hour = hour % 12 + (12 if half == "pm" else 0)
    if hour > 23 or minute > 59:
        raise AutomationError(f"{text!r} is not a time of day.")
    return hour, minute


def time_words(text: str) -> str:
    """'17:00' as '5:00 PM'."""

    try:
        hour, minute = _clock_time(text)
    except AutomationError:
        return str(text)
    half = "AM" if hour < 12 else "PM"
    return f"{hour % 12 or 12}:{minute:02d} {half}"


def describe_trigger(trigger: dict) -> str:
    kind = TRIGGERS.get(trigger.get("kind", ""))
    if kind is None:
        return f"{trigger.get('kind')} (not installed)"
    return kind.say(trigger.get("with") or {})


def describe_condition(condition: dict) -> str:
    kind = CONDITIONS.get(condition.get("kind", ""))
    said = kind.say(condition.get("with") or {}) if kind else \
        f"{condition.get('kind')} (not installed)"
    return f"not ({said})" if condition.get("not") else said


def describe_block(block: dict) -> str:
    what = block.get("kind")
    if what == "action":
        kind = ACTIONS.get(block.get("action", ""))
        return kind.say(block.get("with") or {}) if kind else \
            f"{block.get('action')} (not installed)"
    if what == "if":
        joined = " and " if block.get("match") != "any" else " or "
        return "If " + joined.join(describe_condition(c)
                                   for c in block.get("conditions") or [])
    if what == "wait":
        return f"Wait {_length(block.get('seconds') or 0)}"
    if what == "repeat":
        return f"Repeat {block.get('times')} times"
    if what == "stop":
        return "Stop"
    return str(what)


def _length(seconds: float) -> str:
    seconds = float(seconds)
    for unit, size in (("hour", 3600), ("minute", 60)):
        if seconds >= size and seconds % size == 0:
            n = int(seconds // size)
            return f"{n} {unit}{'' if n == 1 else 's'}"
    n = round(seconds, 1)
    n = int(n) if n == int(n) else n
    return f"{n} second{'' if n == 1 else 's'}"


def next_time(automation: dict, now: Optional[float] = None) -> float:
    """When a clock trigger of AUTOMATION next starts it, 0 for none."""

    now = time.time() if now is None else now
    soonest = 0.0
    for trigger in automation.get("triggers") or []:
        kind = TRIGGERS.get(trigger.get("kind", ""))
        if kind is None or kind.mode != "clock":
            continue
        try:
            upcoming = cron.next_after(kind.cron(trigger.get("with") or {}),
                                       now)
        except Exception:  # noqa: BLE001
            upcoming = None
        if upcoming and (not soonest or upcoming < soonest):
            soonest = upcoming
    return soonest


def summary(automation: dict) -> dict:
    """An automation for the page: as kept, with its words, when it next
    runs and whether it runs now."""

    made = copy.deepcopy(automation)
    made["trigger_words"] = [describe_trigger(t)
                             for t in automation.get("triggers") or []]
    made["next"] = next_time(automation) if automation.get("on") else 0
    made["running"] = automation["id"] in _running
    made.setdefault("runs", [])
    return made


def listing() -> str:
    every = all_automations()
    if not every:
        return "No automations yet."
    lines = []
    for a in every:
        when = "; ".join(describe_trigger(t) for t in a.get("triggers") or []
                         ) or "run by hand"
        steps = "; ".join(describe_block(b) for b in a.get("blocks") or [])
        last = (a.get("runs") or [{}])[0]
        lines.append(
            f"{a['name']} ({'on' if a.get('on') else 'off'}): when {when}: "
            f"{steps or 'nothing yet'}"
            + (f". Last run {last.get('state')}" if last else ""))
    return "\n".join(lines)


# Running ---------------------------------------------------------------------


_running: dict[str, Run] = {}
_depth = threading.local()


class Run:
    """One run of an automation: what started it, what it did, and a way
    to stop it."""

    def __init__(self, automation: dict, why: str, data: dict) -> None:
        self.automation = automation
        self.id = uuid.uuid4().hex[:8]
        self.why = why
        self.data = dict(data or {})
        self.log: list[str] = []
        self.stopping = threading.Event()
        self.steps = 0
        self.started = time.time()
        self.repeat = 0
        self.chat = ""

    def say(self, line: str) -> None:
        self.log.append(" ".join(str(line).split())[:LINE_CHARS])
        del self.log[:-LOG_LINES]

    def fill(self, text: Any) -> str:
        """TEXT with {trigger.key}, {time}, {date}, {automation} and
        {repeat} filled in."""

        now = dt.datetime.now()  # noqa: DTZ005

        def one(found: re.Match) -> str:
            key = found.group(1)
            if key == "time":
                return now.strftime("%H:%M")
            if key == "date":
                return now.strftime("%Y-%m-%d")
            if key == "automation":
                return str(self.automation.get("name", ""))
            if key == "repeat":
                return str(self.repeat)
            if key == "trigger":
                return _flat(self.data)
            if key.startswith("trigger."):
                value = self.data.get(key[len("trigger."):], "")
                return value if isinstance(value, str) else _flat(value)
            return found.group(0)

        return re.sub(r"\{(time|date|automation|repeat|trigger(?:\.[\w-]+)?)"
                      r"\}", one, str(text))

    def summary(self, state: str) -> dict:
        return {"id": self.id, "at": self.started, "why": self.why,
                "state": state, "log": list(self.log),
                "took": round(time.time() - self.started, 1),
                "chat": self.chat}


def _flat(value: Any) -> str:
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, ensure_ascii=False)
    except (TypeError, ValueError):
        return str(value)


def start(key: str, why: str = "by hand", data: Optional[dict] = None,
          wait: bool = False) -> dict:
    """Run the automation KEY names, on a thread of its own (or here,
    WAIT), unless it is running already. Its run's summary as it stands."""

    found = find(key)
    if found is None:
        raise AutomationError(f"No automation called {key!r}.")
    return _start(found, why, data or {}, wait)


def _start(automation: dict, why: str, data: dict, wait: bool) -> dict:
    depth = getattr(_depth, "n", 0)
    if depth >= CHAIN_DEPTH:
        raise AutomationError("Automations started each other too many "
                              "times in a row.")
    with _lock:
        if automation["id"] in _running:
            raise AutomationError(f"{automation['name']} is running "
                                  "already.")
        run = Run(automation, why, data)
        _running[automation["id"]] = run

    def go() -> None:
        _depth.n = depth + 1
        try:
            _go(run)
        finally:
            _depth.n = depth

    if wait:
        go()
        return _last(automation["id"]) or run.summary("done")
    threading.Thread(target=go, name=f"automation-{automation['id']}",
                     daemon=True).start()
    return run.summary("running")


def _last(key: str) -> dict:
    found = find(key)
    runs = (found or {}).get("runs") or []
    return runs[0] if runs else {}


def _go(run: Run) -> None:
    automation = run.automation
    state = "done"
    run.say(f"Started {run.why}.")
    _news()
    try:
        _do(automation.get("blocks") or [], run, 0)
    except _Stopped as stopped:
        state = "stopped" if str(stopped) != "block" else "done"
        run.say("Stopped." if state == "stopped" else "Stop: finished here.")
    except Exception as exc:  # noqa: BLE001 (told, not raised)
        state = "failed"
        run.say(f"Stopped short: {exc}")
        _tell(f"{automation.get('name')} stopped short", str(exc))
    finally:
        # Kept before it stops counting as running, so whoever waits on
        # it finds its run there.
        try:
            _keep_run(automation["id"], run.summary(state))
        finally:
            with _lock:
                _running.pop(automation["id"], None)
        _news()


def stop(key: str) -> bool:
    run = _running.get(key)
    if run is None:
        found = find(key)
        run = _running.get(found["id"]) if found else None
    if run is None:
        return False
    run.stopping.set()
    return True


def running() -> list[str]:
    return list(_running)


def _do(blocks: list[dict], run: Run, depth: int) -> None:
    for block in blocks:
        if run.stopping.is_set():
            raise _Stopped("user")
        run.steps += 1
        if run.steps > MOST_STEPS:
            raise AutomationError(f"It went through more than {MOST_STEPS} "
                                  "blocks.")
        what = block.get("kind")
        if what == "action":
            kind = ACTIONS.get(block.get("action", ""))
            if kind is None:
                raise AutomationError(f"The action {block.get('action')!r} "
                                      "isn't installed any more.")
            why = kind.why_not()
            if why:
                raise AutomationError(f"{kind.title}: {why}")
            values = {k: run.fill(v) if isinstance(v, str) else v
                      for k, v in (block.get("with") or {}).items()}
            said = kind.run(values, run)
            run.say(f"{kind.say(values)}: {said}" if said else
                    kind.say(values))
        elif what == "if":
            yes = _test(block, run)
            run.say(f"{describe_block(block)}: {'yes' if yes else 'no'}.")
            _do(block.get("then" if yes else "else") or [], run, depth + 1)
        elif what == "wait":
            seconds = float(block.get("seconds") or 0)
            run.say(f"Waiting {_length(seconds)}.")
            if run.stopping.wait(seconds):
                raise _Stopped("user")
        elif what == "repeat":
            for turn in range(int(block.get("times") or 1)):
                run.repeat = turn + 1
                _do(block.get("blocks") or [], run, depth + 1)
            run.repeat = 0
        elif what == "stop":
            raise _Stopped("block")


def _test(block: dict, run: Run) -> bool:
    answers = []
    for condition in block.get("conditions") or []:
        kind = CONDITIONS.get(condition.get("kind", ""))
        if kind is None:
            raise AutomationError(f"The condition {condition.get('kind')!r} "
                                  "isn't installed any more.")
        values = {k: run.fill(v) if isinstance(v, str) else v
                  for k, v in (condition.get("with") or {}).items()}
        try:
            yes = bool(kind.check(values, run))
        except AutomationError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise AutomationError(f"{kind.title}: {exc}") from None
        answers.append(not yes if condition.get("not") else yes)
    if not answers:
        return False
    return any(answers) if block.get("match") == "any" else all(answers)


# Events and the engine -------------------------------------------------------


def emit(event: str, data: Optional[dict] = None) -> list[str]:
    """Something happened: every automation that is on, with a trigger
    of the kind EVENT names that matches DATA, starts. Any part of Flash
    may call it, and an extension through the automation-event command.
    The names of those started."""

    data = dict(data or {})
    started = []
    for automation in all_automations():
        if not automation.get("on"):
            continue
        for trigger in automation.get("triggers") or []:
            kind = TRIGGERS.get(trigger.get("kind", ""))
            if kind is None or kind.mode != "event" or kind.event != event:
                continue
            try:
                fits = kind.matches is None or \
                    kind.matches(trigger.get("with") or {}, data)
            except Exception:  # noqa: BLE001
                fits = False
            if not fits:
                continue
            try:
                _start(automation, f"on {describe_trigger(trigger)}", data,
                       False)
                started.append(automation["name"])
            except AutomationError:
                pass
            break
    return started


class Engine:
    """Looks at the clock and the polled triggers every TICK seconds,
    and starts what is due. One per process, started by the server."""

    def __init__(self) -> None:
        self.since: dict[tuple, float] = {}
        self.seen: dict[tuple, Any] = {}
        self.looked: dict[tuple, float] = {}
        self.memo: dict[tuple, dict] = {}
        self.began = time.time()
        self.stopping = threading.Event()
        self.thread: Optional[threading.Thread] = None

    def start(self) -> None:
        if self.thread is not None:
            return
        self.thread = threading.Thread(target=self._run, name="automations",
                                       daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self.stopping.set()

    def _run(self) -> None:
        load_extensions()
        self.tick()
        emit("startup", {})
        while not self.stopping.wait(TICK):
            try:
                self.tick()
            except Exception:  # noqa: BLE001, S110 -- keep ticking  # nosec
                pass

    def tick(self, now: Optional[float] = None) -> list[str]:
        """Starts every automation a clock or poll trigger says is due;
        their names."""

        now = time.time() if now is None else now
        started = []
        alive: set[tuple] = set()
        for automation in all_automations():
            if not automation.get("on"):
                continue
            for index, trigger in enumerate(automation.get("triggers") or []):
                kind = TRIGGERS.get(trigger.get("kind", ""))
                if kind is None or kind.mode not in ("clock", "poll"):
                    continue
                values = trigger.get("with") or {}
                key = (automation["id"], index, kind.name,
                       json.dumps(values, sort_keys=True))
                alive.add(key)
                data = self._due(kind, key, values, now)
                if data is None:
                    continue
                try:
                    _start(automation, f"on {describe_trigger(trigger)}",
                           data, False)
                    started.append(automation["name"])
                except AutomationError:
                    pass
        for gone in [k for k in self.since if k not in alive]:
            self.since.pop(gone, None)
        for table in (self.seen, self.looked, self.memo):
            for gone in [k for k in table if k not in alive]:
                table.pop(gone, None)
        return started

    def _due(self, kind: Kind, key: tuple, values: dict,
             now: float) -> Optional[dict]:
        if kind.mode == "clock":
            since = self.since.get(key)
            self.since[key] = now
            if since is None:
                # New, or Flash just started: from now on, never what
                # was missed while it was off.
                return None
            try:
                upcoming = cron.next_after(kind.cron(values), since)
            except Exception:  # noqa: BLE001
                return None
            if upcoming is not None and upcoming <= now:
                when = dt.datetime.fromtimestamp(upcoming)  # noqa: DTZ006
                return {"time": when.strftime("%H:%M")}
            return None
        if key in self.looked and now - self.looked[key] < kind.every:
            return None
        self.looked[key] = now
        memo = self.memo.setdefault(key, {})
        try:
            state = kind.read(values, memo)
        except Exception:  # noqa: BLE001 (a source that fails waits)
            return None
        if key not in self.seen:
            self.seen[key] = state
            return None
        old, self.seen[key] = self.seen[key], state
        try:
            return kind.fired(values, old, state)
        except Exception:  # noqa: BLE001
            return None


engine: Optional[Engine] = None


def start_engine() -> Engine:
    global engine

    with _lock:
        if engine is None:
            engine = Engine()
            engine.start()
    return engine


# Built-in triggers -----------------------------------------------------------


def _time_cron(values: dict) -> str:
    hour, minute = _clock_time(values.get("at") or "08:00")
    days = values.get("days") or []
    day_field = ",".join(str(DAYS.index(d)) for d in days) if days else "*"
    return f"{minute} {hour} * * {day_field}"


def _schedule_cron(values: dict) -> str:
    return cron.parse(values.get("every") or "")


def _matches_text(wanted: Any, said: Any) -> bool:
    wanted = " ".join(str(wanted or "").lower().split())
    return not wanted or wanted in " ".join(str(said or "").lower().split())


def _run_quiet(argv: list[str], timeout: float = 10) -> str:
    try:
        return subprocess.run(  # nosec B603
            argv, capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=timeout, check=False).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def online() -> bool:
    """Whether this computer has a way out to the internet: a route to a
    documentation-only address, with no packet sent."""

    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect(("192.0.2.1", 9))
        return not probe.getsockname()[0].startswith("0.")
    except OSError:
        return False
    finally:
        probe.close()


def wifi_name() -> str:
    from . import devices

    try:
        return devices.current_wifi()
    except Exception:  # noqa: BLE001
        return ""


def _network_state(values: dict, memo: dict) -> tuple[bool, str]:
    return online(), wifi_name()


def _network_fired(values: dict, old: Any, new: Any) -> Optional[dict]:
    if old == new:
        return None
    was_on, was_wifi = old
    is_on, is_wifi = new
    what = values.get("what") or "changes"
    name = values.get("wifi") or ""
    data = {"online": is_on, "wifi": is_wifi, "was_wifi": was_wifi}
    if what == "joins":
        hit = is_wifi and is_wifi != was_wifi and (
            not name or is_wifi.lower() == name.lower())
        return data if hit else None
    if what == "leaves":
        hit = was_wifi and was_wifi != is_wifi and (
            not name or was_wifi.lower() == name.lower())
        return data if hit else None
    if what == "offline":
        return data if was_on and not is_on else None
    if what == "online":
        return data if is_on and not was_on else None
    return data


def power_state() -> tuple[Optional[int], Optional[bool]]:
    """The battery's level (None with no battery) and whether it is on
    the charger (None when that can't be told)."""

    if sys.platform == "darwin":
        said = _run_quiet(["pmset", "-g", "batt"])
        charger = "AC Power" in said if said else None
        level = re.search(r"(\d+)%", said)
        return (int(level.group(1)) if level else None), charger
    if sys.platform.startswith("linux"):
        level, charger = None, None
        root = Path("/sys/class/power_supply")
        try:
            for supply in root.iterdir():
                kind = (supply / "type").read_text().strip()
                if kind == "Battery" and (supply / "capacity").exists():
                    level = int((supply / "capacity").read_text().strip())
                elif kind == "Mains" and (supply / "online").exists():
                    charger = (supply / "online").read_text().strip() == "1"
        except (OSError, ValueError):
            pass
        return level, charger
    return None, None


def _power_fired(values: dict, old: Any, new: Any) -> Optional[dict]:
    was_level, was_charger = old
    level, charger = new
    what = values.get("what") or "plugged"
    data = {"battery": level, "charging": charger}
    if what == "plugged":
        return data if charger and was_charger is False else None
    if what == "unplugged":
        return data if charger is False and was_charger else None
    below = float(values.get("level") or 20)
    if level is None or was_level is None:
        return None
    return data if level < below <= was_level else None


def running_apps() -> set[str]:
    """The names of the programs running, lower case."""

    if os.name == "nt":
        said = _run_quiet(["tasklist", "/fo", "csv", "/nh"])
        return {line.split('","')[0].strip('"').lower().removesuffix(".exe")
                for line in said.splitlines() if line.strip()}
    said = _run_quiet(["ps", "-axo", "comm="] if sys.platform == "darwin"
                      else ["ps", "-eo", "comm="])
    found = set()
    for line in said.splitlines():
        line = line.strip()
        if not line:
            continue
        found.add(Path(line).name.lower())
        app = re.search(r"/([^/]+)\.app/", line)
        if app:
            found.add(app.group(1).lower())
    return found


def app_running(name: str, apps: Optional[set[str]] = None) -> bool:
    wanted = str(name or "").strip().lower().removesuffix(".app")
    if not wanted:
        return False
    apps = running_apps() if apps is None else apps
    return wanted in apps or any(wanted in a for a in apps)


def _file_mark(values: dict, memo: dict) -> str:
    target = Path(os.path.expanduser(str(values.get("path") or ""))).resolve()
    try:
        here = target.stat()
    except OSError:
        return "gone"
    marks = [f"{here.st_mtime_ns}:{here.st_size}"]
    if target.is_dir():
        try:
            for n, child in enumerate(sorted(target.iterdir())):
                if n >= 2000:
                    break
                try:
                    st = child.stat()
                except OSError:
                    continue
                marks.append(f"{child.name}:{st.st_mtime_ns}:{st.st_size}")
        except OSError:
            pass
    return "|".join(marks)


def _news_reader(event_of: Callable[[dict], str]) -> Callable:
    """A poll READ for what the sparks' watcher already looks at (email,
    iMessages, calls, the home, a connector): its news since the last
    look, "" for none. The first look only learns."""

    def read(values: dict, memo: dict) -> str:
        from . import triggers

        watcher = memo.get("watcher")
        if watcher is None:
            watcher = memo["watcher"] = triggers.Watcher()
        event = event_of(values)
        return watcher.look({event}).get(event, "")

    return read


def _news_fired(values: dict, old: Any, new: Any) -> Optional[dict]:
    if not new:
        return None
    if not _matches_text(values.get("contains"), new):
        return None
    return {"text": new}


def _home_event(values: dict) -> str:
    device = "_".join(str(values.get("device") or "").split()).lower()
    state = str(values.get("state") or "").strip().lower()
    return f"home:{device}" + (f"={state}" if state else "")


def _connector_event(values: dict) -> str:
    name = str(values.get("connector") or "").strip().lower()
    tool = str(values.get("tool") or "").strip()
    return f"mcp:{name}" + (f"/{tool}" if tool else "")


def _needs_home() -> str:
    from . import smarthome

    return "" if smarthome.connected() else \
        "Connect your smart home first, in Settings, Connectors."


def _needs_mac() -> str:
    return "" if sys.platform == "darwin" else "This needs a Mac."


def _needs_mail() -> str:
    from . import mail

    return "" if mail.configured() else \
        "Set up email first, in Settings, Email."


def _connectors() -> list[tuple[str, str]]:
    try:
        from . import connectors

        return [(n, n) for n in connectors.read_config()]
    except Exception:  # noqa: BLE001
        return []


WHAT_NETWORK = (("joins", "joins a Wi-Fi network"),
                ("leaves", "leaves a Wi-Fi network"),
                ("offline", "goes offline"), ("online", "comes back online"),
                ("changes", "changes in any way"))
WHAT_POWER = (("plugged", "is plugged in"), ("unplugged", "is unplugged"),
              ("low", "battery drops below"))
STATES = (("", "any change"), ("on", "on"), ("off", "off"),
          ("open", "open"), ("closed", "closed"), ("locked", "locked"),
          ("unlocked", "unlocked"), ("home", "home"), ("away", "away"))


def _builtin_triggers() -> None:
    days = Field("days", "Days", "days", help="None ticked: every day.")
    register_trigger(Kind(
        "time", "Time of day", "Time",
        "At a time of day, every day or on the days you pick.",
        [Field("at", "At", "time", default="08:00"), days],
        icon="clock", mode="clock", cron=_time_cron,
        words=lambda v: f"At {time_words(v.get('at'))} "
        f"{days_words(v.get('days') or [])}"))
    register_trigger(Kind(
        "schedule", "Schedule", "Time",
        "On a schedule: every 15 minutes, every 2 hours, 9am weekdays, "
        "mon 8:30, or a cron line.",
        [Field("every", "When", placeholder="every 2 hours")],
        icon="calendar", mode="clock", cron=_schedule_cron,
        words=lambda v: cron.words(_schedule_cron(v)).capitalize()))
    register_trigger(Kind(
        "startup", "Flash starts", "Flash",
        "When Flash starts, as its web page comes up.", icon="bolt",
        mode="event", event="startup", words=lambda v: "When Flash starts"))
    register_trigger(Kind(
        "message", "I message Flash", "Flash",
        "When you send Flash a message in a chat, with these words in it "
        "if you give some. The message is {trigger.text}.",
        [Field("contains", "With the words", placeholder="good morning")],
        icon="chat", mode="event", event="message",
        matches=lambda v, d: _matches_text(v.get("contains"), d.get("text")),
        words=lambda v: f"When I message Flash \u201c{v['contains']}\u201d"
        if v.get("contains") else "When I message Flash"))
    register_trigger(Kind(
        "signal", "Event from an app", "Flash",
        "When another automation, an extension or any app sends Flash "
        "this event (the automation-event command). What came with it is "
        "{trigger.<key>}.",
        [Field("name", "Event name", placeholder="build-finished")],
        icon="link", mode="event", event="signal",
        matches=lambda v, d: str(v.get("name") or "").strip().lower() ==
        str(d.get("name") or "").strip().lower(),
        words=lambda v: f"When the event \u201c{v.get('name')}\u201d comes"))
    register_trigger(Kind(
        "clock", "Timer or alarm rings", "Time",
        "When one of Flash's timers or alarms rings.",
        [Field("which", "Which", "select",
               (("", "any"), ("timer", "a timer"), ("alarm", "an alarm"))),
         Field("label", "Named", placeholder="pasta")],
        icon="alarmClock", mode="event", event="clock",
        matches=lambda v, d: (not v.get("which") or v["which"] ==
                              d.get("kind")) and
        _matches_text(v.get("label"), d.get("label")),
        words=lambda v: "When " + ({"timer": "a timer", "alarm": "an alarm"}
                                   .get(v.get("which"), "a timer or alarm"))
        + (f" called {v['label']}" if v.get("label") else "") + " rings"))
    register_trigger(Kind(
        "tunnel", "The tunnel changes", "Network",
        "When Flash's tunnel to the internet turns on, turns off or fails.",
        [Field("state", "When it", "select",
               (("on", "turns on"), ("off", "turns off"),
                ("failed", "fails"), ("", "changes at all")), "on")],
        icon="globe", mode="event", event="tunnel",
        matches=lambda v, d: not v.get("state") or v["state"] ==
        d.get("state"),
        words=lambda v: "When the tunnel " + dict(
            (("on", "turns on"), ("off", "turns off"), ("failed", "fails"),
             ("", "changes"))).get(v.get("state", ""), "changes")))
    register_trigger(Kind(
        "network", "The network changes", "Network",
        "When this computer joins or leaves a Wi-Fi network, or goes "
        "offline or back online.",
        [Field("what", "When it", "select", WHAT_NETWORK, "joins"),
         Field("wifi", "Wi-Fi name", placeholder="any",
               help="For joins and leaves; empty for any.")],
        icon="globe", mode="poll", read=_network_state,
        fired=_network_fired, every=20,
        words=lambda v: "When this computer " + dict(WHAT_NETWORK).get(
            v.get("what"), "changes network")
        + (f" called {v['wifi']}" if v.get("wifi") and v.get("what") in
           ("joins", "leaves") else "")))
    register_trigger(Kind(
        "power", "Charger or battery", "Device",
        "When this computer is plugged in or unplugged, or its battery "
        "drops below a level.",
        [Field("what", "When it", "select", WHAT_POWER, "plugged"),
         Field("level", "Battery level (%)", "number", default=20, low=1,
               high=99)],
        icon="bolt", mode="poll", read=lambda v, m: power_state(),
        fired=_power_fired, every=30,
        words=lambda v: "When this computer " + (
            f"drops below {v.get('level')}% battery" if v.get("what") == "low"
            else dict(WHAT_POWER).get(v.get("what"), "changes power"))))
    register_trigger(Kind(
        "app", "An app opens or closes", "Device",
        "When an app or program on this computer opens or closes.",
        [Field("app", "App", placeholder="Xcode"),
         Field("what", "When it", "select",
               (("opens", "opens"), ("closes", "closes")), "opens")],
        icon="monitor", mode="poll",
        read=lambda v, m: app_running(v.get("app") or ""),
        fired=lambda v, old, new: {"app": v.get("app")} if old != new and
        new == (v.get("what") != "closes") else None, every=10,
        words=lambda v: f"When {v.get('app') or 'an app'} "
        f"{'closes' if v.get('what') == 'closes' else 'opens'}"))
    register_trigger(Kind(
        "file", "A file or folder changes", "Device",
        "When a file, or anything in a folder, is added, changed or "
        "removed.",
        [Field("path", "File or folder", placeholder="~/Downloads")],
        icon="folder", mode="poll", read=_file_mark,
        fired=lambda v, old, new: {"path": v.get("path")} if old != new
        else None, every=10,
        words=lambda v: f"When {v.get('path') or 'a file'} changes"))
    register_trigger(Kind(
        "email", "A new email", "Messages",
        "When a new email comes in, with these words in it if you give "
        "some. What came is {trigger.text}.",
        [Field("contains", "With the words", placeholder="invoice")],
        icon="mail", mode="poll", available=_needs_mail,
        read=_news_reader(lambda v: "email"), fired=_news_fired, every=60,
        words=lambda v: "When an email comes" + (
            f" with \u201c{v['contains']}\u201d" if v.get("contains")
            else "")))
    register_trigger(Kind(
        "imessage", "A new iMessage", "Messages",
        "When a new iMessage comes in on this Mac, with these words in it "
        "if you give some. What came is {trigger.text}.",
        [Field("contains", "With the words", placeholder="")],
        icon="chat", mode="poll", available=_needs_mac,
        read=_news_reader(lambda v: "imessage"), fired=_news_fired, every=15,
        words=lambda v: "When an iMessage comes" + (
            f" with \u201c{v['contains']}\u201d" if v.get("contains")
            else "")))
    register_trigger(Kind(
        "call", "A call comes in", "Messages",
        "When a call rings on this Mac, from someone in particular if you "
        "name them.",
        [Field("contains", "From", placeholder="anyone")],
        icon="handset", mode="poll", available=_needs_mac,
        read=_news_reader(lambda v: "call"), fired=_news_fired, every=5,
        words=lambda v: "When a call comes" + (
            f" from {v['contains']}" if v.get("contains") else "")))
    register_trigger(Kind(
        "home", "A device at home changes", "Home",
        "When a device in your smart home changes, or turns to one state.",
        [Field("device", "Device", placeholder="front door"),
         Field("state", "To", "select", STATES, "")],
        icon="bulb", mode="poll", available=_needs_home,
        read=_news_reader(_home_event), fired=_news_fired, every=5,
        words=lambda v: f"When {v.get('device') or 'a device'} "
        + (f"turns {v['state']}" if v.get("state") else "changes")))
    register_trigger(Kind(
        "presence", "Someone comes or goes", "Home",
        "When someone comes home or everyone leaves, as your smart home "
        "sees it.",
        [Field("what", "When", "select",
               (("arrive", "someone comes home"),
                ("leave", "everyone leaves")), "arrive")],
        icon="users", mode="event", event="presence",
        available=_needs_home,
        matches=lambda v, d: v.get("what", "arrive") == d.get("kind"),
        words=lambda v: "When someone comes home"
        if v.get("what", "arrive") == "arrive" else "When everyone leaves"))
    register_trigger(Kind(
        "connector", "A connector has something new", "Apps",
        "When a connected server's read-only tool says something it "
        "didn't before (a new note, a new task).",
        [Field("connector", "Connector", "select", _connectors),
         Field("tool", "Its tool", placeholder="the first that lists")],
        icon="plug", mode="poll", read=_news_reader(_connector_event),
        fired=_news_fired, every=30,
        words=lambda v: f"When {v.get('connector') or 'a connector'} has "
        "something new"))


# Built-in conditions ---------------------------------------------------------


def _minutes(text: str) -> int:
    hour, minute = _clock_time(text)
    return hour * 60 + minute


def time_between(start: str, end: str, now: Optional[dt.datetime] = None
                 ) -> bool:
    """Whether NOW is from START up to (not at) END, over midnight if END
    is earlier."""

    now = now or dt.datetime.now()  # noqa: DTZ005
    here = now.hour * 60 + now.minute
    low, high = _minutes(start), _minutes(end)
    if low == high:
        return True
    if low < high:
        return low <= here < high
    return here >= low or here < high


def _tunnel_on() -> bool:
    state = _needs("tunnel_state")()
    return (state or {}).get("state") == "on"


def _home_is(values: dict, run: Run) -> bool:
    from . import smarthome, triggers

    found = smarthome.find(values.get("device") or "")
    if not found:
        raise AutomationError(f"No device called {values.get('device')!r}.")
    wanted = str(values.get("state") or "on").strip().lower()
    return triggers._state_fits(found[0].get("state"), wanted)


def _power_is(values: dict, run: Run) -> bool:
    level, charger = power_state()
    what = values.get("what") or "charging"
    if what == "charging":
        return bool(charger)
    if what == "battery":
        return charger is False
    if level is None:
        return False
    if what == "below":
        return level < float(values.get("level") or 20)
    return level > float(values.get("level") or 80)


def _builtin_conditions() -> None:
    register_condition(Kind(
        "time", "Time is between", "Time",
        "Now is from one time up to another (over midnight if the second "
        "is earlier).",
        [Field("from", "From", "time", default="08:00"),
         Field("to", "To", "time", default="17:00")],
        icon="clock",
        check=lambda v, r: time_between(v.get("from") or "00:00",
                                        v.get("to") or "00:00"),
        words=lambda v: f"time is between {time_words(v.get('from'))} and "
        f"{time_words(v.get('to'))}"))
    register_condition(Kind(
        "day", "Day is", "Time", "Today is one of these days.",
        [Field("days", "Days", "days", default="weekdays")],
        icon="calendar",
        check=lambda v, r: not v.get("days") or
        DAYS[(dt.datetime.now().weekday() + 1) % 7]  # noqa: DTZ005
        in v["days"],
        words=lambda v: "it's " + days_words(v.get("days") or [])
        .removeprefix("on ")))
    register_condition(Kind(
        "tunnel", "The tunnel is", "Network", "Flash's tunnel is on or off.",
        [Field("state", "Is", "select", (("on", "on"), ("off", "off")),
               "on")],
        icon="globe",
        check=lambda v, r: _tunnel_on() == (v.get("state", "on") == "on"),
        words=lambda v: f"the tunnel is {v.get('state') or 'on'}"))
    register_condition(Kind(
        "online", "Online", "Network",
        "This computer has a way to the internet.", icon="globe",
        check=lambda v, r: online(), words=lambda v: "this computer is "
        "online"))
    register_condition(Kind(
        "wifi", "On Wi-Fi", "Network",
        "This computer is on this Wi-Fi network (any, left empty).",
        [Field("wifi", "Wi-Fi name", placeholder="any")], icon="globe",
        check=lambda v, r: bool(wifi_name()) and (
            not v.get("wifi") or wifi_name().lower() == v["wifi"].lower()),
        words=lambda v: f"on the Wi-Fi {v['wifi']}" if v.get("wifi")
        else "on Wi-Fi"))
    register_condition(Kind(
        "power", "Power", "Device",
        "This computer is charging, on battery, or its battery is below "
        "or above a level.",
        [Field("what", "Is", "select",
               (("charging", "on the charger"), ("battery", "on battery"),
                ("below", "battery below"), ("above", "battery above")),
               "charging"),
         Field("level", "Level (%)", "number", default=20, low=1, high=99)],
        icon="bolt", check=_power_is,
        words=lambda v: {"charging": "on the charger",
                         "battery": "on battery"}.get(
            v.get("what"), f"battery {v.get('what')} {v.get('level')}%")))
    register_condition(Kind(
        "app", "An app is open", "Device",
        "An app or program on this computer is running.",
        [Field("app", "App", placeholder="Xcode")], icon="monitor",
        check=lambda v, r: app_running(v.get("app") or ""),
        words=lambda v: f"{v.get('app') or 'an app'} is open"))
    register_condition(Kind(
        "file", "A file exists", "Device", "This file or folder is there.",
        [Field("path", "File or folder", placeholder="~/Desktop/go.txt")],
        icon="file",
        check=lambda v, r: Path(os.path.expanduser(
            str(v.get("path") or ""))).exists() if v.get("path") else False,
        words=lambda v: f"{v.get('path') or 'a file'} exists"))
    register_condition(Kind(
        "home", "A device at home is", "Home",
        "A device in your smart home is in this state.",
        [Field("device", "Device", placeholder="porch light"),
         Field("state", "Is", "select", STATES[1:], "on")],
        icon="bulb", available=_needs_home, check=_home_is,
        words=lambda v: f"{v.get('device') or 'a device'} is "
        f"{v.get('state') or 'on'}"))
    register_condition(Kind(
        "trigger", "What started it", "Logic",
        "What the trigger said has these words in it, like the email's "
        "or the message's.",
        [Field("key", "Its", placeholder="text", help="Empty for all of "
               "it."),
         Field("contains", "Has the words", placeholder="urgent")],
        icon="search",
        check=lambda v, r: _matches_text(
            v.get("contains"),
            r.data.get(v["key"]) if v.get("key") else _flat(r.data)),
        words=lambda v: f"what started it has \u201c{v.get('contains')}"
        "\u201d"))
    register_condition(Kind(
        "compare", "Compare", "Logic",
        "Two values, numbers or words, with {trigger.<key>} and the like "
        "filled in.",
        [Field("left", "This", placeholder="{trigger.battery}"),
         Field("op", "Is", "select",
               (("is", "is"), ("isnt", "is not"), ("has", "has"),
                ("lt", "less than"), ("gt", "more than")), "is"),
         Field("right", "That", placeholder="20")],
        icon="branch", check=lambda v, r: compare(
            v.get("left"), v.get("op"), v.get("right")),
        words=lambda v: (f"{v.get('left')} "
                         f"{_COMPARE_WORDS.get(v.get('op'), 'is')} "
                         f"{v.get('right')}")))


_COMPARE_WORDS = {"is": "is", "isnt": "is not", "has": "has",
                  "lt": "is less than", "gt": "is more than"}


def compare(left: Any, op: Any, right: Any) -> bool:
    a, b = str(left or "").strip(), str(right or "").strip()
    if op in ("lt", "gt"):
        try:
            x, y = float(a), float(b)
        except ValueError:
            return False
        return x < y if op == "lt" else x > y
    if op == "has":
        return b.lower() in a.lower()
    same = a.lower() == b.lower()
    try:
        same = same or float(a) == float(b)
    except ValueError:
        pass
    return not same if op == "isnt" else same


# Built-in actions ------------------------------------------------------------


def _tunnel_services() -> list[tuple[str, str]]:
    try:
        from . import tunnel

        return [("", "the one used last")] + [
            (s["name"], s["title"]) for s in tunnel.services()]
    except Exception:  # noqa: BLE001
        return [("", "the one used last")]


def _tunnel_action(values: dict, run: Run) -> str:
    want = values.get("state") or "on"
    if want == "toggle":
        want = "off" if _tunnel_on() else "on"
    if want == "on" and _tunnel_on():
        return "it was on already"
    if want == "off" and not _tunnel_on():
        return "it was off already"
    return _needs("tunnel_set")(want, values.get("service") or "")


def _say_action(values: dict, run: Run) -> str:
    from . import voice

    text = values.get("text") or ""
    if not text:
        return "nothing to say"
    voice.speak(text)
    return "said"


# Set while an automation itself sends Flash a message, so that message
# starts no "I message Flash" automation.
_asking = threading.local()


def heard(text: str, chat: str = "") -> list[str]:
    """The user sent Flash a message: the automations waiting for one
    start, unless an automation sent it."""

    if getattr(_asking, "on", False):
        return []
    return emit("message", {"text": str(text or "")[:TEXT_CHARS],
                            "chat": chat})


def _ask_action(values: dict, run: Run) -> str:
    prompt = values.get("prompt") or ""
    if not prompt:
        raise AutomationError("Ask Flash needs something to ask.")
    same = run.automation.get("chat", "") if values.get("same") else ""
    _asking.on = True
    try:
        chat = _needs("ask")(prompt, same) or ""
    finally:
        _asking.on = False
    run.chat = chat
    return "asked in a chat"


def _home_action(values: dict, run: Run) -> str:
    from . import smarthome

    found = smarthome.find(values.get("device") or "")
    if not found:
        raise AutomationError(f"No device called {values.get('device')!r}.")
    entity = found[0]
    action = values.get("action") or "turn_on"
    if smarthome.guarded(entity, action):
        # Nobody is there to ask: a step that could let someone in is
        # theirs to do, as a routine run by itself leaves it.
        _tell(run.automation.get("name", "Automation"),
              f"{smarthome._name(entity)}: {action} always asks, so it was "
              "left for you.")
        return "left for you, since that always asks"
    value = {}
    if values.get("value") not in ("", None):
        number = values["value"]
        key = "brightness" if action == "set" else "position"
        try:
            value = {key: float(number)}
        except (TypeError, ValueError):
            value = {"mode": str(number)}
    return smarthome.run(entity, action, value)


def _routines() -> list[tuple[str, str]]:
    try:
        from . import routines

        return [(r["name"], r["name"]) for r in routines.load()]
    except Exception:  # noqa: BLE001
        return []


def _routine_action(values: dict, run: Run) -> str:
    from . import routines

    found = next((r for r in routines.load()
                  if r["name"].lower() == str(values.get("routine") or "")
                  .lower()), None)
    if found is None:
        raise AutomationError(f"No routine called {values.get('routine')!r}.")
    did, said = routines.run_unattended(found)
    return "; ".join([*did, *said])[:LINE_CHARS] or "ran"


def _flows() -> list[tuple[str, str]]:
    try:
        from . import flows

        return [(f["name"], f["name"]) for f in flows.all_flows()]
    except Exception:  # noqa: BLE001
        return []


def _flow_action(values: dict, run: Run) -> str:
    from . import flows

    try:
        flows.start(values.get("flow") or "", why="by an automation")
    except flows.FlowError as exc:
        raise AutomationError(str(exc)) from None
    return "started"


def _timer_action(values: dict, run: Run) -> str:
    from . import clock

    item = clock.add_timer(values.get("length") or "5 minutes",
                           values.get("label") or "")
    return clock.words(clock.describe(item)) if isinstance(item, dict) \
        else "set"


def _command_action(values: dict, run: Run) -> str:
    line = values.get("command") or ""
    if not line.strip():
        raise AutomationError("Run a command needs a command.")
    timeout = float(values.get("timeout") or 120)
    shell = ["cmd", "/c", line] if os.name == "nt" else \
        [os.environ.get("SHELL") or "/bin/sh", "-c", line]
    try:
        done = subprocess.run(  # nosec B603  (the user's own command)
            shell, capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=timeout, check=False,
            cwd=os.path.expanduser("~"))
    except subprocess.TimeoutExpired:
        raise AutomationError(f"It took longer than {int(timeout)} seconds."
                              ) from None
    except OSError as exc:
        raise AutomationError(f"It could not start: {exc}") from None
    said = (done.stdout.strip() or done.stderr.strip()).splitlines()
    tail = said[-1][:200] if said else ""
    run.data["output"] = done.stdout[-TEXT_CHARS:]
    if done.returncode and values.get("stop_on_error", True):
        raise AutomationError(f"It ended with exit {done.returncode}"
                              + (f": {tail}" if tail else "."))
    return (f"exit {done.returncode}" + (f": {tail}" if tail else ""))


def _open_action(values: dict, run: Run) -> str:
    target = str(values.get("target") or "").strip()
    if not target:
        raise AutomationError("Open needs a link or an app.")
    if re.match(r"https?://", target):
        import webbrowser

        webbrowser.open(target)
        return "opened"
    if sys.platform == "darwin":
        argv = ["open", "-a", target] if not target.startswith(("/", "~")) \
            else ["open", os.path.expanduser(target)]
    elif os.name == "nt":
        argv = ["cmd", "/c", "start", "", target]
    else:
        argv = ["xdg-open", os.path.expanduser(target)]
    try:
        done = subprocess.run(argv, capture_output=True, text=True,  # nosec
                              timeout=20, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        raise AutomationError(f"It could not be opened: {exc}") from None
    if done.returncode:
        raise AutomationError((done.stderr or "It could not be opened."
                               ).strip()[:200])
    return "opened"


def _web_action(values: dict, run: Run) -> str:
    url = str(values.get("url") or "").strip()
    if not re.match(r"https?://", url):
        raise AutomationError("A web request needs an http or https link.")
    method = values.get("method") or "GET"
    body = values.get("body") or ""
    data = body.encode("utf-8") if body and method != "GET" else None
    request = urllib.request.Request(url, data=data, method=method)
    if data is not None:
        kind = "application/json" if body.lstrip().startswith(("{", "[")) \
            else "text/plain; charset=utf-8"
        request.add_header("Content-Type", kind)
    try:
        with urllib.request.urlopen(request, timeout=30) as got:  # nosec B310
            text = got.read(TEXT_CHARS).decode("utf-8", "replace")
            run.data["response"] = text
            return f"answered {got.status}"
    except urllib.error.HTTPError as exc:
        raise AutomationError(f"It answered {exc.code}.") from None
    except (urllib.error.URLError, OSError) as exc:
        raise AutomationError(
            f"It couldn't be reached: {getattr(exc, 'reason', exc)}"
        ) from None


def _signal_action(values: dict, run: Run) -> str:
    name = str(values.get("name") or "").strip()
    if not name:
        raise AutomationError("Send an event needs its name.")
    started = emit("signal", {"name": name, "from": run.automation["name"],
                              "text": values.get("text") or ""})
    return ("started " + ", ".join(started)) if started else \
        "nothing listens for it"


def _notify_action(values: dict, run: Run) -> str:
    _tell(values.get("title") or run.automation.get("name", "Flash"),
          values.get("text") or "")
    return "sent"


def _builtin_actions() -> None:
    register_action(Kind(
        "tunnel", "Turn the tunnel on or off", "Network",
        "Put Flash on the internet through a tunnel, or take it off.",
        [Field("state", "Turn it", "select",
               (("on", "on"), ("off", "off"), ("toggle", "the other way")),
               "on"),
         Field("service", "Through", "select", _tunnel_services, "",
               help="For on.")],
        icon="globe", run=_tunnel_action,
        words=lambda v: {"on": "Turn the tunnel on", "off":
                         "Turn the tunnel off"}.get(
            v.get("state"), "Turn the tunnel the other way")))
    register_action(Kind(
        "notify", "Show a notification", "Flash",
        "A note on Flash's page, your desktop and your phone.",
        [Field("title", "Title", placeholder="Flash"),
         Field("text", "Text", "long", placeholder="The tunnel is on.")],
        icon="bell", run=_notify_action,
        words=lambda v: f"Notify \u201c{v.get('text') or v.get('title')}"
        "\u201d"))
    register_action(Kind(
        "say", "Say out loud", "Flash", "Flash says it aloud on this "
        "computer.",
        [Field("text", "Words", "long", placeholder="Good morning")],
        icon="volume", run=_say_action,
        words=lambda v: f"Say \u201c{v.get('text')}\u201d"))
    register_action(Kind(
        "ask", "Ask Flash", "Flash",
        "Send Flash a message in a chat of its own, and let it work on it "
        "as if you'd typed it.",
        [Field("prompt", "Message", "long",
               placeholder="Sum up what came in overnight."),
         Field("same", "Keep one chat for every run", "switch",
               default=False)],
        icon="chat", run=_ask_action,
        words=lambda v: f"Ask Flash \u201c{v.get('prompt')}\u201d"))
    register_action(Kind(
        "timer", "Start a timer", "Time", "One of Flash's timers.",
        [Field("length", "For", placeholder="10 minutes"),
         Field("label", "Called", placeholder="")],
        icon="alarmClock", run=_timer_action,
        words=lambda v: f"Start a {v.get('length') or ''} timer".replace(
            "  ", " ")))
    register_action(Kind(
        "signal", "Send an event", "Flash",
        "Start the automations that wait for this event.",
        [Field("name", "Event name", placeholder="tunnel-ready"),
         Field("text", "With", placeholder="")],
        icon="link", run=_signal_action,
        words=lambda v: f"Send the event \u201c{v.get('name')}\u201d"))
    register_action(Kind(
        "home", "Control a device at home", "Home",
        "Turn on, off, open, close or set a device in your smart home. "
        "Unlocking, opening a garage or disarming is left for you.",
        [Field("device", "Device", placeholder="living room lights"),
         Field("action", "Do", "select",
               (("turn_on", "turn on"), ("turn_off", "turn off"),
                ("toggle", "toggle"), ("set", "set brightness"),
                ("open", "open"), ("close", "close"), ("lock", "lock"),
                ("stop", "stop"), ("activate", "activate")), "turn_on"),
         Field("value", "To", placeholder="for set: 0 to 100")],
        icon="bulb", available=_needs_home, run=_home_action,
        words=lambda v: (
            str(v.get('action') or 'turn_on').replace('_', ' ').capitalize()
            + f" {v.get('device') or 'a device'}")))
    register_action(Kind(
        "routine", "Run a routine", "Home",
        "One of your routines, as if you'd said its phrase.",
        [Field("routine", "Routine", "select", _routines)], icon="play",
        run=_routine_action,
        words=lambda v: f"Run the routine {v.get('routine')}"))
    register_action(Kind(
        "flow", "Start a flow", "Flash", "One of your sparks' flows.",
        [Field("flow", "Flow", "select", _flows)], icon="spark",
        run=_flow_action, words=lambda v: f"Start the flow {v.get('flow')}"))
    register_action(Kind(
        "command", "Run a command", "Device",
        "A command line on this computer, in your home folder. Its output "
        "is {trigger.output} for the blocks after it.",
        [Field("command", "Command", "long", placeholder="say hello"),
         Field("timeout", "Give up after (seconds)", "number", default=120,
               low=1, high=3600),
         Field("stop_on_error", "Stop if it fails", "switch", default=True)],
        icon="terminal", run=_command_action,
        words=lambda v: f"Run {shlex.quote(v.get('command') or '')}"
        if len(v.get("command") or "") < 60 else "Run a command"))
    register_action(Kind(
        "open", "Open a link or app", "Device",
        "Open a web page in the browser, or an app or file on this "
        "computer.",
        [Field("target", "Link or app", placeholder="https://example.com")],
        icon="external", run=_open_action,
        words=lambda v: f"Open {v.get('target') or 'something'}"))
    register_action(Kind(
        "web", "Web request", "Apps",
        "Call a web address, as a webhook does. Its answer is "
        "{trigger.response} for the blocks after it.",
        [Field("method", "Method", "select",
               ("GET", "POST", "PUT", "PATCH", "DELETE"), "POST"),
         Field("url", "Address", placeholder="https://example.com/hook"),
         Field("body", "Body", "long", placeholder='{"text": "hi"}')],
        icon="link", run=_web_action,
        words=lambda v: f"{v.get('method') or 'POST'} {v.get('url') or ''}"
        .strip()))


# Extensions' own -------------------------------------------------------------


_extension_stamp: list[Any] = [None]


def load_extensions(force: bool = False) -> None:
    """Every installed extension's triggers, conditions and actions in
    the registry, named <extension>.<name>; those of one removed gone."""

    try:
        from . import extensions
    except Exception:  # noqa: BLE001
        return
    try:
        found = extensions.automation_kinds()
    except Exception:  # noqa: BLE001
        return
    stamp = tuple((e.name, e.version, len(kinds))
                  for e, kinds in found) if found else ()
    if not force and stamp == _extension_stamp[0]:
        return
    _extension_stamp[0] = stamp
    for table in (TRIGGERS, CONDITIONS, ACTIONS):
        for name in [n for n, k in table.items() if k.extension]:
            table.pop(name, None)
    for extension, kinds in found:
        for what, entry in kinds:
            try:
                _add_extension_kind(extension, what, entry)
            except AutomationError:
                continue


def _ext_fields(entry: Any) -> list[Field]:
    made = []
    for given in getattr(entry, "fields", None) or []:
        if not isinstance(given, dict) or not given.get("id"):
            continue
        kind = str(given.get("type") or "text")
        made.append(Field(
            str(given["id"]), str(given.get("label") or given["id"]),
            kind if kind in FIELD_TYPES else "text",
            tuple(given.get("options") or ()), given.get("default", ""),
            str(given.get("placeholder") or ""), str(given.get("help") or ""),
            given.get("min"), given.get("max")))
    return made


def _add_extension_kind(extension: Any, what: str, entry: Any) -> None:
    from . import extensions

    name = f"{extension.name}.{entry.name}"
    fields = _ext_fields(entry)
    common = {"name": name, "title": entry.title or entry.name,
              "group": "Extensions", "about": entry.about,
              "fields": fields, "icon": "puzzle", "extension": extension.name}

    def ask(values: dict, run: Optional[Run], label: str) -> dict:
        answer = extensions.automation_call(extension, entry, {
            "with": values,
            "trigger": run.data if run else {},
            "automation": run.automation.get("name") if run else "",
        })
        if not answer.get("ok"):
            raise AutomationError(f"{label}: {answer.get('error')}")
        return answer

    if what == "action":
        register_action(Kind(**common, run=lambda v, r: str(
            ask(v, r, entry.title or entry.name).get("said") or "done")))
    elif what == "condition":
        register_condition(Kind(**common, check=lambda v, r: bool(
            ask(v, r, entry.title or entry.name).get("result"))))
    elif what == "trigger":
        if entry.run:
            def read(values: dict, memo: dict) -> Any:
                answer = ask(values, None, entry.title or entry.name)
                return _flat(answer.get("state"))

            register_trigger(Kind(
                **common, mode="poll", read=read, every=float(entry.every),
                fired=lambda v, old, new: {"state": new} if old != new
                else None))
        else:
            # Sent by the extension: the automation-event command with
            # its name, <extension>.<trigger>. A field given a value has
            # to be what the event says of it.
            register_trigger(Kind(
                **common, mode="event", event=name,
                matches=lambda v, d: all(
                    _matches_text(value, d.get(key))
                    for key, value in v.items()
                    if value not in ("", None, False))))


# Starters --------------------------------------------------------------------


def templates() -> list[dict]:
    """Ready-made automations the page offers, to change before saving."""

    return [
        {"title": "Tunnel during work hours",
         "about": "On at 8:00 AM, off at 5:00 PM, every day.",
         "automation": {
             "name": "Tunnel during work hours",
             "triggers": [
                 {"kind": "time", "with": {"at": "08:00", "days": []}},
                 {"kind": "time", "with": {"at": "17:00", "days": []}}],
             "blocks": [{
                 "kind": "if", "match": "all",
                 "conditions": [{"kind": "time",
                                 "with": {"from": "08:00", "to": "17:00"}}],
                 "then": [{"kind": "action", "action": "tunnel",
                           "with": {"state": "on", "service": ""}}],
                 "else": [{"kind": "action", "action": "tunnel",
                           "with": {"state": "off", "service": ""}}]}]}},
        {"title": "Morning sum-up",
         "about": "At 7:30 AM on weekdays, Flash sums up what came in.",
         "automation": {
             "name": "Morning sum-up",
             "triggers": [{"kind": "time", "with": {
                 "at": "07:30", "days": ["mon", "tue", "wed", "thu", "fri"]}}],
             "blocks": [{"kind": "action", "action": "ask", "with": {
                 "prompt": "Sum up the email and messages that came in "
                           "overnight, most important first.",
                 "same": False}}]}},
        {"title": "Low battery warning",
         "about": "Below 20% and not charging: a note and a word aloud.",
         "automation": {
             "name": "Low battery warning",
             "triggers": [{"kind": "power", "with": {"what": "low",
                                                     "level": 20}}],
             "blocks": [
                 {"kind": "action", "action": "notify", "with": {
                     "title": "Battery low",
                     "text": "Battery at {trigger.battery}%."}},
                 {"kind": "action", "action": "say", "with": {
                     "text": "Your battery is getting low."}}]}},
        {"title": "Tell me when the tunnel fails",
         "about": "A note, and one more try a minute later.",
         "automation": {
             "name": "Tunnel watch",
             "triggers": [{"kind": "tunnel", "with": {"state": "failed"}}],
             "blocks": [
                 {"kind": "action", "action": "notify", "with": {
                     "title": "The tunnel failed",
                     "text": "Trying again in a minute."}},
                 {"kind": "wait", "amount": 1, "unit": "minutes"},
                 {"kind": "action", "action": "tunnel",
                  "with": {"state": "on", "service": ""}}]}},
    ]


_builtin_triggers()
_builtin_conditions()
_builtin_actions()
