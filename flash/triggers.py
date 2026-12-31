"""Sparks started by what happens: a new email, a new iMessage, a change
in a connected MCP server (a new note in a notes app, say), a device at
home changing (the mailbox opening, say), the case of the user's headphones
opening or closing.

A spark that checks for these on a schedule spends a shift, and its
tokens, on every look, mostly to find nothing. With this on, the keeper
looks instead, without the model: the mail server is asked what uid the
next email gets, Messages' own database for its newest message, and an
MCP server's read-only tool is called and its answer compared. Only
when something has come in does a shift start, told what it was, to
handle it as the spark's goal says.

Off until turned on (SPARK_EVENTS), and then only for the sparks given
events to start on. The first look at each only learns where things
stand: what was already there starts nothing.
"""

import hashlib
import os
import time
from typing import Optional

SETTING = "SPARK_EVENTS"
EMAIL = "email"
IMESSAGE = "imessage"
MCP = "mcp:"
# A call coming in: from anyone, or call:<name> from one person.
CALL = "call"
# A device at home changing: home:<device>, or home:<device>=<state> for
# one state only (home:mailbox=open). Spaces in a name are written _.
HOME = "home:"
# The case of the user's headphones: case:open, case:away (closed with both
# earbuds in it) or case:snap (shut and opened again at once), as Flash's own
# app on this Mac sees it (headphone_case.py).
CASE = "case:"
# How often each is looked at, in seconds: the mail server is asked over
# the network, the others are on this computer. A call rings only for
# half a minute or so. Home changes come from the live feed (homewatch),
# so a look costs nothing; without it, Home Assistant is asked.
EVERY = {EMAIL: 60.0, IMESSAGE: 15.0, MCP: 30.0, CALL: 5.0, HOME: 5.0,
         CASE: 1.0}
# What a state asked for also takes: a door "open" is a sensor "on".
STATE_WORDS = {
    "open": ("on", "open", "opening", "unlocked"),
    "opened": ("on", "open", "opening", "unlocked"),
    "closed": ("off", "closed", "closing", "locked"),
    "close": ("off", "closed", "closing", "locked"),
    "shut": ("off", "closed", "closing", "locked"),
    "on": ("on", "open"),
    "off": ("off", "closed"),
    "away": ("not_home", "away"),
    "not_home": ("not_home", "away"),
}
# How much of what changed a shift is told.
TOLD_CHARS = 3000
MOST_EMAILS = 10


def enabled() -> bool:
    from .notify import _saved

    return _saved(SETTING).lower() in ("1", "on", "true", "yes")


def kinds() -> list[dict]:
    """What a spark can start on here, for the form: email, iMessages and
    incoming calls on a Mac, and each MCP server set up."""

    from . import computer, connectors, headphone_case

    found = [{"event": EMAIL, "title": "A new email"}]
    if computer.system() == "mac":
        found.append({"event": IMESSAGE, "title": "A new iMessage"})
        found.append({"event": CALL, "title": "An incoming call"})
    if headphone_case.last():
        found += [
            {"event": CASE + "open", "title": "Your headphones' case opening"},
            {"event": CASE + "away", "title": "Putting your headphones away"},
            {"event": CASE + "snap",
             "title": "Snapping their case shut and open"},
        ]
    for name in connectors.read_config():
        found.append({"event": MCP + name, "title": f"A change in {name}"})
    from . import smarthome

    if smarthome.connected():
        found.append({"event": HOME, "title": "A device at home changing"})
    return found


def parse(events) -> list[str]:
    """EVENTS as a spark keeps them: email, imessage, call (call:<name>
    for one person's), mcp:<server> (mcp:<server>/<tool> to say which
    tool to watch), home:<device> (home:<device>=<state>), or case:open,
    case:away or case:snap, each once.
    Raises ValueError for one it does not know."""

    from . import headphone_case

    if isinstance(events, str):
        events = events.replace(",", " ").split()
    found: list[str] = []
    for event in events or []:
        event = str(event).strip().lower()
        if not event:
            continue
        if event in ("mail", "emails"):
            event = EMAIL
        if event in ("imessages", "messages", "texts"):
            event = IMESSAGE
        if event in ("calls", "phone", "facetime"):
            event = CALL
        if event not in (EMAIL, IMESSAGE, CALL) and not (
            event.startswith(MCP) and len(event) > len(MCP)
        ) and not (
            event.startswith(CALL + ":") and len(event) > len(CALL) + 1
        ) and not (
            event.startswith(HOME) and event[len(HOME):].split("=")[0]
        ) and not (
            event.startswith(CASE)
            and event[len(CASE):] in headphone_case.EVENTS
        ):
            raise ValueError(
                f"{event!r} is not something to start on. One of: email, "
                "imessage, call (or call:<name>), mcp:<server>, "
                "home:<device> (home:<device>=<state>), case:open, "
                "case:away or case:snap."
            )
        if event not in found:
            found.append(event)
    return found


