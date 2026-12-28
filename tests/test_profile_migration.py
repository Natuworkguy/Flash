"""Profile migration preserves old settings, memory, and metadata."""
import os
import shutil
import stat
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

import pytest
from dotenv import dotenv_values

from flash import memory, paths, sandbox
from flash.envfile import set_env_var


def test_fresh_profile_and_first_write(tmp_path):
    assert paths.migrate_profile(tmp_path) == []
    folder = tmp_path / ".flash"
    assert not folder.exists()
    target = folder / "settings.env"
    set_env_var(str(target), "MODEL", "test")
    assert dotenv_values(target) == {"MODEL": "test"}
    if os.name != "nt":
        assert stat.S_IMODE(target.stat().st_mode) == 0o600


def test_legacy_files_move_together_and_reset_does_not_resurrect(tmp_path):
    originals = {
        ".flash.env": "MODEL=one\nSECRET=test-value\n",
        ".flash_memory.md": "- likes tea\n",
        ".flash_memory.md.meta.json": '{"abc": {"recalled": 3}}',
    }
    for filename, contents in originals.items():
        (tmp_path / filename).write_text(contents, encoding="utf-8")
    assert paths.migrate_profile(tmp_path) == []
    for old, new in paths.LEGACY_PROFILE:
        assert not (tmp_path / old).exists()
        target = tmp_path / ".flash" / new
        assert target.read_text(encoding="utf-8") == originals[old]
        if os.name != "nt":
            assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert paths.migrate_profile(tmp_path) == []
    shutil.rmtree(tmp_path / ".flash")
    assert paths.migrate_profile(tmp_path) == []
    assert not (tmp_path / ".flash").exists()


def test_conflicts_keep_active_and_archive_the_entire_old_pair(tmp_path):
    folder = tmp_path / ".flash"
    folder.mkdir()
    for old, new in paths.LEGACY_PROFILE:
        (tmp_path / old).write_text("old:" + old, encoding="utf-8")
        (folder / new).write_text("new:" + new, encoding="utf-8")
    conflicts = paths.migrate_profile(tmp_path)
    assert len(conflicts) == 2
    for old, new in paths.LEGACY_PROFILE:
        assert not (tmp_path / old).exists()
        assert (folder / new).read_text(encoding="utf-8") == "new:" + new
        matches = [d / old for d in conflicts if (d / old).exists()]
        assert len(matches) == 1
        assert matches[0].read_text(encoding="utf-8") == "old:" + old
    assert (conflicts[1] / ".flash_memory.md").exists()
    assert (conflicts[1] / ".flash_memory.md.meta.json").exists()


def test_duplicate_left_by_crash_is_removed(tmp_path):
    folder = tmp_path / ".flash"
    folder.mkdir()
    old = tmp_path / ".flash.env"
    new = folder / "settings.env"
    old.write_text("MODEL=test\n", encoding="utf-8")
    new.write_text("MODEL=test\n", encoding="utf-8")
    assert paths.migrate_profile(tmp_path) == []
    assert not old.exists()
    assert new.read_text(encoding="utf-8") == "MODEL=test\n"


@pytest.mark.skipif(os.name == "nt", reason="symlink often needs admin")
def test_symlink_is_not_followed_or_deleted(tmp_path):
    external = tmp_path / "external"
    external.write_text("keep", encoding="utf-8")
    old = tmp_path / ".flash.env"
    old.symlink_to(external)
    with pytest.raises(paths.ProfileMigrationError, match="regular file"):
        paths.migrate_profile(tmp_path)
    assert old.is_symlink()
    assert external.read_text(encoding="utf-8") == "keep"


def test_concurrent_launches_do_not_duplicate_or_lose_data(tmp_path):
    old = tmp_path / ".flash.env"
    old.write_text("MODEL=local\n", encoding="utf-8")
    with ThreadPoolExecutor(max_workers=8) as pool:
        assert all(not result for result in
                   pool.map(paths.migrate_profile, [tmp_path] * 8))
    assert not old.exists()
    assert dotenv_values(tmp_path / ".flash" / "settings.env") == {
        "MODEL": "local"}


def test_settings_and_archived_old_credentials_remain_hidden(
        tmp_path, monkeypatch):
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
    folder = tmp_path / ".flash"
    folder.mkdir()
    new = folder / "settings.env"
    new.write_text("TOKEN=test", encoding="utf-8")
    conflict = folder / paths.CONFLICTS
    conflict.mkdir()
    backup = tmp_path / ".flash-backups"
    backup.mkdir()
    assert {new, conflict, backup} <= set(sandbox.secrets())


def test_actual_cli_loads_migrated_setting(tmp_path):
    old = tmp_path / ".flash.env"
    old.write_text("MODEL=profile-migration-test\n", encoding="utf-8")
    env = {**os.environ, "HOME": str(tmp_path), "USERPROFILE": str(tmp_path)}
    env.pop("MODEL", None)
    root = os.path.dirname(os.path.dirname(__file__))
    env["PYTHONPATH"] = root
    # Invoke a real offline CLI import, verifying the launch preceding
    # ai importing dotenv and the old memory remains active.
    (tmp_path / ".flash_memory.md").write_text("- Old fact\n",
                                               encoding="utf-8")
    (tmp_path / "input.txt").write_text("- New fact\n", encoding="utf-8")
    code = """
import sys
from flash import __main__, startup, macapp, cli
startup.start = lambda *a: None
macapp.free_browser = lambda: None
cli.complete = lambda: None
from pathlib import Path
sys.argv = ['flash', '--import-memories', str(Path.home() / 'input.txt')]
try:
    __main__.main()
except SystemExit as exc:
    if exc.code not in (0, None):
        raise
from flash import ai
print('MODEL_LOADED=' + ai.Config.model)
"""
    proc = subprocess.run([sys.executable, "-c", code], env=env, cwd=root,
                          text=True, capture_output=True, timeout=30)
    assert proc.returncode == 0, proc.stderr
    assert "MODEL_LOADED=profile-migration-test" in proc.stdout
    assert not old.exists()
    assert not (tmp_path / ".flash_memory.md").exists()
    assert dotenv_values(tmp_path / ".flash" / "settings.env") == {
        "MODEL": "profile-migration-test"}
    assert (tmp_path / ".flash" / "memory.md").read_text(
        encoding="utf-8") == "- Old fact\n- New fact\n"


def test_memory_backup_is_inside_the_profile(isolated_home):
    memory.add_memory("A fact")
    snapshot = memory.backup()
    assert snapshot is not None
    assert snapshot.parent == isolated_home / ".flash" / "memory-backups"
