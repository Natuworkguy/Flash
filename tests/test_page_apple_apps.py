# pylint: disable=C0114,C0115,C0116
"""Settings, Siri and Apple's apps: drawn on a Mac, nothing elsewhere."""

import json
import shutil
import subprocess  # nosec B404
from pathlib import Path

import pytest

HERE = Path(__file__).parent
PAGE = HERE.parent / "flash" / "web" / "index.html"
DOM = HERE / "page_dom.js"

node = shutil.which("node")
needs_node = pytest.mark.skipif(node is None, reason="needs node")

WORLD = r"""
let world = { mac: true, siri: { on: true, why: "", can_build: false },
  reminders: true, calendar: false,
  shortcuts: { usable: true, on: true, allowed: ["Good Night"] } };
said.answer = (name, what, body) => {
  if (what === "reminders") world.reminders = body.value === "on";
  if (what === "forget-shortcut") world.shortcuts.allowed = [];
  return world;
};
const asked = () => said.commands.map((c) => [
  c.name, c.arg || "", c.body.value || ""]);
const box = document.createElement("div");
box.isConnected = true;
document.body.appendChild(box);
const rows = () => [...box.querySelectorAll(".setting-row")].map((r) => [
  r.querySelector("b").textContent, r.getAttribute("aria-checked")]);
"""


def run(script: str):
    page = PAGE.read_text(encoding="utf-8")
    start = page.index("async function drawAppleApps(")
    end = page.index("// Flash's timers set in this computer's own clock")
    code = "\n".join([
        DOM.read_text(encoding="utf-8"), WORLD, page[start:end],
        f"(async () => {{ {script} }})();",
    ])
    done = subprocess.run(  # nosec B603
        [node, "-"], input=code, capture_output=True, text=True,
        encoding="utf-8", errors="replace", check=False,
    )
    assert not done.returncode, done.stderr
    return json.loads(done.stdout)


@needs_node
def test_each_of_apples_apps_has_its_switch_and_changes():
    said = run("""
      await drawAppleApps(box);
      const first = rows();
      box.querySelectorAll(".setting-row")[1].onclick();
      await new Promise((r) => setTimeout(r, 5));
      const then = rows();
      box.querySelector(".apple-cuts button").onclick();
      await new Promise((r) => setTimeout(r, 5));
      console.log(JSON.stringify({ first, then, asked: asked(),
        cuts: box.querySelectorAll(".apple-cuts").length }));
    """)
    assert [r[0] for r in said["first"]] == [
        "Siri", "Reminders", "Calendar", "Shortcuts"]
    assert [r[1] for r in said["first"][1:]] == ["true", "false", "true"]
    assert said["then"][1] == ["Reminders", "false"]
    assert ["siri-and-apple", "reminders", "off"] in said["asked"]
    assert ["siri-and-apple", "forget-shortcut", "Good Night"] in said["asked"]
    assert said["cuts"] == 0


@needs_node
def test_elsewhere_it_draws_nothing_and_a_failed_build_can_be_tried_again():
    said = run("""
      await drawAppleApps(box, { mac: false });
      const none = box.children.length;
      world.siri = { on: false, why: "Xcode didn't build it.",
        can_build: true };
      await drawAppleApps(box);
      console.log(JSON.stringify({ none,
        button: box.querySelector(".apple-buttons button").textContent,
        siri: box.querySelector(".what span").textContent }));
    """)
    assert said["none"] == 0 and said["button"] == "Build again"
    assert "Xcode didn't build it." in said["siri"]