def words(event: str) -> str:
    """EVENT as the user would say it."""

    if event == EMAIL:
        return "a new email"
    if event == IMESSAGE:
        return "a new iMessage"
    if event == CALL:
        return "a call from anyone"
    if event.startswith(CALL + ":"):
        return f"a call from {event[len(CALL) + 1:]}"
    if event.startswith(CASE):
        from . import headphone_case

        return headphone_case.EVENTS.get(event[len(CASE):], event)
    if event.startswith(HOME):
        device, _, state = event[len(HOME):].partition("=")
        called = "the " + device.split(".")[-1].replace("_", " ")
        if not state:
            return f"{called} changing"
        moving = {"open": "opening", "opened": "opening",
                  "closed": "closing", "close": "closing", "shut": "closing"}
        return f"{called} {moving.get(state, f'turning {state}')}"
    return f"a change in {event[len(MCP):].split('/')[0]}"


class Watcher:
    """Where each event stood at the last look, and what came in since.
    One lives in the keeper; the first look at each only learns."""

    def __init__(self) -> None:
        self.seen: dict[str, object] = {}
        self.looked: dict[str, float] = {}

    def look(self, events: set[str],
             now: Optional[float] = None) -> dict[str, str]:
        """What came in for each of EVENTS that is due a look, described
        for a shift: only the ones where something did."""

        now = time.time() if now is None else now
        for gone in set(self.seen) - events:
            self.seen.pop(gone, None)
            self.looked.pop(gone, None)
        news: dict[str, str] = {}
        for event in sorted(events):
            kind = event if event in EVERY else (
                CALL if event.startswith(CALL + ":") else
                HOME if event.startswith(HOME) else
                CASE if event.startswith(CASE) else MCP)
            if event in self.looked and \
                    now - self.looked[event] < EVERY[kind]:
                continue
            self.looked[event] = now
            try:
                said = self._look(event)
            except Exception:  # noqa: BLE001  (a source that fails waits)
                said = ""
            if said:
                news[event] = said[:TOLD_CHARS]
                if kind == MCP:
                    from . import briefing

                    briefing.note(event, news[event])
        return news

    def _look(self, event: str) -> str:
        if event == EMAIL:
            return self._email()
        if event == IMESSAGE:
            return self._imessage()
        if event == CALL or event.startswith(CALL + ":"):
            return self._call(event)
        if event.startswith(HOME):
            return self._home(event)
        if event.startswith(CASE):
            return self._case(event)
        return self._mcp(event)

    def _case(self, event: str) -> str:
        """What the headphones' case did since the last look, if it is what
        EVENT names. The first look only learns."""

        from . import headphone_case

        since, now = self.seen.get(event), time.time()
        self.seen[event] = now
        if not isinstance(since, float):
            return ""
        did = [m for m in headphone_case.moves(since)
               if CASE + m["did"] == event]
        if not did:
            return ""
        at = time.strftime("%H:%M", time.localtime(did[-1]["at"]))
        return (f"This happened at {at}: {words(event)}. "
                + headphone_case.where())

    def _home(self, event: str) -> str:
        """The device EVENT names, changed since the last look (to the
        state it names, if it names one). The first look only learns."""

        from . import homewatch, smarthome

        if not smarthome.connected():
            return ""
        device, _, wanted = event[len(HOME):].partition("=")
        before = self.seen.get(event)
        now = time.time()
        if not isinstance(before, tuple):
            found = _home_device(device)
            if found is not None:
                self.seen[event] = (found["entity_id"], now,
                                    found.get("state"))
            return ""
        entity_id, since, last = before
        if homewatch.live():
            moves = homewatch.changes_since(entity_id, since)
        else:
            found = _home_device(entity_id)
            state = found.get("state") if found else last
            moves = [(now, entity_id, last, state,
                      smarthome._name(found))] \
                if found and state != last else []
        self.seen[event] = (entity_id, now, moves[-1][3] if moves else last)
        fits = [m for m in moves if _state_fits(m[3], wanted)]
        if not fits:
            return ""
        return "At home:\n" + "\n".join(
            f"- {m[4]} went from {m[2] or 'unknown'} to {m[3]} at "
            f"{time.strftime('%H:%M', time.localtime(m[0]))}"
            for m in fits)

    def _email(self) -> str:
        from . import mail

        if not mail.configured():
            return ""
        now = mail.next_uids()
        before = self.seen.get(EMAIL)
        if not isinstance(before, dict):
            self.seen[EMAIL] = now
            return ""
        # An account that could not be asked keeps where it stood.
        self.seen[EMAIL] = {**before, **now}
        lines = []
        for address, next_uid in now.items():
            was = before.get(address)
            if was is None or next_uid <= was:
                continue
            try:
                found = mail.inbox(limit=MOST_EMAILS, account=address)
            except mail.MailError:
                continue
            for message in reversed(found):
                if _new_since(message, was):
                    lines.append(
                        f"- From {message['from']}: {message['subject']} "
                        f"(uid {message['uid']} in {address}): "
                        f"{message['snippet']}"
                    )
        return ("New email:\n" + "\n".join(lines)) if lines else ""

    def _imessage(self) -> str:
        from . import computer

        if not computer.allowed("imessage_read"):
            return ""
        newest = computer.newest_imessage()
        before = self.seen.get(IMESSAGE)
        self.seen[IMESSAGE] = newest
        if not isinstance(before, int) or newest <= before:
            return ""
        lines = computer.imessages_after(before)
        return ("New iMessages:\n" + "\n".join(f"- {line}" for line in lines)
                if lines else "")

    def _call(self, event: str) -> str:
        """A call that started ringing since the last look, from the one
        EVENT names if it names one. One ringing call is told once."""

        from . import calls

        alert = " ".join(calls.ringing().split())
        before = self.seen.get(event)
        self.seen[event] = alert
        if not alert or alert == before:
            return ""
        who = event[len(CALL) + 1:] if event.startswith(CALL + ":") else ""
        if who and who not in alert.lower():
            return ""
        return (f"A call is ringing: {alert}. Answer it with the phone_call "
                "tool's answer, if that is what to do.")

    def _mcp(self, event: str) -> str:
        from . import connectors

        name, _, wanted = event[len(MCP):].partition("/")
        connectors.start()
        server = next(
            (s for s in connectors.servers() if s.name.lower() == name
             and s.state == connectors.READY), None,
        )
        if server is None:
            return ""
        tool = _watched_tool(server.tools, wanted)
        if tool is None:
            return ""
        text, _ = connectors.call(server, tool, {})
        if text.startswith("Error:"):
            return ""
        lines = [line for line in text.splitlines() if line.strip()]
        stamp = hashlib.sha256(text.encode()).hexdigest()
        before = self.seen.get(event)
        self.seen[event] = (stamp, set(lines))
        if not isinstance(before, tuple) or before[0] == stamp:
            return ""
        new = [line for line in lines if line not in before[1]]
        if not new:
            return ""
        return (f"New in {server.name} (from its {tool['name']} tool):\n"
                + "\n".join(new))


