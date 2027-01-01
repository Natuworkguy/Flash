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
        [NODE, "-"], input="const window = {};\n" + world + constants + "\n" + "".join(function(page, n) for n in names) + "\n" + script,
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
const voice = {on:false}, sparkCall = {on:false}, canRecord = true, chessCanRecord = true;
const pings = [], sent = [], statuses = [], captures = [], chessTurnCues = new Map();
let statusChecks = 0, resumeCount = 0, pending = null, deferred = false;
const s = {open:true, moving:false, chat:"chat1"};
const card = {isConnected:true, _chess:s, querySelector: () => ({hidden:true})};
const document = {hidden:false, querySelectorAll: () => [card]};
const chessVoiceStatus = (card, text, kind) => statuses.push([text, kind || ""]);
const chessVoiceButton = () => {}, chessCue = (event) => {pings.push(event); return true;};
const stopWake = () => {}, wakeWanted = () => true, toast = () => {}, startWake = () => resumeCount++;
const command = async () => { statusChecks++; return {remote_stt:false}; };
const chessRecord = (rec) => new Promise(resolve => { captures.push(rec); rec.resolve = resolve; });
const base64Of = () => "pcm";
const speechApi = async (path, body) => { sent.push([path, body]); if (deferred) return new Promise(resolve => {pending = resolve;}); return {text:heard}; };
let after;
const chessGameMove = async (card, move) => { pings.push("moved"); sent.push(["move", move]); s.game = after; s.open = false; return true; };
const setInterval = () => 1, clearInterval = () => {};
const flush = () => new Promise(r => setImmediate(r));
const give = async (text) => {heard=text; chessDictation.rec.resolve(new Int16Array(100)); await flush();};
"""

MODE_FUNCTIONS = [
    "chessBoard", "chessSpokenMove", "chessAnnounceTurn", "chessVoiceModeCurrent",
    "chessVoiceOwnTurn", "chessVoiceCurrent", "chessVoicePause", "chessCancelDictation",
    "chessVoiceShow", "chessVoiceTick", "chessVoiceTurn", "chessDictate",
]


def games():
    first = chess.new_game("g")
    moved = chess.play_move(first, "e4", "user")
    reply = chess.play_move(moved, "e5", "flash")
    second = chess.play_move(reply, "Nf3", "user")
    return f"const first={json.dumps(first)}, moved={json.dumps(moved)}, reply={json.dumps(reply)}, second={json.dumps(second)};\n"


def test_continuous_dictation_pauses_and_resumes_and_retries():
    got = run(games() + """
s.game=first; after=moved;
(async () => {
  await chessDictate(card); const mode=chessDictation; await give("pawn to e4");
  chessVoiceTick(mode); const afterFirst={count:captures.length, mic:!!mode.rec, enabled:chessDictation===mode};
  s.game=reply; s.open=true; after=second; chessVoiceTick(mode);
  await give("rook to z9"); const invalid=statuses.at(-1);
  mode.retryAt=0; chessVoiceTick(mode); await give("knight to f3");
  const waiting={count:captures.length,mic:!!mode.rec,enabled:chessDictation===mode};
  await chessDictate(card); chessVoiceTick(mode);
  console.log(JSON.stringify({pings,sent,afterFirst,invalid,waiting,checks:statusChecks,resumeCount,stopped:!chessDictation}));
})();
""", MODE_FUNCTIONS, WORLD)
    assert got["pings"] == ["turn", "heard", "moved", "turn", "heard", "trouble", "heard", "moved"]
    assert [x for x in got["sent"] if x[0] == "move"] == [["move", "e2e4"], ["move", "g1f3"]]
    assert got["afterFirst"] == {"count": 1, "mic": False, "enabled": True}
    assert got["waiting"] == {"count": 3, "mic": False, "enabled": True}
    assert "rook to z9" in got["invalid"][0] and got["invalid"][1] == "wrong"
    assert got["checks"] == 1 and got["resumeCount"] == 1 and got["stopped"]


def test_transcript_arriving_after_a_chat_switch_is_ignored():
    got = run(games() + """
s.game=first; after=moved; deferred=true;
(async () => {
  await chessDictate(card); const mode=chessDictation; await give("pawn to e4");
  current="chat2"; chessVoiceTick(mode); pending({text:"pawn to e4"}); await flush();
  console.log(JSON.stringify({pings,sent,cleared:!chessDictation,cap:captures.length}));
})();
""", MODE_FUNCTIONS, WORLD)
    assert got["cleared"] and got["pings"] == ["turn", "heard"]
    assert len(got["sent"]) == 1 and got["cap"] == 1


def test_enabled_on_flash_turn_waits_and_stops_at_game_end():
    got = run(games() + """
s.game=moved; s.open=false;
(async () => {
  await chessDictate(card); const mode=chessDictation; chessVoiceTick(mode);
  const waiting=captures.length;
  s.game=reply; s.open=true; chessVoiceTick(mode); const open=captures.length;
  s.game={...reply,end:"stalemate"}; s.open=false; chessVoiceTick(mode);
  console.log(JSON.stringify({waiting,open,stopped:!chessDictation,pings,sent}));
})();
""", MODE_FUNCTIONS, WORLD)
    assert got == {"waiting": 0, "open": 1, "stopped": True, "pings": ["turn"], "sent": []}


def test_mic_conflict_ends_the_session_and_ignores_late_transcription():
    got = run(games() + """
