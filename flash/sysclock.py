"""Flash's timers, set in the computer's own clock.

A timer Flash sets ("10 minutes for the pasta") goes to the system's own
timer where the system has a way in, so it counts down and rings the way
every other timer on that computer does, and keeps going with Flash
closed. Flash still keeps it in clock.json, so the page, the phone and
the watch show it as before; it just doesn't ring it a second time on
this computer.

Where each system's goes:

- macOS: the Clock app, through a shortcut named "Flash Timer" (Clock's
  own Start Timer action, given the length in seconds). macOS has no other
  way in. Flash can make the shortcut for you (Shortcuts asks you to add
  it), or you make it in three steps. Clock's timers can't be taken back
  from outside, so one cancelled or paused in Flash is cancelled in Clock
  by you.
- Linux on KDE Plasma: the Clock app's own background service (kclockd),
  over the session bus. Taken back when cancelled or paused in Flash.
- Linux elsewhere (GNOME and the rest have no way into their Clocks):
  a timer of the system's own service manager (a systemd user timer), which
  puts up a notification that stays and plays the alarm sound. Taken back
  when cancelled or paused in Flash.
- Windows: the Clock app has no way in from outside, so Windows itself
  schedules the alarm: a notification set ahead with Windows, as an alarm
  (it rings until dismissed, with Windows' own Snooze and Dismiss). Taken
  back when cancelled or paused in Flash.

Where there's none of these, Flash rings it itself, as it always did.
FLASH_SYSTEM_CLOCK=off (Settings, General, Timers and alarms) keeps every
timer Flash's own.
"""

from __future__ import annotations

import contextlib
import os
import plistlib
import re
import shutil
import subprocess  # nosec B404
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, Optional
from xml.sax.saxutils import escape

from . import paths

SETTING = "FLASH_SYSTEM_CLOCK"
SHORTCUT_SETTING = "FLASH_CLOCK_SHORTCUT"
SHORTCUT = "Flash Timer"
MAC_CLOCK = Path("/System/Applications/Clock.app")
KCLOCK = "org.kde.kclockd"
KCLOCK_TIMERS = "/Timers"
UNIT_PREFIX = "flash-clock-"
WINDOWS_APP = "Flash CLI"       # the name Flash's notifications go under
WINDOWS_GROUP = "flashclock"

# Every command runs through this, so tests stand in for the system.
Runner = Callable[..., subprocess.CompletedProcess]


def _run(args: list[str], **kw: Any) -> subprocess.CompletedProcess:
    kw.setdefault("capture_output", True)
    kw.setdefault("text", True)
    kw.setdefault("timeout", 10)
    kw.setdefault("check", False)
    return subprocess.run(args, **kw)  # nosec B603


run: Runner = _run


def _ok(args: list[str], **kw: Any) -> Optional[str]:
    """ARGS' output, or None if it couldn't run or failed."""

    try:
        done = run(args, **kw)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    if done.returncode != 0:
        return None
    return done.stdout or ""


def wanted() -> bool:
    """Whether timers go to the system's own clock (on unless turned off)."""

    return (os.environ.get(SETTING) or "on").strip().lower() not in (
        "off", "0", "no", "false", "flash")


def shortcut_name() -> str:
    return (os.environ.get(SHORTCUT_SETTING) or SHORTCUT).strip() or SHORTCUT


# ---------------------------------------------------------------- which way
# this computer has

_cache: dict[str, tuple[float, Any]] = {}


def _cached(key: str, ttl: float, make: Callable[[], Any]) -> Any:
    now = time.monotonic()
    hit = _cache.get(key)
    if hit and now - hit[0] < ttl:
        return hit[1]
    value = make()
    _cache[key] = (now, value)
    return value


def forget() -> None:
    _cache.clear()


def _mac_shortcuts() -> list[str]:
    out = _ok(["shortcuts", "list"])
    return [] if out is None else [x.strip() for x in out.splitlines()
                                   if x.strip()]


def mac_shortcuts() -> list[str]:
    """The names of the shortcuts on this Mac, asked for twice a minute at
    most."""

    return _cached("mac-shortcuts", 30, _mac_shortcuts)


