"""Tests for knowing who is talking, and for home changes starting work."""

import base64
import time

import pytest

np = pytest.importorskip("numpy")

from flash import (  # noqa: E402
    extensions,
    homewatch,
    routines,
    tools,
    triggers,
    voiceprint,
    web,
)
from tests.test_smarthome import home  # noqa: E402,F401

RATE = 16000
VOWELS = [(730, 1090, 2440), (270, 2290, 3010), (300, 870, 2240),
          (530, 1840, 2480), (660, 1720, 2410), (490, 1350, 1690),
          (570, 840, 2410), (440, 1020, 2240)]


def _resonate(x, freq, width):
    """Two-pole resonator, by the FFT: a formant."""

    n = len(x)
    f = np.fft.rfftfreq(2 * n, 1 / RATE)
    gain = 1 / (1 + ((f - freq) / (width / 2)) ** 2)
    return np.fft.irfft(np.fft.rfft(x, 2 * n) * gain)[:n]


def voice(pitch, size, seed, seconds=2.2):
    """A made-up voice: a buzz at PITCH through formants moved by SIZE,
    vowel after vowel. Different PITCH and SIZE are different people."""

    rng = np.random.default_rng(seed)
    out = np.zeros(int(seconds * RATE))
    at, step = 0, int(.18 * RATE)
    while at < len(out):
        vowel = VOWELS[rng.integers(len(VOWELS))]
        n = min(step + int(rng.integers(-400, 400)), len(out) - at)
        f0 = pitch * (1 + .1 * np.sin(np.linspace(0, 3, n) + rng.random() * 6))
        phase = np.cumsum(f0 / RATE)
        buzz = (np.diff(np.floor(phase), prepend=0) > 0).astype(float)
        sound = sum(_resonate(buzz, f * size, 90 + 50 * i)
                    for i, f in enumerate(vowel))
        out[at:at + n] += sound * np.hanning(n)
        at += n + (int(.06 * RATE) if rng.random() < .25 else 0)
    out = out / np.max(np.abs(out)) * .5 + rng.standard_normal(len(out)) * .002
    pad = np.zeros(int(.3 * RATE))
    return (np.concatenate([pad, out, pad]) * 32767).astype("<i2").tobytes()


def silence(seconds=1.5):
    return np.zeros(int(seconds * RATE), dtype="<i2").tobytes()


@pytest.fixture
def owner():
    voiceprint.teach("", [voice(120, 1.0, s) for s in range(6)])
    return voiceprint.people()[0]


class TestLearning:
    def test_a_line_that_will_not_do_says_why(self):
        assert "too quiet" in voiceprint.quality(silence())["problem"]
        short = voice(120, 1.0, 1, seconds=.5)
        assert "too short" in voiceprint.quality(short)["problem"]
        assert voiceprint.quality(voice(120, 1.0, 1))["ok"]

    def test_the_first_voice_is_the_owners(self, owner):
        assert owner["owner"] and owner["trusted"] and owner["lines"] == 6
        assert owner["name"] == "You"
        assert voiceprint.owner_taught()

    def test_too_few_good_lines_teach_nothing(self):
        with pytest.raises(voiceprint.VoiceError, match="three clear"):
            voiceprint.teach("", [voice(120, 1.0, 1), silence(), silence()])
        assert voiceprint.people() == []

    def test_nobody_is_told_apart_until_the_owner_is_taught(self):
        assert voiceprint.identify(voice(120, 1.0, 9)) is None

    def test_tells_the_owner_from_a_guest(self, owner):
        me = voiceprint.identify(voice(120, 1.0, 100))
        assert me["owner"] and me["trusted"] and me["who"] == "You"
        assert voiceprint.identify(voice(215, 1.18, 101))["who"] == "guest"
        assert voiceprint.identify(voice(290, 1.3, 102))["who"] == "guest"

    def test_too_little_said_is_unsure(self, owner):
        said = voiceprint.identify(voice(120, 1.0, 5, seconds=.4))
        assert said["who"] == "unsure" and not said["trusted"]

    def test_someone_of_the_household_by_name(self, owner):
        maya = voiceprint.teach("Maya", [voice(215, 1.18, 50 + s)
                                         for s in range(6)])
        assert not maya["owner"] and not maya["trusted"]
        heard = voiceprint.identify(voice(215, 1.18, 200))
        assert heard["who"] == "Maya" and not heard["trusted"]
        assert voiceprint.identify(voice(120, 1.0, 201))["owner"]
        voiceprint.change(maya["id"], trusted=True)
        assert voiceprint.identify(voice(215, 1.18, 200))["trusted"]

    def test_adding_lines_keeps_the_old_ones(self, owner):
        more = voiceprint.teach("", [voice(120, 1.0, 30 + s)
                                     for s in range(3)],
                                person=owner["id"], add=True)
        assert more["lines"] == 9 and more["owner"]

    def test_forgetting_the_owner_forgets_everyone(self, owner):
        voiceprint.teach("Maya", [voice(215, 1.18, 50 + s) for s in range(4)])
        assert voiceprint.forget(owner["id"])
        assert voiceprint.people() == []
        assert voiceprint.identify(voice(120, 1.0, 1)) is None

    def test_off_tells_nobody_apart(self, owner, monkeypatch):
        monkeypatch.setenv(voiceprint.SETTING, "off")
        assert voiceprint.identify(voice(215, 1.18, 1)) is None


