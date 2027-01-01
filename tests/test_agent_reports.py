"""Agent results are retained independently of the model’s turns."""

import shutil
import threading

import pytest

from flash import agent, agent_reports, people, vault, web, workspace


def make_reports(session, monkeypatch):
    chat = session.new_chat()
    chat.log.append({"type": "user", "text": "Ask an agent"})
    row = agent.SubAgent(
        id="a0b1c2",
        task="Inspect <b>files</b>",
        person=people.OWNER,
        model="fixture-model",
        computer="Agent1",
        remote={
            "execution": "remote_tools",
            "address": "https://private.invalid",
        },
    )
    rows = [row]
    monkeypatch.setattr(agent, "list_all", lambda: rows[:])
    monkeypatch.setattr(
        agent,
        "status",
        lambda key: next((r for r in rows if r.id == key), None),
    )
    monkeypatch.setattr(session, "ensure_watching", lambda: None)
    session.adopt(chat, {row.id})
    return chat, row, rows


def test_results_persist_after_completion_and_restart(monkeypatch):
    session = web.Session(watch=False)
    reopened = None
    try:
        chat, row, _ = make_reports(session, monkeypatch)
        assert session.agent_list(chat.id)[0]["status"] == agent.RUNNING
        row.status = agent.DONE
        row.result = "First line\nActual second line\n" + "x" * 1500
        row.delivered = True
        session._sync_agent_reports(chat)
        assert chat.summary()["agent_count"] == 1
        assert chat.summary()["agent_running"] == 0
        saved = next(c for c in workspace.load_chats() if c["id"] == chat.id)
        assert saved["agent_reports"][row.id]["result"] == row.result
        assert "private.invalid" not in str(saved["agent_reports"])
        # Workers and their in-memory adoption map do not survive restart.
        monkeypatch.setattr(agent, "list_all", lambda: [])
        reopened = web.Session(watch=False)
        found = reopened.agent_list(chat.id)[0]
        assert found["result"] == row.result
        assert found["target"] == "Agent1"
        assert found["source"]
        assert found["execution"] == "remote_tools"
        assert "person" not in found
        reopened.clear_chat(reopened.chat(chat.id))
        assert reopened.agent_list(chat.id) == []
    finally:
        session.close()
        if reopened:
            reopened.close()


def test_shared_chat_results_are_caller_private(monkeypatch):
    monkeypatch.setattr(people, "enabled", lambda: True)
    monkeypatch.setattr(people, "known", lambda _who: True)
    with people.acting(people.OWNER):
        session = web.Session(watch=False)
        try:
            chat, row, rows = make_reports(session, monkeypatch)
            chat.shared = True
            row.status = agent.DONE
            row.result = "Owner result"
            session._sync_agent_reports(chat)
            with people.acting("member"):
                assert session.visible(chat)
                assert session.agent_list(chat.id) == []
                assert chat.summary()["agent_count"] == 0
                other = agent.SubAgent(
                    id="d3e4f5",
                    task="Member task",
                    person="member",
                    status=agent.DONE,
                    result="Member result",
                )
                rows.append(other)
                # A caller cannot adopt another person's live worker.
                session.adopt(chat, {row.id, other.id})
                assert [r["result"] for r in session.agent_list(chat.id)] == [
                    "Member result"
                ]
            assert [r["result"] for r in session.agent_list(chat.id)] == [
                "Owner result"
            ]
        finally:
            session.close()


def test_redacts_credentials_and_unknown_after_restart(monkeypatch):
    monkeypatch.setattr(
        vault,
        "scrub",
        lambda t: t.replace("known-private-value", "[hidden known]"),
    )
    row = agent.SubAgent(
        id="abcdef",
        task="Use known-private-value",
        person=people.OWNER,
        result=(
            "sk-" + "a" * 30 + "\n"
            "password: sample1234\n"
            "-----BEGIN PRIVATE KEY-----\nabc"
        ),
    )
    report = agent_reports.snapshot(row)
    assert "known-private-value" not in report["task"]
    assert "sample1234" not in report["result"]
    assert "sk-" not in report["result"]
    assert "BEGIN PRIVATE KEY" not in report["result"]
    restored = agent_reports.restore({row.id: report})[row.id]
    assert restored["status"] == "unknown"
    assert "before recording" in restored["result"]


