"""The home, heard as it changes: Flash says when something happens.

With Home Assistant connected, Flash keeps one connection open to it (its
websocket API) and hears every device change the moment it happens. Most
are nothing to say. Some are:

- safety, always said, quiet hours or not: smoke, gas, carbon monoxide or
  water found, the alarm going off, a lock jammed;
- doors: a door or garage door opened, a lock unlocked, the alarm armed or
  disarmed;
- the devices the user asked Flash to watch ("tell me when the washing
  machine finishes"): any change to those.

An alert goes everywhere the user might be: a notification in the page,
on the desktop and on the watch (the notes it asks for), said aloud on
this computer, and said on the TV when Flash for TV is there. Outside
safety, nothing is said aloud in quiet hours (22 to 7 unless set), and the
same device is not mentioned twice in a minute and a half.

Someone coming home or leaving (a person in Home Assistant changing to or
from home) runs the routines set to run then (routines.py).

Settings: HOME_ALERTS is off, safety or on (the default); HOME_ALERTS_SPEAK
0 keeps them silent; HOME_ALERTS_QUIET is the quiet hours, as "22-7", or
empty for none; HOME_WATCH is the entity ids watched, comma separated.
"""

from __future__ import annotations

import base64
import json
import os
import socket
import ssl
import struct
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Optional
from urllib.parse import urlsplit

from . import smarthome, vault

LEVEL_SETTING = "HOME_ALERTS"
SPEAK_SETTING = "HOME_ALERTS_SPEAK"
QUIET_SETTING = "HOME_ALERTS_QUIET"
WATCH_SETTING = "HOME_WATCH"
LEVELS = ("off", "safety", "on")
QUIET_DEFAULT = "22-7"

# The same device is said once in this long.
AGAIN_SECONDS = 90
# Beyond safety, at most this many alerts in ALERT_WINDOW.
ALERT_MOST, ALERT_WINDOW = 8, 10 * 60
# Waits between tries to connect, longest last.
RETRY_SECONDS = (5, 15, 60, 300)
CHECK_SECONDS = 30

SAFETY_SENSORS = {
    "smoke": "Smoke detected by {name}.",
    "gas": "Gas detected by {name}.",
    "carbon_monoxide": "Carbon monoxide detected by {name}.",
    "moisture": "Water detected by {name}.",
    "safety": "{name} reports a problem.",
}
DOOR_SENSORS = ("door", "garage_door")
DOOR_COVERS = ("garage", "door", "gate")
AWAY = ("not_home", "away")
NOT_KNOWN = ("unavailable", "unknown", "", None)


@dataclass
class Alert:
    text: str
    # safety, door, watched; or arrive and leave, which are not said but
    # run routines
    kind: str
    entity: str

    @property
    def urgent(self) -> bool:
        return self.kind == "safety"


# --- What is worth saying -------------------------------------------------


def level() -> str:
    said = (os.environ.get(LEVEL_SETTING) or "on").strip().lower()
    return said if said in LEVELS else "on"


def watched() -> list[str]:
    return [w.strip() for w in (os.environ.get(WATCH_SETTING) or "").split(",")
            if w.strip()]


def _name(entity: dict) -> str:
    return smarthome._name(entity)


