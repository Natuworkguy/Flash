# pylint: disable=C0114,C0116,W0212
import struct

import pytest

from flash import bluetooth_link, mac_audio, mac_noise
from flash.headphones import HeadphoneError

BUDS = "AA:BB:CC:00:11:22"
NAME = "Sam's Buds"


class Sound:
    """The Mac's sound devices, one of them headphones with a mode."""

    def __init__(self, monkeypatch):
        self.mode, self.has = 2, 0b111
        self.takes = True         # the headphones do what they're asked
        self.settable = True
        self.asked, self.reads = [], 0
        self.peer, self.peer_asked = None, []
        put = monkeypatch.setattr
        put(mac_audio, "devices", lambda: [
            {"id": 5, "uid": "BuiltIn", "name": "Speakers", "way": "bltn"},
            {"id": 8, "uid": "AA-BB-CC-00-11-22:input", "name": NAME,
             "way": "blue"},
            {"id": 9, "uid": "AA-BB-CC-00-11-22:output", "name": NAME,
             "way": "blue"}])
        put(mac_audio, "_get", self.get)
        put(mac_audio, "_set", self.set)
        put(bluetooth_link, "noise", self.noise)
        put(mac_noise, "SETTLE", 0)
        put(mac_noise, "HOLD", 0)
        mac_noise._kept.clear()

    def get(self, ident, selector):
        value = {"lstm": self.mode, "lsms": self.has}[selector]
        return (struct.pack("=I", value)
                if ident == 9 and value is not None else None)

    def set(self, ident, selector, data):
        self.asked.append((ident, selector, struct.unpack("=I", data)[0]))
        if self.settable and self.takes:
            self.mode = self.asked[-1][2]
        return self.settable

    def noise(self, address, mode=None):
        self.peer_asked.append(mode)
        if mode is not None and self.takes:
            self.peer = mode
        return self.peer


@pytest.fixture(name="sound")
def _sound(monkeypatch):
    return Sound(monkeypatch)


def test_the_mode_and_the_ones_they_have_are_read(sound):
    assert mac_noise.read(BUDS, NAME) == {"mode": 2, "modes": [2, 3, 4, 1]}
    sound.mode, sound.has = 0, 0b1011
    assert mac_noise.read(BUDS, NAME) == {"mode": None, "modes": [2, 3, 1]}
    assert not sound.peer_asked


def test_a_change_counts_once_it_is_read_back(sound):
    assert mac_noise.switch(BUDS, NAME, 3) == (
        "Noise control is on Transparency now.")
    assert sound.asked == [(9, "lstm", 3)]
    sound.takes = False
    with pytest.raises(HeadphoneError, match="didn't switch to Adaptive"):
        mac_noise.switch(BUDS, NAME, 4)
    with pytest.raises(HeadphoneError, match="Off Listening Mode"):
        mac_noise.switch(BUDS, NAME, 1)


def test_an_answer_the_headphones_take_back_does_not_count(
        sound, monkeypatch):
    def later(_seconds):
        sound.mode = 2

    monkeypatch.setattr(mac_noise.time, "sleep", later)
    with pytest.raises(HeadphoneError, match="didn't turn"):
        mac_noise.switch(BUDS, NAME, 1)


def test_a_mode_they_lack_is_not_asked_for(sound):
    sound.has = 0b011
    with pytest.raises(HeadphoneError, match="no Adaptive"):
        mac_noise.switch(BUDS, NAME, 4)
    assert not sound.asked


def test_the_bluetooth_side_is_asked_when_sound_has_none(sound):
    sound.mode, sound.peer = None, 2
    assert mac_noise.read(BUDS, NAME) == {"mode": 2, "modes": []}
    mac_noise.read(BUDS, NAME)
    assert sound.peer_asked == [None]
    assert "Transparency" in mac_noise.switch(BUDS, NAME, 3)
    assert sound.peer == 3


def test_a_switch_that_is_gone_says_so(sound):
    sound.mode = None
    assert mac_noise.read(BUDS, NAME) is None
    with pytest.raises(HeadphoneError, match="isn't letting"):
        mac_noise.switch(BUDS, NAME, 3)
    sound.mode, sound.settable = 2, False
    with pytest.raises(HeadphoneError, match="under Sound in the menu bar"):
        mac_noise.switch(BUDS, NAME, 3)


def test_the_bluetooth_setting_is_found_where_the_system_keeps_it():
    class Thing:
        def __init__(self, **has):
            self.has = has

        def valueForKey_(self, key):
            return self.has[key]

        def setValue_forKey_(self, value, key):
            self.has[key] = value

    peer = Thing(listeningMode=2)
    assert bluetooth_link._noise(Thing(classicPeer=peer), 3) == 3
    assert peer.has["listeningMode"] == 3
    assert bluetooth_link._noise(Thing(listeningMode=4), None) == 4
    assert bluetooth_link._noise(Thing(), 3) is None
