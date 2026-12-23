"""A whiteboard on paper: what is printed again once the board changes,
what the user is told to change, and boards printed before it was kept."""

# pylint: disable=C0114,C0116,W0212

import re
import time
import zlib
from pathlib import Path

import pytest

from flash import boardart, boardprint, paths, tools, whiteboard


@pytest.fixture(autouse=True)
def fresh(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / "Documents").mkdir(parents=True)
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.setattr(paths, "FLASH_DIR", tmp_path / "flash")
    monkeypatch.setattr(whiteboard, "_boards", {})
    monkeypatch.setattr(boardprint, "_looked", set())
    monkeypatch.setattr(boardprint, "_made", {})
    return home


def fill(parts=8):
    whiteboard.notes(
        "Launch plan",
        [
            {
                "heading": f"Part {n}",
                "points": [
                    f"Point {n}.{k} about the launch" for k in range(6)
                ],
            }
            for n in range(parts)
        ],
    )


def print_it(which=""):
    made = boardprint.sheets(which)
    assert boardprint.printed(made["token"])  # nosec B101
    return made


def page(up, n):
    return next(p for p in up["pages"] if p["n"] == n)


def as_printed_before(items, paper):
    """The PDF Flash printed a board from before it kept track of prints."""

    streams = []

    def op(item, stroke, dx, dy, s):
        r, g, b = boardprint._ink(item)
        pts = [((p[0] - dx) * s, 792 - (p[1] - dy) * s) for p in stroke]
        return (
            f"{r:.2f} {g:.2f} {b:.2f} RG {item['w'] * s:.2f} w "
            f"{pts[0][0]:.1f} "
            f"{pts[0][1]:.1f} m "
            + " ".join(f"{x:.1f} {y:.1f} l" for x, y in pts[1:])
            + " S"
        )

    x0, y0, x1, y1 = whiteboard.bounds(items)
    if paper:
        for n in range(whiteboard.pages()):
            top = n * 832
            streams.append(
                "\n".join(
                    op(i, s, 0, top, 1.0)
                    for i in items
                    for s in i["strokes"]
                    if any(top <= p[1] <= top + 792 for p in s)
                )
            )
    else:
        left, y = x0 - 10, y0 - 10
        scale = min(1.0, 504 / (x1 - left + 10))
        room = 684 / scale
        while y < y1 + 10:
            streams.append(
                "\n".join(
                    op(i, s, left - 54 / scale, y - 54 / scale, scale)
                    for i in items
                    for s in i["strokes"]
                    if any(y <= p[1] <= y + room for p in s)
                )
            )
            y += room
    return whiteboard.pdf_document(streams, "Launch plan")


@pytest.mark.parametrize("paper", [False, True])
def test_only_the_pages_that_changed_print_again(paper):
    if paper:
        whiteboard.paper(True)
    fill()
    first = print_it()
    assert first["numbers"] == [1, 2, 3] and first["todo"] == ""  # nosec B101
    assert boardprint.updates()["print"] == []  # nosec B101
    whiteboard.tool(
        action="change", id="Point 6.2", text="Point 6.2 moved to May"
    )
    whiteboard.tool(action="erase", id="Point 7.0")
    whiteboard.write("One more thing")
    up = boardprint.updates()
    assert up["print"] == [3] and up["same"] == [1, 2]  # nosec B101
    words = page(up, 3)["changes"]
    assert (
        "Change “Point 6.2 about the launch” to “Point 6.2 moved to May”."
        in words
    )  # nosec B101
    assert "Cross out “Point 7.0 about the launch”." in words  # nosec B101
    assert "Add “One more thing” under “Point 7.5 about the launch”." in words  # nosec B101
    again = print_it()
    assert again["numbers"] == [3] and again["again"] == [3]  # nosec B101
    assert again["pdf"].count(b"/Type /Page ") == 1 and len(again["svg"]) == 1  # nosec B101
    assert again["after"] == "Swap out your old page 3. Keep pages 1 and 2."  # nosec B101
    assert boardprint.updates()["say"] == "Your printed copy is up to date."  # nosec B101


def test_a_board_stopped_halfway_gets_its_new_pages_later():
    fill(2)
    print_it()
    whiteboard.write("\n".join(f"Written later, line {n}" for n in range(60)))
    up = boardprint.updates()
    whats = [p["what"] for p in up["pages"]]
    assert whats[0] == "changed" and set(whats[1:]) == {"new"}  # nosec B101
    assert (
        "Add " in page(up, 1)["changes"][0]
        and "lines under" in page(up, 1)["changes"][0]
    )  # nosec B101
    # The first page is split just where it was, so it still fits the rest.
    assert boardprint.sheets("")["count"] == len(whats)  # nosec B101


