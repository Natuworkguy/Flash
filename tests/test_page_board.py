# ruff: noqa: E501 -- the page's own JavaScript, on lines as it has them
"""The whiteboard on the page: what is written and rubbed out, and how fast."""

# pylint: disable=C0114,C0116

import json
import shutil
import subprocess  # nosec B404
from pathlib import Path

import pytest

PAGE = Path(__file__).parent.parent / "flash" / "web" / "index.html"

node = shutil.which("node")
pytestmark = pytest.mark.skipif(node is None, reason="needs node")

HEAD = """
const board = { chat: "c1", items: [], gone: [], rev: 0, el: null };
const boardRun = () => {}, boardNote = () => {};
const now = Date.now() / 1000;
const line = (id, text, rev, long = 100, at = now) => ({ id, text, rev, at, by: "flash", strokes: [[[0, 0], [long, 0]]] });
const answer = (rev, ids, items, more = {}) => ({ rev, chat: "c1", ids, items, camera: { x: 0, y: 0, zoom: 1 }, pace: 2, ...more });
const writing = () => board.items.filter((i) => i.shown < i.total).map((i) => i.text);
"""


def part(page, name):
    start = page.index(f"function {name}(")
    return page[start:page.index("\n}\n", start) + 3]


def run(script):
    page = PAGE.read_text(encoding="utf-8")
    code = "const BOARD_PACE = 2.4;\n" + "".join(
        part(page, name)
        for name in ("boardLength", "boardBounds", "boardTake", "boardWrite")
    )
    done = subprocess.run(  # nosec B603
        [node, "-"],
        input=HEAD + code + script,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )
    return json.loads(done.stdout)


def test_an_answer_that_comes_late_rubs_nothing_out():
    out = run("""
boardTake(answer(3, ["a", "b", "c"], [line("a", "one", 1), line("b", "two", 2), line("c", "three", 3)]));
boardTake(answer(2, ["a", "b"], [line("a", "one", 1), line("b", "two", 2)]));
boardTake({ ...answer(9, [], []), chat: "other" });
console.log(JSON.stringify({ items: board.items.length, gone: board.gone.length, rev: board.rev }));
""")
    assert out == {"items": 3, "gone": 0, "rev": 3}  # nosec B101


def test_new_words_in_place_rub_out_only_the_old_ones():
    out = run("""
boardTake(answer(2, ["a", "b"], [line("a", "one", 1), line("b", "two", 2)]), true);
boardTake(answer(3, ["a", "b"], [line("b", "TWO", 3)]));
const first = { gone: board.gone.map((g) => g.text), writing: writing() };
board.gone = []; boardWrite(99);
const moved = line("a", "one", 4); moved.strokes = [[[0, 50], [100, 50]]];
boardTake(answer(4, ["a", "b"], [moved]));
console.log(JSON.stringify({ first, gone: board.gone.length, writing: writing() }));
""")
    assert out == {"first": {"gone": ["two"], "writing": ["TWO"]}, "gone": 0,  # nosec B101
                   "writing": []}


def test_each_thing_takes_the_same_time_however_long():
    out = run("""
const time = () => { let t = 0; while (boardWrite(0.05) && t < 60) t += 0.05; return Math.round(t * 10) / 10; };
boardTake(answer(1, ["a"], [line("a", "short", 1, 40)])); const short = time();
boardTake(answer(2, ["a", "b", "c"], [line("b", "long", 2, 9000), line("c", "and its second line", 2, 5000)])); const long = time();
boardTake(answer(4, ["a", "b", "c", "d", "e"], [line("d", "x", 3, 10), line("e", "y", 4, 700)])); const two = time();
console.log(JSON.stringify({ short, long, two }));
""")
    assert abs(out["short"] - 2) < 0.15 and abs(out["long"] - 2) < 0.15  # nosec B101
    assert abs(out["two"] - 4) < 0.2  # nosec B101


def test_something_moved_while_it_is_written_goes_on_from_there():
    out = run("""
boardTake(answer(1, ["a"], [line("a", "one", 1, 100)])); boardWrite(1);
boardTake(answer(2, ["a"], [line("a", "one", 2, 200)]));
console.log(JSON.stringify(Math.round(board.items[0].shown)));
""")
    assert out == 100  # nosec B101


def test_the_board_offers_a_picture_and_the_print_window():
    page = PAGE.read_text(encoding="utf-8")
    assert "Picture (PNG)" in page and "w.print();" in page  # nosec B101
    assert "app.flashPrint.postMessage" in page  # nosec B101
    # The page and Flash's app on a Mac agree on the name.
    swift = (PAGE.parent.parent / "window.swift").read_text(encoding="utf-8")
    assert 'name: "flashPrint"' in swift and "window.flashPrinted(" in swift  # nosec B101
