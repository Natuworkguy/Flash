"""Tests use private disposable profiles, never the real Flash data."""
import http.client
import json
import os
import shutil
import stat
import subprocess  # nosec B404
import sys
import threading
import time
import zipfile
from pathlib import Path

import pytest

from flash import backups, cli, people, web


@pytest.fixture
def profile(tmp_path):
    data = tmp_path / ".flash"
    (data / "web").mkdir(parents=True)
    (data / "web" / "chats.json").write_text('{"title":"test"}')
    (tmp_path / ".flash.env").write_text("KEY=local-private")
    (tmp_path / ".flash_memory.md").write_text("remember me")
    (tmp_path / ".flash_memory.md.meta.json").write_text('{"history":1}')
    (data / "models").mkdir()
    (data / "models" / "big.bin").write_bytes(b"model")
    (data / "web" / "running.json").write_text("volatile")
    (data / "web-browsers.json").write_text("browser credential")
    (data / "background.log").write_text("do not back up logs")
    return tmp_path


def test_snapshot_private_restorable_and_excludes_runtime(profile):
    root = profile / ".flash"
    outside = profile / "not-flash.txt"
    outside.write_text("outside")
    try:
        (root / "linked").symlink_to(outside)
    except OSError:
        pass
    made = backups.create(profile)
    archive = backups.folder(profile) / made["id"]
    with zipfile.ZipFile(archive) as z:
        assert set(z.namelist()) == {
            ".flash/web/chats.json", ".flash.env", ".flash_memory.md",
            ".flash_memory.md.meta.json",
            backups.MANIFEST,
        }
        assert z.testzip() is None
    if os.name != "nt":
        assert stat.S_IMODE(archive.stat().st_mode) == 0o600
        assert stat.S_IMODE(archive.parent.stat().st_mode) == 0o700
    with pytest.raises(backups.BackupError, match="never overwrites"):
        backups.restore(made["id"], profile)
    assert (root / "models" / "big.bin").exists()
    # Simulate the user's reset in this disposable profile.
    shutil.rmtree(root)
    (profile / ".flash.env").unlink()
    (profile / ".flash_memory.md").unlink()
    (profile / ".flash_memory.md.meta.json").unlink()
    backups.restore(made["id"], profile)
    assert (root / "web" / "chats.json").read_text() == '{"title":"test"}'
    assert (root / "settings.env").read_text() == "KEY=local-private"
    assert (root / "memory.md").read_text() == "remember me"
    assert (root / "memory.md.meta.json").exists()
    assert not (profile / ".flash.env").exists()
    assert not (profile / ".flash_memory.md").exists()
    assert not (profile / ".flash_memory.md.meta.json").exists()
    assert not (root / "web-browsers.json").exists()
    assert outside.read_text() == "outside"
    assert archive.exists()


def test_daily_retention_and_failed_copy_preserves_old(profile, monkeypatch):
    assert backups.status(profile)["enabled"]
    assert backups.run_due(profile)
    first = backups.status(profile)["snapshots"][0]
    assert not backups.run_due(profile)
    backups.enable(False, profile)
    assert not backups.run_due(profile, time.time() + backups.INTERVAL * 2)
    backups.enable(True, profile)
    monkeypatch.setattr(backups, "KEEP", 2)
    backups.create(profile)
    latest = backups.create(profile)
    saved = backups.status(profile)["snapshots"]
    assert len(saved) == 2
    assert latest["id"] in {s["id"] for s in saved}
    assert first["id"] not in {s["id"] for s in saved}
    monkeypatch.setattr(backups, "MAX_SOURCE", 1)
    with pytest.raises(backups.BackupError, match="limit"):
        backups.create(profile)
    assert backups.status(profile)["snapshots"] == saved
    assert not list(backups.folder(profile).glob("*.part"))
    assert backups.status(profile)["last_error"]
    backups.delete(latest["id"], profile)
    assert len(backups.status(profile)["snapshots"]) == 1


def test_cleanup_of_crashed_temporary_archive(profile):
    folder = backups.folder(profile)
    folder.mkdir()
    (folder / ".snapshot-crash.part").write_bytes(b"partial")
    (folder / "someone-elses-file.txt").write_bytes(b"keep")
    backups.create(profile)
    assert not (folder / ".snapshot-crash.part").exists()
    assert (folder / "someone-elses-file.txt").exists()


@pytest.mark.parametrize("name", ["../escaped", ".flash/../../escaped",
                                  "/tmp/absolute", ".flash/CON",  # nosec B108
                                  ".flash\\escaped", ".flash/file:stream"])
def test_malicious_archive_cannot_escape(profile, name):
    saved = backups.create(profile)
    shutil.rmtree(profile / ".flash")
    (profile / ".flash.env").unlink()
    (profile / ".flash_memory.md").unlink()
    (profile / ".flash_memory.md.meta.json").unlink()
    archive = backups.folder(profile) / saved["id"]
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr(backups.MANIFEST, json.dumps(
            {"version": 1, "files": 1, "bytes": 3}))
        info = zipfile.ZipInfo(name)
        # Write the literal archive name even on Windows, where ZipInfo
        # otherwise silently replaces backslashes during construction.
        info.filename = name
        info.external_attr = 0o100600 << 16
        z.writestr(info, "bad")
    with pytest.raises(backups.BackupError, match="Unsafe"):
        backups.restore(saved["id"], profile)
    assert not (profile / ".flash").exists()
    assert not list(profile.glob(".flash-restore-*"))


