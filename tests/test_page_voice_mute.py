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
const sent = [], ended = [], VOICE_LOUD = 0.01, VOICE_RATE = 16000, VOICE_TALKING = 0.17, hasVoice = () => true;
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


# A microphone that is open and sends nothing.
MIC = """
const MIC_LATE = 3000, MIC_EMPTY = 9000, heads = { out: null };
let now = 1000; const performance = { now: () => now };
const said = []; let opened = 0;
const sparkCall = { on: false }, voiceSound = () => {}, clearInterval = () => {};
const setVoice = () => said.push(voice.mic.why);
const reopenMic = () => { opened++; voice.mic.last = voice.mic.opened = voice.mic.at = now; };
const track = { muted: false, label: "Desk" };
const voice = { on: true, muted: false, state: "listening", ctx: { state: "running" }, stream: { getAudioTracks: () => [track] },
  mic: { opened: 1000, at: 1000, sound: 0, tries: 0, last: 0, why: "", quiet: "", began: 1000, opening: false } };
const wait = (s, feed) => { for (let i = 0; i < s; i++) { now += 1000; if (feed) micHeard(feed); lookAtMic(); } };
"""


def mic(script):
    page = PAGE.read_text(encoding="utf-8")
    parts = []
    parts.append(page[page.index("const micName ="):].split("\n", 1)[0] + "\n")
    for name in ("function micHeard(", "function lookAtMic("):
        i = page.index(name)
        parts.append(page[i:page.index("\n}\n", i) + 3])
    done = subprocess.run(  # nosec B603
        [node, "-"], input=MIC + "".join(parts) + script,
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        check=True,
    )
    return json.loads(done.stdout)


def test_a_microphone_that_sends_nothing_is_opened_again_then_said():
    opened, why, after = mic("""
wait(20); const [n, why] = [opened, voice.mic.why]; micHeard(Float32Array.of(0.1));
console.log(JSON.stringify([n, why, voice.mic.why]));
""")
    assert opened >= 2 and "Desk" in why and after == ""


def test_one_that_hears_or_is_muted_is_left_alone():
    assert mic("""
wait(60, Float32Array.of(0.0001)); voice.muted = true; wait(60);
console.log(JSON.stringify([opened, said]));
""") == [0, []]


def test_a_silent_one_is_named_early_and_looked_at_again():
    early, still, opened, after = mic("""
const none = new Float32Array(8);
wait(4, none); const early = voice.mic.quiet;
wait(26, none); const [still, n] = [voice.mic.why, opened];
wait(10, none); const more = opened - n;
micHeard(Float32Array.of(0.1));
console.log(JSON.stringify([early, still, more, voice.mic.why + voice.mic.quiet]));
""")
    assert "Desk" in early and "Desk" in still
    assert opened >= 2 and after == ""
