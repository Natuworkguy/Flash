# pylint: disable=C0114,C0116
"""Installing, upgrading and removing Ollama, llama.cpp and Docker."""

import os
import time
from pathlib import PurePosixPath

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
                             _which("brew"), has=_brew_has())[0] == [
        "/usr/bin/brew", "install", "ollama"]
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
        "ollama", "install", "Linux", _which("curl"))[0][4]
    [upgrade] = toolinstall.steps("docker", "upgrade", "Linux",
                                  _which("curl", "apt-get"))
    assert "apt-get install --only-upgrade" in upgrade[4]
    [install] = toolinstall.steps("docker", "install", "Linux",
                                  _which("curl"))
    # As root, without ever waiting at a password prompt nobody sees, and
    # with what to run in a terminal when it can't be asked for.
    assert "get.docker.com" in install[4] and "sudo -n" in install[2]
    assert install[5] == "flash setup docker"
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
        toolinstall.steps("ollama", "melt", "Linux", _which("curl"))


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
    from pathlib import PureWindowsPath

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


# --- Removing ------------------------------------------------------------


def _says(answers):
    """subprocess.run for the questions find_copy asks: ANSWERS maps a
    command's start to what it prints; anything else fails."""

    from types import SimpleNamespace

    def run(command, **_kw):
        line = " ".join(command)
        for start, said in answers.items():
            if line.startswith(start):
                return SimpleNamespace(returncode=0, stdout=said, stderr="")
        return SimpleNamespace(returncode=1, stdout="", stderr="no")

    return run


@pytest.fixture(name="home")
def _home(monkeypatch, tmp_path):
    """A home of its own, with models Ollama and llama.cpp downloaded,
    and one the person put there."""

    home = tmp_path / "home"
    models = home / ".ollama" / "models"
    for part in ("blobs", "manifests"):
        (models / part).mkdir(parents=True)
        (models / part / "x").write_text("12345")
    (models / "notes.txt").write_text("mine")
    cache = home / ".cache" / "llama.cpp"
    cache.mkdir(parents=True)
    (cache / "a.gguf").write_text("model")
    (cache / "a.gguf.json").write_text("{}")
    (cache / "mine.txt").write_text("mine")
    monkeypatch.setattr(toolinstall.Path, "home", lambda: home)
    monkeypatch.setattr(toolinstall.paths, "FLASH_DIR", home / ".flash")
    for name in ("OLLAMA_MODELS", "LLAMA_CACHE", "XDG_CACHE_HOME"):
        monkeypatch.delenv(name, raising=False)
    return home


def _paths(monkeypatch, **where):
    """The programs that are here, and where."""

    monkeypatch.setattr(toolinstall, "_command",
                        lambda tool, which: where.get(tool))
    if os.name == "nt":
        # A Mac's or Linux's paths, read here as they are there.
        real = os.path.realpath
        monkeypatch.setattr(
            os.path, "realpath", lambda path, **said: path
            if str(path).startswith("/") else real(path, **said))
        for name in ("DOCKER_DATA", "CONTAINERD_DATA"):
            monkeypatch.setattr(toolinstall, name, PurePosixPath(
                getattr(toolinstall, name).as_posix()))


def test_a_copy_goes_the_way_it_came(monkeypatch, home):
    _paths(monkeypatch, ollama="/opt/homebrew/bin/ollama",
           docker="/Applications/Docker.app/Contents/Resources/bin/docker",
           llamacpp="/opt/homebrew/bin/llama-server")
    brew = _brew_has("formula:ollama", "formula:llama.cpp")

    def mac(tool, data=False):
        return toolinstall.remove_steps(tool, data, "Darwin", _which("brew"),
                                        brew, _says({}))

    stop, gone = mac("ollama")
    assert "services stop ollama" in stop[2]
    assert gone == ["/usr/bin/brew", "uninstall", "ollama"]
    assert mac("llamacpp")[-1] == ["/usr/bin/brew", "uninstall", "llama.cpp"]
    # Docker came from its maker: the app goes to the Trash, not brew.
    [trash] = mac("docker")
    assert ".Trash/Docker" in trash[2] and "rm -rf" not in trash[2]
    # Its data goes only when that was chosen.
    clear, _ = mac("docker", True)
    assert clear[2].startswith("/Applications/Docker.app/Contents/MacOS/"
                               "uninstall")
    assert home.exists()


