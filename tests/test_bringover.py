# pylint: disable=C0114,C0116,W0621

import json
import zipfile
from pathlib import Path

import pytest

from flash import (
    bringover,
    connectors,
    instructions,
    memory,
    rules,
    skills,
    workbench,
    workspace,
)


@pytest.fixture(autouse=True)
def no_servers_started(monkeypatch):
    monkeypatch.setattr(connectors, "start", lambda: None)


def _tree_export(folder: Path) -> Path:
    """An export that keeps each chat as a tree of messages, an edit's
    old branch and a picture beside it, and custom instructions."""

    folder.mkdir(parents=True, exist_ok=True)
    (folder / "file-abc123-photo.png").write_bytes(b"\x89PNG fake")
    mapping = {
        "root": {"message": None, "parent": None, "children": ["ctx"]},
        "ctx": {"parent": "root", "children": ["u1"], "message": {
            "author": {"role": "user"},
            "content": {
                "content_type": "user_editable_context",
                "user_profile": "The user provided the following "
                                "information about themselves:\n"
                                "I build apps in Swift.",
                "user_instructions": "The user provided the additional "
                                     "info about how they would like you "
                                     "to respond:\nKeep answers short."}}},
        "u1": {"parent": "ctx", "children": ["a1", "a1old"], "message": {
            "author": {"role": "user"}, "create_time": 1700000000,
            "content": {"content_type": "multimodal_text", "parts": [
                {"asset_pointer": "file-service://file-abc123"},
                "What is in this photo?"]}}},
        "a1old": {"parent": "u1", "children": [], "message": {
            "author": {"role": "assistant"}, "create_time": 1700000001,
            "content": {"content_type": "text", "parts": ["Old answer"]}}},
        "a1": {"parent": "u1", "children": ["t1"], "message": {
            "author": {"role": "assistant"}, "create_time": 1700000002,
            "content": {"content_type": "text", "parts": ["A cat."]}}},
        "t1": {"parent": "a1", "children": [], "message": {
            "author": {"role": "tool"}, "create_time": 1700000003,
            "content": {"content_type": "text", "parts": ["tool noise"]}}},
    }
    (folder / "conversations.json").write_text(json.dumps([{
        "title": "Cat photo", "create_time": 1700000000,
        "update_time": 1700000005, "mapping": mapping, "current_node": "t1",
        "conversation_id": "c-1",
    }]))
    return folder


def _list_export(folder: Path) -> Path:
    """An export that keeps each chat as a list, with projects and
    memory beside it."""

    folder.mkdir(parents=True, exist_ok=True)
    (folder / "conversations.json").write_text(json.dumps([{
        "uuid": "conv-1", "name": "Trip plan",
        "created_at": "2026-01-02T10:00:00Z",
        "updated_at": "2026-01-02T11:00:00Z",
        "project": {"uuid": "proj-1"},
        "chat_messages": [
            {"sender": "human", "text": "Plan a trip",
             "content": [{"type": "text", "text": "Plan a trip"}],
             "attachments": [{"file_name": "notes.txt",
                              "extracted_content": "Beach, 3 days"}]},
            {"sender": "assistant", "text": "",
             "content": [{"type": "thinking", "thinking": "hmm"},
                         {"type": "text", "text": "Here is a plan."}]},
        ]}]))
    (folder / "projects.json").write_text(json.dumps([
        {"uuid": "proj-1", "name": "Travel", "description": "Trips",
         "prompt_template": "Always give prices in euros.",
         "docs": [{"filename": "budget.md", "content": "# Budget\n500"}]},
        {"uuid": "starter", "name": "How to use", "is_starter_project": True,
         "docs": []},
    ]))
    (folder / "memories.json").write_text(json.dumps([{
        "conversations_memory": "**Work**\n- Works on a game engine\n"
                                "- Likes dark mode",
        "project_memories": {"proj-1": "- Prefers trains to planes"},
    }]))
    return folder


