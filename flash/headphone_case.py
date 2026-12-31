"""The charging case of the headphones paired with this Mac: what its lid
did, how full it is and how near it was, as Flash's own app on the Mac last
saw it (window.swift, CaseWatch).

The page there hands each sighting over with the "headphone-case" command,
and does what was picked for it. What the lid did is kept here, so that
anything else can start on it too: a spark or a wait ("case:open", see
triggers.py), and every extension that follows events ("case", see
progress.py).

Neither a button on a case nor a speaker in it is open to apps: macOS and
iOS hand no app a press on it, and only Find My may play a sound on it.
"""

from __future__ import annotations

import json
import subprocess  # nosec B404 -- macOS's own opener
import sys
import threading
import time
from typing import Any, Optional

from . import headphone_models as models
from . import system_headphones as system

FILE = "headphone-case.json"
# What the lid can do, as the app says it, and as an event is named: opened;
# closed with both earbuds inside, so they were put away; and shut and
# opened again at once, which nobody does by accident.
DID = {"opened": "open", "closed": "away", "snapped": "snap"}
EVENTS = {
    "open": "the headphones' case opening",
    "away": "the headphones being put in their case",
    "snap": "the headphones' case being shut and opened again at once",
}
KEPT = 20
# Weaker than this, and it is no longer an arm's length away.
CLOSE_BY = -60
NEAR = -75

_lock = threading.Lock()


def _path():
    from . import workspace

    return workspace.store() / FILE


def _read() -> dict:
    try:
        found = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


# Which cases count ---------------------------------------------------------


def paired() -> list[dict]:
    """The earbuds paired with this Mac that have a case with a lid Flash
    can see: {"name", "model" (their number), "called"}. A broadcast says
    which model it comes from, never whose it is."""

    if sys.platform != "darwin":
        return []
    found = []
    for one in system.on() + system.off():
        if one["vendor"] != models.APPLE or not one["product"]:
            continue
        known = models.known(one["vendor"], one["product"])
        if known and "lid" not in known["works"]:
            continue
        found.append({"name": one["name"], "model": one["product"],
                      "called": known["name"] if known else ""})
    return found


# What was seen -------------------------------------------------------------


def _percent(value: Any) -> Optional[int]:
    return value if isinstance(value, int) and not isinstance(value, bool) \
        and 0 <= value <= 100 else None


def seen(body: dict, now: Optional[float] = None) -> dict:
    """Keeps one sighting the app handed over, and tells whoever follows
    what the lid did."""

    did = str(body.get("did") or "")
    if did not in (*DID, "seen"):
        raise ValueError("The case opened, closed, snapped or was seen.")
    model, signal = body.get("model"), body.get("signal")
    if not isinstance(model, int) or not isinstance(signal, int):
        raise ValueError("Which case, and how near it was, is missing.")
    now = time.time() if now is None else now
    both = body.get("both") is True
    said = {
        "at": now, "model": model, "signal": max(-127, min(0, signal)),
        "lid": "closed" if body.get("lid") == "closed" else "open",
        "both": both, "charging": body.get("charging") is True,
        **{part: level for part in ("battery", "left", "right")
           if (level := _percent(body.get(part))) is not None},
    }
    event = DID.get(did, "")
    if event == "away" and not both:
        # The lid alone: they were taken out, or one is still worn.
        event = ""
    with _lock:
        kept = _read()
        moves = kept.get("moves")
        moves = moves if isinstance(moves, list) else []
        if event:
            moves = [*moves, {"at": now, "did": event}][-KEPT:]
        path = _path()
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_suffix(".tmp")
        temp.write_text(json.dumps({"seen": said, "moves": moves}),
                        encoding="utf-8")
        temp.replace(path)
    if event:
        from . import progress

        progress.tell("case", did=event, **{
            k: v for k, v in said.items() if k in ("both", "battery")})
    return {"did": event}


def last() -> dict:
    """The last sighting, {} with none."""

    found = _read().get("seen")
    return found if isinstance(found, dict) and "at" in found else {}


def moves(since: float) -> list[dict]:
    """What the lid did after SINCE: {"at", "did"} each."""

    found = _read().get("moves")
    return [m for m in found if isinstance(m, dict)
            and float(m.get("at") or 0) > since
            and m.get("did") in EVENTS] if isinstance(found, list) else []


# In words ------------------------------------------------------------------


def _ago(seconds: float) -> str:
    minutes = int(seconds // 60)
    if minutes < 1:
        return "just now"
    if minutes < 60:
        return f"{minutes} min ago"
    hours = minutes // 60
    return f"{hours} h ago" if hours < 48 else f"{hours // 24} days ago"


def _near(signal: int) -> str:
    if signal >= CLOSE_BY:
        return "right by this Mac"
    return "near this Mac" if signal >= NEAR else "some way from this Mac"


def words(now: Optional[float] = None) -> str:
    """The last sighting as Settings and the headphones tool say it, ""
    with none."""

    found = last()
    if not found:
        return ""
    now = time.time() if now is None else now
    parts = [f"{found['battery']}%" if "battery" in found else "",
             "charging" if found["charging"] else "",
             f"lid {found['lid']}",
             f"seen {_ago(now - found['at'])} {_near(found['signal'])}"]
    return ", ".join(p for p in parts if p)


def _rings() -> str:
    """The name of the earbuds whose case can ring, "" when none is known
    to. ValueError when it is known that it can't."""

    if sys.platform != "darwin":
        raise ValueError("Only a Mac can open Find My here. On an iPhone it "
                         "is in Find My, Devices, your earbuds, Play Sound.")
    mine = paired()
    for one in mine:
        known = models.known(models.APPLE, one["model"])
        if known and "speaker" in known["works"]:
            return one["name"]
    if mine and all(one["called"] for one in mine):
        raise ValueError(f"The case of {mine[0]['name']} "
                         f"({mine[0]['called']}) has no speaker, so it "
                         "can't ring.")
    return ""


def find_my() -> str:
    """Opens Find My, which alone may play a sound on the case, and says
    what to press there."""

    named = _rings() or "your earbuds"
    done = subprocess.run(  # nosec B603 -- a fixed command
        ["/usr/bin/open", "-b", "com.apple.findmy"], capture_output=True,
        timeout=20, check=False)
    if done.returncode:
        raise ValueError("Find My wouldn't open. Open it yourself: Devices, "
                         f"{named}, Play Sound.")
    return f"In Find My, pick {named} under Devices, then Play Sound."


def ring() -> str:
    """The same for the model, which can press it there."""

    return (f"Nothing has rung yet. Find My is open on this Mac: "
            f"{find_my()} Pick the charging case where it asks which. Press "
            "these with your computer control if it is on; otherwise tell "
            "the user the presses. Say that it rang only once Find My shows "
            "it playing. " + where())


def where() -> str:
    said = words()
    return f"The case was last seen: {said}." if said else (
        "Flash hasn't seen the case itself: that needs \"Use the case as a "
        "button\" turned on in Settings, Connectors, Headphones, in Flash's "
        "own app on the Mac.")
