"""Dropdowns extensions put in the message box: read from the manifest,
shown on the page beside the model, and said in the terminal."""

# pylint: disable=C0116

import json
import shutil
import subprocess  # nosec B404
from pathlib import Path

import pytest

from flash import ext_ui, extensions
from flash.extensions import ExtensionError

PAGE = Path(__file__).parent.parent / "flash" / "web" / "index.html"
DOM = Path(__file__).parent / "page_dom.js"
node = shutil.which("node")
needs_node = pytest.mark.skipif(node is None, reason="needs node")

EFFORT = {"id": "effort", "label": "Effort", "type": "select",
          "options": ["model default", "low", "medium", "high"],
          "default": "model default", "help": "How hard it thinks."}


def make(folder, dropdowns, settings=None):
    folder.mkdir(parents=True, exist_ok=True)
    manifest = {"name": "think", "settings": settings or [EFFORT],
                "ui": {"dropdowns": dropdowns}}
    (folder / extensions.MANIFEST).write_text(json.dumps(manifest),
                                              encoding="utf-8")
    return folder


SLIDER = {"setting": "effort", "icon": "gauge", "style": "slider",
          "apart": ["model default"], "when_model": "@think/",
          "labels": {"model default": "Default", "high": "High"},
          "about": {"low": "Quick answers."}}


def test_a_dropdown_is_one_of_its_select_settings(tmp_path):
    ext = extensions.load(make(tmp_path / "t", [SLIDER]))

    (drop,) = ext.ui.dropdowns
    assert drop.setting == "effort" and drop.label == "Effort"
    assert drop.style == "slider" and drop.apart == ["model default"]
    assert "dropdowns in the message box: Effort" in "\n".join(
        ext.contents())
    page = ext.ui.summary("think", {"effort": "high"})["dropdowns"][0]
    assert page["value"] == "high" and page["when_model"] == "@think/"
    assert page["help"] == "How hard it thinks."
    assert page["options"][0] == {"value": "model default",
                                  "label": "Default", "about": "",
                                  "apart": True}
    assert page["options"][1] == {"value": "low", "label": "low",
                                  "about": "Quick answers."}
    # Not set yet: what the setting starts as.
    assert ext.ui.summary("think")["dropdowns"][0]["value"] == \
        "model default"


@pytest.mark.parametrize("drop, why", [
    ({"setting": "nope"}, "select"),
    ({"setting": "effort", "style": "wheel"}, "style"),
    ({"setting": "effort", "apart": ["max"]}, "apart"),
    ({"setting": "effort", "apart": ["low"]}, "only a slider"),
    ({"setting": "effort", "style": "slider",
      "apart": ["model default", "low", "medium"]}, "2 to 8 stops"),
    ({"setting": "effort", "labels": {"max": "Max"}}, "not one of"),
    ({"setting": "effort", "labels": {"low": "x" * 30}}, "longer"),
    ({"setting": "effort", "when_model": 3}, "when_model"),
])
def test_what_a_dropdown_may_not_be(tmp_path, drop, why):
    with pytest.raises(ExtensionError, match=why):
        extensions.load(make(tmp_path / "t", [drop]))


def test_a_switch_is_no_dropdown_and_none_twice(tmp_path):
    switch = {"id": "fast", "type": "switch"}
    with pytest.raises(ExtensionError, match="select"):
        extensions.load(make(tmp_path / "a", [{"setting": "fast"}],
                             [switch]))
    with pytest.raises(ExtensionError, match="declared twice"):
        extensions.load(make(tmp_path / "b", [{"setting": "effort"},
                                              {"setting": "effort"}]))


def test_the_terminal_says_what_is_picked_for_its_models(tmp_path):
    folder = make(tmp_path / "t", [SLIDER])
    shutil.copytree(folder, extensions.extensions_dir() / "think")
    extensions.reload()
    ext = extensions.find("think")
    extensions.set_setting(ext, "effort", "high")

    assert ext_ui.dropdown_words("@think/big") == ["Effort: High"]
    assert ext_ui.dropdown_words("llama3") == []
    assert [d.setting for _e, d in ext_ui.dropdowns("@THINK/x")] == \
        ["effort"]


# --- On the page ----------------------------------------------------------

