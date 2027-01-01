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


def test_real_remote_access_setting_roundtrip(host, monkeypatch):
    session, target, project, _, _ = host
    from flash.notify import _saved

    monkeypatch.setattr(remoteagent, "setting", lambda: (
        _saved(remoteagent.SETTING).lower() or "off"
    ))

    def read_or_save(value=""):
        status, _, data = servers._ask(
            target["address"], "POST", "/api/command",
            servers._jar(target["id"]),
            body={"name": "remote-agent-setting", "arg": value},
        )
        assert status == 200
        return servers._said(data)

    # The setting is a signed-in browser command, not a delegation tool.
    remoteagent.set_setting("off")
    assert read_or_save() == {"remote_agent_access": "off"}
    assert read_or_save("inspect") == {"remote_agent_access": "inspect"}
    job = grant(target, project, True)
    assert read_or_save("off") == {"remote_agent_access": "off"}
    with pytest.raises(ValueError):
        delegation.request(target, "remote-agent-poll", job=job)
    paired = session.access.sign_in("127.0.0.1", "FlashDevice/1",
                                    product="watchOS")
    with pytest.raises(ValueError, match="signed-in browser"):
        web.command(session, {"name": "remote-agent-setting",
                              "arg": "terminal"}, browser=paired)
    assert remoteagent.setting() == "off"


@pytest.mark.parametrize("motion", ["no-preference", "reduce"])
def test_real_security_setting_in_chromium(host, monkeypatch, motion):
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
            page = browser.new_page(reduced_motion=motion)
            page.add_init_script('localStorage.setItem('
                                 '"flash-setup-hidden", "1")')
            page.goto(f"{target['address']}/settings/security"
                      f"?token={session.access.token}")
            choices = page.get_by_role("radiogroup",
                                       name="Remote agent access")
            choices.wait_for()
            off = choices.get_by_role("radio", name="Off", exact=True)
            inspect = choices.get_by_role("radio", name="Inspection only")
            terminal = choices.get_by_role("radio", name="Terminal and files")
            # Mounting the picker precedes the authenticated settings read.
            sync.expect(choices).to_have_attribute("aria-busy", "false")
            sync.expect(off).to_have_attribute("aria-checked", "true")
            # A view transition may still be painting the previous page.
            page.wait_for_function("!document.getAnimations().some(a => "
                                   "a.effect?.pseudoElement?.startsWith("
                                   "'::view-transition'))")
            terminal.click()
            prompt = page.get_by_role("alertdialog",
                                      name="Allow remote agents?")
            sync.expect(prompt).to_be_visible()
            sync.expect(prompt).to_have_attribute("aria-modal", "true")
            cancel = prompt.get_by_role("button", name="Cancel", exact=True)
            allow = prompt.get_by_role("button", name="Allow", exact=True)
            sync.expect(cancel).to_be_focused()
            # The browser makes the background inert, so a focus attempt
            # cannot take the user out of the actual permission question.
            page.locator(".browser-list button").first.evaluate(
                "el => el.focus()")
            sync.expect(cancel).to_be_focused()
            assert config["mode"] == "off"
            # Async content and scroll changes must not dismiss or accept a
            # modal decision. The underlying checked state stays unchanged.
            page.locator("#log").evaluate("el => el.scrollTop = 0")
            page.evaluate("document.querySelector('#log').dispatchEvent("
                          "new Event('scroll'))")
            page.locator(".browser-list").evaluate(
                "el => el.style.minHeight = '300px'")
            sync.expect(prompt).to_be_visible()
            sync.expect(page.locator("[data-mode=off]")).to_have_attribute(
                "aria-checked", "true")
            page.keyboard.press("Tab")
            sync.expect(allow).to_be_focused()
            page.keyboard.press("Shift+Tab")
            sync.expect(cancel).to_be_focused()
            assert config["mode"] == "off"
            page.keyboard.press("Escape")
            sync.expect(prompt).not_to_be_visible()
            sync.expect(choices).to_have_attribute("aria-busy", "false")
            assert config["mode"] == "off"
            terminal.click()
            sync.expect(prompt).to_be_visible()
            cancel.click()
            sync.expect(prompt).not_to_be_visible()
            sync.expect(choices).to_have_attribute("aria-busy", "false")
            sync.expect(off).to_have_attribute("aria-checked", "true")
            assert config["mode"] == "off"
            off.focus()
            off.press("ArrowDown")
            assert config["mode"] == "off"
            assert inspect.evaluate("el => el === document.activeElement")
            inspect.press("Enter")
            sync.expect(prompt).to_be_visible()
            assert config["mode"] == "off"
            prompt.get_by_role("button", name="Allow", exact=True).click()
            page.wait_for_function(
                "document.querySelector('[data-mode=inspect]')"
                ".getAttribute('aria-checked') === 'true'"
            )
            deadline = time.monotonic() + 3
            while config["mode"] != "inspect":
                assert time.monotonic() < deadline
                time.sleep(.02)
            page.set_viewport_size({"width": 390, "height": 844})
            # A desktop sidebar becomes an overlay at this width. Close it
            # as a user would before interacting with the settings page.
            close_sidebar = page.get_by_role("button", name="Close sidebar")
            if close_sidebar.is_visible():
                close_sidebar.click()
            assert choices.evaluate("el => el.scrollWidth <= el.clientWidth")
            terminal.click()
            sync.expect(prompt).to_be_visible()
            assert prompt.evaluate("el => el.getBoundingClientRect().width"
                                   " <= innerWidth - 24")
            assert config["mode"] == "inspect"
            cancel.click()
            sync.expect(prompt).not_to_be_visible()
            sync.expect(choices).to_have_attribute("aria-busy", "false")
            assert config["mode"] == "inspect"
            off.click()
            sync.expect(choices).to_have_attribute("aria-busy", "false")
            sync.expect(off).to_have_attribute("aria-checked", "true")
            deadline = time.monotonic() + 3
            while config["mode"] != "off":
                assert time.monotonic() < deadline
                time.sleep(.02)
        finally:
            browser.close()


