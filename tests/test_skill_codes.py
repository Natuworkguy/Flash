"""Skills passed to someone as a code, and added back from one."""

import pytest

from flash import skills, tools


@pytest.fixture(autouse=True)
def _own_skills(tmp_path, monkeypatch):
    monkeypatch.setattr(skills, "skills_dir", lambda: tmp_path / "skills")


def _make(name="ship-it",
          body="1. Bump the version.\n2. Tag it: `git tag v1`.\n\nÜnïcödé "
               "survives."):
    skills.manage("create", name, description="Cut a release", content=body,
                  by="you")


def test_a_skill_survives_the_trip_through_a_code():
    _make()
    code = skills.share_code("ship-it")
    assert code.startswith(skills.CODE_PREFIX) and " " not in code
    skills.remove("ship-it")
    assert skills.add_from_code(code) == "Added skill ship-it: Cut a release"
    back = skills.find("ship-it", guides=False)
    assert (back.body.startswith("1. Bump") and "Ünïcödé" in back.body
            and back.by == "you" and not back.managed)


def test_a_code_pasted_with_line_breaks_and_words_round_it_still_works():
    _make()
    code = skills.share_code("ship-it")
    wrapped = ("here you go:\n"
               + "\n".join(code[i:i + 30] for i in range(0, len(code), 30))
               + "\n")
    assert skills.add_from_code(wrapped, name="ship-it-too").startswith(
        "Added skill ship-it-too"
    )


def test_a_name_already_taken_is_kept_unless_replaced():
    _make()
    code = skills.share_code("ship-it")
    with pytest.raises(skills.SkillError, match="already have"):
        skills.add_from_code(code)
    assert skills.add_from_code(code, replace=True).startswith("Overwrote")


def test_a_taken_name_can_be_overwritten_or_kept_beside_the_new_one():
    _make(body="1. The new way.")
    code = skills.share_code("ship-it")
    skills.manage("rewrite", "ship-it", content="1. The old way.")

    status = skills.code_status(code)
    assert status == {"name": "ship-it", "description": "Cut a release",
                      "taken": True, "current": "Cut a release",
                      "free": "ship-it-2"}

    name, said = skills.add_code(code, clash="keep")
    assert name == "ship-it-2" and said.startswith(
        "Added skill ship-it-2 beside your ship-it")
    assert skills.find("ship-it", guides=False).body == "1. The old way."
    assert skills.find("ship-it-2", guides=False).body == "1. The new way."
    # Again: the next free name.
    assert skills.add_code(code, clash="keep")[0] == "ship-it-3"

    name, said = skills.add_code(code, clash="replace")
    assert name == "ship-it" and said.startswith("Overwrote skill ship-it")
    assert skills.find("ship-it", guides=False).body == "1. The new way."


def test_a_free_name_is_its_own_and_with_no_clash_it_just_adds():
    _make()
    code = skills.share_code("ship-it")
    skills.remove("ship-it")
    assert not skills.code_status(code)["taken"]
    assert skills.code_status(code)["free"] == "ship-it"
    # A choice made for a clash that is not there changes nothing.
    assert skills.add_code(code, clash="keep") == (
        "ship-it", "Added skill ship-it: Cut a release")


def test_a_long_name_kept_beside_stays_a_valid_name():
    long = "a" * 48
    _make(name=long)
    free = skills.free_name(long)
    assert free == "a" * 46 + "-2" and skills.NAME_RE.match(free)


def test_an_unknown_choice_is_refused():
    _make()
    with pytest.raises(skills.SkillError, match="unknown choice"):
        skills.add_code(skills.share_code("ship-it"), clash="merge")


def test_the_page_checks_then_overwrites_or_keeps_both():
    from flash import web

    _make(body="1. Theirs.")
    code = skills.share_code("ship-it")
    session = web.Session()

    checked = web.command(session, {"name": "skill-code-check", "arg": "",
                                    "code": code})
    assert checked["taken"] and checked["free"] == "ship-it-2"
    with pytest.raises(ValueError, match="already have"):
        web.command(session, {"name": "skill-add-code", "arg": "",
                              "code": code})
    kept = web.command(session, {"name": "skill-add-code", "arg": "",
                                 "code": code, "clash": "keep"})
    assert kept["name"] == "ship-it-2"
    over = web.command(session, {"name": "skill-add-code", "arg": "",
                                 "code": code, "clash": "replace"})
    assert over["name"] == "ship-it" and over["message"].startswith(
        "Overwrote")
    # The older way to ask still works.
    assert web.command(session, {"name": "skill-add-code", "arg": "",
                                 "code": code, "replace": True}
                       )["message"].startswith("Overwrote")


def test_the_terminal_asks_and_takes_flags(monkeypatch):
    from flash import ai

    _make(body="1. Theirs.")
    code = skills.share_code("ship-it")
    monkeypatch.setattr(ai.console, "input", lambda *a, **k: "c")
    ai._skills_command(f"add {code}")
    assert skills.find("ship-it-2", guides=False) is None
    monkeypatch.setattr(ai.console, "input", lambda *a, **k: "k")
    ai._skills_command(f"add {code}")
    assert skills.find("ship-it-2", guides=False) is not None
    ai._skills_command(f"add --overwrite {code}")
    ai._skills_command(f"add --keep-both {code}")
    assert skills.find("ship-it-3", guides=False) is not None


@pytest.mark.parametrize("bad, said", [("hello", "not a skill code"),
                                       (skills.CODE_PREFIX + "abc", "damaged"),
                                       (skills.CODE_PREFIX, "damaged")])
def test_what_is_not_a_whole_code_says_so(bad, said):
    with pytest.raises(skills.SkillError, match=said):
        skills.add_from_code(bad)


def test_the_tool_shares_and_adds():
    _make()
    run = tools.FUNCTIONS["skill_manage"]
    said = run(action="share", name="ship-it")
    code = said.split("\n")[-1]
    assert code.startswith(skills.CODE_PREFIX)
    assert run(action="add", name="from-a-friend",
               content=code).startswith("Added skill from-a-friend")
    assert run(action="add", content="nonsense").startswith("Error")
    assert run(action="add", content=code).startswith("Error")
    assert run(action="add", content=code,
               if_taken="keep_both").startswith("Added skill ship-it-2")
    assert run(action="add", content=code,
               if_taken="overwrite").startswith("Overwrote skill ship-it")
    # The background review never overwrites the user's skill.
    assert run(action="add", content=code, if_taken="overwrite",
               managed_only=True).startswith("Error")
