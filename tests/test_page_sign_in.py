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

# Flash's side: each password manager, on or off, as signin.status says.
WORLD = """
let kept = [
  { key: "1password", name: "1Password", on: false, ready: true,
    note: "Uses the 1Password CLI." },
  { key: "keychain", name: "Keychain", on: false, ready: false,
    note: "The Keychain is only on a Mac." },
];
said.sent = [];
said.answer = (name, arg, body) => {
  if (name === "sign-in-set") {
    said.sent.push(body);
    if (body.source === "nope") throw new Error("There is no such source.");
    kept = kept.map((s) => s.key === body.source ? { ...s, on: body.on } : s);
  }
  return { sources: kept.map((s) => ({ ...s })) };
};
const tick = () => new Promise((r) => setTimeout(r, 0));
const row = (box, key) => box.querySelector(`[data-source="${key}"]`);
"""


def run(script: str):
    page = PAGE.read_text(encoding="utf-8")
    start = page.index("// Signing in with a saved password, in Settings")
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


def test_each_password_manager_is_a_switch_that_starts_off():
    said = run("""
      const box = signInSettings();
      await tick();
      console.log(JSON.stringify({
        heading: texts(box, ".settings-section"),
        names: texts(box, ".sign-in-row .what b"),
        on: ["1password", "keychain"].map(
          (k) => row(box, k).getAttribute("aria-checked")),
        roles: ["1password", "keychain"].map(
          (k) => row(box, k).getAttribute("role")),
        locked: ["1password", "keychain"].map((k) => row(box, k).disabled),
      }));
    """)

    assert said == {  # nosec B101
        "heading": ["Sign-inBeta"],
        "names": ["1Password", "Keychain"],
        "on": ["false", "false"],
        "roles": ["switch", "switch"],
        # One that cannot work here cannot be turned on.
        "locked": [False, True],
    }


def test_a_switch_turns_its_source_on_and_off():
    said = run("""
      const box = signInSettings();
      await tick();
      row(box, "1password").onclick();
      await tick(); await tick();
      const after = row(box, "1password").getAttribute("aria-checked");
      row(box, "1password").onclick();
      await tick(); await tick();
      console.log(JSON.stringify({
        after, sent: said.sent,
        last: row(box, "1password").getAttribute("aria-checked"),
      }));
    """)

    assert said == {  # nosec B101
        "after": "true",
        "sent": [{"source": "1password", "on": True},
                 {"source": "1password", "on": False}],
        "last": "false",
    }


def test_the_sources_are_cards_with_room_between_them():
    page = PAGE.read_text(encoding="utf-8")

    assert (  # nosec B101
        ".sign-in-rows { display: flex; flex-direction: column; gap: 10px;"
        in page)
    assert "body.appendChild(signInSettings());" in page  # nosec B101
