"""The live music video: asking for one, its song, director and file."""

import base64
import json
import shutil
import socket
import subprocess
import threading

import pytest

from flash import extensions, musicvideo, player, tools, voice

FFMPEG = shutil.which("ffmpeg")


@pytest.mark.parametrize("said, song, wish", [
    ("make a music video", "", ""),
    ("Make a music video for this", "", ""),
    ("hey flash, make me a live music video for this song!", "", ""),
    ("can you make a music video for what's playing right now?", "", ""),
    ("make a music video for Night Drive", "Night Drive", ""),
    ("play a music video of Night Drive by Someone", "Night Drive by Someone",
     ""),
    ("make a music video for this in the rain at night", "",
     "in the rain at night"),
    ("make a music video for this song, but set in the snow", "",
     "but set in the snow"),
])
def test_a_plain_ask_is_understood(said, song, wish):
    assert musicvideo.asked(said) == {"song": song, "wish": wish}


@pytest.mark.parametrize("said", [
    "", "play some music", "what is a music video?",
    "write a treatment for my band's music video, with a shot list",
    "how do I make a music video on a budget and where do I post it",
    "find the music video for this song on the web",
])
def test_other_talk_of_music_videos_is_left_to_the_model(said):
    assert musicvideo.asked(said) is None


def test_voice_mode_hears_the_ask():
    assert voice.voice_command("make a music video for this")[
        "music_video"] == {"song": "", "wish": ""}
    assert "music_video" not in voice.voice_command("what time is it")


def test_names_lose_what_uploaders_add():
    assert musicvideo.named("Someone - Night Drive (Official Video) [4K]",
                            "SomeoneVEVO") == ("Night Drive", "Someone")
    assert musicvideo.named("Night Drive", "Someone - Topic") == (
        "Night Drive", "Someone")
    assert musicvideo.clean_title("Drive (Live at the Hall)") == (
        "Drive (Live at the Hall)")


def test_the_song_is_what_plays(monkeypatch):
    monkeypatch.setattr(player, "playing", lambda: True)
    monkeypatch.setattr(player, "now", lambda: {
        "title": "Someone - Night Drive", "artist": "", "position": 12.0,
        "duration": 180.0, "paused": False, "starting": False,
        "live": False})
    monkeypatch.setattr(player, "spot", lambda: 12.34)
    monkeypatch.setattr(player, "source", lambda: "/music/night.mp3")
    got = musicvideo.source()
    assert (got["title"], got["artist"], got["how"]) == (
        "Night Drive", "Someone", "own")
    assert got["clock"]["position"] == 12.34
    # The page gets a key to the sound, never where it is.
    assert got["sound"] and "/music" not in json.dumps(got)


def test_a_song_in_another_app_is_matched_only_by_its_length(monkeypatch):
    monkeypatch.setattr(player, "find", lambda q, **k: {
        "src": "/music/x.mp3", "duration": 181.0})
    assert musicvideo.match("Night Drive", "Someone", 180)["how"] == "match"
    other = musicvideo.match("Night Drive", "Someone", 240)
    assert other == {"how": "time", "sound": ""}

    def none(q, **k):
        raise player.PlayerError("nothing found")

    monkeypatch.setattr(player, "find", none)
    assert musicvideo.match("Night Drive", "Someone", 180)["how"] == "time"


def test_nothing_playing_says_what_to_do(monkeypatch):
    monkeypatch.setattr(player, "playing", lambda: False)
    monkeypatch.setattr(player, "outside", lambda: {})
    with pytest.raises(musicvideo.FilmError, match="Play a song first"):
        musicvideo.source()


@pytest.mark.skipif(not hasattr(socket, "AF_UNIX"), reason="no unix sockets")
def test_the_player_is_asked_where_it_is(tmp_path):
    path = str(tmp_path / "s")
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(path)
    server.listen(1)

    def answer():
        link, _ = server.accept()
        link.recv(4096)
        # An event of its own first, then the answer in two pieces.
        link.sendall(b'{"event":"playback-restart"}\n{"data":61.')
        link.sendall(b'25,"request_id":7,"error":"success"}\n')
        link.close()

    threading.Thread(target=answer, daemon=True).start()
    assert player._mpv_at(path) == 61.25
    server.close()
    assert player._mpv_at(str(tmp_path / "gone")) is None


