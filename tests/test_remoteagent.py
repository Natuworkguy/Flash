"""A source-model agent runs real tools on an authenticated headless host."""

import base64
import threading
import time
import uuid
from types import SimpleNamespace

import pytest

from flash import (
    agent,
    ai,
    delegation,
    people,
    providers,
    remoteagent,
    servers,
    tools,
    web,
    workspace,
)


@pytest.fixture
def host(monkeypatch, tmp_path):
    config = {"mode": "off"}
    monkeypatch.setattr(remoteagent, "setting", lambda: config["mode"])
    remoteagent._GRANTS.clear()
    monkeypatch.setattr(servers.vault, "FLASH_DIR", tmp_path)
    monkeypatch.setattr(servers, "_path", lambda: tmp_path / "servers.json")
    monkeypatch.setattr(servers.vault, "_load_key",
                        lambda: base64.urlsafe_b64encode(b"2" * 32))
    servers.vault._cache.clear()
    folder = tmp_path / "destination"
    folder.mkdir()
    (folder / "log.txt").write_text("Headless log: booted")
    project = workspace.create_project("Debug", str(folder))
    monkeypatch.setattr(web, "list_models", lambda *_: [])
    monkeypatch.setattr(ai, "mode", lambda: "auto")
    monkeypatch.setattr(tools, "MODEL_NAME", "source-model")
    monkeypatch.setattr(tools, "NO_COMMAND_CONFIRMATION", True)
    monkeypatch.setattr(agent, "get_model_system_prompt", lambda *_: "")
    monkeypatch.setattr(remoteagent, "POLL_SECONDS", .01)
    session = web.Session()
    srv = web.Server(0, session=session)
    thread = threading.Thread(target=srv.serve_forever, daemon=True,
                              kwargs={"poll_interval": .01})
    thread.start()
    address = f"http://127.0.0.1:{srv.port}"
    target = {"id": "headless", "name": "Linux server", "address": address}
    jar = servers._sign_in(address, srv.token, "Flash")
    servers._write({"servers": [{**target, "addresses": [address]}]})
    servers._keep_jar(target["id"], jar)
    try:
        yield session, target, project, folder, config
    finally:
        remoteagent.revoke_all()
        srv.shutdown()
        srv.server_close()
        servers.vault._cache.clear()
        remoteagent._GRANTS.clear()


def call(target, job, name, args, ident=None):
    ident = ident or uuid.uuid4().hex
    fields = {"job": job, "call": ident}
    got = delegation.request(target, "remote-agent-call", tool=name,
                             args=args, **fields)
    until = time.monotonic() + 10
    while got["state"] == "running" and time.monotonic() < until:
        time.sleep(.01)
        got = delegation.request(target, "remote-agent-poll", **fields)
    assert got["state"] == "done"
    return got["result"]


def grant(target, project, read_only):
    job = uuid.uuid4().hex
    delegation.request(target, "remote-agent-grant", job=job,
                       task="Inspect the sample project", read_only=read_only,
                       project=project.id, mode="auto")
    return job


def test_disabled_owner_and_inspect_scope(host, tmp_path):
    session, target, project, folder, config = host
    with pytest.raises(ValueError, match="disabled"):
        grant(target, project, True)
    config["mode"] = "inspect"
    with pytest.raises(ValueError, match="inspection only"):
        grant(target, project, False)
    job = grant(target, project, True)
    assert "Headless log: booted" in call(
        target, job, "read", {"path": "log.txt"})
    with pytest.raises(ValueError, match="not granted"):
        call(target, job, "shell", {"command": "echo no"})
    with pytest.raises(ValueError, match="granted folder"):
        call(target, job, "read", {"path": "../outside.txt"})
    outside = tmp_path / "secret.txt"
    outside.write_text("Secret outside project")
    (folder / "link.txt").symlink_to(outside)
    assert "Secret outside" not in call(
        target, job, "grep", {"pattern": "Secret outside", "path": "."})
    with pytest.raises(ValueError, match="granted folder"):
        call(target, job, "read", {"path": "link.txt"})

    # The same ID cannot be used from a different signed-in browser.
    second = session.access.sign_in("127.0.0.1", "Other browser")
    with pytest.raises(ValueError, match="agent/browser"):
        remoteagent.receive(session, "remote-agent-poll",
                            {"job": job}, second)
    with pytest.raises(ValueError, match="signed-in"):
        remoteagent.receive(session, "remote-agent-poll", {"job": job}, "")
    with people.acting(people.GUEST), pytest.raises(ValueError):
        remoteagent.receive(session, "remote-agent-poll", {"job": job}, "")
    delegation.request(target, "remote-agent-revoke", job=job)
    with pytest.raises(ValueError, match="permission ended"):
        delegation.request(target, "remote-agent-poll", job=job)


