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

START = "const HEAD_NEWS ="
NAMES = ["function headLook(", "function headWorn(", "function headBack(",
         "function pressedMute(", "async function headNews(",
         "function headRoom(", "function headPlace(", "function headKeep("]

# The page in Flash's own app: what it tells the app, and what macOS says of
# the headphones.
WORLD = """
const told = [], lines = [], prefs = {}, sparkCall = { on: false }, toast = () => {}, setVoice = () => {};
const muteVoice = (off) => { voice.muted = off; }, $ = () => ({}), tapVoice = () => told.push("tapped");
let ears = true, current = "b", meeting = false;
const window = globalThis;
window.webkit = { messageHandlers: { flashHead: { postMessage: (m) => {
  told.push(m); if (m.do === "look") setTimeout(() => window.flashHead({ what: "state", worn: ears }), 1);
} } } };
const pref = (key, other) => prefs[key] ?? other;
const document = { hidden: false, hasFocus: () => true };
const voice = { on: false }, reading = { key: "" };
const chat = { id: "a", title: "Groceries", log: [], busy: false, queued: 0 };
const haveOwnVoice = async () => true, musicDuck = () => {};
class AudioContext { constructor() { this.destination = {}; }
  createBufferSource() { const s = { connect() {}, start() { setTimeout(() => s.onended(), 2); } }; return s; }
  async close() {} }
const makeSpeech = async (text) => { lines.push(text); return {}; };
const wait = (ms) => new Promise((done) => setTimeout(done, ms));
const show = (what) => { console.log(JSON.stringify(what)); process.exit(0); };
"""


def run(script):
    page = PAGE.read_text(encoding="utf-8")
    start = page.index(START)
    parts = [page[start:page.index("// Resolves to whether headphones", start)]]
    for name in NAMES:
        i = page.index(name)
        parts.append(page[i:page.index("\n}\n", i) + 3])
    i = page.index("const pressDoes =")
    parts.append(page[i:page.index("\n", i) + 1])
    i = page.index("const headStays =")
    parts.append(page[i:page.index("function headRoom(", i)])
    done = subprocess.run(  # nosec B603
        [node, "-"],
        input=WORLD + "".join(parts) + f"(async () => {{{script}}})();",
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        check=True, timeout=60,
    )
    return json.loads(done.stdout)


def test_long_work_is_told_in_the_headphones():
    done = "%s; await headNews(chat, %d); show(lines);"
    said = ["Flash is done with Groceries."]
    assert run(done % ("", 90000)) == said
    assert run(done % ("", 9000)) == []
    assert run(done % ("ears = false", 90000)) == []
    assert run(done % ("current = 'a'", 90000)) == []
    assert run(done % ("voice.on = true", 90000)) == []
    assert run(done % ("prefs['head-news'] = 'off'", 90000)) == []


def test_macos_asks_only_as_voice_mode_opens():
    assert run("""
await headNews(chat, 90000); await headLook(true);
show(told.map((m) => m.ask));
""") == [False, True]


def test_taken_out_it_stops_where_it_is_until_they_are_back_in():
    assert run("""
const did = [], ctx = { state: "running", suspend: async () => { did.push("stop"); ctx.state = "suspended"; }, resume: async () => { did.push("go on"); } };
reading.ctx = ctx;
for (const on of [true, false, false, true, true]) window.flashHead({ what: "worn", on });
show(did);
""") == ["stop", "go on"]


def test_a_press_on_the_headphones_mutes_voice_mode_alone():
    assert run("""
voice.muted = false; window.flashHead({ what: "muted", on: true }); const off = voice.muted;
voice.on = true; window.flashHead({ what: "muted", on: true });
show([off, voice.muted]);
""") == [False, True]


def test_what_a_press_does_is_picked_for_voice_mode_and_for_calls():
    assert run("""
voice.on = true; voice.muted = false; voice.state = "speaking"; prefs["press-voice"] = "interrupt";
window.flashHead({ what: "muted", on: true });
const stopped = [voice.muted, told.includes("tapped"), told.some((t) => t.do === "muted" && !t.on)];
prefs["press-voice"] = "off"; window.flashHead({ what: "muted", on: true }); const off = voice.muted;
sparkCall.on = true; prefs["press-calls"] = "off"; const calls = pressDoes(); delete prefs["press-calls"];
show([stopped, off, calls, pressDoes()]);
""") == [[False, True, True], False, "off", "mute"]


# A room as the browser's sound has it: where the voice is, and how far round
# to the right of the nose that is once the head has turned.
ROOM = """
const at = () => ({ value: 0 });
const ctx = { state: "running", listener: { forwardX: at(), forwardZ: at() }, createPanner: () => ({ positionX: at(), positionY: at(), positionZ: at() }) };
const right = (pan) => {
  const [fx, fz] = [ctx.listener.forwardX.value, ctx.listener.forwardZ.value], [x, z] = [pan.positionX.value, pan.positionZ.value];
  return Math.round(Math.atan2(x * -fz + z * fx, x * fx + z * fz) * 180 / Math.PI);
};
"""


def test_a_voice_stays_in_the_room_as_the_head_turns():
    assert run(ROOM + """
voice.on = true; voice.ctx = ctx; const seen = [];
window.flashHead({ what: "facing", left: 0, wide: true });
const flash = headPlace(ctx), spark = headPlace(ctx, 0.35);
seen.push(right(flash), right(spark));
window.flashHead({ what: "facing", left: 40, wide: true }); seen.push(right(flash), right(spark));
window.flashHead({ what: "facing", left: -40, wide: true }); seen.push(right(flash), right(spark));
show(seen);
""") == [0, 48, 40, 88, -40, 8]


def test_places_need_both_ears_and_the_switch():
    assert run("""
const seen = [];
window.flashHead({ what: "state", worn: true, wide: false }); seen.push(headStays());
window.flashHead({ what: "facing", left: 0, wide: true }); seen.push(headStays());
prefs["head-room"] = "off"; seen.push(headStays());
prefs["head-room"] = "on"; window.flashHead({ what: "worn", on: false }); seen.push(headStays());
show(seen);
""") == [False, True, False, False]


def test_the_head_is_followed_only_while_something_is_said():
    assert run("""
headKeep(); reading.ctx = {}; headKeep(); reading.ctx = null; headKeep();
voice.on = true; voice.ctx = {}; headKeep(); prefs["head-room"] = "off"; headKeep();
show(told.map((m) => m.facing));
""") == [False, True, False, True, False]


def test_head_preview_events_do_not_change_audio_or_voice():
    assert run("""
const seen = [], actions = [], ctx = {state: "running", suspend: () => { actions.push("suspend"); }};
heads.preview = {receive: (value) => seen.push(value.what)};
voice.on = true; voice.ctx = ctx; voice.muted = false;
window.flashHead({what: "preview-pose", id: "1", left: 25, pitch: 10, roll: -5});
window.flashHead({what: "preview-state", id: "1", status: "waiting"});
show([seen, heads.facing, heads.worn, voice.muted, actions, told]);
""") == [["preview-pose", "preview-state"], 0, False, False, [], []]
