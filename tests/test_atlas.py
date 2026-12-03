# pylint: disable=C0114,C0115,C0116,W0212,W0621

import os
from types import SimpleNamespace

import pytest

from flash import atlas


def project(pid, path, name="Site", folders=()):
    return SimpleNamespace(id=pid, name=name, path=str(path),
                           folders=list(folders), created=1.0)


def chat(cid, *said, project="", title="A chat", updated=10.0):
    messages = []
    for text in said:
        messages.append({"role": "user", "content": text})
        messages.append({"role": "assistant", "content": "Done."})
    return {"id": cid, "title": title, "messages": messages,
            "updated": updated, "project": project}


def build(**given):
    given.setdefault("projects", [])
    given.setdefault("chats", [])
    given.setdefault("terminal", [])
    given.setdefault("remembered", [])
    given.setdefault("made", [])
    return atlas.build(**given)


def by_kind(result, kind):
    return {n["label"]: n for n in result["nodes"] if n["kind"] == kind}


def linked(result, a, b):
    pair = sorted([a["id"], b["id"]])
    return pair in result["links"]


# --- Names -----------------------------------------------------------------

@pytest.mark.parametrize("text, names", [
    ("Can you email Priya about the launch?", ["Priya"]),
    ("my brother Sam Lee is visiting", ["Sam Lee"]),
    ("Lunch with Jo on Friday", ["Jo"]),
    ("Remind me of Ana's birthday", ["Ana"]),
    ("Our client, called Mira, wants changes", ["Mira"]),
    ("tell Sam Friday works", ["Sam"]),
])
def test_names_are_found_by_a_cue(text, names):
    assert atlas.names_in(text) == names


@pytest.mark.parametrize("text", [
    "The Report is due. Python and Rust are fine.",
    "ask me later", "Tell Everyone thanks", "call Flash", "email them",
])
def test_capitals_alone_are_not_people(text):
    assert atlas.names_in(text) == []


# --- The map ---------------------------------------------------------------

def test_a_chat_joins_its_project_and_the_people_in_it(tmp_path):
    site = project("aaaa1111", tmp_path, "Site")
    result = build(projects=[site], chats=[
        chat("c1", "email Priya the plan", project="aaaa1111",
             title="Launch plan")])
    projects, threads = by_kind(result, "project"), by_kind(result, "thread")
    people = by_kind(result, "person")
    assert linked(result, threads["Launch plan"], projects["Site"])
    assert linked(result, people["Priya"], threads["Launch plan"])
    assert threads["Launch plan"]["open"] == {"chat": "c1"}
    assert projects["Site"]["open"] == {"project": "aaaa1111"}


def test_people_come_only_from_what_the_user_wrote():
    said = {"id": "c1", "title": "T", "updated": 1.0, "project": "",
            "messages": [{"role": "user", "content": "hi"},
                         {"role": "assistant",
                          "content": "I will email Priya."}]}
    assert by_kind(build(chats=[said]), "person") == {}


def test_an_empty_chat_is_left_off():
    empty = {"id": "c1", "title": "New chat", "messages": [],
             "updated": 1.0}
    assert by_kind(build(chats=[empty]), "thread") == {}


def test_memory_and_other_sources_add_people(monkeypatch):
    monkeypatch.setattr(atlas, "PEOPLE_SOURCES", [
        lambda: [{"name": "Rae", "about": "Their editor",
                  "threads": ["c1"]}],
        lambda: 1 / 0,
    ])
    result = build(chats=[chat("c1", "hello")],
                   remembered=["My sister is Ines, a nurse in Lisbon"])
    people = by_kind(result, "person")
    assert people["Ines"]["sub"].startswith("My sister is Ines")
    assert people["Rae"]["sub"] == "Their editor"
    assert linked(result, people["Rae"], by_kind(result, "thread")["A chat"])


def test_a_first_name_joins_the_one_full_name_it_starts():
    result = build(chats=[chat("c1", "my colleague Sam Lee called"),
                          chat("c2", "ping Sam about it", title="Other")])
    people = by_kind(result, "person")
    assert list(people) == ["Sam Lee"]
    other = by_kind(result, "thread")["Other"]
    assert linked(result, people["Sam Lee"], other)


