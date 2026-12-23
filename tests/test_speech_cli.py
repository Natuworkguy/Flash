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
    assert seen == [
        (
            ("connect",),
            {"code": "code", "stt": True, "tts": False, "trusted": True},
        )
    ]


def test_cli_fallback_setup_order_and_privacy(monkeypatch, capsys):
    from flash import vault

    secrets = {}
    monkeypatch.setattr(vault, "kept", lambda owner, name: secrets.get(name))
    monkeypatch.setattr(
        vault, "keep", lambda owner, name, value: secrets.update({name: value})
    )
    monkeypatch.setattr(speechcli, "_live_command", lambda *args, **kw: None)
    monkeypatch.setattr(
        remote_speech, "check", lambda *args: {"stt": True, "tts": True}
    )
    monkeypatch.setattr(remote_speech, "_retry_at", {})
    monkeypatch.setenv("FLASH_REMOTE_SPEECH_URL", "https://primary.example")
    key = "backup-test-" * 4
    code = remote_speech.encode_code("https://fallback.example", key)
    monkeypatch.setattr(speechcli.getpass, "getpass", lambda _: code)
    monkeypatch.setattr("builtins.input", lambda _: "no")
    add = cli.parse_args(["speech", "add-fallback", "--speech-mode", "stt"])
    assert speechcli.run(add) == 1
    assert remote_speech.FALLBACK_KEY not in secrets
    monkeypatch.setattr("builtins.input", lambda _: "yes")
    assert speechcli.run(add) == 0
    assert speechcli.run(cli.parse_args(["speech", "fallbacks"])) == 0
    output = capsys.readouterr().out
    assert "1. https://fallback.example (Listening)" in output
    assert "2. local (Listening, Speaking)" in output
    assert code not in output and key not in output
    assert (
        speechcli.run(
            cli.parse_args(
                [
                    "speech",
                    "move-fallback",
                    "--fallback-index",
                    "2",
                    "--direction",
                    "up",
                ]
            )
        )
        == 0
    )
    assert remote_speech.fallbacks()[0]["url"] == "local"
    assert speechcli.run(cli.parse_args(["speech", "remove-fallback",
                                         "--fallback-index", "2"])) == 0
    assert len(remote_speech.fallbacks()) == 1
    assert key not in secrets[remote_speech.FALLBACK_KEY]
    assert speechcli.run(cli.parse_args(["speech", "fallback-local",
                                         "--speech-mode", "tts"])) == 0
    assert remote_speech.fallbacks() == [
        {"url": "local", "stt": False, "tts": True}
    ]
    with pytest.raises(SystemExit):
        cli.parse_args(["speech", "move-fallback", "--fallback-index", "1"])


@pytest.mark.parametrize("host_version", ["old", "current", "invalid"])
def test_cli_fallback_host_version_compatibility(
    monkeypatch, capsys, host_version
):
    """An open pre-update app returns no fallbacks field (reported crash)."""
    current = {"fallbacks": [{"url": "https://host.example",
                             "stt": False, "tts": True}]}
    old = {"url": "https://primary.example", "remote_stt": True}
    invalid = {"fallbacks": None}
    versions = {"old": old, "current": current, "invalid": invalid}
    calls = []
    local = []

    def command(action, **kwargs):
        calls.append((action, kwargs))
        if action == "":
            return versions[host_version]
        assert host_version == "current"
        return {"ok": True}
    monkeypatch.setattr(speechcli, "_live_command", command)
    monkeypatch.setattr(remote_speech, "fallbacks", lambda: [
        {"url": "https://saved.example", "stt": True, "tts": False}])
    monkeypatch.setattr(
        remote_speech,
        "change_fallbacks",
        lambda action, **kwargs: local.append((action, kwargs)),
    )
    status = speechcli.run(cli.parse_args(["speech", "fallbacks"]))
    captured = capsys.readouterr()
    if host_version == "invalid":
        assert status == 1 and "invalid speech fallback" in captured.err
        return
    assert status == 0
    if host_version == "old":
        assert "1. https://saved.example (Listening)" in captured.out
        assert "update and restart Flash" in captured.err
    else:
        assert "1. https://host.example (Speaking)" in captured.out
        assert not captured.err
    args = cli.parse_args(["speech", "fallback-local"])
    assert speechcli.run(args) == 0
    if host_version == "old":
        assert calls == [("", {}), ("", {})]
        assert local == [("add-local", {"stt": True, "tts": True})]
    else:
        assert calls[-1] == ("add-local", {"stt": True, "tts": True})
        assert not local


def test_old_running_host_can_stage_new_trusted_server(monkeypatch, capsys):
    monkeypatch.setattr(speechcli, "_live_command",
                        lambda action: {"remote_stt": True})
    monkeypatch.setattr(speechcli.getpass, "getpass", lambda _: "private-code")
    changes = []
    monkeypatch.setattr(
        remote_speech,
        "change_fallbacks",
        lambda action, **extra: changes.append((action, extra)),
    )
    args = cli.parse_args(["speech", "add-fallback", "--speech-mode", "tts"])
    monkeypatch.setattr("builtins.input", lambda _: "no")
    assert speechcli.run(args) == 1 and not changes
    monkeypatch.setattr("builtins.input", lambda _: "yes")
    assert speechcli.run(args) == 0
    assert changes == [("add-fallback", {"code": "private-code",
                                         "stt": False, "tts": True})]
    captured = capsys.readouterr()
    assert "update and restart Flash" in captured.err
    assert "private-code" not in captured.out + captured.err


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
    homes = [tmp_path / "server", tmp_path / "client", tmp_path / "backup"]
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

        second = run(homes[2], "share", "--network", "tailscale", "--yes")
        assert second.returncode == 0, second.stderr + second.stdout
        backup_code = next(line for line in second.stdout.splitlines()
                           if line.startswith(remote_speech.CODE_PREFIX))
        backup_url, backup_key, _ = remote_speech.decode_connection(
            backup_code
        )
        assert backup_url != url
        added = run(homes[1], "add-fallback", "--speech-mode", "stt",
                    given=backup_code + "\nyes\n")
        assert added.returncode == 0, added.stderr + added.stdout
        listed = run(homes[1], "fallbacks")
        assert backup_url in listed.stdout and backup_key not in listed.stdout
        # The primary no longer accepts requests. A fresh client process
        # must load the fallback's private TLS certificate and own key.
        assert run(homes[0], "stop").returncode == 0
        heard = execute(homes[1], "-c",
                        "from flash import ai, remote_speech as r; "
                        "print(r.with_fallback('stt', b'\\0\\0', "
                        "lambda _: ('local', 'not installed')))")
        assert heard.returncode == 0 and "('heard', '')" in heard.stdout, (
            heard.stderr + heard.stdout
        )
    finally:
        stopped = run(homes[0], "stop")
        assert stopped.returncode == 0, stopped.stderr
        run(homes[2], "stop")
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