class TestTurns:
    def test_a_verdict_goes_with_one_turn(self):
        token = voiceprint.keep({"who": "guest", "trusted": False})
        assert voiceprint.take(token)["who"] == "guest"
        assert voiceprint.take(token) is None
        assert voiceprint.take("made-up") is None
        assert voiceprint.keep(None) == ""

    def test_the_model_is_told_who_it_was(self):
        assert voiceprint.turn_note({"who": "You", "owner": True,
                                     "trusted": True}) == ""
        guest = voiceprint.turn_note({"who": "guest", "trusted": False})
        assert "guest" in guest and "mail" in guest and "unlock" in guest
        assert "say it again" in voiceprint.turn_note({"who": "unsure"})
        assert "Maya" in voiceprint.turn_note({"who": "Maya",
                                               "trusted": True})

    def test_a_guest_turn_keeps_to_a_guests_tools(self, monkeypatch):
        monkeypatch.setitem(extensions.turn_from, "abcd1234",
                            {"from": "voice", "speaker": {
                                "who": "guest", "trusted": False}})
        monkeypatch.setattr(tools, "get_date", lambda **_: "Tuesday")
        monkeypatch.setitem(tools.FUNCTIONS, "get_date",
                            lambda **_: "Tuesday")
        with tools.running_as("abcd1234"):
            assert "only the owner" in tools.run_tool(
                ("read_email", {"uid": "1"}))
            assert "only the owner" in tools.run_tool(
                ("routine", {"action": "save", "name": "x"}))
            assert tools.run_tool(("get_date", {})) == "Tuesday"
        # Typed, or said by the owner: all as before.
        with tools.running_as("other123"):
            assert tools._guest_stop("read_email", {}) is None

    def test_a_guest_can_turn_on_a_light_but_not_unlock(
            self, home, monkeypatch):  # noqa: F811
        monkeypatch.setattr(tools, "NO_COMMAND_CONFIRMATION", True)
        monkeypatch.setattr(tools, "ultra_auto", lambda: True)
        monkeypatch.setitem(extensions.turn_from, "abcd1234",
                            {"speaker": {"who": "guest", "trusted": False}})
        with tools.running_as("abcd1234"):
            assert "only the owner" in tools.smart_home("unlock", "front door")
            assert "only the owner" in tools.smart_home("open", "garage door")
            assert "only the owner" in tools.smart_home("watch", "outside")
            tools.smart_home("turn_on", "kitchen lights")
            routines.save("Arrive", ["i'm here"], [
                {"device": "front door", "action": "unlock"}])
            assert "only the owner" in tools.routine("run", "arrive")
        assert [path for path, _ in home] == ["/api/services/light/turn_on"]

    def test_the_pages_own_tools_too(self, monkeypatch):
        chat = type("Chat", (), {"id": "abcd1234"})()
        monkeypatch.setitem(extensions.turn_from, "abcd1234",
                            {"speaker": {"who": "Maya", "trusted": False}})
        assert "only the owner" in web._guest_refusal(chat, "read_chat")
        assert web._guest_refusal(chat, "title_chat") == ""
        assert web._guest_refusal(chat, "smart_home") == ""
        monkeypatch.setitem(extensions.turn_from, "abcd1234", {})
        assert web._guest_refusal(chat, "read_chat") == ""

    def test_heard_on_the_page_and_sent_with_the_turn(self, owner):
        heard = web._heard_speaker(voice(215, 1.18, 7))
        assert heard["heard_as"] == "guest"
        said = web._speaker_for({"voice_note": {"speaker": heard["speaker"]}})
        assert said["who"] == "guest"
        assert web._speaker_for({"voice_note": {"speaker": "x"}}) is None
        assert web._heard_speaker(voice(120, 1.0, 8))["heard_as"] == ""

    def test_the_training_screens_steps(self):
        b64 = lambda pcm: base64.b64encode(pcm).decode()  # noqa: E731
        checked = web._voice_print({"action": "check", "data": b64(silence())})
        assert not checked["ok"] and checked["problem"]
        with pytest.raises(ValueError, match="first"):
            web._voice_print({"action": "test",
                              "data": b64(voice(120, 1.0, 1))})
        got = web._voice_print({"action": "teach", "clips": [
            b64(voice(120, 1.0, s)) for s in range(5)]})
        assert got["people"][0]["owner"] and len(got["lines"]) >= 6
        tried = web._voice_print({"action": "test",
                                  "data": b64(voice(120, 1.0, 77))})
        assert tried["verdict"]["owner"]
        off = web._voice_print({"action": "on", "on": False})
        assert off["on"] is False
        gone = web._voice_print({"action": "forget",
                                 "person": got["people"][0]["id"]})
        assert gone["people"] == []


