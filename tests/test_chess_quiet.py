"""A move made on a chess board in the chat: shown on the board, not as
a message, and a quiet turn nothing announces."""

import json
import time

import ollama
import pytest

from flash import ai, chess, extensions, plan, progress, theme, tools, web

from tests.test_progress import RECORDER, FakeClient, install, part


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    FakeClient.scripts = []
    monkeypatch.setattr(ollama, "Client", FakeClient)
    monkeypatch.setattr(ai.Config, "model", "flash-test")
    monkeypatch.setattr(ai, "_session_system_prompt", lambda heard=False: "")
    monkeypatch.setattr(ai, "_history_budget", lambda: 100_000)
    monkeypatch.setattr(web.checkpoint, "start_turn", lambda label: None)
    plan.clear()
    extensions.reload()
    yield
    progress.end(False)
    extensions.reload()


def a_game(session):
    chat = session.new_chat()
    with theme.capture_tool_output(web._sink(session, chat)):
        tools.play_chess(side="white")
    game = next(e for e in chat.log if e.get("mode") == "play")
    return chat, game


def finished(chat, timeout=10):
    deadline = time.monotonic() + timeout
    while (chat.busy or chat.queued) and time.monotonic() < deadline:
        time.sleep(0.02)


class TestTheMove:
    def test_a_move_says_which_game_it_is_in(self):
        FakeClient.scripts = [[part(""), part(done=True)] for _ in range(4)]
        session = web.Session()
        chat, game = a_game(session)
        session.send(chat, "In our chess game, I played e4.",
                     chess=web._chess_game_of(chat, game["id"]))
        finished(chat)
        said = [e for e in chat.log if e.get("type") == "user"]
        assert said[-1]["chess"] == game["id"]  # nosec B101

    def test_an_id_of_no_game_here_hides_nothing(self):
        session = web.Session()
        chat, _ = a_game(session)
        assert web._chess_game_of(chat, "elsewhere") == ""  # nosec B101
        assert web._chess_game_of(chat, None) == ""  # nosec B101
        assert web._chess_game_of(chat, ["x"]) == ""  # nosec B101

    def test_a_board_move_is_a_quiet_turn(self, tmp_path, monkeypatch):
        out = tmp_path / "events.jsonl"
        monkeypatch.setenv("FLASH_TEST_EVENTS", str(out))
        install(tmp_path, {"run": ["python", "./record.py"]},
                {"record.py": RECORDER})
        # The move's reply, then the work's (and whatever else asks the
        # model, such as naming the chat).
        FakeClient.scripts = [[part("ok"), part(done=True)]] + [
            [part("Done."), part(done=True)] for _ in range(4)]
        session = web.Session()
        chat, game = a_game(session)
        notes = []
        session.hub.listeners.append(notes.append)
        session.send(chat, "I played e4.", chess=game["id"])
        finished(chat)
        session.send(chat, "fix the tests")
        finished(chat)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            lines = out.read_text(encoding="utf-8").splitlines() \
                if out.exists() else []
            if len(lines) >= 4:
                break
            time.sleep(0.05)
        seen = [json.loads(line) for line in lines]
        ends = [e for e in seen if e["event"] == "turn-end"]
        quiet = [e.get("quiet", False) for e in ends]
        assert quiet == [True, False]  # nosec B101
        assert all(e.get("quiet") for e in seen  # nosec B101
                   if e["request"] == "I played e4.")
        # Only the real work's reply goes to the phone and the watch.
        replies = [n for n in notes if n["kind"] == "reply"]
        assert [n["text"] for n in replies] == ["Done."]  # nosec B101


class TestFlashsMove:
    def test_a_move_written_with_its_number_is_read(self):
        pos = chess.Position.from_fen(
            "8/Q6k/4Q2p/7P/8/8/4B1K1/RN4N1 b - - 4 38")
        for written in ("Kh8", "38...Kh8", "...Kh8", "38. ... Kh8",
                        "40...Kh8", "30. Kh8"):
            assert pos.san(pos.find(written)) == "Kh8"  # nosec B101

    def test_a_move_numbered_with_a_nought_is_not_castling(self):
        pos = chess.Position.from_fen(
            "r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 10")
        assert pos.san(pos.find("10. 0-0")) == "O-O"  # nosec B101
        assert pos.san(pos.find("0-0-0")) == "O-O-O"  # nosec B101

    def test_the_tool_says_not_to_restate_the_move(self):
        session = web.Session()
        chat, game = a_game(session)
        with theme.capture_tool_output(web._sink(session, chat)):
            web.command(session, {"name": "chess-play", "arg": game["id"],
                                  "chat": chat.id, "move": "e2e4"})
            played = tools.play_chess(game=game["id"], move="e5")
        assert played.startswith("You played e5.")  # nosec B101
        assert "without restating the move" in played  # nosec B101


def test_quiet_turns_are_not_emailed(monkeypatch):
    sent = []
    monkeypatch.setattr(progress, "_subscribers", lambda event: [])
    from flash import progress_mail

    monkeypatch.setattr(progress_mail, "wants", lambda event: True)
    monkeypatch.setattr(progress_mail, "handle", sent.append)
    progress.begin("web", request="a move", quiet=True)
    progress.end(True, summary="ok")
    progress.begin("web", request="work")
    progress.end(True, summary="ok")
    deadline = time.monotonic() + 5
    while len(sent) < 2 and time.monotonic() < deadline:
        time.sleep(0.02)
    assert {p["request"] for p in sent} == {"work"}  # nosec B101