def test_real_chat_panel_shows_completed_result(monkeypatch):
    try:
        from playwright.sync_api import Error, sync_playwright
    except ImportError:
        pytest.skip("Playwright not installed")
    server = web.Server(0)
    thread = threading.Thread(
        target=server.serve_forever,
        kwargs={"poll_interval": 0.02},
        daemon=True,
    )
    thread.start()
    try:
        chat, row, _ = make_reports(server.session, monkeypatch)
        row.status = agent.DONE
        row.result = "Actual agent reply\n<img src=x onerror=alert(1)>"
        server.session._sync_agent_reports(chat)
        with sync_playwright() as playwright:
            try:
                args = {"args": ["--no-sandbox"]}
                executable = shutil.which("chromium")
                if executable:
                    args["executable_path"] = executable
                browser = playwright.chromium.launch(**args)
            except Error as exc:
                pytest.skip(f"No local Chromium: {exc}")
            try:
                page = browser.new_page()
                page.add_init_script('localStorage.setItem('
                                     '"flash-setup-hidden", "1")')
                url = (
                    f"http://127.0.0.1:{server.server_address[1]}"
                    f"/c/{chat.id}?token={server.token}"
                )
                page.goto(url)
                page.locator("#agents-btn").wait_for(state="visible")
                assert (
                    "agent result"
                    in page.locator("#agents-count").inner_text()
                )
                page.locator("#agents-btn").click()
                card = page.locator(".agent-report-card")
                card.wait_for(state="visible")
                assert (
                    card.locator(".agent-report-status").inner_text()
                    == "Completed"
                )
                assert "Agent1" in card.locator(".agent-route").inner_text()
                assert card.locator(".agent-output").inner_text() == row.result
                assert card.locator("img").count() == 0
                assert (
                    "<b>files</b>"
                    in card.locator(".agent-report-head b").inner_text()
                )
                page.locator(".agent-results-close").click()
                page.reload()
                page.locator("#agents-btn").wait_for(state="visible")
                page.locator("#agents-btn").click()
                page.locator(".agent-output").wait_for(state="visible")
                assert (
                    "Actual agent reply"
                    in page.locator(".agent-output").inner_text()
                )
            finally:
                browser.close()
    finally:
        server.shutdown()
        server.server_close()


def test_actual_http_returns_completed_report_and_count(monkeypatch):
    import http.client
    import json

    server = web.Server(0)
    thread = threading.Thread(
        target=server.serve_forever,
        kwargs={"poll_interval": 0.02},
        daemon=True,
    )
    thread.start()
    try:
        chat, row, _ = make_reports(server.session, monkeypatch)
        row.status = agent.DONE
        row.result = "Line one\nActual line two\n" + "x" * 1200
        server.session._sync_agent_reports(chat)

        def get(path, signed_in=True):
            conn = http.client.HTTPConnection(
                "127.0.0.1", server.server_address[1], timeout=5
            )
            conn.request(
                "GET",
                path,
                headers=({"X-Flash-Token": server.token} if signed_in else {}),
            )
            reply = conn.getresponse()
            body = reply.read()
            conn.close()
            return reply.status, json.loads(
                body
            ) if reply.status == 200 else body

        status, info = get("/api/agents?chat=" + chat.id)
        assert status == 200
        assert info["agents"][0]["result"] == row.result
        assert "person" not in info["agents"][0]
        assert "private.invalid" not in str(info)
        status, state = get("/api/state?lite=1")
        assert status == 200
        summary = next(c for c in state["chats"] if c["id"] == chat.id)
        assert summary["agent_count"] == 1
        assert summary["agent_running"] == 0
        assert get("/api/agents?chat=" + chat.id, False)[0] == 403
    finally:
        server.shutdown()
        server.server_close()
