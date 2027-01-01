"""Update the installed interpreter, not whichever CLI is on PATH."""

import json
import os
import shutil
import subprocess  # nosec B404
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from flash import updater


@pytest.fixture(params=("platform", "fixture-ownership"))
def fake_venv(monkeypatch, tmp_path, request):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(updater.Path, "home", lambda: home)
    monkeypatch.delenv("PIPX_HOME", raising=False)
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    windows = os.name == "nt"
    monkeypatch.setattr(updater.os, "name", "posix")
    if windows or request.param == "fixture-ownership":
        # Simulate ownership of only the disposable POSIX environment, not
        # Windows st_uid/ACLs. Production Windows still uses manual handoff.
        monkeypatch.setattr(
            updater, "_owned_writable",
            lambda path: path.exists() and path.resolve().is_relative_to(
                home.resolve()),
        )
    monkeypatch.setattr(updater, "_pip_available", lambda: True)

    def make(prefix, *, editable=False, metadata=False):
        package = prefix / "lib" / "site-packages" / "flash"
        package.mkdir(parents=True)
        (prefix / "bin").mkdir()
        (prefix / "pyvenv.cfg").write_text("home = /base")
        if metadata:
            (prefix / "pipx_metadata.json").write_text("{}")
        python = prefix / "bin" / "python"
        monkeypatch.setattr(updater.sys, "prefix", str(prefix))
        monkeypatch.setattr(updater.sys, "base_prefix", "/base")
        monkeypatch.setattr(updater.sys, "executable", str(python))
        monkeypatch.setattr(updater, "__file__", str(package / "updater.py"))
        monkeypatch.setattr(
            updater.sysconfig, "get_path", lambda *a: str(package.parent)
        )
        monkeypatch.setattr(
            updater.importlib.metadata,
            "distribution",
            lambda name: SimpleNamespace(
                locate_file=lambda path: package,
                read_text=lambda _name: json.dumps(
                    {
                        "dir_info": {"editable": editable},
                    }
                ),
            ),
        )
        return package

    return home, make


def test_macos_current_pipx_default_is_recognized(fake_venv, monkeypatch):
    home, make = fake_venv
    prefix = home / "Library/Application Support/pipx/venvs/flash"
    make(prefix)
    assert updater.global_venv() == prefix
    assert updater.current_installation().kind == "pipx"
    assert updater.auto_update_reason() == ""
    assert updater.restart_command()[0] == str(prefix / "bin/python")


def test_custom_pipx_home_recognized_without_export(fake_venv):
    home, make = fake_venv
    prefix = home / "custom/venvs/flash"
    make(prefix, metadata=True)
    assert updater.current_installation().kind == "pipx"
    assert updater.auto_update_reason() == ""


def test_venv_and_uv_are_not_hijacked_by_unrelated_pipx(fake_venv):
    home, make = fake_venv
    other = home / ".local/share/pipx/venvs/flash"
    other.mkdir(parents=True)
    prefix = home / "own-venv"
    make(prefix)
    assert updater.current_installation().kind == "virtual environment"
    assert updater.restart_command()[0] == str(prefix / "bin/python")
    (prefix / "uv-receipt.toml").write_text("")
    assert updater.current_installation().kind == "uv tool"


def test_source_and_unowned_installations_are_refused(fake_venv, monkeypatch):
    home, make = fake_venv
    make(home / "editable", editable=True)
    assert updater.current_installation() is None
    assert "Source checkouts" in updater.auto_update_reason()
    make(home / "normal")
    monkeypatch.setattr(updater, "_owned_writable", lambda path: False)
    assert updater.current_installation() is None


def test_user_install_and_external_management(fake_venv, monkeypatch):
    home, make = fake_venv
    prefix = home / "user"
    package = make(prefix)
    monkeypatch.setattr(updater.sys, "base_prefix", str(prefix))
    monkeypatch.setattr(updater.site, "ENABLE_USER_SITE", True)
    monkeypatch.setattr(
        updater.site, "getusersitepackages", lambda: str(package.parent)
    )
    monkeypatch.setattr(updater.site, "getuserbase", lambda: str(prefix))
    standard = home / "stdlib"
    standard.mkdir()
    monkeypatch.setattr(
        updater.sysconfig, "get_path", lambda *_: str(standard)
    )
    target = updater.current_installation()
    assert target.kind == "pip --user"
    assert "--user" in updater._direct_install(target, "/staged")
    (standard / "EXTERNALLY-MANAGED").write_text("")
    assert "externally managed" in updater.auto_update_reason()


def test_windows_requires_manual_handoff(monkeypatch):
    monkeypatch.setattr(updater.os, "name", "nt")
    assert updater.current_installation() is None
    assert "manual installer handoff" in updater.auto_update_reason()


