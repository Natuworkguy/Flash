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
const dockCls = new Set();
const dock = { hidden: false, attrs: {}, setAttribute(k, v) { this.attrs[k] = v; },
  querySelector: () => arrow,
  classList: { toggle: (c, on) => (on ? dockCls.add(c) : dockCls.delete(c)), contains: (c) => dockCls.has(c) } };
// Gone from sight either way: taken out, or dropped below the bottom.
const gone = () => dock.hidden || dockCls.has("away");
const arrow = { dataset: {}, attrs: {}, setAttribute(k, v) { this.attrs[k] = v; },
  closest: () => dock, classList: { toggle: (c, on) => (on ? cls.add(c) : cls.delete(c)) } };
const page = { classList: { contains: () => false }, querySelector: () => arrow };
const document = { querySelector: (sel) => (sel === ".page.settings" ? page : null) };
const alert = (name, tab, at, height = 50) => ({ name, tab, find: () => (at === null ? null : row(at, height)) });
"""

NAMES = [
    "function alertArrowAway(",
    "function tipAlertArrow(",
    "function alertInView(",
    "function aimAlertArrow(",
]


def test_the_alert_arrow_goes_while_its_row_is_on_screen():
    said = run(SETTINGS, NAMES, """
alerts = [alert("Update", "general", 200)];
aimAlertArrow(); const inView = gone();
alerts = [alert("Update", "general", 900)];
aimAlertArrow(); const below = gone(), up1 = cls.has("up");
alerts = [alert("Update", "general", -300)];
aimAlertArrow(); const above = gone(), up2 = cls.has("up");
alerts = [alert("Update", "general", 580)];
aimAlertArrow(); const cut = gone();
alerts = [alert("Update", "voice", 200)];
aimAlertArrow(); const otherTab = gone();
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
console.log(JSON.stringify({ hidden: gone(), at: alertAt, tip: arrow.dataset.tip }));
""",
    )
    assert said == {"hidden": False, "at": 1, "tip": "Voice (2 of 2)"}


def test_a_row_taller_than_the_screen_counts_once_it_fills_it():
    said = run(SETTINGS, NAMES, """
alerts = [alert("Logs", "general", -100, 900)];
aimAlertArrow(); const fills = gone();
alerts = [alert("Logs", "general", 300, 900)];
aimAlertArrow(); const partly = gone();
console.log(JSON.stringify({ fills, partly }));
""")
    assert said == {"fills": True, "partly": False}


# While an update runs its row is drawn again with every bit of news, and
# can change size or place. The arrow has to look at the row as drawn.
UPDATING = SETTINGS + """
let info = { update: {} }, view = "settings", toldAboutUpdate = true, shownUpdated = false;
const toast = () => {}, waitForRestart = () => {};
let place = 560, tall = 90;
alerts = [{ name: "Update", tab: "general", find: () => row(place, tall) }];
const syncSettingsAlerts = () => aimAlertArrow();
// Drawn again shorter: "Updating…" in place of a longer line.
const renderUpdates = () => { tall = 40; };
"""


def test_the_arrow_looks_at_the_update_row_after_it_is_drawn_again():
    said = run(UPDATING, NAMES + ["function onUpdate("], """
aimAlertArrow(); const before = gone();
info.update = { available: true, state: "updating" };
onUpdate();
console.log(JSON.stringify({ before, after: gone() }));
""")
    assert said == {"before": False, "after": True}


# The page changes size with no scroll: rows above fold, a card shrinks,
# the window grows. Both buttons look again.
WATCHING = SETTINGS + CHAT.replace('let view = "chat"', 'let view = "settings"').replace(
    "const document = { body: { classList: { contains: () => false } } };\n", ""
).replace("const $ = ", "const $$ = ") + """
const $ = $$;
document.body = { classList: { contains: () => false } };
const messagesEl = {}, watched = [];
let fire = null;
class Watcher { constructor(cb) { fire = cb; } observe(n) { watched.push(n); } }
const frames = [];
const requestAnimationFrame = (f) => frames.push(f);
const flush = () => { while (frames.length) frames.shift()(); };
"""


def test_a_size_change_with_no_scroll_hides_what_is_now_in_view():
    said = run(WATCHING, NAMES + ["function watchScrollButtons("], """
let place = 900;
alerts = [{ name: "Update", tab: "general", find: () => row(place, 50) }];
aimAlertArrow(); const below = gone();
watchScrollButtons(Watcher);
place = 300; fire(); fire(); const queued = frames.length; flush();
const settings = gone();
view = "chat"; jump.hidden = false; bottomInSight = true; fire(); flush();
console.log(JSON.stringify({ below, queued, settings, jump: jump.hidden,
  watched: watched.length }));
""")
    assert said == {"below": False, "queued": 1, "settings": True,
                    "jump": True, "watched": 2}


def test_in_view_the_arrow_drops_away_and_comes_back_up():
    said = run(SETTINGS, NAMES, """
alerts = [alert("Update", "general", 200)];
aimAlertArrow();
const away = { kept: !dock.hidden, away: dockCls.has("away"), aria: dock.attrs["aria-hidden"], tab: arrow.tabIndex };
alerts = [alert("Update", "general", 900)];
aimAlertArrow();
const back = { kept: !dock.hidden, away: dockCls.has("away"), aria: dock.attrs["aria-hidden"], tab: arrow.tabIndex };
console.log(JSON.stringify({ away, back }));
""")
    assert said == {
        "away": {"kept": True, "away": True, "aria": "true", "tab": -1},
        "back": {"kept": True, "away": False, "aria": "false", "tab": 0},
    }


def test_the_arrow_pops_from_the_bottom_and_holds_still_for_reduced_motion():
    page = PAGE.read_text(encoding="utf-8")
    away = page[page.index(".settings-alert-dock.away .settings-alert-arrow {"):]
    away = away[:away.index("}")]
    assert "translate: 0 18px" in away and "scale: 0.4" in away
    assert "opacity: 0" in away
    calm = page[page.index("@media (prefers-reduced-motion: reduce) { .settings-alert-arrow"):]
    calm = calm[:calm.index("\n")]
    assert "transition: none" in calm and ".settings-alert-dock.away" in calm