def test_an_ollama_from_its_installer_on_linux(monkeypatch, home):
    _paths(monkeypatch, ollama="/usr/local/bin/ollama")
    [kept] = toolinstall.remove_steps("ollama", False, "Linux", _which(),
                                      _brew_has(), _says({}))
    assert "rm -f -- /usr/local/bin/ollama" in kept[4]
    assert "/usr/local/lib/ollama" in kept[4]
    assert "blobs" not in kept[4] and "/usr/share/ollama" not in kept[4]
    assert kept[5] == "flash setup ollama --remove"
    _, wipe = toolinstall.remove_steps("ollama", True, "Linux", _which(),
                                       _brew_has(), _says({}))
    said = []
    wipe.do(said.append, None)
    models = home / ".ollama" / "models"
    # Ollama's own two folders, and nothing else beside them.
    assert [p.name for p in models.iterdir()] == ["notes.txt"]


def test_packages_are_removed_without_taking_others(monkeypatch, home):
    _paths(monkeypatch, docker="/usr/bin/docker", ollama="/usr/bin/ollama")
    deb = _says({"dpkg-query -W -f=${db:Status-Status} docker-ce": "installed",
                 "dpkg-query -W -f=${db:Status-Status} containerd.io":
                 "installed",
                 "dpkg-query -W -f=${db:Status-Status} docker.io":
                 "config-files"})
    which = _which("dpkg", "docker")
    [step] = toolinstall.remove_steps("docker", False, "Linux", which,
                                      _brew_has(), deb)
    assert "dpkg --remove docker-ce" in step[4]
    assert "containerd.io" in step[4] and "docker.io" not in step[4]
    assert "/var/lib/docker" not in step[4]
    [step] = toolinstall.remove_steps("docker", True, "Linux", which,
                                      _brew_has(), deb)
    assert "-- /var/lib/docker" in step[4]
    # Kubernetes runs on the same containerd, so there it stays.
    [step] = toolinstall.remove_steps(
        "docker", True, "Linux", _which("dpkg", "kubelet"), _brew_has(), deb)
    assert "containerd" not in step[4]
    [step] = toolinstall.remove_steps(
        "ollama", False, "Linux", _which("pacman"), _brew_has(),
        _says({"pacman -Qoq /usr/bin/ollama": "ollama\n"}))
    assert "pacman -R --noconfirm ollama" in step[4]


def test_a_copy_flash_cant_place_is_left_alone(monkeypatch, home):
    _paths(monkeypatch, ollama="/snap/bin/ollama",
           llamacpp=str(home / "llama.cpp" / "build" / "llama-server"),
           docker="/usr/bin/docker")
    for tool, why in (("ollama", "sudo snap remove ollama"),
                      ("llamacpp", "leaves it alone"),
                      ("docker", "leaves it alone")):
        plan = toolinstall.removal(tool, "Linux", _which(), _brew_has(),
                                   _says({}))
        assert not plan["can"] and why in plan["why"]
        with pytest.raises(installer.InstallError, match=why):
            toolinstall.remove_steps(tool, True, "Linux", _which(),
                                     _brew_has(), _says({}))


def test_what_goes_is_said_first(monkeypatch, home):
    _paths(monkeypatch, ollama="/usr/local/bin/ollama",
           docker="/usr/bin/docker", llamacpp="/usr/bin/llama-server")
    plan = toolinstall.removal("ollama", "Linux", _which(), _brew_has(),
                               _says({}))
    assert plan["can"] and not plan["must"]
    assert plan["data"] == "downloaded models" and plan["size"] == "14 bytes"
    windows = toolinstall.removal(
        "docker", "Windows", _which("winget"), _brew_has(),
        _says({"winget list": "Docker Desktop", "/usr/bin/docker ps":
               "homeassistant\ndb\n"}))
    assert windows["must"]
    assert any("2 running containers" in line for line in windows["also"])