def test_posix_ownership_checks_fail_closed(monkeypatch, tmp_path):
    owned = SimpleNamespace(stat=lambda: SimpleNamespace(st_uid=1000))
    monkeypatch.setattr(updater.os, "access", lambda *_: True)
    monkeypatch.setattr(updater.os, "geteuid", lambda: 1000, raising=False)
    assert updater._owned_writable(owned)
    monkeypatch.setattr(updater.os, "geteuid", lambda: 1001)
    assert not updater._owned_writable(owned)
    monkeypatch.setattr(updater.os, "geteuid", lambda: 0)
    assert not updater._owned_writable(owned)
    monkeypatch.delattr(updater.os, "geteuid")
    assert not updater._owned_writable(tmp_path)


def test_no_target_override_or_system_flag(monkeypatch, tmp_path):
    target = updater.InstallTarget(
        "uv tool", tmp_path, tmp_path, "/own/env/bin/python"
    )
    monkeypatch.setattr(updater, "_which", lambda _: "/tools/uv")
    monkeypatch.setenv("PIP_TARGET", "/another")
    monkeypatch.setenv("UV_SYSTEM_PYTHON", "1")
    monkeypatch.setenv("PIP_BREAK_SYSTEM_PACKAGES", "1")
    monkeypatch.setenv("PIP_DRY_RUN", "1")
    env = updater._direct_env()
    for key in (
        "PIP_TARGET",
        "UV_SYSTEM_PYTHON",
        "PIP_BREAK_SYSTEM_PACKAGES",
        "PIP_DRY_RUN",
    ):
        assert key not in env
    command = updater._direct_install(target, "/staged")
    assert command == [
        "/tools/uv",
        "pip",
        "install",
        "--no-config",
        "--python",
        target.python,
        "--reinstall-package",
        "flash",
        "/staged",
    ]


# Tiny fully local PEP 517 wheel backend. The fixture uses the production
# updater module but no model/audio dependencies; no network or PyPI.
BACKEND = """
from pathlib import Path
from zipfile import ZipFile
def build_wheel(wheel_directory, config_settings=None,
                metadata_directory=None):
    info = "flash-9.9.9.dist-info/"
    name = "flash-9.9.9-py3-none-any.whl"
    with ZipFile(Path(wheel_directory) / name, "w") as z:
        for p in Path("flash").glob("*.py"):
            z.write(p, str(p))
        z.writestr(info + "METADATA", "Metadata-Version: 2.1\\n"
                   "Name: flash\\nVersion: 9.9.9\\n")
        z.writestr(info + "WHEEL", "Wheel-Version: 1.0\\n"
                   "Root-Is-Purelib: true\\nTag: py3-none-any\\n")
        z.writestr(info + "entry_points.txt", "[console_scripts]\\n"
                   "flash = flash.marker:main\\n")
        z.writestr(info + "RECORD",
                   "".join(f"{p},,\\n" for p in z.namelist())
                   + info + "RECORD,,\\n")
    return name
"""


def make_fixture(path, marker):
    pkg = path / "flash"
    pkg.mkdir(parents=True)
    root = Path(updater.__file__).parent
    shutil.copy(root / "updater.py", pkg / "updater.py")
    shutil.copy(root / "version.py", pkg / "version.py")
    for mod in ("__init__", "githubget", "macapp", "netenv"):
        (pkg / f"{mod}.py").write_text("")
    (pkg / "marker.py").write_text(
        f"VALUE = {marker!r}\ndef main(): print(VALUE)\n"
    )
    (path / "fixture_build.py").write_text(BACKEND)
    (path / "pyproject.toml").write_text(
        '[build-system]\nrequires = []\nbuild-backend = "fixture_build"\n'
        'backend-path = ["."]\n[project]\nname = "flash"\nversion = "9.9.9"\n'
    )


