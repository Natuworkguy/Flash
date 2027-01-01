# pylint: disable=C0114,C0115,C0116

import os
import sys

import pytest

from flash import updater
from flash.updater import (
    check_for_update,
    fetch_latest_version,
    is_newer,
    perform_update,
)
from flash.version import __version__


def test_is_newer():
    assert is_newer("9.9.9", current="0.1.0")  # nosec B101
    assert not is_newer("0.1.0", current="0.1.0")  # nosec B101
    assert not is_newer("0.0.9", current="0.1.0")  # nosec B101


def test_is_newer_handles_non_semver():
    assert is_newer("weird-tag", current="0.1.0")  # nosec B101
    assert not is_newer(__version__, current=__version__)  # nosec B101


def test_fetch_latest_version_network_failure(monkeypatch):
    def _raise(*_args, **_kwargs):
        raise OSError("no network")

    monkeypatch.setattr("urllib.request.urlopen", _raise)
    assert fetch_latest_version() is None  # nosec B101


def test_check_for_update_up_to_date(monkeypatch):
    monkeypatch.setenv(updater.DEV_SETTING, "0")
    monkeypatch.setattr(
        "flash.updater.fetch_latest_version", lambda: __version__
    )
    assert check_for_update() is None  # nosec B101


def test_check_for_update_available(monkeypatch):
    monkeypatch.setenv(updater.DEV_SETTING, "0")
    monkeypatch.setattr(
        "flash.updater.fetch_latest_version", lambda: "99.0.0"
    )
    assert check_for_update() == "99.0.0"  # nosec B101


@pytest.fixture(autouse=True)
def _installed_here(monkeypatch, tmp_path):
    """Updates in these tests record what they installed here, never in
    the real ~/.flash."""

    monkeypatch.setattr(updater, "INSTALLED", tmp_path / "install-record.json")
    # Host pipx settings must not affect simulated installations.
    monkeypatch.delenv("PIPX_HOME", raising=False)
    monkeypatch.delenv("PIPX_BIN_DIR", raising=False)


def _fake_tools(monkeypatch):
    monkeypatch.setattr(updater.shutil, "which",
                        lambda name, **_kw: f"/bin/{name}")
    monkeypatch.setattr(
        updater.tempfile, "mkdtemp", lambda **_kw: "/tmp/flash"  # nosec B108
    )
    monkeypatch.setattr(updater.shutil, "rmtree", lambda *_a, **_kw: None)


def _record_commands(monkeypatch):
    """Capture every command perform_update runs, all of them passing."""

    commands = []

    def stream(command, on_output=None):
        commands.append(command[:2])
        if on_output is not None:
            on_output(f"{command[0]} says something")

        return 0, "fine"

    monkeypatch.setattr(updater, "_stream", stream)

    return commands


def _fake_posix(monkeypatch):
    """A machine that can replace flash's files while flash is running.

    Windows cannot, so it defers the whole install to another process
    and never reaches these steps. Without this the test asserts the
    POSIX path while running the Windows one.
    """

    _fake_tools(monkeypatch)
    monkeypatch.setattr(updater.os, "name", "posix")
    monkeypatch.setattr(updater.os, "geteuid", lambda: 1000, raising=False)
    monkeypatch.setattr(updater, "current_installation", lambda: None)
    monkeypatch.setattr(updater, "global_venv", lambda: None)
    # Never this machine's own Flash app.
    monkeypatch.setattr(updater, "_remake_app", lambda *_a: False)


def test_perform_update_streams_every_step(monkeypatch):
    _fake_posix(monkeypatch)
    commands = _record_commands(monkeypatch)
    steps = []
    logged = []

    ok, message = perform_update(on_step=steps.append, on_output=logged.append)

    assert ok  # nosec B101
    assert "Restart flash" in message  # nosec B101
    assert commands == [  # nosec B101
        ["git", "clone"],
        ["pipx", "install"],
        ["pipx", "inject"],
        ["pipx", "runpip"],
    ]
    assert len(steps) == 3  # nosec B101
    # The log is what the user watches; every command has to reach it.
    assert len(logged) == 4  # nosec B101


def test_perform_update_never_uninstalls_the_running_flash(monkeypatch):
    # Uninstalling first deletes the executable that is running the
    # uninstall, which Windows refuses outright. `install --force`
    # already reinstalls over the old version.
    _fake_posix(monkeypatch)
    commands = _record_commands(monkeypatch)

    perform_update()

    assert ["pipx", "uninstall"] not in commands  # nosec B101