WORLD = """
const ICON = { gauge: "", chevDown: "" };
let menuEl = null, menuRows = [], menuPick = null, menuSel = -1;
const closeMenu = () => { menuEl = null; };
let model = "@think/big";
const chatModel = () => model;
const plainModel = (m) => String(m || "");
const info = { extension_ui: [{ name: "think", dropdowns: [
  { id: "effort", label: "Effort", icon: "gauge", style: "slider",
    when_model: "@think/", help: "How hard it thinks.", value: "medium",
    options: [
      { value: "model default", label: "Default", about: "", apart: true },
      { value: "low", label: "Low", about: "Quick." },
      { value: "medium", label: "Medium", about: "" },
      { value: "high", label: "High", about: "Careful." }] },
  { id: "tone", label: "Tone", icon: "", style: "list", when_model: "",
    value: "plain", options: [{ value: "plain", label: "Plain", about: "" },
                              { value: "warm", label: "Warm", about: "" }] },
]}] };
const extUI = () => info.extension_ui;
document.body.appendChild(el("span")).setAttribute("id", "ext-drops");
const pills = () => $("#ext-drops").querySelectorAll(".ext-drop").map((p) => ({
  key: p.dataset.drop, now: p.querySelector(".drop-now").textContent,
  lit: p.querySelectorAll(".drop-meter i.on").length,
  bars: p.querySelectorAll(".drop-meter i").length }));
"""


def page(script):
    text = PAGE.read_text(encoding="utf-8")
    start = text.index("// Dropdowns extensions put in the message box")
    end = text.index("// Status lines change on their own clocks")
    code = "\n".join([
        DOM.read_text(encoding="utf-8"), WORLD, text[start:end],
        f"(async () => {{ {script} }})().catch((e) => {{ "
        "console.log(JSON.stringify({ error: String(e && e.stack || e) }));"
        " });",
    ])
    done = subprocess.run(  # nosec B603
        [node, "-"], input=code, capture_output=True, text=True,
        encoding="utf-8", errors="replace", check=True,
    )
    said = json.loads(done.stdout)
    assert "error" not in said, said.get("error")
    return said


@needs_node
def test_pills_follow_the_chats_model():
    said = page("""
      renderExtDrops(); const mine = pills();
      model = "llama3"; renderExtDrops();
      console.log(JSON.stringify({ mine, other: pills() }));
    """)
    assert said["mine"] == [
        {"key": "think/effort", "now": "Medium", "lit": 2, "bars": 3},
        {"key": "think/tone", "now": "Plain", "lit": 0, "bars": 0}]
    # A dropdown for other models goes; one for every model stays.
    assert [p["key"] for p in said["other"]] == ["think/tone"]


@needs_node
def test_picking_keeps_it_as_the_setting_and_a_refusal_undoes_it():
    said = page("""
      renderExtDrops();
      const d = extDropsShown()[0];
      await setExtDrop(d, "high");
      const kept = pills()[0];
      said.answer = () => { throw new Error("No"); };
      await setExtDrop(extDropsShown()[0], "low");
      console.log(JSON.stringify({ kept, back: pills()[0],
        commands: said.commands, failures: said.failures }));
    """)
    assert said["commands"][0] == {"name": "extension-setting",
                                   "arg": "think",
                                   "body": {"id": "effort",
                                            "value": "high"}}
    assert said["kept"]["now"] == "High" and said["kept"]["lit"] == 3
    assert said["back"]["now"] == "High" and said["failures"] == ["No"]


@needs_node
def test_a_change_made_elsewhere_shows_and_the_default_lights_nothing():
    said = page("""
      renderExtDrops();
      extDropHeard({ type: "extension-setting", name: "think", id: "effort",
                     value: "model default" });
      const apart = pills()[0];
      extDropHeard({ type: "extension-setting", name: "think", id: "effort",
                     value: "nonsense" });
      console.log(JSON.stringify({ apart, still: pills()[0] }));
    """)
    assert said["apart"] == {"key": "think/effort", "now": "Default",
                             "lit": 0, "bars": 3}
    assert said["still"]["now"] == "Default"


@needs_node
def test_the_slider_moves_stop_by_stop_from_the_keys():
    said = page("""
      const d = extDropsShown()[0];
      const heard = [];
      const box = extDropSlider(d, extDropStops(d).stops,
                                (v, done) => heard.push([v, done]));
      const key = (k) => box.onkeydown({ key: k, preventDefault() {},
                                         stopPropagation() {} });
      const before = box.getAttribute("aria-valuetext");
      key("ArrowRight"); key("ArrowRight"); key("Home"); key("ArrowLeft");
      console.log(JSON.stringify({ before, heard,
        now: box.getAttribute("aria-valuetext"),
        names: box.querySelectorAll(".drop-names button").map(
          (b) => b.textContent),
        stops: box.querySelectorAll(".drop-stop").length }));
    """)
    assert said["before"] == "Medium"
    # The default is kept apart: the stops are the levels.
    assert said["names"] == ["Low", "Medium", "High"] and said["stops"] == 3
    assert said["heard"] == [["high", True], ["high", True], ["low", True],
                             ["low", True]]
    assert said["now"] == "Low"
