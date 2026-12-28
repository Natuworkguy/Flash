# ruff: noqa: E501 -- the page's own JavaScript, on lines as it has them
# pylint: disable=C0114,C0116

import json
import shutil
import subprocess  # nosec B404
from pathlib import Path

import pytest

PAGE = Path(__file__).parent.parent / "flash" / "web" / "index.html"

node = shutil.which("node")
pytestmark = pytest.mark.skipif(node is None, reason="needs node")


def piece(page, start):
    at = page.index(start)
    return page[at:page.index("\n}\n", at) + 3]


def run(script, names):
    page = PAGE.read_text(encoding="utf-8")
    code = "".join(piece(page, f"function {name}(") for name in names)
    quiet = page[page.index("const CHESS_TURN_QUIET"):]
    quiet = quiet[:quiet.index("\n") + 1]
    old = page[page.index("const CHESS_OLD_MOVE"):]
    old = old[:old.index("\n") + 1]
    done = subprocess.run(  # nosec B603
        [node, "-"], input=quiet + old + code + script,
        capture_output=True, text=True, encoding="utf-8",
        errors="replace", check=True,
    )
    return json.loads(done.stdout)


def test_the_game_is_written_down_a_row_a_move():
    rows = run(
        """
const game = { start: "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",
  moves: [{ san: "e4" }, { san: "e5" }, { san: "Nf3" }] };
console.log(JSON.stringify(chessTranscript(game)));
""",
        ["chessTranscript"],
    )
    assert rows == [  # nosec B101
        {"n": 1, "white": "e4", "black": "e5"},
        {"n": 2, "white": "Nf3", "black": "", "last": "white"},
    ]


def test_a_game_begun_with_black_to_move_keeps_its_numbers():
    rows = run("""
const game = { start: "8/Q6k/4Q2p/7P/8/8/4B1K1/RN4N1 b - - 4 38",
  moves: [{ san: "Kh8" }, { san: "Qe8#" }] };
console.log(JSON.stringify(chessTranscript(game)));
""", ["chessTranscript"])
    assert rows == [  # nosec B101
        {"n": 38, "white": "", "black": "Kh8"},
        {"n": 39, "white": "Qe8#", "black": "", "last": "white"},
    ]


def test_flash_is_told_its_legal_moves_and_not_to_restate_them():
    said = run("""
const game = { id: "1b155446b28a", side: "white", end: "",
  moves: [{ san: "Qa7+" }], legal: { h7h8: "Kh8" } };
console.log(JSON.stringify(chessMoveMessage(game)));
""", ["chessMoveMessage"])
    assert "game 1b155446b28a" in said  # nosec B101
    assert "It is on the board already." in said  # nosec B101
    assert "legal moves: Kh8." in said  # nosec B101
    assert "Position:" not in said  # nosec B101


def test_a_move_and_its_reply_stay_out_of_the_chat():
    drawn = run(
        """
const drawn = [], remarks = [];
const messagesEl = { appendChild: (n) => { drawn.push(n.what); return n; }, querySelector: () => ({}), querySelectorAll: () => [] };
const userBlock = (e) => ({ what: "user:" + e.text, dataset: {}, querySelector: () => null });
const attachLinkPreviews = () => {};
const assistantBlock = (e) => ({ querySelector: () => null, what: "reply:" + e.text });
const toolCard = (label) => ({ what: "tool:" + label });
const chessRemark = (id, text) => remarks.push([id, text]);
const addResult = () => drawn.push("result");
const ctx = {};
const log = [
  { type: "user", text: "Play chess with me" },
  { type: "tool", label: "ChessGame(new)" },
  { type: "assistant", text: "The game is on." },
  { type: "user", text: "In our chess game (game abc123abc123), I played e4. It is on the board already.", chess: "abc123abc123" },
  { type: "tool", label: "ChessGame(abc123abc123, Kg8)" },
  { type: "result", text: "Error", error: true },
  { type: "tool", label: "ChessGame(abc123abc123, e5)" },
  { type: "result", text: "e5" },
  { type: "assistant", text: "Black played 1...e5. It's your move." },
  { type: "user", text: "In our chess game (game abc123abc123), I played Nf3. Position: x w - - 0 2. Your move." },
  { type: "assistant", text: "" },
  { type: "user", text: "Who is winning?" },
  { type: "assistant", text: "You are." },
];
log.forEach((e, i) => { ctx.index = i; drawEntry(e, ctx); });
console.log(JSON.stringify({ drawn, remarks }));
""",
        ["chessMoveOf", "drawEntry"],
    )
    assert drawn["drawn"] == [  # nosec B101
        "user:Play chess with me", "tool:ChessGame(new)",
        "reply:The game is on.", "user:Who is winning?", "reply:You are.",
    ]
    assert drawn["remarks"] == [  # nosec B101
        ["abc123abc123", ""],
        ["abc123abc123", "Black played 1...e5. It's your move."],
        ["abc123abc123", ""],
    ]
