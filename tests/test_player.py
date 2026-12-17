"""Flash's own player: music sent to Flash Bot, this computer or AirPlay."""

from __future__ import annotations

import pytest

from flash import extensions, music, page_prefs, player, tools


@pytest.fixture
def bot(monkeypatch):
    sent: list[dict] = []
    monkeypatch.setattr(player, "publish", sent.append)
    monkeypatch.setattr(player, "robots", lambda: [
        {"id": "r1", "name": "Desk Bot", "desk": True, "seen": 5,
         "ext": "bot"},
        {"id": "r2", "name": "Kitchen Bot", "desk": False, "seen": 9,
         "ext": "bot"}])
    monkeypatch.setattr(player, "ready", lambda: "")
    player._now.clear()
    yield sent
    player._now.clear()


def signals(sent):
    return [(e["signal"], e.get("to")) for e in sent]


def test_own_music_is_found_in_the_music_folder(tmp_path, monkeypatch):
    album = tmp_path / "Bowie" / "Hunky Dory"
    album.mkdir(parents=True)
    (album / "Life On Mars.mp3").write_bytes(b"x")
    (album / "notes.txt").write_text("life on mars")
    monkeypatch.setenv(player.FOLDER, str(tmp_path))
    monkeypatch.setattr(player, "_mac_library", lambda q: None)
    found = player.find("bowie life on mars")
    assert found["src"].endswith("Life On Mars.mp3")
    assert found["live"] is False
    monkeypatch.setattr(player, "ytdlp", lambda: [])
    with pytest.raises(player.PlayerError, match="yt-dlp"):
        player.find("nothing like it")


def test_it_plays_on_the_robot_with_a_key_of_its_own(bot):
    said = player.play({"title": "Song", "src": "/m/song.mp3"}, "bot",
                       "kitchen")
    assert said == "Playing Song on Kitchen Bot."
    assert signals(bot) == [("music", "r2")]
    data = bot[0]["data"]
    key = player._now["key"]
    assert data["path"] == f"/api/music/stream?k={key}&as=pcm"
    assert data["rate"] == player.RATE
    assert player.stream("wrong", "pcm") is None
    # The robot on the desk, when none is named.
    player.play({"title": "Other", "src": "/m/o.mp3"}, "bot")
    assert bot[-1]["to"] == "r1"
    with pytest.raises(player.PlayerError, match="No robot called"):
        player.play({"title": "X", "src": "/m/x.mp3"}, "bot", "garage")


def test_a_robot_spoken_to_holds_the_music_and_lets_it_go(bot):
    player.play({"title": "Song", "src": "/m/song.mp3"}, "bot", "desk")
    first = player._now["key"]
    assert player.control("hold") == "Paused."
    assert signals(bot)[-1] == ("music-stop", "r1")
    assert player.stream(first, "pcm") is None
    assert "again" in player.control("release")
    assert signals(bot)[-1] == ("music", "r1")
    assert player._now["key"] != first
    # A pause asked for while it was held stays: the robot can't undo it.
    player.control("hold")
    player.control("pause")
    assert player.control("release") == "Paused, as you asked."
    assert player.now()["paused"] is True
    player.control("resume")
    assert player.now()["paused"] is False


def test_the_stream_starts_where_it_was(bot, monkeypatch):
    started = []

    class Fake:
        stdout = None

        def __init__(self, argv, **_):
            started.append(argv)

        def kill(self):
            pass

    monkeypatch.setattr(player.shutil, "which", lambda name: "/bin/" + name)
    monkeypatch.setattr(player.subprocess, "Popen", Fake)
    player.play({"title": "Song", "src": "/m/song.mp3"}, "bot")
    player._now["offset"] = 42.0
    player._now["started"] = player.time.monotonic()
    assert player.stream(player._now["key"], "pcm") is not None
    argv = started[-1]
    assert argv[argv.index("-ss") + 1].startswith("42")
    assert "s16le" in argv and str(player.RATE) in argv
    # A radio station is live: no going back in it.
    player.play({"title": "KEXP", "src": "http://x/s", "live": True}, "bot")
    player.stream(player._now["key"], "mp3")
    assert "-ss" not in started[-1] and "mp3" in started[-1]


def test_moving_carries_on_from_the_same_place(bot, monkeypatch):
    opened = []

    class Proc:
        def __init__(self, argv, **_):
            opened.append(argv)

        def poll(self):
            return None

        def terminate(self):
            pass

    monkeypatch.setattr(player.shutil, "which",
                        lambda name: "/bin/mpv" if name == "mpv" else None)
    monkeypatch.setattr(player.subprocess, "Popen", Proc)
    player.play({"title": "Song", "src": "/m/song.mp3"}, "bot")
    player._now["started"] -= 30
    said = player.move("computer")
    assert said == "Song is playing on this computer now."
    assert signals(bot)[-1] == ("music-stop", "r1")
    assert any(a.startswith("--start=30") for a in opened[-1])
    assert player.move("bot", "kitchen").endswith("on Kitchen Bot now.")


def test_said_to_a_robot_it_plays_there(bot, monkeypatch):
    monkeypatch.setattr(tools._owner, "name", "abcd1234", raising=False)
    monkeypatch.setitem(extensions.turn_from, "abcd1234",
                        {"from": "robot", "device": "r2"})
    monkeypatch.setattr(player, "find", lambda q, s="": {
        "title": q, "src": "/m/a.mp3"})
    said = tools.play_music("a song", "youtube_music")
    assert said.startswith("Playing a song on Kitchen Bot.")
    assert "only in its own app" not in said  # YouTube plays there itself
    assert tools.play_music(action="pause") == "Paused."
    assert tools.play_music(action="stop") == "Stopped."


