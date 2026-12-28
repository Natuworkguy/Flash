"""Authenticated iPhone preview transport with a simulated Xcode backend."""
import base64
import http.client
import io
import json
import threading
import time

import pytest
from PIL import Image

from flash import people, simhands, simulator_preview, web

SIM = "12345678-1234-1234-1234-123456789abc"
PHONE = "22345678-1234-1234-1234-123456789abc"
WATCH = "32345678-1234-1234-1234-123456789abc"


@pytest.fixture
def host(monkeypatch):
    allowed = {"on": True}
    actions = []
    captures = []
    monkeypatch.setattr(simulator_preview, "_permission",
                        lambda: allowed["on"])
    monkeypatch.setattr(simulator_preview.sys, "platform", "darwin")

    class Runner:
        def sims(self):
            return [
                {"udid": SIM, "name": "Development iPhone",
                 "runtime": "iOS 27.0", "state": "Booted"},
                {"udid": PHONE, "name": "Another simulator",
                 "runtime": "iOS 27.0", "state": "Shutdown"},
                {"udid": WATCH, "name": "Watch",
                 "runtime": "watchOS 27.0", "state": "Booted"},
            ]

        def screenshot(self, selection, path):
            assert selection["kind"] == "simulator"
            captures.append(selection["udid"])
            Image.new("RGB", (1200, 2400), "red").save(path)

        def run(self, *_):
            raise AssertionError("No native Xcode calls in this test.")

        def version(self):
            return "test"

    class Hands:
        def ask(self, action, seconds, **args):
            actions.append((action, args))
            return {"state": "open", "screen": [400, 800]}

        def running(self):
            return True

    monkeypatch.setattr(simulator_preview.xcode, "Xcode", Runner)
    monkeypatch.setattr(simulator_preview, "_apps",
                        lambda where: [{"id": "com.example.demo",
                                        "name": "Demo"}])

    def hands(udid, run, version, *, owner):
        assert udid == SIM and simhands.owns(udid, owner)
        return Hands()

    monkeypatch.setattr(simhands, "hands", hands)
    srv = web.Server(0)
    th = threading.Thread(target=srv.serve_forever, daemon=True,
                          kwargs={"poll_interval": .01})
    th.start()
    key = srv.session.access.sign_in("127.0.0.1", "FlashDevice/1.0 iOS",
                                     "iOS")
    other = srv.session.access.sign_in("127.0.0.1", "FlashDevice/1.0 iOS",
                                       "iOS")
    watch = srv.session.access.sign_in("127.0.0.1", "FlashDevice/1.0 watchOS",
                                       "watchOS")

    def call(verb, arg="", device=key, **body):
        conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=15)
        try:
            conn.request("POST", "/api/command", body=json.dumps({
                "name": "simulator-preview-" + verb, "arg": arg, **body}),
                headers={"X-Flash-Device": device,
                         "User-Agent": "FlashDevice/1.0 iOS",
                         "Content-Type": "application/json"})
            result = conn.getresponse()
            return result.status, json.loads(result.read())
        finally:
            conn.close()

    try:
        yield srv, call, other, watch, actions, captures, allowed
    finally:
        for p in list(simulator_preview._PREVIEWS.values()):
            simulator_preview._stop(p)
        simhands.let_go()
        srv.shutdown()
        srv.server_close()


def test_live_preview_exact_selection_and_verified_control(host):
    srv, call, other, watch, actions, captures, allowed = host
    assert call("list", device=watch)[0] == 400
    assert call("list")[1]["simulators"][0]["udid"] == SIM
    assert len(call("list")[1]["simulators"]) == 1
    assert call("start", PHONE)[0] == 400
    assert call("start", WATCH)[0] == 400
    assert captures == []
    status, result = call("start", SIM)
    assert status == 200, result
    ident = result["id"]
    assert result["control"] == "off"
    image = Image.open(io.BytesIO(base64.b64decode(result["image"])))
    assert image.size == (450, 900)
    assert call("frame", ident, device=other)[0] == 400
    assert call("action", ident, action="tap", x=.5, y=.25,
                aspect=.5)[0] == 400
    assert call("apps", ident)[1]["apps"][0]["name"] == "Demo"
    assert call("control", ident, bundle="com.example.not-installed")[0] == 400
    assert call("control", ident, bundle="com.example.demo")[0] == 200
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        frame = call("frame", ident)[1]
        if frame["control"] == "ready":
            break
        time.sleep(.01)
    assert frame["control"] == "ready"
    assert actions[0] == ("open", {"bundle": "com.example.demo",
                                   "fresh": False})
    assert call("action", ident, action="tap", x=.5, y=.25,
                aspect=.5)[0] == 200
    assert ("tap", {"x": 200., "y": 200.}) in actions
    assert call("action", ident, action="tap", x=.5, y=.25,
                aspect=2)[0] == 400
    assert call("action", ident, action="tap", x=2, y=.25,
                aspect=.5)[0] == 400
    assert call("action", ident, action="swipe", way="up")[0] == 200
    assert call("action", ident, action="type", text="Hello")[0] == 200
    assert simulator_preview.active(srv.session)
    assert set(captures) == {SIM}
    assert call("stop", ident)[0] == 200
    assert not simulator_preview.active(srv.session)
    assert call("frame", ident)[0] == 400
    assert call("action", ident, action="tap", x=.2, y=.2,
                aspect=.5)[0] == 400


def test_access_revoked_and_expired(host):
    srv, call, other, watch, actions, captures, allowed = host
    ident = call("start", SIM)[1]["id"]
    allowed["on"] = False
    assert not call("list")[1]["available"]
    assert call("frame", ident)[0] == 400
    assert captures == [SIM]
    allowed["on"] = True
    p = simulator_preview._PREVIEWS.get(ident)
    if p is not None:
        p.seen -= simulator_preview.TTL + 1
    assert call("frame", ident)[0] == 400
    assert not simulator_preview.active(srv.session)


def test_member_pair_key_cannot_view_simulators(host):
    srv, call, *_ = host
    people.turn_on("Owner")
    member = people.join(people.invite(people.OWNER), "Member", "password1")
    key = srv.session.access.sign_in("127.0.0.1", "FlashDevice/1.0 iOS",
                                     "iOS", person=member)
    assert call("list", device=key)[0] == 400


def test_running_ui_test_claim_is_exclusive(monkeypatch):
    monkeypatch.setattr(simhands, "build", lambda *_: None)
    simhands.reserve(SIM, "preview")
    try:
        assert simhands.owns(SIM, "preview")
        with pytest.raises(simhands.HandsError, match="controlled"):
            simhands.reserve(SIM, "another")
        with pytest.raises(simhands.HandsError, match="live preview"):
            simhands.hands(SIM, None, "test")
        simhands.release(SIM, "another")
        assert simhands.owns(SIM, "preview")
        simhands.let_go(SIM)
        assert not simhands.owns(SIM, "preview")
        with pytest.raises(simhands.HandsError, match="live preview"):
            simhands.hands(SIM, None, "test", owner="preview")
    finally:
        simhands.release(SIM, "preview")