def test_perform_update_reports_what_the_failing_command_said(monkeypatch):
    _fake_tools(monkeypatch)

    def stream(command, on_output=None):
        if command[0] == "git":
            return 128, "Cloning into ...\nfatal: repository not found"

        return 0, ""

    monkeypatch.setattr(updater, "_stream", stream)

    ok, message = perform_update()

    assert not ok  # nosec B101
    assert "Could not download the update" in message  # nosec B101
    assert "exit code 128" in message  # nosec B101
    assert "fatal: repository not found" in message  # nosec B101


def test_perform_update_needs_git(monkeypatch):
    monkeypatch.setattr(
        updater.shutil, "which",
        lambda name, **_kw: None if name == "git" else "/bin"
    )

    ok, message = perform_update()

    assert not ok  # nosec B101
    assert "git is required" in message  # nosec B101


def test_stream_collects_output_and_the_exit_code():
    script = "import sys; print('hello'); sys.exit(2)"
    lines = []

    code, output = updater._stream(
        [sys.executable, "-c", script], lines.append
    )

    assert code == 2  # nosec B101
    assert lines == ["hello"]  # nosec B101
    assert output == "hello"  # nosec B101


def _fake_windows(monkeypatch):
    """A machine where flash cannot replace its own running files."""

    _fake_tools(monkeypatch)
    monkeypatch.setattr(updater.os, "name", "nt")
    scheduled = []
    monkeypatch.setattr(updater, "_detached", scheduled.append)

    return scheduled


def test_perform_update_on_windows_defers_the_install(monkeypatch):
    scheduled = _fake_windows(monkeypatch)
    commands = _record_commands(monkeypatch)

    ok, message = perform_update()

    assert ok  # nosec B101
    # The clone happens now; the install cannot, so it is handed off.
    assert commands == [["git", "clone"]]  # nosec B101
    assert len(scheduled) == 1  # nosec B101
    assert "quit" in message  # nosec B101


def test_windows_handoff_waits_for_flash_then_installs(monkeypatch):
    scheduled = _fake_windows(monkeypatch)
    _record_commands(monkeypatch)

    perform_update()

    script = scheduled[0][-1]

    assert str(updater.os.getpid()) in script  # nosec B101
    assert "Wait-Process" in script  # nosec B101
    # The launcher that started this python outlives it and holds the
    # same files open, so waiting on this pid alone is not enough.
    assert "Get-Process -Name flash" in script  # nosec B101
    assert "install --force" in script  # nosec B101
    # The clone is the deferred install's input, so it has to survive
    # this process and be cleaned up by the handoff instead.
    assert "Remove-Item" in script  # nosec B101


def test_perform_update_on_windows_keeps_the_clone(monkeypatch):
    _fake_windows(monkeypatch)
    _record_commands(monkeypatch)
    removed = []
    monkeypatch.setattr(
        updater.shutil, "rmtree", lambda path, **_kw: removed.append(path)
    )

    perform_update()

    assert removed == []  # nosec B101


def test_perform_update_on_windows_needs_powershell(monkeypatch):
    _fake_windows(monkeypatch)
    _record_commands(monkeypatch)
    monkeypatch.setattr(
        updater.shutil,
        "which",
        lambda name, **_kw: (
            None if name in ("powershell", "pwsh") else f"/bin/{name}"
        ),
    )

    ok, message = perform_update()

    assert not ok  # nosec B101
    assert "PowerShell" in message  # nosec B101
    assert "install.ps1" in message  # nosec B101


def test_quoted_escapes_a_path_with_a_quote_in_it():
    assert updater._quoted(r"C:\it's here") == r"'C:\it''s here'"  # nosec B101


def test_runpip_passes_install_straight_to_pip():
    # `pipx runpip <venv> ...` forwards its arguments to pip, so a `pip`
    # in front of `install` reaches pip as a subcommand it does not
    # have: `ERROR: unknown command "pip"`. install.sh shipped that for
    # a while and printed a voice failure on every single install.
    inject, runpip = updater._voice_commands()

    assert runpip[:4] == ["pipx", "runpip", "flash", "install"]  # nosec B101
    assert "pip" not in runpip[3:]  # nosec B101
    assert inject[:3] == ["pipx", "inject", "flash"]  # nosec B101


def test_voice_commands_cover_every_voice_package():
    for command in updater._voice_commands():
        for package in updater.VOICE_PACKAGES:
            assert package in command  # nosec B101


