"""Routines: several things at home, by one phrase.

"I'm home" turns on the hall lights and the heating and plays the radio;
"goodnight" turns everything off and locks the front door. A routine is a
name, the phrases that run it, and its steps: a device and what to do to
it (the smart home's own actions), or a line to say. It can also run by
itself when someone comes home or leaves (WHEN "arrive" or "leave"), as
Home Assistant sees it.

Run from a chat, every step goes through smart_home, so whatever it asks
first it still asks first, and unlocking, opening a garage or disarming
an alarm always asks. Run by itself, with nobody there to ask, those
steps are left out and the user is told so. Kept in ~/.flash/routines.json.
"""

from __future__ import annotations

import json
import re
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any, Optional

from . import smarthome

MOST_ROUTINES = 40
MOST_STEPS = 20
WHEN = ("", "arrive", "leave")
STEP_ACTIONS = tuple(a for a in smarthome.ACTIONS
                     if a not in ("list", "state"))
VALUES = ("brightness", "color", "temperature", "mode", "position",
          "percentage", "volume")
_lock = threading.RLock()


class RoutineError(ValueError):
    pass


def _path() -> Path:
    return Path.home() / ".flash" / "routines.json"


def load() -> list[dict]:
    try:
        found = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [r for r in found if isinstance(r, dict) and r.get("name")] \
        if isinstance(found, list) else []


def _keep(every: list[dict]) -> None:
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(every, indent=1), encoding="utf-8")
    tmp.replace(path)


def _plain(text: Any) -> str:
    return " ".join(re.findall(r"[a-z0-9']+", str(text or "").lower())
                    ).replace("'", "")


def clean_step(step: Any) -> dict:
    """One step as kept, or RoutineError saying what is wrong with it."""

    if not isinstance(step, dict):
        raise RoutineError("each step is an object")
    if step.get("say"):
        return {"say": str(step["say"]).strip()[:300]}
    device = str(step.get("device") or "").strip()
    action = str(step.get("action") or "").strip().lower()
    if not device:
        raise RoutineError("a step needs a device, or say")
    if action not in STEP_ACTIONS:
        raise RoutineError(
            f"no action {action!r}; it is one of {', '.join(STEP_ACTIONS)}")
    kept = {"device": device[:120], "action": action}
    for key in VALUES:
        if step.get(key) not in (None, ""):
            kept[key] = step[key]
    return kept


def save(name: str, phrases: Optional[list] = None,
         steps: Optional[list] = None, when: str = "") -> dict:
    """Saves the routine NAME (replacing one of that name)."""

    name = " ".join(str(name or "").split())[:60]
    if not name:
        raise RoutineError("a routine needs a name")
    when = str(when or "").strip().lower()
    if when not in WHEN:
        raise RoutineError("when is arrive, leave, or left out")
    steps = [clean_step(s) for s in (steps or [])]
    if not steps:
        raise RoutineError("a routine needs at least one step")
    if len(steps) > MOST_STEPS:
        raise RoutineError(f"at most {MOST_STEPS} steps")
    said = [" ".join(str(p).split())[:80] for p in (phrases or []) if
            str(p).strip()]
    routine = {"name": name, "phrases": said or [name], "steps": steps,
               **({"when": when} if when else {})}
    with _lock:
        every = [r for r in load() if _plain(r["name"]) != _plain(name)]
        if len(every) >= MOST_ROUTINES:
            raise RoutineError(f"at most {MOST_ROUTINES} routines")
        _keep(every + [routine])
    return routine


def delete(name: str) -> bool:
    with _lock:
        every = load()
        kept = [r for r in every if _plain(r["name"]) != _plain(name)]
        if len(kept) == len(every):
            return False
        _keep(kept)
        return True


def find(said: str) -> Optional[dict]:
    """The routine SAID names or is a phrase of: exactly, else one whose
    name or phrase is all in what was said ("goodnight Flash")."""

    wanted = _plain(said)
    if not wanted:
        return None
    every = load()
    for routine in every:
        if wanted in [_plain(p) for p in [routine["name"],
                                          *routine.get("phrases", [])]]:
            return routine
    padded = f" {wanted} "
    for routine in every:
        for phrase in [routine["name"], *routine.get("phrases", [])]:
            if _plain(phrase) and f" {_plain(phrase)} " in padded:
                return routine
    return None


def for_when(when: str) -> list[dict]:
    return [r for r in load() if r.get("when") == when]


def describe(routine: dict) -> str:
    def step(s: dict) -> str:
        if "say" in s:
            return f'say "{s["say"]}"'
        extra = ", ".join(f"{k} {s[k]}" for k in VALUES if k in s)
        return f"{s['action']} {s['device']}" + (f" ({extra})" if extra
                                                 else "")

    phrases = ", ".join(f'"{p}"' for p in routine.get("phrases", []))
    when = {"arrive": "; runs when someone comes home",
            "leave": "; runs when everyone leaves"}.get(
                routine.get("when", ""), "")
    return (f"{routine['name']} ({phrases}{when}): "
            + "; ".join(step(s) for s in routine["steps"]))


def listing() -> str:
    every = load()
    return "\n".join(describe(r) for r in every) if every else \
        "No routines yet."


def run(routine: dict,
        do: Callable[[dict], str]) -> tuple[list[str], list[str]]:
    """Runs ROUTINE's steps in order, each device step through DO. What
    each did, and what is to be said aloud."""

    did, said = [], []
    for step in routine["steps"]:
        if "say" in step:
            said.append(step["say"])
            continue
        try:
            did.append(do(step))
        except Exception as exc:  # noqa: BLE001 (one step, not the rest)
            did.append(f"{step['device']}: {exc}")
    return did, said


def run_unattended(routine: dict) -> tuple[list[str], list[str]]:
    """Runs ROUTINE with nobody there to ask: a step that could let
    someone in is left for the user."""

    def do(step: dict) -> str:
        found = smarthome.find(step["device"])
        if not found:
            return f"{step['device']}: not found"
        entity = found[0]
        if smarthome.guarded(entity, step["action"]):
            return (f"{smarthome._name(entity)}: left for you, "
                    f"since {step['action']} always asks")
        value = {k: step[k] for k in VALUES if k in step}
        return smarthome.run(entity, step["action"], value)

    return run(routine, do)