def _agent_folder(home: Path) -> Path:
    """An agent's own dot folder in the home folder."""

    folder = home / ".otheragent"
    (folder / "skills" / "deploy").mkdir(parents=True)
    (folder / "skills" / "deploy" / "SKILL.md").write_text(
        "---\nname: deploy\ndescription: Ship the site\n---\n1. Build\n")
    (folder / "skills" / "deploy" / "check.sh").write_text("echo ok\n")
    (folder / "agents").mkdir()
    (folder / "agents" / "reviewer.md").write_text(
        "---\nname: reviewer\ndescription: Reviews code\n---\nBe strict.\n")
    (folder / "commands" / "git").mkdir(parents=True)
    (folder / "commands" / "git" / "commit.md").write_text(
        "---\ndescription: Commit staged work\n---\nCommit with $ARGUMENTS\n")
    (folder / "prompts").mkdir()
    (folder / "prompts" / "explain.toml").write_text(
        'description = "Explain code"\nprompt = """\nExplain {{args}}\n"""\n')
    (folder / "NOTES.md").write_text("Use tabs, never spaces.\n")
    (folder / "README.md").write_text("Not instructions\n")
    (folder / "settings.json").write_text(json.dumps({
        "permissions": {"allow": ["Bash(npm test:*)", "Bash(rm -rf:*)",
                                  "Read(~/code)"],
                        "deny": ["Bash(git push --force)"]},
        "mcpServers": {"notes": {"command": "notes-mcp", "args": ["--x"]}},
    }))
    (folder / "config.toml").write_text(
        '[mcp_servers.search]\ncommand = "search-mcp"\nargs = ["-q"]\n')
    sessions_dir = folder / "projects" / "home-me-code"
    sessions_dir.mkdir(parents=True)
    lines = [
        {"type": "summary", "summary": "Fix the build"},
        {"type": "user", "cwd": str(home), "message": {
            "role": "user", "content": "<context>env</context>"}},
        {"type": "user", "cwd": str(home), "timestamp": "2026-02-01T09:00:00Z",
         "message": {"role": "user", "content": "Why does the build fail?"}},
        {"type": "assistant", "message": {"role": "assistant", "content": [
            {"type": "text", "text": "A missing import."}]}},
        {"type": "assistant", "message": {"role": "assistant", "content": [
            {"type": "tool_use", "name": "x"}]}},
        {"type": "user", "message": {"role": "user", "content": [
            {"type": "tool_result", "content": "ok"}]}},
        {"type": "assistant", "message": {"role": "assistant", "content": [
            {"type": "text", "text": "Fixed it."}]}},
    ]
    (sessions_dir / "s1.jsonl").write_text(
        "\n".join(json.dumps(line) for line in lines))
    rollout = folder / "sessions" / "2026" / "02" / "02"
    rollout.mkdir(parents=True)
    (rollout / "rollout-1.jsonl").write_text("\n".join(json.dumps(x) for x in [
        {"type": "session_meta", "payload": {"cwd": "/tmp"}},  # nosec B108
        {"type": "response_item", "payload": {
            "type": "message", "role": "user",
            "content": [{"type": "input_text", "text": "List files"}]}},
        {"type": "response_item", "payload": {
            "type": "message", "role": "assistant",
            "content": [{"type": "output_text", "text": "Done."}]}},
    ]))
    (folder / "cache").mkdir()
    (folder / "cache" / "junk.jsonl").write_text(json.dumps(
        {"role": "user", "content": "should be skipped"}))
    return folder


def test_a_tree_export_brings_its_chats_pictures_and_instructions(tmp_path):
    found = bringover.read(str(_tree_export(tmp_path / "export")))
    assert len(found.chats) == 1
    chat = found.chats[0]
    assert chat["title"] == "Cat photo"
    # The branch it was left on, without the tool's message.
    assert [m["text"] for m in chat["messages"]] == [
        "What is in this photo?", "A cat."]
    assert chat["messages"][0]["files"][0].name.startswith("file-abc123")
    assert found.instructions == ["Keep answers short."]
    assert found.memories == ["I build apps in Swift."]

    result = bringover.keep(found)
    assert result["added"]["chats"] == 1
    saved = result["chats"][0]
    assert saved["log"][0]["type"] == "user"
    assert saved["log"][0]["files"][0]["name"] == "file-abc123-photo.png"
    assert saved["messages"][1] == {"role": "assistant", "content": "A cat."}
    assert workspace.chat_saved(saved["id"])
    assert instructions.read() == "Keep answers short."
    assert "I build apps in Swift." in memory.list_memory()


def test_a_zipped_export_reads_the_same(tmp_path):
    folder = _tree_export(tmp_path / "export")
    packed = tmp_path / "export.zip"
    with zipfile.ZipFile(packed, "w") as archive:
        for path in folder.iterdir():
            archive.write(path, f"export/{path.name}")
        archive.writestr("../escape.txt", "no")
    with bringover.reading(str(packed)) as found:
        assert len(found.chats) == 1
        assert bringover.keep(found)["added"]["chats"] == 1
    assert not (tmp_path / "escape.txt").exists()


