"""Headphones connected to paired devices: what each device says is plugged
in or connected to it, and what of theirs can be changed, and asking that
device to change it. The phone and the watch take part, and so can any
device's app: nothing here knows one from another.

A device:
  - reports with the command "device-headphones" ({"headphones": [...]})
    whenever what is connected changes, and when asked;
  - hears an ask as the event "headphones-ask" ({id, headphones, control,
    value}; control "" means "report again"), or, with no event stream
    open, fetches its asks with "device-headphones-asks";
  - answers with "device-headphones-done" ({id, ok, said, headphones}).

A report's headphones are each {"id", "name", "kind", "battery",
"controls": [...], "notes"}, a control {"id", "label", "kind" (choice,
toggle, level, action), "value", "choices": [{"value", "label"}], "min",
"max", "unit"}. Profiles (headphone_profiles.py) tell a device how to
reach the controls of headphones that speak a known protocol.
"""

from __future__ import annotations

import secrets
import threading
import time
from collections.abc import Callable
from typing import Any, Optional

# Set by the web server as it starts: how to tell a device.
publish: Optional[Callable[[dict], None]] = None

KINDS = ("choice", "toggle", "level", "action", "info")
MAX_HEADPHONES = 6
MAX_CONTROLS = 24
MAX_CHOICES = 16
# A report older than this is said with its age; one much older is left out.
FRESH = 600
GONE = 6 * 3600
ASK_SECONDS = 15
ASK_KEPT = 30

_lock = threading.Lock()
_reports: dict[str, dict] = {}
_asks: dict[str, list[dict]] = {}
_answers: dict[str, dict] = {}
_waits: dict[str, threading.Event] = {}


def _text(value: Any, size: int) -> str:
    return " ".join(str(value or "").split())[:size]


def _number(value: Any) -> Optional[float]:
    if isinstance(value, bool):
        return None
    try:
        found = float(value)
    except (TypeError, ValueError):
        return None
    return found if found == found and abs(found) < 1e9 else None


def _value(value: Any) -> Any:
    if isinstance(value, bool) or value is None:
        return value
    found = _number(value)
    if found is not None:
        return int(found) if found == int(found) else round(found, 3)
    return _text(value, 60)


def clean_control(raw: Any) -> Optional[dict]:
    """A control as a device said it, kept to its known shape."""

    if not isinstance(raw, dict):
        return None
    kind = str(raw.get("kind") or "")
    ident = _text(raw.get("id"), 40)
    if kind not in KINDS or not ident:
        return None
    out: dict[str, Any] = {"id": ident, "kind": kind,
                           "label": _text(raw.get("label"), 40) or ident}
    if "value" in raw:
        out["value"] = _value(raw.get("value"))
    if kind == "choice":
        choices = []
        for c in raw.get("choices") or []:
            if isinstance(c, dict) and _text(c.get("label"), 40):
                choices.append({"value": _value(c.get("value")),
                                "label": _text(c.get("label"), 40)})
        if not choices:
            return None
        out["choices"] = choices[:MAX_CHOICES]
    if kind == "level":
        low, high = _number(raw.get("min")), _number(raw.get("max"))
        if low is None or high is None or low >= high:
            return None
        out.update(min=_value(low), max=_value(high))
        unit = _text(raw.get("unit"), 8)
        if unit:
            out["unit"] = unit
    if raw.get("read_only") is True:
        out["read_only"] = True
    return out


def clean_headphones(raw: Any) -> list[dict]:
    found = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        name = _text(item.get("name"), 60)
        ident = _text(item.get("id"), 64) or name
        if not ident:
            continue
        one: dict[str, Any] = {"id": ident, "name": name or "Headphones",
                               "kind": _text(item.get("kind"), 20)}
        battery = _number(item.get("battery"))
        if battery is not None and 0 <= battery <= 100:
            one["battery"] = int(battery)
        controls = [c for c in map(clean_control, item.get("controls") or [])
                    if c]
        one["controls"] = controls[:MAX_CONTROLS]
        notes = _text(item.get("notes"), 300)
        if notes:
            one["notes"] = notes
        found.append(one)
    return found[:MAX_HEADPHONES]


def report(device: str, name: str, body: dict,
           now: Optional[float] = None) -> dict:
    """What DEVICE (its id, NAME as the user knows it) says is connected."""

    if not device:
        raise ValueError(
            "Only a paired device can say what headphones it has."
        )
    said = {"device": device, "name": _text(name, 40) or "Device",
            "kind": _text(body.get("kind"), 20),
            "headphones": clean_headphones(body.get("headphones")),
            "can": _text(body.get("can"), 300),
            "at": time.time() if now is None else now}
    with _lock:
        _reports[device] = said
    return said


def reports(now: Optional[float] = None) -> list[dict]:
    """Every device's last report that isn't too old, newest first."""

    now = time.time() if now is None else now
    with _lock:
        for device in [d for d, r in _reports.items()
                       if now - r["at"] > GONE]:
            _reports.pop(device, None)
        return sorted((dict(r) for r in _reports.values()),
                      key=lambda r: -r["at"])