def test_the_split_stays_put_when_the_board_grows_wider():
    fill()
    print_it()
    whiteboard.write("Off to the side", x=1500, y=60)
    up = boardprint.updates()
    assert up["same"] == [1, 2, 3] and up["print"] == [4]  # nosec B101
    assert (
        "right of page 1" in page(up, 4)["place"] or page(up, 4)["place"] == ""
    )  # nosec B101


def test_undo_makes_the_copy_good_again_and_so_does_a_print_that_failed():
    fill()
    made = print_it()
    whiteboard.tool(action="change", id="Part 0", text="Part zero")
    assert boardprint.updates()["print"] == [1]  # nosec B101
    whiteboard.undo()
    assert boardprint.updates()["print"] == []  # nosec B101
    assert boardprint.not_printed(made["token"])  # nosec B101
    assert boardprint.updates() is None  # nosec B101


def test_a_copy_of_a_board_the_user_cleared_is_let_go():
    fill()
    print_it()
    whiteboard.clear(by="you")
    whiteboard.write("Something else")
    assert boardprint.updates() is None  # nosec B101
    whiteboard.undo()
    whiteboard.undo()
    assert boardprint.updates()["print"] == []  # nosec B101


def test_flash_writing_the_board_over_still_counts_against_the_copy():
    fill(1)
    print_it()
    whiteboard.clear()
    whiteboard.notes("Launch plan", [{"heading": "Part 0", "points": [
        "Point 0.0 about the launch", "Another plan"]}])
    up = boardprint.updates()
    assert up["print"] == [1]  # nosec B101
    said = " ".join(page(up, 1)["changes"])
    assert "Add “Another plan”" in said and "again" not in said  # nosec B101


@pytest.mark.parametrize(
    "paper,nudged", [(False, False), (True, False), (False, True)]
)
def test_an_old_board_finds_the_copy_flash_printed_it_from(
    fresh, paper, nudged
):
    if paper:
        whiteboard.paper(True)
    fill()
    whiteboard.tool(
        action="diagram",
        kind="flowchart",
        near="g1",
        nodes=["Start", "Ship"],
        edges=[["Start", "Ship"]],
    )
    folder = fresh / "Documents" / "Flash"
    folder.mkdir()
    (folder / "Launch plan.pdf").write_bytes(
        as_printed_before(whiteboard._load()["items"], paper))
    whiteboard.tool(
        action="change", id="Point 6.2", text="Point 6.2 moved to May"
    )
    whiteboard.tool(action="erase", id="Point 7.1")
    if nudged:
        # As a reword used to leave what is under it: a hair lower.
        items = whiteboard._load()["items"]
        at = next(
            n
            for n, i in enumerate(items)
            if i.get("text") == "Point 6.2 moved to May"
        )
        low = whiteboard.bounds([items[at]])[3]
        boardart._move(
            [i for i in items if whiteboard.bounds([i])[1] > low], 0, 1.7
        )
    whiteboard._load().pop("print", None)
    seen = whiteboard.state()["print"]
    assert seen["known"] == "file"  # nosec B101
    changed = [p["n"] for p in seen["pages"] if p["what"] == "changed"]
    assert changed == seen["print"] and len(changed) == 1  # nosec B101
    words = page(seen, changed[0])["changes"]
    assert words == [  # nosec B101
        "The line under “Point 6.1 about the launch” now reads “Point 6.2 "
        "moved to May”.",
        "Cross out the line under “Point 7.0 about the launch”.",
    ]


def test_another_boards_file_or_one_saved_to_keep_is_not_taken_for_a_copy():
    fill()
    keep = whiteboard.pdf()
    assert not boardprint.read_copy(keep, time.time())  # nosec B101
    other = as_printed_before(whiteboard._load()["items"], False)
    whiteboard.clear(by="you")
    whiteboard.notes(
        "Shopping", points=["Milk", "Eggs", "Bread and butter for Sunday"]
    )
    assert not boardprint.read_copy(other, time.time())  # nosec B101


def test_an_old_board_with_no_file_goes_by_when_it_was_printed():
    fill()
    now = time.time()
    for item in whiteboard._load()["items"]:
        item["at"] = now - 7200
    said = tools._print_board({"pages": "changed"})
    assert said.startswith("Error") and "when they printed it" in said  # nosec B101
    whiteboard.tool(action="change", id="Point 0.3", text="Point 0.3 is new")
    whiteboard.write("Written after")
    assert [s["last"] for s in boardprint.sittings()] == [  # nosec B101
        "“Point 7.5 about the launch”", "“Written after”"]
    up = boardprint.printed_at(now - 3600)
    assert up["known"] == "time" and up["print"] == [1, 3]  # nosec B101
    assert "now reads “Point 0.3 is new”" in page(up, 1)["changes"][0]  # nosec B101
    assert page(up, 3)["changes"] == [  # nosec B101
        "Add “Written after” under “Point 7.5 about the launch”."]
    assert "can't be named" in boardprint.to_do(up)  # nosec B101
    with pytest.raises(whiteboard.BoardError):
        boardprint.printed_at(now - 90000)


