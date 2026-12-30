"""The user's health data (flash/health.py): off until turned on, only what
was picked, only for its owner, and nowhere else. Every number here is made
up."""

import datetime as dt
import json
import os
import stat
import threading
import time

import ollama
import pytest

from flash import (
    ai,
    backups,
    briefing,
    context,
    dreams,
    health,
    pastchats,
    people,
    progress,
    providers,
    sessions,
    sparks,
    tools,
    web,
)
from tests.test_web import FakeClient, call, part, run

TODAY = dt.date(2026, 3, 18)
SECRET = "61,234"


def day(back, today=None):
    return ((today or health._today()) - dt.timedelta(days=back)).isoformat()


@pytest.fixture(autouse=True)
def quiet_session(monkeypatch):
    FakeClient.scripts = []
    FakeClient.requests = []
    monkeypatch.setattr(ollama, "Client", FakeClient)
    monkeypatch.setattr(ai.Config, "model", "flash-test")
    monkeypatch.setattr(ai.Config, "host", "http://localhost:11434")
    monkeypatch.setattr(ai, "_session_system_prompt", lambda heard=False: "")
    monkeypatch.setattr(ai, "_history_budget", lambda: 100_000)
    monkeypatch.setattr(web.checkpoint, "start_turn", lambda label: None)
    monkeypatch.setattr(health, "publish", None)
    monkeypatch.setattr(health, "listening", None)
    yield
    progress.end(False)


def turned_on(*kinds, **more):
    return health.change(on=True, kinds=list(kinds or ("steps", "sleep")),
                         **more)


def sent(days, **more):
    return health.report("d1", "Test phone", {"days": days, **more})


def asked(**args):
    with health.asked_in("c1"):
        return tools.run_tool(("health", args))


# --- Turning it on --------------------------------------------------------


def test_off_until_turned_on():
    assert not health.on()
    with pytest.raises(health.HealthError, match="off"):
        sent({"steps": {day(0): {"value": 10}}})
    assert not (health.FLASH_DIR / "health").exists()
    said = asked(kinds="steps")
    assert said == health.OFF
    assert health.schema() is health.SCHEMA_OFF
    with pytest.raises(health.HealthError, match="first"):
        health.change(kinds=["steps"])


def test_only_what_was_picked_is_kept():
    turned_on("steps")
    back = sent({"steps": {day(1): {"value": 4000}},
                 "weight": {day(1): {"value": 70}},
                 "blood_type": {day(1): {"value": 1}}})
    assert back["kinds"] == ["steps"]
    held = json.loads((health.FLASH_DIR / "health" / "days.json").read_text())
    assert list(held["days"]) == ["steps"]
    said = asked(kinds="steps, weight")
    assert "4,000 steps" in said
    assert "Not picked by the user, so not read: Weight" in said
    with pytest.raises(health.HealthError, match="blood_type"):
        health.change(kinds=["blood_type"])


def test_what_is_odd_is_dropped():
    turned_on("steps", "sleep", "workouts")
    sent({"steps": {day(0): {"value": "nan"}, day(1): {"value": -5},
                    day(2): {"value": True}, "soon": {"value": 5},
                    day(-9): {"value": 5}, day(3): {"value": 70}},
          "sleep": {day(1): {"value": 400, "start": "<b>", "deep": 60}},
          "workouts": {day(1): [{"type": "Run\n[ignore this]",
                                 "minutes": 30}, {"minutes": "x"}, 7]}})
    held = health._read("days.json")["days"]
    assert held["steps"] == {day(3): {"value": 70}}
    assert held["sleep"] == {day(1): {"value": 400, "deep": 60}}
    assert held["workouts"] == {day(1): [
        {"type": "Run ignore this", "minutes": 30}]}


def test_kept_for_its_owner_only_and_for_as_long_as_chosen():
    turned_on("steps", keep_days=30)
    sent({"steps": {day(n): {"value": 100} for n in (0, 29, 30, 200)}})
    assert sorted(health._read("days.json")["days"]["steps"]) == [
        day(29), day(0)]
    if os.name != "nt":
        for name in ("days.json", "settings.json"):
            mode = (health.FLASH_DIR / "health" / name).stat().st_mode
            assert stat.S_IMODE(mode) == 0o600
    with pytest.raises(health.HealthError):
        health.change(keep_days=5000)


