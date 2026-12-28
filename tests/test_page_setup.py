# pylint: disable=C0114,C0115,C0116

import json
import re
import shutil
import subprocess  # nosec B404
from pathlib import Path

import pytest

HERE = Path(__file__).parent
PAGE = HERE.parent / "flash" / "web" / "index.html"
DOM = HERE / "page_dom.js"

node = shutil.which("node")
needs_node = pytest.mark.skipif(node is None, reason="needs node")

# What the onboarding and Developer code lean on from the rest of the
# page, kept small: overlays open and close by their hidden flag, and
# whatever opens elsewhere is written down in said.opened.
WORLD = r"""
const listeners = {};
document.addEventListener = (type, fn) => { listeners[type] = fn; };
const addEventListener = () => {};
const store = new Map();
const localStorage = {
  getItem: (k) => (store.has(k) ? store.get(k) : null),
  setItem: (k, v) => { store.set(k, String(v)); },
  removeItem: (k) => { store.delete(k); },
};
const location = { origin: "http://127.0.0.1:8765" };
said.opened = [];
const isOpen = (n) => !!n && !n.hidden;
const showOverlay = (n) => { n.hidden = false; };
const hideOverlay = (n) => { n.hidden = true; };
const closeMenu = () => {};
const input = { focus() { said.opened.push("input"); } };
const voice = { on: false };
let current = null;
const IS_MAC = false;
let view = "chat";
let settingsTab = "general";
const greet = { setupDrawn: true };
const drawPage = () => said.opened.push("page");
const closeTeamChat = () => {
  teamChat.id = "";
  said.opened.push("closed team chat");
};
const openPhone = () => said.opened.push("phone");
const showSettings = (tab) => said.opened.push(`settings:${tab}`);
const openForm = () => said.opened.push("form");
const savePref = (key, value) => localStorage.setItem("flash-" + key, value);
const info = {};
const pref = (key, fallback) =>
  localStorage.getItem("flash-" + key) ?? fallback;

function addNode(parent, tag, attrs) {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v);
  n.addEventListener = (type, fn) => { n[`on_${type}`] = fn; };
  parent.appendChild(n);
  return n;
}
const box = addNode(document.body, "div", { id: "setup", class: "overlay" });
box.hidden = true;
addNode(box, "div", { id: "setup-body" });
const note = addNode(document.body, "div", { class: "setup-note" });
note.hidden = true;
const tcNote = addNode(document.body, "div", { class: "setup-note" });
tcNote.hidden = true;
const tc = addNode(document.body, "div", { id: "team-chat" });
tc.hidden = true;
teamChat.id = "";

const click = (n) => listeners.click({ target: n });
const tick = () => new Promise((r) => setTimeout(r, 0));
const body = () => $("#setup-body");
const ALL = { model: 1, you: 1, mail: 1, calendar: 1, phone: 1, files: 1 };
"""


def _slice(page: str, start: str, end: str) -> str:
    return page[page.index(start):page.index(end)]


