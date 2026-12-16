# pylint: disable=C0114,C0116

import json
import re
import shutil
import subprocess  # nosec B404
from pathlib import Path

import pytest

PAGE = Path(__file__).parent.parent / "flash" / "web" / "index.html"

node = shutil.which("node")
pytestmark = pytest.mark.skipif(node is None, reason="needs node")


def head_script() -> str:
    page = PAGE.read_text(encoding="utf-8")
    head = page[:page.index("</head>")]
    found = re.search(r"<script>\n(.*?)</script>", head, re.S)
    assert found  # nosec B101
    return found.group(1)


def held_back(path: str) -> bool:
    """Whether the main pane is held back when the page opens at PATH."""

    code = "\n".join([
        "const classes = new Set();",
        "const document = { documentElement: { classList: {"
        " add: (c) => classes.add(c) } } };",
        f"const location = {{ pathname: {json.dumps(path)} }};",
        head_script(),
        "console.log(JSON.stringify([...classes]));",
    ])
    done = subprocess.run(  # nosec B603
        [node, "-"], input=code, capture_output=True, text=True,
        encoding="utf-8", errors="replace", check=True,
    )
    return "route-wait" in json.loads(done.stdout)


@pytest.mark.parametrize("path", [
    "/c/0123abcd", "/settings", "/settings/usage", "/sparks", "/briefing",
    "/x/flash-watch/watch", "/p/89abcdef",
])
def test_a_reload_away_from_a_new_chat_holds_the_new_chat_back(path):
    assert held_back(path)  # nosec B101


def test_a_new_chat_shows_at_once():
    assert not held_back("/")  # nosec B101
    assert not held_back("")  # nosec B101


def test_the_held_pane_is_hidden_and_shows_once_drawn():
    page = PAGE.read_text(encoding="utf-8")
    assert "html.route-wait main { visibility: hidden; }" in page  # nosec B101
    load = page[page.index("async function loadState()"):]
    load = load[:load.index("\n}\n")]
    # Shown only after the page the address names is drawn.
    assert load.index("routeShown") > load.index("drawChat()")  # nosec B101
    assert load.index("routeShown") > load.index("routeTo(")  # nosec B101


def test_a_page_that_cannot_load_still_shows():
    page = PAGE.read_text(encoding="utf-8")
    start = page.index("function routeShown()")
    end = page.index("\n}\n", start) + 3
    code = "\n".join([
        "const classes = new Set(['route-wait']);",
        "const document = { documentElement: { classList: {"
        " add: (c) => classes.add(c), remove: (c) => classes.delete(c),"
        " contains: (c) => classes.has(c) } } };",
        page[start:end],
        "routeShown(); routeShown();",
        "console.log(JSON.stringify([...classes]));",
    ])
    done = subprocess.run(  # nosec B603
        [node, "-"], input=code, capture_output=True, text=True,
        encoding="utf-8", errors="replace", check=True,
    )
    assert json.loads(done.stdout) == ["route-in"]  # nosec B101
    # The first load failing shows the pane, with the reason.
    assert "routeShown(); showFailure(error)" in page  # nosec B101
    assert "setTimeout(routeShown," in page  # nosec B101
