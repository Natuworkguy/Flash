"""An effect changes audio and not what's printed or sent as words."""

import array
import io
import math
import wave

from flash import humanvoice, voice


def test_voice_cues_are_hidden_and_first_cue_wins(monkeypatch):
    monkeypatch.setenv("VOICE_STYLE", "plain")
    line = "[deepvoice] [brightvoice] Testing."
    assert humanvoice.strip(line) == "Testing."
    assert voice.pitch_of(line) == -340
    assert voice.pitch_of("[brightvoice] Testing.") == 250
    assert voice.pitch_of("[normalvoice] [deepvoice] Testing.") == 0
    assert "[robotvoice]" in humanvoice.SPOKEN


def test_rendered_wav_changes_for_soft_and_robot_voices(monkeypatch):
    rate = 16_000
    original = array.array("h", (
        int(12_000 * math.sin(2 * math.pi * i / 67)) for i in range(600)
    )).tobytes()
    heard = []

    def say(_speaker, text, settings):
        heard.append((text, settings))
        yield original

    monkeypatch.setenv("VOICE_STYLE", "plain")
    monkeypatch.setattr(voice, "_load_speaker", lambda: (object(), rate))
    monkeypatch.setattr(voice, "_said", say)

    def render(label):
        wav, why, pitch = voice.synthesize_line(f"[{label}] Testing.")
        assert not why
        with wave.open(io.BytesIO(wav), "rb") as audio:
            assert audio.getframerate() == rate and audio.getnchannels() == 1
            pcm = audio.readframes(audio.getnframes())
        return array.array("h", pcm), pitch

    normal, normal_pitch = render("normalvoice")
    soft, soft_pitch = render("softvoice")
    robot, robot_pitch = render("robotvoice")
    assert [line for line, _ in heard] == ["Testing."] * 3
    assert heard[1][1]["length_scale"] > 1
    assert normal_pitch == 0 and soft_pitch < 0 and robot_pitch < 0
    assert len(robot) == len(normal) == len(soft)
    assert max(map(abs, soft)) < 0.6 * max(map(abs, normal))
    assert robot != normal and robot != soft
