# ruff: noqa: E501 -- the page's own JavaScript, on lines as it has them
"""The player on the page, turned off or kept to what Flash plays."""

import json
import shutil
import subprocess  # nosec B404
from pathlib import Path

import pytest

PAGE = Path(__file__).parent.parent / "flash" / "web" / "index.html"

node = shutil.which("node")
pytestmark = pytest.mark.skipif(node is None, reason="needs node")

NAMES = ["const PLAYER_SHOWS", "const PLAYER_SAID", "function tookPlaying(",
         "async function setPlayerShows(", "function onNowPlaying("]

# Voice mode, open and listening, and what the page would draw.
WORLD = """
const drawn = [], toasts = [], asked = [];
const ownMusic = { now: {}, shows: "all", sounds: false };
const showOwnMusic = (now) => { ownMusic.now = now; drawn.push(now.title || ""); };
const toast = (text) => toasts.push(text);
let answer = {};
const command = async (name, arg) => { asked.push([name, arg]); return answer; };
const sparkCall = { on: false };
const voice = { on: true, how: "", state: "listening", turn: { finish: () => { voice.finished = true; } } };
const song = { title: "Song", paused: false };
"""


def run(script):
    page = PAGE.read_text(encoding="utf-8")
    parts = []
    for name in NAMES:
        i = page.index(name)
        ends = "\n};\n" if name == "const PLAYER_SAID" else (
            "\n" if name.startswith("const") else "\n}\n")
        parts.append(page[i:page.index(ends, i) + len(ends)])
    done = subprocess.run(  # nosec B603
        [node, "-"], input=WORLD + "".join(parts) + script,
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        check=True,
    )
    return json.loads(done.stdout)


def test_off_shows_nothing_and_voice_mode_still_waits_for_the_song():
    said = run("""
onNowPlaying({ now: {}, shows: "off", own_state: "playing" });
console.log(JSON.stringify({ drawn, shows: ownMusic.shows, why: voice.pauseFor, finished: voice.finished }));
""")
    assert said == {"drawn": [""], "shows": "off", "why": "music",
                    "finished": True}


def test_only_a_song_that_starts_pauses_voice_mode():
    said = run("""
onNowPlaying({ now: {}, shows: "off", own_state: "" });
const quiet = voice.pauseFor || "";
onNowPlaying({ now: song, shows: "own", own_state: "playing" });
const first = voice.pauseFor; voice.pauseFor = "";
onNowPlaying({ now: song, shows: "own", own_state: "playing" });
const again = voice.pauseFor;
// A Flash from before it said so: the song alone tells.
onNowPlaying({ now: {} });
onNowPlaying({ now: song });
console.log(JSON.stringify({ quiet, first, again, older: voice.pauseFor, shows: ownMusic.shows }));
""")
    assert said == {"quiet": "", "first": "music", "again": "",
                    "older": "music", "shows": "all"}


def test_turning_it_off_says_where_it_comes_back():
    said = run("""
answer = { now: {}, shows: "off", own_state: "playing" };
setPlayerShows("off").then(() => console.log(JSON.stringify({ asked, drawn, toasts })));
""")
    assert said["asked"] == [["player-shows", "off"]]
    assert said["drawn"] == [""]
    assert "Settings, Connectors, Music" in said["toasts"][0]
