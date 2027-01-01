"""Flash's own player: music sent to a paired device, this computer or
AirPlay."""

from __future__ import annotations

import pytest

from flash import extensions, music, page_prefs, player, tools


class Sent(list):
    """What the player sent to robots: its own signals, without the
    now-playing news every page hears, and its "music-state" updates."""

    def append(self, event):
        if event.get("signal") not in (None, "music-state"):
            super().append(event)


@pytest.fixture
def bot(monkeypatch):
    sent = Sent()
    monkeypatch.setattr(player, "publish", sent.append)
    monkeypatch.setattr(player, "devices", lambda: [
        {"id": "r1", "name": "Desk Bot", "desk": True, "seen": 5,
         "ext": "bot", "label": "Flash Bot"},
        {"id": "r2", "name": "Kitchen Bot", "desk": False, "seen": 9,
         "ext": "bot", "label": "Flash Bot"}])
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
    said = player.play({"title": "Song", "src": "/m/song.mp3"}, "device",
                       "kitchen")
    assert said == "Playing Song on Kitchen Bot."
    assert signals(bot) == [("music", "r2")]
    data = bot[0]["data"]
    key = player._now["key"]
    assert data["path"] == f"/api/music/stream?k={key}&as=pcm"
    assert data["rate"] == player.RATE
    assert player.stream("wrong", "pcm") is None
    # The robot on the desk, when none is named.
    player.play({"title": "Other", "src": "/m/o.mp3"}, "device")
    assert bot[-1]["to"] == "r1"
    with pytest.raises(player.PlayerError, match="Nothing called"):
        player.play({"title": "X", "src": "/m/x.mp3"}, "device", "garage")


def test_a_robot_spoken_to_holds_the_music_and_lets_it_go(bot):
    player.play({"title": "Song", "src": "/m/song.mp3"}, "device", "desk")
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
    player.play({"title": "Song", "src": "/m/song.mp3"}, "device")
    player._now["offset"] = 42.0
    player._now["started"] = player.time.monotonic()
    assert player.stream(player._now["key"], "pcm") is not None
    argv = started[-1]
    assert argv[argv.index("-ss") + 1].startswith("42")
    assert "s16le" in argv and str(player.RATE) in argv
    # A radio station is live: no going back in it.
    player.play({"title": "KEXP", "src": "http://x/s", "live": True}, "device")
    player.stream(player._now["key"], "mp3")
    assert "-ss" not in started[-1] and "mp3" in started[-1]


def test_moving_carries_on_from_the_same_place(bot, monkeypatch):
    opened = []

    class Proc:
        def __init__(self, argv, **_):
            opened.append(argv)

        def poll(self):
            return None

        def wait(self):
            player.threading.Event().wait(5)

        def terminate(self):
            pass

    monkeypatch.setattr(player, "SETTLE", 0)
    monkeypatch.setattr(player.shutil, "which",
                        lambda name: "/bin/mpv" if name == "mpv" else None)
    monkeypatch.setattr(player.subprocess, "Popen", Proc)
    player.play({"title": "Song", "src": "/m/song.mp3"}, "device")
    player.heard(player._now["key"], 30)
    said = player.move("computer")
    assert said == "Song is playing on this computer now."
    assert signals(bot)[-1] == ("music-stop", "r1")
    assert any(a.startswith("--start=30") for a in opened[-1])
    assert player.move("device", "kitchen").endswith("on Kitchen Bot now.")


def test_resume_here_brings_it_to_this_computer(bot, monkeypatch):
    opened = []

    class Proc:
        def __init__(self, argv, **_):
            opened.append(argv)

        def poll(self):
            return None

        def wait(self):
            player.threading.Event().wait(5)

        def terminate(self):
            pass

    monkeypatch.setattr(player, "SETTLE", 0)
    monkeypatch.setattr(player.shutil, "which",
                        lambda name: "/bin/mpv" if name == "mpv" else None)
    monkeypatch.setattr(player.subprocess, "Popen", Proc)
    player.play({"title": "Song", "src": "/m/song.mp3"}, "device")
    player.heard(player._now["key"], 30)
    player.control("pause")
    said = tools.play_music(action="resume", device="this machine")
    assert said == "Playing Song on this computer again."
    assert player.now()["out"] == "computer"
    assert any(a.startswith("--start=30") for a in opened[-1])
    # Already where they named: it only carries on, and says where.
    player.control("pause")
    assert tools.play_music(action="resume", device="computer") == \
        "Playing Song on this computer again."
    assert tools.play_music(action="resume") == \
        "Song is playing on this computer."