def forget(device: str) -> None:
    with _lock:
        _reports.pop(device, None)
        _asks.pop(device, None)


def ask(device: str, headphones: str = "", control: str = "",
        value: Any = None, wait: float = ASK_SECONDS) -> dict:
    """Asks DEVICE to change CONTROL of HEADPHONES to VALUE (control "":
    to report again), and waits for its answer: {"ok", "said",
    "headphones"}. {"ok": False, "said": why} when it doesn't answer."""

    ident = secrets.token_hex(4)
    entry = {"id": ident, "headphones": _text(headphones, 64),
             "control": _text(control, 40), "value": _value(value),
             "at": time.time()}
    done = threading.Event()
    with _lock:
        waiting = [a for a in _asks.get(device, [])
                   if time.time() - a["at"] < ASK_KEPT]
        _asks[device] = (waiting + [entry])[-8:]
        _waits[ident] = done
    if publish is not None:
        try:
            publish({"type": "headphones-ask", "to": device, **entry})
        except Exception:  # noqa: BLE001,S110 -- the device can still fetch it
            pass
    done.wait(max(0.0, wait))
    with _lock:
        _waits.pop(ident, None)
        answer = _answers.pop(ident, None)
        _asks[device] = [a for a in _asks.get(device, []) if a["id"] != ident]
    if answer is None:
        return {"ok": False, "said": (
            "The device didn't answer. Its Flash app has to be open, or "
            "allowed to stay connected in the background.")}
    return answer


def asks_for(device: str) -> list[dict]:
    """The asks waiting for DEVICE, handed over once."""

    with _lock:
        waiting = [a for a in _asks.pop(device, [])
                   if time.time() - a["at"] < ASK_KEPT]
    return waiting


def answered(device: str, name: str, body: dict) -> dict:
    """DEVICE's answer to an ask, and its report with it, if any."""

    ident = _text(body.get("id"), 16)
    answer = {"ok": body.get("ok") is True,
              "said": _text(body.get("said"), 300)}
    if isinstance(body.get("headphones"), list):
        report(device, name, body)
        answer["headphones"] = clean_headphones(body.get("headphones"))
    with _lock:
        if ident in _waits:
            _answers[ident] = answer
            _waits[ident].set()
    return answer


# Saying it --------------------------------------------------------------


def describe_control(control: dict) -> str:
    kind, value = control["kind"], control.get("value")
    shown = ""
    if kind == "choice":
        label = next((c["label"] for c in control["choices"]
                      if c["value"] == value), "")
        options = ", ".join(c["label"] for c in control["choices"])
        shown = f"{label or 'unknown'} (choices: {options})"
    elif kind == "toggle":
        shown = "unknown" if value is None else ("on" if value else "off")
    elif kind == "level":
        unit = control.get("unit", "")
        shown = (f"{value}{unit}" if value is not None else "unknown") + \
            f" ({control['min']} to {control['max']}{unit})"
    elif kind == "action":
        shown = "an action"
    else:
        shown = str(value)
    ro = " (read only)" if control.get("read_only") else ""
    return f"{control['label']} [{control['id']}]: {shown}{ro}"


def describe(device_name: str, headphones: list[dict], age: float = 0) -> str:
    lines = []
    when = f", as it said {int(age // 60)} min ago" if age > FRESH else ""
    if not headphones:
        return f"{device_name}: no headphones connected{when}."
    for h in headphones:
        battery = f", battery {h['battery']}%" if "battery" in h else ""
        kind = f" ({h['kind']})" if h.get("kind") else ""
        lines.append(f"{device_name}: {h['name']}{kind} [{h['id']}]"
                     f"{battery}{when}")
        lines += [f"  - {describe_control(c)}" for c in h["controls"]]
        if not h["controls"]:
            lines.append("  - nothing Flash can change on these from here")
        if h.get("notes"):
            lines.append(f"  - {h['notes']}")
    return "\n".join(lines)


def pick_value(control: dict, said: Any) -> Any:
    """What the model said (a label, a number, on or off) as the control's
    own value. ValueError, with the choices, when it isn't one."""

    kind = control["kind"]
    if control.get("read_only"):
        raise ValueError(f"{control['label']} can only be read.")
    if kind == "choice":
        for c in control["choices"]:
            if str(said).strip().lower() in (str(c["label"]).lower(),
                                             str(c["value"]).lower()):
                return c["value"]
        options = ", ".join(c["label"] for c in control["choices"])
        raise ValueError(f"{control['label']} can be {options}.")
    if kind == "toggle":
        if isinstance(said, bool):
            return said
        word = str(said).strip().lower()
        if word in ("on", "true", "yes", "1"):
            return True
        if word in ("off", "false", "no", "0"):
            return False
        raise ValueError(f"{control['label']} is on or off.")
    if kind == "level":
        found = _number(said)
        if found is None or not control["min"] <= found <= control["max"]:
            raise ValueError(f"{control['label']} goes from {control['min']} "
                             f"to {control['max']}.")
        return int(found) if found == int(found) else found
    if kind == "action":
        return True
    raise ValueError(f"{control['label']} can only be read.")