class TestHomeEvents:
    def test_said_and_kept_as_a_spark_keeps_them(self):
        assert triggers.parse("home:mailbox=open email") == [
            "home:mailbox=open", "email"]
        assert triggers.words("home:binary_sensor.mailbox=open") == \
            "the mailbox opening"
        assert triggers.words("home:front_door") == "the front door changing"
        assert triggers.words("home:hall_light=on") == \
            "the hall light turning on"
        with pytest.raises(ValueError, match="home:<device>"):
            triggers.parse("home:")

    def test_states_said_the_way_people_say_them(self):
        assert triggers._state_fits("on", "open")
        assert triggers._state_fits("opening", "open")
        assert not triggers._state_fits("off", "open")
        assert triggers._state_fits("not_home", "away")
        assert triggers._state_fits("anything", "")

    def test_from_the_live_feed(self, home, monkeypatch):  # noqa: F811
        monkeypatch.setitem(homewatch._live, "on", True)
        watcher = triggers.Watcher()
        event = "home:garage_door=open"
        assert watcher.look({event}, now=1000) == {}      # only learns
        homewatch.remember(
            {"entity_id": "cover.garage", "state": "closed"},
            {"entity_id": "cover.garage", "state": "open",
             "attributes": {"friendly_name": "Garage door"}})
        said = watcher.look({event}, now=1010)[event]
        assert "Garage door went from closed to open" in said
        assert watcher.look({event}, now=1020) == {}      # told once
        homewatch.remember(
            {"entity_id": "cover.garage", "state": "open"},
            {"entity_id": "cover.garage", "state": "closed",
             "attributes": {"friendly_name": "Garage door"}})
        assert watcher.look({event}, now=1030) == {}      # not the state

    def test_asked_when_there_is_no_feed(self, home, monkeypatch):  # noqa: F811
        from tests import test_smarthome

        monkeypatch.setitem(homewatch._live, "on", False)
        watcher = triggers.Watcher()
        event = "home:front_door"
        assert watcher.look({event}, now=1000) == {}
        door = next(s for s in test_smarthome.STATES
                    if s["entity_id"] == "lock.front_door")
        monkeypatch.setitem(door, "state", "unlocked")
        said = watcher.look({event}, now=time.time() + 10)[event]
        assert "Front door went from locked to unlocked" in said

    def test_offered_to_a_spark_once_the_home_is_connected(
            self, home):  # noqa: F811
        assert any(k["event"] == "home:" for k in triggers.kinds())