def test_said_to_a_robot_it_plays_there(bot, monkeypatch):
    monkeypatch.setattr(tools._owner, "name", "abcd1234", raising=False)
    monkeypatch.setitem(extensions.turn_from, "abcd1234",
                        {"from": "robot", "device": "r2", "paired": True})
    monkeypatch.setattr(player, "find", lambda q, s="": {
        "title": q, "src": "/m/a.mp3"})
    said = tools.play_music("a song", "youtube_music")
    assert said.startswith("Playing a song on Kitchen Bot.")
    assert "only in its own app" not in said  # YouTube plays there itself
    assert tools.play_music(action="pause") == "Paused."
    assert tools.play_music(action="stop") == "Stopped."


def test_the_default_place_is_kept_by_flash(bot, monkeypatch, tmp_path):
    monkeypatch.setattr(page_prefs, "_path", lambda: tmp_path / "p.json")
    page_prefs.put("music-out", "device:r1")
    page_prefs.put("music-service", "pandora")
    with pytest.raises(page_prefs.PrefError):
        page_prefs.put("music-out", "the moon")
    with pytest.raises(page_prefs.PrefError):
        page_prefs.put("music-service", "gramophone")
    monkeypatch.setattr(player, "find", lambda q, s="": {
        "title": q, "src": "/m/a.mp3"})
    assert music.default_service() == "pandora"
    page_prefs.put("music-service", "youtube")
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
    player.play(found, "device", "kitchen")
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
    with pytest.raises(player.PlayerError, match="A paired device can play"):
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
    player.play({"title": "Song", "src": "/m/song.mp3"}, "device", "desk")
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


def test_the_clock_waits_for_the_sound_so_moving_keeps_the_spot(
        bot, monkeypatch):
    class Fake:
        stdout = None

        def __init__(self, argv, **_):
            self.argv = argv

        def kill(self):
            pass

    monkeypatch.setattr(player.shutil, "which", lambda name: "/bin/" + name)
    monkeypatch.setattr(player.subprocess, "Popen", Fake)
    player.play({"title": "Song", "src": "/m/song.mp3", "duration": 200},
                "device")
    key = player._now["key"]
    player._now["offset"] = 50.0
    player._now["started"] -= 5  # Flash took a while to send it
    assert player._elapsed() == 50.0  # nothing heard yet: still there
    player.stream(key, "pcm")
    player.flowing(key)
    assert 49.5 < player._elapsed() < 50.5
    # The robot says it has played 12 s of what it was sent.
    player.heard("", 12)
    assert 61.5 < player._elapsed() < 62.5
    # It came back for more: on from where it got to, not the start.
    process = player.stream(key, "pcm")
    assert process.argv[process.argv.index("-ss") + 1].startswith("6")
    assert player._elapsed() == pytest.approx(player._now["offset"])
    # Another key's news changes nothing.
    player.heard("someone-else", 999)
    assert player._elapsed() < 100


def test_seek_and_next_play_in_the_same_place(bot, monkeypatch):
    player.play({"title": "One", "src": "/m/1.mp3", "id": "aaa",
                 "duration": 180}, "device", "kitchen")
    player.heard(player._now["key"], 0)
    assert player.control("seek", 95) == "One from 1:35."
    assert player._now["offset"] == 95.0
    assert player.control("seek", 999).startswith("One from 2:59")
    monkeypatch.setattr(player, "_mix", lambda v: ["aaa", "bbb", "ccc"])
    looked = []

    def youtube(link):
        looked.append(link)
        return {"title": "Two", "src": "/m/2.mp3", "id": "bbb"}

    monkeypatch.setattr(player, "_youtube", youtube)
    assert player.control("next") == "Playing Two on Kitchen Bot."
    assert looked == ["https://www.youtube.com/watch?v=bbb"]
    assert player._now["device"] == "r2"
    # Previous, right at its start, goes back to One.
    assert player.now()["has_previous"]
    player.control("previous")
    assert player._now["title"] == "One"


