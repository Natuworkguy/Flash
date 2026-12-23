"""Tests for home alerts and routines, against a Home Assistant of our own."""

import base64
import hashlib
import json
import socket
import struct
import threading

import pytest

from flash import homewatch, routines, smarthome, tools, web
from tests.test_smarthome import home  # noqa: F401 (the fixture)


def state(entity_id, now, kind="", name=""):
    attributes = {"friendly_name": name or entity_id}
    if kind:
        attributes["device_class"] = kind
    return {"entity_id": entity_id, "state": now, "attributes": attributes}


class TestWhatIsSaid:
    def test_safety_doors_and_people(self):
        said = homewatch.alert_for(
            state("binary_sensor.k", "off", "smoke", "Kitchen alarm"),
            state("binary_sensor.k", "on", "smoke", "Kitchen alarm"))
        assert said.text == "Smoke detected by Kitchen alarm."
        assert said.urgent
        door = homewatch.alert_for(
            state("binary_sensor.f", "off", "door", "Front door"),
            state("binary_sensor.f", "on", "door", "Front door"))
        assert (door.text, door.kind) == ("Front door opened.", "door")
        assert homewatch.alert_for(
            state("lock.f", "locked", name="Front door"),
            state("lock.f", "unlocked", name="Front door"),
        ).text == "Front door was unlocked."
        assert homewatch.alert_for(
            state("alarm_control_panel.h", "armed_away", name="The alarm"),
            state("alarm_control_panel.h", "triggered", name="The alarm"),
        ).urgent
        assert homewatch.alert_for(
            state("cover.g", "closed", "garage", "Garage"),
            state("cover.g", "opening", "garage", "Garage"),
        ).text == "Garage is opening."
        assert homewatch.alert_for(
            state("person.n", "not_home"), state("person.n", "home"),
        ).kind == "arrive"
        assert homewatch.alert_for(
            state("person.n", "home"), state("person.n", "not_home"),
        ).kind == "leave"

    def test_nothing_for_the_rest(self):
        assert homewatch.alert_for(state("light.k", "off"),
                                   state("light.k", "on"), []) is None
        # Closing, coming back online, or a door already open: nothing.
        assert homewatch.alert_for(
            state("binary_sensor.f", "on", "door"),
            state("binary_sensor.f", "off", "door"), []) is None
        assert homewatch.alert_for(
            state("lock.f", "unavailable"), state("lock.f", "unlocked"),
            []) is None
        assert homewatch.alert_for(None, state("lock.f", "unlocked")) is None

    def test_a_watched_device_says_any_change(self):
        said = homewatch.alert_for(
            {**state("sensor.washer", "running", name="Washer"),
             "attributes": {"friendly_name": "Washer"}},
            state("sensor.washer", "idle", name="Washer"), ["sensor.washer"])
        assert said.text == "Washer is now idle."

    def test_quiet_hours(self):
        assert homewatch.quiet_now("22-7", 23)
        assert homewatch.quiet_now("22-7", 3)
        assert not homewatch.quiet_now("22-7", 12)
        assert homewatch.quiet_now("13-15", 14)
        assert not homewatch.quiet_now("", 3)
        assert not homewatch.quiet_now("nonsense", 3)

    def test_the_gate(self, monkeypatch):
        gate = homewatch.Gate()
        door = homewatch.Alert("Front door opened.", "door", "binary_sensor.f")
        smoke = homewatch.Alert("Smoke.", "safety", "binary_sensor.k")
        assert gate.passes(door, 0)
        assert not gate.passes(door, 10)  # the same door, too soon
        assert gate.passes(door, 100)
        monkeypatch.setenv(homewatch.LEVEL_SETTING, "safety")
        other = homewatch.Alert("Back door opened.", "door", "binary_sensor.b")
        assert not gate.passes(other, 200)
        assert gate.passes(smoke, 200)
        monkeypatch.setenv(homewatch.LEVEL_SETTING, "off")
        assert not gate.passes(smoke, 900)

    def test_a_few_at_a_time_but_safety_always(self):
        gate = homewatch.Gate()
        passed = [gate.passes(homewatch.Alert("x", "door", f"e{i}"), i)
                  for i in range(homewatch.ALERT_MOST + 3)]
        assert passed.count(True) == homewatch.ALERT_MOST
        assert gate.passes(homewatch.Alert("x", "safety", "smoke"), 20)


