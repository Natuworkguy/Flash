# pylint: disable=C0114,C0116

import json
import shutil
import subprocess  # nosec B404
from pathlib import Path

import pytest

PAGE = Path(__file__).parent.parent / "flash" / "web" / "index.html"

node = shutil.which("node")
pytestmark = pytest.mark.skipif(node is None, reason="needs node")

# The page's wait for a restart, with Flash's answers scripted and time
# running fast: ANSWERS is what each look at /api/state gets, in turn.
WORLD = """
const said = { looks: 0, reloaded: false, toasts: [] };
let waitingForRestart = false;
const location = { reload() { said.reloaded = true; } };
const toast = (text) => said.toasts.push(text);
const realTimeout = setTimeout;
setTimeout = (fn) => realTimeout(fn, 0);
let clock = 0;
Date.now = () => (clock += 100);
async function api() {
  const next = ANSWERS[Math.min(said.looks, ANSWERS.length - 1)];
  said.looks += 1;
  if (next instanceof Error) throw next;
  return next;
}
"""


def run(answers: str) -> dict:
    page = PAGE.read_text(encoding="utf-8")
    start = page.index("async function waitForRestart()")
    end = page.index("function markThemeCards()", start)
    code = "\n".join([
        f"const ANSWERS = {answers};",
        WORLD,
        page[start:end],
        "(async () => { await waitForRestart(); "
        "console.log(JSON.stringify(said)); })()"
        ".catch((e) => console.log(JSON.stringify({ error: String(e) })));",
    ])
    done = subprocess.run(  # nosec B603
        [node, "-"], input=code, capture_output=True, text=True,
        encoding="utf-8", errors="replace", check=True,
    )
    said = json.loads(done.stdout)
    assert "error" not in said, said.get("error")  # nosec B101
    return said


OLD = '{ boot: "a", status: { update: { state: "restarting" } } }'
NEW = '{ boot: "b", status: { update: { state: "idle" } } }'


def test_a_restart_quicker_than_a_look_still_reloads_the_page():
    # Flash was gone and back between two looks: never seen away.
    said = run(f"[{OLD}, {OLD}, {NEW}]")
    assert said["reloaded"]  # nosec B101
    assert not said["toasts"]  # nosec B101


def test_seen_going_away_then_back_reloads():
    said = run(f'[{OLD}, new Error("Failed to fetch"), {NEW}]')
    assert said["reloaded"]  # nosec B101


def test_the_old_flash_still_restarting_is_waited_for():
    said = run(f"[{OLD}]")
    assert not said["reloaded"]  # nosec B101
    assert said["toasts"] == [  # nosec B101
        "Flash did not come back. Start it again in your terminal."]
