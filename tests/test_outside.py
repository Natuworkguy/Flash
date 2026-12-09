# pylint: disable=C0114,C0116
"""Skills and commands other tools put in the shared folders."""

import pytest

from flash import extensions, outside, skills


@pytest.fixture
def places(tmp_path, monkeypatch):
    home = tmp_path / "home"
    work = tmp_path / "work"
    home.mkdir()
    work.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setattr(outside, "LOOK_IN_PROJECT", True)
    monkeypatch.chdir(work)
    return home, work


def _skill(root, name, description="Do the thing", body="1. Step one"):
    folder = root / name
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: {description}\n---\n{body}\n",
        encoding="utf-8")
    return folder


def test_a_skill_the_installer_put_in_the_project_is_found(places):
    _, work = places
    _skill(work / ".agents" / "skills", "web-design")
    found = outside.skills()
    assert [(f.name, f.where, f.project) for f in found] == [
        ("web-design", ".agents/skills", True)]


def test_home_skills_are_found_and_the_project_one_wins_a_name(places):
    home, work = places
    _skill(home / ".config" / "agents" / "skills", "deploy", "home one")
    _skill(work / ".agents" / "skills", "deploy", "project one")
    _skill(home / ".agents" / "skills", "review")
    found = {f.name: f for f in outside.skills()}
    assert found["deploy"].description == "project one"
    assert found["review"].where == "~/.agents/skills"


def test_shared_skills_join_the_knowledge_base_and_can_be_read(places):
    _, work = places
    folder = _skill(work / ".agents" / "skills", "pdf-tools",
                    body="Read refs.md first.")
    (folder / "refs.md").write_text("the refs", encoding="utf-8")
    guide = skills.find("pdf-tools")
    assert guide is not None
    assert guide.builtin == skills.SHARED + ".agents/skills"
    assert "Read refs.md first." in skills.view("pdf-tools")
    assert "refs.md" in skills.view("pdf-tools")
    assert skills.view("pdf-tools", "refs.md") == "the refs"
    assert "pdf-tools: Do the thing (from .agents/skills)" in \
        skills.knowledge_listing()


def test_a_skill_without_steps_or_with_a_bad_name_is_skipped(places):
    _, work = places
    _skill(work / ".agents" / "skills", "empty", body="")
    _skill(work / ".agents" / "skills", "Bad Name")
    assert outside.skills() == []


def test_a_command_file_is_a_slash_command(places):
    home, _ = places
    folder = home / ".agents" / "commands"
    (folder / "git").mkdir(parents=True)
    (folder / "rederive.md").write_text(
        "---\ndescription: Derive it again\n---\nRederive $ARGUMENTS now",
        encoding="utf-8")
    (folder / "git" / "commit.md").write_text("# Commit it\nMake a commit.",
                                              encoding="utf-8")
    found = {f.name: f for f in outside.commands()}
    assert found["rederive"].description == "Derive it again"
    assert found["git-commit"].description == "Commit it"
    hit = extensions.find_command("/rederive the schema")
    assert hit is not None
    ext, command, rest = hit
    assert ext.name == "~/.agents/commands"
    assert extensions.expand_prompt(command, rest) == \
        "Rederive the schema now"


def test_a_command_cannot_hide_one_of_flashs_own(places, monkeypatch):
    home, _ = places
    monkeypatch.setattr(outside, "_reserved",
                        lambda: frozenset({"/help"}))
    folder = home / ".agents" / "commands"
    folder.mkdir(parents=True)
    (folder / "help.md").write_text("Not Flash's help", encoding="utf-8")
    assert outside.commands() == []


def test_listed_and_removed(places):
    home, work = places
    _skill(work / ".agents" / "skills", "web-design")
    folder = home / ".agents" / "commands"
    folder.mkdir(parents=True)
    (folder / "ship.md").write_text("Ship it", encoding="utf-8")
    shown = outside.listed()
    assert {(i["kind"], i["name"]) for i in shown} == {
        ("skill", "web-design"), ("command", "ship")}
    assert outside.remove("skill", "web-design")
    assert not (work / ".agents" / "skills" / "web-design").exists()
    assert outside.remove("command", "ship")
    assert not (folder / "ship.md").exists()
    assert not outside.remove("command", "ship")


def test_project_folders_are_not_read_twice_from_home(places,
                                                      monkeypatch):
    home, _ = places
    monkeypatch.chdir(home)
    _skill(home / ".agents" / "skills", "only")
    assert [(f.where, f.project) for f in outside.skills()] == [
        ("~/.agents/skills", False)]


@pytest.mark.parametrize("typed, run", [
    ("npx skills add owner/repo",
     "npx skills add owner/repo --agent universal --yes"),
    ("npx -y skills add owner/repo -g && ls",
     "npx -y skills add owner/repo -g --agent universal --yes && ls"),
    ("npx skills add owner/repo -a universal",
     "npx skills add owner/repo -a universal --yes"),
    ("pnpm dlx skills add o/r --skill x -y",
     "pnpm dlx skills add o/r --skill x -y --agent universal"),
    ("npx skills add o/r --all", "npx skills add o/r --all"),
    ("npx skills list", "npx skills list"),
    ("echo skills add", "echo skills add"),
])
def test_the_skills_installer_is_told_what_it_would_ask(typed, run):
    assert outside.fit_command(typed) == run
