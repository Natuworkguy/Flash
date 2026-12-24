"""The headphones connected to this Mac, with everything about them Flash can
change, in the shape a paired device reports its own (device_headphones.py):
for the "headphones" tool and for Settings.

What each pair has comes from three places: a protocol of the headphones' own
(headphones.py), what macOS lets an app do with any of them (mac_audio.py,
bluetooth_link.py), and Flash's own settings for headphones.
"""

from __future__ import annotations

import sys
import time
from typing import Any, Optional

from . import device_headphones as on_devices
from . import headphone_models as models
from . import mac_audio, noise_shortcut, page_prefs
from . import system_headphones as system
from .headphones import HeadphoneError

COMPUTER = "computer"
# How loud the headphones play your own voice back, as they number it.
OWN_VOICE = {0: "Off", 3: "Low", 2: "Medium", 1: "High"}
IMMERSIVE = {0: "Off", 1: "Still", 2: "Motion"}
EQ = ("bass", "midrange", "treble")
# Flash's own settings, kept for every page.
PREFS = {"place": "head-room", "news": "head-news"}


def _choice(ident: str, label: str, value: Any, choices: dict) -> dict:
    return {"id": ident, "label": label, "kind": "choice", "value": value,
            "choices": [{"value": k, "label": v} for k, v in choices.items()]}


def _toggle(ident: str, label: str, value: Any) -> dict:
    return {"id": ident, "label": label, "kind": "toggle", "value": value}


def _action(ident: str, label: str) -> dict:
    return {"id": ident, "label": label, "kind": "action"}


# What each pair can do ----------------------------------------------------


def _own(status: dict, details: dict) -> list[dict]:
    """The controls headphones with a protocol of their own have."""

    out = []
    if status.get("modes"):
        out.append(_choice("mode", "Listening mode", status.get("current"),
                           {m["id"]: m["name"] for m in status["modes"]}))
    eq = details.get("eq")
    if isinstance(eq, list) and len(eq) == 3:
        out += [{"id": name, "label": name.capitalize(), "kind": "level",
                 "value": band.get("value"), "min": band.get("min"),
                 "max": band.get("max")} for name, band in zip(EQ, eq)]
    if isinstance(details.get("self_voice"), int):
        out.append(_choice("self_voice", "Hear your own voice",
                           details["self_voice"], OWN_VOICE))
    if isinstance(details.get("immersive"), int):
        out.append(_choice("immersive", "Immersive audio",
                           details["immersive"], IMMERSIVE))
    noise = details.get("noise")
    if isinstance(noise, dict) and noise.get("wind_editable"):
        out.append(_toggle("wind_block", "Wind block",
                           noise.get("wind_block")))
    multi = details.get("multipoint")
    if isinstance(multi, dict) and multi.get("editable"):
        out.append(_toggle("multipoint", "Two devices at once",
                           multi.get("enabled")))
    return out


def _noise(one: dict) -> list[dict]:
    """Noise control macOS keeps to itself: through its Shortcuts app."""

    able = models.noise_modes(one["vendor"], one["product"])
    if not able:
        return []
    if not noise_shortcut.ready():
        return [_action("noise_setup", "Set up noise control")]
    return [_choice("noise", "Noise control", None,
                    {m["id"]: m["name"] for m in able})]


def _sound(address: str, look: dict) -> list[dict]:
    """What macOS lets any app set for a sound device."""

    if not look:
        return []
    out = []
    here = mac_audio.at_address(address, "output") if address else None
    if here:
        level = mac_audio.volume(here["id"])
        if level is not None:
            out.append({"id": "volume", "label": "Volume", "kind": "level",
                        "value": level, "min": 0, "max": 100, "unit": "%"})
        out.append(_toggle("output", "Play this computer's sound",
                           look["output"] == here["id"]))
    hears = {d["id"]: d["name"] for d in look["devices"] if d["input"]}
    if hears:
        out.append(_choice("microphone", "Microphone this computer uses",
                           look["input"], hears))
    return out