def test_voice_reinstall_is_forced_not_just_injected():
    # `inject` leaves a package that is already in the venv at whatever
    # version it was, so without this the update never moves one.
    _inject, runpip = updater._voice_commands()

    assert "--upgrade" in runpip  # nosec B101
    assert "--force-reinstall" in runpip  # nosec B101


def test_perform_update_puts_the_voice_packages_back(monkeypatch):
    # `pipx install --force` rebuilds the venv, so every injected
    # package is gone by the time the update finishes.
    _fake_posix(monkeypatch)
    ran = []

    def stream(command, on_output=None):
        ran.append(command)
        return 0, ""

    monkeypatch.setattr(updater, "_stream", stream)

    ok, message = perform_update()

    assert ok  # nosec B101
    assert ran[-2:] == updater._voice_commands()  # nosec B101
    assert "voice" not in message.lower()  # nosec B101


def test_perform_update_survives_a_voice_failure(monkeypatch):
    # Voice is optional. A working update never gets reported as a
    # failure because a microphone package would not build.
    _fake_posix(monkeypatch)

    def stream(command, on_output=None):
        if command[:2] == ["pipx", "inject"]:
            return 1, "could not build wheel for piper-tts"

        return 0, ""

    monkeypatch.setattr(updater, "_stream", stream)

    ok, message = perform_update()

    assert ok  # nosec B101
    assert "Restart flash" in message  # nosec B101
    assert "voice mode stays unavailable" in message.lower()  # nosec B101


def test_perform_update_stops_at_the_inject_that_failed(monkeypatch):
    _fake_posix(monkeypatch)
    ran = []

    def stream(command, on_output=None):
        ran.append(command[:2])
        return (1, "boom") if command[:2] == ["pipx", "inject"] else (0, "")

    monkeypatch.setattr(updater, "_stream", stream)

    perform_update()

    assert ["pipx", "runpip"] not in ran  # nosec B101


def test_windows_handoff_puts_the_voice_packages_back(monkeypatch):
    scheduled = _fake_windows(monkeypatch)
    _record_commands(monkeypatch)

    perform_update()

    script = scheduled[0][-1]

    forced = "runpip flash install --upgrade --force-reinstall"

    assert "inject flash" in script  # nosec B101
    assert forced in script  # nosec B101
    for package in updater.VOICE_PACKAGES:
        assert package in script  # nosec B101


def test_windows_handoff_only_restores_voice_after_a_good_install(
    monkeypatch,
):
    # A failed install leaves no venv to inject into, and the voice
    # step's own exit code must not overwrite the one the user is shown.
    scheduled = _fake_windows(monkeypatch)
    _record_commands(monkeypatch)

    perform_update()

    script = scheduled[0][-1]

    assert script.index("$code = $LASTEXITCODE") < script.index(  # nosec B101
        "inject flash"
    )
    assert "if ($code -eq 0) {" in script  # nosec B101


def test_an_update_keeps_to_the_branch_it_was_installed_from(
    monkeypatch, tmp_path
):
    monkeypatch.setattr(updater, "INSTALLED", tmp_path / "install.json")
    updater.record("dev", "abc123")
    assert updater.installed() == {"branch": "dev",
                                   "commit": "abc123"}  # nosec B101
    _fake_posix(monkeypatch)
    cloned = []

    def stream(command, on_output=None):
        cloned.append(command)
        return 0, "fine"

    monkeypatch.setattr(updater, "_stream", stream)
    monkeypatch.setattr(updater, "_cloned_commit", lambda _folder: "def456")
    ok, _ = perform_update()
    assert ok  # nosec B101
    assert cloned[0][:6] == ["git", "clone", "--depth", "1", "--branch",
                             "dev"]  # nosec B101
    assert updater.installed() == {"branch": "dev",
                                   "commit": "def456"}  # nosec B101


def test_nothing_recorded_is_the_released_branch(monkeypatch, tmp_path):
    monkeypatch.setattr(updater, "INSTALLED", tmp_path / "missing.json")
    assert updater.installed()["branch"] == "main"  # nosec B101
    (tmp_path / "bom.json").write_bytes(b'\xef\xbb\xbf{"branch": "dev", '
                                        b'"commit": "x"}')
    monkeypatch.setattr(updater, "INSTALLED", tmp_path / "bom.json")
    assert updater.installed()["branch"] == "dev"  # nosec B101 -- as Windows PowerShell writes it