# The director -------------------------------------------------------------

NOTES = {"bpm": 104, "key": "minor", "bright": 0.3, "force": 0.6, "parts": [
    {"kind": "intro", "from": "0:00", "to": "0:09", "power": 0.2},
    {"kind": "drop", "from": "0:09", "to": "0:40", "power": 0.9}]}


def test_the_director_is_given_the_song_and_the_wish():
    asked = musicvideo.messages(
        {"title": "Night Drive", "artist": "Someone"}, NOTES,
        "in the snow", {"part": 1, "plan": {"story": "x"}})
    system, user = asked[0]["content"], asked[1]["content"]
    for place in musicvideo.PLACES:
        assert place in system
    assert "never write out or quote" in system.lower()
    assert "1: drop 0:09 to 0:40, strength 0.9" in user
    assert "in the snow" in user and "It is at part 1 now" in user


def test_a_plan_is_read_out_of_what_a_model_says():
    plan = {"story": "Away.", "lead": "coat", "junk": 1, "scenes": [
        {"part": 0, "place": "room", "look": "night", "secret": "x"},
        "not a scene"]}
    got = musicvideo.read_plan(
        "<think>{\"scenes\": 1}</think>Here it is:\n```json\n"
        + json.dumps(plan) + "\n```")
    assert got == {"story": "Away.", "lead": "coat", "scenes": [
        {"part": 0, "place": "room", "look": "night"}]}
    assert musicvideo.read_plan("I would open on a street.") == {}
    assert musicvideo.read_plan('{"scenes": "none"}') == {}


def test_a_plan_cut_off_keeps_its_finished_scenes():
    got = musicvideo.read_plan(
        '{"story": "Away.", "lead": "hat", "scenes": [{"part": 0, "place": '
        '"shore"}, {"part": 1, "place": "forest"}, {"part": 2, "pla')
    assert got["lead"] == "hat"
    assert [s["place"] for s in got["scenes"]] == ["shore", "forest"]


def test_the_model_is_asked_and_its_plan_kept():
    seen = {}

    def ask(client, model, messages, options):
        seen.update(model=model, options=options)
        return '{"scenes": [{"part": 0, "place": "field"}]}'

    got = musicvideo.direct(None, "m", {"title": "x"}, NOTES,
                            options={"o": 1}, asker=ask)
    assert got["scenes"] == [{"part": 0, "place": "field"}]
    assert seen == {"model": "m", "options": {"o": 1}}


# The tool -----------------------------------------------------------------


def test_the_tool_hands_the_film_to_the_page(monkeypatch):
    sent = []
    monkeypatch.setattr(tools, "tool_music_video",
                        lambda e: sent.append(e) or True)
    assert "opening" in tools.music_video("start", "", "in the rain")
    assert tools.music_video("change").startswith("Error")
    assert tools.music_video("dance").startswith("Error")
    assert sent == [{"action": "start", "song": "", "wish": "in the rain"}]
    monkeypatch.setattr(tools, "tool_music_video", lambda e: False)
    assert "flash --web" in tools.music_video("start")


# Places from extensions ---------------------------------------------------

RUINS = {"name": "ruins", "about": "columns", "ground": "stone",
         "looks": ["dusk"], "parts": [{"kind": "columns", "high": 9}]}


def _extension(tmp_path, places):
    (tmp_path / "flash-extension.json").write_text(json.dumps(
        {"name": "places", "film_places": places}), "utf-8")
    return tmp_path


def test_an_extension_adds_a_place(tmp_path, monkeypatch):
    ext = extensions.load(_extension(tmp_path, [RUINS]))
    assert ext.film_places[0]["name"] == "ruins"
    monkeypatch.setattr(extensions, "installed", lambda: [ext])
    assert musicvideo.places()["ruins"] == "columns"
    assert "ruins (columns)" in musicvideo.messages(
        {"title": "x"}, NOTES)[0]["content"]


@pytest.mark.parametrize("change, why", [
    ({"name": "street"}, "Flash has a place called"),
    ({"name": "Ru/ins"}, "name is"),
    ({"parts": [{"kind": "dragon"}]}, "each part's kind"),
    ({"parts": []}, "1 to 12"),
    ({"ground": "lava"}, "ground is one of"),
    ({"looks": ["sepia"]}, "looks are from"),
])
def test_a_place_that_cannot_be_filmed_is_refused(tmp_path, change, why):
    with pytest.raises(extensions.ExtensionError, match=why):
        extensions.load(_extension(tmp_path, [{**RUINS, **change}]))


