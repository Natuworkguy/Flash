"""The "headphones" tool: the headphones connected to this computer and to
every paired device (the phone, the watch, any device app that reports
them), what of each can be changed, and changing it.

This computer's come from computer_headphones.py; a device's from what it
reported (device_headphones.py), changed by asking it.
"""

from __future__ import annotations

import time
from typing import Any

from . import computer_headphones as here
from . import device_headphones as on_devices
from . import headphone_case
from .computer_headphones import COMPUTER
from .headphones import HeadphoneError

ACTIONS = ("list", "set", "check", "connect", "disconnect", "case",
           "ring_case")

SCHEMA: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "headphones",
        "description": (
            "Headphones and earbuds connected to this computer, or to a "
            "paired phone, watch or other device with Flash's app: list "
            "what is connected where, with each one's battery and controls "
            "([id]s), their values and choices, and what is paired with "
            "this computer but not connected; set one control (noise "
            "control or listening mode, volume, whether this computer "
            "plays through them, which microphone it uses, music playing, "
            "next and previous song, voices staying in place, muting the "
            "user in voice mode, hearing your own voice, bass, midrange, "
            "treble, two devices at once, whatever is listed); connect or "
            "disconnect a pair on this computer; check asks the devices to "
            "look again, for when they say nothing yet or 'as it said N "
            "min ago'; case says when the headphones' charging case was "
            "last seen near this computer, how full it is and whether its "
            "lid is open; ring_case is for \"ring my case\" or \"I can't "
            "find my AirPods case\": only Find My can play a sound on it, "
            "so this opens Find My and says what to press. Always list "
            "first: only what is listed can change, "
            "so never promise a control that isn't there. What the user "
            "asks for here can be changed back, so no yes is needed first. "
            "Noise control on this computer is macOS's own switch, which an "
            "update of macOS may close to Flash: when it isn't listed, pass "
            "on what the notes say. Apple has no official way for apps to "
            "change Conversation Awareness, Personalized Volume, Loud Sound "
            "Reduction, what a press does, ear detection or the name of "
            "AirPods, and lets no app hear the button or the taps on their "
            "case: say so, and that they are in the system's own "
            "settings."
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
                    "are more than one; connect: which paired ones.")},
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


# Finding ------------------------------------------------------------------


def places() -> list[dict]:
    """This computer, when it is a Mac, and every device that reported."""

    mine = here.report()
    return ([mine] if mine else []) + on_devices.reports()


def _find_place(every: list[dict], device: str) -> dict:
    said = device.strip().lower()
    if said:
        for place in every:
            if said in (place["device"].lower(), place["name"].lower()) or (
                    said in ("computer", "mac", "this computer")
                    and place["device"] == COMPUTER):
                return place
        for place in every:
            if said in place["name"].lower():
                return place
        raise ToolError(f"No paired device called {device!r} has said what "
                        "headphones it has. list shows the ones that have.")
    with_some = [p for p in every if p["headphones"]]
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


def _listing(every: list[dict]) -> str:
    now = time.time()
    lines = [on_devices.describe(p["name"], p["headphones"],
                                 now - p["at"]) for p in every]
    for p in every:
        if p.get("can"):
            lines.append(f"{p['name']}: {p['can']}")
        if p.get("paired"):
            lines.append("Paired with this computer, not connected: "
                         + ", ".join(f"{o['name']} [{o['id']}]"
                                     for o in p["paired"]) + ".")
    case = headphone_case.words() if every else ""
    if case:
        lines.append(f"Their case: {case}.")
    if not every:
        return ("No headphones anywhere Flash can see: none on this "
                "computer, and no paired phone or watch has said it has "
                "any. The Flash app on the device has to be open, or "
                "allowed to stay connected in the background.")
    return "\n".join(lines)


# Changing -----------------------------------------------------------------


def change(device: str, headphones: str, control: str, value: Any) -> str:
    """Sets CONTROL of HEADPHONES on DEVICE to VALUE; what it is now, in
    words."""

    place = _find_place(places(), device)
    h = _find_headphones(place, headphones)
    c = _find_control(h, control)
    try:
        chosen = on_devices.pick_value(c, value)
    except ValueError as exc:
        raise ToolError(str(exc)) from None
    if place["device"] == COMPUTER:
        try:
            return here.change(h, c["id"], chosen)
        except HeadphoneError as exc:
            raise ToolError(str(exc)) from None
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


def link(headphones: str, on: bool) -> str:
    """Connects or disconnects HEADPHONES (a name or an address; "" when
    there is only one) on this computer."""

    mine = here.report()
    if not mine:
        raise ToolError("Flash can only connect headphones on a Mac. On a "
                        "phone, pick them in its Bluetooth settings.")
    able = mine["paired"] if on else mine["headphones"]
    said = headphones.strip().lower()
    found = [o for o in able if not said or said == o["id"].lower()
             or said in o["name"].lower()]
    if len(found) != 1:
        named = ", ".join(o["name"] for o in found or able)
        if not able:
            raise ToolError("None are paired with this computer and "
                            "waiting." if on else
                            "None are connected to this computer.")
        raise ToolError(f"Say which: {named}." if len(found) > 1 or not said
                        else f"No such headphones. There are: {named}.")
    try:
        return here.link(found[0]["id"], found[0]["name"], on)
    except (HeadphoneError, ValueError) as exc:
        raise ToolError(str(exc)) from None


def run(action: str = "list", device: str = "", headphones: str = "",
        control: str = "", value: Any = None) -> str:
    action = (action or "list").strip().lower()
    if action not in ACTIONS:
        raise ToolError(f"action is one of {', '.join(ACTIONS)}.")
    if action in ("connect", "disconnect"):
        return link(headphones, action == "connect")
    if action == "set":
        return change(device, headphones, control, value)
    if action == "case":
        return headphone_case.where()
    if action == "ring_case":
        try:
            return headphone_case.ring()
        except ValueError as exc:
            raise ToolError(str(exc)) from None
    if action == "check":
        for place in on_devices.reports():
            on_devices.ask(place["device"], wait=6)
    return _listing(places())