def test_a_fresh_clones_commit_is_read_from_its_files(tmp_path):
    git = tmp_path / ".git"
    (git / "refs" / "heads").mkdir(parents=True)
    (git / "HEAD").write_text("ref: refs/heads/dev\n")
    (git / "packed-refs").write_text("# pack-refs\n1234abcd refs/heads/dev\n")
    assert updater._cloned_commit(str(tmp_path)) == "1234abcd"  # nosec B101
    (git / "refs" / "heads" / "dev").write_text("5678ef\n")
    assert updater._cloned_commit(str(tmp_path)) == "5678ef"  # nosec B101


def test_an_update_makes_the_flash_app_again_with_the_new_flash(
        monkeypatch, tmp_path):
    """The Mac app is a build of the launcher of the Flash that made it,
    running that Flash: an update makes it again with the one it just
    installed, so the app runs the new code (and a fixed app) at once."""

    from flash import launcher

    app = tmp_path / "Flash.app"
    app.mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    flash = bin_dir / ("flash.exe" if os.name == "nt" else "flash")
    flash.write_text("", encoding="utf-8")
    monkeypatch.setattr(launcher, "place", lambda: app)
    ran = []

    class Done:
        returncode = 0
        stdout = str(bin_dir) + "\n"

    def run(argv, **_kw):
        ran.append(argv)
        return Done()

    monkeypatch.setattr(updater.subprocess, "run", run)
    steps = []

    assert updater._remake_app("/bin/pipx", steps.append)  # nosec B101
    assert ran[-1] == [str(flash), "--shortcut"]  # nosec B101
    assert steps == ["Updating the Flash app"]  # nosec B101

    # No app (never made, or taken away): none is made.
    app.rmdir()
    ran.clear()
    assert not updater._remake_app("/bin/pipx")  # nosec B101
    assert not ran  # nosec B101


# Dev builds -------------------------------------------------------------


def test_dev_builds_starts_on_for_a_flash_installed_from_dev():
    assert updater.dev_builds() is False  # nosec B101
    assert updater.channel() == "main"  # nosec B101
    updater.record("dev", "abc")
    assert updater.dev_builds() is True  # nosec B101
    assert updater.channel() == "dev"  # nosec B101


def test_the_dev_builds_setting_wins_over_where_flash_came_from(
    monkeypatch, tmp_path
):
    from flash import paths

    env = tmp_path / "flash.env"
    monkeypatch.setattr(paths, "ENV_PATH", str(env))
    updater.record("dev", "abc")
    updater.set_dev_builds(False)
    assert updater.channel() == "main"  # nosec B101
    assert f"{updater.DEV_SETTING}=0" in env.read_text()  # nosec B101
    updater.record("main", "")
    updater.set_dev_builds(True)
    assert updater.channel() == "dev"  # nosec B101
    assert f"{updater.DEV_SETTING}=1" in env.read_text()  # nosec B101


def test_an_update_follows_dev_builds_not_the_installed_branch(monkeypatch):
    monkeypatch.setenv(updater.DEV_SETTING, "1")
    _fake_posix(monkeypatch)
    cloned = []

    def stream(command, on_output=None):
        cloned.append(command)
        return 0, ""

    monkeypatch.setattr(updater, "_stream", stream)
    monkeypatch.setattr(updater, "_cloned_commit", lambda _f: "f" * 40)
    ok, message = perform_update()
    assert ok  # nosec B101
    assert cloned[0][5] == "dev"  # nosec B101
    assert "dev fffffff" in message  # nosec B101
    assert "everywhere on this computer" in message  # nosec B101
    assert updater.installed()["branch"] == "dev"  # nosec B101


def test_status_on_releases(monkeypatch):
    monkeypatch.setattr(updater, "fetch_latest_version", lambda: "99.0.0")
    found = updater.status("main")
    assert found["ok"] and found["available"]  # nosec B101
    assert found["label"] == "v99.0.0"  # nosec B101
    monkeypatch.setattr(updater, "fetch_latest_version", lambda: __version__)
    assert updater.status("main")["available"] is False  # nosec B101
    monkeypatch.setattr(updater, "fetch_latest_version", lambda: None)
    assert updater.status("main")["ok"] is False  # nosec B101


def test_status_on_dev_compares_commits(monkeypatch):
    updater.record("dev", "a" * 40)
    monkeypatch.setattr(updater, "remote_commit", lambda branch: "a" * 40)
    assert updater.status("dev")["available"] is False  # nosec B101
    monkeypatch.setattr(updater, "remote_commit", lambda branch: "b" * 40)
    found = updater.status("dev")
    assert found["available"] and not found["switching"]  # nosec B101
    assert found["label"] == "dev bbbbbbb"  # nosec B101


