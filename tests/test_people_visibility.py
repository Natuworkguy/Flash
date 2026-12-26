"""Owner-controlled visibility of the roster, including HTTP boundaries."""

import json
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from flash import people, web
from tests.test_people import as_owner, call, joined


@pytest.fixture(autouse=True)
def team():
    people.set_acting(None)
    people._tried.clear()
    people.turn_on("Nathan")
    yield
    people.set_acting(None)


@pytest.fixture
def server():
    srv = web.Server(0)
    thread = threading.Thread(target=srv.serve_forever,
                              kwargs={"poll_interval": 0.02}, daemon=True)
    thread.start()
    yield srv
    srv.shutdown()
    srv.server_close()


def ids(rows):
    return {row["id"] for row in rows}


def test_role_default_and_account_override():
    admin = joined(people.ADMIN, "Ada")
    member = joined(name="Sam")
    other = joined(name="Kim")
    all_people = {people.OWNER, admin, member, other}

    for person in all_people:
        with people.acting(person):
            assert ids(people.listing_for_viewer()) == all_people
    people.set_people_visibility(people.OWNER, role=people.MEMBER, on=False)
    people.set_people_visibility(people.OWNER, role=people.ADMIN, on=False)
    for person in (admin, member, other):
        with people.acting(person):
            assert ids(people.listing_for_viewer()) == {person}
            assert people.me()["see_people"] is False
    with people.acting(people.OWNER):
        assert ids(people.listing_for_viewer()) == all_people
        assert people.me()["see_people"] is True

    people.set_people_visibility(people.OWNER, person=other, on=True)
    with people.acting(other):
        assert ids(people.listing_for_viewer()) == all_people
    people.set_people_visibility(people.OWNER, person=other, on=None)
    with people.acting(other):
        assert ids(people.listing_for_viewer()) == {other}

    with pytest.raises(people.TeamError, match="Only the owner"):
        people.set_people_visibility(admin, person=admin, on=True)
    with pytest.raises(people.TeamError):
        people.set_people_visibility(people.OWNER, person=people.OWNER,
                                     on=False)


def signin(srv, name):
    status, _ = call(srv, "POST", "/api/signin",
                     {"name": name, "password": "correct horse"})
    assert status == 200
    cookie = call.last.getheader("Set-Cookie").split(";")[0]
    return {"Cookie": cookie}


def command(srv, headers, name, **more):
    status, body = call(srv, "POST", "/api/command",
                        {"name": name, **more}, headers)
    return status, json.loads(body)


def test_hidden_admin_cannot_manage_or_discover_other_accounts(server):
    admin = joined(people.ADMIN, "Ada")
    member = joined(name="Sam")
    invite = people.invite(admin)
    ada = signin(server, "Ada")
    sam = signin(server, "Sam")
    assert as_owner(server, "people-visibility", person=admin,
                    on=False)[0] == 200
    assert not people.can_view_people(admin)
    assert people.invites() == 0
    with pytest.raises(people.TeamError, match="invite"):
        people.join(invite, "Another", "correct horse", "10.0.0.9")

    status, raw = call(server, "GET", "/api/state?lite=1", headers=ada)
    assert status == 200
    state = json.loads(raw)
    assert ids(state["team"]) == {admin}
    assert state["me"]["see_people"] is False
    status, page = command(server, ada, "people")
    assert status == 200
    assert ids(page["people"]) == {admin}
    assert "invites" not in page
    assert "access" not in page
    status, browsers = command(server, ada, "browsers")
    assert status == 200
    assert len(browsers["browsers"]) == 1
    assert browsers["browsers"][0]["person"] == "Ada"

    for name, arg, extra in (
        ("people-visibility", "", {"person": admin, "on": True}),
        ("people-invite", "member", {}),
        ("people-invites-cancel", "", {}),
        ("people-remove", member, {}),
        ("people-role", member, {"role": "member"}),
    ):
        status, _ = command(server, ada, name, arg=arg, **extra)
        assert status == 400, name
    assert people.known(member)
    # Their own name and password settings still work.
    assert command(server, ada, "people-rename", arg="Ada New")[0] == 200
    assert command(server, ada, "people-password", password="new password",
                   old="correct horse")[0] == 200

    # Hiding Ada's roster does not hide Ada from Sam or the owner.
    assert ids(command(server, sam, "people")[1]["people"]) == {
        people.OWNER, admin, member}
    owner = json.loads(as_owner(server, "people")[1])
    assert ids(owner["people"]) == {people.OWNER, admin, member}
    assert owner["access"]["people_visibility"]["person"][admin] is False


def test_hidden_voice_roster_is_filtered(monkeypatch):
    import flash

    member = joined(name="Sam")
    fake_voices = [{"id": "owner-voice", "name": "Nathan", "owner": True},
                   {"id": "sam-voice", "name": "Sam", "account": member},
                   {"id": "another", "name": "Another", "account": "other"}]
    fake = SimpleNamespace(people=lambda: fake_voices, enabled=lambda: True,
                           used_for=lambda: "answers", LINES=[],
                           LINES_WANTED=1)
    monkeypatch.setattr(flash, "voiceprint", fake, raising=False)
    people.set_people_visibility(people.OWNER, person=member, on=False)
    with people.acting(member):
        assert ids(web._voice_print_info()["people"]) == {"sam-voice"}
        assert ids(web._voice_api("/api/voice/people", {})["people"]) == {
            "sam-voice"}
        with pytest.raises(ValueError, match="hidden"):
            web._voice_api("/api/voice/identify", {})
    with people.acting(people.OWNER):
        assert len(web._voice_print_info()["people"]) == 3


def test_ui_has_role_and_person_controls():
    page = (Path(web.__file__).parent / "web" / "index.html").read_text(
        encoding="utf-8")
    assert 'part("People visibility"' in page
    assert '"Only themselves"' in page
    assert 'command("people-visibility", "", null, { role,' in page
    assert 'command("people-visibility", "", null, { person: p.id,' in page