def test_source_model_debugs_host_without_any_destination_model(
        host, monkeypatch):
    session, target, project, folder, config = host
    config["mode"] = "terminal"
    approved = []
    monkeypatch.setattr(tools, "_user_allows",
                        lambda question: approved.append(question) or True)
    invoked = []

    class Model:
        def one(self, **kwargs):
            invoked.append(kwargs)
            assert kwargs["model"] == "source-model"
            if len(invoked) == 1:
                assert "Linux server" in kwargs["messages"][0]["content"]
                names = {t["function"]["name"] for t in kwargs["tools"]}
                assert "shell" in names and "computer_use" not in names
                tool = SimpleNamespace(function=SimpleNamespace(
                    name="shell", arguments={
                        "command": "python -c \"from pathlib import Path; "
                        "Path('debug-proof.txt').write_text('debugged')\""}))
                return SimpleNamespace(message=SimpleNamespace(
                    content="", tool_calls=[tool]))
            return SimpleNamespace(message=SimpleNamespace(
                content="Remote debug finished", tool_calls=[]))

    monkeypatch.setattr(providers, "client", lambda *_: Model())
    result = tools.agent_tool("Debug the sample project",
                              computer=target["name"],
                              project=project.name, execution="remote_tools")
    ident = result.split("ID: ")[1].split()[0]
    done = agent.follow(ident, timeout=12)
    assert done.status == agent.DONE, done.result
    assert done.model == "source-model"
    assert (folder / "debug-proof.txt").read_text() == "debugged"
    assert "Linux server" in approved[0] and "OS user" in approved[0]
    assert web.list_models(ai) == []
    # Source completion revokes its grant rather than leaving a live key.
    until = time.monotonic() + 3
    while not any(g.revoked for g in remoteagent._GRANTS.values()):
        assert time.monotonic() < until
        time.sleep(.01)
    assert session.chats


def test_confirmation_rejected_does_not_create_grant(host, monkeypatch):
    _, target, project, _, config = host
    config["mode"] = "terminal"
    monkeypatch.setattr(tools, "_user_allows", lambda *_: False)
    assert tools.agent_tool("Inspect logs", read_only=True,
                            computer=target["name"], project=project.name,
                            execution="remote_tools") == "Blocked by user."
    assert not remoteagent._GRANTS


def test_replay_and_arguments(host):
    _, target, project, folder, config = host
    config["mode"] = "terminal"
    job = grant(target, project, False)
    ident = uuid.uuid4().hex
    command = {"path": "new.txt", "content": "one\n", "append": True}
    call(target, job, "write", command, ident)
    call(target, job, "write", command, ident)
    assert (folder / "new.txt").read_text() == "one\n"
    with pytest.raises(ValueError, match="not granted"):
        call(target, job, "shell", {"command": "echo no", "is_user": True})
    with pytest.raises(ValueError, match="not granted"):
        call(target, job, "shell", {"command": "echo no", "background": True})
    with pytest.raises(ValueError, match="transfer secrets"):
        call(target, job, "shell", {"command": "echo {{secret:KEY}}"})
    config["mode"] = "off"
    with pytest.raises(ValueError, match="permission ended"):
        delegation.request(target, "remote-agent-poll", job=job)


