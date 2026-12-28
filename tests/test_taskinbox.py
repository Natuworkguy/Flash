"""The unified inbox projects existing work and rechecks action ownership."""
import http.client
import json
import sys
import threading
import time

import pytest

from flash import (
    agent,
    agent_reports,
    bgtasks,
    flows,
    people,
    sparks,
    taskinbox,
    waits,
    web,
    workbench,
)


@pytest.fixture(autouse=True)
def task_data(monkeypatch, tmp_path):
    monkeypatch.setattr(bgtasks, "log_dir", lambda: tmp_path / "tasks")
    monkeypatch.setattr(bgtasks, "_tasks", {})
    monkeypatch.setattr(bgtasks, "_procs", {})
    monkeypatch.setattr(workbench, "_home", lambda: tmp_path / ".flash")
    monkeypatch.setattr(waits, "_cache", [])
    monkeypatch.setattr(waits, "FLASH_DIR", tmp_path / ".flash")
    monkeypatch.setattr(flows, "_path", lambda: tmp_path / ".flash/flows.json")
    yield
    bgtasks.stop_all()


def by_key(session):
    return {r["key"]: r for r in taskinbox.listing(session)["tasks"]}


def test_actual_schedule_pause_resume_wait_and_background_stop(monkeypatch):
    session = web.Session(watch=False)
    try:
        chat = session.new_chat()
        chat.title = "Build project"
        job = workbench.task_save(
            {"name": "Daily build", "prompt": "Run tests",
             "schedule": "0 9 * * *"})["task"]
        wait = waits.add(waits.Wait(
            id="waitone", chat=chat.id, what="Check CI", then="Report",
            at=time.time() + 3600, next=time.time() + 3600,
            created=time.time()))
        command = "Never expose this raw command with secret"
        process = bgtasks.start(
            [sys.executable, "-u", "-c", "import time; time.sleep(30)"],
            shell=False, command=command, owner=chat.id,
            description="Build in background")
        finished = bgtasks.start(
            [sys.executable, "-u", "-c", "print('ok')"],
            shell=False, command="print", owner=chat.id,
            description="Completed test")
        deadline = time.time() + 5
        while finished.status == bgtasks.RUNNING and time.time() < deadline:
            time.sleep(.025)
        rows = by_key(session)
        key = f"schedule:{job['id']}"
        assert rows[key]["status"] == "scheduled"
        assert rows[key]["next"] > time.time()
        assert rows[f"wait:{wait.id}"]["action"] == "stop"
        assert rows[f"background:{process.id}"]["chat"] == chat.id
        assert rows[f"background:{finished.id}"]["status"] == "done"
        assert "ok" in rows[f"background:{finished.id}"]["result"]
        assert finished.read_to == 0
        assert command not in str(rows)
        assert taskinbox.action(session, key, "pause")["changed"]
        assert not workbench.tasks()[0]["on"]
        assert workbench.tasks()[0]["prompt"] == "Run tests"
        with pytest.raises(ValueError, match="changed"):
            taskinbox.action(session, key, "pause")
        assert taskinbox.action(session, key, "resume")["changed"]
        assert workbench.tasks()[0]["on"]
        assert taskinbox.action(session, f"wait:{wait.id}", "stop")["changed"]
        assert waits.find(wait.id).status == waits.CANCELLED
        key = f"background:{process.id}"
        assert taskinbox.action(session, key, "stop")["changed"]
        assert bgtasks.get(process.id).status == bgtasks.STOPPED
        assert by_key(session)[key]["action"] == ""
    finally:
        session.close()