def test_project_files_newest_first_without_hidden_or_build_output(tmp_path):
    (tmp_path / "old.md").write_text("x")
    (tmp_path / "new.md").write_text("x")
    for skipped in (".git", "node_modules"):
        (tmp_path / skipped).mkdir()
        (tmp_path / skipped / "inside.js").write_text("x")
    (tmp_path / ".env").write_text("x")
    os.utime(tmp_path / "old.md", (1, 1))
    result = build(projects=[project("aaaa1111", tmp_path)])
    files = [n["label"] for n in result["nodes"] if n["kind"] == "file"]
    assert files == ["new.md", "old.md"]
    assert by_kind(result, "file")["new.md"]["open"] == {
        "path": str(tmp_path / "new.md")}


def test_a_chat_that_names_a_file_is_linked_to_it(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "pricing.py").write_text("x")
    (tmp_path / "a.md").write_text("x")
    result = build(projects=[project("aaaa1111", tmp_path)], chats=[
        chat("c1", "fix the bug in pricing.py please", title="Bug"),
        chat("c2", "read a.md", title="Short")])
    files, threads = by_kind(result, "file"), by_kind(result, "thread")
    assert linked(result, files["pricing.py"], threads["Bug"])
    # Too short a name to be sure it means that file.
    assert not linked(result, files["a.md"], threads["Short"])


def test_made_files_hang_off_their_chat():
    made = [{"id": "f1", "name": "chart.png", "chat": "c1",
             "chat_title": "Sales", "made": 5.0, "index": 3}]
    result = build(chats=[chat("c1", "make a chart", title="Sales")],
                   made=made)
    files = by_kind(result, "file")
    sales = by_kind(result, "thread")["Sales"]
    assert linked(result, files["chart.png"], sales)
    assert files["chart.png"]["open"]["made"]["index"] == 3


def test_a_terminal_chat_joins_the_project_it_ran_in(tmp_path):
    inside = tmp_path / "app"
    inside.mkdir()
    kept = {"id": "ab12cd34", "title": "Refactor", "cwd": str(inside),
            "updated": 3.0,
            "messages": [{"role": "user", "content": "go"}]}
    result = build(projects=[project("aaaa1111", tmp_path, "App")],
                   terminal=[kept])
    thread = by_kind(result, "thread")["Refactor"]
    assert thread["open"] == {"resume": "Refactor"}
    assert linked(result, thread, by_kind(result, "project")["App"])


def test_the_map_stays_small(monkeypatch, tmp_path):
    monkeypatch.setattr(atlas, "MOST_THREADS", 5)
    monkeypatch.setattr(atlas, "MOST_FILES_PER_PROJECT", 3)
    monkeypatch.setattr(atlas, "MOST_PEOPLE", 2)
    for i in range(10):
        (tmp_path / f"f{i}.txt").write_text("x")
    chats = [chat(f"c{i}", f"email Person{chr(97 + i)} now", updated=i)
             for i in range(10)]
    result = build(projects=[project("aaaa1111", tmp_path)], chats=chats)
    assert result["counts"] == {"project": 1, "thread": 5, "file": 3,
                                "person": 2}
    # The newest chats are the ones kept.
    kept = {n["open"]["chat"] for n in result["nodes"]
            if n["kind"] == "thread"}
    assert kept == {"c5", "c6", "c7", "c8", "c9"}


def test_a_common_file_name_links_only_within_its_project(tmp_path):
    one, two = tmp_path / "one", tmp_path / "two"
    for folder in (one, two):
        folder.mkdir()
        (folder / "README.md").write_text("x")
    result = build(
        projects=[project("aaaa1111", one, "One"),
                  project("bbbb2222", two, "Two")],
        chats=[chat("c1", "update README.md", project="aaaa1111",
                    title="Docs"),
               chat("c2", "what is in README.md?", title="Loose")])
    docs = by_kind(result, "thread")["Docs"]
    loose = by_kind(result, "thread")["Loose"]
    readmes = [n for n in result["nodes"] if n["label"] == "README.md"]
    mine = [n for n in readmes if linked(result, n, docs)]
    assert [n["open"]["path"] for n in mine] == [str(one / "README.md")]
    assert not any(linked(result, n, loose) for n in readmes)
