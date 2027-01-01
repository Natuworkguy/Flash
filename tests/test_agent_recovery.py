"""Crash recovery from persisted read-only agent boundaries."""
import json
import os
from types import SimpleNamespace

import pytest

from flash import access, agent, loop, people, taskinbox, tools, web, workspace
from flash import agent_recovery as recovery

pytestmark = pytest.mark.skipif(os.name == "nt",
                                reason="POSIX checkpoint locking only")


@pytest.fixture
def job(monkeypatch):
    monkeypatch.setattr(people, "enabled", lambda: False)
    monkeypatch.setattr(agent, "_agents", {})
    monkeypatch.setattr(tools, "OLLAMA_HOST", workspace.LOCAL_HOST)
    monkeypatch.setattr(agent, "allowed_tool_names",
                        lambda read_only: tuple(recovery.SAFE))
    session = web.Session(watch=False)
    monkeypatch.setattr(session, "ensure_watching", lambda: None)
    chat = session.new_chat()
    chat.log.append({"type": "user", "text": "Read local facts."})
    session.save(chat)
    entry = agent.SubAgent(id="123abc", task="Read local facts.",
                           read_only=True, model="fixture-model",
                           host=workspace.LOCAL_HOST, person=people.OWNER)
    with people.acting(people.OWNER):
        yield session, chat, entry
    session.close()


def checkpoint(job):
    _, chat, entry = job
    journal = recovery.Journal.begin(chat.id, entry)
    assert journal is not None
    return journal


def test_partial_round_resumes_exactly_once(job, monkeypatch):
    session, chat, entry = job
    completed = []
    journal = checkpoint(job)
    journal.new_round(loop.Reply(calls=[("get_os", {}), ("get_date", {})]))
    journal.call("get_os", {}, lambda: completed.append("os") or "Linux")

    def crashed():
        raise InterruptedError("simulated process loss")

    with pytest.raises(InterruptedError):
        journal.call("get_date", {}, crashed)
    journal.close()  # OS releases its lock on process death

    assert recovery._read(chat.id, entry.id)["rounds"][0]["steps"][0][
        "state"] == "completed"
    assert recovery._read(chat.id, entry.id)["rounds"][0]["steps"][1][
        "state"] == "started"
    # No in-memory worker or adopted report survives the restart.
    reopened = web.Session(watch=False)
    monkeypatch.setattr(reopened, "ensure_watching", lambda: None)
    recorded = []

    class Model:
        def one(self, **kwargs):
            recorded.extend(kwargs["messages"])
            return SimpleNamespace(message=SimpleNamespace(
                content="Both facts recovered.", tool_calls=[]))

    monkeypatch.setattr(agent.providers, "client", lambda _host: Model())
    monkeypatch.setattr(agent, "get_model_system_prompt", lambda *_: "")
    monkeypatch.setattr(tools, "run_tool",
                        lambda call: completed.append(call[0]) or "Today")
    try:
        rows = taskinbox.listing(reopened)["tasks"]
        row = next(r for r in rows if r["id"] == entry.id)
        assert row["action"] == "recover"
        assert taskinbox.action(reopened, row["key"], "recover")["changed"]
        found = agent.follow(entry.id, timeout=5)
        assert found.status == agent.DONE
        assert completed == ["os", "get_date"]
        assert any(m.get("content") == "Linux" for m in recorded)
        assert any(m.get("content") == "Today" for m in recorded)
        with pytest.raises(ValueError):
            taskinbox.action(reopened, row["key"], "recover")
    finally:
        reopened.close()


def test_other_tools_not_recovered(job):
    _, chat, entry = job
    journal = checkpoint(job)
    journal.new_round(loop.Reply(calls=[("shell", {"command": "not run"})]))
    assert journal.data["state"] == "blocked"
    journal.close()
    assert not recovery.available(chat.id, entry.id)
    with pytest.raises(recovery.RecoveryError):
        recovery.Journal.resume(chat.id, entry.id)
    assert "not run" not in recovery._path(chat.id, entry.id).read_text()


def test_no_recovery_if_access_changes(job, monkeypatch):
    _, chat, entry = job
    journal = checkpoint(job)
    journal.new_round(loop.Reply(calls=[("get_os", {})]))
    journal.call("get_os", {}, lambda: "Linux")
    journal.close()
    monkeypatch.setattr(access, "refuse_tool", lambda *_: "Permission revoked")
    with pytest.raises(recovery.RecoveryError, match="access changed"):
        recovery.Journal.resume(chat.id, entry.id)


def test_corrupted_and_locked_record_fail_closed(job):
    _, chat, entry = job
    journal = checkpoint(job)
    with pytest.raises(recovery.RecoveryError, match="active worker"):
        recovery.Journal.resume(chat.id, entry.id)
    journal.close()
    path = recovery._path(chat.id, entry.id)
    value = json.loads(path.read_text())
    value["payload"]["task"] = "altered without checksum"
    path.write_text(json.dumps(value))
    assert not recovery.available(chat.id, entry.id)
    with pytest.raises(recovery.RecoveryError):
        recovery.Journal.resume(chat.id, entry.id)


def test_no_remote_shared_or_incognito_checkpoint(job):
    session, chat, entry = job
    entry.remote = {"execution": "remote_tools"}
    assert recovery.Journal.begin(chat.id, entry) is None
    entry.remote = None
    chat.shared = True
    session.save(chat)
    assert recovery.Journal.begin(chat.id, entry) is None
    chat.shared = False
    session.save(chat)
    recovery.incognito.mark(chat.id)
    try:
        assert recovery.Journal.begin(chat.id, entry) is None
    finally:
        recovery.incognito.mark(chat.id, False)


def test_checkpoint_deleted_with_chat(job):
    session, chat, entry = job
    journal = checkpoint(job)
    journal.close()
    session.clear_chat(chat)
    assert not recovery._path(chat.id, entry.id).exists()


def test_normal_agent_start_records_and_closes_checkpoint(job, monkeypatch):
    import time

    session, chat, _ = job
    replies = [
        SimpleNamespace(message=SimpleNamespace(
            content="", tool_calls=[SimpleNamespace(function=SimpleNamespace(
                name="get_os", arguments={}))])),
        SimpleNamespace(message=SimpleNamespace(
            content="Local system inspected.", tool_calls=[])),
    ]

    class Model:
        def one(self, **_kwargs):
            return replies.pop(0)

    monkeypatch.setattr(agent.providers, "client", lambda _host: Model())
    monkeypatch.setattr(agent, "get_model_system_prompt", lambda *_: "")
    monkeypatch.setattr(tools, "MODEL_NAME", "fixture-model")
    monkeypatch.setattr(tools, "run_tool", lambda _call: "Linux")
    with tools.running_as(chat.id):
        ident = agent.start("Inspect this computer.", read_only=True)
    session.adopt(chat, {ident})
    assert agent.follow(ident, timeout=5).status == agent.DONE
    for _ in range(50):
        row = recovery._read(chat.id, ident)
        if row and row["state"] == "done":
            break
        time.sleep(0.02)
    assert row and row["state"] == "done"
    assert row["result"] == "Local system inspected."
    assert not recovery.available(chat.id, ident)
