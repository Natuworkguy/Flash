"""Tests for one Flash shared by a team: accounts, roles, and what is whose."""

import http.client
import json
import threading

import pytest

from flash import (
    access,
    memory,
    page_prefs,
    people,
    usermodel,
    web,
    workspace,
)


@pytest.fixture(autouse=True)
def nobody_acting():
    people.set_acting(None)
    people._tried.clear()
    yield
    people.set_acting(None)


@pytest.fixture
def team():
    people.turn_on("Nathan")
    return people


def joined(role=people.MEMBER, name="Sam", password="correct horse"):
    code = people.invite(people.OWNER, role)
    return people.join(code, name, password, "10.0.0.2")


# --- The accounts --------------------------------------------------------


def test_with_no_team_everyone_is_the_owner():
    assert not people.enabled()
    assert people.is_admin("anyone")
    assert people.can_see("someone", False, "someone else")
    assert people.home("someone") is None
    assert people.me()["team"] is False


def test_an_invite_makes_an_account_once(team):
    code = people.invite(people.OWNER)
    sam = people.join(code, "Sam", "correct horse", "10.0.0.2")

    assert people.role_of(sam) == people.MEMBER
    assert people.name_of(sam) == "Sam"
    with pytest.raises(people.TeamError):
        people.join(code, "Kim", "correct horse", "10.0.0.3")


def test_a_password_is_kept_only_as_a_hash(team):
    joined(password="correct horse")
    kept = (workspace.store() / people.FILE).read_text(encoding="utf-8")

    assert "correct horse" not in kept


def test_signing_in_takes_the_right_password(team):
    sam = joined()

    assert people.sign_in("sam", "correct horse", "10.0.0.2") == sam
    with pytest.raises(people.TeamError):
        people.sign_in("Sam", "wrong one!", "10.0.0.9")


def test_too_many_wrong_passwords_wait(team):
    joined()
    for _ in range(people.TRIES):
        with pytest.raises(people.TeamError):
            people.sign_in("Sam", "wrong one!", "10.0.0.9")

    with pytest.raises(people.TeamError, match="Too many"):
        people.sign_in("Sam", "correct horse", "10.0.0.9")
    # Another address is not held up by it.
    assert people.sign_in("Sam", "correct horse", "10.0.0.2")


def test_a_short_password_or_a_taken_name_is_refused(team):
    with pytest.raises(people.TeamError, match="8"):
        joined(password="short")
    joined(name="Sam")
    with pytest.raises(people.TeamError, match="name"):
        joined(name="sam")
    with pytest.raises(people.TeamError, match="name"):
        joined(name="Nathan")


def test_only_the_owner_makes_admins(team):
    admin = joined(people.ADMIN, name="Ada")
    member = joined(name="Sam")

    with pytest.raises(people.TeamError):
        people.invite(admin, people.ADMIN)
    with pytest.raises(people.TeamError):
        people.set_role(admin, member, people.ADMIN)
    with pytest.raises(people.TeamError):
        people.invite(member, people.MEMBER)
    people.set_role(people.OWNER, member, people.ADMIN)
    assert people.role_of(member) == people.ADMIN


def test_an_admin_manages_members_only(team):
    admin = joined(people.ADMIN, name="Ada")
    other = joined(people.ADMIN, name="Bo")
    member = joined(name="Sam")

    assert people.may_manage(admin, member)
    assert not people.may_manage(admin, other)
    assert not people.may_manage(admin, people.OWNER)
    people.remove(admin, member)
    assert not people.known(member)


def test_a_password_reset_never_exposes_the_old_or_new_password(team):
    sam = joined()
    ada = joined(people.ADMIN, name="Ada")
    before = people._read()["people"][sam]
    people.reset_password(ada, sam, "replacement horse")
    after = people._read()["people"][sam]
    assert before["salt"] != after["salt"]
    assert before["hash"] != after["hash"]
    assert people.credential_version(sam)
    assert "credential_version" not in people.listing()[1]
    kept = (workspace.store() / people.FILE).read_text(encoding="utf-8")
    assert "correct horse" not in kept and "replacement horse" not in kept
    assert people.sign_in("Sam", "replacement horse", "10.0.0.2") == sam
    with pytest.raises(people.TeamError):
        people.sign_in("Sam", "correct horse", "10.0.0.2")
    with pytest.raises(people.TeamError, match="current password"):
        people.set_password(sam, "another horse", "correct horse")
    people.set_password(sam, "another horse", "replacement horse")
    assert people.sign_in("Sam", "another horse", "10.0.0.2") == sam