def test_every_page_and_the_robot_hear_what_plays(monkeypatch):
    heard = []
    monkeypatch.setattr(player, "publish", heard.append)
    monkeypatch.setattr(player, "devices", lambda: [
        {"id": "r1", "name": "Desk Bot", "desk": True, "seen": 5,
         "ext": "bot", "label": "Flash Bot"}])
    monkeypatch.setattr(player, "ready", lambda: "")
    player._now.clear()
    try:
        player.play({"title": "Song", "src": "/m/song.mp3", "artist": "Band",
                     "duration": 120, "art": "https://i/x.jpg"}, "device")
        news = [e for e in heard if e.get("type") == "now-playing"]
        assert news and news[-1]["now"]["title"] == "Song"
        assert news[-1]["now"]["artist"] == "Band"
        assert news[-1]["now"]["where"] == "Desk Bot"
        heard.clear()
        player.control("pause")
        state = [e for e in heard if e.get("signal") == "music-state"]
        assert state and state[-1]["data"]["paused"] is True
        assert state[-1]["data"]["title"] == "Song"
        assert any(e.get("type") == "now-playing" and e["now"]["paused"]
                   for e in heard)
    finally:
        player._now.clear()


def test_the_page_and_the_robot_drive_the_player(bot, tmp_path, monkeypatch):
    from flash import web

    monkeypatch.setenv("FLASH_HOME", str(tmp_path))
    player.play({"title": "One", "src": "/m/1.mp3", "duration": 180}, "device")
    session = web.Session()
    key = player._now["key"]
    player.flowing(key)
    got = web.command(session, {"name": "music-player", "arg": "seek",
                                "value": 61})
    assert got["now"]["position"] == pytest.approx(61, abs=1)
    assert got["now"]["can_seek"] is True
    # The robot says when it really started, and the clock follows it.
    web.command(session, {"name": "music", "arg": "heard", "value": 3})
    assert 2.5 < player._elapsed() - 61 < 3.5
    with pytest.raises(ValueError, match="Unknown"):
        web.command(session, {"name": "music-player", "arg": "louder"})
    assert web.command(session, {"name": "music-now"})["now"]["title"] == "One"


def test_asked_on_a_phone_it_plays_on_the_computer_and_says_where_else(
        bot, monkeypatch, tmp_path):
    monkeypatch.setattr(page_prefs, "_path", lambda: tmp_path / "p.json")
    monkeypatch.setattr(tools._owner, "name", "abcd1234", raising=False)
    monkeypatch.setitem(extensions.turn_from, "abcd1234", {
        "from": "typed", "device": "p1", "paired": True,
        "called": "Nathan's iPhone"})
    monkeypatch.setattr(player, "find", lambda q, s="": {
        "title": q, "src": "/m/a.mp3"})
    played = []
    monkeypatch.setattr(player, "play", lambda found, out, *a: played.append(
        out) or f"Playing {found['title']} on this computer.")
    said = tools.play_music("a song", "youtube")
    assert played == ["computer"]
    assert "Nathan's iPhone can't play music itself" in said
    assert "Desk Bot" in said and "Kitchen Bot" in said
    # A place set in Settings is still where it goes.
    page_prefs.put("music-out", "device:r2")
    played.clear()
    tools.play_music("a song", "youtube")
    assert played == ["device"]


def test_airplay_speakers_are_places_too(bot, monkeypatch, tmp_path):
    from flash import media

    monkeypatch.setattr(page_prefs, "_path", lambda: tmp_path / "p.json")
    monkeypatch.setattr(tools._owner, "name", "abcd1234", raising=False)
    monkeypatch.setitem(extensions.turn_from, "abcd1234", {
        "from": "typed", "device": "p1", "paired": True,
        "called": "Nathan's iPhone"})
    monkeypatch.setattr(player.sys, "platform", "darwin")
    monkeypatch.setattr(media, "on_mac", lambda: True)
    monkeypatch.setattr(media, "airplay_devices",
                        lambda: ["Bedroom Mac", "Kitchen HomePod", "QC Ultra"])
    monkeypatch.setattr(media, "music_devices", lambda kind: (
        ["Bedroom Mac"] if kind == "computer" else ["QC Ultra"]))
    assert {"id": "airplay:QC Ultra",
            "label": "QC Ultra (Bluetooth)"} in player.outputs()
    assert not any(o["id"] == "airplay:Bedroom Mac" for o in player.outputs())
    assert {"id": "airplay:Kitchen HomePod",
            "label": "Kitchen HomePod (AirPlay)"} in player.outputs()
    monkeypatch.setattr(player, "find", lambda q, s="": {
        "title": q, "src": "/m/a.mp3"})
    played = []
    monkeypatch.setattr(player, "play", lambda found, out, *a: played.append(
        (out, *a)) or f"Playing {found['title']}.")
    said = tools.play_music("a song", "youtube")
    assert "Kitchen HomePod (AirPlay)" in said
    played.clear()
    tools.play_music("a song", "youtube", device="kitchen homepod")
    assert played[0][0] == "airplay"


