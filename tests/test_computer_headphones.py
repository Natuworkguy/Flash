# pylint: disable=C0114,C0116,W0212
import struct

import pytest

from flash import computer_headphones as here
from flash import (
    device_headphones,
    headphones,
    headphones_tool,
    mac_audio,
    mac_noise,
    page_prefs,
)
from flash import headphone_models as models
from flash import system_headphones as system

BUDS = {"name": "Sam's Buds", "address": "AA:BB:CC:00:11:22",
        "vendor": 0x4C, "product": 0x2030,
        "battery": {"left": 80, "right": 75, "case": 40}}
SPEAKERS = {"id": 5, "uid": "BuiltInSpeaker", "name": "Speakers",
            "way": "bltn", "output": True, "input": False}
MIC = {"id": 6, "uid": "BuiltInMic", "name": "Mac's microphone",
       "way": "bltn", "output": False, "input": True}
SOUND = {"id": 9, "uid": "AA-BB-CC-00-11-22:output", "name": "Sam's Buds",
         "way": "blue", "output": True, "input": False}


class Mac:
    """A Mac's sound settings, and what was done to them."""

    def __init__(self, monkeypatch):
        self.on, self.off = [BUDS], []
        self.devices = [SPEAKERS, MIC, SOUND]
        self.chosen = {"output": 5, "input": 6}
        self.loud = 40
        self.prefs, self.told, self.linked = {}, [], []
        own = {"connected": False, "available": True}
        put = monkeypatch.setattr
        put(here.sys, "platform", "darwin")
        put(system, "_look", lambda again=False: {"on": self.on,
                                                  "off": self.off})
        put(headphones, "status", lambda mode=None, again=False: own)
        self.noise = {"mode": 3, "modes": [2, 3, 4, 1]}
        put(mac_noise, "read", lambda *_: self.noise)
        put(mac_noise, "switch", lambda address, name, mode:
            self.noise.update(mode=mode) or "Noise control is on.")
        put(mac_audio, "devices", lambda: self.devices)
        put(mac_audio, "chosen", lambda kind: self.chosen[kind])
        put(mac_audio, "choose",
            lambda kind, ident: self.chosen.update({kind: ident}))
        put(mac_audio, "volume", lambda ident: self.loud)
        put(mac_audio, "set_volume",
            lambda ident, level: setattr(self, "loud", level))
        put(page_prefs, "read", lambda: self.prefs)
        put(page_prefs, "put",
            lambda key, value: self.prefs.update({key: value}))
        put(here, "_playing", lambda: [])
        put(device_headphones, "publish", self.told.append)
        put(device_headphones, "_reports", {})


@pytest.fixture(name="mac")
def _mac(monkeypatch):
    return Mac(monkeypatch)


def _controls():
    pair, = here.report()["headphones"]
    return {c["id"]: c for c in pair["controls"]}


def test_everything_macos_allows_is_there(mac):
    pair, = here.report()["headphones"]
    assert pair["battery"] == 75
    assert pair["model"].startswith("AirPods 5")
    assert "case 40%" in pair["notes"]
    found = _controls()
    assert list(found) == ["noise", "volume", "output", "microphone",
                           "place", "news", "mute", "disconnect"]
    assert found["noise"]["value"] == 3
    assert found["volume"]["value"] == 40
    assert found["output"]["value"] is False
    assert found["microphone"]["value"] == 6
    assert found["place"]["value"] is True


def test_flash_changes_them_when_asked(mac):
    ask = headphones_tool.run
    assert "at 65%" in ask("set", control="volume", value="65")
    assert mac.loud == 65
    ask("set", control="output", value="on")
    assert mac.chosen["output"] == 9
    assert "Speakers" in ask("set", control="output", value="off")
    assert mac.chosen["output"] == 5
    ask("set", control="voices stay", value="off")
    assert mac.prefs == {"head-room": "off"}
    ask("set", control="mute", value="on")
    assert mac.told[-1] == {"type": "headphones-do", "do": "mute",
                            "on": True}
    with pytest.raises(headphones_tool.ToolError, match="0 to 100"):
        ask("set", control="volume", value="200")