def test_revocation_stops_real_running_shell(host):
    _, target, project, folder, config = host
    config["mode"] = "terminal"
    job = grant(target, project, False)
    ident = uuid.uuid4().hex
    command = (
        "python -c \"from pathlib import Path; import time; "
        "Path('started.txt').touch(); time.sleep(4); "
        "Path('should-not-exist.txt').touch()\""
    )
    delegation.request(target, "remote-agent-call", job=job, call=ident,
                       tool="shell", args={"command": command})
    until = time.monotonic() + 3
    while not (folder / "started.txt").exists():
        assert time.monotonic() < until
        time.sleep(.01)
    record = remoteagent._GRANTS[job].calls[ident]
    delegation.request(target, "remote-agent-revoke", job=job)
    while not record.done:
        assert time.monotonic() < until
        time.sleep(.01)
    assert not (folder / "should-not-exist.txt").exists()
    assert "Stopped" in record.result


def test_actual_http_requires_auth_and_setting_is_owner_only(host):
    session, target, _, _, config = host
    status, _, _ = servers._ask(
        target["address"], "POST", "/api/command", {},
        body={"name": "remote-agent-grant", "job": uuid.uuid4().hex,
              "task": "No auth", "read_only": True})
    assert status in (401, 403)
    assert not remoteagent._GRANTS
    paired = session.access.sign_in("127.0.0.1", "FlashDevice/1",
                                    product="watchOS")
    with pytest.raises(ValueError, match="signed-in browser"):
        remoteagent.receive(session, "remote-agent-grant",
                            {"job": uuid.uuid4().hex}, paired)
    assert config["mode"] == "off"


def test_cli_parses_remote_access_and_confirms(monkeypatch, capsys):
    from flash import cli

    assert cli.build_parser().parse_args(
        ["remote-agent", "inspect"]).target == "inspect"
    changed = []
    monkeypatch.setattr(remoteagent, "set_setting", changed.append)
    monkeypatch.setattr("builtins.input", lambda _: "n")
    assert remoteagent.cli("terminal") == 0
    assert changed == []
    monkeypatch.setattr("builtins.input", lambda _: "y")
    assert remoteagent.cli("inspect") == 0
    assert remoteagent.cli("off") == 0
    assert changed == ["inspect", "off"]
    assert "No change." in capsys.readouterr().out


def test_real_security_setting_in_chromium(host, monkeypatch):
    import shutil

    sync = pytest.importorskip("playwright.sync_api")
    chromium = shutil.which("chromium") or shutil.which("google-chrome")
    if not chromium:
        pytest.skip("needs a working Chromium browser")
    session, target, _, _, config = host
    monkeypatch.setattr(remoteagent, "set_setting",
                        lambda value: config.update(mode=value))
    with sync.sync_playwright() as p:
        try:
            browser = p.chromium.launch(
                executable_path=chromium,
                args=["--no-sandbox", "--disable-dev-shm-usage"])
        except sync.Error:
            pytest.skip("needs a working Chromium browser")
        try:
            page = browser.new_page()
            page.goto(f"{target['address']}/?token={session.access.token}")
            page.wait_for_function("typeof drawSecurity === 'function'")
            page.evaluate("""async () => {
              document.getElementById('setup').hidden = true;
              const box = document.createElement('div');
              document.body.appendChild(box);
              await drawSecurity(box);
            }""")
            selector = page.get_by_label("Remote agent access", exact=True)
            selector.wait_for()
            assert selector.input_value() == "off"
            selector.select_option("terminal")
            prompt = page.get_by_role("alertdialog")
            prompt.get_by_role("button", name="Cancel", exact=True).click()
            assert selector.input_value() == "off"
            assert config["mode"] == "off"
            selector.select_option("inspect")
            prompt.get_by_role("button", name="Allow", exact=True).click()
            page.wait_for_function(
                "document.querySelector("
                "'[aria-label=\"Remote agent access\"]').value === 'inspect'")
            deadline = time.monotonic() + 3
            while config["mode"] != "inspect":
                assert time.monotonic() < deadline
                time.sleep(.02)
            selector.select_option("off")
            while config["mode"] != "off":
                assert time.monotonic() < deadline
                time.sleep(.02)
        finally:
            browser.close()