def test_only_devices_whose_extension_plays_music_are_places(tmp_path):
    from flash import extensions as ext

    with pytest.raises(ext.ExtensionError, match="plays_music"):
        ext._device({"label": "Lamp", "plays_music": "yes"}, "lamp")
    assert ext._device({"label": "Speaker", "plays_music": True},
                       "s").plays_music
    assert not ext._device({"label": "Watch"}, "w").plays_music


def test_a_song_that_dies_says_why(bot, monkeypatch, tmp_path):
    monkeypatch.setattr(player, "LOG", tmp_path / "player.log")

    class Dies:
        returncode = 1

        def __init__(self, argv, stderr=None, **_):
            stderr.write(b"Failed to open https://x: 403 Forbidden\n")
            stderr.flush()

        def poll(self):
            return 1

        def wait(self):
            return 1

    monkeypatch.setattr(player.shutil, "which",
                        lambda name: "/bin/mpv" if name == "mpv" else None)
    monkeypatch.setattr(player.subprocess, "Popen", Dies)
    seen = []
    monkeypatch.setattr(player, "publish", seen.append)
    with pytest.raises(player.PlayerError, match="403 Forbidden"):
        player.play({"title": "Song", "src": "https://x"}, "computer")
    assert not player.playing()
    assert any("403 Forbidden" in n.get("error", "") for n in seen)
    assert "Song: Failed to open" in (tmp_path / "player.log").read_text()


def test_it_says_starting_until_sound_is_heard(bot):
    with player._lock:
        player._now.clear()
        player._now.update(title="Song", src="/s", out="computer",
                           started=player.time.monotonic(), waiting=True,
                           key="k")
    assert player.now()["starting"] is True
    player.heard("k", 1)
    assert player.now()["starting"] is False
    player._now.clear()


def test_a_sleeping_device_is_listed_woken_and_takes_the_music(
        bot, monkeypatch):
    awake = {"r2": False}
    monkeypatch.setattr(player, "devices", lambda: [
        {"id": "r2", "name": "Kitchen Bot", "desk": False, "seen": 9,
         "ext": "bot", "label": "Robot", "awake": awake["r2"]}])
    woken = []
    monkeypatch.setattr(player, "wake", woken.append)
    monkeypatch.setattr(player, "_app_start", lambda: None)
    monkeypatch.setattr(player, "WAKE_EVERY", 0.01)
    assert {"id": "device:r2", "label": "Kitchen Bot (Asleep)",
            "asleep": True} in player.outputs()
    said = player.play({"title": "Song", "src": "/m/a.mp3"}, "device",
                       "kitchen")
    assert "Waking Kitchen Bot" in said and woken == ["r2"]
    assert player.now()["out"] == "computer"
    assert player.now()["waking"] == "Kitchen Bot"
    awake["r2"] = True
    for _ in range(200):
        if player._now.get("out") == "device":
            break
        player.time.sleep(0.01)
    assert player.now()["out"] == "device" and not player.now()["waking"]
    assert ("music", "r2") in signals(bot)


