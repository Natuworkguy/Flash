# ruff: noqa: E501 -- the page's own JavaScript, on lines as it has them
"""The chat's card for an app in the simulator, and the step a long tool
is on, in the page's own code with a stand-in document."""

import json
import shutil
import subprocess  # nosec B404
from pathlib import Path

import pytest

HERE = Path(__file__).parent
PAGE = HERE.parent / "flash" / "web" / "index.html"
node = shutil.which("node")
pytestmark = pytest.mark.skipif(node is None, reason="needs node")

WORLD = """
const doc = new FakeNode("body"), messagesEl = doc;
const fileUrl = (entry) => `/f/${entry.id}`;
let current = "c1", view = "chat";
const log = [];
const browserFrames = (run) => log.filter((e) => e.run === run);
const openBrowser = () => {};
const markOpenCard = () => {};
const hostOf = (u) => u;
"""


def run(names, script):
    page = PAGE.read_text(encoding="utf-8")

    def cut(start):
        i = page.index(start)
        return page[i:page.index("\n}\n", i) + 3]

    dom = (HERE / "page_dom.js").read_text(encoding="utf-8")
    code = dom.split("module.exports")[0] + WORLD + "".join(
        cut(n) for n in names) + script
    done = subprocess.run(  # nosec B603
        [node, "-"], input=code, capture_output=True, text=True,
        encoding="utf-8", errors="replace", check=False)
    assert done.returncode == 0, done.stderr[-1500:]
    return json.loads(done.stdout)


def test_one_card_an_app_with_its_newest_screen_and_step():
    said = run(["function deviceCard(", "function browserCard(",
                "function drawBrowserFrame("], """
const frame = (id, note) => { const e = { id, run: "r", device: "iPhone 18 Pro", title: "WaterLog", url: "", note }; log.push(e); drawBrowserFrame(e); };
frame("one", "Tap Add");
frame("two", "Type Milk into Drink");
const cards = doc.children;
const card = cards[0];
console.log(JSON.stringify({ n: cards.length, cls: card.className, src: card.querySelector("img").src, name: card.querySelector(".name").textContent, meta: card.querySelector(".meta").textContent, step: card.querySelector(".step").textContent }));
""")
    assert said == {"n": 1, "cls": "block browser-card device",
                    "src": "/f/two", "name": "WaterLog",
                    "meta": "iPhone 18 Pro · 2 steps",
                    "step": "Type Milk into Drink"}


def test_the_running_tool_says_what_it_is_on_until_its_result():
    said = run(["function toolStep("], """
const card = messagesEl.appendChild(el("div", "block tool running", `<span class="label">Xcode</span><span class="summary"></span>`));
toolStep({ chat: "c1", text: "Compiling A.swift" });
toolStep({ chat: "c1", text: "Signing" });
const now = card.querySelector(".summary").textContent;
toolStep({ chat: "other", text: "Not here" });
const still = card.querySelector(".summary").textContent;
card.classList.remove("running");
toolStep({ chat: "c1", text: "Late" });
console.log(JSON.stringify({ now, still, after: card.querySelector(".summary").textContent }));
""")
    assert said == {"now": "Signing", "still": "Signing", "after": "Signing"}
