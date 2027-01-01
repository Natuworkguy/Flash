"""Unattended updates never accept work that cannot survive restart."""
import http.client
import json
import threading
import time

import pytest

from flash import maintenance, updater, web, workbench

SHA = "a" * 40
KEEPER_START = maintenance.Keeper.start


@pytest.fixture
def host(monkeypatch):
    updater.set_auto_update(True)
    monkeypatch.setattr(updater, "auto_update_reason", lambda: "")
    monkeypatch.setattr(updater, "channel", lambda: "dev")
    monkeypatch.setattr(updater, "status", lambda branch: {
        "ok": True, "available": True, "commit": SHA,
    })
    monkeypatch.setattr(web, "UPDATE_WAIT_LOOK", .02)
    monkeypatch.setattr(web, "RESTART_DELAY", .01)
    session = web.Session(watch=False)
    # Test fake installation and real host controller/gate. Never exec.
    session.updates.can_restart = True
    yield session
    session.close()
    maintenance.release()


def eventually(check):
    end = time.monotonic() + 6
    while not check() and time.monotonic() < end:
        time.sleep(.01)
    assert check()


def test_download_waits_for_chat_and_reserves_restart(host, monkeypatch):
    staged = threading.Event()
    installing = threading.Event()
    finish = threading.Event()
    restarted = threading.Event()
    sent = {}
    chat = host.new_chat()
    chat.busy = True

    def update(on_step, on_output, branch, before_install):
        staged.set()
        if not before_install(branch, SHA):
            return False, "Automatic update deferred; no install was started."
        assert maintenance.reserved()
        installing.set()
        finish.wait(5)
        return True, "Updated"

    def restart(**kwargs):
        assert maintenance.reserved()
        sent.update(kwargs)
        restarted.set()

    host.restart = restart
    monkeypatch.setattr(updater, "perform_update", update)
    assert host.auto_update_once()
    assert staged.wait(3)
    assert not installing.wait(.15)
    with maintenance.activity() as admitted:
        assert admitted  # downloading didn't interrupt new work
        chat.busy = False
        assert not installing.wait(.15)
    assert installing.wait(3)
    with maintenance.activity() as admitted:
        assert not admitted
    finish.set()
    assert restarted.wait(3)
    eventually(lambda: not maintenance.reserved())
    assert sent == {"installed": True}


def test_disabled_while_waiting_does_not_install(host, monkeypatch):
    chat = host.new_chat()
    chat.busy = True
    staged = threading.Event()
    ran = []
    host.restart = lambda **kw: ran.append(kw)

    def update(on_step, on_output, branch, before_install):
        staged.set()
        assert not before_install(branch, SHA)
        return False, "Automatic update deferred; no install was started."

    monkeypatch.setattr(updater, "perform_update", update)
    assert host.auto_update_once()
    assert staged.wait(3)
    updater.set_auto_update(False)
    eventually(lambda: not host.updates.automatic)
    assert not maintenance.reserved()
    assert host.updates.state == "idle"
    assert not ran


def test_wrong_downloaded_commit_never_reserves(host, monkeypatch):
    host.restart = lambda **kw: pytest.fail("unexpected restart")

    def update(on_step, on_output, branch, before_install):
        assert not before_install(branch, "b" * 40)
        return False, "Automatic update deferred; no install was started."

    monkeypatch.setattr(updater, "perform_update", update)
    assert host.auto_update_once()
    eventually(lambda: not host.updates.automatic)
    assert not maintenance.reserved()


def test_failed_install_unblocks_requests_and_pauses(host, monkeypatch):
    host.restart = lambda **kw: pytest.fail("unexpected restart")

    def update(on_step, on_output, branch, before_install):
        assert before_install(branch, SHA)
        return False, "Installer failed"

    monkeypatch.setattr(updater, "perform_update", update)
    assert host.auto_update_once()
    eventually(lambda: not host.updates.automatic)
    assert host.updates.auto_failed
    assert host.updates.state == "failed"
    assert not host.auto_update_once()
    with maintenance.activity() as admitted:
        assert admitted


def test_real_http_refuses_work_only_in_install_window(host):
    server = web.Server(0, session=host)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        assert maintenance.reserve_if_idle(list)
        conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=3)
        try:
            conn.request("POST", "/api/chat", body="{}",
                         headers={"Content-Type": "application/json"})
            reply = conn.getresponse()
            assert reply.status == 503
            assert "Try again" in json.loads(reply.read())["error"]
        finally:
            conn.close()
    finally:
        maintenance.release()
        server.shutdown()
        server.server_close()
        thread.join(3)


