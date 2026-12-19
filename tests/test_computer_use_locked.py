"""Keep working when locked: the screen kept from locking while Flash has
the computer, and screen steps on a locked screen say what still works."""

from pathlib import Path

import pytest

from flash import computeruse, web

PAGE = (Path(__file__).resolve().parent.parent / "flash" / "web"
        / "index.html").read_text(encoding="utf-8")


@pytest.fixture
def on_a_mac(monkeypatch, tmp_path):
    monkeypatch.setattr(computeruse, "system", lambda: "mac")
    monkeypatch.setattr(computeruse, "missing", lambda: "")
    monkeypatch.setattr(computeruse, "wake", lambda force=False: False)
    monkeypatch.setattr(computeruse, "_check_pointer", lambda owner: None)
    monkeypatch.setattr(computeruse, "_check_window", lambda a, b: None)
    monkeypatch.setattr(computeruse.screenglow, "show", lambda kind: None)
    monkeypatch.setattr(computeruse.screenglow, "hide", lambda: None)
    monkeypatch.setattr(computeruse, "_watch", lambda: None)
    monkeypatch.setattr("flash.paths.ENV_PATH", tmp_path / ".flash.env")
    monkeypatch.delenv(computeruse.LOCKED_SETTING, raising=False)
    yield
    computeruse.end()


def test_off_unless_turned_on(on_a_mac):
    assert computeruse.when_locked() is False  # nosec B101
    computeruse.set_when_locked(True)
    assert computeruse.when_locked() is True  # nosec B101


def test_a_locked_screen_stops_screen_steps_and_says_what_works(
        on_a_mac, monkeypatch):
    monkeypatch.setattr(computeruse, "screen_locked", lambda: True)
    acted = []
    monkeypatch.setattr(computeruse, "_act",
                        lambda a, b: acted.append(a) or "done")

    with pytest.raises(computeruse.UseError) as off:
        computeruse.do("click", {"x": 1, "y": 1}, "chat")
    assert "Keep working when locked" in str(off.value)  # nosec B101

    computeruse.set_when_locked(True)
    with pytest.raises(computeruse.UseError) as on:
        computeruse.do("type", {"text": "hi"}, "chat")
    assert "needs no screen" in str(on.value)  # nosec B101
    assert acted == []  # nosec B101


def test_the_screen_is_kept_awake_only_while_flash_has_it(
        on_a_mac, monkeypatch):
    started = []

    class Held:
        def __init__(self, argv, **kw):
            started.append(argv)
            self.killed = False

        def poll(self):
            return None if not self.killed else 0

        def kill(self):
            self.killed = True

    monkeypatch.setattr(computeruse.shutil, "which", lambda name: name)
    monkeypatch.setattr(computeruse.subprocess, "Popen", Held)

    computeruse.take("chat")
    assert started == []  # nosec B101
    computeruse.end()

    computeruse.set_when_locked(True)
    computeruse.take("chat")
    assert started and started[0][:3] == ["caffeinate", "-d", "-i"]  # nosec B101
    held = computeruse._awake["process"]
    computeruse.end()
    assert held.killed and not computeruse._awake  # nosec B101


def test_settings_offer_it():
    assert "computer_use_locked" in web._computer_use()  # nosec B101
    assert "Keep working when locked" in PAGE  # nosec B101
    assert 'command("computer-use-locked"' in PAGE  # nosec B101