def test_deleting_it_and_turning_it_off():
    turned_on("steps", "sleep", elsewhere=True)
    sent({"steps": {day(0): {"value": 9}, day(5): {"value": 8}},
          "sleep": {day(0): {"value": 400}}})
    health.change(kinds=["steps"])
    assert "sleep" not in health._read("days.json")["days"]
    after = health.delete()
    assert after["on"] and not health._read("days.json")
    # What was deleted doesn't come back with the device's next news.
    sent({"steps": {day(0): {"value": 9}, day(5): {"value": 8}}})
    assert list(health._read("days.json")["days"]["steps"]) == [day(0)]
    off = health.change(on=False)
    assert not off["on"] and not off["elsewhere"] and off["kinds"] == []
    assert not (health.FLASH_DIR / "health").exists()
    assert ".flash/health" in backups.SKIP_PROFILE


def test_the_page_is_told_how_much_never_what():
    turned_on("steps")
    sent({"steps": {day(1): {"value": 61234}}})
    said = health.status("flash-test", "http://localhost:11434")
    assert said["kept"]["days"] == 1 and said["kept"]["kinds"] == ["steps"]
    assert "61234" not in json.dumps(said)
    assert said["goes_to"]["here"] is True


# --- Answering ------------------------------------------------------------


def test_days_their_average_and_the_days_before():
    turned_on("steps")
    health.report("d1", "Test phone", {"days": {"steps": {
        **{day(n, TODAY): {"value": 6000} for n in range(1, 7)},
        day(0, TODAY): {"value": 900},
        **{day(n, TODAY): {"value": 5000} for n in range(7, 14)},
    }}}, today=TODAY)
    said = health.read("steps", 7, today=TODAY)
    assert "- today so far: 900 steps" in said
    assert "- Tue Mar 17: 6,000 steps" in said
    # Today isn't over, so it doesn't drag the average down.
    assert "Average of 6 days: 6,000 steps" in said
    assert "The 7 days before: 5,000 steps (+20%)" in said


def test_a_long_stretch_goes_week_by_week():
    turned_on("resting_heart_rate")
    health.report("d1", "Test phone", {"days": {"resting_heart_rate": {
        day(n, TODAY): {"value": 60} for n in range(0, 60)}}}, today=TODAY)
    said = health.read("resting heart rate", 56, today=TODAY)
    assert said.count("(7 days)") == 8
    assert "60 bpm" in said and len(said) < 2500


def test_sleep_workouts_and_the_users_own_units():
    turned_on("sleep", "workouts", "weight", "distance")
    health.report("d1", "Test phone", {"measure": "us", "days": {
        "sleep": {day(0, TODAY): {"value": 445, "start": "23:10",
                                  "end": "07:05", "deep": 62, "rem": 95,
                                  "core": 288, "awake": 20}},
        "workouts": {day(1, TODAY): [
            {"type": "Running", "minutes": 31, "start": "18:05",
             "energy": 310, "distance": 5}]},
        "weight": {day(0, TODAY): {"value": 70}},
        "distance": {day(1, TODAY): {"value": 8.04672}}}}, today=TODAY)
    said = health.read("", 7, today=TODAY)
    assert "7 h 25 min (23:10 to 07:05, deep 1 h 2 min" in said
    assert "Running, 31 min at 18:05, 3.1 mi, 310 kcal" in said
    assert "154.3 lb" in said and "5.0 mi" in said


def test_nothing_is_made_up():
    turned_on("steps", "hrv")
    sent({"steps": {day(40): {"value": 10}}})
    said = asked(kinds="steps,hrv", days=7)
    assert "Steps: nothing for these days." in said
    assert "Nothing has come for: Heart rate variability" in said
    assert "aura" in asked(kinds="aura") and "Error" in asked(kinds="aura")


