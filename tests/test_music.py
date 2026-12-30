# pylint: disable=C0114,C0116

import subprocess

import pytest

from flash import music, player, theme, tools, voice, web


@pytest.mark.parametrize("said, wanted", [
    ("Hey Flash, pause the music", "pause"),
    ("stop the song", "pause"),
    ("resume the music please", "resume"),
    ("play the music", "resume"),
    ("skip this", "next"),
    ("next song", "next"),
    ("turn it down a bit", "quieter"),
    ("louder", "louder"),
    ("what's the weather", ""),
    ("pause", ""),
])
def test_what_is_said_to_the_music(said, wanted):
    assert music.intent(said) == wanted


def test_pausing_the_music_is_not_pausing_voice_mode():
    heard = voice.voice_command("pause the music")
    assert "music" not in heard and not heard["pause"] and not heard["exit"]
    assert voice.voice_command("resume the music")["resume"] is False
    assert voice.voice_command("pause")["pause"] is True


def test_youtube_is_found_by_search(monkeypatch):
    class Fake:
        def videos(self, query, max_results=10):
            return [{"content": "https://vimeo.com/1", "title": "no"},
                    {"content": "https://www.youtube.com/watch?v="
                                "dQw4w9WgXcQ", "title": "The song"}]

    import ddgs

    monkeypatch.setattr(ddgs, "DDGS", Fake)
    found = music.find_youtube("the song")
    assert found == {"id": "dQw4w9WgXcQ", "title": "The song",
                     "url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ"}
    assert music.find_youtube("https://youtu.be/dQw4w9WgXcQ")["id"] == \
        "dQw4w9WgXcQ"


def test_matching_checks_title_and_requested_version(monkeypatch):
    wrong = {"content": "https://youtu.be/abcdefghijk",
             "title": "forgive me (Slowed Down)"}
    original = {"content": "https://youtu.be/abcdefghijl",
                "title": "It's Just a Burning Memory"}
    correct = {
        "content": "https://youtu.be/abcdefghijm",
        "title": "The Caretaker - It's just a burning memory (Slowed + "
                 "Reverb)",
    }
    batches = iter([[correct, wrong], [wrong, original, correct]])

    class Fake:
        def videos(self, query, max_results=10):
            return next(batches, [wrong, original])

    import ddgs

    monkeypatch.setattr(ddgs, "DDGS", Fake)
    monkeypatch.setattr(music.time, "sleep", lambda s: None)
    monkeypatch.setattr(player, "ytdlp", lambda: None)
    query = "It’s Just a Burning Memory, slowed"
    assert music.find_youtube(query)["id"] == "abcdefghijm"
    assert music.find_youtube(query)["id"] == "abcdefghijm"
    with pytest.raises(music.MusicError):
        music.find_youtube(query)


def test_it_plays_in_the_page_and_is_paused(monkeypatch):
    session = web.Session()
    session.hub = web.Hub()
    seen = []
    session.hub.publish = seen.append
    chat = session.new_chat()
    monkeypatch.setattr(theme, "_sink", lambda: web._sink(session, chat))
    monkeypatch.setattr(music, "find_youtube", lambda q: {
        "id": "abcdefghijk", "title": "Song", "url": "u"})
    said = tools.play_music("song", "youtube")
    assert said == "Playing Song in Flash's own player."
    assert session.music == {"id": "abcdefghijk", "title": "Song",
                             "playing": True}
    assert tools.play_music(action="pause") == "Paused."
    assert session.music["playing"] is False
    assert [e["action"] for e in seen if e["type"] == "music"] == [
        "play", "pause"]
    # Said by voice on a page with no player: the other page's is paused.
    web.command(session, {"name": "music", "arg": "resume"})
    assert session.music["playing"] is True
    web.command(session, {"name": "music", "arg": "stop"})
    assert session.music == {}


def test_in_the_terminal_without_mpv_it_says_how(monkeypatch):
    monkeypatch.setattr(theme, "_sink", lambda: None)
    monkeypatch.setattr(music, "find_youtube", lambda q: {
        "id": "abcdefghijk", "title": "Song", "url": "u"})
    monkeypatch.setattr(music, "terminal_can_play", lambda: False)
    assert "mpv" in tools.play_music("song", "youtube")


