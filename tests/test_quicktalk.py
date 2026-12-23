"""What makes a spoken answer start sooner: hearing a turn whole at the
first pause in it, how long that pause has to be, going on after a breath,
and asking the model for less before its first word."""

import json
import threading
import time

import ollama
import pytest

from flash import ai, humanvoice, livetalk, quicktalk, voice, web
from tests.test_livetalk import finish
from tests.test_parakeet import _pcm, mac, parakeet  # noqa: F401  (fixtures)
from tests.test_web import (  # noqa: F401  (a fixture)
    FakeClient,
    call,
    events_of,
    part,
    request,
    server,
)


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    FakeClient.scripts, FakeClient.requests = [], []
    monkeypatch.setattr(ollama, "Client", FakeClient)
    monkeypatch.setattr(ai.Config, "model", "flash-test")
    monkeypatch.setattr(ai, "_session_system_prompt", lambda heard=False: "")
    monkeypatch.setattr(ai, "_history_budget", lambda: 100_000)
    monkeypatch.setattr(web.checkpoint, "start_turn", lambda label: None)
    monkeypatch.delenv(quicktalk.SETTING, raising=False)
    web._quick_levels.clear()
    web._quick_asking.clear()


# How long a pause ends a turn -----------------------------------------------


@pytest.mark.parametrize("text", [
    "What's the weather like tonight?", "Turn off the lights.",
    "What's it like?", "Is it 5?", "Thanks.", "So what do you think?",
])
def test_a_finished_sentence_is_answered_soon(text):
    assert humanvoice.end_pause(text, settled=True) * 1.2 <= 0.56


@pytest.mark.parametrize("text", [
    "So, umm", "I want to", "Can you open my?", "and then the",
    "If it rains tomorrow.", "My number is five five five.",
    "Remind me at 5.", "I need a file called.",
])
def test_one_with_more_to_come_is_not_cut_off(text):
    assert humanvoice.end_pause(text, settled=True) * 1.2 >= 1.2


def test_words_that_may_lag_behind_wait_as_they_did():
    assert humanvoice.end_pause("turn off the lights") == 0.85
    assert humanvoice.end_pause("what is the time now") == 0.7


# Heard whole at the pause ---------------------------------------------------


def test_a_pause_has_the_last_stretch_heard_once(
        parakeet):  # noqa: F811
    voice.hear_live("t", _pcm(3000, 0.7) + _pcm(0, 0.2))
    before = len(parakeet.heard)

    size, text = voice.settle("t")

    assert text == "heard 0.9"
    assert len(parakeet.heard) == before + 1
    # Asked again, or the pause running on, it is not heard again.
    assert voice.settle("t")[1] == text
    voice.hear_live("t", _pcm(0, 0.5))
    assert len(parakeet.heard) == before + 1
    pcm, kept = voice.take_settled("t", size)
    assert kept == text and len(pcm) == size
    assert voice.take_settled("t", size) is None
    voice.hear_live("t", b"", end=True)


def test_one_heard_by_an_extension_is_not_heard_twice(monkeypatch):
    monkeypatch.setattr(voice, "is_extension", lambda name: True)

    assert voice.settle("t") is None


def test_the_page_has_the_words_without_sending_the_turn_again(
        server, monkeypatch):  # noqa: F811
    heard = []
    monkeypatch.setattr(voice, "hear_live",
                        lambda stream, pcm, end=False: ("turn it", ""))
    monkeypatch.setattr(voice, "settle",
                        lambda stream: (4, "Turn it off."))
    monkeypatch.setattr(voice, "take_settled",
                        lambda stream, size: (b"abcd", "Turn it off.")
                        if size == 4 else None)
    monkeypatch.setattr(voice, "transcribe",
                        lambda pcm: (heard.append(pcm) or "no", ""))
    monkeypatch.delenv(voice.STREAMING_SETTING, raising=False)

    live = json.loads(request(server, "POST", "/api/voice/live", {
        "id": "a", "data": "", "settle": True})[1])
    final = json.loads(request(server, "POST", "/api/voice/hear", {
        "id": "a", "settled": live["settled"]})[1])
    late = json.loads(request(server, "POST", "/api/voice/hear", {
        "id": "a", "settled": 9})[1])

    assert live["whole"] == "Turn it off." and live["wait"] < 0.5
    assert final["text"] == "Turn it off." and final["final"]
    assert late == {"again": True}
    assert heard == []


# Going on after a breath ----------------------------------------------------


