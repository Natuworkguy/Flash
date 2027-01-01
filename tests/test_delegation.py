"""Cross-model and cross-computer delegation uses the real Flash API."""

import base64
import threading
from types import SimpleNamespace

import ollama
import pytest

from flash import (
    agent,
    ai,
    delegation,
    people,
    providers,
    servers,
    tools,
    web,
    workspace,
)


def test_model_names_must_be_unique(monkeypatch):
    monkeypatch.setattr(providers, "completion_models",
                        lambda names: {"@one/opus-5.6", "@two/opus-5.6"})
    names = delegation.eligible_names(
        ["@one/opus-5.6", "@two/opus-5.6", "@judge/decision", "neon:latest"])
    assert "neon:latest" in names
    assert "@judge/decision" not in names
    assert delegation.choose_model("Neon", names) == "neon:latest"
    assert delegation.choose_model("@one/opus-5.6", names) == "@one/opus-5.6"
    with pytest.raises(ValueError, match="ambiguous"):
        delegation.choose_model("Opus 5.6", names)
    with pytest.raises(ValueError, match="No connected model"):
        delegation.choose_model("unknown", names)


def test_mode_cannot_escalate():
    assert delegation.safe_mode("ask", "ultra") == "ask"
    assert delegation.safe_mode("ultra", "ask") == "ask"
    assert delegation.safe_mode("ultra", "ultra") == "auto"
    assert delegation.safe_mode("careful", "auto") == "careful"


def test_named_local_model_uses_no_fallback(monkeypatch):
    calls = []

    class Client:
        def one(self, **kwargs):
            calls.append(kwargs["model"])
            return SimpleNamespace(message=SimpleNamespace(
                content="Review completed", tool_calls=[]))

        def chat(self, **kwargs):
            raise AssertionError("Named model must not use fallback route")

    monkeypatch.setattr(providers, "client", lambda host: Client())
    monkeypatch.setattr(agent, "get_model_system_prompt", lambda *_: "")
    monkeypatch.setattr(delegation, "local_models", lambda host: ["astra"])
    monkeypatch.setattr(tools, "MODEL_NAME", "opus")
    result = tools.agent_tool("Review proposal", read_only=True, model="Astra")
    ident = result.split("ID: ")[1].split()[0]
    done = agent.follow(ident, timeout=4)
    assert done.status == agent.DONE
    assert done.model == "astra"
    assert done.result == "Review completed"
    assert calls == ["astra"]


def test_remote_requires_explicit_confirmation(monkeypatch):
    target = {"id": "remote", "name": "Mac mini", "address": "https://mac"}
    monkeypatch.setattr(delegation, "computer", lambda name: target)
    asked = []

    def request(target, command, **fields):
        asked.append(command)
        return {"models": ["neon"], "projects": []}

    monkeypatch.setattr(delegation, "request", request)
    monkeypatch.setattr(tools, "_user_allows", lambda text: False)
    monkeypatch.setattr(agent, "start",
                        lambda *a, **kw: pytest.fail("launched"))
    assert tools.agent_tool("Build", model="Neon", computer="Mac mini") == (
        "Blocked by user.")
    assert asked == ["delegation-catalog"]