def test_caller_private_remote_agent_results_and_shared_jobs(monkeypatch):
    monkeypatch.setattr(people, "enabled", lambda: True)
    monkeypatch.setattr(people, "known", lambda who: bool(who))
    with people.acting(people.OWNER):
        session = web.Session(watch=False)
        try:
            own = session.new_chat()
            own.title = "Owner private"
            shared = session.new_chat()
            shared.shared = True
            shared.title = "Shared"
            hidden = session.new_chat()
            hidden.incognito = True
            owner_agent = agent.SubAgent(
                id="owner-agent", task="Owner confidential job",
                person=people.OWNER, status=agent.DONE,
                result="Owner confidential result")
            member_agent = agent.SubAgent(
                id="member-agent", task="Member remote job",
                person="member", status=agent.DONE, model="@fixture/model",
                computer="Mac mini", remote={"execution": "remote_tools",
                                             "address": "private.invalid"},
                result="Member genuine result")
            hidden_agent = agent.SubAgent(
                id="hidden-agent", task="Private incognito",
                person=people.OWNER, status=agent.DONE)
            shared.agent_reports = {
                x.id: agent_reports.snapshot(x)
                for x in (owner_agent, member_agent)}
            hidden.agent_reports = {
                hidden_agent.id: agent_reports.snapshot(hidden_agent)}
            workbench.task_save({"name": "Private scheduled",
                                 "prompt": "Work", "schedule": "0 9 * * *"})
            waits.add(waits.Wait(id="shared-wait", chat=shared.id,
                                 what="Private ambiguous wait", then="Act"))
            bgtasks._tasks["shared-process"] = bgtasks.Task(
                id="shared-process", command="secret", owner=shared.id)
            bgtasks._tasks["agent-process"] = bgtasks.Task(
                id="agent-process", command="secret",
                owner="agent:member-agent", description="Member agent process")
            owner_rows = by_key(session)
            assert owner_rows["agent:owner-agent"]["result"] == (
                owner_agent.result)
            assert "agent:member-agent" not in owner_rows
            assert "agent:hidden-agent" not in owner_rows
            assert "wait:shared-wait" not in owner_rows
            with people.acting("member"):
                mine = session.new_chat()
                mine.title = "Member private chat"
                mine.busy = True
                rows = by_key(session)
                report = rows["agent:member-agent"]
                assert report["computer"] == "Mac mini"
                assert report["model"] == "@fixture/model"
                assert report["execution"] == "remote_tools"
                assert report["result"] == member_agent.result
                assert "private.invalid" not in str(rows)
                assert "Owner confidential" not in str(rows)
                assert "background:agent-process" in rows
                assert "background:shared-process" not in rows
                assert "chat:" + mine.id in rows
                assert "Owner private" not in str(rows)
                assert not any(r["kind"] == "schedule" for r in rows.values())
                for key in ("agent:owner-agent", "wait:shared-wait",
                            "background:shared-process"):
                    with pytest.raises(ValueError, match="unavailable"):
                        taskinbox.action(session, key, "stop")
        finally:
            session.close()


def test_running_agent_stop_uses_actual_agent_api(monkeypatch):
    session = web.Session(watch=False)
    try:
        chat = session.new_chat()
        entry = agent.SubAgent(id="remote-live", task="Remote tests",
                               computer="PC", model="model",
                               person=people.OWNER)
        monkeypatch.setattr(agent, "list_all", lambda: [entry])
        monkeypatch.setattr(agent, "status",
                            lambda ident: entry if ident == entry.id else None)
        monkeypatch.setattr(session, "ensure_watching", lambda: None)
        session.adopt(chat, {entry.id})
        stopped = []

        def stop(ident):
            assert ident == entry.id
            stopped.append(ident)
            entry.status = agent.FAILED
            entry.result = "Stopped."
            return True

        monkeypatch.setattr(agent, "stop", stop)
        assert by_key(session)["agent:remote-live"]["action"] == "stop"
        assert taskinbox.action(
            session, "agent:remote-live", "stop")["changed"]
        assert stopped == [entry.id]
        assert by_key(session)["agent:remote-live"]["action"] == ""
    finally:
        session.close()


def test_flow_stop_does_not_stop_a_different_run():
    flow = {"id": "demo", "name": "Demo", "runs": [
        {"id": "old", "state": "done"},
        {"id": "new", "state": "running", "steps": {}}]}
    flows._write([flow])
    assert not flows.stop("demo", run_id="old")
    assert flows.find("demo")["runs"][-1]["state"] == "running"
    assert flows.stop("demo", run_id="new")
    assert flows.find("demo")["runs"][-1]["state"] == "stopped"