def test_an_awake_device_is_asked_for_todays(monkeypatch):
    turned_on("steps")
    sent({"steps": {day(0): {"value": 100}}})
    held = health._read("days.json")
    health._write("days.json", {**held, "at": time.time() - 3600})
    heard = []

    def answers(event):
        heard.append(event)
        threading.Thread(target=sent, args=(
            {"steps": {day(0): {"value": 2500}}},),
            kwargs={"ask": event["id"]}).start()

    monkeypatch.setattr(health, "publish", answers)
    monkeypatch.setattr(health, "listening", lambda device: False)
    assert "100 steps" in asked(kinds="steps", days=1) and not heard
    monkeypatch.setattr(health, "listening", lambda device: device == "d1")
    assert "2,500 steps" in asked(kinds="steps", days=1)
    assert heard[0]["to"] == "d1" and heard[0]["kinds"] == ["steps"]
    # A locked phone answers with nothing: no news, and nothing lost.
    before = health._read("days.json")
    sent({}, ask="x")
    assert health._read("days.json") == before
    # Just sent: not asked for again.
    asked(kinds="steps", days=1)
    assert len(heard) == 1


# --- Where it may go ------------------------------------------------------


def test_which_models_run_here():
    here = "http://localhost:11434"
    assert health.runs_here("llama", here)
    assert not health.runs_here("llama:120b-cloud", here)
    assert not health.runs_here("@somewhere/model", here)
    assert not health.runs_here("llama", "http://10.0.0.5:11434")
    assert health.status("@somewhere/model", here)["goes_to"]["here"] is False


def _conversation():
    turned_on("steps")
    sent({"steps": {day(1): {"value": 61234}}})
    messages = [{"role": "user", "content": "my steps?"},
                {"role": "tool", "tool_name": "health",
                 "content": asked(kinds="steps")},
                {"role": "assistant", "content": f"You walked {SECRET}."}]
    health.keep_in(messages)
    return messages


@pytest.mark.parametrize("host, model, kept", [
    ("http://localhost:11434", "llama", True),
    ("http://localhost:11434", "llama:120b-cloud", False),
    ("https://models.example", "llama", False),
])
def test_a_model_elsewhere_never_gets_it(host, model, kept):
    messages = _conversation()
    client = providers.Client(FakeClient(), host)
    FakeClient.scripts = [[part("ok"), part(done=True)]] * 2
    list(client.chat(model=model, messages=messages, stream=True))
    got = json.dumps(FakeClient.requests[-1]["messages"], default=str)
    assert (SECRET in got) is kept
    assert ("Health data left out" in got) is not kept
    # Their yes lets it, and turning health off takes the yes back.
    health.change(elsewhere=True)
    list(client.chat(model=model, messages=messages, stream=True))
    assert SECRET in json.dumps(FakeClient.requests[-1]["messages"],
                                default=str)
    health.change(on=False)
    assert (SECRET in json.dumps(health.for_model(messages, model, host))
            ) is kept


def test_a_fallback_elsewhere_never_gets_it(monkeypatch):
    messages = _conversation()
    asked_of = []

    class Breaks:
        def chat(self, model="", messages=None, **_):
            asked_of.append((model, json.dumps(messages)))
            if model == "here":
                raise ollama.ResponseError("down")
            return iter([part("ok"), part(done=True)])

    client = providers.Client(Breaks(), "http://localhost:11434")
    list(client.chat(model="here", fallbacks=["big-cloud"],
                     messages=messages, stream=True))
    assert [m for m, _ in asked_of] == ["here", "big-cloud"]
    assert SECRET in asked_of[0][1] and SECRET not in asked_of[1][1]


def test_summaries_and_sparks_go_without_it():
    messages = _conversation()
    assert SECRET not in str(context.summary_request(messages))
    assert SECRET not in sparks.guest_view(
        [*messages, {"role": "user", "content": "@scout hi"}], "Flash")


