"""Telling somebody talking from the sounds around them."""

import array
import math
import random
import types

import pytest

from flash import humanvoice, livetalk, realspeech, voice

RATE = realspeech.RATE


def _pcm(make, seconds=1.0):
    return array.array("h", [
        int(make(i / RATE)) for i in range(int(RATE * seconds))]).tobytes()


def _voice(t):
    # A throat: a pitch, its overtones, and loud and quiet by turns.
    return 2500 * (0.6 + 0.4 * math.sin(20 * t)) * sum(
        math.sin(2 * math.pi * 140 * n * t) / n for n in range(1, 8))


def _rustle(_t, dice=random.Random(4)):  # nosec B311
    return dice.randint(-6000, 6000)


def test_a_voice_hums_and_a_rustle_does_not():
    assert realspeech.voiced(_pcm(_voice)) > 0.8
    assert realspeech.voiced(_pcm(_rustle)) < 0.1
    assert realspeech.voiced(b"") == 0
    assert realspeech.voiced(bytes(RATE)) == 0


@pytest.mark.parametrize("sound, sure, noise", [
    (_voice, 0.97, False),
    (_voice, 0.71, True),      # words made out of something else
    (_rustle, 0.85, True),     # no voice in it, and not clear
    (_rustle, 0.97, False),    # whispered, and clear
    (_voice, None, False),     # a model that doesn't say how sure
    (_rustle, None, True),
])
def test_what_is_taken_for_noise(sound, sure, noise):
    assert realspeech.noise(_pcm(sound), sure) is noise


def test_one_word_over_and_over_is_a_bark():
    assert realspeech.noise(_pcm(_voice), 0.85, "Run, run, run, run.")
    assert not realspeech.noise(_pcm(_voice), 0.95, "No, no, no.")
    assert not realspeech.noise(_pcm(_voice), 0.85, "Run it again")


@pytest.mark.parametrize("text, filler", [
    ("Um.", True), ("Mm-hmm.", True), ("Uh-huh", True), ("Uh uh", True),
    ("Yeah.", False), ("No.", False), ("Um, stop", False), ("", False),
])
def test_only_a_sound_and_no_words(text, filler):
    assert realspeech.filler(text) is filler


def test_how_sure_goes_with_the_words():
    tokens = [types.SimpleNamespace(confidence=c) for c in (0.9, 0.4)]
    said = realspeech.Said.of("fill my", tokens)
    assert said == "fill my" and said.sure == pytest.approx(0.6)
    assert realspeech.Said.of("fill my").sure is None


def test_a_noise_in_a_turn_is_left_out_of_it(monkeypatch):
    heard = iter([("play the song", 0.96), ("Park yeah", 0.7)])

    def words(_model, _pcm):
        text, sure = next(heard)
        said = realspeech.Said(text)
        said.sure = sure
        return said

    monkeypatch.setattr(voice, "_parakeet_text", words)
    hearing = voice.ParakeetHearing(object(), live=False)
    hearing.speech_only = True
    quiet = bytes(int(RATE * 2 * (voice.PARAKEET_PAUSE_SECONDS + 0.2)))
    hearing.feed(_pcm(_voice) + quiet + _pcm(_voice) + quiet)
    assert hearing.final() == "play the song"
    assert hearing.sure == pytest.approx(0.96)


def test_flash_is_told_when_it_may_not_be_meant_for_it():
    assert realspeech.NOTE in humanvoice.note_for({"unsure": True})
    assert humanvoice.note_for({"unsure": "yes"}) == ""


def test_talking_while_it_works_is_off_until_turned_on(monkeypatch):
    monkeypatch.delenv(livetalk.SETTING, raising=False)
    assert not livetalk.enabled()
    monkeypatch.setenv(livetalk.SETTING, "1")
    assert livetalk.enabled()
