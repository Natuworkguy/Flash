"""Headphones are checked in a helper process, so a crash there never takes
Flash down (searching Settings drew every tab, and the Bluetooth check
crashed Flash on a Mac)."""

import sys

import pytest

from flash import headphones


@pytest.fixture
def on_mac(monkeypatch):
    monkeypatch.setattr(headphones.sys, "platform", "darwin")
    monkeypatch.delenv(headphones.HELPER_ENV, raising=False)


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
