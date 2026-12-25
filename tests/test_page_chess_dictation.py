# ruff: noqa: E501 -- JavaScript, as it is written on the page
"""Chess dictation uses actual legal moves, not an LLM guess."""
import json
import shutil
import subprocess  # nosec B404
from pathlib import Path

import pytest

from flash import chess

PAGE = Path(__file__).parent.parent / "flash" / "web" / "index.html"
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="needs node")


def function(page, name):
    start = page.index(f"function {name}(")
    if page[start - 6:start] == "async ":
        start -= 6
    return page[start:page.index("\n}\n", start) + 3]


def run(script, names, world=""):
    page = PAGE.read_text(encoding="utf-8")
    constants = page[page.index("const CHESS_GLYPH ="):page.index("function chessBoard(")]
    output = subprocess.run(  # nosec B603
        [NODE, "-"], input=world + constants + "\n" + "".join(function(page, n) for n in names) + "\n" + script,
        capture_output=True, text=True, encoding="utf-8", check=True, timeout=15,
    )
    return json.loads(output.stdout)


def matches(game, *words):
    return run(
        f"const game = {json.dumps(game)}; console.log(JSON.stringify({json.dumps(words)}.map(w => chessSpokenMove(game, w))));",
        ["chessBoard", "chessSpokenMove"],
    )


def test_spoken_squares_and_piece_names_resolve_legal_moves():
    game = chess.new_game("g")
    got = matches(game, "pawn to e4", "Pawn to E four.", "e2 to e4", "please move the knight from G one to F three", "night F3", "Nf3", "a four", "move a pawn to bee three", "pawn to e for")
    assert [m["move"] for m in got] == ["e2e4", "e2e4", "e2e4", "g1f3", "g1f3", "g1f3", "a2a4", "b2b3", "e2e4"]


def test_an_illegal_move_or_other_sentence_is_not_guessed():
    got = matches(chess.new_game("g"), "pawn to e5", "rook to e4", "pawn takes e4", "pawn to e4 or d4", "not pawn to e4", "", "knight from g to f3", "open the web browser")
    assert all("error" in m and "move" not in m for m in got)


def test_ambiguity_requests_a_start_square_and_promotion_choice():
    knights = chess.new_game("g", start="4k3/8/8/8/8/8/8/1N2KN2 w - - 0 1")
    got = matches(knights, "knight to d2", "knight from b1 to d2", "knight b to d2")
    assert "More than one" in got[0]["error"]
    assert got[1]["move"] == "b1d2"
    assert "error" in got[2]
    promotion = chess.new_game("g", start="8/4P2k/8/8/8/8/8/4K3 w - - 0 1")
    got = matches(promotion, "pawn to e8", "pawn to e8 promote to queen", "e8=N")
    assert "More than one" in got[0]["error"]
    assert [m["move"] for m in got[1:]] == ["e7e8q", "e7e8n"]


def test_castle_and_en_passant_and_black_moves():
    castle = chess.new_game("g", start="4k3/8/8/8/8/8/8/R3K2R w KQ - 0 1")
    got = matches(castle, "castle", "castle kingside", "castle queen side", "O-O")
    assert "More than one" in got[0]["error"]
    assert [m["move"] for m in got[1:]] == ["e1g1", "e1c1", "e1g1"]
    passant = chess.new_game("g", start="4k3/8/8/3pP3/8/8/8/4K3 w - d6 0 1")
    assert matches(passant, "pawn takes d6")[0]["move"] == "e5d6"
    black = chess.play_move(chess.new_game("g", side="black"), "e4", "flash")
    assert matches(black, "pawn to e five")[0]["move"] == "e7e5"


def test_turn_cue_is_not_repeated_on_the_same_position():
    game = chess.new_game("g")
    reply = chess.play_move(chess.play_move(game, "e4", "user"), "e5", "flash")
    got = run(
        f"const game = {json.dumps(game)}, reply = {json.dumps(reply)}; chessAnnounceTurn(game); chessAnnounceTurn(game); chessAnnounceTurn(reply); chessAnnounceTurn(reply); console.log(JSON.stringify(pings));",
        ["chessAnnounceTurn"],
        "const chessTurnCues = new Map(), pings = []; const chessCue = (name) => { pings.push(name); return true; };\n",
    )
    assert got == ["turn", "turn"]