def test_docker_on_windows_needs_a_yes_to_its_data(monkeypatch, home):
    _paths(monkeypatch, docker=r"C:\docker.exe")
    ask = (_which("winget"), _brew_has(), _says({"winget list": "Docker"}))
    with pytest.raises(installer.InstallError, match="always deletes"):
        toolinstall.remove_steps("docker", False, "Windows", *ask)
    [step] = toolinstall.remove_steps("docker", True, "Windows", *ask)
    assert step[:2] == ["winget", "uninstall"]
    # An option uninstall doesn't take would stop it.
    assert "--accept-package-agreements" not in step


@pytest.mark.parametrize("code", [0, 1])
def test_windows_keeps_ollamas_models_through_its_uninstaller(
        monkeypatch, home, code):
    _paths(monkeypatch)
    models = home / ".ollama" / "models"

    def go(command):
        if command[0] == "winget":
            # What its uninstaller deletes is not there to delete.
            assert not models.exists()
        return code if command[0] == "winget" else 0

    said = []
    args = ([], False, said.append, go, lambda _s: None)
    if code:
        with pytest.raises(installer.InstallError):
            toolinstall._windows_ollama(*args)  # pylint: disable=W0212
    else:
        toolinstall._windows_ollama(*args)  # pylint: disable=W0212
    assert (models / "blobs" / "x").read_text() == "12345"
    assert not (home / ".ollama-models-kept").exists()


def test_nothing_is_removed_without_a_yes(monkeypatch, home):
    _paths(monkeypatch, ollama="/usr/local/bin/ollama")
    ran = []
    here = installer.Installer(lambda _e: None,
                               run=lambda *a, **k: ran.append(a))
    with pytest.raises(installer.InstallError, match="needs a yes"):
        toolinstall.start(here, "ollama", "remove")
    assert not ran and not here.running
    monkeypatch.setattr(toolinstall.platform, "system", lambda: "Linux")
    said = []
    assert not toolinstall.in_terminal("ollama", True, True,
                                       lambda q: said.append(q) or False,
                                       said.append)
    assert said[-1] == "Nothing was removed."
    assert home.exists()


def test_a_removal_says_what_is_left(monkeypatch):
    here = {"ollama": "/usr/local/bin/ollama"}
    _paths(monkeypatch)
    ok, said = toolinstall.ending("ollama", kept=True)(True)
    assert ok and said.endswith("models are still here.")
    monkeypatch.setattr(toolinstall, "_command",
                        lambda tool, which: here.get(tool))
    ok, said = toolinstall.ending("ollama")(True)
    assert not ok and "another one is still here" in said
    ok, said = toolinstall.ending("ollama")(False)
    assert not ok and "was not removed" in said


def test_flash_gets_and_removes_its_own_llamacpp(monkeypatch, home):
    import tarfile

    if os.name == "nt":
        pytest.skip("Windows gets it from winget")
    made = home / "made" / "llama-b42"
    made.mkdir(parents=True)
    (made / "llama-server").write_text("#!/bin/sh\necho version: 42 >&2\n")
    (made / "llama-server").chmod(0o755)
    (made / "libllama.so.0").write_text("lib")
    (made / "libllama.so").symlink_to("libllama.so.0")
    monkeypatch.setattr(toolinstall.githubget, "release_file",
                        lambda repo, name: {"tag": "b42", "name": "x",
                                            "size": 0})

    def fetch(_found, dest):
        with tarfile.open(dest, "w:gz") as archive:
            archive.add(made, "llama-b42")

    monkeypatch.setattr(toolinstall.githubget, "fetch_file", fetch)
    monkeypatch.setattr(toolinstall.llamaserver, "PROGRAM_DIRS",
                        (str(home / ".flash" / "programs" / "llama.cpp"),))
    [job] = toolinstall.steps("llamacpp", "install", "Linux", _which(),
                              "x86_64", _brew_has())
    job.do(lambda _line: None, None)
    place = toolinstall.own_llamacpp()
    assert (place / "libllama.so").read_text() == "lib"
    assert toolinstall.version("llamacpp", _which()) is None
    _paths(monkeypatch, llamacpp=str(place / "llama-server"))
    assert toolinstall.version("llamacpp") == "b42"
    *_, gone = toolinstall.remove_steps("llamacpp", False, "Linux", _which(),
                                        _brew_has(), _says({}))
    gone.do(lambda _line: None, None)
    assert not place.exists()
    assert (home / ".cache" / "llama.cpp" / "a.gguf").exists()


