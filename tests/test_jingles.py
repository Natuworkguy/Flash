"""The jingle timers play: Flash's own, a sound you add, and what the
watch gets."""

import base64
import wave

import pytest

from flash import clock, jingles, page_prefs


def test_each_built_in_jingle_is_a_short_wav():
    for name in jingles.BUILT_IN:
        with wave.open(str(jingles.make(name))) as f:
            seconds = f.getnframes() / f.getframerate()
        assert 0.5 < seconds < 4


def test_the_chime_plays_unless_another_is_chosen():
    assert jingles.chosen() == "chime"
    page_prefs.put("timer-jingle", "bells")
    assert jingles.chosen() == "bells"
    assert jingles.path().name == "bells.wav"


def test_a_sound_of_your_own_stays_in_its_folder(monkeypatch):
    monkeypatch.setattr(jingles.shutil, "which", lambda _n: None)
    value = jingles.add("../../Kitchen Bell.wav", b"RIFF....WAVE")
    assert value == "own:Kitchen Bell.wav"
    assert jingles.path(value).parent == jingles.FLASH_DIR / "jingles"
    assert {"id": value, "title": "Kitchen Bell"} in jingles.choices()
    jingles.remove(value)
    assert jingles.path(value).name == "chime.wav"


def test_only_sound_files_are_taken():
    for bad in ("own:notes.txt", "own:", "trumpet", "own:../../etc/passwd"):
        with pytest.raises(ValueError):
            jingles.check(bad)
    with pytest.raises(page_prefs.PrefError):
        page_prefs.put("timer-jingle", "own:x.exe")


def test_the_watch_gets_the_audio_and_a_tag_that_changes():
    got = jingles.for_device()
    assert base64.b64decode(got["audio"])[:4] == b"RIFF"
    assert got["kind"] == "wav" and got["tag"]
    page_prefs.put("timer-jingle", "pop")
    assert jingles.for_device()["tag"] != got["tag"]


def test_a_ringing_timer_plays_the_jingle_not_a_phone_ring(monkeypatch):
    played = []
    monkeypatch.setattr(jingles, "play_once",
                        lambda value="", going=None: played.append(value)
                        or False)
    monkeypatch.setattr(clock, "ringing_now", lambda: not played)
    clock._sound = None
    clock._ring_sound()
    clock._sound.join(2)
    assert played == [""]
