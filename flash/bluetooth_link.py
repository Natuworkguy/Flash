"""Connects or disconnects Bluetooth headphones paired with this Mac, through
macOS's own Bluetooth framework, and, for mac_noise.py, reads or sets their
noise control where macOS keeps that on the Bluetooth device.

Run as a process of its own ("python -m flash.bluetooth_link connect
<address>"), as headphones.py's checks are: macOS ends a process that may not
use Bluetooth, and that must never be Flash itself.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import subprocess  # nosec B404 -- this module, run again on its own
import sys
from typing import Any, Optional

from .headphones import HeadphoneError

MODES = (1, 2, 3, 4)  # as headphone_models.NOISE numbers them
ADDRESS = re.compile(r"(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}")


def link(address: str, on: bool) -> None:
    """Connect (ON) or disconnect the paired headphones at ADDRESS."""

    if sys.platform != "darwin":
        raise HeadphoneError("Only a Mac can do this.")
    if not ADDRESS.fullmatch(address):
        raise HeadphoneError("Those headphones have no Bluetooth address.")
    _run("connect" if on else "disconnect", address)


def noise(address: str, mode: Optional[int] = None) -> Optional[int]:
    """The noise control mode the headphones at ADDRESS are on, None where
    it can't be told; MODE set first when one is given."""

    if sys.platform != "darwin" or not ADDRESS.fullmatch(address):
        return None
    try:
        now = _run("noise", address, *([] if mode is None else [str(mode)]))
    except HeadphoneError:
        return None
    return now if now in MODES else None


def _run(*args: str) -> Optional[int]:
    """The helper's answer; raises what went wrong."""

    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(
        p for p in (root, os.environ.get("PYTHONPATH", "")) if p)}
    try:
        done = subprocess.run(  # nosec B603 -- this module, checked address
            [sys.executable, "-m", "flash.bluetooth_link", *args],
            capture_output=True, text=True,
            encoding="utf-8", errors="replace", env=env, timeout=30,
            stdin=subprocess.DEVNULL, check=False)
        said = json.loads(done.stdout.strip().splitlines()[-1])
    except subprocess.TimeoutExpired as exc:
        raise HeadphoneError("The headphones didn't answer in time. Are they "
                             "out of their case?") from exc
    except (OSError, ValueError, IndexError) as exc:
        raise HeadphoneError("Bluetooth didn't answer on this Mac.") from exc
    if said.get("error"):
        raise HeadphoneError(str(said["error"]))
    return said.get("mode")


def _noise(device: Any, mode: Optional[int]) -> Optional[int]:
    # Newer systems keep it on the device's peer, older ones on the device.
    # Neither is public, so either may be gone.
    for find in (lambda: device.valueForKey_("classicPeer"),
                 lambda: device):
        with contextlib.suppress(Exception):
            there = find()
            if there is None or int(
                    there.valueForKey_("listeningMode")) not in MODES:
                continue
            if mode is not None:
                there.setValue_forKey_(mode, "listeningMode")
            return int(there.valueForKey_("listeningMode"))
    return None


def _here(action: str, address: str, mode: Optional[int] = None) -> dict:
    """{"error": what went wrong, or None, "mode": for "noise"}."""

    from . import headphones, macapp

    if not headphones._bluetooth_allowed():
        return {"error": (
            f"macOS hasn't let {macapp.holder()} use Bluetooth. Turn it on "
            "in System Settings > Privacy & Security > Bluetooth.")}
    try:
        from IOBluetooth import IOBluetoothDevice
    except ImportError:
        return {"error": "Bluetooth support is missing. Update Flash to "
                         "install it."}
    device = IOBluetoothDevice.deviceWithAddressString_(
        address.replace(":", "-"))
    if device is None or not device.isPaired():
        return {"error": "Those headphones aren't paired with this Mac."}
    if action == "noise":
        return {"error": None, "mode": _noise(device, mode)}
    if bool(device.isConnected()) == (action == "connect"):
        return {"error": None}
    failed = (device.openConnection() if action == "connect"
              else device.closeConnection())
    if not failed:
        return {"error": None}
    if action == "connect":
        return {"error": "They didn't connect. Take them out of their case "
                         "and keep them close, then try again."}
    return {"error": "macOS didn't disconnect them."}


def main() -> None:
    action, address, mode = (sys.argv[1:] + ["", "", ""])[:3]
    if action not in ("connect", "disconnect", "noise") or \
            not ADDRESS.fullmatch(address):
        print(json.dumps({"error": "Say connect or disconnect, and which."}))
        return
    print(json.dumps(_here(action, address,
                           int(mode) if mode in map(str, MODES) else None)))


if __name__ == "__main__":
    main()