def test_switching_channel_is_always_something_to_install(monkeypatch):
    # Installed from main, Dev builds just switched on: the same commit
    # number or not, dev is something else to install.
    updater.record("main", "a" * 40)
    monkeypatch.setattr(updater, "remote_commit", lambda branch: "a" * 40)
    found = updater.status("dev")
    assert found["available"] and found["switching"]  # nosec B101
    # And back: on dev, releases is something else, even at this version.
    updater.record("dev", "a" * 40)
    monkeypatch.setattr(updater, "fetch_latest_version", lambda: __version__)
    found = updater.status("main")
    assert found["available"] and found["switching"]  # nosec B101


def test_check_for_update_on_dev_asks_the_api_quickly(monkeypatch):
    monkeypatch.setenv(updater.DEV_SETTING, "1")
    updater.record("dev", "a" * 40)
    monkeypatch.setattr(updater, "_api_commit", lambda branch: "a" * 40)
    assert check_for_update() is None  # nosec B101
    monkeypatch.setattr(updater, "_api_commit", lambda branch: "c" * 40)
    assert check_for_update() == "dev ccccccc"  # nosec B101


def test_remote_commit_falls_back_to_the_api_without_git(monkeypatch):
    monkeypatch.setattr(updater, "_which", lambda name: None)
    monkeypatch.setattr(updater, "_api_commit", lambda branch: "e" * 40)
    assert updater.remote_commit("dev") == "e" * 40  # nosec B101


# The global install, from anywhere ---------------------------------------