def test_a_list_export_brings_projects_files_and_memory(tmp_path):
    found = bringover.read(str(_list_export(tmp_path / "export")))
    assert [p["name"] for p in found.projects] == ["Travel"]
    assert found.projects[0]["memory"] == ["Prefers trains to planes"]
    assert found.memories == ["Works on a game engine", "Likes dark mode"]
    chat = found.chats[0]
    assert chat["messages"][1]["text"] == "Here is a plan."
    assert chat["project"] == "list:proj-1"

    result = bringover.keep(found)
    assert result["added"]["projects"] == 1
    project = workspace.projects()[0]
    assert project.name == "Travel"
    assert "euros" in project.instructions
    assert (Path(project.path) / "budget.md").read_text() == "# Budget\n500"
    assert memory.list_memory(memory.project_path(project.id)) == [
        "Prefers trains to planes"]
    saved = result["chats"][0]
    assert saved["project"] == project.id
    # The attached file's words reach the model; the log names it.
    assert "Beach, 3 days" in saved["messages"][0]["content"]
    assert "(attached: notes.txt)" in saved["log"][0]["text"]


def test_bringing_the_same_export_twice_adds_nothing(tmp_path):
    folder = _list_export(tmp_path / "export")
    bringover.keep(bringover.read(str(folder)))
    again = bringover.keep(bringover.read(str(folder)))
    assert not any(again["added"].values())
    assert again["known"]["chats"] == 1
    assert again["known"]["projects"] == 1
    assert len(workspace.load_chats()) == 1
    assert bringover.said(again) == "All of it was here already."


def test_an_agent_folder_brings_everything_it_keeps(tmp_path):
    home = Path.home()
    folder = _agent_folder(home)
    found = bringover.read(str(folder))
    names = {s["name"]: s for s in found.skills}
    assert set(names) == {"deploy", "reviewer", "git-commit", "explain"}
    assert names["deploy"]["files"] == [{"name": "check.sh",
                                         "text": "echo ok\n"}]
    assert names["reviewer"]["kind"] == "character"
    assert "$ARGUMENTS" in names["git-commit"]["content"]
    assert found.instructions == ["Use tabs, never spaces."]
    assert set(found.connectors) == {"notes", "search"}
    assert {(r["verdict"], r["match"]) for r in found.rules} == {
        ("allow", "npm test"), ("never", "git push --force")}
    titles = sorted(c["title"] for c in found.chats)
    assert titles == ["Fix the build", "List files"]
    build = next(c for c in found.chats if c["title"] == "Fix the build")
    assert [m["text"] for m in build["messages"]] == [
        "Why does the build fail?", "A missing import.\n\nFixed it."]

    result = bringover.keep(found)
    # Rules come over only when picked.
    assert result["added"]["rules"] == 0
    assert rules.load() == []
    assert skills.find("deploy", guides=False).description == "Ship the site"
    assert (skills.skills_dir() / "deploy" / "check.sh").exists()
    assert set(connectors.read_config()) == {"notes", "search"}
    assert instructions.read() == "Use tabs, never spaces."

    picked = bringover.keep(bringover.read(str(folder)), ["rules"])
    assert picked["added"]["rules"] == 2
    assert {r["verdict"] for r in rules.load()} == {"allow", "never"}


def test_a_repository_keeps_its_own_notes(tmp_path):
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / "NOTES.md").write_text("Run make test")
    found = bringover.read(str(repo))
    assert not found.instructions
    assert found.notes


def test_a_chat_brought_over_joins_the_project_for_its_folder(tmp_path):
    code = tmp_path / "code"
    code.mkdir()
    project = workspace.create_project("Code", str(code))
    session = tmp_path / "s.jsonl"
    session.write_text("\n".join(json.dumps(x) for x in [
        {"cwd": str(code), "message": {"role": "user", "content": "hi"}},
        {"message": {"role": "assistant", "content": "hello"}},
    ]))
    result = bringover.keep(bringover.read(str(session)))
    assert result["chats"][0]["project"] == project.id