def test_a_password_reset_has_the_same_hierarchy_as_managing_people(team):
    sam = joined()
    ada = joined(people.ADMIN, name="Ada")
    bo = joined(people.ADMIN, name="Bo")
    denied = [(sam, ada), (sam, sam), (ada, ada), (ada, bo),
              (ada, people.OWNER), (people.OWNER, people.OWNER),
              (people.GUEST, sam)]
    for by, target in denied:
        with pytest.raises(people.TeamError):
            people.reset_password(by, target, "replacement horse")
    with pytest.raises(people.TeamError):
        people.reset_password(people.OWNER, "unknown", "replacement horse")
    with pytest.raises(people.TeamError, match="8"):
        people.reset_password(ada, sam, "short")
    assert people.sign_in("Sam", "correct horse", "10.0.0.2") == sam
    people.reset_password(people.OWNER, bo, "replacement horse")
    assert people.sign_in("Bo", "replacement horse", "10.0.0.2") == bo


def test_a_members_turns_ask_at_least_as_the_owner_allows(team):
    sam = joined()

    assert people.mode_for(sam, "", "ultra") == "careful"
    assert people.mode_for(sam, "auto", "ask") == "careful"
    assert people.mode_for(sam, "ask", "ultra") == "ask"
    assert people.mode_for(people.OWNER, "", "ultra") == ""
    people.set_member_mode("auto")
    assert people.mode_for(sam, "", "ultra") == "auto"


def test_each_person_keeps_their_own_memory_profile_and_look(
        team, monkeypatch, tmp_path):
    monkeypatch.setattr(memory, "MEMORY_PATH", tmp_path / "owner.md")
    sam = joined()

    memory.add_memory("The owner likes tea.")
    page_prefs.put("theme", "dark")
    with people.acting(sam):
        memory.add_memory("Sam likes coffee.")
        assert memory.list_memory() == ["Sam likes coffee."]
        assert usermodel.path().parent == people.home(sam)
        assert page_prefs.read() == {}
    assert memory.list_memory() == ["The owner likes tea."]
    assert page_prefs.read() == {"theme": "dark"}


def test_turning_it_off_keeps_the_accounts(team):
    sam = joined()
    people.turn_off()

    assert not people.enabled()
    with pytest.raises(people.TeamError):
        people.sign_in("Sam", "correct horse", "10.0.0.2")
    people.turn_on("Nathan")
    assert people.sign_in("Sam", "correct horse", "10.0.0.2") == sam


# --- What is whose -------------------------------------------------------


def test_a_private_chat_is_its_persons_alone(team):
    session = web.Session(watch=False)
    sam = joined()
    mine = session.new_chat()
    with people.acting(sam):
        theirs = session.new_chat()
        assert theirs.owner == sam
        with pytest.raises(KeyError):
            session.chat(mine.id)
        assert [c["id"] for c in session.state(lite=True)["chats"]] == [
            theirs.id]
    with people.acting(people.OWNER):
        with pytest.raises(KeyError):
            session.chat(theirs.id)
        theirs.shared = True
        assert session.chat(theirs.id) is theirs


def test_a_chats_events_reach_only_those_who_see_it(team):
    session = web.Session(watch=False)
    sam = joined()
    owners_key = session.access.sign_in("127.0.0.1", "agent")
    sams_key = session.access.sign_in("10.0.0.2", "agent", person=sam)
    owner_feed = session.hub.subscribe(owners_key)
    sam_feed = session.hub.subscribe(sams_key)
    chat = session.new_chat()

    session.emit(chat, {"type": "note", "text": "private"})
    assert sam_feed.empty()
    assert not owner_feed.empty()
    chat.shared = True
    session.emit(chat, {"type": "note", "text": "for all"})
    assert not sam_feed.empty()


