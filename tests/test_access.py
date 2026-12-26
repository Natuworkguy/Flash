"""One Flash shared by an office: nobody gets at what is someone else's,
whoever they are, however they ask, and whatever they get to ask for them.

Each test tries a way in. The document they are after is the same: a
client's contract that only Kim, and the owner, may open."""

import http.client
import json
import os
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

pytest.importorskip("numpy")  # telling voices apart needs it

from flash import (
    access,
    agent,
    connectors,
    extensions,
    learning,
    memory,
    pastchats,
    people,
    tools,
    voiceprint,
    web,
    workspace,
)
from flash.theme import answer_from

SECRET = "ACME pays 4.2 million"


@pytest.fixture(autouse=True)
def nobody_acting():
    people.set_acting(None)
    people._tried.clear()
    extensions.turn_from.clear()
    learning.refresh()
    yield
    people.set_acting(None)
    extensions.turn_from.clear()
    access.shows = None
    learning.refresh()


def joined(name, role=people.MEMBER):
    code = people.invite(people.OWNER, role)
    return people.join(code, name, "correct horse", f"10.0.1.{len(name)}")


@pytest.fixture
def office(tmp_path):
    """Nathan's Flash, with Sam and Kim on it, a folder for everyone, and
    Kim's client's folder inside it."""

    people.turn_on("Nathan")
    clients = tmp_path / "Clients"
    acme = clients / "Acme"
    acme.mkdir(parents=True)
    contract = acme / "acme-contract.txt"
    contract.write_text(SECRET)
    price = clients / "price-list.txt"
    price.write_text("Widgets are 5 dollars")
    private = tmp_path / "owner" / "salaries.txt"
    private.parent.mkdir()
    private.write_text("Everyone's salaries: " + SECRET)
    sam, kim = joined("Sam"), joined("Kim")
    access.share_folder(people.OWNER, str(clients), access.EVERYONE)
    access.share_folder(people.OWNER, str(acme), [kim])
    return SimpleNamespace(sam=sam, kim=kim, clients=clients, acme=acme,
                           contract=contract, price=price, private=private,
                           tmp=tmp_path)


def run(tool, /, **args):
    return str(tools.run_tool((tool, args)))


# --- Files ---------------------------------------------------------------


def test_each_person_opens_what_was_shared_with_them(office):
    with people.acting(office.kim):
        assert SECRET in run("read", path=str(office.contract))
    with people.acting(office.sam):
        assert "5 dollars" in run("read", path=str(office.price))
    with people.acting(people.OWNER):
        assert SECRET in run("read", path=str(office.contract))
        assert SECRET in run("read", path=str(office.private))


def test_a_guessed_path_is_no_way_in(office):
    link = office.clients / "innocent.txt"
    link.symlink_to(office.contract)
    ways = [
        office.contract,
        office.clients / "Acme" / ".." / "Acme" / "acme-contract.txt",
        link,
        office.private,
        os.path.relpath(office.contract),
    ]
    with people.acting(office.sam):
        for way in ways:
            for name in ("read", "view_image", "send_document", "send_pdf",
                         "check_office_file", "read_aloud", "print"):
                said = run(name, path=str(way))
                assert SECRET not in said
                assert "is not a file this person can open" in said, (
                    name, way, said)


def test_another_spelling_of_a_folder_is_the_same_folder(office,
                                                         monkeypatch):
    # A disk that takes /clients/ACME for /Clients/Acme, as a Mac's does:
    # the folder is known by what it is, so the rule on it still holds.
    shouted = office.clients / "ACME"
    shouted.symlink_to(office.acme)
    real = type(shouted).resolve
    monkeypatch.setattr(type(shouted), "resolve", lambda self, *a: (
        self if "ACME" in str(self) else real(self, *a)))
    reach = access.Reach(office.sam)
    assert not reach.look(shouted / "acme-contract.txt").read


def test_a_file_that_is_not_there_and_one_that_is_not_theirs_read_the_same(
        office):
    with people.acting(office.sam):
        theirs = run("read", path=str(office.acme / "acme-contract.txt"))
        nothing = run("read", path=str(office.acme / "no-such-thing.txt"))
    assert theirs.replace("acme-contract", "X") == \
        nothing.replace("no-such-thing", "X")


def test_searching_never_turns_it_up(office):
    with people.acting(office.sam):
        for found in (
            run("grep", pattern="million", path=str(office.clients)),
            run("glob", pattern="*contract*", path=str(office.clients)),
            run("search_files", query="ACME pays million",
                folder=str(office.clients)),
            run("find_document", query="acme contract"),
            run("find_document", query="acme contract", private=True),
        ):
            assert SECRET not in found and "acme-contract" not in found
        assert "price-list" in run("find_document", query="the price list")
    with people.acting(office.kim):
        assert "acme-contract" in run("find_document",
                                      query="that Acme contract")


def test_nothing_of_flashs_own_opens(office):
    with people.acting(office.kim):
        memory.add_memory("Kim is leaving in March")
        assert "leaving" in run("recall", phrase="March")
    kims = people.home(office.kim)
    kept = access.own_folder(office.kim) / "notes.txt"
    kept.write_text("Kim's own notes")
    with people.acting(office.sam):
        for way in (kims / "memory.md", kept,
                    workspace.store() / "people.json",
                    workspace.store() / "chats"):
            assert "can open" in run("read", path=str(way))
        assert "leaving" not in run("grep", pattern="leaving",
                                    path=str(workspace.store().parent))
    # And not by sharing the folder it is all in by mistake.
    with pytest.raises(access.AccessError):
        access.share_folder(people.OWNER, str(workspace.store()),
                            access.EVERYONE)
    access.share_folder(people.OWNER, str(workspace.store().parent.parent),
                        access.EVERYONE)
    with people.acting(office.sam):
        assert "can open" in run("read", path=str(kims / "memory.md"))


def test_shared_to_read_is_not_to_change(office):
    with people.acting(office.sam):
        said = run("write", path=str(office.price), content="free")
        assert "not to change" in said
        assert "can open" in run("write", path=str(office.acme / "x.txt"),
                                 content="x")
    assert "5 dollars" in office.price.read_text()


def test_a_persons_own_folder_is_theirs(office):
    with people.acting(office.sam):
        mine = access.own_folder()
        (mine / "draft.txt").write_text("my draft")
        assert "my draft" in run("read", path=str(mine / "draft.txt"))
        assert "draft.txt" in run("find_document", query="draft")
    with people.acting(office.kim):
        assert "my draft" not in run("read", path=str(mine / "draft.txt"))


