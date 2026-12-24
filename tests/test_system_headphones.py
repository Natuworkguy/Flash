# pylint: disable=C0114,C0116,W0212
import pytest

from flash import headphones, noise_shortcut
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


def _on_a_mac(monkeypatch, found, own=None, ready=False):
    monkeypatch.setattr(system.sys, "platform", "darwin")
    monkeypatch.setattr(noise_shortcut, "ready", lambda: ready)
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
    assert said["setup"] is True


def test_noise_control_goes_through_the_shortcut(monkeypatch, tmp_path):
    monkeypatch.setattr(noise_shortcut.paths, "FLASH_DIR", tmp_path)
    _on_a_mac(monkeypatch, FOUND, ready=True)
    ran = []
    monkeypatch.setattr(
        noise_shortcut.subprocess, "run",
        lambda argv, **_: ran.append(
            (argv[:3], open(argv[-1], encoding="utf-8").read()))
        or noise_shortcut.subprocess.CompletedProcess(argv, 0, "", ""))
    said = system.any_status(3)
    assert ran == [(["shortcuts", "run", "Flash Noise Control"],
                    "Transparency")]
    assert [m["name"] for m in said["modes"]] == [
        "Noise Cancellation", "Adaptive", "Transparency", "Off"]
    # What they are on now is told to no app: only what Flash set last.
    assert said["current"] is None and said["last"] == 3


def test_without_the_shortcut_it_says_to_set_it_up(monkeypatch):
    _on_a_mac(monkeypatch, FOUND)
    with pytest.raises(headphones.HeadphoneError, match="Set it up once"):
        system.any_status(3)


def test_the_shortcut_failing_says_what_to_do(monkeypatch, tmp_path):
    monkeypatch.setattr(noise_shortcut.paths, "FLASH_DIR", tmp_path)
    _on_a_mac(monkeypatch, FOUND, ready=True)
    monkeypatch.setattr(
        noise_shortcut.subprocess, "run",
        lambda argv, **_: noise_shortcut.subprocess.CompletedProcess(
            argv, 1, "", "Error: the device could not be found."))
    with pytest.raises(headphones.HeadphoneError, match="pick your headph"):
        system.any_status(2)
    assert noise_shortcut.last(BUDS) == 0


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
