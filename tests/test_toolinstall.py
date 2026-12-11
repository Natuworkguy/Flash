# pylint: disable=C0114,C0116
"""Installing and upgrading Ollama and Docker from Settings."""

import time

import pytest

from flash import installer, toolinstall


def _which(*present):
    return lambda name: f"/usr/bin/{name}" if name in present else None


def _brew_has(*installed):
    """brew's answer to whether it installed a cask or formula: only
    INSTALLED, as "cask:name" or "formula:name"."""

    return lambda brew, cask, name: \
        f"{'cask' if cask else 'formula'}:{name}" in installed


def test_ollama_on_a_mac_with_homebrew():
    assert toolinstall.steps("ollama", "install", "Darwin",
                             _which("brew"), has=_brew_has()) == [
        ["/usr/bin/brew", "install", "ollama"]]
    assert toolinstall.steps("ollama", "upgrade", "Darwin",
                             _which("brew"),
                             has=_brew_has("formula:ollama")) == [
        ["/usr/bin/brew", "upgrade", "ollama"]]


def test_a_docker_brew_installed_upgrades_with_brew():
    assert toolinstall.steps("docker", "upgrade", "Darwin",
                             _which("brew"),
                             has=_brew_has("cask:docker-desktop")) == [
        ["/usr/bin/brew", "upgrade", "--cask", "docker-desktop"]]
    assert toolinstall.steps("docker", "upgrade", "Darwin",
                             _which("brew"),
                             has=_brew_has("cask:docker")) == [
        ["/usr/bin/brew", "upgrade", "--cask", "docker"]]


def test_a_docker_downloaded_from_its_maker_upgrades_as_the_app():
    # brew is here but did not install Docker: brew's upgrade would say
    # it is not installed. The app is replaced with the newest one.
    [step] = toolinstall.steps("docker", "upgrade", "Darwin",
                               _which("brew"), machine="arm64",
                               has=_brew_has())
    assert step[:2] == ["/bin/sh", "-c"]
    assert "/arm64/Docker.dmg" in step[2]
    assert "brew" not in step[2]
    # The one there is quit, and moved aside before the new one goes in,
    # and put back if the new one cannot.
    assert step[2].index("quit app") < step[2].index('"$t/old.app"')
    assert 'mv "$t/old.app" "/Applications/Docker.app"' in step[2]


def test_an_ollama_app_from_its_maker_upgrades_as_the_app():
    [step] = toolinstall.steps("ollama", "upgrade", "Darwin",
                               _which("brew"), has=_brew_has())
    assert toolinstall.OLLAMA_MAC_ZIP in step[2]
    assert "brew" not in step[2]


def test_brews_own_noise_is_off_and_a_failed_upgrade_says_it_is_kept():
    env = toolinstall.env()
    assert env["HOMEBREW_NO_AUTO_UPDATE"] == "1"
    assert env["HOMEBREW_NO_ENV_HINTS"] == "1"
    worked, failed = toolinstall.outcome("docker", "upgrade")
    assert worked == "Upgraded Docker."
    assert "still installed" in failed
    assert "Not installed" not in failed


