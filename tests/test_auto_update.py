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
