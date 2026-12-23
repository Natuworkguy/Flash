"""What is said out loud while Flash works, and while it draws."""

import threading
import time

import ollama
import pytest

from flash import ai, livetalk, web, whiteboard
from tests.test_web import FakeClient, call, events_of, part


@pytest.fixture(autouse=True)
def offline(monkeypatch, tmp_path):
    FakeClient.scripts, FakeClient.requests = [], []
    monkeypatch.setattr(ollama, "Client", FakeClient)
    monkeypatch.setattr(ai.Config, "model", "flash-test")
    monkeypatch.setattr(ai, "_session_system_prompt", lambda heard=False: "")
    monkeypatch.setattr(ai, "_history_budget", lambda: 100_000)
    monkeypatch.setattr(web.checkpoint, "start_turn", lambda label: None)


def stretches(text, board=True, quiet=1.0):
    cut, out = livetalk.Stretches(board), []
    words = text.split()
    for n in range(1, len(words) + 1):
        out.append(cut.feed(" ".join(words[:n])))
    out.append(cut.feed(text, quiet))
    return [s for s in out if s]


class TestStretches:
    def test_the_rocket(self):
        assert stretches("draw a box which is the head of a rocket") == [
            "draw a box", "which is the head of a rocket"]

    def test_a_pair_is_not_cut_in_two(self):
        assert stretches("connect the box and the circle with an arrow")[0] \
            == "connect the box and the circle"

    def test_talk_that_is_not_drawing_is_left_alone(self):
        assert stretches("what's the weather like and do I need a coat") == []
        assert stretches("add milk to the list and call mom", board=False) \
            == []

    def test_drawing_needs_no_board_up(self):
        assert stretches("draw a box which is a house", board=False)[0] == \
            "draw a box"

    def test_an_unfinished_end_waits(self):
        cut = livetalk.Stretches(True)
        assert cut.feed("draw a", 0.5) == ""
        assert cut.feed("draw a box", 0.5) == "draw a box"


@pytest.mark.parametrize("text, kind", [
    ("stop", "stop"), ("okay, stop that please", "stop"),
    ("never mind", "stop"), ("stop using red", "steer"),
    ("how's it going?", "ask"), ("make it blue instead", "steer"),
    ("which is the head of a rocket", "steer"), ("", ""),
    ("okay, great", ""), ("okay now add a title", "steer"),
])
def test_what_words_said_over_the_work_are(text, kind):
    assert livetalk.sort(text) == kind


def test_a_side_answer_may_pass():
    assert livetalk.passed("PASS") and livetalk.passed("Pass.")
    assert livetalk.passed("")
    assert not livetalk.passed("Two of the three files are done.")


def finish(chat, timeout=15):
    deadline = time.monotonic() + timeout
    while chat.busy or chat.queued:
        assert time.monotonic() < deadline, "the turn never finished"
        time.sleep(0.02)


def sent(n):
    """What the model was asked with, the Nth time: its last user words."""

    return [m["content"] for m in FakeClient.requests[n]["messages"]
            if m["role"] == "user"][-1]


def drawn(shape):
    return [part(calls=[call("whiteboard", action="draw", shape=shape,
                             x=10, y=10, w=80, h=60)]), part(done=True)]


def wait_for(what, timeout=10):
    deadline = time.monotonic() + timeout
    while not what():
        assert time.monotonic() < deadline
        time.sleep(0.02)