WORLD = """
let chessDictation = null, current = "chat1", view = "chat", meeting = null, heard = "", stale = false;
const voice = {on:false}, sparkCall = {on:false}, canRecord = true;
const pings = [], sent = [], statuses = [];
const s = {open:true, moving:false};
const card = {isConnected: true, _chess:s, querySelector: () => ({} )};
const document = {hidden:false, querySelectorAll: () => [card]};
const chessVoiceStatus = (card, text, kind) => statuses.push([text, kind || ""]);
const chessVoiceButton = () => {}, chessCue = (event) => pings.push(event), chessAnnounceTurn = () => pings.push("turn");
const stopWake = () => {}, wakeWanted = () => false, toast = () => {}, startWake = () => {};
const command = async () => ({remote_stt:false});
const chessRecord = async () => new Int16Array(100);
const base64Of = () => "pcm";
const speechApi = async (path, body) => { sent.push([path, body]); if (stale) current = "chat2"; return {text:heard}; };
const chessGameMove = async (card, move) => { pings.push("moved"); sent.push(["move", move]); return true; };
"""


@pytest.mark.parametrize("heard,wanted", [("pawn to e4", "e2e4"), ("pawn to e9", None)])
def test_mic_sends_only_one_legal_move_and_reports_transcript(heard, wanted):
    got = run(
        f"s.game = {json.dumps(chess.new_game('g'))}; heard = {json.dumps(heard)}; (async () => {{ await chessDictate(card); console.log(JSON.stringify({{pings,sent,statuses}})); }})();",
        ["chessBoard", "chessSpokenMove", "chessVoiceCurrent", "chessVoiceFinish", "chessDictate"], WORLD,
    )
    assert got["pings"] == ["turn", "heard", "moved" if wanted else "trouble"]
    assert got["sent"][0][0] == "/api/voice/hear"
    assert got["sent"][1:] == ([["move", wanted]] if wanted else [])
    assert heard in got["statuses"][-1][0]
    assert got["statuses"][-1][1] == ("right" if wanted else "wrong")


def test_transcript_arriving_after_a_chat_switch_is_ignored():
    got = run(
        f"s.game = {json.dumps(chess.new_game('g'))}; heard = 'pawn to e4'; stale = true; (async () => {{ await chessDictate(card); console.log(JSON.stringify({{pings,sent,cleared:!chessDictation}})); }})();",
        ["chessBoard", "chessSpokenMove", "chessVoiceCurrent", "chessVoiceFinish", "chessDictate"], WORLD,
    )
    assert got["cleared"] and got["pings"] == ["turn", "heard"]
    assert len(got["sent"]) == 1


def test_capture_ends_after_speech_and_releases_the_mic():
    result = run("""
(async () => {
  const rec = {card:{}}, clip = chessRecord(rec);
  await new Promise(r => setImmediate(r));
  for (let i=0;i<5;i++) part(new Int16Array(1600), .001);
  for (let i=0;i<4;i++) part(new Int16Array(1600), .15);
  for (let i=0;i<9;i++) part(new Int16Array(1600), .001);
  const pcm = await clip;
  console.log(JSON.stringify({len:pcm.length, stopped}));
})();
""", ["chessRecord"], """
const VOICE_RATE = 16000, pingCtx = null;
let part, stopped = 0;
const chessVoiceCurrent = () => true, chessVoiceStatus = () => {};
const voiceMic = async (f) => { part = f; return () => stopped++; };
""")
    assert result["stopped"] == 1 and result["len"] >= 16000


def test_mic_opening_after_cancellation_releases_the_late_stream():
    result = run("""
(async () => {
  const rec = {card:{}}, clip = chessRecord(rec);
  rec.resolve(null);
  opened(() => stopped++);
  const pcm = await clip;
  await new Promise(r => setImmediate(r));
  console.log(JSON.stringify({pcm, stopped}));
})();
""", ["chessRecord"], """
let opened, stopped = 0;
const chessVoiceCurrent = () => false, chessVoiceStatus = () => {};
const voiceMic = () => new Promise(r => opened = r);
""")
    assert result == {"pcm": None, "stopped": 1}
