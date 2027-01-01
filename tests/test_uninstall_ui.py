"""The local uninstall UI never executes an actual package removal in tests."""
import http.client
import json
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from flash import maintenance, people, uninstall, uninstall_ui, updater, web


@pytest.fixture
def host(monkeypatch, tmp_path):
    target = updater.InstallTarget("virtual environment", tmp_path,
                                   tmp_path / "flash", "/fake/python")
    monkeypatch.setattr(uninstall_ui, "package_plan", lambda: (target, ""))
    monkeypatch.setattr(web.providers, "every_model", lambda: [])
    monkeypatch.setattr(web.speechdirect, "resume", lambda: None)
    session = web.Session(watch=False)
    session.access = web.Access()
    session.ui_uninstall_standalone = True
    session.auto_update_blockers = lambda: []
    stopped = threading.Event()
    session.stop_server = stopped.set
    srv = web.Server(0, session=session)
    thread = threading.Thread(target=srv.serve_forever, daemon=True,
                              kwargs={"poll_interval": .01})
    thread.start()
    browser = session.access.sign_in("127.0.0.1", "Browser")
    other = session.access.sign_in("127.0.0.1", "Other browser")
    try:
        yield srv, browser, other, target, stopped
    finally:
        if stopped.is_set() or session.pending_uninstall is not None:
            maintenance.release()
        srv.shutdown()
        srv.server_close()
        thread.join(2)


def ask(host, method, body=None, *, browser=None, headers=None,
        path="/api/uninstall"):
    srv, owned, _, _, _ = host
    key = owned if browser is None else browser
    conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)
    sent = {"Origin": f"http://127.0.0.1:{srv.port}",
            "Content-Type": "application/json",
            "Cookie": f"{srv.cookie_name}={key}",
            "Sec-Fetch-Site": "same-origin"}
    sent.update(headers or {})
    conn.request(method, path, body=json.dumps(body) if body else None,
                 headers=sent)
    response = conn.getresponse()
    data = response.read()
    conn.close()
    try:
        return response.status, json.loads(data)
    except ValueError:
        return response.status, {}


def prepare(host, **kwargs):
    status, result = ask(host, "POST", {"do": "prepare", **kwargs})
    assert status == 200
    return result


def confirm(host, proof, **kwargs):
    return ask(host, "POST", {"do": "confirm", **proof}, **kwargs)


def test_local_cookie_and_origin_only(host, monkeypatch):
    server = host[0]
    body = {"do": "status"}
    assert ask(host, "POST", body)[1]["available"] is True
    assert ask(host, "GET", None)[0] != 200
    assert ask(host, "POST", body, browser="")[0] == 403
    assert ask(host, "POST", body, browser="", headers={
        "X-Flash-Token": server.token})[0] != 200
    assert ask(host, "POST", body, headers={
        "Origin": "https://elsewhere.test"})[0] != 200
    assert ask(host, "POST", body, headers={"Origin": ""})[0] != 200
    assert ask(host, "POST", body, headers={
        "X-Forwarded-For": "203.0.113.2"})[0] != 200
    assert ask(host, "POST", body, headers={
        "Sec-Fetch-Site": "cross-site"})[0] != 200
    server.lan = True
    assert ask(host, "POST", body, headers={
        "Host": f"127.0.0.2:{server.port}",
        "Origin": f"http://127.0.0.2:{server.port}"})[0] != 200
    device = server.session.access.sign_in(
        "127.0.0.1", "FlashDevice/1", product="phone")
    assert ask(host, "POST", body, browser=device)[0] != 200
    monkeypatch.setattr(people, "enabled", lambda: True)
    monkeypatch.setattr(people, "known", lambda person: True)
    for person in ("member", "admin"):
        monkeypatch.setattr(people, "role_of", lambda p: person)
        key = server.session.access.sign_in(
            "127.0.0.1", "Browser", person=person)
        assert ask(host, "POST", body, browser=key)[0] != 200
    assert server.session.pending_uninstall is None


