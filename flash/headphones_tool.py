"""The "headphones" tool: the headphones connected to this computer and to
every paired device (the phone, the watch, any device app that reports
them), what of each can be changed, and changing it.

This computer's come from headphones.py (a Mac's Bluetooth) or, for
any others, what macOS says of them (system_headphones.py); a device's
from what it reported (device_headphones.py), changed by asking it.
"""

from __future__ import annotations

import sys
import time
from typing import Any

from . import device_headphones as on_devices

COMPUTER = "computer"
# How loud the headphones play your own voice back, as they number it.
OWN_VOICE = {0: "Off", 3: "Low", 2: "Medium", 1: "High"}
ACTIONS = ("list", "set", "check")

SCHEMA: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "headphones",
        "description": (
            "Headphones connected to this computer, or to a paired phone, "
            "watch or other device with Flash's app: list what is connected "
            "where, with each one's controls ([id]s), their values and "
            "choices; set one control (headphones' listening mode, hearing "
            "your own voice, two devices at once, bass, midrange, treble, "
            "the phone's volume, which microphone Flash's voice mode uses, "
            "whatever the device says it can change); check asks the "
            "devices to look again, for when they say nothing yet or 'as it "
            "said N min ago'. Only what a device lists can change: never "
            "promise a control it didn't list. Switching, say, to a "
            "listening mode is the user's to ask for; it can be switched "
            "back, so no yes is needed first."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": list(ACTIONS)},
                "device": {"type": "string", "description": (
                    "Where the headphones are connected: 'computer', or a "
                    "device's name or id from list. Empty: the only place "
                    "with headphones.")},
                "headphones": {"type": "string", "description": (
                    "Which headphones there, by name or [id], when there "
                    "are more than one.")},
                "control": {"type": "string", "description": (
                    "set: the control's [id] or label from list.")},
                "value": {"type": "string", "description": (
                    "set: a choice's label, on or off, or a number.")},
            },
            "required": ["action"],
        },
    },
}


class ToolError(ValueError):
    pass


# This computer -----------------------------------------------------------


def _computer() -> dict:
    """This computer's supported headphones in a device report's shape;
    {} when none, or not a Mac."""

    if sys.platform != "darwin":
        return {}
    from . import headphones as here
    from . import system_headphones as system

    try:
        found = system.any_status()
    except here.HeadphoneError as exc:
        return {"device": COMPUTER, "name": "This computer", "at": time.time(),
                "headphones": [], "can": str(exc)}
    if not found.get("connected"):
        return {"device": COMPUTER, "name": "This computer",
                "at": time.time(), "headphones": []}
    controls = [{
        "id": "mode", "label": "Listening mode", "kind": "choice",
        "value": found.get("current"),
        "choices": [{"value": m["id"], "label": m["name"]}
                    for m in found["modes"]]}] if found.get("modes") else []
    one: dict[str, Any] = {"id": "computer", "name": found.get("name")
                           or "Headphones", "kind": "bluetooth"}
    try:
        details = system.any_control("details")
    except here.HeadphoneError:
        details = {}
    battery = details.get("battery")
    if isinstance(battery, dict) and battery:
        # What is worn, not the case it charges in.
        worn = [v for k, v in battery.items() if k != "Case"]
        one["battery"] = min(worn or battery.values())
        if len(battery) > 1:
            one["notes"] = "Battery: " + ", ".join(
                f"{k.lower()} {v}%" for k, v in battery.items()) + "."
    if found.get("system"):
        one["notes"] = f"{one.get('notes', '')} {system.BY_HAND}".strip()
    if isinstance(details.get("self_voice"), int):
        controls.append({"id": "self_voice", "label": "Hear your own voice",
                         "kind": "choice", "value": details["self_voice"],
                         "choices": [{"value": k, "label": v}
                                     for k, v in OWN_VOICE.items()]})
    multi = details.get("multipoint")
    if isinstance(multi, dict) and multi.get("editable"):
        controls.append({"id": "multipoint", "label": "Two devices at once",
                         "kind": "toggle", "value": multi.get("enabled")})
    one["controls"] = on_devices.clean_headphones(
        [{**one, "controls": controls}])[0]["controls"]
    return {"device": COMPUTER, "name": "This computer", "at": time.time(),
            "headphones": [one]}


def _computer_set(control: str, value: Any) -> str:
    from . import headphones as here
    from . import system_headphones as system

    try:
        if control == "mode":
            found = system.any_status(int(value))
            names = {m["id"]: m["name"] for m in found.get("modes") or []}
            return (f"The headphones on this computer are on "
                    f"{names.get(found.get('current'), 'the new mode')} now.")
        here.control(control, value)
    except here.HeadphoneError as exc:
        raise ToolError(str(exc)) from None
    return "Done on the headphones connected to this computer."


