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

# A page that reads four sentences, each a little while long, and what it
# tells Flash of it.
WORLD = """
const told = [], began = [], heads = { out: null }, window = globalThis;
window.addEventListener = () => {};
let playing = null;
const fetch = async (path, o) => { const b = JSON.parse(o.body); told.push([b.name, b.title, b.paused]); return {}; };
const voice = { on: false }, toast = (m) => began.push("toast " + m), messagesEl = { contains: () => false };
const markPlaying = () => {}, unmarkSpoken = () => {}, markSpoken = () => {}, haveOwnVoice = async () => true;
const headLook = async () => false, headKeep = () => {}, headStays = () => false, placeNow = () => "chat:a";
const sentencesOf = () => ["One.", "Two.", "Three.", "Four."].map((text) => ({ text, range: null }));
const makeSpeech = async (text) => text;
class AudioContext { constructor() { this.destination = {}; this.state = "running"; }
  async suspend() { this.state = "suspended"; } async resume() { this.state = "running"; } async close() { this.state = "closed"; }
  createBufferSource() { const ctx = this, s = { connect() {}, start() {
    began.push(s.buffer); playing = s; let left = 6;
    const tick = () => { if (s.over) return; if (ctx.state === "running" && --left <= 0) { s.over = true; s.onended(); } else setTimeout(tick, 5); }; tick(); },
    stop() { if (!s.over) { s.over = true; setTimeout(() => s.onended(), 0); } } }; return s; } }
const wait = (ms) => new Promise((done) => setTimeout(done, ms));
const until = async (n) => { while (began.length < n) await wait(1); };
"""


def run(script):
    page = PAGE.read_text(encoding="utf-8")
    i = page.index("const reading = {")
    parts = [page[i:page.index("\n", i) + 1]]
    for name in ("function stopReading(", "function tellKeys(",
                 "async function readAloudNode("):
        i = page.index(name)
        parts.append(page[i:page.index("\n}\n", i) + 3])
    done = subprocess.run(  # nosec B603
        [node, "-"],
        input=WORLD + "".join(parts) + f"(async () => {{{script}\n"
        "console.log(JSON.stringify({ began, told, over: reading.key }));"
        "process.exit(0); })();",
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        check=True, timeout=60,
    )
    return json.loads(done.stdout)


def test_it_reads_through_and_gives_the_keys_back():
    got = run('await readAloudNode("k", {}); await wait(5);')

    assert got["began"] == ["One.", "Two.", "Three.", "Four."]
    assert got["told"][0] == ["reading-now", "One.", False]
    assert got["told"][-1] == ["reading-now", "", False]
    assert got["over"] is None


def test_a_press_holds_it_and_another_goes_on():
    got = run("""
      const read = readAloudNode("k", {}); await until(2);
      reading.act("pause"); await wait(120); const then = began.length;
      reading.act("resume"); await read; await wait(5); began.push(then);""")

    assert got["began"] == ["One.", "Two.", "Three.", "Four.", 2]
    assert ["reading-now", "One.", True] in got["told"]


def test_two_presses_skip_a_sentence_and_three_go_back():
    got = run("""
      const read = readAloudNode("k", {}); await until(1);
      reading.act("next"); await until(2); reading.act("next"); await until(3);
      reading.act("previous"); await read;""")

    assert got["began"] == ["One.", "Two.", "Three.", "Two.", "Three.",
                            "Four."]


def test_a_skip_while_held_goes_on_from_there():
    got = run("""
      const read = readAloudNode("k", {}); await until(1);
      reading.act("pause"); await wait(20); reading.act("next"); await read;""")

    assert got["began"] == ["One.", "Two.", "Three.", "Four."]


def test_stopping_while_held_ends_it():
    got = run("""
      const read = readAloudNode("k", {}); await until(1);
      reading.act("pause"); await wait(20); stopReading(); await read;
      await wait(5);""")

    assert got["began"] == ["One."]
    assert got["told"][-1] == ["reading-now", "", False]
