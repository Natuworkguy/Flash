# pylint: disable=C0114,C0116
# ruff: noqa: E501
"""Tools on this computer: each program's row, and the dialog asked before
one is removed."""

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

STUBS = """
let installRun = { packages: [], running: false, ok: null, lines: [] };
const installers = new Set();
let form = null, sent = null, closed = 0;
const closeForm = () => { closed++; };
function openForm(html, onSubmit) {
  form = el("form", "", html + '<div class="form-error"></div>');
  sent = onSubmit;
  return form;
}
const OLLAMA = { tool: "ollama", name: "Ollama", installed: true, version: "0.9.1", can: ["upgrade", "remove"] };
const PLAN = { can: true, name: "Ollama", path: "/usr/local/bin/ollama", from: "its own installer",
  data: "downloaded models", size: "12.3 GB", must: false, also: ["Chats need another model."] };
const settle = () => new Promise((r) => setTimeout(r, 0));
"""


def run(script: str):
    page = PAGE.read_text(encoding="utf-8")
    start = page.index("// Home Assistant beside those programs")
    end = page.index("// Teaching the wake word in the owner's voice")
    code = "\n".join([
        DOM.read_text(encoding="utf-8"), STUBS, page[start:end],
        f"(async () => {{ {script} }})().catch((e) => {{ "
        "console.log(JSON.stringify({ error: String(e && e.stack || e) }));"
        " });",
    ])
    done = subprocess.run(  # nosec B603
        [node, "-e", code], capture_output=True, text=True,
        encoding="utf-8", errors="replace", check=True,
    )
    said = json.loads(done.stdout)
    assert "error" not in said, said.get("error")
    return said


def test_remove_asks_first_and_keeps_the_models_unless_ticked():
    said = run("""
      said.answer = (name) => name === "tool-removal" ? PLAN : { packages: ["Ollama"], running: true, action: "remove", lines: [] };
      const box = toolWidget(OLLAMA, () => {});
      const buttons = box.querySelectorAll(".btn").filter((b) => !b.hidden).map((b) => b.textContent);
      await box.querySelector(".inst-remove").click(); await settle();
      const asked = said.commands.map((c) => c.name);
      const words = { title: form.querySelector("h2").textContent, sub: form.querySelector(".sub").textContent,
        tick: form.querySelector(".remove-data span").textContent, also: texts(form, "li") };
      const tick = form.querySelector('[name="data"]');
      await sent();
      const kept = said.commands[said.commands.length - 1];
      tick.checked = true; await sent();
      const wiped = said.commands[said.commands.length - 1];
      console.log(JSON.stringify({ buttons, asked, words, kept, wiped, now: box.querySelector(".inst-what").textContent }));
    """)
    assert said["buttons"] == ["Upgrade", "Remove", "Logs"]
    # Nothing is removed by the press itself.
    assert said["asked"] == ["tool-removal"]
    assert said["words"]["title"] == "Remove Ollama?"
    assert "12.3 GB" in said["words"]["tick"]
    assert said["words"]["also"] == ["Chats need another model."]
    assert said["kept"]["arg"] == "ollama remove"
    assert said["kept"]["body"]["sure"] is True
    assert not said["kept"]["body"].get("data")
    assert said["wiped"]["body"] == {"sure": True, "data": True}
    assert said["now"] == "Removing Ollama…"


def test_data_that_always_goes_needs_its_own_tick():
    said = run("""
      let got = null;
      removeTool({ ...PLAN, name: "Docker", data: "containers", must: true }, async (data) => { got = data; });
      const button = form.querySelector("[data-remove]"), tick = form.querySelector('[name="data"]');
      const before = button.disabled;
      tick.checked = true; tick.onchange();
      await sent();
      console.log(JSON.stringify({ before, after: button.disabled, got }));
    """)
    assert said == {"before": True, "after": False, "got": True}


def test_a_copy_flash_leaves_alone_only_says_why():
    said = run("""
      removeTool({ ...PLAN, can: false, why: "It is a snap." }, async () => {});
      console.log(JSON.stringify({ title: form.querySelector("h2").textContent, why: form.querySelector(".sub").textContent,
        buttons: texts(form, ".btn") }));
    """)
    assert said == {"title": "Ollama stays", "why": "It is a snap.",
                    "buttons": ["Close"]}


def test_someone_who_isnt_the_owner_gets_no_buttons():
    said = run("""
      const box = toolWidget({ ...OLLAMA, can: [] }, () => {});
      console.log(JSON.stringify(box.querySelectorAll(".btn").filter((b) => !b.hidden).map((b) => b.textContent)));
    """)
    assert said == ["Logs"]


def test_home_assistant_is_set_up_from_the_same_place():
    said = run("""
      let opened = 0;
      globalThis.setUpHome = () => { opened++; };
      const off = homeWidget({ connected: false }, () => {});
      off.querySelector(".btn").click();
      const on = homeWidget({ connected: true }, () => {});
      console.log(JSON.stringify({ opened, off: off.querySelector(".inst-what").textContent, on: on.querySelectorAll(".btn").length }));
    """)
    assert said["opened"] == 1 and said["on"] == 0
    assert "isn't set up" in said["off"]