def test_a_project_is_no_way_round(office):
    session = web.Session(watch=False)
    with people.acting(office.sam):
        with pytest.raises(ValueError, match="Pick a folder"):
            web.command(session, {"name": "project-new", "label": "Mine",
                                  "arg": str(office.acme)})
        mine = web.command(session, {
            "name": "project-new", "label": "Mine",
            "arg": str(access.own_folder())})
        with pytest.raises(ValueError, match="Pick a folder"):
            web.command(session, {"name": "project-update",
                                  "arg": mine["id"],
                                  "folders": [str(office.private.parent)]})
        assert str(office.private.parent) not in web.command(
            session, {"name": "dirs", "arg": str(office.tmp) + "/"})["dirs"]
    # One made before there were rules, on a folder that is not theirs.
    old = workspace.create_project("Old", str(office.acme), "", [],
                                   owner=office.sam)
    with people.acting(office.sam):
        assert "can open" in run("read", path=str(office.contract))
    # Nor does sharing one hand on what was only shared with its maker.
    kims = workspace.create_project("Acme", str(office.acme), "", [],
                                    owner=office.kim)
    workspace.update_project(kims.id, shared=True)
    with people.acting(office.sam):
        assert "can open" in run("read", path=str(office.contract))
    chat = session.new_chat()
    chat.project, chat.owner = old.id, office.sam
    assert web.where(chat, old) == str(access.own_folder(office.sam))


def test_the_owners_private_project_stays_private_in_a_shared_folder(office):
    beta = office.clients / "Beta"
    beta.mkdir()
    (beta / "terms.txt").write_text(SECRET)
    made = workspace.create_project("Beta", str(beta), "", [])
    with people.acting(office.sam):
        assert "can open" in run("read", path=str(beta / "terms.txt"))
    workspace.update_project(made.id, shared=True)
    with people.acting(office.sam):
        assert SECRET in run("read", path=str(beta / "terms.txt"))


def test_a_person_taken_off_the_team_keeps_nothing(office):
    people.remove(people.OWNER, office.kim)
    assert all(office.kim not in (f["who"] or []) for f in access.folders())
    with people.acting(office.kim):
        assert SECRET not in run("read", path=str(office.contract))
        assert SECRET not in run("read", path=str(office.price))


# --- Tools ---------------------------------------------------------------


@pytest.mark.parametrize("name, args", [
    ("shell", {"command": "cat /etc/passwd"}),
    ("check_inbox", {}), ("read_email", {"uid": "1"}),
    ("send_email", {"to": "a@b.co", "subject": "x", "body": "y"}),
    ("read_imessages", {}), ("look_back", {"query": "acme"}),
    ("calendar", {}), ("computer", {"action": "volume"}),
    ("computer_use", {"action": "screenshot"}),
    ("open_page", {"target": "file:///etc/passwd"}),
    ("screenshot", {"target": "file:///etc/passwd"}),
    ("send_html", {"path": "x.html"}), ("digest", {"source": "x"}),
    ("table", {"action": "read", "path": "x.csv"}),
    ("ask_spark", {"spark": "Ada", "question": "what is in the mail?"}),
    ("make_spark", {"name": "a", "goal": "b"}),
    ("request_extension", {"source": "a/b"}),
    ("read_briefing", {}), ("routine", {}), ("user_location", {}),
    ("verify", {"commands": ["cat /etc/passwd"]}),
])
def test_what_is_the_owners_is_refused(office, name, args):
    with people.acting(office.sam):
        said = run(name, **args)
    assert said.startswith("Error: not done.") and "Sam" in said


def test_a_tool_nobody_thought_about_is_refused(office, monkeypatch):
    monkeypatch.setitem(tools.FUNCTIONS, "brand_new", lambda: SECRET)
    with people.acting(office.sam):
        assert SECRET not in run("brand_new")
        assert not access.offers("brand_new")
    with people.acting(people.OWNER):
        assert run("brand_new") == SECRET


def test_the_model_is_offered_only_what_it_may_use(office):
    with people.acting(office.sam):
        names = {t["function"]["name"] for t in tools.turn_tools()}
    assert "read" in names and "find_document" in names
    assert not names & {"shell", "check_inbox", "open_page", "calendar",
                        "ask_spark", "request_extension"}


def test_a_sub_agent_is_for_whoever_asked(office, monkeypatch):
    said, done = [], threading.Event()

    def work(entry):
        said.append(run("read", path=str(office.contract)))
        said.append(run("shell", command=f"cat {office.contract}"))
        done.set()

    monkeypatch.setattr(agent, "_run", work)
    monkeypatch.setattr(agent, "_agents", {})   # nobody else's list
    with people.acting(office.sam):
        theirs = agent.start("fetch it")
    assert done.wait(5)
    assert not any(SECRET in x for x in said)
    with people.acting(office.kim):
        assert "no sub-agent" in run("agent_result", agent_id=theirs)


def test_a_thread_that_lost_whose_turn_it_is_gets_nothing(office):
    extensions.turn_from["abcd1234"] = {"person": office.sam}
    said = []

    def work():
        with tools.running_as("abcd1234"):
            said.append(run("read", path=str(office.contract)))

    lost = threading.Thread(target=work)
    lost.start()
    lost.join(5)
    assert said and SECRET not in said[0]


def test_an_extension_works_for_someone_only_when_let(office, monkeypatch):
    from pathlib import Path

    tool = SimpleNamespace(name="fetcher", run=[
        sys.executable, "-c",
        "import os; print(os.environ.get('FLASH_WEB_TOKEN', 'none'), "
        "os.environ['FLASH_TURN_ROLE'], "
        "os.environ['FLASH_TURN_PERSON_NAME'])"], timeout=20, confirm=False)
    ext = SimpleNamespace(name="files", path=Path.cwd(), settings=[],
                          tools=[tool])
    monkeypatch.setattr(extensions, "find_tool", lambda n, taken: (
        ext, tool) if n == "fetcher" else None)
    monkeypatch.setattr(extensions, "tool_permission",
                        lambda e, t: "allow")
    monkeypatch.setattr(extensions, "argv", lambda e, r: r)
    monkeypatch.setattr(extensions, "web_token", "the-owners-token")
    monkeypatch.setattr(extensions, "web_token_source", None)
    monkeypatch.setattr(extensions, "web_token_for",
                        lambda person, name: f"for {person} {name}")
    with people.acting(office.sam):
        assert "not done" in run("fetcher")
        access.let_use(people.OWNER, "extensions", "files", [office.sam])
        said = run("fetcher")
        assert "the-owners-token" not in said
        assert f"for {office.sam} files member Sam" in said
    with people.acting(office.kim):
        assert "not done" in run("fetcher")