class TestAddingLines:
    def test_adding_lines_raises_the_count_past_the_old_limit(self, owner):
        count = owner["lines"]
        for k in range(5):
            got = voiceprint.teach("", [voice(120, 1.0, 100 + k * 6 + i)
                                        for i in range(6)],
                                   person=owner["id"], add=True)
            assert got["lines"] == count + 6 * (k + 1)

    def test_one_more_line_is_enough_for_a_known_voice(self, owner):
        got = voiceprint.teach("", [voice(120, 1.0, 140)],
                               person=owner["id"], add=True)
        assert got["lines"] == owner["lines"] + 1

    def test_teaching_says_who_was_taught(self, owner):
        clip = base64.b64encode(voice(120, 1.0, 141)).decode()
        out = web._voice_print({"action": "teach", "clips": [clip],
                                "person": owner["id"], "add": True})
        assert out["person"]["id"] == owner["id"]
        assert out["people"][0]["lines"] == owner["lines"] + 1

    def test_there_are_plenty_of_lines_to_keep_reading(self):
        assert len(set(voiceprint.LINES)) >= 100


class TestVoiceApi:
    def test_identify_gives_a_verdict_and_a_token(self, owner):
        clip = base64.b64encode(voice(120, 1.0, 150, seconds=3)).decode()
        out = web._voice_api("/api/voice/identify", {"data": clip})
        assert out["verdict"]["owner"] and out["speaker"]
        assert voiceprint.take(out["speaker"])["owner"]

    def test_nobody_taught_means_no_verdict(self):
        clip = base64.b64encode(voice(120, 1.0, 151)).decode()
        out = web._voice_api("/api/voice/identify", {"data": clip})
        assert out == {"verdict": None, "speaker": ""}

    def test_extensions_teach_household_voices_only(self, owner):
        clips = [base64.b64encode(voice(220, 1.2, 160 + i)).decode()
                 for i in range(4)]
        mia = web._voice_api("/api/voice/enroll",
                             {"name": "Mia", "clips": clips,
                              "trusted": True})["person"]
        assert mia["name"] == "Mia" and not mia["trusted"]
        more = web._voice_api("/api/voice/enroll",
                              {"person": mia["id"], "clips": clips[:1]})
        assert more["person"]["lines"] == 5
        with pytest.raises(ValueError, match="owner"):
            web._voice_api("/api/voice/enroll",
                           {"person": owner["id"], "clips": clips})
        people = web._voice_api("/api/voice/people", {})["people"]
        assert [p["name"] for p in people] == [owner["name"], "Mia"]

    def test_a_name_in_view_settles_an_unsure_voice(self, owner,
                                                    monkeypatch):
        clips = [voice(220, 1.2, 170 + i) for i in range(4)]
        voiceprint.teach("Mia", clips)
        models = voiceprint._models()
        mia = next(m for p, m in models if p["name"] == "Mia")
        # Just short of Mia, and nowhere near the owner.
        monkeypatch.setattr(voiceprint, "_score", lambda model, f, p: (
            model["threshold"] - model["band"] * .5 if model is mia
            else -1e9))
        clip = voice(220, 1.2, 180, seconds=3)
        assert voiceprint.identify(clip)["who"] == "unsure"
        assert web._voice_api("/api/voice/hint", {
            "names": ["mia", "Nobody"], "seconds": 5})["in_view"] == ["Mia"]
        seen = voiceprint.identify(clip)
        assert seen["who"] == "Mia" and seen["seen"]
        voiceprint.hint([], 0)
        assert voiceprint.identify(clip)["who"] == "unsure"
        assert voiceprint.hint([], 5, owner=True) == [owner["name"]]
        voiceprint.hint([], 0)

    def test_a_guest_is_never_taken_as_someone_in_view(self, owner,
                                                       monkeypatch):
        voiceprint._models()  # learned before the scores are faked
        monkeypatch.setattr(voiceprint, "_score", lambda *a: -1e9)
        voiceprint.hint([owner["name"]], 10)
        try:
            assert voiceprint.identify(voice(300, .8, 181))["who"] == "guest"
        finally:
            voiceprint.hint([], 0)

    def test_extensions_hear_who_spoke(self):
        from flash import voicehooks
        payload = voicehooks._payload("heard", "t", {"text": "hi",
                                                     "speaker": "Mia"})
        assert payload["speaker"] == "Mia"
        assert "speaker" not in voicehooks._payload("heard", "t",
                                                    {"text": "hi"})


