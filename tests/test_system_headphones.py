# pylint: disable=C0114,C0116,W0212
import pytest

from flash import headphones, headphones_tool
from flash import system_headphones as system

REPORT = [{
    "device_connected": [
        {"Keyboard": {"device_minorType": "Keyboard",
                      "device_batteryLevelMain": "60%"}},
        {"Sam's Buds": {"device_minorType": "Headphones",
                        "device_address": "AA:BB:CC:00:11:22",
                        "device_batteryLevelLeft": "80%",
                        "device_batteryLevelRight": "75 %",
                        "device_batteryLevelCase": "40%"}}],
    "device_not_connected": [
        {"Old": {"device_minorType": "Headphones"}}]}]


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    system._kept.clear()
    monkeypatch.setattr(system, "_whose", "own")
    monkeypatch.setattr(system, "SETTLE", 0)


class Board:
    """The Mac's sound outputs, one of them with a listening mode."""

    now = 2
    takes = True

    def every(self):
        return [{"id": 7, "name": "sam's buds", "scope": "glob",
                 "mode": Board.now}]

    def mode(self, *_):
        return Board.now

    def set(self, _device, _scope, mode):
        if Board.takes:
            Board.now = mode


class NoPeer:
    def __init__(self, _address):
        pass

    def mode(self):
        return None


def look(mode=None, outputs=Board, peer=NoPeer):
    return system.look(mode, report=lambda: system.connected(REPORT),
                       outputs=outputs, peer=peer)


def test_only_headphones_that_are_on_are_found_with_their_battery():
    assert system.connected(REPORT) == [{
        "name": "Sam's Buds", "address": "AA:BB:CC:00:11:22",
        "battery": {"left": 80, "right": 75, "case": 40}}]
    assert system.connected(None) == system.connected([{}]) == []


def test_a_change_counts_only_once_it_is_read_back():
    Board.now, Board.takes = 2, True
    assert look()["current"] == 2
    assert look(3)["current"] == 3
    Board.takes = False
    with pytest.raises(headphones.HeadphoneError, match="Press and hold"):
        look(4)
    assert Board.now == 3


def test_the_bluetooth_side_is_asked_when_the_output_says_nothing():
    class None_(Board):
        def every(self):
            return []

    class Peer(NoPeer):
        now = 1

        def mode(self):
            return Peer.now

        def set(self, mode):
            Peer.now = mode

    assert look(outputs=None_)["current"] is None
    assert look(outputs=None_, peer=Peer)["current"] == 1
    assert look(4, outputs=None_, peer=Peer)["current"] == 4
    with pytest.raises(headphones.HeadphoneError, match="no listening mode"):
        look(2, outputs=None_)


def _on_a_mac(monkeypatch, found, own=None):
    monkeypatch.setattr(system.sys, "platform", "darwin")
    monkeypatch.setattr(system, "_ask", lambda mode: found and {
        **found, **({"current": mode} if mode else {})})
    monkeypatch.setattr(headphones, "status",
                        lambda mode=None, again=False: own or {
                            "connected": False, "available": True})
    monkeypatch.setattr(headphones, "live",
                        lambda: {"state": "disconnected"})


FOUND = {"name": "Sam's Buds", "current": 3,
         "battery": {"left": 80, "right": 75, "case": 40}}


def test_flash_shows_and_changes_them_like_any_others(monkeypatch):
    _on_a_mac(monkeypatch, FOUND)
    said = system.any_status()
    assert said["connected"] and said["current"] == 3
    assert [m["name"] for m in said["modes"]] == [
        "Noise Cancellation", "Transparency", "Adaptive", "Off"]
    assert system.any_control("details") == {
        "battery": {"Left": 80, "Right": 75, "Case": 40}}
    live = system.any_live()
    assert live["state"] == "live" and live["basic"]["name"] == "Sam's Buds"
    assert system.any_status(4)["current"] == 4
    listed = headphones_tool._computer()["headphones"][0]
    assert listed["battery"] == 75
    assert listed["notes"] == "Battery: left 80%, right 75%, case 40%."
    assert headphones_tool.run("set", control="listening mode",
                               value="transparency", device="mac") == (
        "The headphones on this computer are on Transparency now.")


def test_ones_with_no_mode_still_show_their_battery(monkeypatch):
    _on_a_mac(monkeypatch, {"name": "Plain", "battery": {"all": 50}})
    said = system.any_status()
    assert said["connected"] and said["modes"] == []
    listed = headphones_tool._computer()["headphones"][0]
    assert listed["battery"] == 50 and not listed["controls"]


def test_headphones_with_a_protocol_of_their_own_come_first(monkeypatch):
    own = {"connected": True, "available": True, "name": "Own", "current": 0,
           "modes": [{"id": 0, "name": "Quiet"}]}
    _on_a_mac(monkeypatch, FOUND, own)
    assert system.any_status()["name"] == "Own"
    assert system.any_live() != {"state": "live"}


def test_nothing_on(monkeypatch):
    _on_a_mac(monkeypatch, {})
    assert system.any_status() == {"connected": False, "available": True}
    assert system.any_live() == {"state": "disconnected"}
    with pytest.raises(headphones.HeadphoneError):
        system.status(9)