def test_a_device_that_never_wakes_is_said(bot, monkeypatch):
    monkeypatch.setattr(player, "devices", lambda: [
        {"id": "r2", "name": "Kitchen Bot", "desk": False, "seen": 9,
         "ext": "bot", "label": "Robot", "awake": False}])
    monkeypatch.setattr(player, "wake", lambda d: None)
    monkeypatch.setattr(player, "_app_start", lambda: None)
    monkeypatch.setattr(player, "WAKE_EVERY", 0.01)
    monkeypatch.setattr(player, "WAKE_WAIT", 0.05)
    news = []
    monkeypatch.setattr(player, "publish", news.append)
    player.play({"title": "Song", "src": "/m/a.mp3"}, "computer")
    assert "Waking" in player.move("device", "id:r2")
    for _ in range(100):
        if any("didn't wake up" in e.get("error", "") for e in news):
            break
        player.time.sleep(0.01)
    assert any("didn't wake up" in e.get("error", "") for e in news)
    assert player.now()["out"] == "computer"


def test_now_playing_hears_the_media_keys():
    from flash import nowplaying

    done = []
    nowplaying.heard('{"do": "pause"}', lambda v, x: done.append((v, x)))
    nowplaying.heard('{"do": "seek", "value": 61.5}',
                     lambda v, x: done.append((v, x)))
    nowplaying.heard('{"do": "rm -rf"}', lambda v, x: done.append((v, x)))
    nowplaying.heard("not json", lambda v, x: done.append((v, x)))
    assert done == [("pause", 0), ("seek", 61.5)]
    assert nowplaying.shown({}) == {}
    told = nowplaying.shown({"title": "Song", "artist": "A", "where": "x",
                             "position": 3, "duration": 200,
                             "paused": False})
    assert told["title"] == "Song" and "where" not in told


def test_a_device_holding_the_stream_is_awake():
    from flash import web

    hub = web.Hub()
    hub.device_of = lambda owner: "d1" if owner == "key1" else ""
    assert not hub.listening("d1")
    hub.subscribe("key1")
    assert hub.listening("d1") and not hub.listening("d2")


def _wait_for(check, seconds=3.0):
    import time

    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.02)
    return check()


def test_at_a_songs_end_the_next_one_plays_in_the_same_place(
        bot, monkeypatch):
    monkeypatch.setattr(player, "_following", lambda was: {
        "title": "After", "src": "/m/after.mp3", "id": "bbbbbbbbbbb",
        "artist": "Them"})
    player._history.clear()
    player.play({"title": "First", "src": "/m/first.mp3",
                 "id": "aaaaaaaaaaa"}, "device", "kitchen")
    player.finished(player._now["key"], True)
    assert _wait_for(lambda: any(e["signal"] == "music" and
                                 e["data"]["title"] == "After" for e in bot))
    assert player._now["device"] == "r2"
    music = [e for e in bot if e["signal"] == "music"]
    assert music[-1]["data"]["title"] == "After"  # the device shows it
    assert player._history[-1]["title"] == "First"


def test_a_song_can_loop_or_stop_at_its_end(bot, monkeypatch):
    monkeypatch.setattr(player, "_following", lambda was: pytest.fail(
        "looked for the next song"))
    page_prefs.put("music-after", "loop")
    player.play({"title": "Again", "src": "/m/again.mp3",
                 "id": "ccccccccccc"}, "device", "kitchen")
    key = player._now["key"]
    player.finished(key, True)
    assert _wait_for(lambda: player._now.get("key") not in (None, key))
    assert player._now["title"] == "Again"
    page_prefs.put("music-after", "stop")
    player.finished(player._now["key"], True)
    assert not player.playing()
    # A file with no mix has nothing after it, even set to next.
    page_prefs.put("music-after", "")
    player.play({"title": "File", "src": "/m/file.mp3"}, "device")
    player.finished(player._now["key"], True)
    assert not player.playing()


def test_each_place_keeps_its_own_volume(bot):
    player.play({"title": "Song", "src": "/m/song.mp3"}, "device", "kitchen")
    player.control("volume", 90)
    player.move("device", "desk")
    assert "volume" not in bot[-1]["data"]  # the desk's own level
    player.control("volume", 30)
    player.move("device", "kitchen")
    assert bot[-1]["data"]["volume"] == 90
    player.move("device", "desk")
    assert bot[-1]["data"]["volume"] == 30