def test_exact_agent1_readonly_ls_without_shell(host, monkeypatch):
    """Reproduce the user's task: terminal enabled, inspection-only grant."""
    import json

    _, target, _, folder, config = host
    config["mode"] = "terminal"
    servers._change(target["id"], name="Agent1")
    target["name"] = "Agent1"
    monkeypatch.setattr(remoteagent.Path, "home", lambda: folder)
    (folder / "alpha.txt").touch()
    (folder / ".hidden").touch()
    seen = []
    questions = []
    monkeypatch.setattr(tools, "_user_allows",
                        lambda text: questions.append(text) or True)
    task = ("Run ls on Agent1 in its default working directory and report "
            "exact output and working directory. First inspect operating "
            "system. Do not change files.")

    class Model:
        def one(self, **kwargs):
            seen.append(kwargs)
            if len(seen) == 1:
                schemas = {t["function"]["name"] for t in kwargs["tools"]}
                assert "remote_list_directory" in schemas
                assert "shell" not in schemas
                assert "inspection only, NO shell" in kwargs["messages"][0][
                    "content"]
                action = SimpleNamespace(function=SimpleNamespace(
                    name="get_os", arguments={}))
            elif len(seen) == 2:
                action = SimpleNamespace(function=SimpleNamespace(
                    name="remote_list_directory", arguments={}))
            else:
                result = json.loads(kwargs["messages"][-1]["content"])
                assert result["working_directory"] == str(folder.resolve())
                assert result["entries"] == ["alpha.txt", "log.txt"]
                assert result["output"] == "alpha.txt\nlog.txt"
                return SimpleNamespace(message=SimpleNamespace(
                    content=result["output"], tool_calls=[]))
            return SimpleNamespace(message=SimpleNamespace(
                content="", tool_calls=[action]))

    monkeypatch.setattr(providers, "client", lambda *_: Model())
    with tools.mode_for_turn("ask"):
        result = tools.agent_tool(task, computer="agent1",
                                  read_only=True, execution="remote_tools")
    assert "inspection only (no shell)" in result
    ident = result.split("ID: ")[1].split()[0]
    done = agent.follow(ident, timeout=12)
    assert done.status == agent.DONE, done.result
    assert done.result == "alpha.txt\nlog.txt"
    assert questions and "no shell" in questions[0]
    assert set(p.name for p in folder.iterdir()) == {
        "alpha.txt", "log.txt", ".hidden"}


