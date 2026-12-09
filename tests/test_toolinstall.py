# pylint: disable=C0114,C0116
"""Installing and upgrading Ollama and Docker from Settings."""

import pytest

from flash import installer, toolinstall


def _which(*present):
    return lambda name: f"/usr/bin/{name}" if name in present else None


def test_ollama_on_a_mac_with_homebrew():
    assert toolinstall.steps("ollama", "install", "Darwin",
                             _which("brew")) == [
        ["/usr/bin/brew", "install", "ollama"]]
    assert toolinstall.steps("ollama", "upgrade", "Darwin",
                             _which("brew")) == [
        ["/usr/bin/brew", "upgrade", "ollama"]]


def test_ollama_on_a_mac_without_homebrew_is_the_app():
    [step] = toolinstall.steps("ollama", "install", "Darwin", _which())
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
        import time
        time.sleep(0.01)
    assert done.ok and done.packages == ["Docker"]
    assert heard[-1] == {"state": "done", "ok": True, "packages": ["Docker"]}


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
