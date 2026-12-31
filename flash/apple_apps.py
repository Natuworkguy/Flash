"""Settings, General, Siri and Apple's apps, on a Mac: which of Apple's own
apps Flash uses in place of its own, and whether Siri can ask Flash here.

One place for the user's things, whoever is asked: a reminder Flash sets is
in Reminders, an event in Calendar, a timer in Clock, and a shortcut they
built for Siri is there for Flash. Each part lives in its own module; this
only reads and switches them.
"""

from __future__ import annotations

from typing import Any

from . import (
    calendars,
    computer,
    launcher,
    mac_shortcuts,
    reminders,
    sysclock,
    timers,
)


class AppleError(Exception):
    """What can't be switched, in words."""


def status() -> dict[str, Any]:
    if computer.system() != "mac":
        return {"mac": False}
    clock = sysclock.status()
    return {
        "mac": True,
        "siri": launcher.siri_status(),
        "reminders": reminders.available() and timers.in_apple(),
        "calendar": calendars.apple_connected(),
        "clock": {"on": bool(clock.get("on")), "ready": bool(
            clock.get("ready")), "id": clock.get("id", "")},
        "shortcuts": mac_shortcuts.status(),
    }


def change(what: str = "", value: str = "") -> dict[str, Any]:
    """Switch WHAT to VALUE ("on" or "off"; a shortcut's name to forget),
    or with neither just say how things stand."""

    from . import ai

    if what and computer.system() != "mac":
        raise AppleError("Only on a Mac.")
    if what == "reminders":
        ai.set_config_var(timers.APPLE, "off" if value == "off" else "on")
    elif what == "shortcuts":
        ai.set_config_var(mac_shortcuts.SETTING,
                          "off" if value == "off" else "on")
    elif what == "forget-shortcut":
        mac_shortcuts.allow(value, False)
    elif what == "calendar":
        try:
            calendars.apple_connect(value != "off")
        except calendars.CalendarError as exc:
            raise AppleError(str(exc)) from None
    elif what == "build-siri":
        # Again, though nothing changed: Xcode may have been set up since.
        try:
            launcher.install()
        except (launcher.ShortcutError, OSError) as exc:
            raise AppleError(str(exc)) from None
    elif what:
        raise AppleError(f"{what!r} is not one of Apple's apps Flash uses.")
    return status()