def test_the_open_bundle_brings_every_kind(tmp_path):
    bundle = {
        "flash_import": 1,
        "memories": ["Has a dog"],
        "instructions": "Use metric.",
        "chats": [{"title": "Hello", "project": "p1", "messages": [
            {"role": "user", "text": "Hi"},
            {"role": "assistant", "text": "Hello!"}]}],
        "projects": [{"id": "p1", "name": "Garden", "instructions": "Plants",
                      "memory": ["Soil is clay"],
                      "files": [{"name": "plan.txt", "text": "tomatoes"}]}],
        "skills": [{"name": "Water Plants", "description": "When to water",
                    "content": "Water at dawn."}],
        "tasks": [{"name": "Morning", "prompt": "Check the weather",
                   "schedule": "daily 7:00"}],
        "connectors": {"mcpServers": {"garden": {"url": "https://x/mcp"}}},
        "rules": [{"kind": "command", "match": "ls", "verdict": "allow"}],
    }
    path = tmp_path / "bundle.json"
    path.write_text(json.dumps(bundle))
    result = bringover.keep(bringover.read(str(path)), list(bringover.KINDS))
    assert result["added"] == {
        "memories": 1, "instructions": 1, "chats": 1, "projects": 1,
        "skills": 1, "tasks": 1, "connectors": 1, "rules": 1}
    assert skills.find("water-plants", guides=False) is not None
    assert workbench.tasks()[0]["prompt"] == "Check the weather"
    garden = workspace.projects()[0]
    assert result["chats"][0]["project"] == garden.id
    assert "Brought over 1 memory" in bringover.said(result)


def test_a_skill_of_the_same_name_is_kept_beside_the_users(tmp_path):
    skills.manage("create", "deploy", description="Mine", content="My way")
    folder = _agent_folder(Path.home())
    bringover.keep(bringover.read(str(folder)), ["skills"])
    assert skills.find("deploy", guides=False).body == "My way"
    assert skills.find("deploy-2", guides=False).body == "1. Build"


def test_a_tool_server_of_the_same_name_is_left_alone(tmp_path):
    connectors.write_config({"notes": {"command": "mine"}})
    found = bringover.read(str(_agent_folder(Path.home())))
    result = bringover.keep(found, ["connectors"])
    assert connectors.read_config()["notes"] == {"command": "mine"}
    assert any("notes" in n for n in result["notes"])


def test_pasted_text_is_still_memories():
    found = bringover.read(text="- Lives in Oakland\n- Uses vim")
    assert found.memories == ["Lives in Oakland", "Uses vim"]


def test_plain_chats_and_activity(tmp_path):
    plain = tmp_path / "chats.json"
    plain.write_text(json.dumps([{"title": "Q", "chat": {"messages": [
        {"role": "user", "content": "2+2?"},
        {"role": "assistant", "content": "4"}]}}]))
    assert bringover.read(str(plain)).chats[0]["title"] == "Q"
    activity = tmp_path / "MyActivity.json"
    activity.write_text(json.dumps([
        {"header": "Assistant", "title": "Prompted what is a cat",
         "time": "2026-03-01T10:00:00Z",
         "safeHtmlItem": [{"html": "<p>An <b>animal</b>.</p>"}]},
        {"header": "Assistant", "title": "Prompted and a dog",
         "time": "2026-03-01T10:05:00Z",
         "safeHtmlItem": [{"html": "<p>Also one.</p>"}]},
    ]))
    chats = bringover.read(str(activity)).chats
    assert len(chats) == 1
    assert [m["text"] for m in chats[0]["messages"]] == [
        "what is a cat", "An animal.", "and a dog", "Also one."]


def test_agents_on_this_computer_are_found(tmp_path):
    _agent_folder(Path.home())
    (Path.home() / ".flash" / "skills").mkdir(parents=True, exist_ok=True)
    (Path.home() / ".empty").mkdir()
    found = bringover.agents_here()
    assert [a["name"] for a in found] == ["otheragent"]
    assert found[0]["counts"]["skills"] == 4


def test_a_registered_reader_adds_its_own(tmp_path):
    def reader(path, found):
        if path.suffix == ".mine":
            found.memories.append("From my own format")

    bringover.register(reader)
    try:
        source = tmp_path / "x.mine"
        source.write_text("whatever")
        assert "From my own format" in bringover.read(str(source)).memories
    finally:
        bringover.unregister(reader)


def test_an_extensions_importer_answers_with_a_bundle(tmp_path, monkeypatch):
    from flash import extensions

    importer = extensions.Importer(name="mine", label="Mine", run=["x"])
    monkeypatch.setattr(extensions, "importers",
                        lambda: [(object(), importer)])
    monkeypatch.setattr(extensions, "call_importer", lambda e, i, r: {
        "ok": True, "bundle": {"skills": [{"name": "s", "description": "d",
                                           "content": "c"}]}})
    source = tmp_path / "x.bin"
    source.write_bytes(b"\x00\x01")
    found = bringover.read(str(source))
    assert [s["name"] for s in found.skills] == ["s"]
    assert "Mine" in found.sources