class FakeSocket:
    def __init__(self, messages):
        self.messages = list(messages)
        self.sent = []

    def receive(self):
        if not self.messages:
            raise homewatch.SocketClosed("done")
        return self.messages.pop(0)

    def send(self, message):
        self.sent.append(message)

    def settimeout(self, seconds):
        pass

    def close(self):
        pass


class TestTheFeed:
    def test_it_signs_in_subscribes_and_hands_on_changes(self):
        old = state("lock.f", "locked")
        new = state("lock.f", "unlocked")
        fake = FakeSocket([
            {"type": "auth_required"}, {"type": "auth_ok"},
            {"id": 1, "type": "result", "success": True},
            {"id": 1, "type": "event", "event": {"data": {
                "old_state": old, "new_state": new}}},
        ])
        seen = []
        with pytest.raises(homewatch.SocketClosed):
            homewatch.changes("http://ha", "tok", threading.Event(),
                              lambda a, b: seen.append((a, b)),
                              opener=lambda url: fake)
        assert fake.sent == [
            {"type": "auth", "access_token": "tok"},
            {"id": 1, "type": "subscribe_events",
             "event_type": "state_changed"},
        ]
        assert seen == [(old, new)]

    def test_a_bad_token(self):
        fake = FakeSocket([{"type": "auth_required"},
                           {"type": "auth_invalid"}])
        with pytest.raises(PermissionError):
            homewatch.changes("http://ha", "tok", threading.Event(),
                              lambda a, b: None, opener=lambda url: fake)

    def test_the_websocket_client_speaks_to_a_real_server(self):
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        port = listener.getsockname()[1]
        got = []

        def frame(payload: bytes, opcode=0x1) -> bytes:
            n = len(payload)
            head = bytes([0x80 | opcode])
            head += (bytes([n]) if n < 126 else
                     bytes([126]) + struct.pack("!H", n))
            return head + payload

        def serve():
            conn, _ = listener.accept()
            request = b""
            while b"\r\n\r\n" not in request:
                request += conn.recv(1024)
            key = [line.split(b": ", 1)[1] for line in request.split(b"\r\n")
                   if line.lower().startswith(b"sec-websocket-key")][0]
            accept = base64.b64encode(hashlib.sha1(  # nosec B324 -- the protocol
                key + b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11").digest())
            assert request.startswith(b"GET /api/websocket ")
            conn.sendall(b"HTTP/1.1 101 Switching Protocols\r\n"
                         b"Upgrade: websocket\r\nConnection: Upgrade\r\n"
                         b"Sec-WebSocket-Accept: " + accept + b"\r\n\r\n")
            conn.sendall(frame(b"hi", 0x9))  # a ping, answered
            big = json.dumps({"type": "auth_required", "pad": "x" * 300})
            conn.sendall(frame(big.encode()))
            head = conn.recv(2)
            n = head[1] & 0x7F
            mask = conn.recv(4)
            body = conn.recv(n)
            got.append((head[0] & 0x0F,
                        bytes(b ^ mask[i % 4] for i, b in enumerate(body))))
            head = conn.recv(2)
            n = head[1] & 0x7F
            if n == 126:
                n = struct.unpack("!H", conn.recv(2))[0]
            mask = conn.recv(4)
            body = b""
            while len(body) < n:
                body += conn.recv(n - len(body))
            got.append((head[0] & 0x0F,
                        bytes(b ^ mask[i % 4] for i, b in enumerate(body))))
            conn.close()

        server = threading.Thread(target=serve, daemon=True)
        server.start()
        ws = homewatch.Socket(f"http://127.0.0.1:{port}")
        assert ws.receive()["type"] == "auth_required"
        ws.send({"type": "auth", "access_token": "t"})
        server.join(5)
        ws.close()
        listener.close()
        assert got[0] == (0xA, b"hi")
        assert got[1][0] == 0x1
        assert json.loads(got[1][1]) == {"type": "auth", "access_token": "t"}


class TestWatcher:
    def test_alerts_go_through_and_arrivals_run_routines(self):
        said, arrived = [], []
        watcher = homewatch.Watcher(lambda t, u: said.append((t, u)),
                                    arrived.append)
        watcher.changed(state("binary_sensor.k", "off", "smoke", "Hall"),
                        state("binary_sensor.k", "on", "smoke", "Hall"))
        watcher.changed(state("light.k", "off"), state("light.k", "on"))
        watcher.changed(state("person.n", "not_home"),
                        state("person.n", "home"))
        assert said == [("Smoke detected by Hall.", True)]
        assert arrived == ["arrive"]

    def test_the_page_sets_them(self, monkeypatch):
        from flash import ai

        monkeypatch.setattr(ai, "set_config_var",
                            lambda name, value: monkeypatch.setenv(name,
                                                                   value))
        session = web.Session()
        got = web.command(session, {"name": "home-alerts", "arg": "safety",
                                    "speak": False, "quiet": "23-6"})
        assert (got["level"], got["speak"], got["quiet"]) == (
            "safety", False, "23-6")
        with pytest.raises(ValueError, match="Quiet hours"):
            web.command(session, {"name": "home-alerts", "quiet": "late"})


class TestRoutines:
    def test_save_find_and_describe(self):
        kept = routines.save("Goodnight", ["goodnight", "going to bed"], [
            {"device": "kitchen lights", "action": "turn_off"},
            {"device": "front door", "action": "lock"},
            {"say": "Sleep well."}])
        assert routines.find("Goodnight Flash")["name"] == "Goodnight"
        assert routines.find("I'm going to bed")["name"] == "Goodnight"
        assert routines.find("good") is None
        assert "lock front door" in routines.describe(kept)
        routines.save("goodnight", ["night"], [
            {"device": "lamp", "action": "turn_off"}])
        assert len(routines.load()) == 1  # replaced, by name
        assert routines.delete("GOODNIGHT") and routines.load() == []

    def test_what_a_routine_will_not_take(self):
        with pytest.raises(routines.RoutineError, match="no action"):
            routines.save("x", [], [{"device": "lamp", "action": "list"}])
        with pytest.raises(routines.RoutineError, match="at least one"):
            routines.save("x", [], [])
        with pytest.raises(routines.RoutineError, match="when"):
            routines.save("x", [], [{"say": "hi"}], when="midnight")

    def test_run_from_a_chat_asks_as_smart_home_does(self, home,  # noqa: F811
                                                     monkeypatch):
        asked = []
        monkeypatch.setattr(tools, "NO_COMMAND_CONFIRMATION", True)
        monkeypatch.setattr(tools, "ultra_auto", lambda: False)
        monkeypatch.setattr(tools, "_user_allows",
                            lambda q, ask_why=False: asked.append(q) or False)
        routines.save("I'm home", ["I'm home"], [
            {"device": "kitchen lights", "action": "set", "brightness": 40},
            {"device": "front door", "action": "unlock"},
            {"say": "Welcome home."}])
        said = tools.routine("run", "i'm home")
        assert asked == ["Unlock Front door?"]
        assert home == [("/api/services/light/turn_on",
                         {"entity_id": "light.kitchen",
                          "brightness_pct": 40.0})]
        assert said.endswith("Say: Welcome home.")

    def test_run_by_itself_leaves_unlocking_for_the_user(
            self, home):  # noqa: F811
        routines.save("Arrive", [], [
            {"device": "kitchen lights", "action": "turn_on"},
            {"device": "front door", "action": "unlock"},
            {"device": "garage door", "action": "open"}], when="arrive")
        did, _ = routines.run_unattended(routines.for_when("arrive")[0])
        assert [path for path, _ in home] == ["/api/services/light/turn_on"]
        assert sum("left for you" in d for d in did) == 2

    def test_the_tool_is_offered_with_the_routines_named(self, home):  # noqa: F811
        routines.save("Movie time", ["movie time"],
                      [{"device": "movie night", "action": "activate"}])
        offered = {t["function"]["name"]: t for t in tools.available_tools()}
        assert "Movie time (movie time)" in \
            offered["routine"]["function"]["description"]

    def test_watching_a_device(self, home, monkeypatch):  # noqa: F811
        from flash import ai

        monkeypatch.setattr(ai, "set_config_var",
                            lambda name, value: monkeypatch.setenv(name,
                                                                   value))
        said = tools.smart_home("watch", "outside temperature")
        assert said.startswith("Watching Outside temperature")
        assert homewatch.watched() == ["sensor.outside"]
        tools.smart_home("unwatch", "outside temperature")
        assert homewatch.watched() == []


def test_names_come_from_home_assistant():
    assert homewatch._name(state("lock.f", "locked", name="Front")) == "Front"
    assert smarthome.connected() in (True, False)