@pytest.fixture
def other_flash(monkeypatch, tmp_path, request):
    """An actual authenticated Flash HTTP listener, with fake model replies."""
    monkeypatch.setattr(servers.vault, "FLASH_DIR", tmp_path)
    monkeypatch.setattr(servers, "_path", lambda: tmp_path / "servers.json")
    monkeypatch.setattr(servers.vault, "_load_key",
                        lambda: base64.urlsafe_b64encode(b"1" * 32))
    servers.vault._cache.clear()
    calls = []
    building = getattr(request, "param", "") in ("build", "pipeline")
    pipeline = getattr(request, "param", "") == "pipeline"
    project_path = tmp_path / "project"
    project_path.mkdir()
    project = workspace.create_project("Test project", str(project_path))
    command = ("write" if building else "shell")
    args = ({"path": "build.txt", "content": "Built on destination"}
            if building else {"command": "echo forbidden"})
    responses = [
        # The remote read-only reviewer tries a mutating tool. The
        # server must deny it EVEN if the model invents that tool call.
        SimpleNamespace(message=SimpleNamespace(
            content="", thinking="", tool_calls=[
                SimpleNamespace(function=SimpleNamespace(
                    name=command, arguments=args))]),
            done=True, eval_count=0, eval_duration=0),
        SimpleNamespace(message=SimpleNamespace(
            content=("Remote build completed." if building
                     else "Remote review completed."),
            thinking="", tool_calls=[]),
            done=True, eval_count=0, eval_duration=0),
    ]

    class Model:
        def __init__(self, host=None):
            pass

        def chat(self, **kwargs):
            calls.append(kwargs)
            model = kwargs["model"]
            if pipeline and model == "astra":
                return SimpleNamespace(message=SimpleNamespace(
                    content="Reviewed: use an editable file.",
                    tool_calls=[]))
            if pipeline and model == "opus":
                text = str(kwargs["messages"][-1].get("content") or "")
                if "Started sub-agent. ID:" in text and "astra" in text:
                    ident = text.split("ID: ")[1].split()[0]
                    tool = ("agent_result", {"agent_id": ident})
                elif "Reviewed: use an editable file." in text:
                    tool = ("agent", {
                        "task": "Build the reviewed editable file.",
                        "model": "Neon", "computer": "Mac mini",
                        "project": "Test project"})
                elif "Started sub-agent. ID:" in text:
                    tool = None
                else:
                    tool = ("agent", {"task": "Review the proposal.",
                                      "model": "Astra", "read_only": True})
                reply = SimpleNamespace(
                    message=SimpleNamespace(
                        content="" if tool else "Build delegated.",
                        thinking="", tool_calls=[
                            SimpleNamespace(function=SimpleNamespace(
                                name=tool[0], arguments=tool[1]))
                        ] if tool else []),
                    done=True, eval_count=0, eval_duration=0)
                return iter([reply])
            return iter([responses.pop(0)])

    monkeypatch.setattr(ollama, "Client", Model)
    monkeypatch.setattr(web, "list_models", lambda *_: ["neon:latest"])
    if pipeline:
        monkeypatch.setattr(delegation, "local_models",
                            lambda host: ["astra"])
    monkeypatch.setattr(ai.Config, "model", "opus")
    monkeypatch.setattr(ai, "mode", lambda: "auto")
    monkeypatch.setattr(ai, "_session_system_prompt", lambda **_: "")
    monkeypatch.setattr(ai, "_history_budget", lambda: 100_000)
    monkeypatch.setattr(web.checkpoint, "start_turn", lambda *_: None)
    monkeypatch.setattr(delegation, "POLL_SECONDS", 0.01)
    monkeypatch.setattr(tools, "_user_allows", lambda *_: True)
    session = web.Session()
    srv = web.Server(0, session=session)
    th = threading.Thread(target=srv.serve_forever, daemon=True,
                          kwargs={"poll_interval": 0.02})
    th.start()
    address = f"http://127.0.0.1:{srv.port}"
    target = {"id": "macmini", "name": "Mac mini", "address": address}
    try:
        jar = servers._sign_in(address, srv.token, "Flash")
        servers._write({"servers": [
            {"id": target["id"], "name": target["name"],
             "addresses": [address]}
        ]})
        servers._keep_jar(target["id"], jar)
        yield session, target, calls, project, project_path
    finally:
        for chat in session.chats.values():
            chat.stop.set()
        srv.shutdown()
        srv.server_close()
        servers.vault._cache.clear()


def test_real_http_remote_delegation(other_flash):
    session, target, calls, _, _ = other_flash
    catalog = delegation.targets("ignored", target["name"])
    assert catalog["models"] == ["neon:latest"]
    result = tools.agent_tool("Review this approved proposal", read_only=True,
                              model="Neon", computer="Mac mini")
    assert result.startswith("Started sub-agent"), result
    ident = result.split("ID: ")[1].split()[0]
    done = agent.follow(ident, timeout=10)
    assert done.status == agent.DONE, done.result
    assert done.result == "Remote review completed."
    assert done.computer == "Mac mini"
    chat = next(c for c in session.chats.values() if c.delegation_id)
    assert chat.model == "neon:latest"
    assert chat.delegation_read_only
    assert all(c["model"] == "neon:latest" for c in calls)
    assert all("shell" not in {t["function"]["name"] for t in c["tools"]}
               for c in calls if c["tools"])
    assert "not allowed" in str(calls[-1]["messages"])
    assert web.Chat.restore(chat.saved()).delegation_read_only
    assert web.Chat.restore(chat.saved()).delegation_id == chat.delegation_id
    # Repeating the same job does not create another chat or rerun the task.
    catalog = delegation.request(target, "delegation-start",
                                 job=chat.delegation_id, task="Something else",
                                 model="neon:latest")
    assert catalog["chat"] == chat.id
    assert len([c for c in session.chats.values() if c.delegation_id]) == 1
    assert len(calls) == 2


