"""Waking a paired device that sleeps: a robot in deep sleep wakes every
few minutes, asks Flash whether it is wanted, and sleeps again if not.

Anyone with the page, the robot's own helper, or POST /api/wake asks for a
wake (ask); the device takes it as it checks (take, GET /api/wake). Kept in
Flash's folder, so a wake asked just before Flash restarts still counts.
"""

from __future__ import annotations

import json
import threading
import time

from .paths import FLASH_DIR

LASTS = 30 * 60          # a wake nobody took is dropped after this
_lock = threading.Lock()


def _file():
    return FLASH_DIR / "wakes.json"


def _load() -> dict:
    try:
        found = json.loads(_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    now = time.time()
    return {k: v for k, v in found.items()
            if isinstance(v, dict) and now - float(v.get("at", 0)) < LASTS}


def _save(wakes: dict) -> None:
    path = _file()
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(wakes), encoding="utf-8")
    temp.replace(path)


def ask(device: str, why: str = "") -> dict:
    """DEVICE (its id) is to wake at its next check; WHY ("update", or
    "" for a plain wake) is told to it."""

    device = str(device or "").strip()[:16]
    if not device:
        raise ValueError("Which device? Its id, from the Devices page.")
    with _lock:
        wakes = _load()
        wakes[device] = {"why": str(why or "")[:20], "at": time.time()}
        _save(wakes)
    return {"device": device, "asked": True}


def pending(device: str) -> dict:
    with _lock:
        return dict(_load().get(str(device or "")) or {})


def take(device: str) -> dict:
    """Asked by the device itself as it checks: whether to wake, why, and
    how many seconds ago it was asked (-1 for none). Taken once."""

    with _lock:
        wakes = _load()
        found = wakes.pop(str(device or ""), None)
        if found is not None:
            _save(wakes)
    ago = int(time.time() - float(found.get("at", 0))) if found else -1
    return {"wake": found is not None, "why": (found or {}).get("why", ""),
            "ago": ago}


def cancel(device: str) -> None:
    with _lock:
        wakes = _load()
        if wakes.pop(str(device or ""), None) is not None:
            _save(wakes)