def alert_for(old: Optional[dict], new: Optional[dict],
              watching: Optional[list[str]] = None) -> Optional[Alert]:
    """What one change is worth saying, or None."""

    if not old or not new:
        return None
    was, now = old.get("state"), new.get("state")
    if was == now or was in NOT_KNOWN or now in NOT_KNOWN:
        return None
    entity_id = str(new.get("entity_id") or "")
    domain = entity_id.split(".")[0]
    kind = str((new.get("attributes") or {}).get("device_class") or "")
    name = _name(new)

    if domain == "binary_sensor" and kind in SAFETY_SENSORS and now == "on":
        return Alert(SAFETY_SENSORS[kind].format(name=name), "safety",
                     entity_id)
    if domain == "alarm_control_panel":
        if now == "triggered":
            return Alert(f"{name} is going off.", "safety", entity_id)
        if now == "disarmed":
            return Alert(f"{name} was disarmed.", "door", entity_id)
        if now.startswith("armed_") and not was.startswith("armed_"):
            return Alert(f"{name} is armed.", "door", entity_id)
    if domain == "lock":
        if now == "jammed":
            return Alert(f"{name} is jammed.", "safety", entity_id)
        if now in ("unlocked", "open") and was == "locked":
            return Alert(f"{name} was unlocked.", "door", entity_id)
    if domain == "binary_sensor" and kind in DOOR_SENSORS and now == "on":
        return Alert(f"{name} opened.", "door", entity_id)
    if (domain == "cover" and kind in DOOR_COVERS and was == "closed"
            and now in ("open", "opening")):
        return Alert(f"{name} is opening.", "door", entity_id)
    if domain == "person":
        if now == "home" and was in AWAY:
            return Alert(f"{name} is home.", "arrive", entity_id)
        if was == "home" and now in AWAY:
            return Alert(f"{name} left.", "leave", entity_id)
    if entity_id in (watching if watching is not None else watched()):
        unit = (new.get("attributes") or {}).get("unit_of_measurement")
        return Alert(f"{name} is now {now}{' ' + unit if unit else ''}.",
                     "watched", entity_id)
    return None


def quiet_now(spec: Optional[str] = None,
              hour: Optional[int] = None) -> bool:
    """Whether HOUR (now's, by default) is in the quiet hours, "22-7"."""

    spec = (os.environ.get(QUIET_SETTING, QUIET_DEFAULT)
            if spec is None else spec).strip()
    if not spec:
        return False
    try:
        start, end = (int(x) % 24 for x in spec.split("-", 1))
    except ValueError:
        return False
    hour = time.localtime().tm_hour if hour is None else hour
    if start == end:
        return False
    if start < end:
        return start <= hour < end
    return hour >= start or hour < end


class Gate:
    """Which alerts get through: by level, once a minute and a half per
    device, and a few at a time outside safety."""

    def __init__(self) -> None:
        self._last: dict[str, float] = {}
        self._times: list[float] = []

    def passes(self, alert: Alert, now: Optional[float] = None) -> bool:
        now = time.time() if now is None else now
        wanted = level()
        if wanted == "off" or alert.kind in ("arrive", "leave"):
            return False
        if wanted == "safety" and not alert.urgent:
            return False
        if now - self._last.get(alert.entity, -1e9) < AGAIN_SECONDS:
            return False
        if not alert.urgent:
            self._times = [t for t in self._times if now - t < ALERT_WINDOW]
            if len(self._times) >= ALERT_MOST:
                return False
            self._times.append(now)
        self._last[alert.entity] = now
        return True


# --- Hearing Home Assistant -----------------------------------------------


class SocketClosed(ConnectionError):
    pass