def _kclock_intro(path: str = KCLOCK_TIMERS) -> Optional[str]:
    return _ok(["gdbus", "introspect", "--session", "--dest", KCLOCK,
                "--object-path", path], timeout=4)


def _systemd_user() -> bool:
    if not (shutil.which("systemd-run") and shutil.which("systemctl")
            and shutil.which("notify-send")):
        return False
    return _ok(["systemctl", "--user", "show-environment"], timeout=4) \
        is not None


def system() -> str:
    """"mac", "windows", "linux" or "other"."""

    if sys.platform == "darwin":
        return "mac"
    if os.name == "nt":
        return "windows"
    if sys.platform.startswith("linux"):
        return "linux"
    return "other"


def route() -> dict:
    """The way this computer's own clock takes Flash's timers:
    {"id", "name", "ready", "why", "takes_back"}. ready False says why
    not, and what would make it ready."""

    if not wanted():
        return {"id": "flash", "name": "Flash", "ready": False,
                "why": "Off: Flash rings its timers itself.",
                "takes_back": True}
    here = system()
    if here == "mac":
        if not MAC_CLOCK.exists() or not shutil.which("shortcuts"):
            return {"id": "flash", "name": "Flash", "ready": False,
                    "why": "This Mac has no Clock app (it came with macOS "
                           "13). Flash rings its timers itself.",
                    "takes_back": True}
        ready = shortcut_name() in mac_shortcuts()
        return {"id": "mac-clock", "name": "Clock", "ready": ready,
                "why": "" if ready else (
                    f"Clock needs a shortcut named “{shortcut_name()}” to "
                    "take Flash's timers. Until there is one, Flash rings "
                    "them itself."),
                "takes_back": False, "shortcut": shortcut_name()}
    if here == "windows":
        ready = bool(shutil.which("powershell") or shutil.which("pwsh"))
        return {"id": "windows-alarm", "name": "Windows alarms",
                "ready": ready,
                "why": "" if ready else "PowerShell isn't here, so Flash "
                                        "rings its timers itself.",
                "takes_back": True}
    if here == "linux":
        if shutil.which("gdbus"):
            intro = _cached("kclock", 60, _kclock_intro)
            if intro and _method(intro, "addTimer"):
                return {"id": "kde-clock", "name": "Clock", "ready": True,
                        "why": "", "takes_back": True}
        if _cached("systemd", 60, _systemd_user):
            return {"id": "linux-timer", "name": "System timers",
                    "ready": True, "why": "", "takes_back": True}
        return {"id": "flash", "name": "Flash", "ready": False,
                "why": "This computer's clock has no way in, so Flash "
                       "rings its timers itself.", "takes_back": True}
    return {"id": "flash", "name": "Flash", "ready": False,
            "why": "Flash rings its timers itself here.", "takes_back": True}


# ---------------------------------------------------------------- handing one
# over and taking it back

def hand(item_id: str, seconds: float, title: str) -> Optional[dict]:
    """Set a timer of SECONDS called TITLE in the system's own clock. What
    was set, to keep with Flash's timer ({"route", ...}, enough to take it
    back), or None when it stays Flash's own."""

    seconds = int(round(seconds))
    if seconds < 1:
        return None
    way = route()
    if not way["ready"]:
        return None
    safe_id = re.sub(r"[^A-Za-z0-9]", "", item_id)[:16] or "t"
    try:
        if way["id"] == "mac-clock":
            return _mac_hand(seconds)
        if way["id"] == "kde-clock":
            return _kde_hand(seconds, title)
        if way["id"] == "linux-timer":
            return _systemd_hand(safe_id, seconds, title)
        if way["id"] == "windows-alarm":
            return _windows_hand(safe_id, seconds, title)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    return None


def take_back(handed: Optional[dict]) -> bool:
    """Take back one HAND set. False when the system can't be asked (the
    Mac's Clock), so the person stops it there."""

    if not isinstance(handed, dict):
        return True
    way = handed.get("route")
    try:
        if way == "kde-clock":
            return _kde_take_back(str(handed.get("ref") or ""))
        if way == "linux-timer":
            unit = str(handed.get("ref") or "")
            if not unit.startswith(UNIT_PREFIX):
                return False
            _ok(["systemctl", "--user", "stop", unit + ".timer",
                 unit + ".service"])
            return True
        if way == "windows-alarm":
            return _windows_take_back(str(handed.get("ref") or ""))
    except (OSError, subprocess.SubprocessError, ValueError):
        return False
    return way != "mac-clock"


