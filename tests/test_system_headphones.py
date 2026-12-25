# pylint: disable=C0114,C0116,W0212
import pytest

from flash import headphones, mac_noise, noise_shortcut
from flash import system_headphones as system

REPORT = [{
    "device_connected": [
        {"Keyboard": {"device_minorType": "Keyboard",
                      "device_batteryLevelMain": "60%"}},
        {"Sam's Buds": {"device_minorType": "Headphones",
                        "device_address": "AA:BB:CC:00:11:22",
                        "device_vendorID": "0x004C",
                        "device_productID": "0x2030",
                        "device_batteryLevelLeft": "80%",
                        "device_batteryLevelRight": "75 %",
                        "device_batteryLevelCase": "40%"}}],
    "device_not_connected": [
        {"Old": {"device_minorType": "Headphones",
                 "device_address": "AA:BB:CC:00:11:33"}}]}]
BUDS = "AA:BB:CC:00:11:22"


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    system._kept.clear()
    monkeypatch.setattr(system, "_whose", "own")


def test_only_headphones_that_are_on_are_found_with_their_battery():
    assert system.connected(REPORT) == [{
        "name": "Sam's Buds", "address": BUDS,
        "vendor": 0x4C, "product": 0x2030,
        "battery": {"left": 80, "right": 75, "case": 40}}]
    assert [h["name"] for h in system.connected(
        REPORT, "device_not_connected")] == ["Old"]
    assert system.connected(None) == system.connected([{}]) == []


def _on_a_mac(monkeypatch, found, own=None, noise=None):
    monkeypatch.setattr(system.sys, "platform", "darwin")
    monkeypatch.setattr(mac_noise, "read", lambda *_: noise)
    monkeypatch.setattr(system, "_report", lambda: found)
    monkeypatch.setattr(headphones, "status",
                        lambda mode=None, again=False: own or {
                            "connected": False, "available": True})
    monkeypatch.setattr(headphones, "live",
                        lambda: {"state": "disconnected"})


FOUND = REPORT


def test_flash_shows_them_with_their_battery(monkeypatch):
    _on_a_mac(monkeypatch, FOUND)
    said = system.any_status()
    assert said["connected"] and said["modes"] == []
    assert system.any_control("details") == {
        "battery": {"Left": 80, "Right": 75, "Case": 40}}
    live = system.any_live()
    assert live["state"] == "live" and live["basic"]["name"] == "Sam's Buds"
    assert said["why"] == mac_noise.CLOSED and said["current"] is None


def test_their_mode_shows_and_can_be_changed(monkeypatch):
    on = {"mode": 2, "modes": [2, 3, 1]}
    _on_a_mac(monkeypatch, FOUND, noise=on)
    monkeypatch.setattr(mac_noise, "switch",
                        lambda address, name, mode: on.update(mode=mode))
    said = system.any_status()
    assert said["current"] == 2
    # What macOS says they have, not what the list has of the model.
    assert [m["name"] for m in said["modes"]] == [
        "Noise Cancellation", "Transparency", "Off"]
    assert system.any_status(3)["current"] == 3
    with pytest.raises(headphones.HeadphoneError):
        system.any_status(4)


def test_modes_come_from_the_list_when_macos_does_not_say(monkeypatch):
    _on_a_mac(monkeypatch, FOUND, noise={"mode": None, "modes": []})
    said = system.any_status()
    assert len(said["modes"]) == 4 and said["current"] is None


def test_a_switch_macos_closed_is_said_plainly(monkeypatch):
    _on_a_mac(monkeypatch, FOUND)
    with pytest.raises(headphones.HeadphoneError, match="isn't letting"):
        system.any_status(3)


def test_the_shortcut_is_one_action_on_these_headphones():
    made = noise_shortcut.plist("Buds", "aa-bb-cc-00-11-22")
    action, = made["WFWorkflowActions"]
    asked = action["WFWorkflowActionParameters"]
    assert asked["WFRoute"]["routeUID"] == BUDS + "-tacl"
    assert asked["WFListeningMode"]["Value"] == {"Type": "ExtensionInput"}
    assert "WFRoute" not in noise_shortcut.plist("Buds", "")[
        "WFWorkflowActions"][0]["WFWorkflowActionParameters"]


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