def _home_device(device: str) -> Optional[dict]:
    """The device a home: event names: its entity id, else its name with
    _ for spaces. None when Home Assistant has none, or can't be asked."""

    from . import smarthome

    try:
        found = smarthome.find(device) or smarthome.find(
            device.replace("_", " "))
    except smarthome.HomeError:
        return None
    return found[0] if found else None


def _state_fits(state, wanted: str) -> bool:
    """Whether a device's new STATE is the one WANTED (any, if none)."""

    if not wanted:
        return True
    state = str(state or "").lower()
    return state in STATE_WORDS.get(wanted, (wanted,))


def _new_since(message: dict, was: int) -> bool:
    """Whether MESSAGE came in since WAS, what mail.next_uids() said
    then: an IMAP uid at least as big, or for a mail provider's account,
    whose uids are not numbers, a later time."""

    uid = str(message.get("uid") or "")
    if uid.isdigit():
        return int(uid) >= was
    try:
        return float(message.get("at") or 0) > was
    except (TypeError, ValueError):
        return False


def _watched_tool(tools: list[dict], wanted: str) -> Optional[dict]:
    """The tool to watch a server by: the one WANTED names, or else its
    first that only reads and needs nothing given to it."""

    from . import connectors

    for tool in tools:
        if wanted and str(tool.get("name", "")).lower() == wanted:
            return tool
    if wanted:
        return None
    for tool in tools:
        schema = tool.get("inputSchema") or {}
        if connectors.read_only(tool) and not schema.get("required"):
            return tool
    return None


def set_enabled(on: bool) -> None:
    from .envfile import set_env_var
    from .paths import ENV_PATH

    os.environ[SETTING] = "1" if on else "0"
    set_env_var(ENV_PATH, SETTING, os.environ[SETTING])
