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


REMOTE_WORLD = """
let mode = "off", saysYes = false, changes = [], prompts = [];
let failRead = false, failSave = false, saving = false, failures = [];
const location = {port: 7433}, REMEMBER_DAYS = 180;
const me = {team:false, role:"owner"};
const confirmRemoteAgentAccess = async (owner, mode) => {
  prompts.push(mode); return saysYes;
};
const signOutOthers = () => {}, sayRemembering = () => {};
const renderBrowsers = async () => ({remember:false});
const drawSecrets = () => {}, drawRules = () => {}, toast = () => {};
const showFailure = err => failures.push(err.message);
const command = async (name, value) => {
  if (name !== "remote-agent-setting") return {};
  if (value) {
    changes.push(value); mode = value;
    if (failSave) throw new Error("Lost save response");
  }
  if (failRead && !value) throw new Error("Can't verify");
  return {remote_agent_access:mode};
};
const box = document.createElement("div");
box.insertAdjacentHTML = (where, html) => box.appendChild(el("div", "", html));
const choice = mode => box.querySelector(`[data-mode="${mode}"]`);
const checked = () => box.querySelector('[role="radio"][aria-checked="true"]')?.dataset.mode || null;
const allDisabled = () => box.querySelectorAll('[role="radio"]').every(b => b.disabled);
"""


def test_remote_agent_setting_requires_confirmation_and_can_revoke():
    result = run(
        REMOTE_WORLD,
        ["async function drawSecurity(", "async function drawRemoteAgentAccess("],
        """
await drawSecurity(box);
const initial = checked();
const labels = box.querySelectorAll('[role="radio"]').map(b => b.getAttribute("aria-label"));
const noSelect = !box.querySelector("select");
await choice("terminal").onclick();
const cancelled = checked();
const beforeKeys = changes.length;
choice("off").onkeydown({key:"ArrowDown",preventDefault(){}});
const tabMoved = choice("inspect").tabIndex === 0;
const keyDidNotChange = changes.length === beforeKeys && checked() === "off";
saysYes = true;
await choice("inspect").onclick();
const enabled = checked();
await choice("off").onclick();
console.log(JSON.stringify({initial, labels, noSelect, cancelled, tabMoved, keyDidNotChange, enabled, changes, prompts:prompts.length, mode, checked:checked()}));
""")
    assert result == {
        "initial": "off", "labels": ["Off", "Inspection only",
                                     "Terminal and files"],
        "noSelect": True, "cancelled": "off", "tabMoved": True,
        "keyDidNotChange": True, "enabled": "inspect",
        "changes": ["inspect", "off"], "prompts": 2, "mode": "off",
        "checked": "off",
    }


def test_remote_agent_picker_fails_closed_and_reconciles_lost_save():
    result = run(
        REMOTE_WORLD,
        ["async function drawRemoteAgentAccess("],
        """
failRead = true;
await drawRemoteAgentAccess(box);
const unknown = {selected:checked(), disabled:allDisabled(), retry:!box.querySelector(".remote-agent-state button").hidden};
await choice("terminal").onclick();
const before = changes.length;
mode = "terminal"; failRead = false;
await box.querySelector(".remote-agent-state button").onclick();
const loaded = checked();
failSave = true; saysYes = true;
await choice("inspect").onclick();
const reconciled = checked();
// A second lost response and failed re-read: don't pretend to know.
failRead = true;
await choice("off").onclick();
console.log(JSON.stringify({unknown,before,loaded,reconciled,unknownAfter:checked(),disabledAfter:allDisabled(),changes,failures}));
""")
    assert result == {
        "unknown": {"selected": None, "disabled": True, "retry": True},
        "before": 0, "loaded": "terminal", "reconciled": "inspect",
        "unknownAfter": None, "disabledAfter": True,
        "changes": ["inspect", "off"],
        "failures": ["Can't verify", "Lost save response",
                     "Lost save response", "Can't verify"],
    }


def test_remote_agent_picker_is_owner_only():
    result = run(
        REMOTE_WORLD,
        ["async function drawSecurity(", "async function drawRemoteAgentAccess("],
        """
me.team = true; me.role = "member";
await drawSecurity(box);
console.log(JSON.stringify({picker:!!box.querySelector(".remote-agent-picker"), changes}));
""")
    assert result == {"picker": False, "changes": []}
