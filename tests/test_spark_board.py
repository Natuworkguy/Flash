# pylint: disable=C0114,C0116

import json

import pytest

from flash import paths, sparks, teamchat, tools, web, whiteboard
from tests.test_teamchat import (  # noqa: F401  pylint: disable=W0611
    model,
    team,
)


@pytest.fixture
def boards(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "FLASH_DIR", tmp_path)
    monkeypatch.setattr(whiteboard, "_boards", {})
    monkeypatch.setattr(whiteboard, "_moved", set())
    return tmp_path / "whiteboards"


def _as_spark(spark_id, room="", on_call=False, **args):
    token = teamchat._answering.set((room, on_call))
    try:
        with tools.running_as(sparks.commands_of(spark_id)):
            return tools.whiteboard_tool(**args)
    finally:
        teamchat._answering.reset(token)


def test_a_sparks_board_is_no_teams(boards):
    assert whiteboard.spark_board("nova") == "dm-nova"  # nosec B101
    assert whiteboard.board_kind("dm-nova") == "spark"  # nosec B101
    assert whiteboard.board_kind("team-desk") == "team"  # nosec B101
    assert whiteboard.board_kind("abc123") == "chat"  # nosec B101
    assert whiteboard.board_kind("") == "shared"  # nosec B101


def test_an_old_team_dm_board_moves_to_the_sparks_own(boards):
    boards.mkdir(parents=True)
    (boards / "team-dm-nova.json").write_text(json.dumps(
        {"rev": 3, "open": False, "paper": False, "title": "Plan",
         "camera": {"x": 0, "y": 0, "zoom": 1}, "items": []}))

    listed = whiteboard.boards()

    assert [(b["chat"], b["kind"]) for b in listed] == [  # nosec B101
        ("dm-nova", "spark")]
    assert (boards / "dm-nova.json").is_file()  # nosec B101
    assert not (boards / "team-dm-nova.json").exists()  # nosec B101


def test_a_spark_in_its_own_chat_has_a_board_only_on_a_call(team, boards):  # noqa: F811
    lead = sparks.find("lead")
    room = teamchat.dm_id(lead.id)

    said = _as_spark(lead.id, room, False, action="write", text="Hello")
    assert said.startswith("Error: your own whiteboard")  # nosec B101
    assert not whiteboard.exists("dm-" + lead.id)  # nosec B101

    said = _as_spark(lead.id, room, True, action="write", text="Hello")
    assert not said.startswith("Error"), said  # nosec B101
    # Its own board, not its team's, though it is on one.
    assert whiteboard.exists(whiteboard.spark_board(lead.id))  # nosec B101
    assert not whiteboard.exists(whiteboard.team_board(lead.team))  # nosec B101


def test_a_spark_in_its_teams_chat_or_a_shift_uses_the_team_board(
    team, boards  # noqa: F811
):
    lead = sparks.find("lead")
    said = _as_spark(lead.id, team.id, False, action="write", text="Team")
    assert not said.startswith("Error"), said  # nosec B101
    said = _as_spark(lead.id, "", False, action="write", text="Shift")
    assert not said.startswith("Error"), said  # nosec B101
    with whiteboard.using(whiteboard.team_board(team.id)):
        assert len(whiteboard.state()["items"]) >= 2  # nosec B101
    assert not whiteboard.exists(whiteboard.spark_board(lead.id))  # nosec B101


def test_a_spark_on_no_team_has_its_board_while_a_call_is_open(model, boards):  # noqa: F811
    sparks.create("Solo", "Solo's job.")
    solo = sparks.find("solo")
    assert _as_spark(solo.id, action="write", text="Hi").startswith(  # nosec B101
        "Error: your own whiteboard")
    room = teamchat.dm_id(solo.id)
    call = teamchat.start_call(room)["call"]
    # A shift during the call: the call is open, so its board is there.
    assert not _as_spark(solo.id, action="write", text="Hi").startswith(  # nosec B101
        "Error")
    teamchat.end_call(room, call)
    assert _as_spark(solo.id, action="write", text="Hi").startswith(  # nosec B101
        "Error: your own whiteboard")


def test_the_page_opens_a_sparks_board_only_during_a_call(team, boards):  # noqa: F811
    lead = sparks.find("lead")
    room = teamchat.dm_id(lead.id)
    session = web.Session()
    with pytest.raises(ValueError, match="during a call"):
        web.command(session, {"name": "whiteboard", "arg": "open",
                              "chat": room})
    call = teamchat.start_call(room)["call"]
    opened = web.command(session, {"name": "whiteboard", "arg": "open",
                                   "chat": room})
    assert opened["open"] and opened["kind"] == "spark"  # nosec B101
    # A team's board opens any time.
    team_board = web.command(session, {"name": "whiteboard", "arg": "open",
                                       "chat": "team-" + team.id})
    assert team_board["kind"] == "team"  # nosec B101

    heard = []
    whiteboard.on_change(heard.append)
    teamchat.end_call(room, call)
    with whiteboard.using(room):
        assert not whiteboard.state()["open"]  # nosec B101
    assert any(n["chat"] == room and not n["open"] for n in heard)  # nosec B101
