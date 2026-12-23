"""The whiteboard: handwritten notes, the user's pen, paper, and its PDF."""

from flash import handwriting, paths, whiteboard


def _fresh(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "FLASH_DIR", tmp_path)
    monkeypatch.setattr(whiteboard, "_boards", {})


def test_handwriting_is_strokes_and_the_same_each_time():
    first, end = handwriting.write("Notes", 0, 20, 20, seed=4)
    again, _ = handwriting.write("Notes", 0, 20, 20, seed=4)
    assert first == again and end > 0  # nosec B101
    assert all(len(s) >= 2 for s in first)  # nosec B101


def test_wrap_keeps_lines_inside_the_room():
    for line in handwriting.wrap("Sam owns the demo and needs the build by "
                                 "Friday at noon", 14, 200):
        assert handwriting.width(line, 14) <= 200 + 14  # nosec B101


def test_notes_are_laid_out_and_read_back(tmp_path, monkeypatch):
    _fresh(tmp_path, monkeypatch)
    heard = []
    whiteboard.on_change(heard.append)
    whiteboard.notes("Planning call", [
        {"heading": "Launch", "points": ["Moved to March 4"]},
        {"heading": "Open", "points": ["Pricing for teams?"]}])
    said = whiteboard.read()
    assert "title [" in said and "'Planning call'" in said  # nosec B101
    assert "point [" in said and "'Moved to March 4'" in said  # nosec B101
    assert heard and heard[-1]["type"] == "whiteboard"  # nosec B101
    kinds = [n["kind"] for n in whiteboard.notes_list()]
    assert kinds == ["title", "heading", "point", "heading", "point"]  # nosec B101
    tops = [min(p[1] for s in i["strokes"] for p in s)
            for i in whiteboard.state()["items"] if i.get("text")]
    assert tops == sorted(tops)  # nosec B101


def test_only_what_is_new_is_sent(tmp_path, monkeypatch):
    _fresh(tmp_path, monkeypatch)
    whiteboard.write("One")
    rev = whiteboard.state()["rev"]
    whiteboard.pen([[[0, 0], [10, 10]]])
    newer = whiteboard.state(rev)
    assert [i["by"] for i in newer["items"]] == ["you"]  # nosec B101
    assert len(newer["ids"]) == 2  # nosec B101


def test_paper_makes_a_pdf_page_per_sheet(tmp_path, monkeypatch):
    _fresh(tmp_path, monkeypatch)
    whiteboard.paper(True)
    whiteboard.write("A line\n" * 3)
    data = whiteboard.pdf()
    assert data.startswith(b"%PDF-1.4") and b"/Count 1" in data  # nosec B101


def test_bad_shapes_and_empty_notes_are_refused(tmp_path, monkeypatch):
    _fresh(tmp_path, monkeypatch)
    assert whiteboard.tool(action="draw", shape="star").startswith("Error")  # nosec B101
    assert whiteboard.tool(action="notes").startswith("Error")  # nosec B101


def test_each_chat_has_its_own_board(tmp_path, monkeypatch):
    _fresh(tmp_path, monkeypatch)
    heard = []
    whiteboard.on_change(heard.append)
    with whiteboard.using("c1"):
        whiteboard.open_board(by="you")
        whiteboard.write("Groceries")
    assert heard[-1]["chat"] == "c1"  # nosec B101
    assert whiteboard.state()["items"] == []  # nosec B101
    with whiteboard.using("c1"):
        assert "Groceries" in whiteboard.read()  # nosec B101
    assert [b["chat"] for b in whiteboard.boards()] == ["c1"]  # nosec B101
    assert whiteboard.exists("c1") and not whiteboard.exists("c2")  # nosec B101
    with whiteboard.using("../x"):
        assert whiteboard.current() == ""  # nosec B101


def _notes(tmp_path, monkeypatch):
    _fresh(tmp_path, monkeypatch)
    whiteboard.notes("Whiteboard Test", [
        {"heading": "A few notes", "points": [
            "Testing the whiteboard feature",
            "Ideas, sketches, and plans can go here",
            "This note is ready for you to edit"]}])