# Saving -------------------------------------------------------------------


def test_names_of_files_are_safe_and_free(tmp_path):
    assert musicvideo.free_name(tmp_path, "../a/b: c?").name == "ab c.mp4"
    (tmp_path / "ab c.mp4").write_bytes(b"")
    assert musicvideo.free_name(tmp_path, "a/b: c").name == "ab c 2.mp4"
    assert musicvideo.free_name(tmp_path, "///").name == "Music video.mp4"


@pytest.fixture
def pictures(tmp_path):
    out = tmp_path / "p%d.jpg"
    subprocess.run([FFMPEG, "-loglevel", "error", "-f", "lavfi", "-i",
                    "testsrc=size=64x36:rate=12:duration=1", str(out)],
                   check=True)
    return [base64.b64encode((tmp_path / f"p{i}.jpg").read_bytes()).decode()
            for i in range(1, 13)]


@pytest.mark.skipif(not FFMPEG, reason="needs ffmpeg")
def test_a_film_is_saved_with_its_song(tmp_path, monkeypatch, pictures):
    monkeypatch.setattr(player, "ffmpeg", lambda: FFMPEG)
    song, films = tmp_path / "s.wav", tmp_path / "films"
    subprocess.run([FFMPEG, "-loglevel", "error", "-f", "lavfi", "-i",
                    "sine=440:duration=3", str(song)], check=True)
    monkeypatch.setattr(musicvideo, "folder", lambda: films)
    key = musicvideo._keep(str(song), "s")
    job = musicvideo.begin_save("Night Drive", 12, key, 1.0, 1.0)
    assert job["sound"] is True
    add = musicvideo.add_frames
    assert add({"job": job["job"], "first": 0,
                "frames": pictures[:8]}) == {"have": 8}
    with pytest.raises(musicvideo.FilmError, match="out of order"):
        add({"job": job["job"], "first": 3, "frames": pictures[8:]})
    with pytest.raises(musicvideo.FilmError, match="isn't a picture"):
        add({"job": job["job"], "first": 8, "frames": ["aGVsbG8="]})
    add({"job": job["job"], "first": 8, "frames": pictures[8:]})
    end = musicvideo.end_save(job["job"])
    assert end["frames"] == 12 and end["name"] == "Night Drive.mp4"
    assert [p.name for p in films.iterdir()] == ["Night Drive.mp4"]
    said = subprocess.run([FFMPEG, "-hide_banner", "-i", end["path"]],
                          capture_output=True, text=True, check=False).stderr
    assert "h264" in said and "aac" in said and "00:00:01.0" in said
    with pytest.raises(musicvideo.FilmError, match="no longer"):
        musicvideo.end_save(job["job"])


@pytest.mark.skipif(not FFMPEG, reason="needs ffmpeg")
def test_a_cancelled_film_leaves_nothing(tmp_path, monkeypatch, pictures):
    monkeypatch.setattr(player, "ffmpeg", lambda: FFMPEG)
    monkeypatch.setattr(musicvideo, "folder", lambda: tmp_path / "f")
    job = musicvideo.begin_save("x", 12, "", 0, 0)["job"]
    musicvideo.add_frames({"job": job, "first": 0, "frames": pictures[:2]})
    assert musicvideo.end_save(job, cancel=True) == {"cancelled": True}
    assert not list((tmp_path / "f").iterdir())


@pytest.mark.skipif(not FFMPEG, reason="needs ffmpeg")
def test_the_page_hears_the_song_from_where_it_asks(tmp_path, monkeypatch):
    monkeypatch.setattr(player, "ffmpeg", lambda: FFMPEG)
    song = tmp_path / "s.wav"
    subprocess.run([FFMPEG, "-loglevel", "error", "-f", "lavfi", "-i",
                    "sine=440:duration=2", str(song)], check=True)
    key = musicvideo._keep(str(song), "s")
    process = musicvideo.sound(key, 1.5)
    data = process.communicate(timeout=20)[0]
    assert len(data) == pytest.approx(musicvideo.RATE, abs=200)
    assert musicvideo.sound("guess") is None