# --- macOS: Clock, through a shortcut

def _mac_hand(seconds: int) -> Optional[dict]:
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False,
                                     encoding="utf-8") as f:
        f.write(str(seconds))
        given = f.name
    try:
        if _ok(["shortcuts", "run", shortcut_name(), "--input-path", given],
               timeout=20) is None:
            return None
    finally:
        with contextlib.suppress(OSError):
            os.unlink(given)
    return {"route": "mac-clock", "name": "Clock", "at": time.time()}


def shortcut_plist() -> dict:
    """The shortcut Clock takes Flash's timers through: Clock's own Start
    Timer, for the shortcut's input in seconds."""

    token = {"Value": {"attachmentsByRange": {"{0, 1}": {
        "Type": "ExtensionInput"}}, "string": "\ufffc"},
        "WFSerializationType": "WFTextTokenString"}
    return {
        "WFWorkflowMinimumClientVersion": 900,
        "WFWorkflowMinimumClientVersionString": "900",
        "WFWorkflowIcon": {"WFWorkflowIconStartColor": 4282601983,
                           "WFWorkflowIconGlyphNumber": 59511},
        "WFWorkflowImportQuestions": [],
        "WFWorkflowTypes": [],
        "WFWorkflowHasShortcutInputVariables": True,
        "WFWorkflowInputContentItemClasses": [
            "WFStringContentItem", "WFNumberContentItem",
            "WFGenericFileContentItem"],
        "WFWorkflowActions": [{
            "WFWorkflowActionIdentifier": "is.workflow.actions.timer.start",
            "WFWorkflowActionParameters": {"WFDuration": {
                "Value": {"Unit": "sec", "Magnitude": token},
                "WFSerializationType": "WFQuantityFieldValue"}},
        }],
    }


SHORTCUT_STEPS = [
    "Open Shortcuts and make a new shortcut.",
    "Add Clock's Start Timer action.",
    "Set its length to Shortcut Input, in seconds.",
    "Name the shortcut “Flash Timer”.",
]


def make_mac_shortcut() -> dict:
    """Make the shortcut, sign it on this Mac, and open it, so Shortcuts
    asks to add it. {"opened": bool, "why": str, "steps": [...]}."""

    if system() != "mac" or not shutil.which("shortcuts"):
        return {"opened": False, "why": "Only a Mac has this.",
                "steps": SHORTCUT_STEPS}
    folder = paths.FLASH_DIR / "clock-shortcut"
    folder.mkdir(parents=True, exist_ok=True)
    raw = folder / "unsigned.shortcut"
    signed = folder / f"{shortcut_name()}.shortcut"
    raw.write_bytes(plistlib.dumps(shortcut_plist(),
                                   fmt=plistlib.FMT_BINARY))
    with contextlib.suppress(OSError):
        signed.unlink()
    if _ok(["shortcuts", "sign", "--mode", "anyone", "--input", str(raw),
            "--output", str(signed)], timeout=60) is None \
            or not signed.exists():
        return {"opened": False,
                "why": "Shortcuts couldn't sign it. You can make it in "
                       "four steps.", "steps": SHORTCUT_STEPS}
    if _ok(["/usr/bin/open", str(signed)]) is None:
        return {"opened": False, "why": "Couldn't open it in Shortcuts.",
                "steps": SHORTCUT_STEPS}
    forget()
    return {"opened": True, "why": "", "steps": SHORTCUT_STEPS}


# --- Linux on KDE Plasma: the Clock app's own service

def _method(intro: str, name: str
            ) -> Optional[tuple[str, list[tuple[str, str]]]]:
    """(interface, [(type, arg name)]) of method NAME in gdbus
    introspect's output, or None."""

    for block in re.finditer(r"interface\s+(\S+)\s*\{(.*?)\n\s*\};", intro,
                             re.S):
        found = re.search(rf"\b{re.escape(name)}\(([^)]*)\)\s*;",
                          block.group(2))
        if found:
            return block.group(1), re.findall(r"in\s+(\S+)\s+(\w+)",
                                              found.group(1))
    return None


