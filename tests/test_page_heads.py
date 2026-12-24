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

START = "const HEAD_AGAIN ="
NAMES = ["function headLook(", "function headWait(", "function headHold(",
         "function headAnswers(", "function headTip(", "function asksYesNo(",
         "function weighty(", "function headAsk(", "async function headAsks(",
         "async function headQuestion(", "async function headFollow("]

# The page in Flash's own app: what it tells the app, and the headphones
# answering as they are told to.
WORLD = """
const told = [], answered = [], lines = [], sentOn = [], prefs = { "head-told": "3" };
let ears = true, current = "a", meeting = false, nods = [];
const window = globalThis;
window.webkit = { messageHandlers: { flashHead: { postMessage: (m) => {
  told.push(m.do);
  if (m.do === "look") setTimeout(() => window.flashHead({ what: "state", live: ears, ears, looked: true }), 1);
  if (m.do === "open") nods.forEach((answer, i) => setTimeout(() => window.flashHead({ what: "answer", id: m.id, answer }), 5 + i * 40));
} } } };
const pref = (key, other) => prefs[key] ?? other, savePref = (key, value) => { prefs[key] = value; };
const card = { contains: () => false }, document = { activeElement: null };
const messagesEl = { querySelector: () => card };
const voice = { on: false, turn: null }, reading = { key: "" };
const chat = { id: "a", title: "Groceries", log: [], busy: false, queued: 0 }, chats = new Map([["a", chat]]);
const answer = async (id, said) => { answered.push([id, said]); chat.log.push({ type: "answered", id }); };
const send = (text) => sentOn.push(text);
const haveOwnVoice = async () => true, musicDuck = () => {};
class AudioContext { constructor() { this.destination = {}; }
  createBufferSource() { const s = { connect() {}, start() { setTimeout(() => s.onended(), 2); }, stop() { s.onended(); } }; return s; }
  async close() {} }
const makeSpeech = async (text) => { lines.push(text); return {}; };
const wait = (ms) => new Promise((done) => setTimeout(done, ms));
const show = (what) => { console.log(JSON.stringify(what)); process.exit(0); };
const EGGS = { type: "ask", id: "q", question: "Send this iMessage?", say: "The message to Mom is: Also get eggs. Send it?" };
"""


def run(script):
    page = PAGE.read_text(encoding="utf-8")
    start = page.index(START)
    parts = [page[start:page.index("// Listens to the headphones", start)]]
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


def test_a_nod_allows_and_a_shake_denies():
    for said, press in (("yes", "y"), ("no", "n")):
        assert run(f"""
nods = ["{said}"]; headAsk(chat, EGGS); await wait(120);
show([answered, lines, told.includes("close")]);
""") == [[["q", press]], ["The message to Mom is: Also get eggs. Send it?"],
         True]


def test_an_unclear_nod_asks_again_and_answers_nothing():
    assert run("""
nods = ["unsure"]; headAsk(chat, EGGS); await wait(150);
show([answered, lines.slice(1)]);
""") == [[], ["Was that a yes? Nod again."]]
    # and the clear one after it does
    assert run("""
nods = ["unsure", "yes"]; headAsk(chat, EGGS); await wait(200);
show(answered);
""") == [["q", "y"]]


def test_nothing_is_read_out_or_heard_without_them():
    for off in ("ears = false;", 'prefs.heads = "off";',
                'prefs["head-read"] = "off";', "voice.on = true;",
                "window.webkit = null;"):
        assert run(f"""
{off} nods = ["yes"]; headAsk(chat, EGGS); await wait(120);
show([answered, lines, told.includes("open")]);
""") == [[], [], False]


def test_answered_on_screen_first_the_nod_is_nothing():
    assert run("""
headAsk(chat, EGGS); await wait(60);
chat.log.push({ type: "answered", id: "q" }); heads.over(""); await wait(20);
window.flashHead({ what: "answer", id: "", answer: "yes" }); await wait(20);
show([answered, heads.busy, heads.tell === null]);
""") == [[], False, True]


def test_a_nod_for_another_question_is_no_answer():
    assert run("""
const got = [], stop = headWait(true, (said) => got.push(said)), old = heads.id;
stop(); headWait(true, (said) => got.push(said));
window.flashHead({ what: "answer", id: old, answer: "yes" });
show(got);
""") == []


def test_a_question_read_aloud_takes_a_nod_as_the_reply():
    assert run("""
nods = ["yes"]; await headLook(); await headFollow("Want me to add milk?", "a");
show(sentOn);
""") == ["Yes."]
    # a chat that has gone on meanwhile isn't answered
    assert run("""
nods = ["yes"]; await headLook(); chat.busy = true;
await headFollow("Want me to add milk?", "a"); show(sentOn);
""") == []


def test_only_a_yes_or_no_question_waits_for_a_nod():
    asks = ["Got it. Should I send it?", "**Want me to add milk?**",
            "Is that right?"]
    others = ["Should I send it now or later?", "What should I say?",
              "I sent it.", "Should I send it? Tell me.", ""]
    assert run(f"show([{json.dumps(asks)}.map(asksYesNo), "
               f"{json.dumps(others)}.map(asksYesNo)]);") == [
        [True] * 3, [False] * 5]


def test_what_cannot_be_taken_back_wants_a_clear_nod():
    heavy = ["Should I send it?", "Want me to delete the old ones?",
             "Shall I pay it now?", "Should I unlock the door?"]
    light = ["Was the soup good?", "Do you want to hear more?"]
    assert run(f"show([{json.dumps(heavy)}.map(weighty), "
               f"{json.dumps(light)}.map(weighty)]);") == [
        [True] * 4, [False] * 2]