def test_two_halves_are_one_sentence():
    assert livetalk.join("Turn on the lights.", "In the kitchen.") == \
        "Turn on the lights in the kitchen."
    assert livetalk.join("Open the map.", "Boston is nice.") == \
        "Open the map. Boston is nice."


def test_the_turn_begins_again_with_all_of_it():
    held = threading.Event()

    def slow():
        held.wait(5)
        yield part(content="The hall?", done=True)

    FakeClient.scripts = [slow(), [part(content="Kitchen.", done=True)]]
    session = web.Session()
    chat = session.new_chat()
    session.send(chat, "Turn on the lights.", heard=True)
    while not FakeClient.requests:
        time.sleep(0.01)

    whole = session.go_on(chat, "in the kitchen")
    held.set()
    finish(chat)

    assert whole == "Turn on the lights in the kitchen"
    assert [e["text"] for e in chat.log if e["type"] == "user"] == [whole]
    assert [e["text"] for e in chat.log if e["type"] == "assistant"] == [
        "Kitchen."]
    asked = FakeClient.requests[-1]["messages"]
    assert [m["content"] for m in asked if m["role"] == "user"] == [whole]


def test_a_reply_nobody_heard_yet_is_taken_back_too():
    FakeClient.scripts = [[part(content="Which?", done=True)],
                          [part(content="Done.", done=True)]]
    session = web.Session()
    chat = session.new_chat()
    session.send(chat, "Turn on the lights.", heard=True)
    finish(chat)

    assert session.go_on(chat, "in the hall")
    finish(chat)

    assert [e["text"] for e in chat.log if e["type"] == "assistant"] == [
        "Done."]


def test_not_once_a_tool_has_run_or_to_stop():
    FakeClient.scripts = [
        [part(calls=[call("title_chat", title="Lights")], done=True)],
        [part(content="Done.", done=True)]]
    session = web.Session()
    chat = session.new_chat()
    session.send(chat, "Turn on the lights.", heard=True)
    finish(chat)

    assert session.go_on(chat, "in the kitchen") == ""
    chat.tools_begun = 0
    assert session.go_on(chat, "stop") == ""
    assert session.go_on(chat, "okay") == ""


# Asked for less first -------------------------------------------------------


def shown(monkeypatch, *capabilities):
    monkeypatch.setattr(web, "_show_model", lambda host, model: {
        "capabilities": list(capabilities)})


def one_turn(heard=True, text="hello there", **more):
    FakeClient.scripts = [[part(content="Hi.", done=True)]]
    session = web.Session()
    chat = session.new_chat()
    session.send(chat, text, heard=heard, **more)
    finish(chat)
    return session, chat, FakeClient.requests[-1]


def test_a_spoken_turn_is_answered_without_thinking_first(monkeypatch):
    shown(monkeypatch, "completion", "thinking")

    assert one_turn()[2]["think"] is False
    assert "think" not in one_turn(heard=False)[2]
    assert one_turn(deep=True)[2]["think"] is True
    monkeypatch.setenv(quicktalk.SETTING, "0")
    assert "think" not in one_turn()[2]


def test_a_model_that_cannot_think_is_asked_nothing(monkeypatch):
    shown(monkeypatch, "completion")

    assert "think" not in one_turn()[2]
    assert quicktalk.quick_think("high") == "low"


def names(asked):
    return [t["function"]["name"] for t in asked["tools"]]


def test_the_long_tools_wait_by_name(monkeypatch):
    shown(monkeypatch, "completion")

    spoken = one_turn()[2]
    typed = one_turn(heard=False)[2]

    assert quicktalk.MORE in names(spoken)
    assert "whiteboard" not in names(spoken)
    assert "whiteboard" in names(typed)
    assert quicktalk.MORE not in names(typed)
    assert len(json.dumps(spoken["tools"])) < \
        len(json.dumps(typed["tools"])) * 0.6
    more = spoken["tools"][names(spoken).index(quicktalk.MORE)]
    assert "whiteboard" in more["function"]["description"]


def test_what_was_said_brings_the_tool_it_is_about(monkeypatch):
    shown(monkeypatch, "completion")

    assert "whiteboard" in names(one_turn(text="draw me a rocket")[2])
    assert "play_chess" in names(one_turn(text="play chess with me")[2])