def test_the_default_place_is_kept_by_flash(bot, monkeypatch, tmp_path):
    monkeypatch.setattr(page_prefs, "_path", lambda: tmp_path / "p.json")
    page_prefs.put("music-out", "bot:r1")
    page_prefs.put("music-service", "pandora")
    with pytest.raises(page_prefs.PrefError):
        page_prefs.put("music-out", "the moon")
    with pytest.raises(page_prefs.PrefError):
        page_prefs.put("music-service", "gramophone")
    monkeypatch.setattr(player, "find", lambda q, s="": {
        "title": q, "src": "/m/a.mp3"})
    assert music.default_service() == "pandora"
    assert tools.play_music("tune").startswith("Playing tune on Desk Bot.")


def test_web_services_open_in_your_own_player(monkeypatch):
    opened = []
    monkeypatch.setattr(music, "_open", opened.append)
    monkeypatch.setattr(music, "find_youtube", lambda q: {
        "id": "abcdefghijk", "title": "Song", "url": "u"})
    assert music.play_web("youtube_music", "song") == \
        "Playing Song in YouTube Music."
    assert opened[-1] == "https://music.youtube.com/watch?v=abcdefghijk"
    assert "Amazon Music" in music.play_web("amazon_music", "big song")
    assert opened[-1] == "https://music.amazon.com/search/big%20song"
    music.play_web("pandora", "jazz")
    assert opened[-1] == "https://www.pandora.com/search/jazz/all"


def test_a_mac_apps_sound_plays_on_the_robot_muted_on_the_mac(
        bot, monkeypatch, tmp_path):
    monkeypatch.setattr(player, "apps_ready", lambda: "")
    monkeypatch.setattr(player, "app_installed", lambda s: True)
    monkeypatch.setattr(player, "app_pids", lambda s: [41, 42])
    helper = tmp_path / "tap"
    from flash import calltap

    monkeypatch.setattr(calltap, "build", lambda: helper)
    started: list[list] = []

    class Process:
        stdout = None

        def __init__(self, args, **_kw):
            started.append(args)

    monkeypatch.setattr(player.subprocess, "Popen", Process)
    monkeypatch.setattr(player, "_app_say", lambda s, v: None)
    found = player.from_app("tidal")
    assert found == {"title": "Tidal on this Mac", "src": "app:tidal",
                     "live": True, "app": "tidal"}
    player.play(found, "bot", "kitchen")
    assert signals(bot) == [("music", "r2")]
    assert player.stream(player._now["key"], "pcm") is not None
    assert started[-1] == [str(helper), str(player.RATE), "--only",
                           "--mute", "41", "42"]
    # It can't go to AirPlay or this computer: the app plays here itself.
    assert player.stream(player._now["key"], "mp3") is None


def test_an_app_that_isnt_open_says_so(monkeypatch):
    monkeypatch.setattr(player, "apps_ready", lambda: "")
    monkeypatch.setattr(player, "app_installed", lambda s: s != "tidal")
    with pytest.raises(player.PlayerError, match="app isn't on this Mac"):
        player.from_app("tidal")
    monkeypatch.setattr(player, "app_pids", lambda s: [])
    with pytest.raises(player.PlayerError, match="Deezer isn't open"):
        player.from_app("deezer")
    with pytest.raises(player.PlayerError, match="Flash Bot can play"):
        player.from_app("youtube")
    monkeypatch.setattr(player, "apps_ready", lambda: "needs a Mac")
    with pytest.raises(player.PlayerError, match="needs a Mac"):
        player.from_app("spotify")


def test_yt_dlp_comes_from_flashs_own_packages_when_the_computer_has_none(
        monkeypatch):
    monkeypatch.setattr(player.shutil, "which", lambda name: None)
    import importlib.util

    monkeypatch.setattr(importlib.util, "find_spec", lambda name: object())
    assert player.ytdlp() == [player.sys.executable, "-m", "yt_dlp"]
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: None)
    assert player.ytdlp() == []
    assert "yt-dlp" in player.can_play_here()


def test_a_youtube_song_skips_your_own_library(monkeypatch):
    monkeypatch.setattr(player, "_mac_library", lambda q: pytest.fail(
        "looked in the library"))
    monkeypatch.setattr(player, "_youtube", lambda q: {
        "title": "Song", "src": "https://x", "live": False})
    assert player.find("blood cultures", "youtube")["title"] == "Song"


def test_previous_starts_the_song_again(bot):
    player.play({"title": "Song", "src": "/m/song.mp3"}, "bot", "desk")
    player._now["offset"] = 80.0
    first = player._now["key"]
    player.control("previous")
    assert player._now["key"] != first
    assert player._elapsed() < 5
    player._now["live"] = True
    assert "start" in player.control("previous")


def test_youtube_music_plays_with_no_window_when_flash_can(monkeypatch):
    played, opened = [], []
    monkeypatch.setattr(player, "can_play_here", lambda: "")
    monkeypatch.setattr(player, "playing", lambda: False)
    monkeypatch.setattr(player, "find", lambda q, kind="": {
        "title": q, "src": "https://x", "kind": kind})
    monkeypatch.setattr(player, "play", lambda found, out, *a: played.append(
        (found["kind"], out)) or "Playing it.")
    monkeypatch.setattr(music, "play_web", lambda *a: opened.append(a))
    assert tools._play_on(None, "midnight", "youtube_music", "") == \
        "Playing it."
    assert played == [("youtube", "computer")] and not opened
    # Moved to Flash Bot after the browser played it: played there.
    monkeypatch.setattr(player, "can_play_here", lambda: "no yt-dlp")
    tools._play_on(None, "midnight", "youtube_music", "")
    assert opened and tools._last_web["query"] == "midnight"