def _inside(inner, outer, room=0.0):
    return (outer[0] <= inner[0] - room and outer[1] <= inner[1] - room
            and outer[2] >= inner[2] + room and outer[3] >= inner[3] + room)


def test_a_box_around_the_notes_holds_all_of_them_with_padding(
    tmp_path, monkeypatch
):
    _notes(tmp_path, monkeypatch)
    written = [
        i for i in whiteboard.state()["items"] if i.get("group") == "g1"
    ]
    said = whiteboard.draw("box", around=["last"], padding=10)
    box = whiteboard.state()["items"][-1]
    assert box["kind"] == "box" and box["id"] in said  # nosec B101
    # The hand wobbles a little, so allow a few points of it.
    assert _inside(
        whiteboard.bounds(written), whiteboard.bounds([box]), 10 - 3
    )  # nosec B101


def test_a_box_around_a_heading_holds_its_points_and_not_the_title(
    tmp_path, monkeypatch
):
    _notes(tmp_path, monkeypatch)
    items = whiteboard.state()["items"]
    part = [i for i in items if i.get("part") == 1]
    title = next(i for i in items if i.get("kind") == "title")
    whiteboard.draw("box", around="A few notes")
    box = whiteboard.bounds([whiteboard.state()["items"][-1]])
    assert _inside(whiteboard.bounds(part), box, 5)  # nosec B101
    assert whiteboard.bounds([title])[3] < box[1]  # nosec B101


def test_a_circle_around_items_holds_them(tmp_path, monkeypatch):
    _notes(tmp_path, monkeypatch)
    point = next(
        i for i in whiteboard.state()["items"] if i.get("kind") == "point"
    )
    whiteboard.draw("circle", around=[point["id"]])
    ring = whiteboard.state()["items"][-1]
    assert _inside(whiteboard.bounds([point]), whiteboard.bounds([ring]), 8)  # nosec B101


def test_an_arrow_between_two_things_runs_edge_to_edge(tmp_path, monkeypatch):
    _notes(tmp_path, monkeypatch)
    whiteboard.write("Later")
    whiteboard.draw("arrow", between=["g1", "g2"])
    arrow = whiteboard.state()["items"][-1]
    start, end = arrow["strokes"][0][0], arrow["strokes"][0][-1]
    g1 = whiteboard.bounds(
        [i for i in whiteboard.state()["items"] if i.get("group") == "g1"]
    )
    g2 = whiteboard.bounds(
        [i for i in whiteboard.state()["items"] if i.get("group") == "g2"]
    )
    assert start[1] >= g1[3] - 3 and end[1] <= g2[1] + 3  # nosec B101


def test_a_highlight_goes_under_the_ink_and_undo_takes_it(
    tmp_path, monkeypatch
):
    _notes(tmp_path, monkeypatch)
    whiteboard.draw("highlight", around="g1.1")
    items = whiteboard.state()["items"]
    mark = next(i for i in items if i["kind"] == "highlight")
    first = min(items.index(i) for i in items if i.get("part") == 1)
    assert items.index(mark) < first and mark["a"] < 1  # nosec B101
    whiteboard.erase(last=True)
    assert all(i["kind"] != "highlight" for i in whiteboard.state()["items"])  # nosec B101


def test_reading_the_board_gives_ids_groups_and_boxes(tmp_path, monkeypatch):
    _notes(tmp_path, monkeypatch)
    said = whiteboard.read()
    assert (
        "g1 (notes) [" in said and "g1.1 (a heading and its points) [" in said
    )  # nosec B101
    assert "i1 title [" in said and "'Whiteboard Test'" in said  # nosec B101


def test_naming_something_not_there_says_so(tmp_path, monkeypatch):
    _notes(tmp_path, monkeypatch)
    import pytest
    with pytest.raises(whiteboard.BoardError):
        whiteboard.draw("box", around=["g9"])


