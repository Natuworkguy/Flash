# ruff: noqa: E501 -- Swift, on lines as window.swift has them
# pylint: disable=C0114,C0116

import json
import shutil
import subprocess  # nosec B404
from pathlib import Path

import pytest

SOURCE = Path(__file__).parent.parent / "flash" / "window.swift"

swiftc = shutil.which("swiftc")
pytestmark = pytest.mark.skipif(swiftc is None, reason="needs swiftc")

# Reads lines of JSON: {"bytes"} for what a broadcast says, or {"moves"} for
# what the lid did in a row of [closed, opens, from, at] (and inside, first).
ASK = """
struct Row: Decodable { let closed: Bool; let opens: Int; let from: String; let at: Double; let inside: Bool?; let first: Bool? }
struct Line: Decodable { let bytes: [UInt8]?; let moves: [Row]? }
func bytes(_ r: Row) -> [UInt8] {
    [0x4C, 0, 7, 0x19, 1, 0x30, 0x20, r.inside ?? true ? 0x55 : 0x2B, 0x98, 0x46, UInt8(r.opens) | (r.closed ? 0x18 : 0x10), 0]
}
while let text = readLine() {
    let line = try JSONDecoder().decode(Line.self, from: Data(text.utf8))
    if let bytes = line.bytes {
        guard let n = CaseNote(bytes) else { print("null"); continue }
        print("[\\(n.model),\\(n.closed),\\(n.opens),\\(n.inside),\\(n.both),\\(n.left ?? -1),\\(n.right ?? -1),\\(n.battery ?? -1),\\(n.charging)]")
    } else {
        var sense = LidSense()
        let said = (line.moves ?? []).map { r in
            sense.take(CaseNote(bytes(r))!, from: r.from, at: r.at, first: r.first ?? false)?.rawValue ?? ""
        }
        print("[" + said.map { "\\"\\($0)\\"" }.joined(separator: ",") + "]")
    }
}
"""


@pytest.fixture(name="ask", scope="module")
def _ask(tmp_path_factory):
    source = SOURCE.read_text(encoding="utf-8")
    part = source[source.index("// case-watch:"):
                  source.index("// case-watch ends")]
    folder = tmp_path_factory.mktemp("lid")
    (folder / "main.swift").write_text(
        "import Foundation\n" + part + ASK, encoding="utf-8")
    subprocess.run(  # nosec B603
        [swiftc, "-o", str(folder / "lid"), str(folder / "main.swift")],
        check=True, timeout=600)

    def ask(*lines):
        done = subprocess.run(  # nosec B603
            [str(folder / "lid")], check=True, timeout=60, text=True,
            input="\n".join(map(json.dumps, lines)) + "\n",
            capture_output=True, encoding="utf-8")
        return [json.loads(line) for line in done.stdout.splitlines()]
    return ask


def _moves(*rows):
    names = ("closed", "opens", "from", "at", "inside", "first")
    return {"moves": [dict(zip(names, r)) for r in rows]}


def test_what_a_broadcast_says(ask):
    said = bytes.fromhex("4c00 0719 01 3020 55 98 46 13 00 05".replace(
        " ", "")) + bytes(16)
    shut = bytearray(said)
    shut[10] = 0x1B
    short, pairing, other = said[:11], bytearray(said), bytearray(said)
    pairing[4] = 0
    other[2] = 0x10
    flat = bytearray(said)
    flat[7], flat[8], flat[9] = 0x75, 0xF8, 0x0F
    assert ask(*({"bytes": list(b)} for b in (
        said, shut, short, pairing, other, flat))) == [
        [0x2030, False, 3, True, True, 90, 80, 60, True],
        [0x2030, True, 3, True, True, 90, 80, 60, True],
        None, None, None,
        [0x2030, False, 3, True, True, 80, -1, -1, False]]


def test_opening_and_closing_are_each_told_once(ask):
    assert ask(_moves(
        (False, 1, "a", 10), (False, 1, "a", 10.2), (True, 1, "a", 14),
        (True, 1, "a", 14.2), (False, 2, "a", 60), (False, 2, "a", 61),
    )) == [["opened", "", "closed", "", "opened", ""]]


def test_shut_and_open_again_at_once_is_a_snap(ask):
    assert ask(_moves(
        (False, 1, "a", 10), (True, 1, "a", 11), (False, 2, "a", 11.8),
        (True, 2, "a", 20), (False, 3, "a", 23),
    ), _moves(
        # The word that it was closed was missed: the count still tells.
        (False, 7, "a", 10), (False, 0, "a", 11), (False, 1, "a", 40),
    )) == [["opened", "closed", "snapped", "closed", "opened"],
           ["opened", "snapped", "opened"]]


def test_a_lid_that_was_open_already_did_nothing(ask):
    assert ask(_moves(
        (False, 4, "a", 1, True, True), (False, 4, "a", 2),
        # Silent for a while, then heard from a new address.
        (False, 4, "b", 90), (True, 4, "b", 91),
    )) == [["", "", "", "closed"]]


def test_an_earbud_out_of_the_case_knows_no_lid(ask):
    assert ask(_moves(
        (True, 4, "a", 1), (False, 5, "a", 2, False), (True, 4, "a", 3),
    )) == [["", "", ""]]


def test_two_that_disagree_are_followed_one_at_a_time(ask):
    rows = [(i % 2 == 0, i % 2, "ab"[i % 2], 10 + i / 10) for i in range(30)]
    assert ask(_moves(*rows)) == [[""] * 30]
