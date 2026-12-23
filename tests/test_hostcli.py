"""The --run CLI leaves a real authenticated server alive after returning."""

import json
import os
import socket
import subprocess
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from flash import cli


def test_run_flags_and_legacy_help(capsys):
    args = cli.parse_args(["--run", "--lan", "--port", "9000"])
    assert args.run and args.lan and args.port == 9000 and not args.web
    old = cli.parse_args(["--web", "--no-open"])
    assert old.web and old.no_open and not old.run
    for bad in (["--run", "--web"], ["--run", "--stop"],
                ["--run", "--port", "-1"], ["--run", "--uri", "flash://open"],
                ["--run", "speech", "status"]):
        with pytest.raises(SystemExit):
            cli.parse_args(bad)
    with pytest.raises(SystemExit):
        cli.parse_args(["--help"])
    help_text = capsys.readouterr().out
    assert "--run" in help_text and "deprecated" in help_text


@pytest.mark.skipif(os.name == "nt", reason="Unix detached process lifecycle")
def test_run_detaches_and_reuses_server(tmp_path):
    root = Path(__file__).resolve().parents[1]
    home = tmp_path / "home"
    shim = tmp_path / "shim"
    home.mkdir()
    shim.mkdir()
    (shim / "sitecustomize.py").write_text("""
from flash import web, launcher, services, providers, extensions
launcher.refresh = lambda: None
services.start = lambda: None
services.stop = lambda: None
providers.every_model = lambda: []
extensions.wanting_network = lambda: []
web._auto_pair_quietly = lambda *args: None
web._player_hooks = lambda *args: None
web.Updates.check_in_background = lambda self: None
web.Session.keep_extensions_updated = lambda self: None
web.Session.state = lambda self, **kw: {"ready": True}
def attach(server, standalone):
    server.session.stop_server = server.shutdown
web._attach = attach
def opened(*args, **kwargs):
    from pathlib import Path
    (Path.home() / "opened-browser").touch()
    raise AssertionError("background host must not open")
web.open_web = opened
web.webbrowser.open = opened
""")
    env = {**os.environ, "HOME": str(home), "FLASH_NO_LOADER": "1",
           "PYTHONPATH": os.pathsep.join([str(shim), str(root)])}
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
                "http_proxy", "https_proxy", "all_proxy"):
        env.pop(key, None)

    def run(*args):
        return subprocess.run([sys.executable, "-m", "flash", *args],
                              env=env, cwd=root, capture_output=True,
                              text=True, timeout=60, check=False)
    path = home / ".flash" / "web" / "running.json"
    with socket.socket() as held:
        held.bind(("127.0.0.1", 0))
        held.listen()
        port = held.getsockname()[1]
        failed = run("--run", "--port", str(port))
        assert failed.returncode == 1, failed.stdout + failed.stderr
        assert "did not start" in failed.stderr
        assert not path.exists()
    try:
        started = run("--run", "--port", str(port))
        assert started.returncode == 0, started.stdout + started.stderr
        assert "running in the background" in started.stdout
        record = json.loads(path.read_text())
        token = parse_qs(urlsplit(record["url"]).query)["token"][0]
        assert token not in started.stdout + started.stderr
        assert record["port"] == port
        # The initiating CLI exited; the authenticated host still serves.
        with httpx.Client(trust_env=False) as client:
            state = client.get(f"http://127.0.0.1:{port}/api/state",
                               headers={"X-Flash-Token": token})
            assert state.json() == {"ready": True}
            denied = client.get(f"http://127.0.0.1:{port}/api/state")
            assert denied.status_code == 403
        again = run("--run")
        assert again.returncode == 0 and "already running" in again.stdout
        assert json.loads(path.read_text())["pid"] == record["pid"]
        different = run("--run", "--port", str(port % 65535 + 1))
        assert different.returncode == 1
        assert "already running" in different.stderr
        lan = run("--run", "--lan")
        assert lan.returncode == 1 and "already running locally" in lan.stderr
        assert not (home / "opened-browser").exists()
        assert (path.parent / "background.log").stat().st_mode & 0o777 == 0o600
        links = run("--url")
        assert record["url"] in links.stdout
    finally:
        if path.exists():
            stopped = run("--stop")
            assert stopped.returncode == 0, stopped.stdout + stopped.stderr
    assert not path.exists()


@pytest.mark.skipif(os.name == "nt", reason="test POSIX lock contention")
def test_simultaneous_run_refuses_second_launch(tmp_path, monkeypatch, capsys):
    import fcntl

    from flash import hostcli, web

    record = tmp_path / "running.json"
    monkeypatch.setattr(web, "_running_path", lambda: record)
    with open(record.with_suffix(".start.lock"), "wb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert hostcli.run(9001, False) == 1
        assert "already starting" in capsys.readouterr().err