def test_a_board_from_another_chat_is_found_and_copied(tmp_path, monkeypatch):
    _fresh(tmp_path, monkeypatch)
    with whiteboard.using("trip"):
        whiteboard.notes(
            "Lisbon", [{"heading": "Packing", "points": ["Adapter"]}]
        )
    with whiteboard.using("work"):
        whiteboard.notes("Standup", points=["Ship the build"])
    found = whiteboard.find_boards("our chat about the Lisbon trip",
                                   {"trip": "Trip planning", "work": "Work"},
                                   exclude="new")
    assert found[0]["chat"] == "trip" and len(found) == 1  # nosec B101
    with whiteboard.using("new"):
        whiteboard.write("Here first")
        said = whiteboard.bring("trip")
        texts = [i.get("text") for i in whiteboard.state()["items"]]
        assert "Lisbon" in texts and "Here first" in texts and "g2" in said  # nosec B101
        whiteboard.erase("g2")
    with whiteboard.using("trip"):
        assert "Adapter" in whiteboard.read()  # nosec B101


# Layout: what Flash draws must not land on what is already there, words
# stay inside their boxes, and a sheet's margins hold.

from flash import boardart  # noqa: E402

_ECOSYSTEM = [
    {"heading": "Flash · AI brain", "points": [
        "Intelligent core of the ecosystem", "Connects to Isola and Riptide"]},
    {"heading": "Interfaces", "points": [
        "Flash Bot: physical, voice-first replacement",
        "Isola: live transcription of both sides of the conversation, "
        "appearing from the top of the screen"]},
    {"heading": "Capture", "points": ["Ember: watch-based ideas app"]}]
_MIND = (["Flash · AI brain", "Flash Bot → voice", "Isola: live view",
          "Ember: watch ideas", "Riptide: creative studio"],
         [["Flash · AI brain", "Flash Bot → voice"],
          ["Flash · AI brain", "Isola: live view"],
          ["Flash · AI brain", "Ember: watch ideas"],
          ["Flash · AI brain", "Riptide: creative studio", "MCP"]])


def _busy_board():
    whiteboard.notes("My AI Ecosystem", _ECOSYSTEM)
    whiteboard.tool(action="diagram", kind="mind", near="g1",
                    nodes=_MIND[0], edges=_MIND[1])
    whiteboard.tool(
        action="diagram",
        kind="flowchart",
        nodes=[
            "Idea on watch",
            {"id": "home", "text": "At home?", "shape": "diamond"},
            "Sync to Flash",
            "Wait",
        ],
        edges=[
            ["Idea on watch", "home"],
            ["home", "Sync to Flash", "yes"],
            ["home", "Wait", "no"],
        ],
    )
    whiteboard.tool(action="graph", kind="bar", title="Hours a week",
                    labels=["Flash", "Isola", "Riptide"],
                    series=[{"name": "Dec", "values": [20, 6, 9]},
                            {"name": "Nov", "values": [15, 8, 4]}])
    whiteboard.tool(action="graph", kind="pie", labels=["A", "B", "C"],
                    values=[5, 3, 2])
    whiteboard.tool(action="graph", kind="function", fn="x^2 - 3*sin(x)",
                    x_min=-4, x_max=4)
    whiteboard.tool(action="graph", kind="line", labels=["Mon", "Tue", "Wed"],
                    values=[3, 5, 2])
    whiteboard.tool(
        action="diagram",
        kind="timeline",
        nodes=[
            {"text": "Flash started", "when": "2024"},
            {"text": "Isola", "when": "2025"},
        ],
    )
    whiteboard.tool(action="sketch", figure="house", label="Home")


def test_diagrams_graphs_and_sketches_never_land_on_each_other(
    tmp_path, monkeypatch
):
    _fresh(tmp_path, monkeypatch)
    _busy_board()
    assert boardart.overlaps() == []  # nosec B101
    groups = {}
    for item in whiteboard.state()["items"]:
        groups.setdefault(item.get("group"), []).append(item)
    boxes = [whiteboard.bounds(v) for k, v in groups.items() if k]
    for n, a in enumerate(boxes):
        for b in boxes[n + 1:]:
            apart = (
                a[2] <= b[0] or b[2] <= a[0] or a[3] <= b[1] or b[3] <= a[1]
            )
            assert apart, (a, b)  # nosec B101


