"""Connects or disconnects Bluetooth headphones paired with this Mac, through
macOS's own Bluetooth framework.

Run as a process of its own ("python -m flash.bluetooth_link connect
<address>"), as headphones.py's checks are: macOS ends a process that may not
use Bluetooth, and that must never be Flash itself.
"""

from __future__ import annotations

import json
import os
import re
import subprocess  # nosec B404 -- this module, run again on its own
import sys
from typing import Optional

from .headphones import HeadphoneError

ADDRESS = re.compile(r"(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}")


def link(address: str, on: bool) -> None:
    """Connect (ON) or disconnect the paired headphones at ADDRESS."""

    if sys.platform != "darwin":
        raise HeadphoneError("Only a Mac can do this.")
    if not ADDRESS.fullmatch(address):
        raise HeadphoneError("Those headphones have no Bluetooth address.")
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(
        p for p in (root, os.environ.get("PYTHONPATH", "")) if p)}
    try:
        done = subprocess.run(  # nosec B603 -- this module, checked address
            [sys.executable, "-m", "flash.bluetooth_link",
             "connect" if on else "disconnect", address],
            capture_output=True, text=True, env=env, timeout=30,
            stdin=subprocess.DEVNULL, check=False)
        said = json.loads(done.stdout.strip().splitlines()[-1])
    except subprocess.TimeoutExpired as exc:
        raise HeadphoneError("The headphones didn't answer in time. Are they "
                             "out of their case?") from exc
    except (OSError, ValueError, IndexError) as exc:
        raise HeadphoneError("Bluetooth didn't answer on this Mac.") from exc
    if said.get("error"):
        raise HeadphoneError(str(said["error"]))


def _here(action: str, address: str) -> Optional[str]:
    """What went wrong, or None."""

    from . import headphones, macapp

    if not headphones._bluetooth_allowed():
        return (f"macOS hasn't let {macapp.holder()} use Bluetooth. Turn it "
                "on in System Settings > Privacy & Security > Bluetooth.")
    try:
        from IOBluetooth import IOBluetoothDevice
    except ImportError:
        return "Bluetooth support is missing. Update Flash to install it."
    device = IOBluetoothDevice.deviceWithAddressString_(
        address.replace(":", "-"))
    if device is None or not device.isPaired():
        return "Those headphones aren't paired with this Mac."
    if bool(device.isConnected()) == (action == "connect"):
        return None
    failed = (device.openConnection() if action == "connect"
              else device.closeConnection())
    if not failed:
        return None
    if action == "connect":
        return ("They didn't connect. Take them out of their case and keep "
                "them close, then try again.")
    return "macOS didn't disconnect them."


def main() -> None:
    action, address = (sys.argv[1:] + ["", ""])[:2]
    if action not in ("connect", "disconnect") or \
            not ADDRESS.fullmatch(address):
        print(json.dumps({"error": "Say connect or disconnect, and which."}))
        return
    print(json.dumps({"error": _here(action, address)}))


if __name__ == "__main__":
    main()