def test_a_tool_asked_for_is_there_from_the_next_step_on(monkeypatch):
    shown(monkeypatch, "completion")
    FakeClient.scripts = [
        [part(calls=[call(quicktalk.MORE, names=["widget"])], done=True)],
        [part(content="Here.", done=True)],
        [part(content="Again.", done=True)]]
    session = web.Session()
    chat = session.new_chat()
    for text in ("something for my phone", "and another"):
        session.send(chat, text, heard=True)
        finish(chat)

    first, second, third = FakeClient.requests[-3:]
    assert "widget" not in names(first)
    assert names(second) == [*names(first), "widget"]
    assert names(third) == names(second)


def test_a_flood_of_an_apps_tools_waits_by_name():
    tools = [{"type": "function", "function": {
        "name": f"app__do_{i}", "description": "Does a thing. " * 20,
        "parameters": {}}} for i in range(200)]
    kit = quicktalk.Kit()

    offered = kit.offer(tools, own=set())

    assert 0 < len(offered) < 120
    assert "app__do_199" in kit.waiting
    assert "app__do_199" in kit.more({"names": "app__do_199"})
    assert offered == kit.offer(tools, own=set())[:-1]


# Ready before anybody speaks, and the times -------------------------------


def test_only_a_model_here_is_warmed_and_once():
    asked = []
    quicktalk._warmed.clear()

    def ask():
        asked.append(1)

    assert not quicktalk.warm("m", ask, lambda: False)
    assert quicktalk.warm("m", ask, lambda: True)
    assert not quicktalk.warm("m", ask, lambda: True)
    assert asked == [1]


def test_a_warmed_model_reads_what_its_first_turn_starts_with(monkeypatch):
    shown(monkeypatch, "completion", "thinking")
    monkeypatch.setattr(web, "_model_here", lambda model: True)
    monkeypatch.setattr(voice, "warm", lambda: None)
    quicktalk._warmed.clear()
    FakeClient.scripts = [[part(content="", done=True)]]
    session = web.Session()

    session.warm_voice()
    deadline = time.monotonic() + 5
    while not FakeClient.requests and time.monotonic() < deadline:
        time.sleep(0.01)
    warmed = FakeClient.requests[-1]
    turn = one_turn()[2]

    assert warmed["options"]["num_predict"] == 1
    assert warmed["messages"][0] == turn["messages"][0]
    assert warmed["tools"] == turn["tools"]
    assert warmed["think"] == turn["think"]


def test_a_turn_is_timed_part_by_part(server, monkeypatch):  # noqa: F811
    shown(monkeypatch, "completion")
    session = server.session
    FakeClient.scripts = [[part(content="Hi.", done=True)]]
    chat = session.new_chat()
    session.send(chat, "a secret word", heard=True)
    finish(chat)

    row = json.loads(request(server, "POST", "/api/voice/timed", {
        "chat": chat.id, "where": "computer", "quiet": 480, "hear": 20,
        "send": 5, "line": 900, "speech": 200, "total": 1605})[1])
    told = web.command(session, {"name": "voice-times"})

    assert row["model_name"] == "flash-test" and row["quiet"] == 480
    assert row["prepare"] >= 0 and row["model"] >= 0
    assert abs(row["prepare"] + row["model"] + row["sentence"] - 900) <= 1
    assert told["rows"][0]["total"] == 1605
    assert "1.60 s" in told["text"] or "1.61 s" in told["text"]
    assert "secret" not in told["text"]


def test_quick_answers_can_be_turned_off(monkeypatch):
    saved = {}
    monkeypatch.setattr(ai, "set_config_var",
                        lambda name, value: saved.update({name: value}))

    web.command(web.Session(), {"name": "voice-quick", "arg": "off"})

    assert saved == {quicktalk.SETTING: "0"}
    with pytest.raises(ValueError):
        web.command(web.Session(), {"name": "voice-quick", "arg": "x"})


def test_a_local_models_title_waits_for_the_conversation(monkeypatch):
    chat = web.Chat(id="a", heard=True)
    began = time.monotonic()

    web.Session._until_quiet(chat, still=0.5)

    assert 0.4 < time.monotonic() - began < 5


def test_a_server_that_is_not_there_holds_no_turn_up(monkeypatch):
    asked = []

    def slow(_host, model):
        asked.append(model)
        time.sleep(1)
        return {"capabilities": ["thinking"]}

    monkeypatch.setattr(web, "_show_model", slow)
    began = time.monotonic()
    assert web._quick_think("far") is None
    assert web._quick_think("far") is None
    assert time.monotonic() - began < 0.8
    web._quick_asking[(ai.Config.host, "far")].join()
    assert web._quick_think("far") is False
    assert asked == ["far"]