def test_noise_control_is_switched_by_asking(mac):
    assert "Transparency" in headphones_tool.run("list")
    headphones_tool.run("set", control="noise control", value="adaptive")
    assert mac.noise["mode"] == 4
    mac.noise = None
    assert "noise" not in _controls()
    said = headphones_tool.run("list")
    assert "isn't letting Flash reach their noise control" in said


def test_paired_ones_connect_and_disconnect(mac, monkeypatch):
    from flash import bluetooth_link

    monkeypatch.setattr(bluetooth_link, "link",
                        lambda address, on: mac.linked.append((address, on)))
    mac.on, mac.off = [], [BUDS]
    assert "not connected: Sam's Buds" in headphones_tool.run("list")
    said = headphones_tool.run("connect", headphones="buds")
    assert "plays through them" in said and mac.chosen["output"] == 9
    mac.on, mac.off = [BUDS], []
    headphones_tool.run("disconnect")
    assert mac.linked == [(BUDS["address"], True), (BUDS["address"], False)]
    with pytest.raises(headphones_tool.ToolError, match="None are paired"):
        headphones_tool.run("connect")


def test_ones_with_a_protocol_of_their_own_have_it_all(mac, monkeypatch):
    mac.on = [{**BUDS, "vendor": 0x9E, "product": 0x4082}]
    own = {"connected": True, "name": "Own", "current": 0,
           "modes": [{"id": 0, "name": "Quiet"}, {"id": 1, "name": "Aware"}]}
    bands = [{"value": v, "min": -10, "max": 10} for v in (1, 2, 3)]
    asked = []
    monkeypatch.setattr(headphones, "status",
                        lambda mode=None, again=False: own)
    monkeypatch.setattr(
        headphones, "control", lambda action, value=None, again=False:
        {"eq": bands, "battery": {"Headphones": 60}}
        if action == "details" else asked.append((action, value)) or {})
    found = _controls()
    assert found["mode"]["value"] == 0 and found["bass"]["value"] == 1
    assert "noise" not in found and "volume" in found
    headphones_tool.run("set", control="treble", value="-4")
    assert asked == [("eq", [1, 2, -4])]


def test_the_list_says_what_works_on_each_model():
    said = models.listing()
    assert said["title"] == "Supported headphones and earbuds"
    pods = {m["name"]: m["works"] for m in said["groups"][0]["models"]}
    assert len(pods) == 12
    assert "Noise control" not in pods["AirPods 4"]
    assert "Adaptive" not in pods["AirPods Pro 1"]
    assert "Adaptive" in pods["AirPods 5"]
    assert pods["AirPods 2"] == ["Case as a button"]
    ringing = [n for n, works in pods.items() if "Case speaker" in works]
    assert "AirPods 5 with Wireless Charging Case" in ringing
    assert "AirPods 5" not in ringing
    names = [m["name"] for m in models.noise_modes(models.APPLE, 0x200A)]
    assert names == ["Noise Cancellation", "Transparency", "Off"]
    assert models.noise_modes(models.APPLE, 0x2019) == []


def test_sound_devices_are_read_as_macos_writes_them(monkeypatch):
    streams = struct.pack("=II", 1, 0) + struct.pack("=IIQ", 2, 0, 0)
    kept = {
        (1, "dev#", "glob"): struct.pack("=II", 9, 5),
        (9, "tran", "glob"): struct.pack("=I", mac_audio.code("blue")),
        (5, "tran", "glob"): struct.pack("=I", mac_audio.code("bltn")),
        (9, "slay", "outp"): streams, (5, "slay", "outp"): streams,
        (9, "volm", "outp"): struct.pack("=f", 0.25)}
    monkeypatch.setattr(mac_audio, "_get", lambda thing, name, scope="glob",
                        element=0: kept.get((thing, name, scope)))
    monkeypatch.setattr(mac_audio, "_words", lambda thing, name: {
        9: "aa-bb-cc-00-11-22:output"}.get(thing, "Built in"))
    assert [d["output"] for d in mac_audio.devices()] == [True, True]
    assert not any(d["input"] for d in mac_audio.devices())
    assert mac_audio.at_address("AA:BB:CC:00:11:22")["id"] == 9
    assert mac_audio.at_address("AA:BB:CC:00:11:23") is None
    assert mac_audio.volume(9) == 25 and mac_audio.volume(5) is None
    assert mac_audio.built_in("output")["id"] == 5