def test_real_http_cookie_required_and_owner_action(monkeypatch):
    # No network from this fixture: requests are to the actual loopback
    # Flash HTTP server with its own fresh token and session.
    monkeypatch.setattr(sparks, "all_sparks", lambda: [])
    server = web.Server(0)
    th = threading.Thread(target=server.serve_forever,
                          kwargs={"poll_interval": .02}, daemon=True)
    th.start()
    try:
        task = workbench.task_save(
            {"name": "Auto report", "prompt": "Report",
             "schedule": "0 9 * * *"})["task"]

        def send(method, uri, headers=None, body=None):
            conn = http.client.HTTPConnection("127.0.0.1", server.port,
                                              timeout=5)
            conn.request(method, uri, json.dumps(body) if body else None,
                         headers or {})
            response = conn.getresponse()
            result = response.status, response.read(), response.getheader(
                "Set-Cookie")
            conn.close()
            return result

        body = {"name": "task-inbox"}
        token_headers = {"Content-Type": "application/json",
                         "X-Flash-Token": server.token}
        code, _, _ = send("POST", "/api/command", token_headers, body)
        assert code != 200
        code, _, cookie = send("GET", f"/?token={server.token}")
        assert code == 200 and cookie
        headers = {"Content-Type": "application/json",
                   "Cookie": cookie.split(";")[0]}
        code, raw, _ = send("POST", "/api/command", headers, body)
        assert code == 200
        row = next(x for x in json.loads(raw)["tasks"]
                   if x["key"] == "schedule:" + task["id"])
        assert row["status"] == "scheduled"
        code, raw, _ = send("POST", "/api/command", headers, {
            "name": "task-inbox-action", "arg": row["key"],
            "action": "pause"})
        assert code == 200 and json.loads(raw)["changed"]
        assert not workbench.tasks()[0]["on"]
    finally:
        server.shutdown()
        server.server_close()


def test_ios_personal_device_http_scopes(monkeypatch):
    monkeypatch.setattr(people, "enabled", lambda: True)
    monkeypatch.setattr(people, "known",
                        lambda who: who in (people.OWNER, "member"))
    monkeypatch.setattr(sparks, "all_sparks", lambda: [])
    with people.acting(people.OWNER):
        server = web.Server(0)
        owner_chat = server.session.new_chat()
        owner_chat.shared = True
        for ident, person in (("owner-private", people.OWNER),
                              ("member-private", "member")):
            report = agent.SubAgent(id=ident, task=ident, person=person,
                                    status=agent.DONE,
                                    result=ident + " result")
            owner_chat.agent_reports[ident] = agent_reports.snapshot(report)
        task = workbench.task_save({
            "name": "Owner schedule", "prompt": "Report",
            "schedule": "0 9 * * *"})["task"]
        code = web.command(server.session, {"name": "device-pair"})["code"]
    th = threading.Thread(target=server.serve_forever,
                          kwargs={"poll_interval": .02}, daemon=True)
    th.start()
    try:
        def send(path, body, key=""):
            conn = http.client.HTTPConnection("127.0.0.1", server.port,
                                              timeout=5)
            headers = {"Content-Type": "application/json",
                       "User-Agent": "FlashDevice/1.0 iOS"}
            if key:
                headers["X-Flash-Device"] = key
            conn.request("POST", path, json.dumps(body), headers)
            r = conn.getresponse()
            result = r.status, json.loads(r.read())
            conn.close()
            return result

        status, payload = send("/api/pair", {"code": code, "name": "iPhone"})
        assert status == 200
        ios = payload["key"]
        member = server.session.access.sign_in(
            "127.0.0.1", "FlashDevice/1.0 iOS", product="iOS", person="member")
        status, payload = send("/api/command", {"name": "task-inbox"}, ios)
        assert status == 200
        rows = {x["key"]: x for x in payload["tasks"]}
        assert rows["agent:owner-private"]["result"] == "owner-private result"
        assert "agent:member-private" not in rows
        schedule = "schedule:" + task["id"]
        assert rows[schedule]["action"] == "pause"
        status, payload = send("/api/command", {"name": "task-inbox"}, member)
        assert status == 200
        rows = {x["key"]: x for x in payload["tasks"]}
        assert rows["agent:member-private"]["result"] == (
            "member-private result")
        assert "agent:owner-private" not in rows and schedule not in rows
        action = {"name": "task-inbox-action", "arg": schedule,
                  "action": "pause"}
        assert send("/api/command", action, member)[0] != 200
        status, payload = send("/api/command", action, ios)
        assert status == 200 and payload["changed"]
        assert server.session.access.set_shared(
            server.session.access.about(ios)["id"], True)
        assert send("/api/command", {"name": "task-inbox"}, ios)[0] != 200
    finally:
        server.shutdown()
        server.server_close()
        server.session.close()