def run(cmd, *, env, cwd, timeout=60):
    return subprocess.run(  # nosec B603
        cmd,
        env=env,
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


@pytest.mark.skipif(os.name == "nt", reason="posix in-place updater")
@pytest.mark.parametrize("manager", ["pip", "uv", "user", "pipx"])
def test_real_same_version_update_in_isolated_install(manager, tmp_path):
    """Actual package manager installs both copies, no paid/network request."""

    if getattr(os, "geteuid", lambda: 0)() == 0:
        pytest.skip("requires a non-root isolated test environment")
    old = tmp_path / "old"
    new = tmp_path / "new"
    make_fixture(old, "before")
    make_fixture(new, "after")
    (new / ".git").mkdir()
    (new / ".git/HEAD").write_text("a" * 40)
    env = updater._direct_env()
    env["PIP_NO_INDEX"] = "1"
    env["UV_OFFLINE"] = "1"
    env["PIP_DISABLE_PIP_VERSION_CHECK"] = "1"
    if manager == "uv":
        uv = shutil.which("uv")
        if not uv:
            pytest.skip("uv not installed")
        env["UV_TOOL_DIR"] = str(tmp_path / "tools")
        env["UV_TOOL_BIN_DIR"] = str(tmp_path / "commands")
        created = run(
            [
                uv,
                "tool",
                "install",
                "--offline",
                "--from",
                str(old),
                "--python",
                sys.executable,
                "flash",
            ],
            env=env,
            cwd=tmp_path,
        )
        assert created.returncode == 0, created.stderr
        python = str(tmp_path / "tools/flash/bin/python")
        expected = "uv tool"
    elif manager == "user":
        python = sys._base_executable
        env["PYTHONUSERBASE"] = str(tmp_path / "userbase")
        install = run(
            [python, "-m", "pip", "install", "--user", str(old)],
            env=env,
            cwd=tmp_path,
        )
        if "externally-managed-environment" in install.stderr:
            pytest.skip("base Python externally managed")
        if "No module named pip" in install.stderr:
            pytest.skip("base Python without pip")
        assert install.returncode == 0, install.stderr
        expected = "pip --user"
    else:
        if manager == "pipx":
            env["HOME"] = str(tmp_path / "home")
            env.pop("PIPX_HOME", None)
            env.pop("XDG_DATA_HOME", None)
            venv = (tmp_path / "home/Library/Application Support"
                    / "pipx/venvs/flash")
        else:
            venv = tmp_path / "env"
        created = run(
            [sys.executable, "-m", "venv", str(venv)], env=env, cwd=tmp_path
        )
        if created.returncode:
            pytest.skip("ensurepip unavailable")
        python = str(venv / "bin/python")
        install = run(
            [python, "-m", "pip", "install", str(old)], env=env, cwd=tmp_path
        )
        assert install.returncode == 0, install.stderr
        expected = ("pipx" if manager == "pipx"
                    else "virtual environment")

    script = """
import shutil, sys
from pathlib import Path
from flash import updater, marker
assert marker.VALUE == "before"
target = updater.current_installation()
assert target.kind == sys.argv[1], target
assert updater.auto_update_reason() == "", updater.auto_update_reason()
if target.kind == "pipx":
    # The app may have pipx's installed environment but no pipx program
    # on its PATH. Never create or modify a second copy in the fixture.
    updater.pipx_command = lambda: None
real = updater._stream
calls = []
def stream(command, on_output=None, env=None):
    calls.append(command)
    if command[0] == "git":
        shutil.copytree(sys.argv[2], command[-1], dirs_exist_ok=True)
        return 0, "fixture downloaded"
    return real(command, on_output, env)
updater._stream = stream
updater.INSTALLED = Path(sys.argv[3])
def gate(branch, commit):
    assert branch == "dev" and commit == "a"*40
    assert len(calls) == 1
    return True
ok, msg = updater.perform_update(branch="dev", before_install=gate)
assert ok, msg
assert len(calls) == 2, calls
assert updater.installed()["commit"] == "a"*40
assert updater.restart_command()[0] == sys.executable
print(msg)
"""
    result = run(
        [
            python,
            "-c",
            script,
            expected,
            str(new),
            str(tmp_path / "record.json"),
        ],
        env=env,
        cwd=tmp_path,
    )
    assert result.returncode == 0, result.stderr + result.stdout
    result = run(
        [python, "-c", "from flash.marker import VALUE; print(VALUE)"],
        env=env,
        cwd=tmp_path,
    )
    assert result.returncode == 0 and result.stdout.strip() == "after"


def test_changed_installation_while_waiting_never_installs(
    monkeypatch, tmp_path
):
    target = updater.InstallTarget(
        "virtual environment", tmp_path, tmp_path, sys.executable
    )
    actual = [target]
    monkeypatch.setattr(updater, "current_installation", lambda: actual[0])
    monkeypatch.setattr(updater, "installation_reason", lambda _: "")
    monkeypatch.setattr(updater, "_pip_available", lambda: True)
    monkeypatch.setattr(
        updater,
        "_which",
        lambda name: "/usr/bin/git" if name == "git" else None,
    )
    ran = []

    def stream(cmd, on_output=None, env=None):
        ran.append(cmd)
        return 0, "fixture downloaded"

    monkeypatch.setattr(updater, "_stream", stream)
    monkeypatch.setattr(updater, "_cloned_commit", lambda _: "a" * 40)

    def gate(branch, commit):
        assert branch == "dev" and commit == "a" * 40
        actual[0] = None
        return True

    ok, why = updater.perform_update(branch="dev", before_install=gate)
    assert not ok and "installation changed" in why
    assert len(ran) == 1 and ran[0][1] == "clone"