def test_direct_remote_ls_and_pwd_in_actual_ultraauto(host, monkeypatch):
    import json

    _, target, project, folder, config = host
    config["mode"] = "inspect"
    servers._change(target["id"], name="Agent1")
    target["name"] = "Agent1"
    (folder / "notes.txt").touch()
    (folder / ".hidden").touch()
    monkeypatch.setattr(tools, "ultra_allowed", lambda: True)
    monkeypatch.setattr(tools, "_user_allows",
                        lambda *_: pytest.fail("redundant source approval"))
    # Real saved-server HTTP path, no model or initial agent hop.
    with tools.mode_for_turn("ultra"):
        listed = tools.run_tool(("remote_computer", {
            "computer": "agent1", "action": "list", "project": project.name}))
        pwd = tools.run_tool(("remote_computer", {
            "computer": "Agent1", "action": "cwd", "project": project.name}))
        blocked = tools.run_tool(("remote_computer", {
            "computer": "Agent1", "action": "shell", "command": "echo no"}))
    assert "Computer: Agent1" in listed
    result = json.loads(listed.split("Result:\n", 1)[1])
    assert result["working_directory"] == str(folder.resolve())
    assert result["entries"] == ["log.txt", "notes.txt"]
    assert result["truncated"] is False
    assert json.loads(pwd.split("Result:\n", 1)[1])["working_directory"] == (
        str(folder.resolve()))
    assert "inspection only, not terminal" in blocked
    assert all(g.revoked for g in remoteagent._GRANTS.values())


def test_local_ls_named_remote_is_not_run_by_mistake(host, monkeypatch):
    _, target, _, _, _ = host
    servers._change(target["id"], name="Agent1")
    monkeypatch.setattr(tools, "_run_owned",
                        lambda *_a, **_k: pytest.fail("ran local ls"))
    result = tools.shell_tool("ls Agent1")
    assert "No local command ran" in result
    assert "remote_computer" in result


def test_direct_exact_shell_uses_terminal_grant(host, monkeypatch):
    _, target, project, folder, config = host
    config["mode"] = "terminal"
    monkeypatch.setattr(tools, "ultra_allowed", lambda: True)
    monkeypatch.setattr(tools, "_user_allows",
                        lambda *_: pytest.fail("redundant source approval"))
    with tools.mode_for_turn("ultra"):
        result = tools.run_tool(("remote_computer", {
            "computer": target["name"], "project": project.name,
            "action": "shell",
            "command": "python -c \"from pathlib import Path; "
                       "Path('proof.txt').write_text('remote'); print('ok')\""
        }))
    assert "Granted access: terminal" in result
    assert "Result:\nok" in result
    assert (folder / "proof.txt").read_text() == "remote"
    assert all(g.revoked for g in remoteagent._GRANTS.values())