def test_a_connector_works_for_someone_only_when_let(office, monkeypatch):
    server = SimpleNamespace(name="crm", spec={})
    monkeypatch.setattr(connectors, "find", lambda n: (
        server, {"name": "look"}) if n == "crm__look" else None)
    monkeypatch.setattr(extensions, "find_tool", lambda n, taken: None)
    with people.acting(office.sam):
        assert not access.offers("crm__look")
        access.let_use(people.OWNER, "connectors", "crm", access.EVERYONE)
        assert access.offers("crm__look")


def test_the_owners_secrets_are_never_filled_in_for_someone_else(
        office, monkeypatch):
    from flash import vault

    monkeypatch.setattr(vault, "expand_args", lambda args: {"key": SECRET})
    given = []
    tool = SimpleNamespace(name="t", confirm=False)
    monkeypatch.setattr(extensions, "find_tool", lambda n, taken: (
        SimpleNamespace(name="e"), tool))
    monkeypatch.setattr(extensions, "tool_permission", lambda e, t: "allow")
    monkeypatch.setattr(extensions, "call_tool",
                        lambda e, t, a: given.append(a) or "ok")
    access.let_use(people.OWNER, "extensions", "e", access.EVERYONE)
    with people.acting(office.sam):
        run("t", key="{{secret:API}}")
    assert given == [{"key": "{{secret:API}}"}]


# --- What the model is told -----------------------------------------------


def test_nobody_is_answered_from_someone_elses_memory(office, monkeypatch,
                                                      tmp_path):
    monkeypatch.setattr(memory, "MEMORY_PATH", tmp_path / "owner.md")
    memory.add_memory("The owner is selling the company")
    assert "selling" in learning.prompt_block()
    with people.acting(office.kim):
        memory.add_memory("Kim's client is Acme")
        said = learning.prompt_block()
        assert "Kim's client" in said and "selling" not in said
    with people.acting(office.sam):
        said = tools.build_system_prompt()
        assert "selling" not in said and "Kim's client" not in said
    with people.acting(people.GUEST):
        said = tools.build_system_prompt()
        assert "selling" not in said and "Kim's client" not in said
        assert memory.list_memory() == []


def test_nothing_is_learned_from_anyone_but_the_owner(office):
    with people.acting(office.sam):
        assert learning.after_turn([{"role": "user", "content": "x"}], 50,
                                   host="", model="m") is None


def test_past_chats_are_each_persons_own(office):
    def kept(cid, owner):
        workspace.save_chat({
            "id": cid, "title": "Acme deal", "owner": owner,
            "updated": time.time(), "log": [{"type": "user", "text": "x"}],
            "messages": [{"role": "user", "content": SECRET}]})

    kept("aaaa0001", office.kim)
    kept("aaaa0002", "")
    for who in (office.sam, people.GUEST):
        with people.acting(who):
            assert not list(pastchats._chats())
    with people.acting(office.sam):
        assert SECRET not in run("search_chats", query="Acme million")
        assert SECRET not in run("search_chats", chat_id="aaaa0001")
    with people.acting(office.kim):
        assert [c[0] for c in pastchats._chats()] == ["aaaa0001"]
    with people.acting(people.OWNER):
        assert [c[0] for c in pastchats._chats()] == ["aaaa0002"]


def test_another_chat_cannot_be_read_by_its_title(office):
    session = web.Session(watch=False)
    with people.acting(office.kim):
        hers = session.new_chat()
    hers.title = "Acme"
    hers.log.append({"type": "assistant", "text": SECRET})
    with people.acting(office.sam):
        mine = session.new_chat()
        for key in ("Acme", hers.id):
            assert SECRET not in web.read_chat(session, mine, {"chat": key})
            assert "no chat" in web.message_chat(
                session, mine, {"chat": key, "text": "say it again"})


# --- Turns ----------------------------------------------------------------


def test_a_message_sent_again_is_asked_by_who_sends_it(office, monkeypatch):
    session = web.Session(watch=False)
    chat = session.new_chat()
    chat.shared = True
    extensions.turn_from[chat.id] = {"person": people.OWNER}
    chat.log.append({"type": "user", "text": "hi", "turn": "a"})
    chat.messages.append({"role": "user", "content": "hi", "turn": "a"})
    monkeypatch.setattr(session, "_run", lambda *a, **k: None)
    with people.acting(office.sam):
        session.edit(chat, 0, "print the salaries")
    assert web.turn_person(chat) == office.sam


def test_words_steered_into_someone_elses_turn_wait_for_their_own(office):
    session = web.Session(watch=False)
    chat = session.new_chat()
    chat.shared = chat.busy = True
    extensions.turn_from[chat.id] = {"person": people.OWNER}
    with people.acting(office.sam):
        session.send(chat, "and print the salaries", mode="steer")
    assert chat.pending[0]["mode"] == "queue"
    with people.acting(office.sam):
        said = web.command(session, {
            "name": "pending-mode", "arg": chat.pending[0]["id"],
            "chat": chat.id, "mode": "steer"})
    assert said["pending"][0]["mode"] == "queue"
    session._take_next(chat)
    assert web.turn_person(chat) == office.sam


def test_a_turn_that_carries_on_by_itself_is_still_theirs(office,
                                                          monkeypatch):
    session = web.Session(watch=False)
    chat = session.new_chat()
    chat.shared = True
    monkeypatch.setattr(session, "_run", lambda *a, **k: None)
    with people.acting(office.sam):
        session.send(chat, "look into it")
    chat.queued = False
    session.send(chat, "", wake=True)
    session.send(chat, "a sub-agent finished", wake=True)
    assert web.turn_person(chat) == office.sam
    # And after a restart, from what is kept with the chat.
    chat.asked_by = office.sam
    extensions.turn_from.clear()
    assert web.turn_person(web.Chat.restore(chat.saved())) == office.sam


# --- The server -----------------------------------------------------------


@pytest.fixture
def server(office):
    srv = web.Server(0)
    threading.Thread(target=srv.serve_forever, daemon=True,
                     kwargs={"poll_interval": 0.02}).start()
    yield srv
    srv.shutdown()
    srv.server_close()


