"""The Automations page's block editor: a template opens as its blocks,
the library adds more, and Save sends what was built."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from flash import automations

PAGE = Path(__file__).parent.parent / "flash" / "web" / "index.html"
DOM = Path(__file__).parent / "page_dom.js"
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="needs node")


@pytest.fixture(autouse=True)
def kept(tmp_path, monkeypatch):
    monkeypatch.setattr(automations.paths, "FLASH_DIR", tmp_path / ".flash")


def run_page(script):
    page = PAGE.read_text(encoding="utf-8")
    start = page.index("// Automations: when something happens")
    end = page.index("const drawMadePage = () => toolPage(", start)
    catalog = {**automations.catalog(), "templates": automations.templates()}
    setup = DOM.read_text(encoding="utf-8") + """
const ICON = { plus: 1, x: 1, up: 1, down: 1, copy: 1, trash: 1, grip: 1,
  clock: 1, branch: 1, retry: 1, stop: 1, bolt: 1, calendar: 1 };
const logEl = { scrollTop: 0 };
let view = "automations", current = "c1";
document.addEventListener = () => {};
document.removeEventListener = () => {};
const requestAnimationFrame = (fn) => fn();
const ago = () => "just now";
const confirmPop = async () => true;
const switchTo = () => {};
const showPage = () => drawPage();
let root;
function toolPage(title, draw) {
  root = el("div", "page");
  root.appendChild(el("h1")).textContent = title;
  const body = root.appendChild(el("div", "tab-body"));
  draw(body);
}
function drawPage() { drawAutomationsPage(); }
const CATALOG = """ + json.dumps(catalog) + """;
said.answer = (name) => name === "automation-catalog" ? CATALOG
  : name === "automation-save" ? { automation: { name: "Saved" } }
  : name === "automations" ? { automations: [] } : {};
const tick = () => new Promise((r) => setTimeout(r, 0));
""" + page[start:end]
    done = subprocess.run(
        [NODE, "-e", setup + "\n(async () => {\n" + script + "\n})()"
         ".catch((e) => { console.error(e); process.exit(1); });"],
        capture_output=True, text=True, check=False,
    )
    assert done.returncode == 0, done.stderr  # nosec B101
    return json.loads(done.stdout)


def test_the_tunnel_template_opens_as_blocks_and_saves():
    found = run_page("""
const t = CATALOG.templates.find(
  (x) => x.title === "Tunnel during work hours");
autoEdit(t.automation);
await tick(); await tick();
const out = {};
out.title = root.querySelector("h1").textContent;
out.triggers = texts(root, ".auto-section .auto-block .auto-title")
  .slice(0, 2);
out.lanes = texts(root, ".auto-lane-name");
out.laneSteps = root.querySelectorAll(".auto-lane").map(
  (lane) => texts(lane, ".auto-block .auto-title"));
out.times = root.querySelectorAll("input").filter((i) => i.type === "time")
  .map((i) => i.value);
// Add a Wait at the end of the steps, from the library.
const adds = root.querySelectorAll(".auto-add");
adds.find((b) => b.textContent === "Add a step").click();
const tiles = document.body.querySelectorAll(".auto-shade .auto-tile");
out.groups = texts(document.body, ".auto-lib-group");
tiles.find((b) => b.querySelector("b").textContent === "Wait").click();
out.shadeGone = !document.body.querySelector(".auto-shade");
out.steps = autoDraft.blocks.map((b) => b.kind);
// Pick Monday and Friday on the first trigger's days.
const days = root.querySelectorAll(".auto-days")[0]
  .querySelectorAll(".auto-day");
days[1].click(); days[5].click();
out.days = autoDraft.triggers[0].with.days;
root.querySelectorAll("button").find((b) => b.textContent === "Save").click();
await tick();
const sent = said.commands.find((c) => c.name === "automation-save");
out.sent = sent.body.automation;
out.closed = autoDraft === null;
console.log(JSON.stringify(out));
""")
    assert found["title"] == "New automation"  # nosec B101
    assert found["triggers"] == ["Time of day", "Time of day"]  # nosec B101
    assert found["lanes"] == ["Then", "Otherwise"]  # nosec B101
    assert found["laneSteps"] == [["Turn the tunnel on or off"],  # nosec
                                  ["Turn the tunnel on or off"]]
    assert found["times"][:2] == ["08:00", "17:00"]  # nosec B101
    assert found["groups"][0] == "Logic"  # nosec B101
    assert found["shadeGone"]  # nosec B101
    assert found["steps"] == ["if", "wait"]  # nosec B101
    assert found["days"] == ["mon", "fri"]  # nosec B101
    sent = found["sent"]
    assert sent["name"] == "Tunnel during work hours"  # nosec B101
    assert sent["blocks"][0]["then"][0]["with"]["state"] == "on"  # nosec
    assert sent["blocks"][0]["else"][0]["with"]["state"] == "off"  # nosec
    assert found["closed"]  # nosec B101
    # What the page built is what Flash keeps.
    made = automations.save(sent)
    assert [b["kind"] for b in made["blocks"]] == ["if", "wait"]  # nosec


def test_steps_move_and_go():
    found = run_page("""
autoEdit({ name: "x", triggers: [], blocks: [
  { kind: "action", action: "notify", with: { title: "one" } },
  { kind: "action", action: "say", with: { text: "two" } },
  { kind: "stop" }] });
await tick(); await tick();
const tool = (i, tip) => root.querySelectorAll(".auto-block")[i]
  .querySelectorAll(".auto-tool").find((b) => b.dataset.tip === tip);
tool(0, "Move down").click();
const order1 = autoDraft.blocks.map((b) => b.action || b.kind);
tool(2, "Remove this step").click();
tool(0, "Duplicate").click();
console.log(JSON.stringify({ order1,
  order2: autoDraft.blocks.map((b) => b.action || b.kind) }));
""")
    assert found["order1"] == ["say", "notify", "stop"]  # nosec B101
    assert found["order2"] == ["say", "say", "notify"]  # nosec B101