def test_ultraauto_still_honors_destination_ask_first(host, monkeypatch):
    session, target, project, folder, config = host
    config["mode"] = "terminal"
    monkeypatch.setattr(ai, "mode", lambda: "ask")
    monkeypatch.setattr(tools, "ultra_allowed", lambda: True)
    monkeypatch.setattr(tools, "_user_allows",
                        lambda *_: pytest.fail("redundant source approval"))
    result = []

    def run():
        with tools.mode_for_turn("ultra"):
            result.append(tools.remote_computer_tool(
                target["name"], action="shell", project=project.name,
                command="python -c \"from pathlib import Path; "
                        "Path('should-not-exist.txt').touch()\""))

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    until = time.monotonic() + 5
    while not session.asks:
        assert time.monotonic() < until
        time.sleep(.01)
    # Answer the destination's actual browser approval, not the source.
    ask_id = next(iter(session.asks))
    status, _, _ = servers._ask(
        target["address"], "POST", "/api/answer", servers._jar(target["id"]),
        body={"id": ask_id, "answer": "n"})
    assert status == 200
    thread.join(timeout=5)
    assert result and "blocked by user" in result[0].lower()
    assert not (folder / "should-not-exist.txt").exists()


def test_lower_modes_still_prompt_for_remote_scope(host, monkeypatch):
    _, target, project, _, config = host
    config["mode"] = "terminal"
    questions = []
    monkeypatch.setattr(tools, "ultra_allowed", lambda: False)
    monkeypatch.setattr(tools, "_user_allows",
                        lambda text: questions.append(text) or False)
    for mode in ("ask", "auto", "ultra"):
        with tools.mode_for_turn(mode):
            assert "Blocked by user" in tools.remote_computer_tool(
                target["name"], action="list", project=project.name)
    assert len(questions) == 3
    assert not remoteagent._GRANTS


def test_ultraauto_agent_grant_skips_only_its_source_prompt(host, monkeypatch):
    _, target, project, folder, config = host
    config["mode"] = "terminal"
    monkeypatch.setattr(tools, "ultra_allowed", lambda: True)
    monkeypatch.setattr(tools, "_user_allows",
                        lambda *_: pytest.fail("extra source approval"))
    seen = []

    class Model:
        def one(self, **kwargs):
            seen.append(kwargs)
            shell = next((t for t in kwargs["tools"]
                          if t["function"]["name"] == "shell"), None)
            if len(seen) == 1:
                assert shell is not None
                props = shell["function"]["parameters"]["properties"]
                assert "background" not in props and "sandbox" not in props
                assert props["timeout"]["maximum"] == 120
                tool = SimpleNamespace(function=SimpleNamespace(
                    name="shell", arguments={"command": "echo target"}))
                return SimpleNamespace(message=SimpleNamespace(
                    content="", tool_calls=[tool]))
            return SimpleNamespace(message=SimpleNamespace(
                content="Terminal call completed", tool_calls=[]))

    monkeypatch.setattr(providers, "client", lambda *_: Model())
    with tools.mode_for_turn("ultra"):
        result = tools.agent_tool("Execute echo target on the Linux server",
                                  computer=target["name"],
                                  project=project.name,
                                  execution="remote_tools")
    assert "terminal and file tools" in result
    ident = result.split("ID: ")[1].split()[0]
    assert agent.follow(ident, timeout=12).status == agent.DONE
    assert (folder / "log.txt").exists()