def test_pipx_off_path_is_still_found(monkeypatch, tmp_path):
    # An app opened outside a terminal starts with a bare PATH: no
    # ~/.local/bin, no /opt. The update still has to reach pipx.
    monkeypatch.setattr(updater.os, "name", "posix")
    monkeypatch.setattr(updater.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(updater.shutil, "which", lambda name, **_kw: None)
    pipx = tmp_path / ".local" / "bin" / "pipx"
    pipx.parent.mkdir(parents=True)
    pipx.write_text("#!/bin/sh\n")
    pipx.chmod(0o755)
    assert updater.pipx_command() == [str(pipx)]  # nosec B101


def test_no_pipx_anywhere_is_none(monkeypatch, tmp_path):
    monkeypatch.setattr(updater.os, "name", "posix")
    monkeypatch.setattr(updater.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(updater, "_bin_dirs", lambda: [str(tmp_path)])
    monkeypatch.setattr(updater.shutil, "which", lambda name, **_kw: None)
    assert updater.pipx_command() is None  # nosec B101


def test_an_update_uses_the_pipx_it_found(monkeypatch):
    _fake_posix(monkeypatch)
    monkeypatch.setattr(updater, "pipx_command",
                        lambda: ["/opt/tools/bin/pipx"])
    ran = []

    def stream(command, on_output=None):
        ran.append(command)
        return 0, ""

    monkeypatch.setattr(updater, "_stream", stream)
    ok, _ = perform_update()
    assert ok  # nosec B101
    assert ran[1][:3] == ["/opt/tools/bin/pipx", "install",
                          "--force"]  # nosec B101
    assert ran[2][:2] == ["/opt/tools/bin/pipx", "inject"]  # nosec B101


def test_windows_handoff_runs_the_pipx_it_found(monkeypatch):
    scheduled = _fake_windows(monkeypatch)
    _record_commands(monkeypatch)
    monkeypatch.setattr(updater, "pipx_command",
                        lambda: [r"C:\Py\python.exe", "-m", "pipx"])
    perform_update()
    script = scheduled[0][-1]
    assert r"& 'C:\Py\python.exe' '-m' 'pipx' install --force" in script  # nosec B101


def test_children_see_the_usual_tool_folders(monkeypatch, tmp_path):
    folder = tmp_path / "bin"
    folder.mkdir()
    monkeypatch.setattr(updater, "_bin_dirs", lambda: [str(folder)])
    monkeypatch.setenv("PATH", "/usr/bin")
    assert updater._child_env()["PATH"].split(updater.os.pathsep) == [  # nosec B101
        "/usr/bin", str(folder)]


def test_a_restart_after_an_update_opens_the_global_flash(
    monkeypatch, tmp_path
):
    venv = tmp_path / "venvs" / "flash"
    (venv / "bin").mkdir(parents=True)
    (venv / "bin" / "flash").write_text("#!/bin/sh\n")
    monkeypatch.setattr(updater.os, "name", "posix")
    monkeypatch.setattr(updater, "_pipx_venvs", lambda: [tmp_path / "venvs"])
    # Run from a clone: another prefix than the global venv.
    monkeypatch.setattr(updater.sys, "prefix", str(tmp_path / "clone"))
    assert updater.running_globally() is False  # nosec B101
    assert updater.restart_command() == [  # nosec B101
        str(venv / "bin" / "flash")]
    # The global Flash itself restarts as it always has.
    monkeypatch.setattr(updater.sys, "prefix", str(venv))
    assert updater.restart_command()[1:] == ["-m", "flash"]  # nosec B101


def test_no_global_flash_restarts_this_one(monkeypatch, tmp_path):
    monkeypatch.setattr(updater, "_pipx_venvs", lambda: [tmp_path])
    assert updater.running_globally() is True  # nosec B101
    assert updater.restart_command()[1:] == ["-m", "flash"]  # nosec B101


def test_flash_app_update_retries_github_dns_with_another_git(monkeypatch):
    _fake_posix(monkeypatch)
    monkeypatch.setattr(updater.macapp, "inside", lambda: True)
    dirs = iter(("/tmp/flash-first", "/tmp/flash-retry"))  # nosec B108
    monkeypatch.setattr(updater.tempfile, "mkdtemp", lambda **_: next(dirs))
    commands = []
    monkeypatch.setattr(updater.shutil, "which", lambda name, **_: (
        name if name.startswith("/") else f"/opt/homebrew/bin/{name}"
    ))

    def stream(cmd, _output=None):
        commands.append(cmd)
        if cmd[0] == "git":
            return 128, "fatal: Could not resolve host: github.com"
        return 0, ""

    monkeypatch.setattr(updater, "_stream", stream)
    progress = []
    ok, _ = perform_update(branch="dev", on_output=progress.append)

    assert ok  # nosec B101
    first, retry, install = commands[:3]
    assert retry[0] == "/usr/bin/git"  # nosec B101
    assert retry[1:-1] == first[1:-1]  # nosec B101
    assert "dev" in retry and retry[-1] != first[-1]  # nosec B101
    assert install[-1] == retry[-1]  # nosec B101
    assert "Retrying" in progress[0]  # nosec B101


@pytest.mark.parametrize("inside,output,retries", [
    (False, "Could not resolve host: github.com", 0),
    (True, "Could not resolve proxy: proxy.example", 0),
    (True, "SSL certificate problem", 0),
    (True, "Authentication failed", 0),
    (True, "Could not resolve host: github.com", 1),
])
def test_update_fallback_is_specific_to_desktop_github_dns(
    monkeypatch, inside, output, retries,
):
    _fake_posix(monkeypatch)
    monkeypatch.setattr(updater.macapp, "inside", lambda: inside)
    monkeypatch.setattr(
        updater.macapp, "alternate_git", lambda _: iter(("/usr/bin/git",))
    )
    commands = []

    def stream(cmd, _output=None):
        commands.append(cmd)
        return 128, output

    monkeypatch.setattr(updater, "_stream", stream)
    ok, message = perform_update(branch="dev")

    assert not ok and output in message  # nosec B101
    assert len(commands) == 1 + retries  # nosec B101
    assert ("Terminal" in message) == bool(retries)  # nosec B101


def test_before_install_can_discard_download_without_touching_pipx(
        monkeypatch, tmp_path):
    _fake_posix(monkeypatch)
    ran = _record_commands(monkeypatch)
    checked = []
    monkeypatch.setattr(updater, "_cloned_commit", lambda folder: "a" * 40)
    target = updater.InstallTarget(
        "pipx", tmp_path / "pipx" / "venvs" / "flash",
        tmp_path / "pipx" / "venvs" / "flash" / "lib" / "flash",
        sys.executable)
    monkeypatch.setattr(updater, "current_installation", lambda: target)
    monkeypatch.setattr(updater, "_owned_writable", lambda path: True)

    def not_yet(branch, commit):
        checked.append((branch, commit))
        return False

    ok, message = perform_update(branch="dev", before_install=not_yet)
    assert not ok  # nosec B101
    assert ran == [["git", "clone"]]  # nosec B101
    assert checked == [("dev", "a" * 40)]  # nosec B101
    assert "no install was started" in message  # nosec B101