def test_a_project_is_private_until_shared(team):
    session = web.Session(watch=False)
    sam = joined()
    with people.acting(sam):
        made = web.command(session, {
            "name": "project-new", "arg": str(access.own_folder()),
            "label": "Sam's"})
    assert made["owner"] == sam
    with people.acting(people.OWNER):
        assert made["id"] not in [p["id"] for p in
                                  session.state(lite=True)["projects"]]
        with pytest.raises(ValueError):
            web.command(session, {"name": "project-share",
                                  "arg": made["id"], "shared": True})
    with people.acting(sam):
        web.command(session, {"name": "project-share", "arg": made["id"],
                              "shared": True})
    with people.acting(people.OWNER):
        assert made["id"] in [p["id"] for p in
                              session.state(lite=True)["projects"]]


def test_a_member_uses_flash_but_does_not_run_it(team):
    session = web.Session(watch=False)
    sam = joined()
    with people.acting(sam):
        assert web.command(session, {"name": "new"})["chat"]
        assert "scenes" in web.command(session, {"name": "backgrounds"})
        with pytest.raises(ValueError, match="owner"):
            web.command(session, {"name": "model", "arg": "other-model"})
        with pytest.raises(ValueError, match="owner"):
            web.command(session, {"name": "remember-browsers", "arg": "on"})


def test_only_its_person_shares_or_deletes_a_chat(team):
    session = web.Session(watch=False)
    sam = joined()
    chat = session.new_chat()
    chat.shared = True
    with people.acting(sam):
        with pytest.raises(ValueError):
            web.command(session, {"name": "chat-share", "arg": "off",
                                  "chat": chat.id})
        with pytest.raises(ValueError):
            web.command(session, {"name": "delete", "chat": chat.id})
    assert chat.id in session.chats


def test_a_members_chat_mode_is_held_to_the_owners(team, monkeypatch):
    session = web.Session(watch=False)
    sam = joined()
    with people.acting(sam):
        chat = session.new_chat()
        with pytest.raises(ValueError, match="careful"):
            web.command(session, {"name": "chat-mode", "arg": "auto",
                                  "chat": chat.id})
    web.extensions.turn_from[chat.id] = {"person": sam}
    # Flash itself runs without asking: a member's turn still asks.
    from flash import ai
    monkeypatch.setattr(ai, "mode", lambda: "auto")
    try:
        assert web.turn_person(chat) == sam
        assert web.turn_mode(chat, sam) == "careful"
        assert "Sam" in people.turn_note(sam)
    finally:
        web.extensions.turn_from.pop(chat.id, None)


# --- Signing in at the address -------------------------------------------


@pytest.fixture
def server():
    srv = web.Server(0)
    thread = threading.Thread(target=srv.serve_forever,
                              kwargs={"poll_interval": 0.02}, daemon=True)
    thread.start()
    yield srv
    srv.shutdown()
    srv.server_close()


def call(srv, method, path, body=None, headers=None):
    port = srv.server_address[1]
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    sent = {"Host": f"127.0.0.1:{port}", **(headers or {})}
    if body is not None:
        sent["Content-Type"] = "application/json"
    conn.request(method, path,
                 body=json.dumps(body) if body is not None else None,
                 headers=sent)
    response = conn.getresponse()
    data = response.read()
    conn.close()
    call.last = response
    return response.status, data


def as_owner(srv, name, **more):
    return call(srv, "POST", "/api/command", {"name": name, **more},
                {"X-Flash-Token": srv.token})


def test_no_sign_in_page_without_a_team(server):
    assert call(server, "GET", "/signin")[0] == 403
    assert call(server, "POST", "/api/signin",
                {"name": "x", "password": "y"})[0] == 403


def test_a_person_joins_by_link_and_signs_in_again(server):
    assert as_owner(server, "people-on", arg="Nathan")[0] == 200
    status, body = as_owner(server, "people-invite", arg="member")
    path = json.loads(body)["path"]

    status, page = call(server, "GET", path)
    assert status == 200 and b"Join" in page
    code = path.split("code=")[1]
    status, _ = call(server, "POST", "/api/join",
                     {"code": code, "name": "Sam",
                      "password": "correct horse"})
    assert status == 200
    jar = call.last.getheader("Set-Cookie").split(";")[0]
    assert "HttpOnly" in call.last.getheader("Set-Cookie")

    status, state = call(server, "GET", "/api/state?lite=1",
                         headers={"Cookie": jar})
    assert status == 200
    assert json.loads(state)["me"]["name"] == "Sam"

    # A page with no key on a team gets the way in, not the expired link.
    status, page = call(server, "GET", "/")
    assert status == 403 and b"Sign in to Flash" in page
    status, _ = call(server, "POST", "/api/signin",
                     {"name": "Sam", "password": "correct horse"})
    assert status == 200