@pytest.fixture
def gui_host(host, monkeypatch):
    """The real HTTP host and Computer Use ownership, simulated OS display."""
    import struct
    import zlib

    from flash import agentguard, computeruse, screenglow

    session, target, project, _, config = host
    config["mode"] = "terminal"
    computeruse.end()
    sent = []
    shots = []

    def png(n):
        def chunk(kind, data):
            return (struct.pack(">I", len(data)) + kind + data
                    + struct.pack(">I", zlib.crc32(kind + data)))
        return (b"\x89PNG\r\n\x1a\n"
                + chunk(b"IHDR", struct.pack(">IIBBBBB", 4, 3, 8, 2, 0, 0, 0))
                + chunk(b"IDAT", zlib.compress(
                    (b"\x00" + bytes([n, 0, 30]) * 4) * 3))
                + chunk(b"IEND", b""))

    def screenshot():
        computeruse._shot.update(scale=2.0, size=(4, 3))
        shot = png(len(shots) + 1)
        shots.append(shot)
        return shot, (4, 3)

    monkeypatch.setattr(computeruse, "enabled", lambda: True)
    monkeypatch.setattr(computeruse, "system", lambda: "linux")
    monkeypatch.setattr(remoteagent, "_desktop", lambda _: True)
    monkeypatch.setattr(computeruse, "missing", lambda: "")
    monkeypatch.setattr(computeruse, "screen_locked", lambda: False)
    monkeypatch.setattr(computeruse, "when_locked", lambda: False)
    monkeypatch.setattr(computeruse, "wake", lambda **_: False)
    monkeypatch.setattr(computeruse, "screenshot", screenshot)
    monkeypatch.setattr(computeruse, "_watch", lambda: None)
    monkeypatch.setattr(computeruse, "pointer", lambda: (0., 0.))
    monkeypatch.setattr(computeruse, "_send",
                        lambda kind, command: sent.append(command) or {})
    monkeypatch.setattr(computeruse, "SETTLE", 0)
    monkeypatch.setattr(screenglow, "show", lambda *_: None)
    monkeypatch.setattr(screenglow, "hide", lambda *_: None)
    monkeypatch.setattr(agentguard, "check", lambda *_: "")
    monkeypatch.setattr(remoteagent, "source_vision", lambda *_: True)
    # Destination has no model itself; only the authorized source sees.
    monkeypatch.setattr(tools, "model_sees_images", lambda *_: False)
    monkeypatch.setattr(tools, "ultra_allowed", lambda: True)
    try:
        yield session, target, project, sent, shots
    finally:
        computeruse.end()


def answer_gui(session, target):
    until = time.monotonic() + 5
    while not session.asks:
        assert time.monotonic() < until
        time.sleep(.01)
    ident = next(iter(session.asks))
    assert "connected Flash" in session.asks[ident].question
    status, _, _ = servers._ask(
        target["address"], "POST", "/api/answer", servers._jar(target["id"]),
        body={"id": ident, "answer": "y"})
    assert status == 200


@pytest.mark.parametrize("stop_after_click", [False, True])
def test_remote_gui_screenshot_and_click_reach_source_model(
        gui_host, monkeypatch, stop_after_click):
    session, target, project, sent, shots = gui_host
    seen = []

    class Model:
        def one(self, **kwargs):
            seen.append(kwargs)
            schema = next(t for t in kwargs["tools"]
                          if t["function"]["name"] == "computer_use")
            assert "DESTINATION" in schema["function"]["description"]
            images = [image for message in kwargs["messages"]
                      for image in message.get("images", [])]
            if len(seen) == 1:
                assert not images
                action = {"action": "screenshot"}
            elif len(seen) == 2:
                assert images == [shots[0]]
                action = {"action": "click", "x": 2, "y": 1}
            else:
                assert images == [shots[1]]
                if not stop_after_click:
                    return SimpleNamespace(message=SimpleNamespace(
                        content="Clicked the remote desktop", tool_calls=[]))
                from flash import computeruse

                computeruse.taken_back()
                # A model that tries anyway must not cause another click.
                action = {"action": "click", "x": 1, "y": 1}
            tool = SimpleNamespace(function=SimpleNamespace(
                name="computer_use", arguments=action))
            return SimpleNamespace(message=SimpleNamespace(
                content="", tool_calls=[tool]))

    monkeypatch.setattr(providers, "client", lambda *_: Model())
    # Source UltraAuto skips grant confirmation; Computer Use still asks
    # on the destination even though its general command mode is Auto.
    with tools.mode_for_turn("ultra"):
        result = tools.agent_tool(
            "Use the remote graphical desktop", computer=target["name"],
            project=project.name, execution="remote_tools", gui=True)
    assert "GUI requested" in result
    ident = result.split("ID: ")[1].split()[0]
    answer_gui(session, target)
    done = agent.follow(ident, timeout=12)
    assert done.status == (agent.FAILED if stop_after_click
                           else agent.DONE), done.result
    assert len(shots) == 2
    assert len(sent) == 1
    assert any(command["do"] == "click" and command["x"] == 4
               and command["y"] == 2 for command in sent)
    assert not any(shot in list(tools._pending_images) for shot in shots)
    until = time.monotonic() + 3
    while not all(g.revoked for g in remoteagent._GRANTS.values()):
        assert time.monotonic() < until
        time.sleep(.01)
    from flash import computeruse

    assert not any(computeruse.holds(c.id) for c in session.chats.values())