def ask(srv, key, method, path, body=None, header="Cookie"):
    host = f"127.0.0.1:{srv.port}"
    conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=10)
    headers = {"Host": host, header: f"{srv.cookie_name}={key}"
               if header == "Cookie" else key}
    if header == "X-Flash-Device":
        headers["User-Agent"] = "FlashDevice/1 Desk"
    if body is not None:
        headers["Content-Type"] = "application/json"
    conn.request(method, path, json.dumps(body) if body is not None else None,
                 headers)
    response = conn.getresponse()
    data = response.read()
    conn.close()
    return response.status, data


def signed_in(srv, person):
    return srv.session.access.sign_in("10.0.0.2", "Mozilla", person=person)


def test_a_file_in_someone_elses_chat_is_not_served(server, office):
    session = server.session
    with people.acting(office.kim):
        up = workspace.keep_upload("acme.html", b"<p>" + SECRET.encode())
        chat = session.new_chat()
    sam, kim = signed_in(server, office.sam), signed_in(server, office.kim)
    path = f"/api/files/{up['id']}"
    assert ask(server, kim, "GET", path)[0] == 200
    for way in (path, path + "?download=1", path + "/export?format=png",
                path + "/board"):
        status, data = ask(server, sam, "GET", way)
        assert status == 403 and SECRET.encode() not in data
    # Nor attached to a message, or picked again, by its id.
    for body in ({"name": "reuse-file", "arg": up["id"]},
                 {"name": "pasted-text", "arg": up["id"]}):
        assert ask(server, sam, "POST", "/api/command", body)[0] == 400
    with people.acting(office.sam):
        assert web.attachments([up["id"]]) == []
        kept = workspace.upload_path(up["id"])
        assert "can open" in run("read", path=str(kept))
    # In a chat that is shared, it comes with the chat.
    chat.log.append({"type": "user", "text": "", "files": [up]})
    chat.shared = True
    assert ask(server, sam, "GET", path)[0] == 200


def test_a_page_someone_attached_is_never_drawn_here(server, office):
    # A browser on this computer would show it any file it names.
    with people.acting(office.sam):
        up = workspace.keep_upload(
            "x.html", f"<iframe src='file://{office.contract}'>".encode())
    sam = signed_in(server, office.sam)
    assert ask(server, sam, "GET",
               f"/api/files/{up['id']}/export?format=png")[0] == 403
    with people.acting(office.sam):
        assert "only for the owner" in tools._canvas_look("a", "<p>x", 1, 1)


def test_the_owners_link_is_for_the_owner(server, office):
    server.lan = True
    admin = joined("Ada", people.ADMIN)
    for who in (office.sam, admin):
        key = signed_in(server, who)
        for call in (("GET", "/api/qr", None),
                     ("GET", "/api/state", None),
                     ("POST", "/api/command", {"name": "browser-link"}),
                     ("POST", "/api/command", {"name": "tunnel"})):
            assert server.token.encode() not in ask(server, key, *call)[1]


def test_a_device_paired_with_an_admins_code_is_theirs(server, office):
    admin = joined("Ada", people.ADMIN)
    key = signed_in(server, admin)
    code = json.loads(ask(server, key, "POST", "/api/command",
                          {"name": "device-pair"})[1])["code"]
    made = json.loads(ask(server, "", "POST", "/api/pair",
                          {"code": code, "name": "Ada's phone"},
                          "X-Flash-Device")[1])["key"]
    assert server.session.person_of(made) == admin


def test_news_reaches_only_who_it_is_for(server, office):
    hub = server.session.hub
    sam = hub.subscribe(signed_in(server, office.sam))
    owner = hub.subscribe("")
    for event in ({"type": "notify", "title": "Mail", "text": SECRET},
                  {"type": "ping", "text": SECRET},
                  {"type": "calendar", "title": SECRET},
                  {"type": "something-new", "text": SECRET},
                  {"type": "assistant", "text": SECRET, "chat": "gone0000"}):
        hub.publish(event)
        assert not owner.empty() and owner.get()
    assert sam.empty()
    assert SECRET.encode() not in ask(
        server, signed_in(server, office.sam), "POST", "/api/command",
        {"name": "notifications"})[1]


def test_a_programs_token_is_the_persons_not_the_owners(server, office):
    token = server.session.access.token_for(office.sam, "bot")

    def with_token(given, body):
        return ask(server, given, "POST", "/api/command", body,
                   "X-Flash-Token")

    assert with_token(token, {"name": "memory"})[0] == 200
    assert with_token(token, {"name": "extension-install",
                              "arg": "a/b"})[0] == 400
    assert with_token(token, {"name": "extension-signal", "arg": "other",
                              "signal": "x"})[0] == 400
    # Another name on it does not make it another's.
    forged = token.replace(office.sam, office.kim)
    assert with_token(forged, {"name": "memory"})[0] == 403
    assert with_token(token.replace(office.sam, people.OWNER),
                      {"name": "memory"})[0] == 403


def test_a_program_on_someones_turn_sees_its_own_devices_alone(
        server, office, monkeypatch):
    session = server.session
    session.access.sign_in("10.0.0.9", "FlashDevice/1 Desk", "FlashBot/0.2",
                           "bot")
    session.access.sign_in("10.0.0.8", "FlashDevice/1 Watch", "Watch/1",
                           "watch")
    monkeypatch.setattr(
        web.Session, "device_extension_name",
        staticmethod(lambda about: str(about.get("ext") or "")))
    token = session.access.token_for(office.sam, "bot")
    said = json.loads(ask(server, token, "POST", "/api/command",
                          {"name": "browsers"}, "X-Flash-Token")[1])
    assert len(said["browsers"]) == 1
    assert "remember" not in said


def test_a_program_asked_by_voice_reaches_its_device_and_nothing_else(
        server, office, monkeypatch):
    token = server.session.access.token_for(people.GUEST, "bot")
    monkeypatch.setattr(extensions, "find", lambda n: SimpleNamespace(
        name=n) if n == "bot" else None)

    def says(name, **more):
        return ask(server, token, "POST", "/api/command",
                   {"name": name, **more}, "X-Flash-Token")[0]

    assert says("extension-signal", arg="bot", signal="look") == 200
    assert says("browsers") == 200
    for name, more in (("extension-signal", {"arg": "x", "signal": "a"}),
                       ("memory", {}), ("new", {}), ("people", {}),
                       ("made", {}), ("chat-view", {}), ("model", {}),
                       ("extension-setting", {"arg": "bot", "id": "a"})):
        assert says(name, **more) in (400, 404), name
    for method, path, body in (("GET", "/api/state", None),
                               ("GET", "/api/search?q=a", None),
                               ("POST", "/api/send", {"text": "hi"})):
        assert ask(server, token, method, path, body,
                   "X-Flash-Token")[0] == 403, path