def test_an_app_s_music_is_paused_by_the_computer(monkeypatch):
    from flash import computer

    monkeypatch.setattr(theme, "_sink", lambda: None)
    asked = []
    monkeypatch.setattr(computer, "do",
                        lambda action, value="": asked.append(action) or "ok")
    assert tools.play_music(action="pause") == "ok"
    assert tools.play_music(action="next") == "ok"
    assert asked == ["pause", "next_track"]


def test_spotify_plays_the_song_a_search_finds(monkeypatch):
    opened, scripts = [], []
    monkeypatch.setattr(music, "_open", opened.append)
    monkeypatch.setattr(music, "_osascript", scripts.append)
    monkeypatch.setattr(music.sys, "platform", "darwin")
    monkeypatch.setattr(player, "app_installed", lambda s: True)
    monkeypatch.setattr(music, "find_spotify", lambda q: {
        "uri": "spotify:track:0123456789abcdefghijkl",
        "title": "Scenes from a Midnight Movie by Blood Cultures"})
    said = music.play_spotify("scenes from a midnight movie")
    assert said == ("Playing Scenes from a Midnight Movie by Blood Cultures "
                    "in Spotify.")
    assert "spotify:track:0123456789abcdefghijkl" in scripts[0]
    monkeypatch.setattr(music, "find_spotify", lambda q: None)
    said = music.play_spotify("blue in green")
    assert opened == ["spotify:search:blue%20in%20green"]
    assert said == ("Opened Spotify's search for 'blue in green': pick it "
                    "there.")


def test_a_spotify_link_found_by_search_is_the_track(monkeypatch):
    import sys as real_sys
    import types

    class Search:
        def text(self, *_a, **_k):
            return [{"href": "https://example.com/x", "title": "x"},
                    {"href": "https://open.spotify.com/intl-de/track/"
                             "0123456789abcdefghijkl?si=1",
                     "title": "Lights - song by Someone | Spotify"}]

    monkeypatch.setitem(real_sys.modules, "ddgs",
                        types.SimpleNamespace(DDGS=Search))
    assert music.find_spotify("lights") == {
        "uri": "spotify:track:0123456789abcdefghijkl",
        "title": "Lights by Someone"}


def test_every_service_says_what_it_can_do():
    found = music.services()
    assert [s["id"] for s in found] == list(music.SERVICES)
    for service in found:
        assert service["said"] and service["state"]
    pandora = next(s for s in found if s["id"] == "pandora")
    assert "no way for Flash to pick a song" in pandora["said"]


def test_a_service_the_person_didnt_name_is_their_own(monkeypatch):
    from flash import extensions, page_prefs

    played = []
    monkeypatch.setattr(tools, "_play_on",
                        lambda target, query, service, device:
                        played.append(service) or "ok")
    monkeypatch.setattr(tools, "_asked_player", lambda: "")
    monkeypatch.setattr(page_prefs, "read",
                        lambda: {"music-service": "youtube_music"})
    monkeypatch.setitem(extensions.turn_from, "c1", {
        "said": "Play scenes from a midnight movie by blood cultures"})
    with tools.running_as("c1"):
        tools.play_music("Scenes from a Midnight Movie", "spotify")
        extensions.turn_from["c1"]["said"] = "play it on spotify"
        tools.play_music("Scenes from a Midnight Movie", "spotify")
    assert played == ["youtube_music", "spotify"]


def test_without_the_spotify_app_it_says_so_and_uses_the_web_player(
        monkeypatch):
    opened = []
    monkeypatch.setattr(music, "_open", opened.append)
    monkeypatch.setattr(player, "app_installed",
                        lambda s: s == "apple_music")
    monkeypatch.setattr(music, "find_spotify", lambda q: {
        "uri": "spotify:track:0123456789abcdefghijkl", "title": "Lights"})
    said = music.play_spotify("lights")
    assert opened == ["https://open.spotify.com/track/0123456789abcdefghijkl"]
    assert "web player" in said
    monkeypatch.setattr(music.sys, "platform", "darwin")
    monkeypatch.setattr(player, "apps_ready", lambda: "")
    found = {s["id"]: s for s in music.services()}
    assert found["spotify"]["state"] == "No app"
    assert "a paired device can't play Tidal" in found["tidal"]["said"]