# Finding ------------------------------------------------------------------


def _places(fresh_computer: bool = True) -> list[dict]:
    places = []
    if fresh_computer:
        mine = _computer()
        if mine:
            places.append(mine)
    places += on_devices.reports()
    return places


def _find_place(places: list[dict], device: str) -> dict:
    said = device.strip().lower()
    if said:
        for place in places:
            if said in (place["device"].lower(), place["name"].lower()) or (
                    said in ("computer", "mac", "this computer")
                    and place["device"] == COMPUTER):
                return place
        for place in places:
            if said in place["name"].lower():
                return place
        raise ToolError(f"No paired device called {device!r} has said what "
                        "headphones it has. list shows the ones that have.")
    with_some = [p for p in places if p["headphones"]]
    if len(with_some) == 1:
        return with_some[0]
    if not with_some:
        raise ToolError("No headphones are connected anywhere Flash can see. "
                        "check asks the devices again.")
    raise ToolError("Headphones are connected in more than one place: say "
                    "which device (" + ", ".join(p["name"] for p in with_some)
                    + ").")


def _find_headphones(place: dict, which: str) -> dict:
    found = place["headphones"]
    said = which.strip().lower()
    if said:
        for h in found:
            if said in (h["id"].lower(), h["name"].lower()) \
                    or said in h["name"].lower():
                return h
        raise ToolError(f"{place['name']} has no headphones called {which!r}.")
    if len(found) == 1:
        return found[0]
    if not found:
        raise ToolError(f"No headphones are connected to {place['name']}.")
    # The ones with controls, when only one pair has any.
    able = [h for h in found if h["controls"]]
    if len(able) == 1:
        return able[0]
    raise ToolError(f"{place['name']} has several: say which ("
                    + ", ".join(h["name"] for h in found) + ").")


def _find_control(h: dict, control: str) -> dict:
    said = control.strip().lower()
    if not said:
        raise ToolError("Which control? " + ", ".join(
            c["label"] for c in h["controls"]) + ".")
    for c in h["controls"]:
        if said in (c["id"].lower(), c["label"].lower()):
            return c
    for c in h["controls"]:
        if said in c["label"].lower():
            return c
    if not h["controls"]:
        raise ToolError(f"Nothing on {h['name']} can be changed from here.")
    raise ToolError(f"{h['name']} has no {control!r} control. It has: "
                    + ", ".join(c["label"] for c in h["controls"]) + ".")


# Saying -------------------------------------------------------------------


def _listing(places: list[dict]) -> str:
    now = time.time()
    lines = [on_devices.describe(p["name"], p["headphones"],
                                 now - p["at"]) for p in places]
    for p in places:
        if p.get("can"):
            lines.append(f"{p['name']}: {p['can']}")
    if not places:
        return ("No headphones anywhere Flash can see: none on this "
                "computer, and no paired phone or watch has said it has "
                "any. The Flash app on the device has to be open, or "
                "allowed to stay connected in the background.")
    return "\n".join(lines)


def run(action: str = "list", device: str = "", headphones: str = "",
        control: str = "", value: Any = None) -> str:
    action = (action or "list").strip().lower()
    if action not in ACTIONS:
        raise ToolError(f"action is one of {', '.join(ACTIONS)}.")
    if action == "check":
        for place in on_devices.reports():
            on_devices.ask(place["device"], wait=6)
        return _listing(_places())
    places = _places()
    if action == "list":
        return _listing(places)
    place = _find_place(places, device)
    h = _find_headphones(place, headphones)
    c = _find_control(h, control)
    try:
        chosen = on_devices.pick_value(c, value)
    except ValueError as exc:
        raise ToolError(str(exc)) from None
    if place["device"] == COMPUTER:
        return _computer_set(c["id"], chosen)
    answer = on_devices.ask(place["device"], h["id"], c["id"], chosen)
    if not answer.get("ok"):
        raise ToolError(answer.get("said") or
                        f"{place['name']} couldn't change {c['label']}.")
    said = answer.get("said") or ""
    after = next((x for x in answer.get("headphones") or []
                  if x["id"] == h["id"]), None)
    now_is = next((x for x in (after or {}).get("controls", [])
                   if x["id"] == c["id"]), None)
    shown = on_devices.describe_control(now_is) if now_is else ""
    return " ".join(x for x in (said or f"Changed on {h['name']}.",
                                f"Now {shown}." if shown else "") if x)