def test_zipinfo_normalized_filename_is_rejected(profile, monkeypatch):
    saved = backups.create(profile)
    shutil.rmtree(profile / ".flash")
    for name in (".flash.env", ".flash_memory.md",
                 ".flash_memory.md.meta.json"):
        (profile / name).unlink()
    archive = backups.folder(profile) / saved["id"]
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr(backups.MANIFEST, json.dumps(
            {"version": 1, "files": 1, "bytes": 3}))
        info = zipfile.ZipInfo(".flash/escaped")
        info.filename = r".flash\escaped"
        info.external_attr = 0o100600 << 16
        z.writestr(info, "bad")
    # Emulate the standard library's Windows filename normalization even
    # on a POSIX runner. orig_filename remains the raw archive spelling.
    original = zipfile.ZipInfo.__init__

    def normalize(self, filename="NoName", *args, **kwargs):
        original(self, filename, *args, **kwargs)
        self.filename = self.filename.replace("\\", "/")

    monkeypatch.setattr(zipfile.ZipInfo, "__init__", normalize)
    with pytest.raises(backups.BackupError, match="Unsafe"):
        backups.restore(saved["id"], profile)
    assert not (profile / ".flash").exists()


def test_cli_real_backup_restore_and_cancel(profile):
    env = dict(os.environ, HOME=str(profile), USERPROFILE=str(profile))
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1])

    def run(*args, answer=None):
        return subprocess.run(  # nosec B603
            [sys.executable, "-m", "flash", "backup", *args], env=env,
            text=True, input=answer, capture_output=True, timeout=30)
    made = run("now")
    assert made.returncode == 0, made.stderr + made.stdout
    snap = backups.status(profile)["snapshots"][0]["id"]
    listed = run("list")
    assert snap in listed.stdout
    refused = run("restore", "--snapshot", snap, "--yes")
    assert refused.returncode == 1 and "never overwrites" in refused.stdout
    cancelled = run("delete", "--snapshot", snap, answer="n\n")
    assert cancelled.returncode == 0 and "Nothing changed" in cancelled.stdout
    assert (profile / ".flash" / "settings.env").exists()
    assert not (profile / ".flash.env").exists()
    assert not (profile / ".flash_memory.md").exists()
    assert not (profile / ".flash_memory.md.meta.json").exists()
    shutil.rmtree(profile / ".flash")
    restored = run("restore", "--snapshot", snap, "--yes")
    assert restored.returncode == 0, restored.stdout + restored.stderr
    assert (profile / ".flash" / "memory.md").read_text() == "remember me"
    assert (profile / ".flash" / "memory.md.meta.json").exists()
    assert not (profile / ".flash_memory.md").exists()
    assert run("delete", "--snapshot", snap, "--yes").returncode == 0
    assert not backups.status(profile)["snapshots"]
    with pytest.raises(SystemExit):
        cli.parse_args(["backup", "restore"])


def test_control_requires_owner_browser_and_confirmed_delete(monkeypatch,
                                                             profile):
    monkeypatch.setattr(people, "current", lambda: people.OWNER)
    monkeypatch.setattr(people, "device", lambda: "")
    home = Path.home
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: profile))
    try:
        with pytest.raises(ValueError, match="owner"):
            web.command(None, {"name": "backup-status"})
        with pytest.raises(ValueError, match="owner"):
            web.command(None, {"name": "backup-status"}, browser="browser",
                        for_extension="extension")
        state = web.command(None, {"name": "backup-now"}, browser="browser")
        snap = state["snapshots"][0]["id"]
        with pytest.raises(ValueError, match="unconfirmed"):
            web.command(None, {"name": "backup-delete", "arg": snap},
                        browser="browser")
        state = web.command(None, {"name": "backup-delete", "arg": snap,
                                   "confirmed": True}, browser="browser")
        assert state["snapshots"] == []
    finally:
        # The global auto-use fixtures use Path.home outside this test.
        monkeypatch.setattr(Path, "home", home)


def test_real_http_owner_cookie_not_token_only(monkeypatch, profile):
    saved = backups.create(profile)
    state = backups.status(profile)
    monkeypatch.setattr(backups, "status", lambda: state)
    srv = web.Server(0)
    th = threading.Thread(target=srv.serve_forever,
                          kwargs={"poll_interval": 0.02}, daemon=True)
    th.start()
    try:
        def send(method, uri, headers=None, body=None):
            conn = http.client.HTTPConnection(
                "127.0.0.1", srv.port, timeout=5)
            conn.request(method, uri, json.dumps(body) if body else None,
                         headers or {})
            response = conn.getresponse()
            reply = response.status, response.read(), response.getheader(
                "Set-Cookie")
            conn.close()
            return reply
        headers = {"Content-Type": "application/json", "X-Flash-Token":
                   srv.token}
        code, _, _ = send("POST", "/api/command", headers,
                          {"name": "backup-status"})
        assert code != 200
        code, _, cookie = send("GET", f"/?token={srv.token}")
        assert code == 200 and cookie
        code, raw, _ = send("POST", "/api/command",
                            {"Content-Type": "application/json",
                             "Cookie": cookie.split(";")[0]},
                            {"name": "backup-status"})
        assert code == 200
        assert json.loads(raw)["snapshots"][0]["id"] == saved["id"]
    finally:
        srv.shutdown()
        srv.server_close()
