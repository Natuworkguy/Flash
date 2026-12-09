# pylint: disable=C0114,C0116

import json

from flash import connectors, extensions, theme, tools, web, workspace


def test_make_project_moves_the_chat(tmp_path, monkeypatch):
    session = web.Session()
    session.hub = web.Hub()
    chat = session.new_chat()
    sink = web._sink(session, chat)
    monkeypatch.setattr(theme, "_sink", lambda: sink)
    said = tools.make_project("Dash", str(tmp_path), "Use pytest.")
    assert "This chat is in it now" in said
    made = next(p for p in workspace.projects() if p.name == "Dash")
    assert chat.project == made.id
    assert made.instructions == "Use pytest."


def test_make_project_in_the_terminal(tmp_path, monkeypatch):
    monkeypatch.setattr(theme, "_sink", lambda: None)
    said = tools.make_project("Solo", str(tmp_path))
    assert "Projects" in said
    assert any(p.name == "Solo" for p in workspace.projects())


def test_request_connector_asks_first(monkeypatch):
    asked = []
    monkeypatch.setattr(tools, "ultra_auto", lambda: False)
    monkeypatch.setattr(tools, "_user_allows",
                        lambda q, **_: asked.append(q) or False)
    said = tools.request_connector("gh", "npx -y server-github",
                                   "to read the issues")
    assert said.startswith("The user said no")
    assert "to read the issues" in asked[0]
    assert "gh" not in connectors.read_config()


def test_request_connector_in_ultra_adds_it(monkeypatch):
    monkeypatch.setattr(tools, "ultra_auto", lambda: True)
    monkeypatch.setattr(connectors, "refresh", lambda *a, **k: [])
    said = tools.request_connector("docs", "https://example.com/mcp")
    assert said.startswith("Added docs")
    assert connectors.read_config()["docs"] == {
        "url": "https://example.com/mcp"}
    assert "already" in tools.request_connector(
        "docs", "https://example.com/mcp")


def test_request_extension_installs_once_allowed(tmp_path, monkeypatch):
    folder = tmp_path / "ext"
    folder.mkdir()
    (folder / extensions.MANIFEST).write_text(json.dumps(
        {"name": "helper", "prompt": "p.md"}), encoding="utf-8")
    (folder / "p.md").write_text("Be kind.", encoding="utf-8")
    monkeypatch.setattr(tools, "ultra_auto", lambda: False)
    monkeypatch.setattr(tools, "_user_allows", lambda q, **_: True)
    said = tools.request_extension(f"path@{folder}", "for tone")
    assert said.startswith("Installed helper")
    assert extensions.find("helper") is not None


def test_auto_takeover_is_off_until_asked(monkeypatch):
    from flash import keepalive, sparks

    took = []
    monkeypatch.setattr(sparks, "keeper", lambda: {"pid": 1, "code": "/x"})
    monkeypatch.setattr(keepalive, "take_over", lambda: took.append(1))
    monkeypatch.delenv("SPARKS_AUTO_TAKEOVER", raising=False)
    assert keepalive.take_over_if_wanted() == ""
    keepalive.set_auto_takeover(True)
    said = []
    assert "Took over" in keepalive.take_over_if_wanted(said.append)
    assert took and said

    def refuse():
        raise keepalive.KeepAliveError("it is open")

    monkeypatch.setattr(keepalive, "take_over", refuse)
    assert "it is open" in keepalive.take_over_if_wanted()
    keepalive.set_auto_takeover(False)
    assert not keepalive.auto_takeover()


def _chat_in_projects(monkeypatch):
    session = web.Session()
    session.hub = web.Hub()
    chat = session.new_chat()
    sink = web._sink(session, chat)
    monkeypatch.setattr(theme, "_sink", lambda: sink)
    return session, chat


def test_chat_project_moves_and_lists(tmp_path, monkeypatch):
    _, chat = _chat_in_projects(monkeypatch)
    monkeypatch.setattr(tools, "NO_COMMAND_CONFIRMATION", True)
    one = workspace.create_project("One", str(tmp_path))
    two = workspace.create_project("Two", str(tmp_path))

    assert "in One" in tools.chat_project("move", "One")
    assert chat.project == one.id
    tools.chat_project("add", "two")
    assert chat.projects() == [one.id, two.id]
    assert chat.saved()["also"] == [two.id]
    # Moved: Two is the one it works in, and One still lists it.
    tools.chat_project("move", "Two")
    assert chat.projects() == [two.id, one.id]
    tools.chat_project("remove", "Two")
    assert chat.project == one.id and chat.also == []
    assert "no project" in tools.chat_project("clear")
    assert chat.projects() == []
    assert tools.chat_project("add", "Nope").startswith("Error")


def test_chat_project_asks_outside_auto(tmp_path, monkeypatch):
    _, chat = _chat_in_projects(monkeypatch)
    workspace.create_project("Asked", str(tmp_path))
    asked = []
    monkeypatch.setattr(tools, "NO_COMMAND_CONFIRMATION", False)
    monkeypatch.setattr(tools, "_user_allows",
                        lambda q, **_: asked.append(q) or False)
    assert tools.chat_project("move", "Asked") == "Blocked by user"
    assert "Asked" in asked[0]
    assert chat.project == ""


def test_a_chat_in_several_projects_survives_a_restart(tmp_path):
    one = workspace.create_project("Keep one", str(tmp_path))
    two = workspace.create_project("Keep two", str(tmp_path))
    session = web.Session()
    session.hub = web.Hub()
    chat = session.new_chat()
    web.set_chat_projects(session, chat, [one.id, two.id])
    back = web.Chat.restore(json.loads(json.dumps(chat.saved())))
    assert back.projects() == [one.id, two.id]
    assert chat.summary()["projects"] == [one.id, two.id]