def test_the_summary_lists_what_it_found(tmp_path):
    shown = bringover.summary(bringover.read(str(_list_export(
        tmp_path / "export"))))
    assert shown["counts"]["chats"] == 1
    assert shown["examples"]["projects"] == ["Travel"]
    assert "rules" not in shown["default"]


def test_a_missing_path_says_so():
    with pytest.raises(OSError):
        bringover.read("/no/such/place")


def test_the_web_commands_read_preview_and_keep(tmp_path):
    from flash import web

    folder = _list_export(tmp_path / "export")
    session = web.Session()
    shown = web.command(session, {"name": "bringover-preview",
                                  "path": str(folder)})
    assert shown["counts"]["projects"] == 1
    assert workspace.projects() == []

    kept = web.command(session, {"name": "bringover", "path": str(folder),
                                 "kinds": ["chats", "projects"]})
    assert kept["added"]["chats"] == 1
    assert kept["added"]["memories"] == 0
    assert "chats" not in kept
    chat_id = next(iter(kept_id for kept_id in session.chats))
    assert session.chats[chat_id].title == "Trip plan"
    with pytest.raises(ValueError):
        web.command(session, {"name": "bringover", "path": "/no/such"})


def test_an_uploaded_export_is_read(tmp_path):
    from flash import web

    folder = _tree_export(tmp_path / "export")
    packed = tmp_path / "export.zip"
    with zipfile.ZipFile(packed, "w") as archive:
        for path in folder.iterdir():
            archive.write(path, path.name)
    upload = workspace.keep_upload("export.zip", packed.read_bytes())
    kept = web.command(web.Session(), {"name": "bringover",
                                       "file": upload["id"]})
    assert kept["added"]["chats"] == 1
    assert kept["said"].startswith("Brought over")


def test_the_command_line_brings_over_and_lists(tmp_path, capsys):
    from flash import ai

    folder = _agent_folder(Path.home())
    assert ai._bring_over(str(folder), "skills")
    assert skills.find("deploy", guides=False) is not None
    assert workspace.load_chats() == []
    assert ai._bring_over("")
    assert not ai._bring_over(str(folder), "nonsense")


def test_browse_lists_export_files_and_folders_for_owner(tmp_path):
    from flash import people, web

    (tmp_path / "folder").mkdir()
    (tmp_path / "claude.zip").write_bytes(b"test")
    (tmp_path / "not-an-export.exe").write_bytes(b"test")
    session = web.Session(watch=False)
    result = web.command(session, {"name": "bringover-browse",
                                   "path": str(tmp_path)})
    assert [x["name"] for x in result["entries"]] == ["folder", "claude.zip"]
    people.turn_on("Owner")
    code = people.invite(people.OWNER, people.ADMIN)
    person = people.join(code, "Admin", "secure password")
    with people.acting(person), pytest.raises(ValueError):
        web.command(session, {"name": "bringover-browse",
                              "path": str(tmp_path)})


def test_large_claude_conversations_array_is_streamed(tmp_path, monkeypatch):
    monkeypatch.setattr(bringover, "MAX_JSON_BYTES", 80)
    monkeypatch.setattr(bringover, "JSON_CHUNK", 23)
    path = tmp_path / "conversations.json"
    path.write_text(json.dumps([
        {"uuid": str(i), "name": f"Chat {i}", "chat_messages": [
            {"sender": "human", "text": "hi", "attachments": 12},
            {"sender": "assistant", "text": "hello", "files": None}]}
        for i in range(15)]), encoding="utf-8")
    found = bringover.read(str(path))
    assert len(found.chats) == 15
    assert found.chats[0]["messages"][1]["text"] == "hello"


def test_over_budget_claude_import_refuses_before_keep(tmp_path, monkeypatch):
    from flash import web

    monkeypatch.setattr(bringover, "MAX_KEPT_CHARS", 10)
    path = tmp_path / "conversations.json"
    path.write_text(json.dumps([
        {"uuid": "x", "chat_messages": [
            {"sender": "human", "text": "large conversation text"}]}]),
        encoding="utf-8")
    session = web.Session(watch=False)
    before = len(session.chats)
    with pytest.raises(ValueError, match="safely"):
        web.command(session, {"name": "bringover", "path": str(path)})
    assert len(session.chats) == before