def _playing() -> list[dict]:
    """Play, pause and skip, while Flash or a music app plays."""

    from . import player

    shown = player.now() or player.outside()
    if not shown or shown.get("app") == player.ELSEWHERE:
        return []
    out = [_toggle("playing", "Music playing", not shown.get("paused"))]
    if shown.get("has_next"):
        out.append(_action("next", "Next song"))
    if shown.get("has_previous"):
        out.append(_action("previous", "Previous song"))
    return out


def _flash(one: dict) -> list[dict]:
    """Flash's own settings for headphones."""

    prefs = page_prefs.read()
    known = models.known(one["vendor"], one["product"])
    out = []
    if "place" in known["works"] if known else one["vendor"] == models.APPLE:
        out.append(_toggle("place", "Voices stay in place",
                           prefs.get(PREFS["place"]) != "off"))
    out.append(_toggle("news", "Tell me when long work is done",
                       prefs.get(PREFS["news"]) != "off"))
    if on_devices.publish is not None:
        out.append(_toggle("mute", "Mute me in voice mode", None))
    return out


def _battery(battery: dict) -> dict:
    """{"battery": the lowest of what is worn, "notes"}."""

    worn = [v for k, v in battery.items() if k.lower() != "case"]
    if not battery:
        return {}
    out: dict[str, Any] = {"battery": min(worn or battery.values())}
    if len(battery) > 1:
        out["notes"] = "Battery: " + ", ".join(
            f"{k.lower()} {v}%" for k, v in battery.items()) + "."
    return out


def _pair(one: dict, look: dict, own: dict, details: dict) -> dict:
    known = models.known(one["vendor"], one["product"])
    said = {"id": one["address"] or COMPUTER, "kind": "bluetooth",
            "name": one["name"] or "Headphones",
            **_battery(details.get("battery") or one["battery"])}
    if known:
        said["model"] = known["name"]
    noise = [] if own else _noise(one)
    notes = [said.get("notes", "")]
    if noise and noise[0]["id"] == "noise":
        last = noise_shortcut.last(one["address"])
        notes.append("macOS tells no app which noise control mode they are "
                     "on" + (f"; Flash set {models.NOISE[last]} last."
                             if last else "."))
    said["notes"] = " ".join(n for n in notes if n)
    said["controls"] = (
        _own(own, details) + noise + _sound(one["address"], look)
        + _playing() + _flash(one)
        + ([_action("disconnect", "Disconnect")] if one["address"] else []))
    clean = on_devices.clean_headphones([said])[0]
    return {**clean, **({"model": known["name"]} if known else {})}


def report() -> dict:
    """This computer's headphones as a device reports its own, with "paired":
    the ones that could be connected. {} when this isn't a Mac."""

    if sys.platform != "darwin":
        return {}
    said: dict[str, Any] = {
        "device": COMPUTER, "name": "This computer", "at": time.time(),
        "headphones": [], "paired": []}
    own: dict = {}
    details: dict = {}
    try:
        found = system.any_status()
        if found.get("connected") and not found.get("system"):
            own, details = found, system.any_control("details")
    except HeadphoneError as exc:
        said["can"] = str(exc)
    on = list(system.on())
    if own and not on:
        on = [{"name": own.get("name"), "battery": {}, "address": "",
               "vendor": 0, "product": 0}]
    look = mac_audio.look() if on else {}
    for one in on:
        # A protocol of its own is spoken with one pair: the first that
        # isn't known to go without.
        mine = bool(own) and one["vendor"] != models.APPLE
        said["headphones"].append(
            _pair(one, look, own if mine else {}, details if mine else {}))
        if mine:
            own = {}
    said["paired"] = [{"id": o["address"], "name": o["name"]}
                      for o in system.off() if o["address"]]
    return said


# Changing them ------------------------------------------------------------


def _set_eq(control: str, value: Any) -> str:
    from . import headphones

    bands = (system.any_control("details").get("eq") or [])
    if len(bands) != 3:
        raise HeadphoneError("Their equalizer can't be read now.")
    levels = [int(b["value"]) for b in bands]
    levels[EQ.index(control)] = int(value)
    headphones.control("eq", levels)
    return f"{control.capitalize()} is {int(value)} now."


