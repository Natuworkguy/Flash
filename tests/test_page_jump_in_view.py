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


def cut(page, start, end_mark="\n}\n"):
    i = page.index(start)
    return page[i:page.index(end_mark, i) + len(end_mark)]


def run(world, names, script):
    page = PAGE.read_text(encoding="utf-8")
    code = world + "".join(cut(page, n) for n in names) + script
    done = subprocess.run(  # nosec B603
        [node, "-"], input=code, capture_output=True, text=True,
        encoding="utf-8", errors="replace", check=True,
    )
    return json.loads(done.stdout)


# The chat's scroller and its Jump to latest button.
CHAT = """
const jump = { hidden: true, style: {} };
const $ = (sel) => (sel === "#jump" ? jump : { offsetHeight: 80 });
const document = { body: { classList: { contains: () => false } } };
let view = "chat", follow = false, bottomInSight = false;
const nearBottom = () => bottomInSight;
const placeJump = () => {};
const toBottom = () => { jump.hidden = true; };
"""


def test_jump_to_latest_stays_hidden_while_the_bottom_is_in_view():
    said = run(CHAT, ["function keepUp("], """
bottomInSight = true; keepUp(); const inView = jump.hidden;
bottomInSight = false; keepUp(); const away = jump.hidden;
bottomInSight = true; keepUp(); const back = jump.hidden;
console.log(JSON.stringify({ inView, away, back }));
""")
    assert said == {"inView": True, "away": False, "back": True}


# A Settings page with rows that need the user, each at a place in the
# scroller (top and bottom on the screen), and the arrow that finds them.
SETTINGS = """
const box = { top: 0, bottom: 600, height: 600 };
const logEl = { getBoundingClientRect: () => box };
const rows = {};
function row(top, height) { return { isConnected: true, getBoundingClientRect: () => ({ top, bottom: top + height, height }) }; }
let alerts = [];
const shownAlerts = () => alerts;
let settingsTab = "general", alertAt = 0;
const cls = new Set();
const dock = { hidden: false };
const arrow = { dataset: {}, attrs: {}, setAttribute(k, v) { this.attrs[k] = v; },
  closest: () => dock, classList: { toggle: (c, on) => (on ? cls.add(c) : cls.delete(c)) } };
const page = { classList: { contains: () => false }, querySelector: () => arrow };
const document = { querySelector: (sel) => (sel === ".page.settings" ? page : null) };
const alert = (name, tab, at, height = 50) => ({ name, tab, find: () => (at === null ? null : row(at, height)) });
"""

NAMES = [
    "function tipAlertArrow(",
    "function alertInView(",
    "function aimAlertArrow(",
]


def test_the_alert_arrow_goes_while_its_row_is_on_screen():
    said = run(SETTINGS, NAMES, """
alerts = [alert("Update", "general", 200)];
aimAlertArrow(); const inView = dock.hidden;
alerts = [alert("Update", "general", 900)];
aimAlertArrow(); const below = dock.hidden, up1 = cls.has("up");
alerts = [alert("Update", "general", -300)];
aimAlertArrow(); const above = dock.hidden, up2 = cls.has("up");
alerts = [alert("Update", "general", 580)];
aimAlertArrow(); const cut = dock.hidden;
alerts = [alert("Update", "voice", 200)];
aimAlertArrow(); const otherTab = dock.hidden;
console.log(JSON.stringify({ inView, below, up1, above, up2, cut, otherTab }));
""")
    assert said == {"inView": True, "below": False, "up1": False,
                    "above": False, "up2": True, "cut": False,
                    "otherTab": False}


def test_the_arrow_skips_a_row_already_in_view_for_the_next():
    said = run(
        SETTINGS,
        NAMES,
        """
alerts = [alert("Update", "general", 100), alert("Voice", "general", 1200)];
alertAt = 0; aimAlertArrow();
console.log(JSON.stringify({ hidden: dock.hidden, at: alertAt, tip: arrow.dataset.tip }));
""",
    )
    assert said == {"hidden": False, "at": 1, "tip": "Voice (2 of 2)"}


def test_a_row_taller_than_the_screen_counts_once_it_fills_it():
    said = run(SETTINGS, NAMES, """
alerts = [alert("Logs", "general", -100, 900)];
aimAlertArrow(); const fills = dock.hidden;
alerts = [alert("Logs", "general", 300, 900)];
aimAlertArrow(); const partly = dock.hidden;
console.log(JSON.stringify({ fills, partly }));
""")
    assert said == {"fills": True, "partly": False}
