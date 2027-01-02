"""Test the real console entry point with an isolated home directory."""

import os
import subprocess  # nosec B404
import sys
from pathlib import Path

from flash import cli

ROOT = Path(__file__).resolve().parents[1]


def flash(home: Path, *args, typed=""):
    env = {**os.environ, "HOME": str(home), "USERPROFILE": str(home)}
    for key in ("REMOTE_AGENT_ACCESS", "REMOTE_AGENT_ACCESS_REVISION",
                "_ARGCOMPLETE", "FLASH_PROFILE_DIR"):
        env.pop(key, None)
    return subprocess.run(  # nosec B603 -- this project's console entry point
        [sys.executable, "-m", "flash", *args],
        cwd=ROOT, env=env, input=typed, capture_output=True, text=True,
        encoding="utf-8", timeout=15, check=False)


def test_main_help_is_grouped_and_does_not_start_flash(tmp_path):
    result = flash(tmp_path, "--help")
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith("usage: flash [COMMAND [TARGET]]")
    for text in (
            "Commands (instead of the default interactive session):",
            "Start Flash and connect devices:",
            "Updates, setup and maintenance:",
            "Import and memory:", "Background services:", "Remote speech:",
            "Backups:", "Examples:", "remote-agent [ACTION]",
            "backup [ACTION]", "--run", "--no-open", "deprecated",
            "--snapshot"):
        assert text in result.stdout
    assert not result.stderr
    assert not list(tmp_path.iterdir())


def test_remote_agent_help_and_invalid_action_are_focused(tmp_path):
    for args, expected in (
            (("remote-agent", "--help"), 0),
            (("remote-agent", "-h"), 0),
            (("remote-agent", "wrong"), 2),
            (("remote-agent", "terminal", "--bogus"), 2)):
        result = flash(tmp_path, *args)
        assert result.returncode == expected
        shown = result.stdout + result.stderr
        assert shown.startswith(
            "usage: flash remote-agent [status|off|inspect|terminal]")
        assert "Start Flash and connect devices:" not in shown
        assert "Extensions" not in shown
    assert flash(tmp_path, "remote-agent", "-h").stdout == flash(
        tmp_path, "remote-agent", "--help").stdout
    assert not list(tmp_path.iterdir())


def test_actual_remote_agent_commands_do_not_print_global_text(tmp_path):
    first = flash(tmp_path, "remote-agent", "status")
    assert first.returncode == 0 and not first.stderr
    assert first.stdout == "Remote agent access: off\n"

    # This is the installed command form Nathan reported as failing.
    enabled = flash(tmp_path, "remote-agent", "terminal", typed="y\n")
    assert enabled.returncode == 0, enabled.stderr
    assert enabled.stdout.startswith("Only signed-in owner browsers")
    assert "Remote agent access: terminal\n" in enabled.stdout
    assert "usage:" not in enabled.stdout
    assert not enabled.stderr
    assert flash(tmp_path, "remote-agent", "status").stdout == (
        "Remote agent access: terminal\n")

    assert flash(tmp_path, "remote-agent", "off").stdout == (
        "Remote agent access: off\n")
    denied = flash(tmp_path, "-y", "remote-agent", "terminal", typed="n\n")
    assert denied.returncode == 0 and "No change." in denied.stdout
    assert flash(tmp_path, "remote-agent").stdout == (
        "Remote agent access: off\n")
    eof = flash(tmp_path, "remote-agent", "inspect")
    assert eof.returncode == 1
    assert eof.stderr == "No change: confirmation required.\n"


def test_shared_parser_still_accepts_remote_and_backup_actions():
    for action in cli.REMOTE_AGENT_TARGETS:
        assert cli.parse_args(["remote-agent", action]).target == action
    restore = cli.parse_args(["backup", "restore", "--snapshot", "a"])
    assert restore.target == "restore" and restore.snapshot == "a"
    assert cli.parse_args(["--update", "--dev", "-y"]).yes
    speech = cli.parse_args(["speech", "share", "--network", "tailscale"])
    assert speech.network == "tailscale"


def test_dev_is_branch_dev_alias():
    assert cli.parse_args(["--update", "--dev"]).branch == "dev"
    assert cli.parse_args(["--update", "--branch", "dev"]).branch == "dev"
    assert cli.parse_args(["--update"]).branch is None
    assert cli.parse_args(
        ["--update", "--dev", "--branch", "main"]).branch == "main"
    assert cli.parse_args(
        ["--update", "--branch", "main", "--dev"]).branch == "main"
