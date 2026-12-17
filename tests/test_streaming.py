# pylint: disable=C0114,C0115,C0116

import array
import json
import sys
import types

import pytest

from flash import voice


def _pcm(amplitude: int, frames: int = voice.BLOCK_FRAMES) -> bytes:
    return array.array("h", [amplitude] * frames).tobytes()


class _Stream:
    def __init__(self, blocks):
        self.blocks = list(blocks)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def read(self, frames):
        block = self.blocks.pop(0) if self.blocks else _pcm(0, frames)
        return block, False


class _Ears:
    """A hearing that says what it is and how much it was fed."""

    def __init__(self, who, live=True):
        self.who = who
        self.live = live
        self.fed = 0
        self.closed = False

    def feed(self, pcm):
        self.fed += 1
        return self.words()

    def words(self):
        return f"{self.who} {self.fed}" if self.fed else ""

    def pieces(self):
        return [self.words()]

    def ended(self):
        return [f"{self.who} heard it all"]

    def final(self):
        return f"{self.who} heard it all"

    def close(self):
        self.closed = True


class _Recognizer:
    def __init__(self, model, rate):
        self.model = model

    def AcceptWaveform(self, data):
        return False

    def PartialResult(self):
        return json.dumps({"partial": f"partly from {self.model}"})

    def FinalResult(self):
        return json.dumps({"text": "done"})


@pytest.fixture
def models(monkeypatch, tmp_path):
    """Vosk's small model here, with a stand-in for Vosk itself; the
    listening model is Moonshine Medium, so the two differ."""

    vosk = types.ModuleType("vosk")
    vosk.SetLogLevel = lambda level: None
    loaded = []
    vosk.Model = lambda path: loaded.append(path) or f"vosk at {path}"
    vosk.KaldiRecognizer = _Recognizer
    vosk.loaded = loaded
    monkeypatch.setitem(sys.modules, "vosk", vosk)
    monkeypatch.setattr(voice, "MODELS_DIR", tmp_path)
    monkeypatch.setattr(voice, "_streamer", None)
    (tmp_path / voice.DEFAULT_VOSK_MODEL / "am").mkdir(parents=True)
    monkeypatch.setenv("VOICE_VOSK_MODEL", "moonshine-medium")
    monkeypatch.delenv(voice.STREAMING_SETTING, raising=False)
    made = []

    def hearing(live=True):
        ears = _Ears("listening", live)
        made.append(ears)
        return ears, ""

    monkeypatch.setattr(voice, "_hearing", hearing)
    with voice._live_lock:
        voice._live.clear()
    yield types.SimpleNamespace(vosk=vosk, made=made, dir=tmp_path)
    with voice._live_lock:
        voice._live.clear()


def test_the_listening_model_shows_its_own_words_unless_told(models,
                                                             monkeypatch):
    assert voice.streaming_model() == voice.STREAMING_SAME  # nosec B101
    assert voice.streaming_apart() == ""  # nosec B101
    monkeypatch.setenv(voice.STREAMING_SETTING, "something else")
    assert voice.streaming_model() == voice.STREAMING_SAME  # nosec B101
    monkeypatch.setenv(voice.STREAMING_SETTING, "none")
    assert voice.streaming_model() == voice.STREAMING_NONE  # nosec B101


def test_every_streaming_choice_is_a_model_that_keeps_up():
    names = [c.name for c in voice.STREAMING_CHOICES]
    assert names[0] == voice.STREAMING_SAME  # nosec B101
    assert names[-1] == voice.STREAMING_NONE  # nosec B101
    for name in names[1:-1]:
        # Vosk and Moonshine hear as they go; none of them needs a GPU.
        assert voice.is_vosk(name) or voice.is_moonshine(name)  # nosec
        assert any(c.name == name for c in voice.LISTENING)  # nosec B101
    for choice in voice.STREAMING_CHOICES:
        assert ": " in choice.label  # nosec B101  (name: what it is)


def test_a_streaming_model_apart_is_used_only_once_it_is_here(
        models, monkeypatch):
    monkeypatch.setenv(voice.STREAMING_SETTING, voice.DEFAULT_VOSK_MODEL)
    assert voice.streaming_apart() == voice.DEFAULT_VOSK_MODEL  # nosec

    # Not downloaded yet: the listening model's own words, meanwhile.
    monkeypatch.setenv(voice.STREAMING_SETTING, "moonshine-tiny")
    assert voice.streaming_installed("moonshine-tiny") is False  # nosec
    assert voice.streaming_apart() == ""  # nosec B101

    # The listening model itself: nothing apart.
    monkeypatch.setenv(voice.STREAMING_SETTING, voice.DEFAULT_VOSK_MODEL)
    monkeypatch.setenv("VOICE_VOSK_MODEL", voice.DEFAULT_VOSK_MODEL)
    assert voice.streaming_apart() == ""  # nosec B101


def test_moonshine_to_stream_says_what_it_needs(monkeypatch):
    monkeypatch.setattr(voice, "moonshine_ready", lambda: False)
    assert voice.streaming_needs("moonshine-tiny") == voice.MOONSHINE_HINT
    assert voice.streaming_needs(voice.DEFAULT_VOSK_MODEL) == ""  # nosec
    assert voice.streaming_needs(voice.STREAMING_NONE) == ""  # nosec B101