class TestOnlyHeyFlash:
    """Knowing voices used for the wake word only: nobody's answers
    change, and the voice only helps or stops a Hey Flash."""

    @pytest.fixture
    def wake_only(self, monkeypatch):
        monkeypatch.setenv(voiceprint.FOR_SETTING, voiceprint.FOR_WAKE)

    def test_answers_by_default(self):
        assert voiceprint.used_for() == voiceprint.FOR_ANSWERS
        assert voiceprint.guards() and not voiceprint.helps_wake()

    def test_who_is_talking_changes_no_turn(self, owner, wake_only):
        guest = {"who": "guest", "trusted": False}
        assert not voiceprint.limited(guest)
        assert voiceprint.turn_note(guest) == ""
        assert voiceprint.keep(guest) == ""
        assert web._heard_speaker(voice(215, 1.18, 7)) == {}

    def test_a_token_kept_before_the_switch_gives_nothing(
            self, monkeypatch):
        token = voiceprint.keep({"who": "guest", "trusted": False})
        monkeypatch.setenv(voiceprint.FOR_SETTING, voiceprint.FOR_WAKE)
        assert voiceprint.take(token) is None

    def test_a_guests_turn_keeps_every_tool(self, monkeypatch, wake_only):
        monkeypatch.setitem(extensions.turn_from, "abcd1234",
                            {"from": "voice", "speaker": {
                                "who": "guest", "trusted": False}})
        with tools.running_as("abcd1234"):
            assert tools._guest_stop("read_email", {}) is None
        chat = type("Chat", (), {"id": "abcd1234"})()
        assert web._guest_refusal(chat, "read_chat") == ""

    def test_says_whose_voice_said_the_wake_word(self, owner, wake_only):
        assert voiceprint.wake_check(voice(120, 1.0, 300)) == "owner"
        assert voiceprint.wake_check(voice(290, 1.3, 301)) == "stranger"
        assert voiceprint.wake_check(
            voice(120, 1.0, 5, seconds=.4)) == ""

    def test_says_nothing_when_used_for_answers_or_off(
            self, owner, monkeypatch):
        assert voiceprint.wake_check(voice(290, 1.3, 301)) == ""
        monkeypatch.setenv(voiceprint.FOR_SETTING, voiceprint.FOR_WAKE)
        monkeypatch.setenv(voiceprint.SETTING, "off")
        assert voiceprint.wake_check(voice(290, 1.3, 301)) == ""

    def test_chosen_in_settings(self, monkeypatch):
        kept = {}
        monkeypatch.setattr("flash.ai.set_config_var",
                            lambda k, v: kept.__setitem__(k, v))
        monkeypatch.setattr("flash.ai.unset_config_var",
                            lambda k: kept.pop(k, None) or True)
        got = web._voice_print({"action": "for", "for": "wake"})
        assert kept == {voiceprint.FOR_SETTING: "wake"}
        assert "for" in got
        web._voice_print({"action": "for", "for": "answers"})
        assert kept == {}
        with pytest.raises(ValueError, match="answers or wake"):
            web._voice_print({"action": "for", "for": "sometimes"})