def test_music_and_spotify_songs_show_and_are_controlled(monkeypatch):
    said = []
    monkeypatch.setattr(player, "_on_mac", lambda: True)
    monkeypatch.setattr(player, "app_pids",
                        lambda s: [7] if s == "spotify" else [])
    monkeypatch.setattr(player, "_cover", lambda t, a: "")

    def osa(script):
        said.append(script)
        return ("Ode\tThe Band\tTunes\t200\t12,5\tplaying\t40\t"
                "https://i.example/cover.jpg")
    monkeypatch.setattr(player, "_osa", osa)
    player._tracks.clear()
    player._now.clear()
    shown = player.outside()
    assert shown["title"] == "Ode" and shown["artist"] == "The Band"
    assert shown["app"] == "spotify" and shown["position"] == 12.5
    assert shown["art"] == "https://i.example/cover.jpg"
    assert player.app_control("pause") == "Paused Ode in Spotify."
    assert said[-1] == 'tell application "Spotify" to pause'
    player.app_control("volume", 25)
    assert said[-1].endswith("set sound volume to 25")
    # "Pause the music" with nothing of Flash's own playing: the app's.
    player._tracks.clear()
    assert tools.play_music(action="pause") == "Paused Ode in Spotify."
    assert said[-1] == 'tell application "Spotify" to pause'


def test_a_song_is_found_without_playing_it(monkeypatch):
    monkeypatch.setattr(player, "find", lambda q, s="": {
        "title": "Scenes", "artist": "Them", "src": "x", "duration": 241})
    monkeypatch.setattr(player, "play", lambda *a, **k: pytest.fail("played"))
    assert tools.play_music("scenes", action="find") == \
        "Found Scenes by Them (4:01). Nothing is playing it yet."


def test_liked_songs_play_by_a_short_name(monkeypatch):
    from flash import liked

    liked.add("Scenes from a Midnight Movie", "Gloom Ward")
    liked.add("Ode", "The Band")
    assert liked.match("midnight movie")["title"].startswith("Scenes")
    assert liked.match("scenes")["title"].startswith("Scenes")
    assert liked.match("Scenes from a Midnight Movie by Gloom Ward")
    assert liked.match("thunder road") is None
    asked = []
    monkeypatch.setattr(tools, "_play_on",
                        lambda target, query, service, device:
                        asked.append(query) or "ok")
    tools.play_music("midnight movie")
    assert asked == ["Scenes from a Midnight Movie Gloom Ward"]
    assert "2 liked" in tools.play_music(action="liked")
    liked.remove("ode")
    assert [s["title"] for s in liked.songs()] == [
        "Scenes from a Midnight Movie"]


def test_now_says_whose_song_it_is(bot, monkeypatch):
    # Flash's own, on a device.
    player.play({"title": "Song", "src": "/m/song.mp3"}, "device")
    shown = player.now()
    assert (shown["own"], shown["player"], shown["player_id"]) == (
        True, "Flash", "")
    # An app's sound sent on to a device is still that app's song.
    track = {"title": "Ode", "artist": "The Band", "album": "", "art": "",
             "duration": 200.0, "position": 1.0, "paused": False,
             "volume": 40}
    player._now["from_app"] = "spotify"
    for found in (track, {}):  # the app says its song, or doesn't
        monkeypatch.setattr(player, "app_track", lambda s, f=found: f
                            if s == "spotify" else {})
        shown = player.now()
        assert shown["out"] == "device"
        assert (shown["own"], shown["player"], shown["player_id"]) == (
            False, "Spotify", "com.spotify.client")
    player._now.clear()


def test_another_apps_song_is_never_said_to_be_flashs(monkeypatch):
    from flash import playing_site, system_playing

    monkeypatch.setattr(player, "_on_mac", lambda: True)
    monkeypatch.setattr(player, "_cover", lambda t, a: "")
    monkeypatch.setattr(player, "app_pids", lambda s: [])
    monkeypatch.setattr(playing_site, "is_music", lambda t: True)
    monkeypatch.setattr(player, "app_track", lambda s: {
        "title": "Ode", "artist": "", "album": "", "art": "",
        "duration": 200.0, "position": 1.0, "paused": False, "volume": 40}
        if s == "apple_music" else {})
    player._now.clear()
    told = []
    monkeypatch.setattr(player, "publish", told.append)
    player._announce()
    now = told[-1]["now"]
    assert now["out"] == "app" and now["own"] is False
    assert now["player"] == "Apple Music"
    assert now["player_id"] == "com.apple.Music"
    # Any other app, as the Mac names it.
    monkeypatch.setattr(player, "app_track", lambda s: {})
    monkeypatch.setattr(system_playing, "now", lambda: {
        "title": "Tune", "app": "Radio", "bundle": "org.example.radio",
        "playing": True, "pid": 9})
    now = player.outside()
    assert (now["own"], now["player"], now["player_id"]) == (
        False, "Radio", "org.example.radio")