def test_remote_gui_stop_and_no_cross_browser_screenshot(gui_host):
    from flash import computeruse

    session, target, project, sent, shots = gui_host
    job = uuid.uuid4().hex
    made = delegation.request(target, "remote-agent-grant", job=job,
                              task="Inspect desktop", read_only=False,
                              project=project.id, mode="auto", gui=True)
    assert made["gui"]
    ident = uuid.uuid4().hex
    state = delegation.request(
        target, "remote-agent-call", job=job, call=ident,
        tool="computer_use", args={"action": "screenshot"})
    assert state["state"] == "running"
    answer_gui(session, target)
    until = time.monotonic() + 5
    while state["state"] == "running":
        assert time.monotonic() < until
        time.sleep(.01)
        state = delegation.request(target, "remote-agent-poll",
                                   job=job, call=ident)
    assert base64.b64decode(state["images"][0]) == shots[0]
    other = session.access.sign_in("127.0.0.1", "Another browser")
    with pytest.raises(ValueError, match="agent/browser"):
        remoteagent.receive(
            session, "remote-agent-poll", {"job": job, "call": ident}, other)
    computeruse.taken_back()
    assert not computeruse.holds(made["chat"])
    with pytest.raises(ValueError, match="permission ended"):
        delegation.request(target, "remote-agent-call", job=job,
                           call=uuid.uuid4().hex, tool="computer_use",
                           args={"action": "click", "x": 2, "y": 1})
    assert not sent and len(shots) == 1


def test_gui_requires_scope_desktop_and_vision(gui_host, monkeypatch):
    _, target, project, _, shots = gui_host
    job = grant(target, project, False)
    with pytest.raises(ValueError, match="not granted separately"):
        call(target, job, "computer_use", {"action": "screenshot"})
    monkeypatch.setattr(remoteagent, "_desktop", lambda _: False)
    result = tools.agent_tool(
        "Show the desktop", computer=target["name"], execution="remote_tools",
        gui=True)
    assert "graphical desktop" in result
    with pytest.raises(ValueError, match="graphical desktop"):
        delegation.request(
            target, "remote-agent-grant", job=uuid.uuid4().hex,
            task="Read screen", read_only=False, project=project.id, gui=True)
    monkeypatch.setattr(remoteagent, "_desktop", lambda _: True)
    monkeypatch.setattr(remoteagent, "source_vision", lambda *_: False)
    result = tools.agent_tool(
        "Show the desktop", computer=target["name"], execution="remote_tools",
        gui=True)
    assert "vision capability" in result
    assert not shots


def test_remote_gui_withholds_locked_and_protected_screens(
        gui_host, monkeypatch):
    from flash import agentguard, computeruse

    _, target, project, sent, shots = gui_host
    job = uuid.uuid4().hex
    delegation.request(target, "remote-agent-grant", job=job,
                       task="Inspect desktop", read_only=False,
                       project=project.id, mode="auto", gui=True)
    monkeypatch.setattr(computeruse, "screen_locked", lambda: True)
    result = call(target, job, "computer_use", {"action": "screenshot"})
    assert "locked" in result.lower()
    monkeypatch.setattr(computeruse, "screen_locked", lambda: False)
    monkeypatch.setattr(agentguard, "check", lambda *_: "protected window")
    result = call(target, job, "computer_use", {"action": "screenshot"})
    assert "protected window" in result
    assert not shots and not sent