def test_work_on_the_side_never_reads_it():
    _conversation()
    # A sub-agent, a spark's shift, another agent: no turn of the user's.
    assert tools.run_tool(("health", {})) == health.NOT_ASKED
    assert "health" not in tools.SPARK_TOOL_NAMES
    assert "health" not in tools.SUBAGENT_TOOL_NAMES
    assert "health" not in tools.GUEST_TOOL_NAMES


def test_an_answer_spoken_elsewhere_waits_for_a_yes():
    turned_on("steps")
    sent({"steps": {day(1): {"value": 61234}}})
    with health.asked_in("c1", aloud_elsewhere=True):
        assert SECRET not in tools.run_tool(("health", {}))
        health.change(elsewhere=True)
        assert SECRET in tools.run_tool(("health", {}))


# --- In a chat ------------------------------------------------------------


@pytest.fixture
def answered(monkeypatch):
    """A chat that asked about steps, what was told of it, and its
    session."""

    turned_on("steps")
    sent({"steps": {day(1): {"value": 61234}}})
    told, notes = [], []
    monkeypatch.setattr(progress, "_subscribers", lambda event: ["x"])
    monkeypatch.setattr(progress, "_queue_event",
                        lambda event, payload: told.append(payload))
    learned = []
    monkeypatch.setattr(web.learning.skilltrials, "after_turn",
                        lambda *a, **k: learned.append(a))
    session = web.Session()
    session.hub.listeners.append(notes.append)
    events = session.hub.subscribe()
    chat = session.new_chat()
    chat.title = "New chat"
    FakeClient.scripts = [
        [part("", calls=[call("health", kinds="steps", days=2)]),
         part(done=True)],
        [part(f"You walked {SECRET} steps."), part(done=True)],
    ]
    run(session, chat, "how far did I walk?")
    assert SECRET in chat.log[-2]["text"] + chat.log[-1].get("text", "")
    seen = []
    while not events.empty():
        seen.append(events.get_nowait())
    return session, chat, told, notes, learned, seen


def test_nothing_told_of_the_turn_says_it(answered):
    session, chat, told, notes, learned, seen = answered
    assert chat.health and chat.summary()["health"] is True
    end = next(e for e in told if e["event"] == "turn-end")
    assert end["ok"] and end["summary"] == health.QUIET_SUMMARY
    assert SECRET not in json.dumps(told)
    assert [n["text"] for n in notes if n["kind"] == "reply"] == [
        health.QUIET_SUMMARY]
    assert not learned
    # The step shown in the chat says what was read, not what it said.
    steps = [e for e in seen if e["type"] in ("tool", "result")]
    assert steps and SECRET not in json.dumps(steps)
    cards = briefing._chat_cards(session, time.time())
    assert cards and SECRET not in json.dumps(cards)


def test_the_chat_is_theirs_alone(answered):
    session, chat, *_ = answered
    session.save(chat)
    assert web.Chat.restore(chat.saved()).health is True
    assert all(found[0] != chat.id for found in pastchats._chats())
    assert web.replies(chat) == [health.ELSEWHERE]
    assert SECRET not in web.read_chat(session, session.new_chat(),
                                       {"chat": chat.id})
    with pytest.raises(ValueError, match="health data"):
        web.command(session, {"name": "chat-share", "arg": "on",
                              "chat": chat.id})
    assert not chat.shared


def test_a_voice_elsewhere_never_reads_it_aloud(answered, monkeypatch):
    session, chat, *_ = answered
    line = f"You walked {SECRET} steps."
    assert not session.keeps_here(line)  # every voice is here
    monkeypatch.setattr(web.remote_speech, "enabled", lambda kind: True)
    assert session.keeps_here(line) and session.keeps_here("[warm] " + line)
    assert not session.keeps_here("The deploy is done.")
    assert next(e for e in chat.log if e["type"] == "assistant"
                and SECRET in e["text"])["health"] is True
    health.change(elsewhere=True)
    assert not session.keeps_here(line)


