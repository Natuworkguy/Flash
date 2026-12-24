# ruff: noqa: E501 -- the page's own JavaScript, on lines as it has them
# pylint: disable=C0114,C0116

import json
import shutil
import subprocess  # nosec B404
from pathlib import Path

import pytest

PAGE = Path(__file__).parent.parent / "flash" / "web" / "index.html"

node = shutil.which("node")
pytestmark = pytest.mark.skipif(node is None, reason="needs node")

NAMES = ["function muteVoice(", "function openMic(", "function stillMuted(",
         "function turnPcm(", "function dropTurn(", "function endLiveId(",
         "function hearChunk("]

# Voice mode, open and listening, with one turn that has begun.
WORLD = """
const sent = [], ended = [], VOICE_LOUD = 0.01, VOICE_RATE = 16000;
const api = async (path, body) => { sent.push([path, body]); return {}; };
const sparkCall = { on: false };
const track = { enabled: true };
const drawMute = () => {}, voiceSound = () => {}, showHeard = () => {}, setVoice = () => {}, endPause = () => 1;
const toVoiceRate = (samples) => Int16Array.from(samples, (x) => x * 1000);
const hearLive = () => {}, headHold = () => {}, toldMute = () => {};
const turn = { o: { loud: 0.01, pause: 1.2, patience: 8, longest: 60 }, parts: [new Int16Array(4)], heard: true, quiet: 0.3, elapsed: 1,
  sent: 1, sending: false, id: "a", partial: "open the", whole: null, finish: (pcm) => { ended.push(pcm.length); voice.turn = null; } };
const voice = { on: true, muted: false, state: "listening", missed: [], turn, ctx: { sampleRate: 48000 }, stream: { getTracks: () => [track] } };
const loud = new Float32Array(2048).fill(0.4);
"""


def run(script):
    page = PAGE.read_text(encoding="utf-8")
    parts = []
    for name in NAMES:
        i = page.index(name)
        parts.append(page[i:page.index("\n}\n", i) + 3])
    done = subprocess.run(  # nosec B603
        [node, "-"], input=WORLD + "".join(parts) + script,
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        check=True,
    )
    return json.loads(done.stdout)


def test_muted_nothing_is_heard_and_nothing_gives_up():
    said = run("""
muteVoice(true); const before = turn.elapsed;
for (let i = 0; i < 500; i++) hearChunk(loud);
console.log(JSON.stringify({ track: track.enabled, heard: turn.heard, parts: turn.parts.length, waited: turn.elapsed - before,
  ended, paths: [...new Set(sent.map(([p, b]) => `${p} ${b.muted || b.end}`))], pings: sent.filter(([p]) => p.endsWith("ready")).length }));
""")
    assert said == {
        "track": False, "heard": False, "parts": 0, "waited": 0, "ended": [],
        # The half sentence let go of, and Hey Flash kept quiet meanwhile.
        "paths": ["/api/voice/live true", "/api/voice/ready true"],
        "pings": 1,
    }


def test_a_sentence_already_over_still_goes():
    said = run("""
turn.whole = { wait: 0.4 }; muteVoice(true);
console.log(JSON.stringify(ended));
""")
    assert said == [4]


def test_on_again_it_hears_and_a_call_keeps_its_own_button():
    said = run("""
muteVoice(); muteVoice(); hearChunk(loud);
const on = [voice.muted, track.enabled, turn.heard];
sparkCall.on = true; muteVoice();
console.log(JSON.stringify([...on, voice.muted]));
""")
    assert said == [False, True, True, False]