@pytest.fixture
def showing(monkeypatch, tmp_path):
    """What the player shows, kept in a file of the test's own, with an
    app on the Mac playing a song; every look at that app is counted."""

    from flash import ai

    monkeypatch.setattr(ai, "ENV_PATH", tmp_path / ".env")
    monkeypatch.setenv(player.SHOWS_SETTING, "")
    monkeypatch.setattr(player, "_on_mac", lambda: True)
    looks = []
    monkeypatch.setattr(player, "app_track", lambda s: looks.append(s) or ({
        "title": "Ode", "artist": "", "album": "", "art": "",
        "duration": 200.0, "position": 1.0, "paused": False, "volume": 40}
        if s == "apple_music" else {}))
    return looks


def test_the_player_can_be_turned_off_and_music_still_plays(
        bot, showing, monkeypatch):
    told = []
    monkeypatch.setattr(player, "publish", told.append)
    player.play({"title": "Song", "src": "/m/song.mp3"}, "device")
    assert told[-2]["now"]["title"] == "Song"
    assert told[-2]["shows"] == "all" and told[-2]["own_state"] == "playing"
    showing.clear()
    said = player.set_shows("off")
    assert said == {"now": {}, "shows": "off", "own_state": "playing"}
    news = [e for e in told if e.get("type") == "now-playing"]
    assert news[-1]["now"] == {} and news[-1]["shows"] == "off"
    # It plays on, the device it plays on still shows it, and it stops when
    # asked to.
    assert player.playing()
    assert told[-1]["signal"] == "music-state"
    assert told[-1]["data"]["title"] == "Song"
    assert tools.play_music(action="pause") == "Paused."
    assert player.news()["own_state"] == "paused"
    assert tools.play_music(action="stop") == "Stopped."
    assert player.news() == {"now": {}, "shows": "off", "own_state": ""}
    # And no other app was looked at for any of it.
    assert not showing
    assert player.set_shows("all")["now"]["title"] == "Ode"


def test_the_player_can_show_only_what_flash_plays(bot, showing):
    player.set_shows("own")
    assert player.news() == {"now": {}, "shows": "own", "own_state": ""}
    assert not showing
    player.play({"title": "Song", "src": "/m/song.mp3"}, "device")
    assert player.news()["now"]["title"] == "Song"
    player.control("stop")
    assert player.news()["now"] == {} and not showing
    # Asked for, an app's song is still named.
    assert "Ode" in tools.play_music(action="now")
    with pytest.raises(player.PlayerError):
        player.set_shows("some")


def test_asked_in_a_chat_the_player_goes_away(bot, showing, monkeypatch):
    from flash import people

    assert "off" in tools.play_music("off", action="player")
    assert player.shows() == "off"
    monkeypatch.setattr(people, "enabled", lambda: True)
    monkeypatch.setattr(people, "is_admin", lambda: False)
    assert "Only the owner" in tools.play_music("all", action="player")
    assert player.shows() == "off"


def test_every_paired_app_hears_what_the_player_shows(
        bot, showing, tmp_path, monkeypatch):
    from flash import settings_panel, web

    monkeypatch.setattr(web.workspace, "store", lambda: tmp_path)
    session = web.Session()
    monkeypatch.setattr(player, "watch_apps", lambda: None)

    def ask(name, arg=""):
        return web.command(session, {"name": name, "arg": arg})
    assert ask("music-now")["now"]["title"] == "Ode"
    assert ask("player-shows", "off")["now"] == {}
    assert ask("music-now") == {"now": {}, "shows": "off", "own_state": ""}
    assert ask("player-shows")["shows"] == "off"
    with pytest.raises(ValueError):
        ask("player-shows", "sometimes")
    # The same setting in /settings and on the phone.
    panel = settings_panel.Panel(settings_panel._Here(session, True))
    settings_panel.apply(panel, "connectors", "connectors.player-shows",
                         "own")
    assert player.shows() == "own"