@pytest.mark.parametrize("other_flash", ["build"], indirect=True)
def test_remote_build_in_selected_project(other_flash):
    session, target, calls, project, folder = other_flash
    assert delegation.targets("ignored", target["name"])["projects"] == [
        {"id": project.id, "name": project.name}]
    with tools.mode_for_turn("auto"):
        started = tools.agent_tool("Build a file from the reviewed proposal",
                                   model="Neon", computer="Mac mini",
                                   project=project.name)
    assert started.startswith("Started sub-agent"), started
    ident = started.split("ID: ")[1].split()[0]
    done = agent.follow(ident, timeout=10)
    assert done.status == agent.DONE, done.result
    assert (folder / "build.txt").read_text() == "Built on destination"
    chat = next(c for c in session.chats.values() if c.delegation_id)
    assert chat.project == project.id
    assert chat.mode == "auto"
    assert all(c["model"] == "neon:latest" for c in calls)


@pytest.mark.parametrize("other_flash", ["pipeline"], indirect=True)
def test_parent_chat_review_then_remote_build(other_flash):
    remote, _, calls, _, folder = other_flash
    parent = web.Session()
    chat = parent.new_chat()
    chat.model = "opus"
    chat.mode = "auto"
    parent.send(chat, "I like your proposal. Have Astra review it and "
                "Neon build it on Mac mini.")
    import time
    deadline = time.monotonic() + 20
    try:
        # A destination write creates the path before its content has been
        # flushed. Wait for the actual adopted remote agent's final status,
        # not mere path existence. A failed build must still fail this test.
        build = None
        while build is None:
            build = next((entry for ident in parent.owned(chat.id)
                          if (entry := agent.status(ident)) is not None
                          and entry.computer == "Mac mini"), None)
            assert time.monotonic() < deadline, str(chat.log)[-2000:]
            if build is None:
                time.sleep(0.02)
        done = agent.follow(build.id,
                            timeout=max(0, deadline - time.monotonic()))
        assert done is not None
        assert done.status == agent.DONE, done.result
        assert done.result == "Remote build completed."
        assert (folder / "build.txt").read_text() == "Built on destination"
        routed = [x["model"] for x in calls]
        assert routed.index("astra") < routed.index("neon:latest")
        assert any(c.delegation_id for c in remote.chats.values())
    finally:
        # The parent's background watcher should not send an extra fake turn
        # into the next test after the remote build finishes.
        parent.close()
        for c in parent.chats.values():
            c.stop.set()


def test_destination_rejects_unsigned_member_or_extension(monkeypatch):
    session = web.Session()
    with pytest.raises(ValueError, match="signed-in browser"):
        delegation.receive(session, "delegation-catalog", {}, "")
    with pytest.raises(ValueError, match="signed-in browser"):
        delegation.receive(session, "delegation-catalog", {}, "browser", "ext")
    monkeypatch.setattr(people, "enabled", lambda: True)
    monkeypatch.setattr(people, "current", lambda: "member")
    with pytest.raises(ValueError, match="signed-in browser"):
        delegation.receive(session, "delegation-catalog", {}, "browser")


def test_remote_stop_reaches_destination(monkeypatch):
    calls = []
    started = threading.Event()

    def request(target, name, **fields):
        calls.append(name)
        if name == "delegation-start":
            started.set()
            return {"chat": "remote-chat"}
        if name == "delegation-stop":
            return {"stopping": True}
        return {"state": "running", "model": "neon"}

    monkeypatch.setattr(delegation, "request", request)
    monkeypatch.setattr(delegation, "POLL_SECONDS", 0.01)
    ident = agent.start("Build", model="neon",
                        remote={"name": "Mac mini", "id": "macmini"})
    assert started.wait(2)
    assert agent.stop(ident)
    done = agent.follow(ident, timeout=3)
    assert done.status == agent.FAILED
    assert "delegation-stop" in calls