def test_a_time_is_read_as_people_say_it():
    at = time.localtime(boardprint.moment("2025-03-04 21:40"))
    assert (at.tm_mon, at.tm_mday, at.tm_hour, at.tm_min) == (3, 4, 21, 40)  # nosec B101
    for said in ("9:40 PM", "9:40pm", "9 p.m.", "Mar 4 at 9:40 PM"):
        at_ = boardprint.moment(said)
        assert time.localtime(at_).tm_hour == 21 and at_ <= time.time() + 61  # nosec B101
    with pytest.raises(whiteboard.BoardError):
        boardprint.moment("a while ago")


def test_flash_prints_the_changed_pages_and_says_what_to_change(monkeypatch):
    fill()
    sent = []
    monkeypatch.setattr(tools, "_printers", lambda: (["Desk"], "Desk"))
    monkeypatch.setattr(
        tools, "remote_answer", lambda q: sent.append(q) or "y"
    )
    real = tools.subprocess.run

    def run(command, **kw):
        if command[0] != "lp":
            return real(command, **kw)
        assert Path(command[-1]).read_bytes().startswith(b"%PDF")  # nosec B101
        return tools.subprocess.CompletedProcess(
            command, 0, "request id is Desk-1", ""
        )

    monkeypatch.setattr(tools.subprocess, "run", run)
    said = tools.whiteboard_tool(action="print")
    assert said.startswith("Sent to Desk") and "every page of 3" in said  # nosec B101
    said = tools.whiteboard_tool(
        action="change", id="Point 6.2", text="Point 6.2 moved to May"
    )
    assert "out of date now: Page 3 changed. Keep pages 1 and 2." in said  # nosec B101
    said = tools.whiteboard_tool(action="print")
    assert "page 3 of 3" in sent[-1] and "Page 3 (it starts with" in said  # nosec B101
    assert "to “Point 6.2 moved to May”" in said  # nosec B101
    assert "out of date" not in tools.whiteboard_tool(action="read")  # nosec B101
    monkeypatch.setattr(tools, "remote_answer", lambda q: "n")
    whiteboard.write("More")
    assert tools.whiteboard_tool(action="print").startswith("Not printed")  # nosec B101
    assert boardprint.updates()["print"]  # nosec B101


def test_with_no_printer_the_print_window_is_asked_for(monkeypatch):
    fill(1)
    heard = []
    whiteboard.on_change(heard.append)
    monkeypatch.setattr(tools, "_printers", lambda: ([], ""))
    said = tools.whiteboard_tool(action="print")
    assert "print window" in said and "don't say it has printed" in said  # nosec B101
    assert heard[-1] == {
        "type": "whiteboard-print",
        "chat": "",
        "pages": "all",
    }  # nosec B101
    assert boardprint.updates() is None  # nosec B101


def test_a_page_cut_falls_between_lines():
    fill(12)
    layout = boardprint.layout_of(whiteboard._load())
    cuts = [r[1] for r in list(layout["rows"].values())[:-1]]
    boxes = [whiteboard.bounds([i]) for i in whiteboard._load()["items"]]
    assert cuts and not any(b[1] < c < b[3] for c in cuts for b in boxes)  # nosec B101


def test_paper_keeps_every_line_on_a_sheet_after_changes():
    fill()
    whiteboard.tool(
        action="diagram",
        kind="flowchart",
        near="g1",
        nodes=["Start", "Ship"],
        edges=[["Start", "Ship"]],
    )
    whiteboard.paper(True)
    whiteboard.tool(
        action="change",
        id="Point 1.1",
        text="Point 1.1 " + "goes on and on " * 12,
    )
    step = whiteboard.PAGE_H + whiteboard.PAGE_GAP
    for item in whiteboard._load()["items"]:
        x0, y0, x1, y1 = whiteboard.bounds([item])
        assert x0 > 20 and x1 < whiteboard.PAGE_W - 20, item["id"]  # nosec B101
        assert int(y0 // step) == int(y1 // step), item["id"]  # nosec B101
        assert y1 % step < whiteboard.PAGE_H - 20, item["id"]  # nosec B101
    before = [i["rev"] for i in whiteboard._load()["items"]]
    whiteboard.paper(False)
    whiteboard.paper(True)
    assert [i["rev"] for i in whiteboard._load()["items"]] == before  # nosec B101


def test_the_pdf_holds_every_stroke():
    fill()
    data = whiteboard.pdf()
    drawn = 0
    for m in re.finditer(
        rb"/Length (\d+) /Filter /FlateDecode >>\nstream\n", data
    ):
        drawn += zlib.decompress(data[m.end():m.end() + int(m[1])]).count(
            b" RG "
        )
    assert drawn == sum(len(i["strokes"]) for i in whiteboard._load()["items"])  # nosec B101