def test_node_words_stay_inside_their_box(tmp_path, monkeypatch):
    _fresh(tmp_path, monkeypatch)
    _busy_board()
    items = {i["id"]: i for i in whiteboard.state()["items"]}
    inside = [i for i in items.values() if i.get("in")]
    assert inside  # nosec B101
    for words in inside:
        box = items[words["in"]]
        assert _inside(whiteboard.bounds([words]), whiteboard.bounds([box]), 1)  # nosec B101


def test_on_paper_everything_stays_on_the_sheet(tmp_path, monkeypatch):
    _fresh(tmp_path, monkeypatch)
    whiteboard.paper(True)
    _busy_board()
    step = whiteboard.PAGE_H + whiteboard.PAGE_GAP
    for item in whiteboard.state()["items"]:
        x0, y0, x1, y1 = whiteboard.bounds([item])
        assert x0 >= -2 and x1 <= whiteboard.PAGE_W + 2, item["id"]  # nosec B101
        assert int(y0 // step) == int(y1 // step), item["id"]  # nosec B101
    assert boardart.overlaps() == []  # nosec B101


def test_marks_and_emoji_never_come_out_as_question_marks():
    for text in ("Flash · AI → brain", "✅ café 😀 – — ≤ ±", "x² ≈ 4"):
        assert "?" not in handwriting.plain(text)  # nosec B101
        strokes, _ = handwriting.write(text, 0, 0, 20, seed=1)
        assert strokes  # nosec B101
    assert handwriting.plain("Flash · AI → brain") == "Flash · AI → brain"  # nosec B101


def test_changing_the_title_rewrites_it_in_place(tmp_path, monkeypatch):
    _fresh(tmp_path, monkeypatch)
    whiteboard.notes("My AI Ecosystem", _ECOSYSTEM)
    whiteboard.tool(action="notes", title="XN Ecosystem")
    whiteboard.tool(action="change", id="title", text="XN Ecosystem 2")
    titles = [
        i for i in whiteboard.state()["items"] if i.get("kind") == "title"
    ]
    assert [t["text"] for t in titles] == ["XN Ecosystem 2"]  # nosec B101


def test_notes_can_replace_a_group_in_place(tmp_path, monkeypatch):
    _fresh(tmp_path, monkeypatch)
    whiteboard.notes("Plan", [{"heading": "Now", "points": ["one"]}])
    whiteboard.write("Below it")
    top = whiteboard.bounds([i for i in whiteboard.state()["items"]
                             if i.get("group") == "g1"])[1]
    said = whiteboard.tool(action="notes", title="Plan", replace=["g1"],
                           sections=[{"heading": "Now", "points": [
                               "one", "two", "three", "four"]}])
    assert said.startswith("Rewrote")  # nosec B101
    texts = [i.get("text") for i in whiteboard.state()["items"]]
    assert texts.count("Plan") == 1 and "four" in texts  # nosec B101
    new = [i for i in whiteboard.state()["items"] if i.get("text") == "Plan"]
    assert abs(whiteboard.bounds(new)[1] - top) < 2  # nosec B101
    assert boardart.overlaps() == []  # nosec B101


def test_undo_takes_back_flashes_change(tmp_path, monkeypatch):
    _fresh(tmp_path, monkeypatch)
    whiteboard.notes("Plan", [{"heading": "Now", "points": ["one"]}])
    before = [(i["id"], i.get("text")) for i in whiteboard.state()["items"]]
    whiteboard.tool(action="change", id="title", text="Other")
    whiteboard.tool(action="erase", id="g1")
    whiteboard.tool(action="undo")
    whiteboard.tool(action="undo")
    after = [(i["id"], i.get("text")) for i in whiteboard.state()["items"]]
    assert after == before  # nosec B101
    whiteboard.tool(action="undo")
    assert whiteboard.state()["items"] == []  # nosec B101
    assert whiteboard.tool(action="undo").startswith("Error")  # nosec B101


def test_new_words_grow_the_box_and_move_its_arrows(tmp_path, monkeypatch):
    _fresh(tmp_path, monkeypatch)
    whiteboard.tool(action="diagram", kind="flowchart", nodes=["Start", "End"],
                    edges=[["Start", "End"]])
    items = whiteboard.state()["items"]
    box = next(i for i in items if i.get("words") == "Start")
    arrow = next(i for i in items if i.get("link"))
    wide, ends = whiteboard.bounds([box]), arrow["strokes"][0][:1]
    whiteboard.tool(action="change", id="Start",
                    text="Start with a much longer name than before")
    items = {i["id"]: i for i in whiteboard.state()["items"]}
    grown = whiteboard.bounds([items[box["id"]]])
    assert grown[2] - grown[0] > wide[2] - wide[0]  # nosec B101
    words = [i for i in items.values() if i.get("in") == box["id"]]
    assert _inside(whiteboard.bounds(words), grown, 1)  # nosec B101
    assert (
        items[arrow["id"]]["strokes"][0][:1] != ends
        or boardart.overlaps() == []
    )  # nosec B101


def test_an_arrow_can_be_given_as_a_box(tmp_path, monkeypatch):
    _fresh(tmp_path, monkeypatch)
    said = whiteboard.tool(
        action="draw", shape="arrow", x=10, y=400, w=80, h=0
    )
    assert not said.startswith("Error"), said  # nosec B101
    assert whiteboard.tool(action="draw", shape="arrow").startswith(
        "Error: An arrow")  # nosec B101


def test_each_spark_writes_in_its_own_hand(tmp_path, monkeypatch):
    _fresh(tmp_path, monkeypatch)
    assert handwriting.style("Nova") != handwriting.style("Orbit")  # nosec B101
    assert handwriting.style("Nova") == handwriting.style("Nova")  # nosec B101
    with whiteboard.using(whiteboard.team_board("t1"), hand="Nova"):
        whiteboard.write("Hello team")
    with whiteboard.using(whiteboard.team_board("t1"), hand="Orbit"):
        whiteboard.write("Hello team")
        a, b = [i["strokes"] for i in whiteboard.state()["items"]]
    assert a != b  # nosec B101
    assert whiteboard.team_board("t1") == "team-t1"  # nosec B101


_ROCKET = [
    {
        "name": "body",
        "shape": "polygon",
        "points": [[50, 0], [80, 40], [80, 160], [20, 160], [20, 40]],
    },
    {"name": "window", "shape": "circle", "x": 50, "y": 75, "r": 22},
    {
        "name": "left fin",
        "shape": "polygon",
        "points": [[20, 120], [0, 170], [20, 160]],
    },
    {
        "name": "right fin",
        "shape": "polygon",
        "points": [[80, 120], [100, 170], [80, 160]],
    },
    {
        "name": "flame",
        "shape": "curve",
        "color": "clay",
        "points": [[35, 160], [42, 190], [50, 175], [58, 195], [65, 160]],
    },
]


def _held(inner, outer):
    a, b = whiteboard.bounds(inner), whiteboard.bounds(outer)
    return a[0] >= b[0] and a[1] >= b[1] and a[2] <= b[2] and a[3] <= b[3]


def test_a_rocket_is_drawn_in_named_parts_and_words_go_in_its_window(
    tmp_path, monkeypatch
):
    _fresh(tmp_path, monkeypatch)
    whiteboard.notes(
        "Launch day", [{"heading": "Plan", "points": ["Fuel", "Go"]}]
    )
    said = whiteboard.tool(action="sketch", parts=_ROCKET, w=220)
    assert "window" in said and "Error" not in said  # nosec B101
    window = whiteboard._targets("window")
    assert len(window) == 1 and window[0]["name"] == "window"  # nosec B101
    said = whiteboard.tool(action="write", text="Hi Nathan", inside="window")
    assert "inside" in said and "Error" not in said  # nosec B101
    words = [
        i
        for i in whiteboard._load()["items"]
        if i.get("inside") == window[0]["id"]
    ]
    assert words and _held(words, window)  # nosec B101
    assert not boardart.overlaps()  # nosec B101
    assert "inside " + window[0]["id"] in whiteboard.read()  # nosec B101
    # The rocket moves, and its words go with it.
    whiteboard.tool(action="change", id=window[0]["group"], dx=300, dy=40)
    assert _held(words, whiteboard._targets("window"))  # nosec B101


def test_misplaced_words_move_into_the_window_in_one_step(
    tmp_path, monkeypatch
):
    _fresh(tmp_path, monkeypatch)
    whiteboard.tool(action="sketch", parts=_ROCKET, w=220)
    whiteboard.tool(action="write", text="Crew of three")
    line = whiteboard._targets("Crew of three")
    said = whiteboard.tool(action="change", id=line[0]["id"], inside="window")
    assert "Error" not in said and "inside" in said  # nosec B101
    assert _held(
        whiteboard._targets(line[0]["id"]), whiteboard._targets("window")
    )  # nosec B101


def test_words_go_at_an_exact_spot(tmp_path, monkeypatch):
    _fresh(tmp_path, monkeypatch)
    whiteboard.tool(action="sketch", parts=_ROCKET, w=220)
    said = whiteboard.tool(action="write", text="Here", x=400, y=500)
    x0, y0, _, _ = whiteboard.bounds(whiteboard._targets("Here"))
    assert "Error" not in said and abs(x0 - 400) < 6 and abs(y0 - 500) < 8  # nosec B101


def test_words_and_lines_are_replaced_where_they_are(tmp_path, monkeypatch):
    _fresh(tmp_path, monkeypatch)
    whiteboard.tool(action="sketch", parts=_ROCKET, w=220)
    whiteboard.tool(action="write", text="Hi", inside="window")
    window = whiteboard._targets("window")[0]
    said = whiteboard.tool(action="replace", id="window", text="Bye")
    inside = [
        i
        for i in whiteboard._load()["items"]
        if i.get("inside") == window["id"]
    ]
    assert "Error" not in said and [i["text"] for i in inside] == ["Bye"]  # nosec B101
    whiteboard.tool(
        action="draw", shape="arrow", points=[[0, 600], [100, 600]]
    )
    arrow = whiteboard._load()["items"][-1]
    said = whiteboard.tool(
        action="change", id=arrow["id"], points=[[0, 700], [100, 650]]
    )
    after = whiteboard._targets(arrow["id"])[0]
    assert "Error" not in said and whiteboard.bounds([after])[1] > 640  # nosec B101
    whiteboard.write("First line of a note\nSecond line")
    group = whiteboard._load()["items"][-1]["group"]
    said = whiteboard.tool(action="change", id=group, text="One new line")
    left = [
        i
        for i in whiteboard._load()["items"]
        if i.get("group") == group and i.get("text")
    ]
    assert "Error" not in said and [i["text"] for i in left] == [
        "One new line"
    ]  # nosec B101


# Put right in place: what is wrong is changed or rubbed out, and nothing
# that stays is written again.


def _van(day="Friday", *more):
    return [
        {
            "heading": "Now",
            "points": [
                "Call Sam about the venue",
                f"Book the van for {day}",
                "Print the tickets",
                *more,
            ],
        }
    ]


def test_notes_written_over_keep_every_line_that_stays(tmp_path, monkeypatch):
    _fresh(tmp_path, monkeypatch)
    whiteboard.notes("Plan", _van())
    before = {i["id"]: dict(i) for i in whiteboard.state()["items"]}
    rev = whiteboard.state()["rev"]
    # A second time without replace, as happens when talking: the same notes.
    said = whiteboard.tool(
        action="notes", title="Plan", sections=_van("Saturday", "Order lunch")
    )
    assert said.startswith("Rewrote the notes as g1")  # nosec B101
    fresh = whiteboard.state(rev)
    assert [i["text"] for i in fresh["items"]] == [
        "Book the van for Saturday",
        "Order lunch",
    ]  # nosec B101
    assert set(before) <= set(fresh["ids"])  # nosec B101
    for item in whiteboard.state()["items"]:
        if item["id"] in before and "van" not in item.get("text", ""):
            assert item["strokes"] == before[item["id"]]["strokes"]  # nosec B101


def test_lines_pushed_down_are_moved_not_written_again(tmp_path, monkeypatch):
    _fresh(tmp_path, monkeypatch)
    whiteboard.notes("Plan", _van())
    ids = {i.get("text"): i["id"] for i in whiteboard.state()["items"]}
    whiteboard.notes(
        "Plan",
        [
            {
                "heading": "Now",
                "points": ["First of all, eat"] + _van()[0]["points"],
            }
        ],
        replace="g1",
    )
    after = {i.get("text"): i["id"] for i in whiteboard.state()["items"]}
    assert all(after[t] == ids[t] for t in ids)  # nosec B101


def test_other_notes_are_still_added(tmp_path, monkeypatch):
    _fresh(tmp_path, monkeypatch)
    whiteboard.notes("Plan", _van())
    whiteboard.notes(
        "",
        [{"heading": "Later", "points": ["Print the tickets", "Thank Sam"]}],
    )
    texts = [i.get("text") for i in whiteboard.state()["items"]]
    assert "Later" in texts and "Call Sam about the venue" in texts  # nosec B101


def test_a_correction_is_never_written_on_the_board(tmp_path, monkeypatch):
    _fresh(tmp_path, monkeypatch)
    assert not whiteboard.tool(
        action="write", text="Correction fluid"
    ).startswith("Error")  # nosec B101
    whiteboard.clear()
    whiteboard.notes("Plan", _van())
    count = len(whiteboard.state()["items"])
    for text in (
        "Clarification: the van is for Saturday",
        "Correction - Saturday",
        "Update: book the van for Saturday",
    ):
        said = whiteboard.tool(action="write", text=text)
        assert said.startswith("Error") and "in place" in said  # nosec B101
    said = whiteboard.tool(action="notes", sections=[
        {"heading": "Clarification", "points": ["The van is for Saturday"]}])
    assert said.startswith("Error") and "Book the van for Friday" in said  # nosec B101
    assert len(whiteboard.state()["items"]) == count  # nosec B101
    # Something new that only starts alike, and words the user asked for.
    assert "Error" not in whiteboard.tool(
        action="write", text="Update: Leo is coming too"
    )  # nosec B101
    assert "Error" not in whiteboard.tool(
        action="write",
        as_is=True,
        text="Clarification: the van is for Saturday",
    )  # nosec B101


def test_the_same_words_are_not_written_twice_and_several_things_go_at_once(
    tmp_path, monkeypatch
):
    _fresh(tmp_path, monkeypatch)
    whiteboard.notes("Plan", _van())
    assert "already" in whiteboard.tool(
        action="write", text="print the tickets"
    )  # nosec B101
    whiteboard.tool(action="erase", id="i4, i5 and i6")
    left = [
        i.get("text") for i in whiteboard.state()["items"] if i.get("text")
    ]
    assert left == ["Plan", "Now"]  # nosec B101


def test_new_words_of_the_same_length_move_nothing_else(tmp_path, monkeypatch):
    _fresh(tmp_path, monkeypatch)
    whiteboard.notes("Plan", _van())
    rev = whiteboard.state()["rev"]
    whiteboard.tool(action="change", id="Call Sam", text="Ring Joey, gently")
    assert [i["text"] for i in whiteboard.state(rev)["items"]] == [
        "Ring Joey, gently"
    ]  # nosec B101


def test_ids_are_never_used_again_after_a_clear(tmp_path, monkeypatch):
    _fresh(tmp_path, monkeypatch)
    whiteboard.write("One")
    first = whiteboard.state()["ids"]
    whiteboard.clear()
    whiteboard.write("Two")
    assert not set(first) & set(whiteboard.state()["ids"])  # nosec B101
