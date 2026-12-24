# pylint: disable=C0114,C0116,W0212

import json

import pytest

from flash import nowplaying


@pytest.fixture(name="told", autouse=True)
def fixture_told(monkeypatch):
    told = []
    monkeypatch.setattr(nowplaying, "_tell", told.append)
    monkeypatch.setattr(nowplaying, "_music", {})
    monkeypatch.setattr(nowplaying, "_reading", {})
    return told


def press(verb, control, value=None):
    nowplaying.heard(json.dumps({"do": verb, "value": value}), control)


def test_a_reading_has_the_keys_and_the_music_gets_them_back(told):
    music, pages = [], []
    nowplaying.show({"title": "Song"})
    nowplaying.reading("p1", "A reply", asked=lambda *a: pages.append(a))
    nowplaying.show({"title": "Another song"})

    press("pause", lambda *a: music.append(a))
    nowplaying.reading("p1", "")
    press("next", lambda *a: music.append(a))

    assert pages == [("p1", "pause")] and music == [("next", 0)]
    assert [t.get("title") for t in told] == [
        "Song", "A reply", "Another song"]
    assert told[1]["spoken"] is True


def test_another_page_does_not_end_it(told):
    nowplaying.reading("p1", "A reply")
    nowplaying.reading("p2", "")

    assert nowplaying._reading["page"] == "p1" and len(told) == 1


def test_a_page_that_went_away_lets_go(monkeypatch, told):
    music = []
    nowplaying.reading("p1", "A reply")
    now = nowplaying.time.monotonic() + nowplaying.READING_SECONDS + 1
    monkeypatch.setattr(nowplaying.time, "monotonic", lambda: now)

    press("resume", lambda *a: music.append(a))
    assert not music and told[-1] == {}

    press("resume", lambda *a: music.append(a))
    assert music == [("resume", 0)]


def test_a_skip_in_one_long_recording_moves_in_it():
    music = []
    press("seek", lambda *a: music.append(a), 42.5)
    assert music == [("seek", 42.5)]
