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


def test_only_headphones_that_are_on_are_found_with_their_battery():
    assert system.connected(REPORT) == [{
        "name": "Sam's Buds",
        "battery": {"left": 80, "right": 75, "case": 40}}]
    assert system.connected(None) == system.connected([{}]) == []


def _on_a_mac(monkeypatch, found, own=None):
    monkeypatch.setattr(system.sys, "platform", "darwin")
    monkeypatch.setattr(system, "_report", lambda: found)
    monkeypatch.setattr(headphones, "status",
                        lambda mode=None, again=False: own or {
                            "connected": False, "available": True})
    monkeypatch.setattr(headphones, "live",
                        lambda: {"state": "disconnected"})


FOUND = system.connected(REPORT)


def test_flash_shows_them_with_their_battery(monkeypatch):
    _on_a_mac(monkeypatch, FOUND)
    said = system.any_status()
    assert said["connected"] and said["modes"] == []
    assert system.any_control("details") == {
        "battery": {"Left": 80, "Right": 75, "Case": 40}}
    live = system.any_live()
    assert live["state"] == "live" and live["basic"]["name"] == "Sam's Buds"
    listed = headphones_tool._computer()["headphones"][0]
    assert listed["battery"] == 75 and not listed["controls"]
    assert listed["notes"].startswith(
        "Battery: left 80%, right 75%, case 40%. macOS lets no app")


def test_their_noise_control_is_switched_by_hand(monkeypatch):
    _on_a_mac(monkeypatch, FOUND)
    with pytest.raises(headphones.HeadphoneError, match="Press and hold"):
        system.any_status(3)


def test_headphones_with_a_protocol_of_their_own_come_first(monkeypatch):
    own = {"connected": True, "available": True, "name": "Own", "current": 0,
           "modes": [{"id": 0, "name": "Quiet"}]}
    _on_a_mac(monkeypatch, FOUND, own)
    assert system.any_status()["name"] == "Own"
    assert system.any_live() != {"state": "live"}


def test_nothing_on(monkeypatch):
    _on_a_mac(monkeypatch, [])
    assert system.any_status() == {"connected": False, "available": True}
    assert system.any_live() == {"state": "disconnected"}