def test_scheduled_dispatch_does_not_mark_task_run_during_install(
        host, monkeypatch):
    # Existing workbench APIs are untouched; the host gates its call.
    task = {"name": "Reminder", "id": "same-task"}
    runs = []
    monkeypatch.setattr(workbench, "due", lambda now: [task])
    monkeypatch.setattr(workbench, "run_task",
                        lambda session, task, now: runs.append(task["id"]))
    assert maintenance.reserve_if_idle(list)
    maintenance.dispatch_due(host)
    assert not runs
    maintenance.release()
    maintenance.dispatch_due(host)
    assert runs == ["same-task"]


def test_voice_and_remote_lease_are_blockers(host, monkeypatch):
    from flash import remoteagent

    host.always.page_listening()
    monkeypatch.setattr(remoteagent, "active", lambda session: True)
    why = host.auto_update_blockers()
    assert "A voice conversation" in why
    assert "Remote agent access" in why
    assert not maintenance.reserve_if_idle(host.auto_update_blockers)


def test_cli_and_owner_setting_are_opt_in(host, capsys):
    from flash.cli import parse_args

    assert parse_args(["auto-update", "on"]).command == "auto-update"
    updater.set_auto_update(False)
    assert updater.auto_cli("status") == 0
    assert "off" in capsys.readouterr().out
    with pytest.raises(ValueError, match="signed-in browser"):
        web.command(host, {"name": "update-auto", "arg": "on"})
    host.restart = lambda **kw: None
    browser = host.access.sign_in("127.0.0.1", "Browser")
    assert web.command(host, {"name": "update-auto", "arg": "on"},
                       browser)["automatic"]
    assert not web.command(host, {"name": "update-auto", "arg": "off"},
                           browser)["automatic"]


def test_keeper_lifecycle_only_drains_between_existing_ticks(monkeypatch):
    """Stand-alone host stops a keeper without terminating active work."""
    from flash import sparks

    monkeypatch.setattr(maintenance.Keeper, "start", KEEPER_START)
    monkeypatch.setattr(sparks, "_keeper", None)
    runs = []
    in_tick = threading.Event()
    finish = threading.Event()

    def keep(stop):
        runs.append(stop)
        in_tick.set()
        finish.wait(3)
        stop.wait(3)

    monkeypatch.setattr(sparks, "_keep", keep)
    keeper = maintenance.Keeper()
    try:
        assert keeper.start()
        assert in_tick.wait(2)
        assert not keeper.drain()
        assert keeper.thread.is_alive()
        # Existing work is not cancelled; we wait until it finishes.
        finish.set()
        keeper.thread.join(2)
        assert keeper.drain()
        keeper.resume()
        eventually(lambda: len(runs) == 2)
        assert keeper.thread.is_alive()
    finally:
        keeper.close()
        keeper.thread.join(3)


def test_failed_update_resumes_drained_keeper(host, monkeypatch):
    from flash import sparks

    monkeypatch.setattr(maintenance.Keeper, "start", KEEPER_START)
    monkeypatch.setattr(sparks, "_keeper", None)
    runs = []

    def keep(stop):
        runs.append(stop)
        stop.wait(5)

    monkeypatch.setattr(sparks, "_keep", keep)
    keeper = maintenance.Keeper()
    assert keeper.start()
    host.spark_keeper = keeper
    host.updates.auto_cleanup = keeper.resume
    host.restart = lambda **kw: pytest.fail("failed install restarted")

    def update(on_step, on_output, branch, before_install):
        assert before_install(branch, SHA)
        assert not keeper.thread.is_alive()
        return False, "Installer failed"

    monkeypatch.setattr(updater, "perform_update", update)
    try:
        assert host.auto_update_once()
        eventually(lambda: len(runs) == 2)
        eventually(lambda: not host.updates.automatic)
        assert host.updates.auto_failed
        assert keeper.thread.is_alive()
    finally:
        keeper.close()
        keeper.thread.join(3)


def test_passive_wake_does_not_block_but_active_voice_does(host):
    host.always.page_listening(passive=True)
    assert host.always.page_has_microphone()
    assert "A voice conversation" not in host.auto_update_blockers()
    host.always.page_listening()
    assert "A voice conversation" in host.auto_update_blockers()


def test_queued_message_after_chat_job_runs(host, monkeypatch):
    started = threading.Event()
    finish = threading.Event()
    seen = []
    chat = host.new_chat()
    monkeypatch.setattr(web, "run_turn",
                        lambda session, chat, text, *a, **kw:
                        seen.append(text))

    def job():
        started.set()
        finish.wait(3)

    host._chat_job(chat, job)
    assert started.wait(2)
    host.send(chat, "queued after review")
    assert chat.pending
    finish.set()
    eventually(lambda: seen == ["queued after review"] and not chat.busy
               and not chat.queued)
    assert not chat.pending
    assert not host.auto_update_blockers()