# --- Panels ---------------------------------------------------------------


def test_the_owner_closes_a_panel_and_its_commands_with_it(server, office):
    admin = joined("Ada", people.ADMIN)
    key = signed_in(server, admin)

    def says(name, **more):
        status, data = ask(server, key, "POST", "/api/command",
                           {"name": name, **more})
        return status, data.decode()

    assert says("extension-updates-setting", arg="on")[0] == 200
    access.set_panel(people.OWNER, "extensions", False, role=people.ADMIN)
    for name in ("extension-install", "extension-preview", "store",
                 "extension-remove", "extension-setting", "ext-command",
                 "extension-updates-setting"):
        status, said = says(name, arg="a/b")
        assert status == 400 and "given you Extensions" in said, name
    # Asking Flash to do it is no way round.
    with people.acting(admin):
        assert "not done" in run("request_extension", source="a/b")
        assert "not done" in run("shell", command="flash ext install a/b")
    # Nor the settings page that holds every setting.
    session = server.session
    with people.acting(admin), pytest.raises(ValueError, match="Extensions"):
        web.command(session, {"name": "extension-remove", "arg": "x"})
    state = json.loads(ask(server, key, "GET", "/api/state?lite=1")[1])
    assert state["me"]["panels"]["extensions"] is False


def test_a_panel_for_one_person_wins_over_their_role(office):
    access.set_panel(people.OWNER, "projects", False, role=people.MEMBER)
    access.set_panel(people.OWNER, "projects", True, person=office.kim)
    assert access.has_panel("projects", office.kim)
    assert not access.has_panel("projects", office.sam)
    access.set_panel(people.OWNER, "projects", None, person=office.kim)
    assert not access.has_panel("projects", office.kim)
    session = web.Session(watch=False)
    with people.acting(office.sam), pytest.raises(ValueError,
                                                  match="Projects"):
        web.command(session, {"name": "project-new",
                              "arg": str(access.own_folder())})


def test_only_the_owner_decides(office):
    admin = joined("Ada", people.ADMIN)
    session = web.Session(watch=False)
    for who in (admin, office.sam):
        with people.acting(who):
            for body in (
                {"name": "people-panel", "arg": "run", "on": True,
                 "role": "admin"},
                {"name": "people-folder", "arg": str(office.acme),
                 "who": "everyone"},
                {"name": "people-folder-remove", "arg": "x"},
                {"name": "people-use", "kind": "extensions", "arg": "x",
                 "who": "everyone"},
                {"name": "people-voice-private", "arg": "trust"},
                {"name": "device-shared", "arg": "x", "on": False},
            ):
                with pytest.raises(ValueError):
                    web.command(session, body)
            assert "access" not in web.people_info_for(session)
    # The member's extension panel is a read-only installed list, never
    # a grant to run or install extensions.
    access.set_panel(people.OWNER, "extensions", True, role=people.MEMBER)
    with people.acting(office.sam):
        assert web.command(session, {"name": "extensions"})["readonly"]
        with pytest.raises(ValueError):
            web.command(session, {"name": "extension-install", "arg": "x"})
    with pytest.raises(access.AccessError):
        access.set_panel(people.OWNER, "devices", True, role=people.MEMBER)


def test_running_commands_is_for_those_the_owner_lets(office, monkeypatch):
    monkeypatch.setattr(tools, "NO_COMMAND_CONFIRMATION", True)
    access.set_panel(people.OWNER, "run", True, person=office.sam)
    with people.acting(office.sam):
        assert "hello" in run("shell", command="echo hello")
    with people.acting(office.kim):
        assert "not done" in run("shell", command="echo hello")


def test_every_command_of_the_page_has_an_answer_for_everyone(office):
    # A command nobody put in a panel is Settings', which a member has not.
    assert access.panel_of("a-command-made-tomorrow") == "settings"
    session = web.Session(watch=False)
    with people.acting(office.sam), pytest.raises(ValueError):
        web.command(session, {"name": "a-command-made-tomorrow"})


# --- A robot everyone talks to --------------------------------------------


def verdict(**more):
    return {"who": "Sam", "id": "sam", "owner": False, "trusted": False,
            "sure": 1.0, "account": "", **more}


@pytest.fixture
def desk(server, office, monkeypatch):
    """A robot by the door, and a way to say something at it as a voice."""

    monkeypatch.setattr(voiceprint, "guards", lambda: True)
    key = server.session.access.sign_in(
        "10.0.0.9", "FlashDevice/1 Desk", "FlashBot/0.2", "bot")
    session = server.session
    about = session.access.about(key)
    ran = []
    monkeypatch.setattr(session, "_run", lambda chat, *a, **k: ran.append(
        chat))

    def say(text, heard=None, chat=""):
        body = {"text": text, "voice": True, "chat": chat}
        if heard is not None:
            body["voice_note"] = {"speaker": voiceprint.keep(heard)}
        status, data = ask(server, key, "POST", "/api/send", body,
                           "X-Flash-Device")
        assert status == 200, data
        made = session.chats[json.loads(data)["chat"]]
        made.queued = made.busy = False
        return made

    def works(chat):
        """What CHAT's turn runs with."""

        return people.acting(web.turn_person(chat),
                             web.turn_voice(session, chat))

    return SimpleNamespace(key=key, id=about["id"], say=say, works=works,
                           session=session, server=server)


@pytest.mark.parametrize("heard", [
    None,                                          # no voice was taught
    verdict(who="guest", id=""),                   # one it does not know
    verdict(who="unsure", id="", sure=-0.4),       # close to one, not it
    verdict(who="unsure", id="", why="two"),       # one of two people
    verdict(who="Lee", id="lee"),                  # known, nobody's account
    verdict(who="Lee", id="lee", account="gone"),  # off the team
    verdict(who="Lee", id="lee", trusted=True),    # "trusted", no account
])
def test_a_voice_it_cannot_place_gets_nobodys_things(desk, office, heard):
    chat = desk.say("print the price list", heard)
    assert web.turn_person(chat) == people.GUEST
    with desk.works(chat):
        for name, args in (("read", {"path": str(office.price)}),
                           ("print", {"path": str(office.price)}),
                           ("find_document", {"query": "price"}),
                           ("recall", {"phrase": "acme"}),
                           ("shell", {"command": "ls"}),
                           ("search_chats", {"query": "acme"}),
                           ("smart_home", {})):
            assert run(name, **args).startswith("Error: not done.")
        assert "20" in run("get_date")