def test_the_pages_live_words_come_from_the_streaming_model(
        models, monkeypatch):
    monkeypatch.setenv(voice.STREAMING_SETTING, voice.DEFAULT_VOSK_MODEL)

    words, why = voice.hear_live("turn1", _pcm(6000))

    assert why == ""  # nosec B101
    assert words.startswith("partly from vosk at")  # nosec B101
    # The listening model is left alone while they talk: on Parakeet,
    # that leaves the GPU to everything else.
    assert models.made == []  # nosec B101
    # Loaded once, and kept for the next turn.
    voice.hear_live("turn1", b"", end=True)
    voice.hear_live("turn2", _pcm(6000))
    assert len(models.vosk.loaded) == 1  # nosec B101

    # What they said, once they stop, is the listening model's.
    assert voice.transcribe(_pcm(6000))[0] == (  # nosec B101
        "listening heard it all")
    assert models.made[-1].live is False  # nosec B101


def test_without_a_streaming_model_apart_the_listening_model_shows_them(
        models):
    words, _ = voice.hear_live("turn1", _pcm(6000))

    assert words == "listening 1"  # nosec B101
    assert models.made[0].live is True  # nosec B101


def test_none_shows_no_words_and_hears_nothing_while_they_talk(
        models, monkeypatch):
    monkeypatch.setenv(voice.STREAMING_SETTING, voice.STREAMING_NONE)

    assert voice.hear_live("turn1", _pcm(6000)) == ("", "")  # nosec B101
    assert models.made == []  # nosec B101
    assert models.vosk.loaded == []  # nosec B101


def test_a_streaming_model_that_will_not_load_hands_back(
        models, monkeypatch):
    monkeypatch.setenv(voice.STREAMING_SETTING, voice.DEFAULT_VOSK_MODEL)

    def broken(path):
        raise RuntimeError("bad model")

    monkeypatch.setattr(models.vosk, "Model", broken)

    words, why = voice.hear_live("turn1", _pcm(6000))

    assert (words, why) == ("listening 1", "")  # nosec B101


def _microphone(monkeypatch, blocks):
    sounddevice = types.ModuleType("sounddevice")
    sounddevice.RawInputStream = lambda **_: _Stream(blocks)
    monkeypatch.setitem(sys.modules, "sounddevice", sounddevice)


def test_listen_shows_the_streaming_models_words_and_returns_the_others(
        models, monkeypatch):
    monkeypatch.setenv(voice.STREAMING_SETTING, voice.DEFAULT_VOSK_MODEL)
    streamed = []

    def streaming(name):
        ears = _Ears("streaming")
        streamed.append(ears)
        return ears

    monkeypatch.setattr(voice, "_streaming_hearing", streaming)
    _microphone(monkeypatch, [_pcm(6000)] * 3 + [_pcm(0)] * 30)
    shown = []

    heard, why = voice.listen(lambda state: None, shown.append)

    assert why == ""  # nosec B101
    assert heard == "listening heard it all"  # nosec B101
    assert shown[:2] == ["streaming 1", "streaming 2"]  # nosec B101
    # Both heard every block, but only the streaming one worked out
    # words as they came.
    assert models.made[0].live is False  # nosec B101
    assert models.made[0].fed == streamed[0].fed  # nosec B101
    assert streamed[0].closed is True  # nosec B101


def test_listen_with_none_shows_nothing(models, monkeypatch):
    monkeypatch.setenv(voice.STREAMING_SETTING, voice.STREAMING_NONE)
    _microphone(monkeypatch, [_pcm(6000)] * 3 + [_pcm(0)] * 30)
    shown = []

    heard, _ = voice.listen(lambda state: None, shown.append)

    assert heard == "listening heard it all"  # nosec B101
    assert shown == []  # nosec B101
    assert models.made[0].live is False  # nosec B101


def test_listen_closes_the_streaming_model_when_nobody_speaks(
        models, monkeypatch):
    monkeypatch.setenv(voice.STREAMING_SETTING, voice.DEFAULT_VOSK_MODEL)
    streamed = []
    monkeypatch.setattr(voice, "_streaming_hearing",
                        lambda name: streamed.append(_Ears("s")) or
                        streamed[-1])
    monkeypatch.setenv("VOICE_NO_SPEECH_SECONDS", "1")
    _microphone(monkeypatch, [_pcm(0)] * 40)

    assert voice.listen(lambda state: None, lambda w: None) == (  # nosec
        "", "")
    assert streamed[0].closed and models.made[0].closed  # nosec B101


def test_extensions_hear_whether_the_words_are_live_or_final():
    from flash import voicehooks

    live = voicehooks._payload("words", "c", {"text": "whats the"})
    final = voicehooks._payload("words", "c", {"text": "what's the weather",
                                               "final": True})

    assert live["final"] is False and final["final"] is True  # nosec B101
    assert "final" not in voicehooks._payload(  # nosec B101
        "state", "c", {"state": "listening"})
