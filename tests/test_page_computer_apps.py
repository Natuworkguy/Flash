# pylint: disable=C0114,C0116

import json
import shutil
import subprocess  # nosec B404
from pathlib import Path

import pytest

PAGE = Path(__file__).parent.parent / "flash" / "web" / "index.html"
DOM = Path(__file__).parent / "page_dom.js"

node = shutil.which("node")
pytestmark = pytest.mark.skipif(node is None, reason="needs node")

# Flash's side: what it keeps, cleaned as agentguard cleans it.
WORLD = """
FakeNode.prototype.addEventListener = function (type, fn) {
  this[`on_${type}`] = fn;
};
FakeNode.prototype.focus = function () {};
let kept = { only: [], never: ["Mail"],
  file: "~/.config/agent-control/deny.json", file_apps: [] };
said.answer = (name, arg, body) => {
  if (name === "computer-use-apps-set") {
    for (const key of ["only", "never"]) {
      if (body[key] !== undefined) {
        kept[key] = [...new Set(body[key].map((n) => n.trim()))];
      }
    }
  }
  return { ...kept };
};
const tick = () => new Promise((r) => setTimeout(r, 0));
const list = (box, key) => box.querySelector(`[data-list="${key}"]`);
const chips = (box, key) => texts(list(box, key), ".cu-chip .name");
const click = (box, n) => box.on_click({ target: n });
"""


def run(script: str):
    page = PAGE.read_text(encoding="utf-8")
    start = page.index("// Computer Use's app lists, in Settings")
    code = "\n".join([
        DOM.read_text(encoding="utf-8"),
        WORLD,
        page[start:page.index("function drawGeneral(", start)],
        f"(async () => {{ {script} }})().catch((e) => {{ "
        "console.log(JSON.stringify({ error: String(e && e.stack || e) }));"
        " });",
    ])
    # Through stdin: on Windows a command line this long is refused.
    done = subprocess.run(  # nosec B603
        [node, "-"], input=code, capture_output=True, text=True,
        encoding="utf-8", errors="replace", check=True,
    )
    said = json.loads(done.stdout)
    assert "error" not in said, said.get("error")  # nosec B101
    return said


def test_both_lists_show_what_flash_keeps():
    said = run("""
      const box = computerAppLists();
      await tick();
      console.log(JSON.stringify({
        titles: texts(box, ".cu-list .what b"),
        only: chips(box, "only"), never: chips(box, "never"),
        fields: box.querySelectorAll(".cu-add input").length,
      }));
    """)

    assert said == {  # nosec B101
        "titles": ["Only these apps", "Never these apps"],
        "only": [], "never": ["Mail"], "fields": 2,
    }


def test_an_app_is_added_and_taken_off():
    said = run("""
      const box = computerAppLists();
      await tick();
      list(box, "only").querySelector("input").value = "Device Hub, Notes";
      click(box, list(box, "only").querySelector("[data-add]"));
      await tick(); await tick();
      const added = chips(box, "only");
      click(box, list(box, "only").querySelectorAll("[data-remove]")[1]);
      await tick(); await tick();
      console.log(JSON.stringify({ added, left: chips(box, "only"),
        never: chips(box, "never"),
        sent: said.commands.filter((c) => c.name === "computer-use-apps-set")
          .map((c) => c.body) }));
    """)

    assert said == {  # nosec B101
        "added": ["Device Hub", "Notes"], "left": ["Device Hub"],
        "never": ["Mail"],
        "sent": [{"only": ["Device Hub", "Notes"]},
                 {"only": ["Device Hub"]}],
    }


def test_enter_adds_and_nothing_typed_adds_nothing():
    said = run("""
      const box = computerAppLists();
      await tick();
      const field = list(box, "never").querySelector("input");
      box.on_keydown({ key: "Enter", target: field, preventDefault() {} });
      await tick();
      const before = said.commands.length;
      list(box, "never").querySelector("input").value = "Messages";
      box.on_keydown({ key: "Enter",
        target: list(box, "never").querySelector("input"),
        preventDefault() {} });
      await tick(); await tick();
      console.log(JSON.stringify({ before, never: chips(box, "never") }));
    """)

    assert said == {"before": 1, "never": ["Mail", "Messages"]}  # nosec


def test_the_shared_files_apps_are_named_under_them():
    said = run("""
      kept.file_apps = ["com.example.bank"];
      const box = computerAppLists();
      await tick();
      console.log(JSON.stringify(texts(box, ".cu-file")));
    """)

    assert said == [  # nosec B101
        "Also kept out, from ~/.config/agent-control/deny.json: "
        "com.example.bank."]


def test_the_lists_sit_in_computer_use_settings_and_follow_its_switch():
    page = PAGE.read_text(encoding="utf-8")
    section = page[page.index('Computer Use<span class="beta-chip">'):]
    section = section[:section.index("// The briefing, on or off")]

    assert "const appLists = computerAppLists();" in section  # nosec B101
    assert "appLists.hidden = !info.computer_use;" in section  # nosec B101