s.game=first; after=moved; deferred=true;
(async () => {
  await chessDictate(card); const mode=chessDictation; await give("pawn to e4");
  voice.on=true; chessVoiceTick(mode); pending({text:"pawn to e4"}); await flush();
  console.log(JSON.stringify({pings,sent,cleared:!chessDictation,resumeCount}));
})();
""", MODE_FUNCTIONS, WORLD)
    assert got["cleared"] and got["pings"] == ["turn", "heard"]
    assert len(got["sent"]) == 1 and got["resumeCount"] == 0


def test_capture_ends_after_speech_and_releases_the_mic():
    result = run("""
(async () => {
  const rec = {card:{},mode:{}}, clip = chessRecord(rec);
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
const chessVoiceCurrent = () => true, chessVoiceShow = () => {};
const voiceMic = async (f) => { part = f; return () => stopped++; };
""")
    assert result["stopped"] == 1 and result["len"] >= 16000


def test_mic_opening_after_cancellation_releases_the_late_stream():
    result = run("""
(async () => {
  const rec = {card:{},mode:{}}, clip = chessRecord(rec);
  rec.resolve(null);
  opened(() => stopped++);
  const pcm = await clip;
  await new Promise(r => setImmediate(r));
  console.log(JSON.stringify({pcm, stopped}));
})();
""", ["chessRecord"], """
let opened, stopped = 0;
const chessVoiceCurrent = () => false, chessVoiceShow = () => {};
const voiceMic = () => new Promise(r => opened = r);
""")
    assert result == {"pcm": None, "stopped": 1}


def test_common_pawn_mishearings_are_only_normalized_as_piece_names():
    got = matches(chess.new_game("g"), "pollen to f4", "one to f4", "pon to f4", "one to f5", "I saw pollen to f4", "pawn to f one")
    assert [m.get("move") for m in got] == ["f2f4", "f2f4", "f2f4", None, None, None]
    promotion = chess.new_game("g", start="8/4P2k/8/8/8/8/8/4K3 w - - 0 1")
    assert "More than one" in matches(promotion, "pollen to e8")[0]["error"]


def test_native_bridge_uses_pcm_and_stops_on_cancellation():
    got = run("""
(async () => {
  const rec = {mode:{}}, clip = chessNativeRecord(rec);
  await new Promise(r => setTimeout(r, 420));
  chessNativePending.get(1)("AQD//w==", "");
  const data = Array.from(await clip);
  const later = {mode:{}}, pending = chessNativeRecord(later);
  later.resolve();
  await new Promise(r => setTimeout(r, 420));
  console.log(JSON.stringify({data, cancelled:await pending, calls, pending:chessNativePending.size}));
})();
""", ["chessNativeRecord"], """
let chessNativeRound = 0;
const chessNativePending = new Map(), calls = [];
window.webkit = {messageHandlers:{flashChessMic:{postMessage: v => calls.push(v)}}};
const chessVoiceCurrent = () => true, chessVoiceShow = () => {};
""")
    assert got["data"] == [1, -1]
    assert got["cancelled"] is None and got["pending"] == 0
    assert got["calls"] == [{"action": "start", "id": 1}, {"action": "stop", "id": 1}, {"action": "stop", "id": 2}]


def test_expand_animates_board_and_restores_same_game_with_reduced_motion():
    got = run("""
const calls = [], button = {dataset:{}}, classes = new Set();
const card = {
  _chess:{game:{id:"g", fen:"saved"}}, querySelector: selector => selector === ".chess-board" ? board : button,
  classList:{toggle:(_, on) => { if (on) classes.add("full"); else classes.delete("full"); }},
  replaceWith: home => calls.push("placeholder"),
  focus: () => calls.push("focused")
};
const board = {
  getBoundingClientRect: () => classes.has("full") ? {left:120,top:80,width:700} : {left:12,top:200,width:300},
  getAnimations: () => [],
  animate: (frames, timing) => calls.push([frames[0].transform, timing.duration])
};
const document = {
 createComment: () => ({replaceWith: () => calls.push("restored")}),
 body:{appendChild:() => calls.push("expanded"),classList:{toggle:()=>{}}},
 querySelector:()=>null
};
const icon = x => x;
let reduced = false;
const matchMedia = () => ({matches:reduced});
chessFull(card,true);
chessFull(card,false);
reduced=true;
chessFull(card,true);
console.log(JSON.stringify({calls, game:card._chess.game, classes:[...classes], label:button.ariaLabel}));
""", ["chessFull"])
    assert got["game"] == {"id": "g", "fen": "saved"}
    assert got["classes"] == ["full"] and got["label"] == "Exit full screen"
    assert len([event for event in got["calls"] if isinstance(event, list)]) == 2
    assert "restored" in got["calls"]