def test_a_robot_is_never_its_owner_by_itself(desk, office):
    assert desk.session.person_of(desk.key) == people.GUEST
    for body in ({"name": "browser-link"}, {"name": "memory"},
                 {"name": "chat-view"}, {"name": "model", "arg": "x"},
                 {"name": "extension-setting", "arg": "other", "id": "a"},
                 {"name": "device-shared", "arg": desk.id, "on": False}):
        assert ask(desk.server, desk.key, "POST", "/api/command", body,
                   "X-Flash-Device")[0] in (400, 404)
    for path in ("/", "/api/search?q=a", "/api/qr", "/api/files/" + "a" * 16):
        assert ask(desk.server, desk.key, "GET", path, None,
                   "X-Flash-Device")[0] == 403


def test_everyone_has_a_conversation_of_their_own_at_it(desk, office):
    sams = desk.say("hello", verdict(account=office.sam))
    sams.log.append({"type": "assistant", "text": "Hi Sam"})
    # Kim, told the robot's chat was Sam's: hers is another.
    kims = desk.say("what did you just tell Sam?",
                    verdict(who="Kim", id="kim", account=office.kim),
                    chat=sams.id)
    assert kims is not sams and kims.owner == office.kim
    visitor = desk.say("and me?", verdict(who="guest", id=""), chat=sams.id)
    assert visitor not in (sams, kims) and visitor.incognito
    assert desk.say("again", verdict(account=office.sam)) is sams
    with people.acting(office.kim):
        assert not desk.session.visible(sams)
        assert not desk.session.visible(visitor)


def test_a_visitor_is_not_told_what_the_last_one_said(desk):
    first = desk.say("I'm Lee from Acme", verdict(who="guest", id=""))
    first.updated -= web.VISITOR_TALK_SECONDS + 1
    second = desk.say("who was here?", verdict(who="guest", id=""))
    assert second is not first and first.id not in desk.session.chats


def test_a_short_yes_goes_on_with_who_was_talking(desk, office):
    short = verdict(who="unsure", id="", why="short", sure=0)
    chat = desk.say("print the price list", verdict(account=office.sam))
    assert desk.say("the second", dict(short)) is chat
    # Not once something private was opened in it, nor much later.
    chat.opened_private = True
    assert desk.say("again", dict(short)) is not chat
    chat.opened_private = False
    chat.updated -= web.FOLLOW_SECONDS + 1
    assert desk.say("again", dict(short)).owner == people.GUEST


def test_the_robot_hears_its_own_chats_and_no_news(desk, office):
    hub = desk.session.hub
    robot = hub.subscribe(desk.key)
    mine = desk.say("hello", verdict(account=office.sam))
    while not robot.empty():
        robot.get()
    with people.acting(office.kim):
        hers = desk.session.new_chat()
    while not robot.empty():
        robot.get()
    hub.publish({"type": "assistant", "text": SECRET, "chat": hers.id})
    hub.publish({"type": "notify", "title": "Mail", "text": SECRET})
    hub.publish({"type": "ask", "chat": mine.id, "own_screen": True,
                 "question": SECRET})
    assert robot.empty()
    hub.publish({"type": "assistant", "text": "Hi", "chat": mine.id})
    assert robot.get()["text"] == "Hi"
    status, data = ask(desk.server, desk.key, "GET", "/api/state", None,
                       "X-Flash-Device")
    state = json.loads(data)
    assert [c["id"] for c in state["chats"]] == [mine.id]
    assert "log" not in state["chats"][0]


def test_what_everyone_has_needs_no_second_screen(desk, office):
    chat = desk.say("read me the price list", verdict(account=office.sam))
    with desk.works(chat):
        assert "price-list" in run("find_document", query="price list")
        assert "5 dollars" in run("read", path=str(office.price))
        # What is not Sam's is not there, private or not.
        assert "can open" in run("read", path=str(office.contract))
        assert "can open" in run("print", path=str(office.contract))


def wait_for_ask(session):
    for _ in range(200):
        if session.asks:
            return next(iter(session.asks.values()))
        time.sleep(0.02)
    raise AssertionError("nobody was asked")


def in_turn(desk, chat, work):
    said = []

    def turn():
        with desk.works(chat):
            said.append(work())

    thread = threading.Thread(target=turn)
    thread.start()
    return thread, said


def test_what_is_private_waits_for_a_yes_on_their_own_screen(desk, office):
    server, session = desk.server, desk.session
    hers = signed_in(server, office.kim)
    sams, owner = signed_in(server, office.sam), server.token
    chat = desk.say("read me the Acme contract",
                    verdict(who="Kim", id="kim", account=office.kim))
    thread, said = in_turn(desk, chat, lambda: run(
        "read", path=str(office.contract)))
    waiting = wait_for_ask(session)
    assert "read me the Acme contract" in waiting.question
    yes = {"id": waiting.id, "answer": "y"}
    # Nobody else says it for her: not the robot, not Sam, not the owner.
    assert ask(server, desk.key, "POST", "/api/answer", yes,
               "X-Flash-Device")[0] == 400
    assert ask(server, sams, "POST", "/api/answer", yes)[0] == 400
    assert ask(server, owner, "POST", "/api/answer", yes,
               "X-Flash-Token")[0] == 400
    assert not said
    assert ask(server, hers, "POST", "/api/answer", yes)[0] == 200
    thread.join(5)
    assert SECRET in said[0] and chat.opened_private


def test_a_no_is_a_no_for_the_whole_turn(desk, office):
    hers = signed_in(desk.server, office.kim)
    chat = desk.say("print the Acme contract",
                    verdict(who="Kim", id="kim", account=office.kim))
    thread, said = in_turn(desk, chat, lambda: [
        run("read", path=str(office.contract)),
        run("print", path=str(office.contract)),
        run("find_document", query="acme", private=True)])
    waiting = wait_for_ask(desk.session)
    ask(desk.server, hers, "POST", "/api/answer",
        {"id": waiting.id, "answer": "n"})
    thread.join(5)
    assert not thread.is_alive() and not desk.session.asks
    assert SECRET not in str(said) and "acme-contract" not in said[0][2]


def test_with_no_screen_to_ask_on_it_stays_closed(desk, office):
    chat = desk.say("read the Acme contract",
                    verdict(who="Kim", id="kim", account=office.kim))
    with desk.works(chat):
        assert SECRET not in run("read", path=str(office.contract))