def test_wrong_phrase_cookie_replay_and_keep_default(host):
    assert ask(host, "POST", {"do": "confirm", "phrase":
                              "UNINSTALL FLASH"})[0] != 200
    assert ask(host, "POST", {"do": "prepare", "purge": "true"})[0] != 200
    info = prepare(host)
    assert info["phrase"] == "UNINSTALL FLASH"
    assert confirm(host, info, browser=host[2])[0] != 200
    assert confirm(host, {**info, "phrase": "uninstall flash"})[0] != 200
    assert confirm(host, info)[0] != 200
    info = prepare(host)
    assert confirm(host, {**info, "purge": True}) == (
        200, {"scheduled": True})
    assert host[0].session.pending_uninstall == uninstall_ui.Plan(host[3],
                                                                  False)
    assert confirm(host, info)[0] != 200
    assert host[4].wait(2)


def test_purge_requires_distinct_phrase_and_is_bound(host):
    info = prepare(host, purge=True)
    assert info["phrase"] == "UNINSTALL FLASH AND DELETE DATA"
    assert confirm(host, {**info, "phrase": "UNINSTALL FLASH"})[0] != 200
    info = prepare(host, purge=True)
    assert confirm(host, {**info, "purge": False})[0] == 200
    assert host[0].session.pending_uninstall.purge is True
    assert host[4].wait(2)


def test_expired_and_busy_never_remove(host, monkeypatch):
    monkeypatch.setattr(uninstall_ui, "TTL", -1)
    info = prepare(host)
    assert confirm(host, info)[0] != 200
    monkeypatch.setattr(uninstall_ui, "TTL", 120)
    info = prepare(host)
    host[0].session.auto_update_blockers = lambda: ["Chat"]
    assert confirm(host, info)[0] != 200
    assert not maintenance.reserved()
    assert host[0].session.pending_uninstall is None
    assert not host[4].is_set()
    host[0].session.ui_uninstall_standalone = False
    assert ask(host, "POST", {"do": "status"})[1]["available"] is False
    assert ask(host, "POST", {"do": "prepare"})[0] != 200


def test_worker_cleanup_keeps_profile_and_never_touches_backups(
        monkeypatch, tmp_path):
    target = updater.InstallTarget("virtual environment", tmp_path,
                                   tmp_path / "flash", "/fake/python")
    profile = tmp_path / ".flash"
    profile.mkdir()
    (profile / "chat.json").write_text("keep")
    backup = tmp_path / ".flash-backups"
    backup.mkdir()
    (backup / "snapshot").write_text("keep")
    outside = tmp_path / "project.txt"
    outside.write_text("keep")
    monkeypatch.setattr(uninstall_ui, "package_plan", lambda: (target, ""))
    monkeypatch.setattr(uninstall, "DATA", profile)
    monkeypatch.setattr(uninstall, "_services", lambda say: None)
    monkeypatch.setattr(uninstall, "_scheme", lambda: "")
    monkeypatch.setattr(uninstall, "_shortcut", lambda: "")
    commands = []
    monkeypatch.setattr(uninstall_ui.subprocess, "run",
                        lambda command, **kwargs: (
                            commands.append(command) or
                            SimpleNamespace(returncode=0)))
    assert uninstall_ui.finish(uninstall_ui.Plan(target, False))
    assert (profile / "chat.json").exists()
    assert uninstall_ui.finish(uninstall_ui.Plan(target, True))
    assert not profile.exists()
    assert (backup / "snapshot").exists() and outside.exists()
    assert commands == [["/fake/python", "-m", "pip", "uninstall",
                         "--yes", "flash"]] * 2


def test_worker_is_bound_to_detected_target(monkeypatch, tmp_path):
    target = updater.InstallTarget("virtual environment", tmp_path,
                                   tmp_path / "flash", "/fake/python")
    monkeypatch.setattr(uninstall_ui, "package_plan", lambda: (target, ""))
    monkeypatch.setattr(uninstall_ui.os, "getppid", lambda: 999)
    monkeypatch.setattr(uninstall_ui, "_another_host", lambda: False)
    finished = []
    monkeypatch.setattr(uninstall_ui, "finish",
                        lambda plan: finished.append(plan) or True)
    assert uninstall_ui._worker(["1", "pipx", str(target.package),
                                 "keep"]) == 1
    assert uninstall_ui._worker(["1", target.kind, str(target.package),
                                 "keep"]) == 0
    assert finished == [uninstall_ui.Plan(target, False)]
    monkeypatch.setattr(uninstall_ui, "_another_host", lambda: True)
    assert uninstall_ui._worker(["1", target.kind, str(target.package),
                                 "keep"]) == 1
    assert len(finished) == 1