def _nodes(intro: Optional[str]) -> set[str]:
    if not intro:
        return set()
    return {n for n in re.findall(r"^\s*node\s+([^\s/{]+)\s*\{", intro, re.M)}


def _gvariant(t: str, name: str, seconds: int, title: str) -> str:
    if t in ("i", "u", "x", "t", "n", "q"):
        return str(seconds)
    if t == "b":
        return "true"
    if t == "d":
        return f"{float(seconds)}"
    if t == "s":
        text = title if "label" in name.lower() or "name" in name.lower() \
            else ""
        return "'" + text.replace("\\", "\\\\").replace("'", "\\'") + "'"
    raise ValueError(f"Can't fill a {t!r}")


def _kde_hand(seconds: int, title: str) -> Optional[dict]:
    before = _kclock_intro()
    found = _method(before or "", "addTimer")
    if not found:
        return None
    iface, args = found
    call = ["gdbus", "call", "--session", "--dest", KCLOCK, "--object-path",
            KCLOCK_TIMERS, "--method", f"{iface}.addTimer"]
    call += [_gvariant(t, n, seconds, title) for t, n in args]
    if _ok(call) is None:
        return None
    new = sorted(_nodes(_kclock_intro()) - _nodes(before))
    return {"route": "kde-clock", "name": "Clock",
            "ref": new[0] if len(new) == 1 else "", "at": time.time()}


def _kde_take_back(node: str) -> bool:
    if not node:
        return False
    intro = _kclock_intro()
    found = _method(intro or "", "removeTimer")
    if not found or node not in _nodes(intro):
        return node not in _nodes(intro)
    iface, args = found
    if len(args) != 1 or args[0][0] != "s":
        return False
    tries = [node]
    if re.fullmatch(r"[0-9a-fA-F]{32}", node):
        dashed = "-".join((node[:8], node[8:12], node[12:16], node[16:20],
                           node[20:]))
        tries += [dashed, "{" + dashed + "}"]
    for ref in tries:
        _ok(["gdbus", "call", "--session", "--dest", KCLOCK,
             "--object-path", KCLOCK_TIMERS, "--method",
             f"{iface}.removeTimer", "'" + ref + "'"])
        if node not in _nodes(_kclock_intro()):
            return True
    return False


# --- Linux elsewhere: a timer of the system's own service manager

_RING = (
    'notify-send -u critical -a Flash -i alarm-symbolic -- '
    '"$FLASH_CLOCK_TITLE" "$FLASH_CLOCK_BODY"; '
    's=/usr/share/sounds/freedesktop/stereo/alarm-clock-elapsed.oga; '
    'if command -v canberra-gtk-play >/dev/null 2>&1; then '
    'canberra-gtk-play -i alarm-clock-elapsed; '
    'elif command -v paplay >/dev/null 2>&1 && [ -f "$s" ]; then '
    'paplay "$s"; fi; true'
)


def _systemd_hand(item_id: str, seconds: int, title: str) -> Optional[dict]:
    unit = f"{UNIT_PREFIX}{item_id}-{int(time.time())}"
    call = ["systemd-run", "--user", "--quiet", "--collect",
            f"--unit={unit}", f"--description=Flash timer: {title}"[:200],
            f"--on-active={seconds}s",
            "--timer-property=AccuracySec=1s",
            f"--setenv=FLASH_CLOCK_TITLE={title}",
            "--setenv=FLASH_CLOCK_BODY=Time's up."]
    for name in ("DISPLAY", "WAYLAND_DISPLAY", "DBUS_SESSION_BUS_ADDRESS",
                 "XDG_RUNTIME_DIR"):
        if os.environ.get(name):
            call.append(f"--setenv={name}={os.environ[name]}")
    call += ["/bin/sh", "-c", _RING]
    if _ok(call) is None:
        return None
    return {"route": "linux-timer", "name": "System timers", "ref": unit,
            "at": time.time()}


