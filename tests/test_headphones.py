"""Headphones are checked in a helper process, so a crash there never takes
Flash down (searching Settings drew every tab, and the Bluetooth check
crashed Flash on a Mac)."""

import sys

import pytest

from flash import headphones


@pytest.fixture
def on_mac(monkeypatch, tmp_path):
    from flash import paths

    monkeypatch.setattr(headphones.sys, "platform", "darwin")
    monkeypatch.delenv(headphones.HELPER_ENV, raising=False)
    monkeypatch.setattr(paths, "FLASH_DIR", tmp_path)
    headphones._kept.clear()
    yield
    headphones._kept.clear()


def _helper_runs(monkeypatch, code):
    monkeypatch.setattr(headphones, "_helper_command",
                        lambda mode: [sys.executable, "-c", code])


def test_a_crashing_helper_is_an_error_not_a_crash(on_mac, monkeypatch):
    _helper_runs(monkeypatch, "import os, signal; os.kill(os.getpid(), signal.SIGSEGV)")
    with pytest.raises(headphones.HeadphoneError, match="Flash kept running"):
        headphones.status()


def test_the_helpers_answer_and_its_errors_come_back(on_mac, monkeypatch):
    _helper_runs(monkeypatch, 'print(\'{"connected": false, "available": true}\')')
    assert headphones.status() == {"connected": False, "available": True}
    _helper_runs(monkeypatch, 'print(\'{"error": "Connect supported headphones and try again."}\')')
    with pytest.raises(headphones.HeadphoneError, match="Connect supported"):
        headphones.status(1)


def test_a_bad_mode_is_refused_before_any_helper(on_mac, monkeypatch):
    _helper_runs(monkeypatch, "raise SystemExit('should not run')")
    with pytest.raises(headphones.HeadphoneError, match="isn't available"):
        headphones.status(99)


def test_the_helper_itself_answers_in_json(monkeypatch, capsys):
    monkeypatch.setattr(headphones, "_device", lambda: None)
    headphones.main([])
    assert capsys.readouterr().out.strip() == '{"connected": false, "available": true}'
    headphones.main(["2"])
    assert "Connect supported" in capsys.readouterr().out


def test_away_from_a_mac_nothing_runs():
    if sys.platform == "darwin":
        pytest.skip("on a Mac")
    assert headphones.status() == {"connected": False, "available": False}


def test_after_a_crash_it_waits_for_check_again(on_mac, monkeypatch):
    _helper_runs(monkeypatch, "import os, signal; os.kill(os.getpid(), signal.SIGABRT)")
    with pytest.raises(headphones.HeadphoneError, match="stopped trying"):
        headphones.status()
    assert headphones.crashed()
    # Drawing Settings again runs nothing: no second crash, no popup.
    _helper_runs(monkeypatch, "raise SystemExit('should not run')")
    with pytest.raises(headphones.HeadphoneError, match="crashed on this Mac before"):
        headphones.status()
    _helper_runs(monkeypatch, 'print(\'{"connected": false, "available": true}\')')
    assert headphones.status(again=True) == {"connected": False, "available": True}
    assert not headphones.crashed()
    # A fresh answer is kept a little while, so Settings doesn't ask again.
    _helper_runs(monkeypatch, "raise SystemExit('should not run')")
    assert headphones.status() == {"connected": False, "available": True}
    headphones._kept.clear()


def test_bluetooth_is_left_alone_without_macos_allowing_it(monkeypatch):
    monkeypatch.setattr(headphones.sys, "platform", "darwin")
    monkeypatch.setattr(headphones, "_connected_here", lambda: True)
    monkeypatch.setattr(headphones, "_bluetooth_allowed", lambda: False)
    with pytest.raises(headphones.HeadphoneError, match="Privacy & Security > Bluetooth"):
        headphones._device()


def test_with_no_headphones_connected_bluetooth_is_never_touched(monkeypatch):
    monkeypatch.setattr(headphones.sys, "platform", "darwin")
    monkeypatch.setattr(headphones, "_connected_here", lambda: False)
    monkeypatch.setattr(headphones, "_bluetooth_allowed",
                        lambda: pytest.fail("Bluetooth was asked"))
    assert headphones._device() is None


def test_system_information_finds_a_supported_pair(monkeypatch):
    said = {"SPBluetoothDataType": [{"device_connected": [
        {"Mouse": {"device_vendorID": "0x004C", "device_productID": "0x0269"}},
        {"QC Ultra": {"device_vendorID": "0x05A7", "device_productID": "0x4082"}}]}]}

    class Done:
        stdout = __import__("json").dumps(said)

    monkeypatch.setattr(headphones.subprocess, "run", lambda *a, **k: Done())
    assert headphones._connected_here() is True
    said["SPBluetoothDataType"][0]["device_connected"].pop()
    Done.stdout = __import__("json").dumps(said)
    assert headphones._connected_here() is False
    Done.stdout = "not json"
    assert headphones._connected_here() is None