class Socket:
    """Just enough of a websocket client for Home Assistant's API: text
    messages each way, pings answered. Nothing to install."""

    def __init__(self, url: str, timeout: float = 15) -> None:
        parts = urlsplit(url)
        secure = parts.scheme == "https"
        host = parts.hostname or "localhost"
        port = parts.port or (443 if secure else 80)
        raw = socket.create_connection((host, port), timeout=timeout)
        if secure:
            raw = ssl.create_default_context().wrap_socket(
                raw, server_hostname=host)
        self.sock = raw
        key = base64.b64encode(os.urandom(16)).decode()
        path = (parts.path.rstrip("/") or "") + "/api/websocket"
        self.sock.sendall((
            f"GET {path} HTTP/1.1\r\nHost: {host}:{port}\r\n"
            "Upgrade: websocket\r\nConnection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
        ).encode())
        head = b""
        while b"\r\n\r\n" not in head:
            got = self.sock.recv(1024)
            if not got:
                raise SocketClosed("Home Assistant closed the connection")
            head += got
            if len(head) > 16384:
                raise SocketClosed("Home Assistant's answer made no sense")
        head, self._buf = head.split(b"\r\n\r\n", 1)
        status = head.split(b"\r\n", 1)[0]
        if b" 101" not in status:
            raise SocketClosed(
                f"Home Assistant would not open its live feed: "
                f"{status.decode('latin-1')}")

    def _exactly(self, n: int) -> bytes:
        while len(self._buf) < n:
            got = self.sock.recv(65536)
            if not got:
                raise SocketClosed("Home Assistant closed the connection")
            self._buf += got
        out, self._buf = self._buf[:n], self._buf[n:]
        return out

    def _frame(self, opcode: int, payload: bytes) -> None:
        head = bytes([0x80 | opcode])
        n = len(payload)
        if n < 126:
            head += bytes([0x80 | n])
        elif n < 65536:
            head += bytes([0x80 | 126]) + struct.pack("!H", n)
        else:
            head += bytes([0x80 | 127]) + struct.pack("!Q", n)
        mask = os.urandom(4)
        body = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.sock.sendall(head + mask + body)

    def send(self, message: dict) -> None:
        self._frame(0x1, json.dumps(message).encode())

    def receive(self) -> dict:
        parts = b""
        while True:
            first, second = self._exactly(2)
            opcode, n = first & 0x0F, second & 0x7F
            if n == 126:
                n = struct.unpack("!H", self._exactly(2))[0]
            elif n == 127:
                n = struct.unpack("!Q", self._exactly(8))[0]
            mask = self._exactly(4) if second & 0x80 else b""
            payload = self._exactly(n)
            if mask:
                payload = bytes(b ^ mask[i % 4]
                                for i, b in enumerate(payload))
            if opcode == 0x8:
                raise SocketClosed("Home Assistant closed the connection")
            if opcode == 0x9:
                self._frame(0xA, payload)
                continue
            if opcode == 0xA:
                continue
            parts += payload
            if first & 0x80:
                return json.loads(parts.decode("utf-8"))

    def settimeout(self, seconds: Optional[float]) -> None:
        self.sock.settimeout(seconds)

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass


def changes(url: str, token: str, stop: threading.Event,
            on_change: Callable[[Optional[dict], Optional[dict]], None],
            opener: Callable[[str], Any] = Socket,
            on_open: Optional[Callable[[], None]] = None) -> None:
    """Hears every device change from Home Assistant at URL until STOP is
    set or the connection drops (which raises). ON_OPEN is told once it
    is listening."""

    ws = opener(url)
    try:
        if ws.receive().get("type") != "auth_required":
            raise SocketClosed("Home Assistant did not ask who it is")
        ws.send({"type": "auth", "access_token": token})
        if ws.receive().get("type") != "auth_ok":
            raise PermissionError(
                "Home Assistant did not take the token for its live feed")
        ws.send({"id": 1, "type": "subscribe_events",
                 "event_type": "state_changed"})
        ws.settimeout(CHECK_SECONDS)
        if on_open is not None:
            on_open()
        while not stop.is_set():
            try:
                message = ws.receive()
            except TimeoutError:
                continue
            if message.get("type") != "event":
                continue
            data = (message.get("event") or {}).get("data") or {}
            on_change(data.get("old_state"), data.get("new_state"))
    finally:
        ws.close()


# --- Saying it ------------------------------------------------------------


# Each device's state changes the live feed brought, newest last, for what
# starts a spark or ends a wait on one (triggers, "home:"): (when, entity
# id, old state, new state, name).
_recent: deque = deque(maxlen=400)
_recent_lock = threading.Lock()
# When the feed last said it was listening, in this process.
_live = {"since": 0.0, "on": False}


