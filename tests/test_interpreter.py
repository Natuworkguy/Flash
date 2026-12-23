"""The interpreter, and voice mode's own sounds."""

import io
import wave
from types import SimpleNamespace

import pytest

from flash import interpreter, voicesounds


@pytest.mark.parametrize("text, pair", [
    ("Help me talk to someone who speaks French", ("en", "fr")),
    ("translate between Spanish and English", ("en", "es")),
    ("be my interpreter for German", ("en", "de")),
    ("translate this page to French", None),
    ("how do you say hello in French", None),
    ("I need to talk to Bob about the French trip", None),
])
def test_asked_for_out_loud(text, pair):
    assert interpreter.asked(text) == pair


def test_told_to_stop():
    assert interpreter.over("Okay, stop translating")
    assert not interpreter.over("where does the bus stop")


class Client:
    def __init__(self, answer):
        self.answer, self.asked = answer, None

    def chat(self, **given):
        self.asked = given["messages"]
        return iter([SimpleNamespace(
            message=SimpleNamespace(content=self.answer))])


def test_a_line_is_carried_across():
    client = Client('{"from": "fr", "text": "Where is the station?"}')
    got = interpreter.carry(client, "m", "Où est la gare ?", "en", "French",
                            before=[{"from": "en", "text": "Hi",
                                     "said": "Bonjour"}])
    assert got == {"from": "fr", "to": "en", "text": "Where is the station?"}
    assert [m["role"] for m in client.asked] == [
        "system", "user", "assistant", "user"]
    assert "never to you" in client.asked[0]["content"]


def test_the_side_that_talked_is_believed():
    client = Client("Dos cafés, por favor.")
    got = interpreter.carry(client, "m", "Two coffees please", "en", "es",
                            said_in="en")
    assert got == {"from": "en", "to": "es", "text": "Dos cafés, por favor."}


def test_two_different_languages():
    with pytest.raises(interpreter.InterpreterError):
        interpreter.carry(Client(""), "m", "hi", "en", "english")


@pytest.mark.parametrize("name", list(voicesounds.SOUNDS))
def test_each_sound_is_short_and_ends_quietly(name):
    with wave.open(io.BytesIO(voicesounds.make(name))) as f:
        frames = f.readframes(f.getnframes())
        assert f.getframerate() == voicesounds.RATE
        assert 0.1 < f.getnframes() / f.getframerate() < 1.0
    samples = memoryview(frames).cast("h")
    assert 4000 < max(map(abs, samples)) < 14000
    assert max(map(abs, samples[-40:])) < 40