def test_someone_taken_off_the_team_is_locked_out(server):
    as_owner(server, "people-on", arg="Nathan")
    code = json.loads(as_owner(server, "people-invite")[1])["code"]
    call(server, "POST", "/api/join",
         {"code": code, "name": "Sam", "password": "correct horse"})
    jar = call.last.getheader("Set-Cookie").split(";")[0]
    sam = next(p["id"] for p in people.listing() if p["name"] == "Sam")

    assert as_owner(server, "people-remove", arg=sam)[0] == 200
    assert call(server, "GET", "/api/state",
                headers={"Cookie": jar})[0] == 403


def _account(srv, name, role="member"):
    code = json.loads(as_owner(srv, "people-invite", arg=role)[1])["code"]
    status, _ = call(srv, "POST", "/api/join", {
        "code": code, "name": name, "password": "correct horse"})
    assert status == 200
    jar = call.last.getheader("Set-Cookie").split(";")[0]
    person = next(p["id"] for p in people.listing() if p["name"] == name)
    return person, jar


def test_admin_password_reset_revokes_only_the_targets_sessions(server):
    as_owner(server, "people-on", arg="Nathan")
    ada, admin = _account(server, "Ada", "admin")
    sam, user = _account(server, "Sam")
    access = server.session.access
    device = access.sign_in("10.0.0.4", "FlashDevice/1.0 watchOS",
                            person=sam)
    old_device_feed = server.session.hub.subscribe(device)
    token = access.token_for(sam, "bot")
    # A stale remembered-browser snapshot can't bring back the old keys.
    restored = web.Access(access.token, dict(access._browsers))

    reset = {"name": "people-password-reset", "arg": sam,
             "password": "replacement horse"}
    assert call(server, "POST", "/api/command", reset,
                {"Cookie": admin})[0] == 200
    state = call(server, "GET", "/api/state?lite=1",
                 headers={"Cookie": admin})[1]
    assert json.loads(state)["me"]["id"] == ada
    assert call(server, "GET", "/api/state?lite=1",
                headers={"Cookie": user})[0] == 403
    assert call(server, "GET", "/api/state?lite=1",
                headers={"X-Flash-Device": device})[0] == 403
    assert call(server, "GET", "/api/state?lite=1",
                headers={"X-Flash-Token": token})[0] == 403
    assert old_device_feed.get_nowait() is None
    assert restored.browser(device, "10.0.0.4") is None
    assert not restored.about(device)
    assert restored.token_person(token) == ("", "")
    assert not server.session._allows(device, {"type": "browsers"})
    assert call(server, "POST", "/api/signin", {
        "name": "Sam", "password": "correct horse"})[0] == 403
    assert call(server, "POST", "/api/signin", {
        "name": "Sam", "password": "replacement horse"})[0] == 200
    new = call.last.getheader("Set-Cookie").split(";")[0]
    assert call(server, "GET", "/api/state?lite=1",
                headers={"Cookie": new})[0] == 200
    assert access.token_person(access.token_for(sam, "bot")) == (sam, "bot")


def test_reset_command_checks_the_authenticated_admin_and_target(server):
    as_owner(server, "people-on", arg="Nathan")
    ada, admin = _account(server, "Ada", "admin")
    bo, _ = _account(server, "Bo", "admin")
    sam, user = _account(server, "Sam")

    def reset(target, headers, password="replacement horse"):
        return call(server, "POST", "/api/command", {
            "name": "people-password-reset", "arg": target,
            "password": password, "by": people.OWNER}, headers)[0]

    assert reset(sam, {"Cookie": user}) == 400
    assert reset(bo, {"Cookie": admin}) == 400
    assert reset(people.OWNER, {"Cookie": admin}) == 400
    assert reset(ada, {"Cookie": admin}) == 400
    assert reset(sam, {"Cookie": admin}, "short") == 400
    token = server.session.access.token_for(ada, "bot")
    assert reset(sam, {"X-Flash-Token": token}) == 400
    assert call(server, "GET", "/api/state?lite=1",
                headers={"Cookie": user})[0] == 200
    assert reset(bo, {"X-Flash-Token": server.token}) == 200


