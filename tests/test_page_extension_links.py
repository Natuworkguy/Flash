# ruff: noqa: E501 -- the page's own JavaScript, on lines as it has them
# pylint: disable=C0114,C0115,C0116
"""An extension button's links in its panel: the whole link as text, Open
in browser and Copy link, the Mac app handed links to open, and the log
left alone (a selection in it kept) while nothing new is printed."""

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

LINK = ("https://example.com/authorize?client_id=x&redirect_uri="
        "http%3A%2F%2F127.0.0.1%3A63548%2Fauth%2Fcallback&state=abc")

STUBS = """
var location = { hostname: "127.0.0.1" };
var window = { opened: [], open(url) { this.opened.push(url); return {}; } };
const info = {};
const refreshLite = () => said.commands.push({ name: "refresh" });
const renderExtStatus = () => {};
let pressState = { running: false, output: "", code: null, links: [] };
said.answer = () => pressState;
"""


def run(script: str):
    page = PAGE.read_text(encoding="utf-8")
    start = page.index("// A button an extension's manifest lists")
    end = page.index("const SECRET_REF =")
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
    assert "error" not in said, said.get("error")  # nosec B101
    return said


def test_link_box_has_the_whole_link_and_buttons():
    said = run(f"""
      const box = extensionLink({json.dumps(LINK)});
      console.log(JSON.stringify({{
        text: box.querySelector(".ext-link-text").textContent,
        href: box.querySelector("a").attrs.href || box.querySelector("a").href,
        buttons: box.querySelectorAll(".btn").map((b) => b.textContent),
        note: box.querySelector(".ext-link-note").hidden,
      }}));
    """)
    assert said["text"] == LINK
    assert said["href"] == LINK
    assert said["buttons"] == ["Open in browser", "Copy link"]
    assert said["note"] is True


def test_a_far_page_says_where_to_open_it():
    said = run(f"""
      location.hostname = "192.168.1.5";
      const box = extensionLink({json.dumps(LINK)});
      console.log(JSON.stringify({{
        works: linkWorksHere({json.dumps(LINK)}),
        other: linkWorksHere("https://example.com/login/device"),
        note: box.querySelector(".ext-link-note").hidden,
      }}));
    """)
    assert said == {"works": False, "other": True, "note": False}


def test_the_mac_app_is_handed_the_link():
    said = run(f"""
      const handed = [];
      window.webkit = {{ messageHandlers: {{ flashOpen: {{ postMessage: (u) => handed.push(u) }} }} }};
      openOutside({json.dumps(LINK)}, true);
      console.log(JSON.stringify({{ handed, tabs: window.opened }}));
    """)
    assert said == {"handed": [LINK], "tabs": []}


def test_a_browser_opens_a_tab_and_says_when_blocked():
    said = run(f"""
      openOutside({json.dumps(LINK)}, false);
      window.open = () => null;
      const blocked = openOutside({json.dumps(LINK)}, false);
      console.log(JSON.stringify({{ tabs: window.opened, blocked, toasts: said.toasts }}));
    """)
    assert said["tabs"] == [LINK]
    assert said["blocked"] is False
    assert len(said["toasts"]) == 1


def test_panel_shows_links_from_the_press():
    said = run(f"""
      pressState = {{ running: false, code: 0,
        output: "Open this sign-in link: {LINK}\\n", links: [{json.dumps(LINK)}] }};
      const wrap = extensionButton({{ name: "x" }}, {{ id: "login", label: "Sign in", button: "Sign in", help: "" }});
      await new Promise((r) => setTimeout(r, 10));
      console.log(JSON.stringify({{
        links: wrap.querySelectorAll(".ext-link-text").map((n) => n.textContent),
        shown: !wrap.querySelector(".ext-links").hidden,
        log: wrap.querySelector(".ext-button-log").textContent,
      }}));
    """)
    assert said["links"] == [LINK]
    assert said["shown"] is True
    assert LINK in said["log"]


@pytest.mark.parametrize("code,pressed,connected", [
    (0, True, True),
    (1, True, False),
    (0, False, False),
])
def test_signin_only_animates_after_successful_press(code, pressed, connected):
    said = run(f"""
      const wrap = extensionButton({{ name: "claude" }},
        {{ id: "plan_login", label: "Claude Plan", button: "Connect", help: "" }});
      await new Promise((r) => setTimeout(r, 0));
      pressState = {{ running: false, code: {code}, output: "", links: [] }};
      if ({json.dumps(pressed)}) await wrap.querySelector("button").click();
      await new Promise((r) => setTimeout(r, 5));
      const badge = wrap.querySelector(".ext-signin-success");
      console.log(JSON.stringify({{ connected: badge?.textContent === "Connected",
        live: badge?.getAttribute("role") || null }}));
    """)
    assert said == {"connected": connected,
                    "live": "status" if connected else None}


def test_signin_waits_for_account_setting_to_save():
    said = run("""
      let saved;
      const setting = new Promise(resolve => { saved = resolve; });
      const wrap = extensionButton({ name: "claude" },
        { id: "plan_login", label: "Claude Plan", help: "" }, () => setting);
      const pressing = wrap.querySelector("button").click();
      const before = said.commands.filter(c => c.name === "extension-press").length;
      saved(true);
      await pressing;
      console.log(JSON.stringify({ before,
        after: said.commands.filter(c => c.name === "extension-press").length }));
    """)
    assert said == {"before": 0, "after": 1}


def test_github_displays_a_copyable_device_code_only_while_waiting():
    said = run(r"""
      const link = "https://github.com/login/device";
      pressState = {running: true, code: null, output: "One-time code: ABCD-1234\n", links: [link]};
      const wrap = extensionButton({name: "ghc"}, {id: "login", label: "Connect"});
      const other = extensionButton({name: "other"}, {id: "login", label: "Connect"});
      await new Promise((r) => setTimeout(r, 0));
      const code = wrap.querySelector(".ext-device-code");
      console.log(JSON.stringify({ text: code.querySelector("code")?.textContent,
        copy: code.querySelector("button")?.textContent,
        other: other.querySelector(".ext-device-code").hidden }));
    """)
    assert said == {"text": "ABCD-1234", "copy": "Copy code", "other": True}


def test_a_waiting_sign_in_shows_cancel_and_can_start_again():
    said = run(f"""
      pressState = {{ running: true, output: "Open {LINK}", code: null, links: [{json.dumps(LINK)}] }};
      const wrap = extensionButton({{ name: "ghc" }}, {{ id: "login", label: "Sign in", button: "Log in", help: "" }});
      document.body.appendChild(wrap);
      await new Promise((r) => setTimeout(r, 5));
      const [go, stop] = wrap.querySelectorAll(".side button");
      const waiting = [stop.hidden, go.disabled, go.textContent, wrap.querySelectorAll(".ext-link").length];
      pressState = {{ running: false, stopped: true, output: "", code: null, links: [] }};
      await stop.onclick();
      console.log(JSON.stringify({{ waiting,
        asked: said.commands.filter((c) => c.name === "extension-press-stop").length,
        after: [stop.hidden, go.disabled, go.textContent, wrap.querySelectorAll(".ext-link").length],
        toasts: said.toasts }}));
    """)
    assert said["waiting"] == [False, True, "Waiting\u2026", 1]
    assert said["asked"] == 1
    assert said["after"] == [True, False, "Log in", 0]
    assert "Sign-in cancelled" in json.dumps(said["toasts"])