def run(script: str):
    """What SCRIPT prints as JSON, run in node after the page's onboarding
    and Developer code, drawn into a stand-in document."""

    page = PAGE.read_text(encoding="utf-8")
    code = "\n".join([
        DOM.read_text(encoding="utf-8"),
        WORLD,
        _slice(page, "// Developer mode, unlocked the way",
               "function renderUpdates("),
        _slice(page, "// Onboarding: six things that make Flash",
               "// Set up somewhere else meanwhile"),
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


# Flash's answers: three steps of six set up, Ollama not answering, and
# no llama.cpp server yet, unless a test says otherwise.
ANSWERS = """
let state = { model: 1, you: 0, mail: 1, calendar: 0, phone: 1, files: 0 };
let engines = { ollama: false, ollama_host: "http://localhost:11434",
  llamacpp: "", llamacpp_up: false, llamacpp_models: [],
  llamacpp_default: "http://127.0.0.1:8080", model: "llama3.2" };
let files = { program: "/usr/local/bin/llama-server",
  folders: ["/Users/n/models"], running: {},
  files: [{ path: "/Users/n/models/qwen3-8b.gguf", name: "qwen3-8b.gguf",
            size: 5.03e9 },
          { path: "/Users/n/models/tiny.gguf", name: "tiny.gguf",
            size: 2.4e8 }] };
said.answer = (name, arg, extra) => {
  if (name === "setup-status") return state;
  if (name === "setup-engines") return engines;
  if (name === "llamacpp-files") return files;
  if (name === "llamacpp-run") {
    if (!String(extra.path).endsWith(".gguf"))
      throw new Error("llama.cpp runs .gguf model files.");
    return { url: "http://127.0.0.1:8080", file: extra.path,
      models: ["@llamacpp/qwen3-8b.gguf"], model: "@llamacpp/qwen3-8b.gguf" };
  }
  if (name === "llamacpp-connect") {
    if (!extra.url) throw new Error("Nothing answers there.");
    return { url: extra.url,
      models: ["@llamacpp/qwen3-8b", "@llamacpp/gemma-3"],
      model: "@llamacpp/qwen3-8b" };
  }
  if (name === "model") return { model: arg };
  return {};
};
"""


# --- the popup and the line under the box ---------------------------------


@needs_node
def test_the_line_under_each_box_shows_while_onboarding_is_left():
    said = run(ANSWERS + """
      await refreshSetup(true);
      const left = [note.hidden, tcNote.hidden];
      state = ALL;
      await refreshSetup(true);
      const done = [note.hidden, tcNote.hidden];
      console.log(JSON.stringify({ left, done }));
    """)

    assert said == {"left": [False, False], "done": [True, True]}  # nosec B101


@needs_node
def test_each_step_left_is_listed_under_both_boxes():
    said = run(ANSWERS + """
      await refreshSetup(true);
      const chips = (n) => texts(n, ".setup-left .setup-chip");
      const left = [chips(note), chips(tcNote)];
      const keys = note.querySelectorAll(".setup-chip")
        .map((b) => b.dataset.setupOpen);
      state = { ...state, you: 1 };
      await refreshSetup(true);
      const fewer = chips(note);
      state = ALL;
      await refreshSetup(true);
      console.log(JSON.stringify({ left, keys, fewer, done: chips(note),
        lists: note.querySelectorAll(".setup-left").length }));
    """)

    steps = ["Tell Flash about you", "Connect your calendar",
             "Point it at your files"]
    assert said == {  # nosec B101
        "left": [steps, steps], "keys": ["you", "calendar", "files"],
        "fewer": steps[1:], "done": [], "lists": 1,
    }


@needs_node
def test_a_step_under_the_box_opens_the_popup_at_that_step():
    said = run(ANSWERS + """
      let focused = null;
      FakeNode.prototype.focus = function () {
        focused = this;
        document.activeElement = this;
      };
      const label = document.createElement("button");
      label.dataset.setupOpen = "";
      note.appendChild(label);
      await refreshSetup(true);
      const chip = note.querySelectorAll(".setup-chip")
        .find((b) => b.dataset.setupOpen === "calendar");
      click(chip);
      await tick(); await tick();
      const at = body().querySelectorAll(".setup-step.at");
      const marked = texts(body(), ".setup-step.at b");
      const onIt = focused === at[0];
      click(at[0]);
      const ran = [...said.opened];
      click(label);
      await tick(); await tick();
      console.log(JSON.stringify({ marked, onIt, ran, open: !box.hidden,
        plain: body().querySelectorAll(".setup-step.at").length }));
    """)

    assert said == {  # nosec B101
        "marked": ["Connect your calendar"], "onIt": True,
        "ran": ["input", "settings:connectors"], "open": True, "plain": 0,
    }


@needs_node
def test_the_line_opens_the_popup_with_steps_and_progress():
    said = run(ANSWERS + """
      const open = document.createElement("button");
      open.dataset.setupOpen = "";
      note.appendChild(open);
      click(open);
      await tick(); await tick();
      console.log(JSON.stringify({
        open: !box.hidden,
        n: texts(body(), ".setup-n"),
        steps: texts(body(), ".setup-step b"),
        done: body().querySelectorAll(".setup-step.done").length,
        buttons: texts(body(), ".dialog-buttons button"),
      }));
    """)

    assert said == {  # nosec B101
        "open": True, "n": ["3 of 6 done"],
        "steps": ["Pick a model", "Tell Flash about you",
                  "Connect your email", "Connect your calendar",
                  "Open Flash on your phone", "Point it at your files"],
        "done": 3, "buttons": ["Skip onboarding", "Not now"],
    }


@needs_node
def test_not_now_puts_it_away_and_it_does_not_open_by_itself_again():
    said = run(ANSWERS + """
      greet.setupDrawn = false;
      await setupFirstLook();
      const first = !box.hidden;
      click(body().querySelector("[data-setup-hide]"));
      const closed = box.hidden;
      await setupFirstLook();
      console.log(JSON.stringify({ first, closed, again: !box.hidden,
        away: store.get("flash-setup-hidden"), toasts: said.toasts,
        noteStill: !note.hidden }));
    """)

    assert said["first"] is True  # nosec B101
    assert said["closed"] is True  # nosec B101
    assert said["again"] is False  # nosec B101
    assert said["away"] == "1"  # nosec B101
    assert said["noteStill"] is True  # nosec B101
    assert any("line under the message box" in t  # nosec B101
               for t in said["toasts"])


@needs_node
def test_it_does_not_open_by_itself_once_everything_is_done():
    said = run(ANSWERS + """
      state = ALL;
      await setupFirstLook();
      console.log(JSON.stringify({ open: !box.hidden, note: !note.hidden }));
    """)

    assert said == {"open": False, "note": False}  # nosec B101


@needs_node
def test_it_does_not_open_by_itself_over_a_chat():
    said = run(ANSWERS + """
      current = "c1";
      await setupFirstLook();
      console.log(JSON.stringify({ open: !box.hidden }));
    """)

    assert said == {"open": False}  # nosec B101


@needs_node
def test_a_step_closes_the_popup_and_opens_where_it_is_set_up():
    said = run(ANSWERS + """
      await openSetup();
      click(body().querySelector('[data-setup="3"]'));
      console.log(JSON.stringify({ open: !box.hidden, opened: said.opened }));
    """)

    assert said["open"] is False  # nosec B101
    assert "settings:connectors" in said["opened"]  # nosec B101


# --- Ollama or llama.cpp ---------------------------------------------------


@needs_node
def test_with_no_ollama_it_says_so_and_offers_llama_cpp():
    said = run(ANSWERS + """
      await openSetup();
      console.log(JSON.stringify({
        say: texts(body(), ".setup-engine-say"),
        choices: texts(body(), "[data-engine]"),
        on: texts(body(), "[data-engine].on"),
        url: body().querySelector('[name="llamacpp-url"]')
          .getAttribute("value"),
        connect: texts(body(), "[data-engine-connect]"),
      }));
    """)

    assert said == {  # nosec B101
        "say": ["Ollama not detected"],
        "choices": ["Ollama", "llama.cpp"], "on": ["llama.cpp"],
        "url": "http://127.0.0.1:8080", "connect": ["Connect"],
    }


@needs_node
def test_with_ollama_running_ollama_stays_the_choice():
    said = run(ANSWERS + """
      engines.ollama = true;
      await openSetup();
      console.log(JSON.stringify({
        on: texts(body(), "[data-engine].on"),
        say: texts(body(), ".setup-engine-say"),
        url: !!body().querySelector('[name="llamacpp-url"]'),
      }));
    """)

    assert said["on"] == ["Ollama"]  # nosec B101
    assert said["say"][0].startswith("Ollama is running")  # nosec B101
    assert said["url"] is False  # nosec B101


@needs_node
def test_picking_ollama_with_none_running_says_how_to_start_it():
    said = run(ANSWERS + """
      await openSetup();
      click(body().querySelector('[data-engine="ollama"]'));
      console.log(JSON.stringify({
        on: texts(body(), "[data-engine].on"),
        say: texts(body(), ".setup-engine-say"),
        check: texts(body(), "[data-engine-check]"),
      }));
    """)

    assert said == {  # nosec B101
        "on": ["Ollama"], "say": ["Ollama not detected"],
        "check": ["Check again"],
    }


@needs_node
def test_connecting_llama_cpp_runs_chats_on_its_model():
    said = run(ANSWERS + """
      await openSetup();
      body().querySelector('[name="llamacpp-url"]').value =
        " http://127.0.0.1:8081 ";
      click(body().querySelector("[data-engine-connect]"));
      await tick(); await tick(); await tick();
      const sent = said.commands.find((c) => c.name === "llamacpp-connect");
      console.log(JSON.stringify({
        sent: sent.body,
        say: texts(body(), ".setup-engine-say"),
        models: texts(body(), "[data-engine-model]"),
        picked: texts(body(), "[data-engine-model].on"),
        toasts: said.toasts,
      }));
    """)

    assert said["sent"] == {"url": "http://127.0.0.1:8081"}  # nosec B101
    assert said["say"] == [  # nosec B101
        "Ollama not detected", "Chats run on qwen3-8b in llama.cpp."]
    assert said["models"] == ["qwen3-8b", "gemma-3"]  # nosec B101
    assert said["picked"] == ["qwen3-8b"]  # nosec B101
    assert said["toasts"] == [  # nosec B101
        "Chats run on qwen3-8b in llama.cpp"]


@needs_node
def test_another_llama_cpp_model_is_picked_for_chats():
    said = run(ANSWERS + """
      engines = { ...engines, llamacpp: "http://127.0.0.1:8080",
        llamacpp_up: true, model: "@llamacpp/qwen3-8b",
        llamacpp_models: ["@llamacpp/qwen3-8b", "@llamacpp/gemma-3"] };
      await openSetup();
      click(body().querySelector('[data-engine-model="@llamacpp/gemma-3"]'));
      await tick(); await tick();
      const sent = said.commands.find((c) => c.name === "model");
      console.log(JSON.stringify({ arg: sent.arg,
        picked: texts(body(), "[data-engine-model].on") }));
    """)

    assert said == {"arg": "@llamacpp/gemma-3",  # nosec B101
                    "picked": ["gemma-3"]}


@needs_node
def test_a_server_that_does_not_answer_says_why_in_the_popup():
    said = run(ANSWERS + """
      await openSetup();
      body().querySelector('[name="llamacpp-url"]').value = "";
      click(body().querySelector("[data-engine-connect]"));
      await tick(); await tick(); await tick();
      console.log(JSON.stringify({ why: texts(body(), ".setup-engine-error"),
        connect: texts(body(), "[data-engine-connect]") }));
    """)

    assert said == {"why": ["Nothing answers there."],  # nosec B101
                    "connect": ["Connect"]}


@needs_node
def test_pick_a_model_on_llama_cpp_with_no_server_stays_in_the_popup():
    said = run(ANSWERS + """
      state = { ...state, model: 0 };
      await openSetup();
      click(body().querySelector('[data-setup="0"]'));
      console.log(JSON.stringify({ open: !box.hidden, opened: said.opened }));
    """)

    assert said == {"open": True, "opened": []}  # nosec B101


@needs_node
def test_the_model_files_found_are_listed_each_with_a_run_button():
    said = run(ANSWERS + """
      await openSetup();
      console.log(JSON.stringify({
        title: texts(body(), ".setup-run-title"),
        names: texts(body(), ".setup-file b"),
        about: texts(body(), ".setup-file .what span"),
        runs: texts(body(), "[data-engine-run]"),
        or: texts(body(), ".setup-or"),
      }));
    """)

    assert said == {  # nosec B101
        "title": ["Run a model file"],
        "names": ["qwen3-8b.gguf", "tiny.gguf"],
        "about": ["5.0 GB · /Users/n/models", "240 MB · /Users/n/models"],
        "runs": ["Run", "Run"],
        "or": ["Or connect to a server that is already running"],
    }


@needs_node
def test_running_a_model_file_starts_it_and_runs_chats_on_it():
    said = run(ANSWERS + """
      await openSetup();
      click(body().querySelector(
        '[data-engine-run="/Users/n/models/qwen3-8b.gguf"]'));
      const loading = texts(body(), "[data-engine-run]");
      await tick(); await tick(); await tick();
      const sent = said.commands.find((c) => c.name === "llamacpp-run");
      console.log(JSON.stringify({
        loading, sent: sent.body,
        runs: texts(body(), "[data-engine-run]"),
        on: texts(body(), ".setup-file.on b"),
        say: texts(body(), ".setup-engine-say"),
        toasts: said.toasts,
      }));
    """)

    assert said["loading"] == ["Loading…", "Run"]  # nosec B101
    assert said["sent"] == {  # nosec B101
        "path": "/Users/n/models/qwen3-8b.gguf"}
    assert said["runs"] == ["Running", "Run"]  # nosec B101
    assert said["on"] == ["qwen3-8b.gguf"]  # nosec B101
    assert said["say"][-1] == (  # nosec B101
        "Chats run on qwen3-8b.gguf in llama.cpp.")
    assert said["toasts"] == [  # nosec B101
        "Chats run on qwen3-8b.gguf in llama.cpp"]


@needs_node
def test_a_typed_path_is_run_and_a_wrong_one_says_why():
    said = run(ANSWERS + """
      await openSetup();
      body().querySelector('[name="llamacpp-file"]').value = " ~/m/a.bin ";
      click(body().querySelector("[data-engine-run-typed]"));
      await tick(); await tick(); await tick();
      const why = texts(body(), ".setup-engine-error");
      const kept = body().querySelector('[name="llamacpp-file"]').value;
      console.log(JSON.stringify({ why, kept,
        sent: said.commands.filter((c) => c.name === "llamacpp-run")
          .map((c) => c.body) }));
    """)

    assert said == {  # nosec B101
        "why": ["llama.cpp runs .gguf model files."],
        "kept": " ~/m/a.bin ",
        "sent": [{"path": "~/m/a.bin"}],
    }


@needs_node
def test_with_no_llama_server_it_says_to_install_llama_cpp():
    said = run(ANSWERS + """
      files = { ...files, program: "" };
      await openSetup();
      console.log(JSON.stringify({
        say: texts(body(), ".setup-engine-say"),
        runs: body().querySelectorAll("[data-engine-run]").length,
        check: texts(body(), ".setup-run [data-engine-check]"),
      }));
    """)

    assert said == {  # nosec B101
        "say": ["Ollama not detected",
                "llama-server is not on this computer"],
        "runs": 0, "check": ["Check again"],
    }


@needs_node
def test_with_no_model_files_it_says_where_it_looked():
    said = run(ANSWERS + """
      files = { ...files, files: [] };
      await openSetup();
      const hints = texts(body(), ".setup-run .setup-engine-hint");
      console.log(JSON.stringify(hints));
    """)

    assert said == [  # nosec B101
        "No .gguf model files found yet. Flash looked in /Users/n/models. "
        "Put one there, or give its path."]


# --- the Developer tab -----------------------------------------------------


@needs_node
def test_seven_taps_on_the_version_turn_developer_mode_on():
    said = run("""
      const before = devOn();
      for (let i = 0; i < 6; i++) tapVersion();
      const six = devOn();
      tapVersion();
      console.log(JSON.stringify({ before, six, after: devOn(),
        toasts: said.toasts }));
    """)

    assert said == {  # nosec B101
        "before": False, "six": False, "after": True,
        "toasts": ["4 taps from developer mode",
                   "3 taps from developer mode",
                   "2 taps from developer mode",
                   "1 tap from developer mode",
                   "Developer mode is on. The Developer tab is in "
                   "Settings."],
    }


@needs_node
def test_a_pause_between_taps_starts_the_count_again():
    said = run("""
      let now = 1000;
      Date.now = () => now;
      for (let i = 0; i < 5; i++) { tapVersion(); now += 300; }
      now += 5000;
      for (let i = 0; i < 5; i++) { tapVersion(); now += 300; }
      console.log(JSON.stringify({ on: devOn() }));
    """)

    assert said == {"on": False}  # nosec B101


@needs_node
def test_the_developer_tab_shows_onboarding_and_can_turn_itself_off():
    said = run(ANSWERS + """
      setDev(true);
      said.answer = (name) => (name === "dev-info" ? {
        version: "1.2.3", python: "3.12.1", platform: "Linux",
        flash_dir: "/home/me/.flash", env_file: "/home/me/.flash/settings.env",
        ollama: false, ollama_host: "http://localhost:11434",
        llamacpp: "http://127.0.0.1:8080", llamacpp_up: true,
        llamacpp_models: ["@llamacpp/qwen3-8b"],
        model: "@llamacpp/qwen3-8b",
        calls: [{ at: 1700000000, model: "@llamacpp/qwen3-8b", ok: true,
          ms: 840, ttft_ms: 120, tok_s: 41 }],
      } : (name === "setup-status" ? { model: 1 } : {}));
      const tab = document.createElement("div");
      await drawDeveloper(tab);
      const rows = texts(tab, ".setting-row b");
      const buttons = texts(tab, ".setting-row button");
      const pre = texts(tab, ".dev-pre")[0];
      const calls = texts(tab, ".dev-call .how");
      [...tab.querySelectorAll(".setting-row button")]
        .find((b) => b.textContent === "Show").click();
      const shown = !box.hidden;
      [...tab.querySelectorAll(".setting-row button")]
        .find((b) => b.textContent === "Turn off").click();
      console.log(JSON.stringify({ rows, buttons, pre, calls, shown,
        on: devOn(), tab: settingsTab }));
    """)

    assert said["rows"] == [  # nosec B101
        "Show onboarding", "Reset onboarding", "Copy the chat's JSON file",
        "Ollama", "llama.cpp", "Model", "Copy debug info",
        "Turn off developer mode"]
    assert said["buttons"] == [  # nosec B101
        "Show", "Reset", "Copy", "Disconnect", "Copy", "Turn off"]
    pre = said["pre"].splitlines()
    assert "llama.cpp: http://127.0.0.1:8080 (answering)" in pre  # nosec B101
    assert "Ollama: http://localhost:11434 (not detected)" in pre  # nosec B101
    assert said["calls"] == [  # nosec B101
        "840 ms · first word 120 ms · 41 tok/s"]
    assert said["shown"] is True  # nosec B101
    assert said["on"] is False  # nosec B101
    assert said["tab"] == "general"  # nosec B101


@needs_node
def test_reset_onboarding_lets_it_open_by_itself_again():
    said = run(ANSWERS + """
      store.set("flash-setup-hidden", "1");
      greet.setupDrawn = true;
      const tab = document.createElement("div");
      await drawDeveloper(tab);
      [...tab.querySelectorAll(".setting-row button")]
        .find((b) => b.textContent === "Reset").click();
      await setupFirstLook();
      console.log(JSON.stringify({ away: store.has("flash-setup-hidden"),
        drawn: greet.setupDrawn, open: !box.hidden }));
    """)

    assert said == {"away": False, "drawn": False,  # nosec B101
                    "open": True}


# --- the chat's JSON file, in developer mode --------------------------------


@needs_node
def test_the_copy_key_puts_the_open_chats_file_on_the_clipboard():
    said = run("""
      const copied = [];
      navigator.clipboard.writeText = async (t) => { copied.push(t); };
      said.answer = (name) => (name === "chat-json"
        ? { name: "ab12cd34.json", text: '{"id":"ab12cd34"}' } : {});
      await copyChatFile("ab12cd34");
      console.log(JSON.stringify({ copied, toasts: said.toasts,
        asked: said.commands.map((c) => c.name) }));
    """)

    assert said == {  # nosec B101
        "copied": ['{"id":"ab12cd34"}'],
        "toasts": ["Copied the chat's JSON file"],
        "asked": ["chat-json"],
    }


@needs_node
def test_with_no_chat_open_there_is_nothing_to_copy():
    said = run("""
      await copyChatFile(null);
      console.log(JSON.stringify({ toasts: said.toasts,
        asked: said.commands.length }))
    """)

    assert said == {"toasts": ["Open a chat to copy its file."],  # nosec B101
                    "asked": 0}


@needs_node
def test_a_chat_with_no_file_says_so_and_copies_nothing():
    said = run("""
      const copied = [];
      navigator.clipboard.writeText = async (t) => { copied.push(t); };
      said.answer = () => { throw new Error("This chat has no file yet."); };
      await copyChatFile("ab12cd34");
      console.log(JSON.stringify({ copied, toasts: said.toasts,
        failures: said.failures }));
    """)

    assert said == {"copied": [], "toasts": [],  # nosec B101
                    "failures": ["This chat has no file yet."]}


@needs_node
def test_a_blocked_clipboard_is_told_apart_from_a_missing_file():
    said = run("""
      navigator.clipboard.writeText = async () => { throw new Error("no"); };
      said.answer = () => ({ name: "ab12cd34.json", text: "{}" });
      await copyChatFile("ab12cd34");
      console.log(JSON.stringify({ toasts: said.toasts,
        failures: said.failures }));
    """)

    assert said == {"toasts": ["The browser blocked the clipboard"],  # nosec
                    "failures": []}


def test_the_copy_key_works_only_in_developer_mode():
    page = PAGE.read_text(encoding="utf-8")
    keys = page.index("window.addEventListener(\"keydown\", (e) => {\n"
                      "  const mod = e.ctrlKey || e.metaKey;")
    alt = page.index("if (e.altKey && !mod) {", keys)
    line = (
        'if (k === "KeyJ" && e.shiftKey && devOn()) { e.preventDefault(); '
        "copyChatFile(); return; }"
    )
    assert page.index(line, alt) > alt  # nosec B101
    # Alt Shift J is nobody else's: no other key in the page uses KeyJ.
    assert page.count('"KeyJ"') == 1  # nosec B101


def test_skipping_onboarding_puts_all_of_it_away_until_asked_back():
    said = run(ANSWERS + """
      await setupFirstLook();
      const popup = !box.hidden, buttons = body().textContent;
      click($("#setup [data-setup-skip]"));
      const skipped = [box.hidden, note.hidden, tcNote.hidden,
        store.get("flash-onboarding")];
      store.delete("flash-setup-hidden");
      await setupFirstLook();
      const again = box.hidden;
      await openSetup();
      const words = body().textContent;
      click($("#setup [data-setup-remind]"));
      console.log(JSON.stringify({ popup, buttons, skipped, again, words,
        back: [note.hidden, store.get("flash-onboarding")] }));
    """)
    assert said["popup"]  # nosec B101
    assert "Skip onboarding" in said["buttons"]  # nosec B101
    # Nothing finished, and nothing left on any screen that says so.
    assert said["skipped"] == [True, True, True, "skipped"]  # nosec B101
    assert said["again"]  # nosec B101
    assert "You skipped this" in said["words"]  # nosec B101
    assert said["back"] == [False, ""]  # nosec B101


def test_flash_keeps_that_it_was_skipped_for_every_browser():
    page = PAGE.read_text(encoding="utf-8")
    kept = page[page.index("const SHARED_PREFS = ["):]
    assert '"onboarding"' in kept[:kept.index("];")]  # nosec B101
    assert page.count('class="setup-skip" data-setup-skip') == 2  # nosec B101


# --- where it all hangs in the page ----------------------------------------


def test_the_line_sits_under_both_message_boxes():
    page = PAGE.read_text(encoding="utf-8")
    shell = page.index('<div id="setup-note" class="setup-note" hidden>')
    team = page.index('</textarea><button type="submit" class="tc-send"')
    assert page.count("Onboarding isn't finished</button>") == 2  # nosec B101
    assert page.index('class="setup-note" hidden>', team) > team  # nosec B101
    assert shell > page.index('<div class="shell">')  # nosec B101
    assert 'id="setup-card"' not in page  # nosec B101


def test_the_popup_is_an_overlay_that_escape_closes():
    page = PAGE.read_text(encoding="utf-8")
    assert '<div id="setup" class="overlay" hidden>' in page  # nosec B101
    assert re.search(  # nosec B101
        r'if \(up\(\$\("#setup"\)\)\) \{ if \(e\.key === "Escape"\)', page)
    assert 'slash: "/setup", run: () => openSetup()' in page  # nosec B101


def test_the_version_is_what_gets_tapped_and_the_tab_hides_until_then():
    page = PAGE.read_text(encoding="utf-8")
    assert 'querySelector("b").onclick = tapVersion' in page  # nosec B101
    assert ('${devOn() ? \'<button type="button" role="tab" '  # nosec B101
            'data-tab="developer">Developer</button>\' : ""}') in page
    assert "developer: drawDeveloper" in page  # nosec B101