def test_reset_password_from_the_people_settings_in_a_real_browser(server):
    import shutil

    sync_api = pytest.importorskip("playwright.sync_api")
    as_owner(server, "people-on", arg="Nathan")
    _, admin = _account(server, "Ada", "admin")
    _account(server, "Bo", "admin")
    _account(server, "Sam")
    base = f"http://127.0.0.1:{server.server_address[1]}"
    key, value = admin.split("=", 1)
    with sync_api.sync_playwright() as playwright:
        browser = None
        choices = [{"channel": "chrome"}, {"channel": "msedge"}, {}]
        chromium = shutil.which("chromium")
        if chromium:
            choices.append({"executable_path": chromium})
        for choice in choices:
            try:
                browser = playwright.chromium.launch(**choice)
                break
            except sync_api.Error:
                continue
        if browser is None:
            pytest.skip("needs Chrome, Edge or Chromium")
        try:
            page = browser.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(error.message))
            page.context.add_cookies([
                {"name": key, "value": value, "url": base}])
            page.goto(base)
            page.wait_for_function("typeof info === 'object' && !loading")
            page.evaluate("""() => {
                document.getElementById('setup').hidden = true;
                settingsTab = 'people'; view = 'settings'; drawPage();
            }""")
            row = page.locator(".team-list .setting-row").filter(
                has_text="Sam")
            row.get_by_role("button", name="Reset password").click()
            assert page.locator(".team-list .setting-row").filter(
                has_text="Bo").get_by_role(
                    "button", name="Reset password").count() == 0
            form = page.locator(".team-reset-password")
            fields = form.locator('input[type="password"]')
            fields.nth(0).fill("replacement horse")
            fields.nth(1).fill("different horse")
            assert not form.evaluate("(form) => form.checkValidity()")
            fields.nth(1).fill("replacement horse")
            form.get_by_role("button", name="Reset password").click()
            form.wait_for(state="detached")
            assert not errors
            assert people.sign_in("Sam", "replacement horse", "10.0.0.2")
        finally:
            browser.close()


def test_a_member_cannot_answer_for_the_owner(server):
    as_owner(server, "people-on", arg="Nathan")
    code = json.loads(as_owner(server, "people-invite")[1])["code"]
    call(server, "POST", "/api/join",
         {"code": code, "name": "Sam", "password": "correct horse"})
    jar = call.last.getheader("Set-Cookie").split(";")[0]
    session = server.session
    chat = session.new_chat()
    chat.shared = True
    session.asks["q1"] = web.Ask(id="q1", chat=chat.id, question="Run it?")

    status, _ = call(server, "POST", "/api/answer",
                     {"id": "q1", "answer": "y"}, {"Cookie": jar})
    assert status == 400
    assert session.asks["q1"].answer is None


def test_join_asks_for_a_code_when_the_link_has_none():
    # The invite code alone is enough: /join shows a box for it.
    assert 'id="code"' in web.TEAM_PAGE
    assert "Have an invite code?" in web.TEAM_PAGE


def test_paired_devices_are_not_listed_as_signed_in_browsers():
    from pathlib import Path

    page = (Path(web.__file__).parent / "web" / "index.html").read_text(
        encoding="utf-8")
    start = page.index("async function renderBrowsers(")
    body = page[start:page.index("\n}\n", start)]
    assert "filter((b) => !b.paired)" in body


def test_an_invite_stays_on_screen_after_a_redraw():
    from pathlib import Path

    page = (Path(web.__file__).parent / "web" / "index.html").read_text(
        encoding="utf-8")
    start = page.index("function drawInvite(")
    body = page[start:page.index("\n}\n", start)]
    # Kept outside the tab, so the redraw a team change brings shows it.
    assert "lastInvite = {" in body and "got.code" in body