def test_a_search_that_finds_nothing_is_tried_again(monkeypatch):
    calls = []

    class Fake:
        def videos(self, query, max_results=10):
            calls.append(query)
            if len(calls) == 1:
                raise Exception("No results found.")
            return [{"content": "https://www.youtube.com/watch?v="
                                "dQw4w9WgXcQ", "title": "The song"}]

    import ddgs

    monkeypatch.setattr(ddgs, "DDGS", Fake)
    monkeypatch.setattr(music.time, "sleep", lambda s: None)
    assert music.find_youtube("The Song")["id"] == \
        "dQw4w9WgXcQ"
    assert len(calls) == 2


def test_simpler_words_then_youtube_itself(monkeypatch):
    seen = []

    class Fake:
        def videos(self, query, max_results=10):
            seen.append(query)
            raise Exception("No results found.")

    import ddgs

    monkeypatch.setattr(ddgs, "DDGS", Fake)
    monkeypatch.setattr(music.time, "sleep", lambda s: None)
    monkeypatch.setattr(player, "ytdlp", lambda: None)
    with pytest.raises(music.MusicError) as error:
        music.find_youtube("play Scenes by Hippo Campus")
    assert "YouTube search found nothing" in str(error.value)
    assert "No results found." in str(error.value)
    assert seen[-1] == "scenes youtube"

    def ran(cmd, **kw):
        return subprocess.CompletedProcess(
            cmd, 0, '{"id":"dQw4w9WgXcQ","title":"Scenes"}\n', "")

    monkeypatch.setattr(player, "ytdlp", lambda: ["yt-dlp"])
    monkeypatch.setattr(music.subprocess, "run", ran)
    assert music.find_youtube("Scenes")["title"] == "Scenes"


def test_a_failed_play_names_the_service(monkeypatch):
    def fails(*a, **k):
        raise music.MusicError("the search broke")

    monkeypatch.setattr(tools, "_play_on", fails)
    monkeypatch.setattr(music, "default_service", lambda: "youtube_music")
    assert "YouTube Music: the search broke" in tools.play_music("a song")


def test_any_casing_finds_the_same_song(monkeypatch):
    seen = []

    class Fake:
        def videos(self, query, max_results=10):
            seen.append(query)
            return [{"content": "https://www.youtube.com/watch?v="
                                "dQw4w9WgXcQ",
                     "title": "Scenes from a Midnight Movie"}]

    import ddgs

    monkeypatch.setattr(ddgs, "DDGS", Fake)
    for said in ("Scenes from a Midnight Movie", "scenes from a midnight "
                 "movie", "SCENES FROM A MIDNIGHT MOVIE"):
        assert music.find_youtube(said)["id"] == "dQw4w9WgXcQ"
    assert len(set(seen)) == 1


def test_youtube_musics_own_song_search_comes_before_every_video(
        monkeypatch):
    class Fake:
        def videos(self, query, max_results=10):
            raise Exception("No results found.")

    import ddgs

    asked = []

    def ran(cmd, **kw):
        asked.append(cmd[-1])
        return subprocess.CompletedProcess(
            cmd, 0, '{"id":"abcdefghijk","title":"Wrong track"}\n'
            '{"id":"dQw4w9WgXcQ","title":"Scenes from a Midnight Movie"}\n',
            "")

    monkeypatch.setattr(ddgs, "DDGS", Fake)
    monkeypatch.setattr(music.time, "sleep", lambda s: None)
    monkeypatch.setattr(player, "ytdlp", lambda: ["yt-dlp"])
    monkeypatch.setattr(music.subprocess, "run", ran)
    found = music.find_youtube("Scenes from a Midnight Movie")
    assert found["title"] == "Scenes from a Midnight Movie"
    assert asked == ["https://music.youtube.com/search?q=scenes%20from%20a"
                     "%20midnight%20movie#songs"]


def test_youtube_music_opens_its_own_search_when_nothing_is_picked(
        monkeypatch):
    def nothing(q):
        raise music.MusicError("YouTube search found nothing")

    opened = []
    monkeypatch.setattr(music, "find_youtube", nothing)
    monkeypatch.setattr(music, "_open", opened.append)
    said = music.play_web("youtube_music", "Scenes from a Midnight Movie")
    assert opened == ["https://music.youtube.com/search?q=Scenes%20from%20a"
                      "%20Midnight%20Movie"]
    assert "press play on it there" in said
