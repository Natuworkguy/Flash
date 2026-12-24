"""An ordinary video in a browser tab isn't music; a song in one is."""

import json
import os
import subprocess
import sys
import threading

import pytest

from flash import player, playing_site, system_playing, tools

VIDEO = ["https://www.youtube.com/watch?v=abc", "(3) How bridges stand - YouTube"]  # noqa: E501
SONG = ["https://music.youtube.com/watch?v=def", "Night Drive - YouTube Music"]
OTHER = ["https://songs.example.com/1", "Night Drive by Someone"]


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    for kept in ("_looks", "_asking", "_quiet"):
        monkeypatch.setattr(playing_site, kept, {})


def plays(monkeypatch, said, **more):
    """A browser on a Mac plays something and says SAID of its tabs."""

    t = {"title": "How bridges stand", "artist": "A channel", "album": "",
         "duration": 300, "position": 5, "playing": True, "pid": 42,
         "app": "A browser", "bundle": "org.example.browser", **more}
    asked = []

    def look(bundle):
        asked.append(bundle)
        if isinstance(said, Exception):
            raise said
        return said

    monkeypatch.setattr(playing_site, "_look", look)
    monkeypatch.setattr(player, "_on_mac", lambda: True)
    monkeypatch.setattr(player, "app_pids", lambda s: [])
    monkeypatch.setattr(player, "app_track", lambda s: {})
    monkeypatch.setattr(player, "_cover", lambda t, a: "")
    monkeypatch.setattr(system_playing, "now", lambda: dict(t))
    return t, asked


@pytest.mark.parametrize("address, what", [
    ("https://www.youtube.com/watch?v=1", "video"),
    ("https://m.youtube.com/watch?v=1", "video"),
    ("https://youtube.com/shorts/1", "video"),
    ("https://youtu.be/1", "video"),
    ("https://music.youtube.com/watch?v=1", "music"),
    ("https://notyoutube.com/", "other"),
    ("https://youtube.com.example.org/", "other"),
    ("about:blank", "other"), ("", "other"), ("http://[x", "other")])
def test_kind(address, what):
    assert playing_site.kind(address) == what


@pytest.mark.parametrize("title, album, tabs, music", [
    ("How bridges stand", "", [SONG, VIDEO], False),
    ("How  Bridges stand", "An album", [VIDEO], False),
    ("Night Drive", "", [SONG, VIDEO], True),
    ("Night Drive", "", [OTHER, VIDEO], True),
    # The same title on both: only the album tells.
    ("Night Drive", "", [SONG, [VIDEO[0], "Night Drive - YouTube"]], False),
    ("Night Drive", "Roads", [SONG, [VIDEO[0], "Night Drive"]], True),
    # No tab carries it.
    ("Something else", "", [VIDEO], False),
    ("Something else", "", [["https://news.example.com", "News"]], False),
    ("Something else", "", [["https://music.youtube.com/", "x"]], True),
    ("Something else", "Roads", [VIDEO], True),
    # A short title isn't found inside another word.
    ("Ridge", "Roads", [VIDEO], True),
    # A browser that can't be asked.
    ("Night Drive", "Roads", None, True),
    ("How bridges stand", "", None, False)])
def test_judge(title, album, tabs, music):
    assert playing_site.judge(title, album, tabs) is music


def test_a_video_shows_nowhere_as_music(monkeypatch):
    _, asked = plays(monkeypatch, {"browser": True, "tabs": [VIDEO, SONG]})
    assert player.outside() == {}
    assert player.outside() == {}
    assert asked == ["org.example.browser"]  # kept, not asked every look
    with pytest.raises(player.PlayerError):
        player.app_control("pause")
    monkeypatch.setattr(player, "now", lambda: {})
    said = tools._music_more("now", "", "")
    assert said == ("No music is playing. A video is: How bridges stand in "
                    "A browser.")


def test_a_song_in_a_tab_still_shows(monkeypatch):
    plays(monkeypatch, {"browser": True, "tabs": [VIDEO, SONG]},
          title="Night Drive")
    assert player.outside()["title"] == "Night Drive"
    assert player.video_elsewhere() == ""


def test_any_other_app_still_shows(monkeypatch):
    plays(monkeypatch, {"browser": False, "tabs": None}, title="Episode 4")
    assert player.outside()["title"] == "Episode 4"


def test_the_sites_own_app_is_a_video(monkeypatch):
    _, asked = plays(monkeypatch, {}, app="YouTube", album="Roads")
    assert player.outside() == {} and not asked


def test_a_browser_that_refuses(monkeypatch):
    t, asked = plays(monkeypatch, OSError("not allowed"))
    assert playing_site.is_music(t) is False
    assert playing_site.is_music({**t, "album": "Roads"}) is True
    assert len(asked) == 2


def test_a_question_nobody_answers_is_not_put_again(monkeypatch):
    t, asked = plays(monkeypatch, subprocess.TimeoutExpired("osascript", 1))
    for title in ("One", "Two", "Three"):
        assert playing_site.is_music({**t, "title": title}) is False
    assert len(asked) == 1


def test_waiting_for_the_browser_goes_by_the_album(monkeypatch):
    t, _ = plays(monkeypatch, {})
    go = threading.Event()
    done = threading.Event()

    def slow(_bundle):
        go.wait(5)
        done.set()
        return {"browser": True, "tabs": [VIDEO]}

    monkeypatch.setattr(playing_site, "_look", slow)
    monkeypatch.setattr(playing_site, "WAIT", 0.01)
    song = {**t, "album": "Roads"}
    assert playing_site.is_music(song) is True
    go.set()
    assert done.wait(5)
    for thread in threading.enumerate():
        if thread.name == "playing-site":
            thread.join(5)
    assert playing_site.is_music(song) is False


def test_the_script_is_told_the_app(monkeypatch):
    ran = []

    def run(argv, **_):
        ran.append(argv)
        return subprocess.CompletedProcess(
            argv, 0, json.dumps({"browser": True, "tabs": []}), "")

    monkeypatch.setattr(playing_site.subprocess, "run", run)
    assert playing_site._look("a.b")["browser"] is True
    assert ran[0][:3] == ["osascript", "-l", "JavaScript"]
    assert ran[0][-1] == "a.b"


@pytest.mark.skipif(sys.platform != "darwin" or not os.environ.get("CI"),
                    reason="asks a Mac with no browser open")
def test_the_script_on_a_mac():
    assert playing_site._look("com.apple.Safari")["browser"] is True
    assert playing_site._look("com.apple.TextEdit") == {
        "browser": False, "tabs": None}