# --- Windows: an alarm Windows itself rings

_PS_TYPES = (
    "$ErrorActionPreference = 'Stop'\n"
    "[void][Windows.UI.Notifications.ToastNotificationManager,"
    " Windows.UI.Notifications, ContentType = WindowsRuntime]\n"
    "[void][Windows.Data.Xml.Dom.XmlDocument,"
    " Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime]\n"
    "$n = [Windows.UI.Notifications.ToastNotificationManager]::"
    "CreateToastNotifier($env:FLASH_CLOCK_APP)\n"
)

_PS_ADD = _PS_TYPES + (
    "$xml = New-Object Windows.Data.Xml.Dom.XmlDocument\n"
    "$xml.LoadXml($env:FLASH_CLOCK_XML)\n"
    "$when = [DateTimeOffset]::FromUnixTimeSeconds("
    "[int64]$env:FLASH_CLOCK_AT).ToLocalTime()\n"
    "$toast = New-Object "
    "Windows.UI.Notifications.ScheduledToastNotification $xml, $when\n"
    "$toast.Tag = $env:FLASH_CLOCK_TAG\n"
    "$toast.Group = $env:FLASH_CLOCK_GROUP\n"
    "$n.AddToSchedule($toast)\n"
)

_PS_REMOVE = _PS_TYPES + (
    "foreach ($t in $n.GetScheduledToastNotifications()) {\n"
    "  if ($t.Tag -eq $env:FLASH_CLOCK_TAG -and"
    " $t.Group -eq $env:FLASH_CLOCK_GROUP) {\n"
    "    $n.RemoveFromSchedule($t)\n  }\n}\n"
    "try { [Windows.UI.Notifications.ToastNotificationManager]::History"
    ".Remove($env:FLASH_CLOCK_TAG, $env:FLASH_CLOCK_GROUP,"
    " $env:FLASH_CLOCK_APP) } catch { }\n"
)


def windows_xml(title: str, body: str = "Time's up.") -> str:
    """An alarm notification: it rings on a loop until dismissed, with
    Windows' own Snooze and Dismiss."""

    return (
        '<toast scenario="alarm" launch="flash-clock">'
        '<visual><binding template="ToastGeneric">'
        f"<text>{escape(title)}</text><text>{escape(body)}</text>"
        "</binding></visual>"
        '<audio src="ms-winsoundevent:Notification.Looping.Alarm" '
        'loop="true"/>'
        '<actions><action activationType="system" arguments="snooze" '
        'content=""/><action activationType="system" arguments="dismiss" '
        'content=""/></actions></toast>'
    )


def _powershell(script: str, env: dict) -> bool:
    shell = shutil.which("powershell") or shutil.which("pwsh")
    if not shell:
        return False
    return _ok([shell, "-NoProfile", "-NonInteractive", "-Command", script],
               env={**os.environ, **env}, timeout=20) is not None


def _windows_hand(item_id: str, seconds: int, title: str) -> Optional[dict]:
    tag = item_id[:16]
    env = {"FLASH_CLOCK_XML": windows_xml(title),
           "FLASH_CLOCK_AT": str(int(time.time()) + seconds),
           "FLASH_CLOCK_TAG": tag, "FLASH_CLOCK_GROUP": WINDOWS_GROUP,
           "FLASH_CLOCK_APP": WINDOWS_APP}
    if not _powershell(_PS_ADD, env):
        return None
    return {"route": "windows-alarm", "name": "Windows alarms", "ref": tag,
            "at": time.time()}


def _windows_take_back(tag: str) -> bool:
    if not tag:
        return False
    return _powershell(_PS_REMOVE, {"FLASH_CLOCK_TAG": tag,
                                    "FLASH_CLOCK_GROUP": WINDOWS_GROUP,
                                    "FLASH_CLOCK_APP": WINDOWS_APP})


def status() -> dict:
    """For Settings: whether it's on, where timers go, and why not."""

    forget()
    way = route()
    return {"on": wanted(), **way,
            "steps": SHORTCUT_STEPS if way["id"] == "mac-clock" else [],
            "mac": system() == "mac"}