def test_the_app_swap_keeps_the_old_one_if_the_new_cannot_go_in(
        tmp_path):
    import os
    import subprocess  # nosec B404

    apps = tmp_path / "Apps"
    (apps / "Docker.app").mkdir(parents=True)
    (apps / "Docker.app" / "v").write_text("old")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, code in (("osascript", 0), ("open", 0), ("pgrep", 1)):
        (bin_dir / name).write_text(f"#!/bin/sh\nexit {code}\n")
        (bin_dir / name).chmod(0o755)
    swap = toolinstall._swap_in("Docker").replace("/Applications",
                                                  str(apps))
    # No new app to put in: the move fails.
    script = 'set -e; t="$(mktemp -d)"; ' + swap
    done = subprocess.run(  # nosec B603 B607
        ["sh", "-c", script], check=False,
        env={**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}"})
    assert done.returncode != 0
    assert (apps / "Docker.app" / "v").read_text() == "old"


def test_ollama_on_a_mac_without_homebrew_is_the_app():
    [step] = toolinstall.steps("ollama", "install", "Darwin", _which(),
                               has=_brew_has())
    assert step[:2] == ["/bin/sh", "-c"]
    assert toolinstall.OLLAMA_MAC_ZIP in step[2]
    assert "/Applications" in step[2]


def test_docker_on_a_mac_follows_the_chip():
    [step] = toolinstall.steps("docker", "install", "Darwin", _which(),
                               machine="arm64")
    assert "/arm64/Docker.dmg" in step[2]
    [step] = toolinstall.steps("docker", "install", "Darwin", _which(),
                               machine="x86_64")
    assert "/amd64/Docker.dmg" in step[2]
    # Its terms are Docker Desktop's to show when it opens.
    assert "accept-license" not in step[2]


def test_linux_and_windows():
    assert "ollama.com/install.sh" in toolinstall.steps(
        "ollama", "install", "Linux", _which("curl"))[0][2]
    upgrade = toolinstall.steps("docker", "upgrade", "Linux",
                                _which("curl", "apt-get"))
    assert upgrade[-1][:4] == ["sudo", "-n", "apt-get", "install"]
    assert "--only-upgrade" in upgrade[-1]
    assert "sudo -n sh" in toolinstall.steps(
        "docker", "install", "Linux", _which("curl"))[0][2]
    assert toolinstall.steps("docker", "upgrade", "Windows",
                             _which("winget"))[0][:5] == [
        "winget", "upgrade", "-e", "--id", "Docker.DockerDesktop"]


def test_what_cannot_be_done_here_says_so():
    with pytest.raises(installer.InstallError):
        toolinstall.steps("ollama", "install", "Linux", _which())
    with pytest.raises(installer.InstallError):
        toolinstall.steps("docker", "install", "Windows", _which())
    with pytest.raises(installer.InstallError):
        toolinstall.steps("rm", "install", "Linux", _which("curl"))
    with pytest.raises(installer.InstallError):
        toolinstall.steps("ollama", "remove", "Linux", _which("curl"))


def test_an_ollama_that_is_here_only_upgrades():
    with pytest.raises(installer.InstallError, match="upgrade it"):
        toolinstall.check("ollama", "install", _which("ollama"))
    with pytest.raises(installer.InstallError, match="isn't installed"):
        toolinstall.check("docker", "upgrade", _which())
    toolinstall.check("ollama", "upgrade", _which("ollama"))


def test_status_reads_the_version():
    class Said:
        stdout = "Docker version 27.3.1, build ce12230"
        stderr = ""

    shown = toolinstall.status(_which("docker", "curl"),
                               lambda *a, **k: Said())
    docker = next(t for t in shown if t["tool"] == "docker")
    assert docker["installed"] and docker["version"] == "27.3.1"


def test_steps_run_in_the_one_installer():
    heard = []

    class Ran:
        stdout = iter(["fine\n"])

        @staticmethod
        def wait():
            return 0

    done = installer.Installer(heard.append, run=lambda *a, **k: Ran())
    done.run_steps(["Docker"], [["true"]])
    for _ in range(200):
        if not done.running:
            break
        time.sleep(0.01)
    assert done.ok and done.packages == ["Docker"]
    assert heard[-1] == {"state": "done", "ok": True, "packages": ["Docker"]}

    said = []
    again = installer.Installer(said.append, run=lambda *a, **k: Ran())
    Ran.stdout = iter([])
    again.run_steps(["Docker"], [["true"]], env={"HOMEBREW_X": "1"},
                    said=toolinstall.outcome("docker", "upgrade"))
    for _ in range(200):
        if not again.running:
            break
        time.sleep(0.01)
    assert again.lines[-1] == "Upgraded Docker."
    assert said[-1]["said"] == "Upgraded Docker."


def test_docker_sandbox_runs_in_a_fresh_container(tmp_path, monkeypatch):
    from flash import sandbox

    monkeypatch.setattr(sandbox, "image", lambda: "python:3.12-slim")
    args = sandbox.docker_args(str(tmp_path))
    assert args[:3] == ["docker", "run", "--rm"]
    assert "no-new-privileges" in args
    real = str(tmp_path.resolve())
    mounted = [args[i + 1] for i, a in enumerate(args) if a == "-v"]
    # host:container, and a Windows host path has a colon of its own
    assert any(m.rsplit(":", 1)[0] in (str(tmp_path), real) for m in mounted)
    assert args[args.index("-w") + 1].startswith("/")
    assert args[-1] == "python:3.12-slim"


def test_a_windows_folder_is_mounted_where_linux_can_reach_it():
    from pathlib import PurePosixPath, PureWindowsPath

    from flash import sandbox

    assert sandbox._inside(  # pylint: disable=W0212
        PureWindowsPath(r"C:\Users\me\app"), windows=True) == "/c/Users/me/app"
    assert sandbox._inside(  # pylint: disable=W0212
        PurePosixPath("/home/me/app"), windows=False) == "/home/me/app"


def test_a_docker_image_is_one_name():
    from flash import sandbox

    for bad in ("", "two words", "--privileged"):
        with pytest.raises(sandbox.SandboxError):
            sandbox.set_image(bad)
    with pytest.raises(sandbox.SandboxError):
        sandbox.set_backend("vm")