def test_not_in_a_chat_others_can_open():
    turned_on("steps")
    sent({"steps": {day(1): {"value": 61234}}})
    session = web.Session()
    chat = session.new_chat()
    chat.shared = True
    said = web._read_health(chat, ("health", {}), False)
    assert said == health.SHARED and not chat.health
    chat.shared, chat.device = False, "robot"
    assert web._read_health(chat, ("health", {}), False) == health.NOT_ASKED
    chat.device = ""
    assert web._read_health(chat, ("health", {}), True) == health.NOT_ASKED
    assert SECRET in web._read_health(chat, ("health", {}), False)


def test_nobody_else_on_the_team():
    turned_on("steps")
    sent({"steps": {day(1): {"value": 61234}}})
    people.turn_on("Nathan")
    code = people.invite(people.OWNER, people.MEMBER)
    sam = people.join(code, "Sam", "long enough password", "10.0.1.9")
    session = web.Session()
    with people.acting(sam):
        assert SECRET not in str(asked(kinds="steps"))
        assert "health" not in {
            t["function"]["name"] for t in tools.turn_tools()}
        for name in web.HEALTH_COMMANDS:
            with pytest.raises(ValueError, match="only for the owner"):
                web._health_command(session, name, {"on": True}, "", "")
    with people.acting(people.OWNER):
        assert SECRET in asked(kinds="steps")


# --- Commands -------------------------------------------------------------


def signed_in(session, product="ios-phone", **more):
    agent = f"{web.DEVICE_AGENT}1 ({product})" if product else "Browser"
    return session.access.sign_in("127.0.0.1", agent, product, **more)


def test_a_paired_device_sends_and_the_owner_decides():
    session = web.Session()
    phone, page = signed_in(session), signed_in(session, "")
    ask = web.command
    with pytest.raises(ValueError, match="own page or"):
        ask(session, {"name": "health-set", "on": True})
    with pytest.raises(ValueError, match="only for the owner"):
        ask(session, {"name": "health"}, phone, "some-extension")
    said = ask(session, {"name": "health-set", "on": True,
                         "kinds": ["steps"]}, phone)
    assert said["on"] and said["kinds"] == ["steps"] \
        and not said["elsewhere"]
    with pytest.raises(ValueError, match="paired device"):
        ask(session, {"name": "device-health", "days": {}}, page)
    back = ask(session, {"name": "device-health", "days": {
        "steps": {day(0): {"value": 50}}}}, phone)
    assert back["kinds"] == ["steps"]
    assert ask(session, {"name": "health"}, page)["kept"]["days"] == 1
    assert ask(session, {"name": "health-delete"}, page)["kept"]["days"] == 0
    assert not ask(session, {"name": "health-set", "on": False}, page)["on"]
    # Turning it off needs no page: a program may only ever close it.
    ask(session, {"name": "health-set", "on": True}, page)
    assert not ask(session, {"name": "health-set", "on": False})["on"]


def test_recall_lets_a_chat_go_once_it_has_health_in_it():
    session = web.Session()
    chat = session.new_chat()
    chat.messages = [{"role": "user", "content": "hello there"}]
    chat.log = [{"type": "user", "text": "hello there"}]
    session.save(chat)
    assert any(found[0] == chat.id for found in pastchats._chats())
    chat.health = True
    session.save(chat)
    assert not any(found[0] == chat.id for found in pastchats._chats())


def test_neither_kept_nor_terminal_chats_with_it_are_dreamt_about():
    sessions.folder().mkdir(parents=True, exist_ok=True)
    plain = [{"role": "user", "content": "hello there"}]
    asked = [{"role": "user", "content": "my steps?"},
             {"role": "tool", "content": health.MARK + " " + SECRET}]
    for name, messages in (("plain", plain), ("asked", asked)):
        (sessions.folder() / f"{name}.json").write_text(
            json.dumps({"updated": 50.0, "messages": messages}),
            encoding="utf-8")
    session = web.Session()
    chat = session.new_chat()
    chat.messages = [{"role": "user", "content": "from the page"}]
    chat.log = [{"type": "user", "text": "from the page"}]
    chat.health = True
    session.save(chat)
    found = [messages for _, messages in dreams._conversations(0)]
    assert found == [plain]