def _set_sound(h: dict, control: str, value: Any) -> str:
    if control == "microphone":
        mac_audio.choose("input", int(value))
        named = next((d["name"] for d in mac_audio.devices()
                      if d["id"] == int(value)), "it")
        return f"This computer listens through {named} now."
    here = mac_audio.at_address(h["id"], "output")
    if here is None:
        raise HeadphoneError(f"{h['name']} can't play sound just now.")
    if control == "volume":
        mac_audio.set_volume(here["id"], int(value))
        return f"{h['name']} is at {int(value)}% now."
    if value:
        mac_audio.choose("output", here["id"])
        return f"This computer plays through {h['name']} now."
    other = mac_audio.built_in("output")
    if other is None:
        raise HeadphoneError("This computer has no speakers of its own to "
                             "play through.")
    mac_audio.choose("output", other["id"])
    return f"This computer plays through {other['name']} now."


def _set_music(control: str, value: Any) -> str:
    from . import player

    verb = control if control != "playing" else (
        "resume" if value else "pause")
    try:
        return (player.control if player.playing() else player.app_control)(
            verb)
    except player.PlayerError as exc:
        raise HeadphoneError(str(exc)) from None


def _set_flash(control: str, value: Any) -> str:
    said = {"place": "Voices stay in place as you turn your head",
            "news": "Long work that is done is told in your headphones"}
    if control == "mute":
        if on_devices.publish is None:
            raise HeadphoneError("Voice mode isn't open.")
        on_devices.publish({"type": "headphones-do", "do": "mute",
                            "on": bool(value)})
        return ("Your microphone is off in voice mode." if value
                else "Your microphone is on again.")
    page_prefs.put(PREFS[control], "on" if value else "off")
    if on_devices.publish is not None:
        on_devices.publish({"type": "status"})
    return f"{said[control]}: {'on' if value else 'off'}."


def change(h: dict, control: str, value: Any) -> str:
    """Changes CONTROL of the pair H (one of report()'s) to VALUE; what was
    done, in words."""

    from . import headphones

    try:
        if control == "mode":
            found = system.any_status(int(value))
            names = {m["id"]: m["name"] for m in found.get("modes") or []}
            return (f"The headphones on this computer are on "
                    f"{names.get(found.get('current'), 'the new mode')} now.")
        if control == "noise":
            return noise_shortcut.switch(int(value), h["id"])
        if control == "noise_setup":
            return set_up_noise(h)
        if control in EQ:
            return _set_eq(control, value)
        if control in ("volume", "output", "microphone"):
            return _set_sound(h, control, value)
        if control in ("playing", "next", "previous"):
            return _set_music(control, value)
        if control in (*PREFS, "mute"):
            return _set_flash(control, value)
        if control == "disconnect":
            return link(h["id"], h["name"], False)
        headphones.control(control, value)
    except (mac_audio.AudioError, noise_shortcut.NoiseError) as exc:
        raise HeadphoneError(str(exc)) from None
    return "Done on the headphones connected to this computer."


def set_up_noise(h: dict) -> str:
    done = noise_shortcut.make(h["name"], h["id"])
    if done["opened"]:
        return ("Shortcuts is asking to add “" + noise_shortcut.NAME
                + "”. Press Add Shortcut there, and noise control works "
                "from then on.")
    raise HeadphoneError(done["why"] + " " + " ".join(
        f"{i}. {s}" for i, s in enumerate(done["steps"], 1)))


def link(address: str, name: str, on: bool, wait: float = 6) -> str:
    """Connects the paired headphones at ADDRESS and plays through them, or
    disconnects them."""

    from . import bluetooth_link

    bluetooth_link.link(address, on)
    system.forget()
    if not on:
        return f"{name} are disconnected from this computer."
    here: Optional[dict] = None
    until = time.monotonic() + wait
    while here is None and time.monotonic() < until:
        try:
            here = mac_audio.at_address(address, "output")
        except (mac_audio.AudioError, OSError):
            break
        if here is None:
            time.sleep(0.4)
    if here is None:
        return f"{name} are connected to this computer."
    if mac_audio.chosen("output") != here["id"]:
        mac_audio.choose("output", here["id"])
    return f"{name} are connected, and this computer plays through them."