class TestDrawingWhileTheyTalk:
    def test_it_draws_before_the_sentence_is_over(self):
        FakeClient.scripts = [
            drawn("box"), [part("\u2026"), part(done=True)],
            drawn("circle"), [part("\u2026"), part(done=True)],
            [part("There's your rocket."), part(done=True)],
        ]
        session = web.Session()
        seen = events_of(session)
        chat = session.new_chat()

        def say(text, **more):
            return session.hear_line(chat.id, "s1", text, board=True, **more)

        assert say("draw a") == {}
        assert say("draw a box which is") == {"live": {"chat": chat.id}}
        # Only the start of it is said, and the box is on the board.
        wait_for(lambda: len(FakeClient.requests) == 2)
        with whiteboard.using(chat.id):
            assert len(whiteboard.state()["items"]) == 1
        assert sent(0).startswith("draw a box") and "live" in sent(0)
        time.sleep(0.2)
        assert chat.busy, "the turn waits for the rest"

        say("draw a box which is the head of a rocket", quiet=0.5)
        wait_for(lambda: len(FakeClient.requests) == 4)
        assert sent(2).startswith("which is the head of a rocket")
        with whiteboard.using(chat.id):
            assert len(whiteboard.state()["items"]) == 2

        got = say("Draw a box, which is the head of a rocket.", final=True)
        assert got == {"live": {"chat": chat.id}}
        finish(chat)
        assert "finished that sentence" in sent(4)

        # One message in the chat, as it was heard in the end, and one
        # reply; what waits is never listed.
        said = [e for e in chat.log if e["type"] == "user"]
        assert [e["text"] for e in said] == [
            "Draw a box, which is the head of a rocket."]
        assert [e["text"] for e in chat.log
                if e["type"] == "assistant" and e["text"]] == [
                    "There's your rocket."]
        events = seen()
        assert not any(p for e in events if e["type"] == "pending"
                       for p in e["pending"])
        assert any(e["type"] == "user-words" for e in events)

    def test_it_ends_when_no_more_is_heard(self, monkeypatch):
        monkeypatch.setattr(livetalk, "WAIT", 0.3)
        FakeClient.scripts = [
            drawn("box"), [part("\u2026"), part(done=True)]]
        session = web.Session()
        chat = session.new_chat()
        session.hear_line(chat.id, "s1", "draw a box", quiet=0.5, board=True)
        time.sleep(0.05)
        finish(chat)
        assert not [e for e in chat.log
                    if e["type"] == "assistant" and e["text"]]

    def test_a_sentence_flash_never_began_on_is_an_ordinary_one(self):
        session = web.Session()
        chat = session.new_chat()
        session.hear_line(chat.id, "s1", "how are you", quiet=1, board=True)
        assert session.hear_line("", "s1", "how are you", final=True) == {}
        assert not chat.busy and not chat.log

    def test_a_guests_voice_waits_until_it_is_heard_whole(self, monkeypatch):
        session = web.Session()
        chat = session.new_chat()
        monkeypatch.setattr(session, "_not_theirs", lambda pcm: True)
        assert session.hear_line(chat.id, "s1", "draw a box", quiet=1,
                                 board=True, pcm=b"\0\0") == {}
        assert not chat.busy


class TestTalkingWhileItWorks:
    def going(self):
        """A session with a turn that runs until it is let go."""

        gate = threading.Event()

        def slow():
            gate.wait(10)
            yield part(calls=[call("title_chat", title="Work")])
            yield part(done=True)

        session = web.Session()
        chat = session.new_chat()
        FakeClient.scripts = [slow]
        session.send(chat, "build the slides", heard=True)
        wait_for(lambda: FakeClient.requests)
        return session, chat, gate

    def test_a_change_goes_into_the_work(self):
        session, chat, gate = self.going()
        FakeClient.scripts.append([part("Blue it is."), part(done=True)])
        assert session.also(chat, "make them blue instead") == {"did": "steer"}
        gate.set()
        finish(chat)
        assert livetalk.STEER_NOTE in sent(1)
        assert "make them blue instead" in sent(1)

    def test_a_question_is_answered_at_once(self):
        session, chat, gate = self.going()
        FakeClient.scripts = [[part("Just started on them.")],
                              [part("Done."), part(done=True)]]
        got = session.also(chat, "how's it going?")
        assert got == {"did": "answer", "say": "Just started on them."}
        assert chat.busy, "the work goes on"
        gate.set()
        finish(chat)

    def test_a_question_for_the_work_joins_it(self):
        session, chat, gate = self.going()
        FakeClient.scripts = [[part("PASS")], [part("Rain."), part(done=True)]]
        assert session.also(chat, "what's the weather tomorrow?") == {
            "did": "steer"}
        gate.set()
        finish(chat)
        assert "weather" in sent(2)

    def test_stop_stops_it(self):
        session, chat, gate = self.going()
        assert session.also(chat, "stop that") == {"did": "stopped"}
        gate.set()
        finish(chat)

    def test_with_nothing_running_it_is_a_turn(self):
        session = web.Session()
        assert session.also(session.new_chat(), "make it blue") == {
            "did": "idle"}

    def test_a_guest_never_joins_the_owners_work(self, monkeypatch):
        import sys
        from types import SimpleNamespace

        session, chat, gate = self.going()
        monkeypatch.setitem(sys.modules, "flash.voiceprint", SimpleNamespace(
            limited=lambda s: True, turn_note=lambda s: "",
            refusal=lambda s: "no", guards=lambda: True))
        monkeypatch.setattr("flash.voiceprint", sys.modules[
            "flash.voiceprint"], raising=False)
        FakeClient.scripts = [[part("Done."), part(done=True)],
                              [part("Hi."), part(done=True)]]
        got = session.also(chat, "delete the slides",
                           speaker={"who": "guest", "trusted": False})
        assert got == {"did": "queued"}
        gate.set()
        finish(chat)
        assert livetalk.STEER_NOTE not in str(FakeClient.requests)