def test_a_llamacpp_that_wont_run_here_isnt_put_in(monkeypatch, home):
    import tarfile

    if os.name == "nt":
        pytest.skip("Windows gets it from winget")
    old = toolinstall.own_llamacpp()
    old.mkdir(parents=True)
    (old / "llama-server").write_text("the one that works")
    bad = home / "llama-server"
    bad.write_text("#!/bin/sh\necho no libgomp >&2\nexit 127\n")
    bad.chmod(0o755)
    monkeypatch.setattr(toolinstall.githubget, "release_file",
                        lambda repo, name: {"tag": "b43", "name": "x",
                                            "size": 0})

    def fetch(_found, dest):
        with tarfile.open(dest, "w:gz") as archive:
            archive.add(bad, "llama-b43/llama-server")

    monkeypatch.setattr(toolinstall.githubget, "fetch_file", fetch)
    with pytest.raises(installer.InstallError, match="no libgomp"):
        toolinstall.fetch_llamacpp("x", lambda _line: None)
    assert (old / "llama-server").read_text() == "the one that works"


def test_only_llamacpps_own_downloads_are_deleted(monkeypatch, home):
    _paths(monkeypatch, llamacpp="/usr/bin/brew")
    *_, wipe = toolinstall.remove_steps(
        "llamacpp", True, "Linux", _which("brew"),
        _brew_has("formula:llama.cpp"), _says({}))
    wipe.do(lambda _line: None, None)
    left = [p.name for p in (home / ".cache" / "llama.cpp").iterdir()]
    assert left == ["mine.txt"]


def test_only_the_owner_changes_whats_on_the_computer(monkeypatch):
    from types import SimpleNamespace

    from flash import people, web

    monkeypatch.setattr(people, "enabled", lambda: True)
    monkeypatch.setattr(people, "role_of", lambda who: people.ADMIN)
    monkeypatch.setattr(toolinstall, "status", lambda: [
        {"tool": "docker", "can": ["upgrade", "remove"]}])
    session = SimpleNamespace(installer=None)
    for asked in ({"name": "install-tool", "arg": "docker remove",
                   "sure": True},
                  {"name": "install-tool", "arg": "docker install"},
                  {"name": "tool-removal", "arg": "docker"},
                  {"name": "home-setup", "arg": "install"}):
        with pytest.raises(ValueError, match="Only the owner"):
            web.command(session, asked)
    shown = web.command(session, {"name": "tools"})
    assert shown == {"tools": [{"tool": "docker", "can": []}], "mine": False}


def test_settings_asks_before_each_removal():
    from flash import settings_panel as sp

    class Here:
        served = True
        ran: list = []

        def run(self, body):
            if body["name"] == "tools":
                return {"tools": [{"tool": "docker", "name": "Docker",
                                   "installed": True, "keeps": True,
                                   "data": "containers",
                                   "can": ["install", "upgrade", "remove"]}]}
            self.ran.append(body)
            return {}

    panel = sp.Panel(Here())
    rows = {r.id: r for r in sp._tools(panel)}  # pylint: disable=W0212
    keep = rows["general.tools.docker.remove"]
    wipe = rows["general.tools.docker.remove-all"]
    assert "stay" in keep.confirm and "for good" in wipe.confirm
    keep.write(panel, None)
    wipe.write(panel, None)
    assert [b.get("data", False) for b in Here.ran] == [False, True]
    assert all(b["sure"] for b in Here.ran)


def test_flash_setup_takes_programs():
    from flash import cli

    args = cli.parse_args(["setup", "llama.cpp", "--remove", "--purge"])
    assert args.remove and args.purge
    assert not cli.parse_args(["setup", "docker"]).remove
    for wrong in (["setup", "models", "--remove"], ["doctor", "--remove"],
                  ["setup", "docker", "--purge"]):
        with pytest.raises(SystemExit):
            cli.parse_args(wrong)
