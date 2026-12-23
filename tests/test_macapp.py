"""Flash.app holding what macOS lets Flash do: the permissions of everything
it starts, kept with it across updates."""

import json
import os
import plistlib
import subprocess
import wave
from pathlib import Path

from flash import apple_listen, doctor, launcher, macapp


def test_flash_app_says_why_for_everything_flash_does(monkeypatch, tmp_path):
    monkeypatch.setattr(launcher, "_host", lambda: "mac")
    monkeypatch.setattr(launcher.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(launcher, "FLASH_DIR", tmp_path / ".flash")
    monkeypatch.setattr(launcher, "_swiftc", lambda: "/usr/bin/swiftc")
    ran = []

    def run(argv, **_kw):
        ran.append(argv)
        if argv[0] == "/usr/bin/swiftc":
            Path(argv[argv.index("-o") + 1]).write_bytes(b"binary")
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(launcher.subprocess, "run", run)
    launcher.install()
    info = plistlib.loads((tmp_path / "Applications" / "Flash.app" /
                           "Contents" / "Info.plist").read_bytes())
    # without the Apple events one macOS turns Flash's scripts down unasked
    for key in ("NSAppleEventsUsageDescription",
                "NSMicrophoneUsageDescription",
                "NSSpeechRecognitionUsageDescription",
                "NSAudioCaptureUsageDescription",
                "NSContactsUsageDescription"):
        assert info[key]  # nosec B101
    swift = next(a for a in ran if a[0] == "/usr/bin/swiftc")
    for framework in ("AVFoundation", "Speech", "Contacts"):
        assert framework in swift  # nosec B101


def _tools(monkeypatch, tmp_path, fail=""):
    """openssl and security, standing in; what ran, kept."""

    for name in ("openssl", "security"):
        (tmp_path / name).write_text("")
    monkeypatch.setattr(launcher, "OPENSSL", str(tmp_path / "openssl"))
    monkeypatch.setattr(launcher, "SECURITY", str(tmp_path / "security"))
    monkeypatch.setattr(launcher, "FLASH_DIR", tmp_path / ".flash")
    ran = []

    def run(argv, **_kw):
        ran.append(argv)
        code = 1 if fail and fail in argv else 0
        if argv[1:2] == ["create-keychain"] and not code:
            Path(argv[-1]).write_text("keychain")
        return subprocess.CompletedProcess(argv, code, b"", b"")

    monkeypatch.setattr(launcher.subprocess, "run", run)
    return ran


def test_the_app_is_signed_the_same_way_each_time(monkeypatch, tmp_path):
    """A certificate of Flash's own, in a keychain of its own: made once,
    used for every build, so what macOS allowed Flash.app stays allowed."""

    ran = _tools(monkeypatch, tmp_path)
    app = tmp_path / "Flash.app"
    launcher._sign(app)
    made = [a for a in ran if a[1:2] == ["create-keychain"]]
    signed = [a for a in ran if a[0] == "codesign"]
    assert len(made) == 1 and len(signed) == 1  # nosec B101
    assert launcher.SIGNER in signed[0] and "--keychain" in signed[0]  # nosec
    password = (tmp_path / ".flash" / "signing" / "password").read_text()
    mode = (tmp_path / ".flash" / "signing" / "password").stat().st_mode
    # Windows has no such modes.
    assert oct(mode)[-3:] == "600" or os.name == "nt"  # nosec B101
    assert password  # nosec B101
    # the key is not left lying about
    assert not (tmp_path / ".flash" / "signing" / "key.pem").exists()  # nosec

    ran.clear()
    launcher._sign(app)
    assert not [a for a in ran if a[1:2] == ["create-keychain"]]  # nosec
    assert [a for a in ran if a[0] == "codesign"][0][-1] == str(app)  # nosec


def test_ad_hoc_when_the_certificate_cannot_be_made(monkeypatch, tmp_path):
    ran = _tools(monkeypatch, tmp_path, fail="import")
    launcher._sign(tmp_path / "Flash.app")
    signed = [a for a in ran if a[0] == "codesign"]
    assert signed and signed[-1][-2:] == ["-", str(tmp_path / "Flash.app")]  # nosec
    assert not (tmp_path / ".flash" / "signing").exists()  # nosec B101


def test_started_by_flash_app_its_permissions_are_named_as_its(monkeypatch):
    monkeypatch.setattr(macapp.sys, "platform", "darwin")
    monkeypatch.setenv(macapp.ENV, "/Users/me/Applications/Flash.app")
    assert macapp.holder() == "Flash.app"  # nosec B101
    found = {c.name: c for c in doctor._mac()}
    assert found["Permissions"].state == doctor.OK  # nosec B101

    monkeypatch.delenv(macapp.ENV)
    assert "Terminal" in macapp.holder()  # nosec B101
    found = {c.name: c for c in doctor._mac()}
    assert found["Permissions"].state == doctor.OFF  # nosec B101
    assert "Flash.app" in found["Permissions"].fix  # nosec B101


def test_inside_flash_app_the_listener_runs_as_its_child(
        monkeypatch, tmp_path):
    """Run straight rather than opened, so macOS asks for Flash.app."""

    monkeypatch.setattr(macapp.sys, "platform", "darwin")
    monkeypatch.setenv(macapp.ENV, "/Users/me/Applications/Flash.app")
    monkeypatch.setattr(apple_listen, "available", lambda: True)
    monkeypatch.setattr(apple_listen, "_home",
                        lambda: tmp_path / "AppleListen.app")
    ran = []

    def run(argv, **_kw):
        ran.append(argv)
        if argv[0].endswith("swiftc"):
            Path(argv[argv.index("-o") + 1]).write_bytes(b"binary")
        elif argv[0].endswith("AppleListen"):
            with wave.open(argv[1]):
                pass
            Path(argv[2]).write_text(json.dumps({"ok": True, "text": "hi"}))
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(apple_listen.subprocess, "run", run)
    assert apple_listen.transcribe(b"\0\0" * 1600) == "hi"  # nosec B101
    assert not [a for a in ran if a[0] == "open"]  # nosec B101