def test_settings_marks_final_action_disabled_and_typed():
    page = Path(web.__file__).parent / "web" / "index.html"
    source = page.read_text(encoding="utf-8")
    assert 'drawUninstall(body);' in source
    assert 'value="keep" checked' in source
    assert 'data-final disabled hidden' in source
    assert 'input.value !== challenge.phrase' in source
    assert 'cancel.focus();' in source


def test_real_browser_uninstall_review(host):
    import os

    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as engine:
        options = {"executable_path": os.environ["TEST_CHROMIUM"]} \
            if os.getenv("TEST_CHROMIUM") else {"channel": "chrome"}
        try:
            browser = engine.chromium.launch(**options)
        except playwright.Error:
            pytest.skip("Chrome is not installed")
        try:
            context = browser.new_context()
            page = context.new_page()
            page.goto(host[0].url)
            page.wait_for_function("typeof drawUninstall === 'function'")
            # Enter the real General settings in the signed-in page.
            page.evaluate("""() => {
                document.getElementById('setup').hidden = true;
                settingsTab = 'general'; view = 'settings'; drawPage();
            }""")
            panel = page.locator(".uninstall-settings")
            panel.wait_for()
            assert not panel.locator("button").is_visible()
            panel.locator("summary").click()
            review = panel.get_by_role("button", name="Review uninstall…")
            review.click(timeout=10000)
            dialog = page.locator(".uninstall-dialog")
            assert dialog.locator('input[value="keep"]').is_checked()
            dialog.get_by_role("button", name="Continue").click()
            field = dialog.locator("[data-confirmation]")
            field.wait_for()
            final = dialog.locator("[data-final]")
            assert final.is_disabled()
            field.fill("uninstall flash")
            assert final.is_disabled()
            field.fill("UNINSTALL FLASH")
            assert final.is_enabled()
            dialog.get_by_role("button", name="Cancel").click()
            assert host[0].session.pending_uninstall is None
            review.click()
            dialog.get_by_role("button", name="Continue").click()
            field.fill("UNINSTALL FLASH")
            final.click()
            page.get_by_text("Flash is closing to uninstall").wait_for()
            assert host[0].session.pending_uninstall.purge is False
            assert host[4].wait(2)
        finally:
            browser.close()


def test_pipx_target_uses_current_custom_home(monkeypatch, tmp_path):
    home = tmp_path / "pipx"
    prefix = home / "venvs" / "flash"
    target = updater.InstallTarget("pipx", prefix, prefix / "flash",
                                   str(prefix / "bin" / "python"))
    monkeypatch.setattr(updater, "current_installation", lambda: target)
    monkeypatch.setattr(updater, "_owned_writable", lambda path: True)
    monkeypatch.setattr(updater, "pipx_command", lambda: ["/fake/pipx"])
    monkeypatch.delenv("PIPX_BIN_DIR", raising=False)
    assert uninstall_ui.package_plan() == (target, "")
    cleanup = []
    monkeypatch.setattr(uninstall, "run",
                        lambda **kwargs: cleanup.append(kwargs))
    calls = []
    monkeypatch.setattr(uninstall_ui.subprocess, "run",
                        lambda command, **kwargs: (
                            calls.append((command, kwargs)) or
                            SimpleNamespace(returncode=0)))
    assert uninstall_ui.finish(uninstall_ui.Plan(target, False))
    assert cleanup[0]["purge"] is False
    assert cleanup[0]["package"] is False
    assert calls[0][0] == ["/fake/pipx", "uninstall", "flash"]
    assert calls[0][1]["env"]["PIPX_HOME"] == str(home)
    monkeypatch.setattr(updater, "_owned_writable", lambda path: False)
    assert uninstall_ui.package_plan()[0] is None
    monkeypatch.setattr(updater, "current_installation", lambda: None)
    assert uninstall_ui.package_plan()[0] is None