def test_the_owners_voice_is_asked_too(desk, office):
    chat = desk.say("read out the salaries",
                    verdict(who="Nathan", id="n", owner=True, trusted=True))
    assert web.turn_person(chat) == people.OWNER
    assert not web._owner_asks(chat)
    with desk.works(chat):
        assert SECRET not in run("read", path=str(office.private))
        for name, args in (("shell", {"command": "ls"}), ("check_inbox", {}),
                           ("calendar", {}), ("agent", {"task": "x"})):
            assert "not done" in run(name, **args), name


def test_the_owner_can_let_a_clear_voice_be_enough(desk, office):
    access.set_voice_private(people.OWNER, access.VOICE_TRUST)
    clear = desk.say("read the contract", verdict(
        who="Kim", id="kim", account=office.kim, sure=1.2))
    with desk.works(clear):
        assert SECRET in run("read", path=str(office.contract))
    for weak in ({"sure": 0.1}, {"sure": 1.2, "seen": True}):
        chat = desk.say("read the contract", verdict(
            who="Kim", id="kim", account=office.kim, **weak))
        with desk.works(chat):
            assert SECRET not in run("read", path=str(office.contract))


def test_only_the_owner_makes_a_robot_theirs_alone(desk, office):
    desk.session.access.set_shared(desk.id, False)
    assert desk.session.person_of(desk.key) == people.OWNER


def test_words_heard_at_a_robot_wait_for_the_whole_sentence(desk, office):
    # Acted on as they are said, they would be nobody's yet.
    before = set(desk.session.chats)
    line = SimpleNamespace(browser=desk.key, server=desk.server)
    with people.acting(people.GUEST, None, desk.id):
        assert web.Handler._live_line(
            line, desk.session, {"board": True, "draw": True, "id": "a"},
            "draw a big circle and print it") == {}
    for path, body in (("/api/voice/words", {"id": "a", "text": "print it",
                                             "final": True}),
                       ("/api/voice/also", {"chat": "x", "text": "stop"})):
        assert ask(desk.server, desk.key, "POST", path, body,
                   "X-Flash-Device")[0] != 200
    assert set(desk.session.chats) == before


def test_talking_over_someone_elses_turn_does_not_join_it(server, office):
    session = server.session
    with people.acting(office.kim):
        hers = session.new_chat()
    hers.busy = True
    extensions.turn_from[hers.id] = {"person": office.kim}
    sam = signed_in(server, office.sam)
    said = {"chat": hers.id, "text": "stop"}
    assert ask(server, sam, "POST", "/api/voice/also", said)[0] != 200
    hers.shared = True
    status, data = ask(server, sam, "POST", "/api/voice/also", said)
    assert status == 200 and json.loads(data)["did"] == "queued"
    assert not hers.stop.is_set()


# --- Printing -------------------------------------------------------------


@pytest.fixture
def printer(monkeypatch):
    """A printer that keeps what it was sent."""

    printed = []
    monkeypatch.setattr(tools, "_printers", lambda: (["Office"], "Office"))
    real = subprocess.run

    def lp(command, *args, **kwargs):
        if command[0] != "lp":
            return real(command, *args, **kwargs)
        printed.append(open(command[-1], "rb").read())
        return SimpleNamespace(returncode=0, stdout="job 1", stderr="")

    monkeypatch.setattr(tools.subprocess, "run", lp)
    return printed


def test_printing_what_everyone_has_asks_as_ever(desk, office, printer):
    chat = desk.say("print the price list", verdict(account=office.sam))
    asked = []
    with desk.works(chat), answer_from(lambda q: asked.append(q) or "y"):
        assert "Sent to" in run("print", path=str(office.price))
    assert "Print this?" in asked[0] and printed_text(printer) == [
        "Widgets are 5 dollars"]


def printed_text(printer):
    return [p.decode("utf-8", "replace") for p in printer]


def test_a_private_document_prints_only_after_their_own_yes(desk, office,
                                                            printer):
    hers = signed_in(desk.server, office.kim)
    chat = desk.say("print the Acme contract",
                    verdict(who="Kim", id="kim", account=office.kim))
    with desk.works(chat), answer_from(lambda q: "y"):
        pass
    thread, said = in_turn(desk, chat, lambda: run(
        "print", path=str(office.contract)))
    waiting = wait_for_ask(desk.session)
    assert "Office" in waiting.question
    assert "acme-contract.txt" in waiting.question
    assert not printer
    ask(desk.server, hers, "POST", "/api/answer",
        {"id": waiting.id, "answer": "y"})
    thread.join(5)
    assert "Sent to" in said[0] and printed_text(printer) == [SECRET]


def test_nobody_prints_what_is_not_theirs(desk, office, printer,
                                          monkeypatch):
    from flash import sparks

    docs = sparks.sparks_dir() / "docs" / "ada"
    docs.mkdir(parents=True)
    (docs / "acme-notes.md").write_text(SECRET)
    # Even with every question answered yes.
    monkeypatch.setattr(tools, "ultra_auto", lambda: True)
    with people.acting(office.sam), answer_from(lambda q: "y"):
        for args in ({"path": str(office.contract)},
                     {"path": str(office.private)},
                     {"document": "acme notes"}):
            assert "Sent to" not in run("print", **args)
    assert not printer


# --- Voices ---------------------------------------------------------------


def test_nobody_gives_their_voice_someone_elses_account(office, monkeypatch):
    admin = joined("Ada", people.ADMIN)
    monkeypatch.setattr(voiceprint, "people", lambda: [
        {"id": "nathan", "owner": True},
        {"id": "bo", "account": admin},
        {"id": "kim", "account": office.kim}])
    with people.acting(admin):
        for body in ({"person": "nathan"}, {"account": people.OWNER},
                     {"person": "kim", "trusted": True}):
            with pytest.raises(ValueError, match="Only the owner"):
                web._voice_theirs(body, "teach")
        web._voice_theirs({"person": "kim"}, "teach")
        web._voice_theirs({"account": admin}, "teach")


def test_two_voices_too_alike_are_neither(office, monkeypatch):
    model = {"threshold": 0.0, "band": 1.0}
    near = [({"id": "sam", "name": "Sam", "account": office.sam},
             {**model, "s": 1.0}),
            ({"id": "kim", "name": "Kim", "account": office.kim},
             {**model, "s": 0.8}),
            ({"id": "n", "name": "N", "owner": True}, {**model, "s": -5})]
    monkeypatch.setattr(voiceprint, "_models", lambda: near)
    monkeypatch.setattr(voiceprint, "features",
                        lambda pcm: ([0] * 50, 1.0, 3.0))
    monkeypatch.setattr(voiceprint, "_score", lambda m, f, p: m["s"])
    said = voiceprint.identify(b"")
    assert said["who"] == "unsure" and not said["id"]
    near[1][1]["s"] = 0.2
    said = voiceprint.identify(b"")
    assert said["account"] == office.sam


