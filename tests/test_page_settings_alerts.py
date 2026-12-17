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
needs_node = pytest.mark.skipif(node is None, reason="needs node")

# The dot on Settings and the arrow inside it come from one list, so the
# arrow shows exactly when the dot does.
WORLD = r"""
let info = {};
const btn = document.createElement("button");
btn.setAttribute("id", "settings-btn");
document.body.appendChild(btn);
let drawn = 0;
const drawAlertArrow = () => { drawn += 1; };
"""


def run(script: str):
    page = PAGE.read_text(encoding="utf-8")
    start = page.index("function settingsAlerts() {")
    end = page.index("let alertAt = 0;")
    sync = page.index("function syncSettingsAlerts() {")
    sync_end = page.index("function drawAlertArrow(")
    code = "\n".join([
        DOM.read_text(encoding="utf-8"),
        WORLD,
        page[start:end],
        page[sync:sync_end],
        f"(() => {{ {script} }})();",
    ])
    done = subprocess.run(  # nosec B603
        [node, "-"], input=code, capture_output=True, text=True,
        encoding="utf-8", errors="replace", check=True,
    )
    return json.loads(done.stdout)


@needs_node
def test_an_update_puts_the_dot_and_one_stop_for_the_arrow():
    said = run("""
      info.update = { available: true, state: "idle", label: "v2.5" };
      syncSettingsAlerts();
      const list = settingsAlerts();
      console.log(JSON.stringify({ dot: btn.classList.contains("has-update"),
        keys: list.map((a) => a.key), tabs: list.map((a) => a.tab),
        name: list[0].name, drawn }));
    """)
    assert said == {"dot": True, "keys": ["update"], "tabs": ["general"],
                    "name": "Update to v2.5", "drawn": 1}


@needs_node
@pytest.mark.parametrize("update", [
    {"available": False, "state": "idle"},
    {"available": True, "state": "updated"},
    {"available": True, "state": "restarting"},
    None,
])
def test_nothing_waiting_means_no_dot_and_no_arrow(update):
    said = run(f"""
      btn.classList.add("has-update");
      info.update = {json.dumps(update)};
      syncSettingsAlerts();
      console.log(JSON.stringify({{ dot: btn.classList.contains("has-update"),
        count: settingsAlerts().length }}));
    """)
    assert said == {"dot": False, "count": 0}


@needs_node
def test_a_switch_of_channel_names_the_switch():
    said = run("""
      info.update = { available: true, state: "idle", switching: true,
                      label: "dev 1a2b3c4" };
      console.log(JSON.stringify({ name: settingsAlerts()[0].name }));
    """)
    assert said == {"name": "Switch to dev 1a2b3c4"}
