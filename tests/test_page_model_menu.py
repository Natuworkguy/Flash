# pylint: disable=C0114,C0116

import json
import shutil
import subprocess  # nosec B404
from pathlib import Path

import pytest

PAGE = Path(__file__).parent.parent / "flash" / "web" / "index.html"

node = shutil.which("node")
pytestmark = pytest.mark.skipif(node is None, reason="needs node")


def shown(*answers: str) -> list:
    page = PAGE.read_text(encoding="utf-8")
    start = page.index("const modelsShown = ")
    end = page.index("// The menu opens at once with the hosts.", start)
    code = "\n".join([
        page[start:end],
        f"console.log(JSON.stringify([{', '.join(answers)}]"
        ".map(modelsShown)));",
    ])
    done = subprocess.run(  # nosec B603
        [node, "-"], input=code, capture_output=True, text=True,
        encoding="utf-8", errors="replace", check=True,
    )
    return json.loads(done.stdout)


CHECKING = ('{ models: ["@chatgpt/a", "llama3"], reachable: true, '
            'loading: [{ provider: "chatgpt", first: false }] }')


def test_the_same_answer_while_checking_draws_nothing_new():
    # Asked again every second and a half while an extension checks: an
    # answer that shows the same leaves the list, and its scroll, alone.
    first, again = shown(CHECKING, CHECKING)
    assert first == again  # nosec B101


def test_a_change_it_shows_is_drawn():
    before, done, more = shown(
        CHECKING,
        '{ models: ["@chatgpt/a", "llama3"], reachable: true, loading: [] }',
        '{ models: ["@chatgpt/a", "@chatgpt/b", "llama3"], reachable: true, '
        'loading: [{ provider: "chatgpt", first: false }] }',
    )
    assert before != done and before != more  # nosec B101


def test_a_redrawn_menu_keeps_its_scroll():
    page = PAGE.read_text(encoding="utf-8")
    start = page.index("function drawModelMenu(")
    body = page[start:page.index("async function pickSystemOne(", start)]
    kept = body.index("const scrolled = redrawn ? menuEl.scrollTop : 0;")
    removed = body.index("if (redrawn) { menuEl.remove(); menuEl = null; }")
    put_back = body.index("if (redrawn) menuEl.scrollTop = ")
    # Read before the old menu goes, put back after the new one's
    # selection is set (which would otherwise scroll to it).
    assert kept < removed < put_back  # nosec B101
    assert put_back > body.index("menuEl.redraw(); }\n  else")  # nosec B101


def parts(*calls: str) -> list:
    page = PAGE.read_text(encoding="utf-8")
    start = page.index("function modelParts(")
    end = page.index("\n}\n", start) + 3
    code = "\n".join([
        "const esc = (s) => s;",
        page[start:end],
        f"console.log(JSON.stringify([{', '.join(calls)}]));",
    ])
    done = subprocess.run(  # nosec B603
        [node, "-"], input=code, capture_output=True, text=True,
        encoding="utf-8", errors="replace", check=True,
    )
    return json.loads(done.stdout)


def test_a_model_under_its_extension_goes_without_its_name():
    bare, full = parts('modelParts("@chatgpt/gpt-6.1-sol", true)',
                       'modelParts("@chatgpt/gpt-6.1-sol")')
    assert "@chatgpt/" not in bare and "gpt-6.1-sol" in bare  # nosec B101
    assert "@chatgpt/" in full  # nosec B101


def test_shorter_names_in_the_tree_start_on():
    page = PAGE.read_text(encoding="utf-8")
    assert 'pref("tree-bare", "1") === "1"' in page  # nosec B101
