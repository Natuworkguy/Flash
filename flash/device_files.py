"""A file handed to one paired device, which fetches it from Flash itself.

New firmware for Flash Bot goes this way: the robot already reaches Flash,
so it downloads the file from Flash (GET /api/device-file?k=KEY, with its
own key), rather than this computer reaching out to the robot, which a
network or the computer's privacy settings can stop. The device says how
it went (report), and whoever offered the file reads that (status).
"""

from __future__ import annotations

import secrets
import shutil
import threading
import time
from pathlib import Path
from typing import Optional

from .paths import FLASH_DIR

LASTS = 30 * 60
MOST_BYTES = 16 * 1024 * 1024
_lock = threading.Lock()
_files: dict[str, dict] = {}


def _folder() -> Path:
    return FLASH_DIR / "device-files"


def _prune(now: float) -> None:
    for key, rec in list(_files.items()):
        if now - rec["at"] > LASTS:
            _files.pop(key, None)
            Path(rec["path"]).unlink(missing_ok=True)


def offer(source: str, device: str = "") -> dict:
    """SOURCE (a file on this computer) for DEVICE (its id; "" for any
    paired device) to fetch: its key and the path to fetch it at."""

    src = Path(str(source or "")).expanduser()
    if not src.is_file():
        raise ValueError(f"There's no file at {src}.")
    size = src.stat().st_size
    if not 0 < size <= MOST_BYTES:
        raise ValueError("A file for a device is up to 16 MB.")
    key = secrets.token_hex(16)
    folder = _folder()
    folder.mkdir(parents=True, exist_ok=True)
    kept = folder / f"{key}.bin"
    shutil.copyfile(src, kept)
    now = time.time()
    with _lock:
        _prune(now)
        _files[key] = {"path": str(kept), "size": size,
                       "device": str(device or "")[:16], "sent": 0,
                       "fetched": False, "result": None, "at": now}
    return {"key": key, "size": size, "path": f"/api/device-file?k={key}"}


def opened(key: str, device: str) -> Optional[tuple[Path, int]]:
    """The file for KEY, if DEVICE may have it."""

    with _lock:
        rec = _files.get(str(key or ""))
        if rec is None or (rec["device"] and rec["device"] != device):
            return None
        rec["sent"] = 0
        return Path(rec["path"]), rec["size"]


def sent(key: str, count: int) -> None:
    with _lock:
        rec = _files.get(key)
        if rec is not None:
            rec["sent"] = count
            rec["fetched"] = count >= rec["size"]


def report(key: str, ok: bool, why: str = "") -> None:
    """The device's word on it: written and checked, or why not."""

    with _lock:
        rec = _files.get(str(key or ""))
        if rec is None:
            raise ValueError("No such file.")
        rec["result"] = {"ok": bool(ok), "why": str(why or "")[:200]}


def status(key: str) -> dict:
    with _lock:
        rec = _files.get(str(key or ""))
        if rec is None:
            return {"known": False}
        return {"known": True, "size": rec["size"], "sent": rec["sent"],
                "fetched": rec["fetched"], "result": rec["result"]}


def done(key: str) -> None:
    with _lock:
        rec = _files.pop(str(key or ""), None)
    if rec is not None:
        Path(rec["path"]).unlink(missing_ok=True)