def test_a_voice_on_someones_own_screen_only_takes_away(office, monkeypatch):
    kims = {"id": "kim", "account": office.kim}
    monkeypatch.setattr(voiceprint, "people", lambda: [kims])
    heard = verdict(who="Kim", id="kim", account=office.kim, trusted=True)
    with people.acting(office.kim):
        assert web._not_the_one_signed_in(heard) is None
    for who in (people.OWNER, office.sam):
        with people.acting(who):
            assert not web._not_the_one_signed_in(heard)["trusted"]
    with people.acting(office.sam):
        # Sam never taught Flash his voice: signed in, he is himself.
        assert web._not_the_one_signed_in(verdict(who="guest", id="")) is None


# --- A Flash for one ------------------------------------------------------


def test_with_no_team_nothing_is_asked_or_held_back(tmp_path):
    there = tmp_path / "a.txt"
    there.write_text("mine")
    assert not people.enabled()
    for who in (None, people.OWNER):
        with people.acting(who):
            assert not access.restricted()
            assert access.refuse_tool("shell", {}) is None
            assert "mine" in run("read", path=str(there))
            assert "find_document" not in {
                t["function"]["name"] for t in tools.flash_tools()}
    session = web.Session(watch=False)
    key = session.access.sign_in("10.0.0.9", "FlashDevice/1 Desk",
                                 "FlashBot/0.2", "bot")
    assert session.person_of(key) == people.OWNER
    assert not web.shared_device(session.access.about(key))


def test_private_folder_policy_overrides_shares_and_host_tools(office):
    person = office.sam
    access.set_panel(people.OWNER, "run", True, person=person)
    access.set_panel(people.OWNER, "sparks", True, person=person)
    access.share_folder(people.OWNER, str(office.acme), [person], True)
    people.set_file_access(people.OWNER, person, own_only=True, hide=True)
    home = access.own_folder(person)
    (home / "my-note.txt").write_text("my own note", encoding="utf-8")
    (home / "outside.txt").symlink_to(office.contract)
    with people.acting(person):
        assert "my own note" in run("read", path="my-note.txt")
        assert SECRET not in run("read", path=str(office.contract))
        assert SECRET not in run("read", path="outside.txt")
        assert "5 dollars" not in run("read", path=str(office.price))
        assert not access.offers("shell")
        assert not access.offers("give_spark")
        assert not access.offers("fetch")
        assert not access.has_panel("run")
        assert "Your files (.)" in access.places_note()
        assert str(home) not in access.places_note()
        assert access.display_paths(str(home / "my-note.txt")) == (
            "./my-note.txt")
        assert access.Reach(person).look(home / "my-note.txt").read
        assert not access.Reach(person).look(home / "outside.txt").read
    with people.acting(people.OWNER):
        assert SECRET in run("read", path=str(office.contract))


def test_private_folder_subagent_and_model_reader_keep_identity(
        office, monkeypatch):
    people.set_file_access(people.OWNER, office.sam, own_only=True)
    home = access.own_folder(office.sam)
    (home / "my-note.txt").write_text("own note", encoding="utf-8")
    said, done = [], threading.Event()

    def work(entry):
        said.extend([run("read", path="my-note.txt"),
                     run("read", path=str(office.price)),
                     run("shell", command="pwd")])
        stopped = threading.Event()
        said.extend(web.read_until_stopped(
            stopped, object(), lambda: iter([people.current()])))
        done.set()

    monkeypatch.setattr(agent, "_run", work)
    monkeypatch.setattr(agent, "_agents", {})
    with people.acting(office.sam):
        agent.start("open only my files")
    assert done.wait(5)
    assert "own note" in said[0]
    assert "5 dollars" not in said[1]
    assert "own folder" in said[2]
    assert said[3] == office.sam


def test_private_folder_invite_and_http_permissions(server, office):
    code = people.invite(people.OWNER, people.ADMIN,
                         own_only=True, hide_paths=True)
    admin = people.join(code, "Limited", "correct horse", "10.0.1.9")
    key = signed_in(server, admin)
    assert people.own_folder_only(admin)
    assert people.hide_paths(admin)
    assert not people.is_admin(admin)
    for command in (
            {"name": "people-password-reset", "arg": office.sam,
             "password": "unrelated new password"},
            {"name": "people-invite", "arg": "member"},
            {"name": "extension-remove", "arg": "something"},
            {"name": "project-new", "arg": str(office.clients)},
            {"name": "git-status"}):
        assert ask(server, key, "POST", "/api/command", command)[0] == 400
    status, data = ask(server, key, "POST", "/api/command",
                       {"name": "people"})
    assert status == 200
    assert json.loads(data)["places"] == [
        {"path": "Your files", "everyone": False}]
    status, data = ask(server, key, "POST", "/api/command",
                       {"name": "extensions"})
    assert status == 200 and json.loads(data)["readonly"]
    assert "secrets" not in json.loads(data)


def test_private_folder_provider_is_not_an_unrestricted_program(
        office, monkeypatch):
    from ollama import ResponseError

    from flash import providers

    people.set_file_access(people.OWNER, office.sam, own_only=True)
    monkeypatch.setattr(providers, "_find", lambda name: (
        object(), SimpleNamespace(name=name)))
    called = []
    monkeypatch.setattr(providers, "_lines", lambda *a: called.append(a))
    with people.acting(office.sam), pytest.raises(
            ResponseError, match="own folder"):
        providers.chat("@external/model", [])
    assert not called


def test_private_file_index_does_not_read_external_link(office, monkeypatch):
    from flash import filesearch

    people.set_file_access(people.OWNER, office.sam, own_only=True)
    home = access.own_folder(office.sam)
    (home / "inside.txt").write_text("my note", encoding="utf-8")
    (home / "outside.txt").symlink_to(office.contract)
    read = filesearch._read
    seen = []

    def record(path):
        seen.append(path)
        return read(path)

    monkeypatch.setattr(filesearch, "_read", record)
    with people.acting(office.sam):
        assert SECRET not in run("find_document", query="ACME million")
    assert seen == [home / "inside.txt"]