def remember(old: Optional[dict], new: Optional[dict]) -> None:
    """Keeps a change of state (not of attributes alone) for changes_since."""

    if not new:
        return
    was = (old or {}).get("state")
    now = new.get("state")
    if was == now:
        return
    name = str((new.get("attributes") or {}).get("friendly_name")
               or new.get("entity_id") or "")
    with _recent_lock:
        _recent.append((time.time(), str(new.get("entity_id") or ""),
                        was, now, name))


def changes_since(entity_id: str, since: float) -> list[tuple]:
    """ENTITY_ID's changes of state the feed brought after SINCE, oldest
    first, as remember keeps them."""

    with _recent_lock:
        return [c for c in _recent if c[1] == entity_id and c[0] > since]


def live() -> bool:
    """Whether the feed is open in this process, so changes_since misses
    nothing."""

    return _live["on"]


class Watcher:
    """Keeps the live feed open while the server runs, and says what is
    worth saying through SAY (text, urgent)."""

    def __init__(self, say: Callable[[str, bool], None],
                 arrived: Optional[Callable[[str], None]] = None) -> None:
        self.say = say
        self.arrived = arrived
        self.gate = Gate()
        self.stop_event = threading.Event()
        self.thread: Optional[threading.Thread] = None
        self.state = "off"
        self.error = ""

    def wanted(self) -> bool:
        return smarthome.connected() and level() != "off"

    def changed(self, old: Optional[dict], new: Optional[dict]) -> None:
        remember(old, new)
        alert = alert_for(old, new)
        if alert is None:
            return
        if alert.kind in ("arrive", "leave"):
            if self.arrived is not None:
                self.arrived(alert.kind)
            return
        if self.gate.passes(alert):
            self.say(alert.text, alert.urgent)

    def start(self) -> None:
        if self.thread is not None:
            return
        self.thread = threading.Thread(target=self._run, name="home-watch",
                                       daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self.stop_event.set()

    def _run(self) -> None:
        tries = 0
        while not self.stop_event.is_set():
            if not self.wanted():
                self.state = "off"
                self.stop_event.wait(CHECK_SECONDS)
                continue
            try:
                self.state = "listening"
                self.error = ""
                started = time.time()
                changes(smarthome.address(), vault.get(smarthome.TOKEN) or "",
                        _Either(self.stop_event, self.wanted), self.changed,
                        on_open=lambda: _live.update(on=True))
                _live["on"] = False
            except Exception as exc:  # noqa: BLE001 (tried again)
                _live["on"] = False
                self.state, self.error = "retrying", str(exc)[:200]
                if time.time() - started > 600:
                    tries = 0
                wait = RETRY_SECONDS[min(tries, len(RETRY_SECONDS) - 1)]
                tries += 1
                self.stop_event.wait(wait)

    def snapshot(self) -> dict:
        return {"state": self.state, "error": self.error, "level": level(),
                "speak": speaking(), "quiet": os.environ.get(
                    QUIET_SETTING, QUIET_DEFAULT),
                "watching": watched()}


class _Either:
    """Set when STOP is, or once WANTED stops being true."""

    def __init__(self, stop: threading.Event,
                 wanted: Callable[[], bool]) -> None:
        self._stop, self._wanted = stop, wanted

    def is_set(self) -> bool:
        return self._stop.is_set() or not self._wanted()


def speaking() -> bool:
    return (os.environ.get(SPEAK_SETTING) or "1").strip() not in (
        "0", "off", "false", "no")


def watch(entity_id: str) -> list[str]:
    """Adds ENTITY_ID to the devices watched; the list after."""

    from .ai import set_config_var

    now = watched()
    if entity_id not in now:
        now.append(entity_id)
        set_config_var(WATCH_SETTING, ",".join(now))
    return now


def unwatch(entity_id: str) -> list[str]:
    from .ai import set_config_var

    now = [w for w in watched() if w != entity_id]
    set_config_var(WATCH_SETTING, ",".join(now))
    return now
