# ruff: noqa: E501 -- the page's own JavaScript, on lines as it has them
"""Talking over Flash in voice mode: it stops where it is and listens, and
goes on from there when it was nothing."""

import json
import shutil
import subprocess  # nosec B404
from pathlib import Path

import pytest

PAGE = Path(__file__).parent.parent / "flash" / "web" / "index.html"

node = shutil.which("node")
pytestmark = pytest.mark.skipif(node is None, reason="needs node")

NAMES = ["function playSpeech(", "function holdOn(", "function holdOff(",
         "function cutReading(", "function listenForInterruptions(",
         "function echoOf(", "function hasVoice("]

WORLD = """
const VOICE_LOUD = 500 / 32768, VOICE_PAUSE = 1.2, VOICE_LONGEST = 60, VOICE_RATE = 16000, info = {}, sparkCall = { on: false };
const started = [], param = () => ({ value: 0, setValueAtTime() {}, linearRampToValueAtTime() {} });
let clock = 0;
const ctx = { get currentTime() { return clock; }, createGain: () => ({ gain: param(), connect() {} }),
  createBufferSource: () => ({ connect() {}, start(_, at) { started.push(at); }, stop() { this.onended(); } }) };
const voice = { on: true, state: "speaking", ctx, analyser: {}, bcUntil: 0 };
const placeOf = () => 0, headStays = () => false, setVoice = () => {};
const wait = (ms) => new Promise((done) => setTimeout(done, ms));
let say; const listenOnce = (o) => new Promise((done) => { say = (heard, talked = true) => { const turn = { o }; if (talked && o.talking) o.talking(turn); return new Promise((go) => setTimeout(() => { heardNext = heard; done({}); setTimeout(go, 5); }, 5)); }; });
let heardNext = null; const hear = async () => heardNext;
const show = (what) => { console.log(JSON.stringify(what)); process.exit(0); };
"""


def run(script):
    page = PAGE.read_text(encoding="utf-8")
    parts = []
    for name in NAMES:
        i = page.index(name)
        parts.append(page[i:page.index("\n}\n", i) + 3])
    done = subprocess.run(  # nosec B603
        [node, "-"],
        input=WORLD + "".join(parts) + f"(async () => {{{script}}})();",
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        check=True, timeout=60,
    )
    return json.loads(done.stdout)


def test_a_cough_holds_it_and_it_goes_on_from_there():
    started, over, cut = run("""
let over = false; playSpeech({ duration: 9 }).then(() => { over = true; });
listenForInterruptions(() => "It is sunny today"); await wait(1);
clock = 2; const said = say({ text: "" }); const held = voice.holding && !voice.source; await said;
show([started, over || !held, voice.cut || ""]);
""")
    assert started == [0, 1.65] and not over and cut == ""


@pytest.mark.parametrize("heard", [
    {"text": "okay", "nod": True}, {"text": "sunny today it is"}])
def test_a_nod_or_its_own_words_do_not_stop_it(heard):
    assert run("""
playSpeech({ duration: 9 }); listenForInterruptions(() => "It is sunny today"); await wait(1);
await say(HEARD); show([started.length, voice.cut || ""]);
""".replace("HEARD", json.dumps(heard))) == [2, ""]


def test_what_they_say_over_it_is_their_turn():
    assert run("""
let over = false; playSpeech({ duration: 9 }).then(() => { over = true; });
listenForInterruptions(() => "It is sunny today"); await wait(1);
await say({ text: "No, tomorrow" }); show([started.length, voice.cut, voice.barge, over, voice.holding]);
""") == [1, "barge", "No, tomorrow", True, False]


def test_waiting_for_the_word_it_is_not_held():
    assert run("""
info.voice_interrupt = "word"; const taken = [];
playSpeech({ duration: 9 }); listenForInterruptions(() => "It is sunny", (h) => taken.push(h.text)); await wait(1);
await say({ text: "No, tell me tomorrow" }); const first = [started.length, voice.cut || "", taken.length];
await say({ text: "interrupt", interrupt: true }); show([first, voice.cut]);
""") == [[1, "", 1], "interrupt"]


def test_a_voice_is_told_from_a_rustle():
    assert run("""
const piece = (f) => Int16Array.from({ length: 1365 }, (_, i) => f(i / 16000));
show([hasVoice(piece((t) => 3000 * Math.sin(2 * Math.PI * 150 * t))), hasVoice(piece(() => 6000 * (Math.random() - 0.5)))]);
""") == [True, False]
