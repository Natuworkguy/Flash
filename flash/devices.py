"""What is connected, and how charged: the Mac's own battery (pmset),
its Bluetooth devices (system_profiler), the network it is on, and the
paired Apple Watch as it last reported itself. Read-only throughout.

The watch sends its battery with the "device" command when Flash is
opened on it; that is kept in ~/.flash/watch.json.
"""

from __future__ import annotations

import json
import re
import subprocess  # nosec B404
import sys
import time
from typing import Any, Optional

from . import paths


def _watch_file():
    return paths.FLASH_DIR / "watch.json"


def save_watch(battery: Any, charging: Any = False, name: str = "",
               now: Optional[float] = None) -> dict:
    """Keep what the watch said of itself. BATTERY is 0 to 1, or 0 to 100."""

    level = float(battery)
    if level <= 1:
        level *= 100
    if not 0 <= level <= 100:
        raise ValueError("Battery level out of range.")
    data = {
        "battery": round(level),
        "charging": bool(charging),
        "name": " ".join(str(name or "").split())[:40],
        "at": time.time() if now is None else now,
    }
    path = _watch_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")
    return data


def watch() -> Optional[dict]:
    try:
        data = json.loads(_watch_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and "battery" in data else None


def _run(*cmd: str) -> str:
    try:
        return subprocess.run(  # nosec B603
            list(cmd), capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=15, check=False
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def mac_battery(text: Optional[str] = None) -> str:
    """From `pmset -g batt`: "84%, charging, 1:02 remaining", or on AC
    with no battery."""

    text = _run("pmset", "-g", "batt") if text is None else text
    found = re.search(r"(\d+)%;\s*([^;]+);\s*([^\n(]*)", text)
    if not found:
        source = re.search(r"'([^']+)'", text)
        return (f"No battery; on {source.group(1)}." if source
                else "Battery unknown.")
    level, state, left = (g.strip() for g in found.groups())
    left = left.replace("present: true", "").strip()
    return f"{level}%, {state}" + (f", {left}" if left else "") + "."


def bluetooth(raw: Optional[str] = None) -> list[dict]:
    """Connected Bluetooth devices, with battery where macOS knows it."""

    if raw is None:
        raw = _run("system_profiler", "SPBluetoothDataType", "-json")
    try:
        info = json.loads(raw)["SPBluetoothDataType"][0]
    except (ValueError, KeyError, IndexError, TypeError):
        return []
    found = []
    for entry in info.get("device_connected") or []:
        for name, props in entry.items():
            levels = {
                key.replace("device_batteryLevel", "").lower() or "main": value
                for key, value in props.items()
                if key.startswith("device_batteryLevel")
            }
            found.append({"name": name,
                          "kind": props.get("device_minorType", ""),
                          "battery": levels})
    return found


def network() -> str:
    wifi = _run("networksetup", "-getairportnetwork", "en0").strip()
    if wifi.startswith("Current Wi-Fi Network:"):
        return "Wi-Fi " + wifi.split(":", 1)[1].strip()
    route = _run("route", "-n", "get", "default")
    iface = re.search(r"interface:\s*(\S+)", route)
    return f"Connected through {iface.group(1)}" if iface else "No network."


def current_wifi(said: Optional[str] = None) -> str:
    """The name of the Wi-Fi this computer is on, to fill in for a device
    being set up; "" when it can't tell (it is typed in then)."""

    if said is None:
        if sys.platform == "darwin":
            said = _run("networksetup", "-getairportnetwork", "en0")
        elif sys.platform.startswith("linux"):
            said = _run("nmcli", "-t", "-f", "active,ssid", "dev", "wifi")
        else:
            said = ""
    for line in said.splitlines():
        line = line.strip()
        if line.startswith("Current Wi-Fi Network:"):
            return line.split(":", 1)[1].strip()
        if line.startswith("yes:"):
            return line[4:].strip()
    return ""


def wifi_password(wifi: str) -> str:
    """The password this computer keeps for the Wi-Fi called WIFI. The
    system asks first where it guards it (on a Mac, the keychain asks
    you to allow it). Never logged or kept: the caller hands it on.
    ValueError, with what happened, when it can't be read."""

    wifi = str(wifi or "").strip()
    if not wifi:
        raise ValueError("Type the Wi-Fi's name.")
    if sys.platform == "darwin":
        command = ["security", "find-generic-password",
                   "-D", "AirPort network password", "-a", wifi, "-w"]
    elif sys.platform.startswith("linux"):
        command = ["nmcli", "-s", "-g", "802-11-wireless-security.psk",
                   "connection", "show", "id", wifi]
    elif sys.platform == "win32":
        command = ["netsh", "wlan", "show", "profile", f"name={wifi}",
                   "key=clear"]
    else:
        raise ValueError("This computer can't give its Wi-Fi password. "
                         "Type it instead.")
    try:
        done = subprocess.run(  # nosec B603 -- fixed command, no shell
            command, capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=120, check=False)
    except (OSError, subprocess.SubprocessError):
        raise ValueError("Couldn't read this computer's Wi-Fi password. "
                         "Type it instead.") from None
    said = done.stdout
    if sys.platform == "win32":
        found = re.search(r"Key Content\s*:\s*(.*)", said)
        said = found.group(1) if found else ""
    password = said.strip("\r\n")
    if done.returncode != 0 or not password:
        raise ValueError(
            f"This computer didn't give the password for {wifi}: it wasn't "
            "allowed, or it isn't saved here. Type it instead.")
    return password


def _ago(seconds: float) -> str:
    seconds = max(0, int(seconds))
    if seconds < 120:
        return "just now"
    if seconds < 7200:
        return f"{seconds // 60} minutes ago"
    return f"{seconds // 3600} hours ago"


def _watch_name(name: str) -> str:
    """"Apple Watch", or its own name, said once: "Apple Watch Apple
    Watch" is what the watch's default name made before."""

    name = " ".join(str(name or "").split())
    return name if "watch" in name.lower() else f"Apple Watch {name}".strip()


def xcode_devices() -> list[dict]:
    """The iPhones, iPads and Apple Watches paired with this Mac's Xcode,
    which Flash can open apps on: none without Xcode."""

    from . import xcode

    if sys.platform != "darwin" or not xcode.available():
        return []
    try:
        return xcode.Xcode().phones()
    except Exception:  # noqa: BLE001  (a look, never a failure)
        return []


def report(now: Optional[float] = None) -> str:
    now = time.time() if now is None else now
    lines = []
    if sys.platform == "darwin":
        lines.append("Mac battery: " + mac_battery())
        lines.append("Network: " + network())
        devices = bluetooth()
        if devices:
            lines.append("Bluetooth, connected:")
            for d in devices:
                charge = ", ".join(f"{k} {v}" for k, v in d["battery"].items())
                kind = f" ({d['kind']})" if d["kind"] else ""
                lines.append(f"- {d['name']}{kind}"
                             + (f": {charge}" if charge else ""))
        else:
            lines.append("Bluetooth: nothing connected.")
    else:
        lines.append("Battery and Bluetooth are read only on a Mac.")
    reachable = xcode_devices()
    if reachable:
        lines.append("Through Xcode (the xcode tool opens apps on these, "
                     "with target their name and action open_app):")
        for d in reachable:
            lines.append(f"- {d['name']} ({d['model'] or d['os']}, "
                         f"{d['os']}): "
                         f"{d['connected'] or 'not connected'}")
    seen = watch()
    if seen:
        lines.append(
            f"{_watch_name(seen.get('name', ''))}: "
            f"{seen['battery']}%"
            f"{', charging' if seen.get('charging') else ''}, "
            f"last heard from {_ago(now - float(seen.get('at', 0)))}."
        )
    else:
        lines.append("Apple Watch: has not reported in.")
    return "\n".join(lines)
