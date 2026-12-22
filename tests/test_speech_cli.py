"""Headless remote speech CLI, including separate server/client processes."""

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from flash import cli, remote_speech, speechcli


def test_speech_commands_parse_and_complete():
    args = cli.parse_args(["speech", "share", "--network", "tailscale"])
    assert args.network == "tailscale"
    assert args.command == "speech"
    assert cli.parse_args(["speech", "connect", "--speech-mode",
                           "stt"]).speech_mode == "stt"
    assert cli._targets("sh", args) == ["share"]
    for wrong in (["speech"], ["speech", "connect", "--network", "lan"],
                  ["speech", "share", "--speech-mode", "stt"],
                  ["doctor", "--network", "tailscale"]):
        with pytest.raises(SystemExit):
            cli.parse_args(wrong)


def test_trust_required_and_no_secret_in_cli_args(monkeypatch):
    args = cli.parse_args(["speech", "connect", "--speech-mode", "stt"])
    monkeypatch.setattr(speechcli.getpass, "getpass", lambda _: "code")
    monkeypatch.setattr("builtins.input", lambda _: "no")
    seen = []
    monkeypatch.setattr(speechcli, "_live_command",
                        lambda *a, **kw: seen.append((a, kw)) or {"ok": True})
    assert speechcli.run(args) == 1
    assert seen == []
    monkeypatch.setattr("builtins.input", lambda _: "yes")
    assert speechcli.run(args) == 0
    assert seen == [(("connect",), {"code": "code", "stt": True,
                                   "tts": False, "trusted": True})]


@pytest.mark.skipif(os.name == "nt", reason="isolated Unix headless process")
def test_detached_cli_sharing_and_pairing(tmp_path):
    # Two isolated users, real detached worker, vault and verified TLS.
    # Only the network address and downloaded audio engines are fixtures.
    shim = tmp_path / "shim"
    shim.mkdir()
    (shim / "sitecustomize.py").write_text("""
from flash import speechworker, vault, voice, web

voice.web_missing = lambda **kw: []
voice.models_present = lambda: True
voice.transcribe = lambda audio: ("heard", "")
voice.synthesize = lambda text: (b"RIFF0000WAVE", "")
speechworker.readiness = lambda: {"speech": 1, "stt": True, "tts": True}
web.tailnet_addresses = lambda: ["127.0.0.1"]
web.lan_addresses = lambda: []
web.running_url = lambda: None
vault._run = lambda *a, **kw: None
""")
    root = Path(__file__).resolve().parents[1]
    homes = [tmp_path / "server", tmp_path / "client"]
    for home in homes:
        home.mkdir()

    def execute(home, *args, given=None):
        env = {k: v for k, v in os.environ.items()
               if not k.startswith("FLASH_REMOTE_")}
        env.update(HOME=str(home), PYTHONPATH=os.pathsep.join(
            [str(shim), str(root)]), FLASH_NO_LOADER="1")
        return subprocess.run(
            [sys.executable, *args],
            cwd=root, env=env, input=given, text=True, capture_output=True,
            timeout=50, check=False)

    def run(home, *args, given=None):
        return execute(home, "-m", "flash", "speech", *args, given=given)

    code = None
    try:
        shared = run(homes[0], "share", "--network", "tailscale", "--yes")
        assert shared.returncode == 0, shared.stderr + shared.stdout
        code = next(line for line in shared.stdout.splitlines()
                    if line.startswith(remote_speech.CODE_PREFIX))
        url, key, cert = remote_speech.decode_connection(code)
        # The first CLI process has exited; the speech-only worker lives on.
        assert remote_speech.check(url, key, cert) == {
            "stt": True, "tts": True}
        again = run(homes[0], "code")
        assert again.returncode == 0 and code in again.stdout
        # Starting the GUI later recognizes the CLI-owned worker rather
        # than trying to replace it or advertise an unavailable link.
        gui = execute(homes[0], "-c",
                      "from flash import speechdirect; "
                      "speechdirect.resume(); "
                      "print(speechdirect.status()['url'])")
        assert gui.returncode == 0 and url in gui.stdout

        connected = run(homes[1], "connect", "--speech-mode", "stt",
                        given=code + "\nyes\n")
        assert connected.returncode == 0, connected.stderr + connected.stdout
        assert code not in connected.stdout + connected.stderr
        status = run(homes[1], "status")
        assert "Remote listening: " + url in status.stdout
        assert "Remote speaking: off" in status.stdout
        assert code not in status.stdout and key not in status.stdout
        tested = run(homes[1], "test", given="yes\n")
        assert tested.returncode == 0 and "No speech was sent" in tested.stdout
    finally:
        stopped = run(homes[0], "stop")
        assert stopped.returncode == 0, stopped.stderr
        run(homes[1], "disconnect")
    if code:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            try:
                remote_speech.check(url, key, cert)
            except ValueError:
                break
            time.sleep(0.1)
        else:
            pytest.fail("Revoked worker still accepts the code.")
    assert "Remote listening: off" in run(homes[1], "status").stdout
