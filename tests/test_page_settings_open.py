# ruff: noqa: E501
"""Settings opens, whatever one part of it runs into."""

# pylint: disable=C0114,C0115,C0116

import json
import shutil
import subprocess  # nosec B404
from pathlib import Path

import pytest

HERE = Path(__file__).parent
PAGE = HERE.parent / "flash" / "web" / "index.html"
DOM = HERE / "page_dom.js"

node = shutil.which("node")
pytestmark = pytest.mark.skipif(node is None, reason="needs node")


def run(world, names, script):
    page = PAGE.read_text(encoding="utf-8")
    parts = []
    for name in names:
        at = page.index(name)
        parts.append(page[at:page.index("\n}\n", at) + 3])
    code = "\n".join([DOM.read_text(encoding="utf-8"), "(async () => {",
                      world, *parts, script, "})();"])
    done = subprocess.run(  # nosec B603
        [node, "-"], input=code, capture_output=True, text=True,
        encoding="utf-8", errors="replace", check=False)
    assert done.returncode == 0, done.stderr[-1500:]
    return json.loads(done.stdout)


VOICES = """
const api = async () => ({});
const voiceTrainer = () => {}, toast = () => {}, showFailure = (e) => { throw e; };
const personName = (id) => id, confirmPop = async () => true;
let info = {}, team = [], me = { team: false, id: "owner", role: "owner" };
const box = document.createElement("div");
const seen = () => ({ says: box.querySelectorAll(".what span").map((n) => n.textContent)[0], buttons: box.querySelectorAll(".vp-buttons button").map((b) => b.textContent.trim()) });
"""


def test_whos_talking_opens_before_the_owners_voice_is_taught():
    # It read the team off the owner's voice, which isn't there yet: the
    # rest of Settings went with it.
    said = run(VOICES, ["function drawVoicePrint("], """
const out = {};
drawVoicePrint(box, { on: true, for: "answers", people: [] }); out.alone = seen();
drawVoicePrint(box, { on: true, for: "wake", people: [] }); out.wake = seen();
me.team = true;
drawVoicePrint(box, { on: true, for: "answers", people: [] }); out.team = seen();
drawVoicePrint(box, { on: true, for: "wake", people: [{ id: "a", owner: true, name: "Me", lines: 6, apart: 1 }] }); out.taught = seen();
console.log(JSON.stringify(out));
""")
    assert said["alone"]["says"].endswith("everyone who speaks is treated as you.")
    assert said["alone"]["buttons"] == ["Teach Flash your voice"]
    assert said["wake"]["buttons"] == ["Teach Flash your voice"]
    assert said["team"]["says"].endswith("speaks to a shared device is a visitor.")
    assert "Who gets what for those" in said["taught"]["says"]
    assert said["taught"]["buttons"] == ["Add someone", "Who am I?"]


TABS = """
let settingsTab = "general", replaceUrl = false, branchesAsked = false;
const toasts = [], drawn = [], calm = { matches: true };
const devOn = () => false, isMember = () => false, syncUrl = () => {}, drawAlertArrow = () => {}, filterSettings = () => {};
const showFailure = (e) => toasts.push(e.message);
const $ = () => ({});
const messagesEl = document.createElement("div");
const drawGeneral = () => { throw new Error("one part broke"); };
const drawUsage = () => { drawn.push("usage"); };
const drawMemory = async () => { throw new Error("no answer"); };
const drawEmail = drawUsage, drawConnectors = drawUsage, drawSecurity = drawUsage, drawPeople = drawUsage, drawDeveloper = drawUsage;
"""


def test_the_other_tabs_open_when_one_cannot():
    said = run(TABS, ["function drawSettings("], """
drawSettings();
const tabs = messagesEl.querySelector(".tabs");
const press = (tab) => tabs.onclick({ target: { closest: () => tabs.querySelectorAll("button").find((b) => b.dataset.tab === tab) } });
press("usage");
press("memory");
await new Promise((r) => setTimeout(r, 5));
console.log(JSON.stringify({ toasts, drawn, tab: settingsTab }));
""")
    assert said == {"toasts": ["one part broke", "no answer"],
                    "drawn": ["usage"], "tab": "memory"}


def test_remote_agent_setting_requires_confirmation_and_can_revoke():
    result = run("""
let mode = "off", saysYes = false, changes = [];
const location = {port: 7433}, REMEMBER_DAYS = 180;
const me = {team:false, role:"owner"};
const confirmPop = async () => saysYes;
const signOutOthers = () => {}, sayRemembering = () => {};
const renderBrowsers = async () => ({remember:false});
const drawSecrets = () => {}, drawRules = () => {}, toast = () => {};
const showFailure = err => { throw err; };
const command = async (name, value) => {
  if (name === "remote-agent-setting" && value) {
    changes.push(value); mode = value;
  }
  return {remote_agent_access:mode};
};
const box = document.createElement("div");
box.insertAdjacentHTML = (where, html) => box.appendChild(el("div", "", html));
""", ["async function drawSecurity("], """
await drawSecurity(box);
const select = box.querySelector("select");
const initial = select.value;
select.value = "terminal"; await select.onchange();
const cancelled = select.value;
saysYes = true;
select.value = "inspect"; await select.onchange();
const enabled = select.value;
select.value = "off"; await select.onchange();
console.log(JSON.stringify({initial, cancelled, enabled, changes, mode}));
""")
    assert result == {"initial": "off", "cancelled": "off",
                      "enabled": "inspect", "changes": ["inspect", "off"],
                      "mode": "off"}