def test_dead_or_absent_keeper_drains(monkeypatch):
    from flash import sparks

    monkeypatch.setattr(sparks, "_keeper", None)
    keeper = maintenance.Keeper()
    assert keeper.drain()
    assert keeper.pausing


def test_deleted_or_cleared_retry_does_not_block(host):
    first = host.new_chat()
    second = host.new_chat()
    host.resumable[first.id] = ""
    host.resumable[second.id] = ""
    assert "A failed turn waiting to be retried" in host.auto_update_blockers()
    host.clear_chat(first)
    host.delete_chat(second.id)
    assert "A failed turn waiting to be retried" not in (
        host.auto_update_blockers())


def test_wait_shows_generic_blockers_and_can_cancel(host, monkeypatch):
    chat = host.new_chat()
    chat.title = "Private title"
    chat.busy = True
    host.restart = lambda **kw: pytest.fail("unexpected restart")

    def update(on_step, on_output, branch, before_install):
        assert not before_install(branch, SHA)
        return False, "Automatic update deferred; no install was started."

    monkeypatch.setattr(updater, "perform_update", update)
    assert host.auto_update_once()
    eventually(lambda: bool(host.updates.wait_blockers))
    status = host.updates.snapshot()
    assert status["waiting"]
    assert "A chat reply or queued message" in status["wait_blockers"]
    assert "Private title" not in str(status["wait_blockers"])
    with pytest.raises(ValueError, match="signed-in browser"):
        web.command(host, {"name": "update-cancel-wait"})
    browser = host.access.sign_in("127.0.0.1", "Browser")
    web.command(host, {"name": "update-cancel-wait"}, browser)
    eventually(lambda: not host.updates.automatic)
    assert host.updates.state == "idle"
    assert "Cancelled" in host.updates.message
    assert chat.busy
    assert not maintenance.reserved()


def test_wait_times_out_without_install(host, monkeypatch):
    host.new_chat().busy = True
    host.restart = lambda **kw: pytest.fail("unexpected restart")
    monkeypatch.setattr(web, "UPDATE_WAIT_LIMIT", .06)

    def update(on_step, on_output, branch, before_install):
        assert not before_install(branch, SHA)
        return False, "Automatic update deferred; no install was started."

    monkeypatch.setattr(updater, "perform_update", update)
    assert host.auto_update_once()
    eventually(lambda: not host.updates.automatic)
    assert host.updates.state == "idle"
    assert "Timed out" in host.updates.message
    assert not maintenance.reserved()


def test_browser_wait_reason_and_cancel(host, monkeypatch):
    import os

    playwright = pytest.importorskip("playwright.sync_api")
    monkeypatch.setattr(web.providers, "every_model", lambda: [])
    chat = host.new_chat()
    chat.busy = True
    host.restart = lambda **kw: pytest.fail("unexpected restart")

    def update(on_step, on_output, branch, before_install):
        assert not before_install(branch, SHA)
        return False, "Automatic update deferred; no install was started."

    monkeypatch.setattr(updater, "perform_update", update)
    server = web.Server(0, session=host)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        with playwright.sync_playwright() as engine:
            options = {"executable_path": os.environ["TEST_CHROMIUM"]} \
                if os.getenv("TEST_CHROMIUM") else {"channel": "chrome"}
            try:
                browser = engine.chromium.launch(**options)
            except playwright.Error:
                pytest.skip("Chrome is not installed")
            try:
                page = browser.new_page()
                page.goto(server.url)
                page.wait_for_function("typeof renderUpdates === 'function'")
                page.evaluate("""() => {
                    document.getElementById('setup').hidden = true;
                    settingsTab = 'general'; view = 'settings'; drawPage();
                }""")
                assert host.auto_update_once()
                panel = page.locator(".updates-box")
                cancel = panel.get_by_role("button", name="Cancel waiting")
                cancel.wait_for()
                panel.get_by_text(
                    "Waiting for: A chat reply or queued message").wait_for(
                        timeout=5000)
                cancel.click()
                eventually(lambda: not host.updates.automatic)
                assert "Cancelled" in host.updates.message
                assert chat.busy
                assert not maintenance.reserved()
            finally:
                browser.close()
    finally:
        host.updates.wait_cancel.set()
        server.shutdown()
        server.server_close()
        worker.join(3)
