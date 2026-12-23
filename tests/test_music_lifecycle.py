"""Music lookups must not leave an idle app running on a Mac."""

import pytest

from flash import media, music, page_prefs, player, tools, web


class FakeMusic:
    def __init__(self, monkeypatch, running=False, state="stopped"):
        self.running = running
        self.state = state
        self.launches = 0
        self.quits = 0
        self.scripts = []
        monkeypatch.setattr(player.sys, "platform", "darwin")
        monkeypatch.setattr(media, "_osa", self.script)
        monkeypatch.setattr(player, "_osa", self.script)
        monkeypatch.setattr(player, "_name_stream", lambda *a: None)
        monkeypatch.setattr(media, "ha_ready", lambda: False)
        monkeypatch.setattr(player, "publish", None)
        monkeypatch.setattr(player, "ffmpeg", lambda: "ffmpeg")

    def script(self, script):
        self.scripts.append(script)
        if script.startswith("return application id"):
            return str(self.running).lower()
        if script.startswith("if application id"):
            assert "is running then" in script
            assert "if player state is stopped then quit" in script
            if self.running and self.state == "stopped":
                self.running = False
                self.quits += 1
            return ""
        if not self.running:
            self.running = True
            self.launches += 1
        if "whose kind is computer" in script:
            return "Mac"
        if "whose kind" in script:
            return ""
        if "name of every AirPlay device" in script:
            return "Mac, Kitchen"
        if "open location" in script:
            self.state = "playing"
        if "to stop" in script:
            self.state = "stopped"
        return ""


@pytest.mark.parametrize("state", ["stopped", "paused", "playing"])
def test_settings_leaves_already_open_music_alone(monkeypatch, state):
    mac = FakeMusic(monkeypatch, running=True, state=state)
    assert {"id": "airplay:Kitchen", "label": "Kitchen (AirPlay)"} in (
        web.command(web.Session(), {"name": "music-outputs"})["outputs"])
    assert mac.running and mac.quits == 0


def test_settings_and_speaker_lookup_release_idle_music(monkeypatch):
    mac = FakeMusic(monkeypatch)
    found = web.command(web.Session(), {"name": "music-outputs"})
    assert {"id": "airplay:Kitchen", "label": "Kitchen (AirPlay)"} in (
        found["outputs"])
    assert not mac.running and mac.launches == mac.quits == 1
    assert tools._music_target("kitchen") == ("airplay", "", ["kitchen"])
    assert not mac.running and mac.launches == mac.quits == 2
    assert "Kitchen (AirPlay)" in media.speaker_names()
    assert not mac.running and mac.launches == mac.quits == 3


def test_probe_cleans_up_even_if_lookup_fails(monkeypatch):
    mac = FakeMusic(monkeypatch)

    def broken():
        mac.script('tell application "Music" to get player state')
        raise RuntimeError("discovery failed")
    monkeypatch.setattr(media, "airplay_devices", broken)
    player.outputs()
    assert not mac.running and mac.quits == 1


def test_library_lookup_closes_its_own_idle_app(monkeypatch):
    mac = FakeMusic(monkeypatch)
    assert player._mac_library("a song") is None
    assert not mac.running and mac.launches == mac.quits == 1


@pytest.mark.parametrize("already_open", [True, False])
def test_airplay_stream_stop_quits_only_music_flash_opened(
        monkeypatch, already_open):
    mac = FakeMusic(monkeypatch, running=already_open)
    player._now.clear()
    try:
        player.play({"title": "Song", "src": "/tmp/song"},  # nosec B108
                    "airplay", speakers=["Kitchen"])
        assert mac.running and mac.state == "playing"
        assert mac.quits == 0
        player.control("stop")
        assert mac.running == already_open
        assert mac.quits == (0 if already_open else 1)
    finally:
        player._now.clear()


def test_default_youtube_music_does_not_launch_music_as_fallback(monkeypatch):
    mac = FakeMusic(monkeypatch)
    monkeypatch.setattr(page_prefs, "read",
                        lambda: {"music-service": "youtube_music"})
    monkeypatch.setattr(player, "can_play_here", lambda: "")
    monkeypatch.setattr(player, "find", lambda q, s: {
        "title": q, "src": "https://example.com/song"})
    monkeypatch.setattr(player.shutil, "which", lambda n: None)
    monkeypatch.setattr(player, "ffmpeg", lambda: "")
    monkeypatch.setattr(music, "find_youtube", lambda q: {
        "title": q, "id": "abcdefghijk"})
    opened = []
    monkeypatch.setattr(music, "_open", opened.append)
    player._now.clear()
    assert tools.play_music("Song") == "Playing Song in YouTube Music."
    assert opened == ["https://music.youtube.com/watch?v=abcdefghijk"]
    assert mac.launches == 0 and not mac.running


def test_probe_preserves_playback_started_during_discovery(monkeypatch):
    mac = FakeMusic(monkeypatch)
    with media.music_probe():
        mac.script('tell application "Music" to get player state')
        mac.state = "playing"
    assert mac.running and mac.quits == 0


def test_manual_quit_is_not_undone_by_stop(monkeypatch):
    mac = FakeMusic(monkeypatch)
    player._now.clear()
    try:
        player.play({"title": "Song", "src": "/tmp/song"},  # nosec B108
                    "airplay", speakers=["Kitchen"])
        mac.running = False
        player.control("stop")
        assert not mac.running and mac.launches == 1
    finally:
        player._now.clear()
