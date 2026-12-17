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


def test_a_box_around_the_notes_holds_all_of_them_with_padding(tmp_path, monkeypatch):
    _notes(tmp_path, monkeypatch)
    written = [i for i in whiteboard.state()["items"] if i.get("group") == "g1"]
    said = whiteboard.draw("box", around=["last"], padding=10)
    box = whiteboard.state()["items"][-1]
    assert box["kind"] == "box" and box["id"] in said  # nosec B101
    # The hand wobbles a little, so allow a few points of it.
    assert _inside(whiteboard.bounds(written), whiteboard.bounds([box]), 10 - 3)  # nosec B101


def test_a_box_around_a_heading_holds_its_points_and_not_the_title(tmp_path, monkeypatch):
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
    point = next(i for i in whiteboard.state()["items"] if i.get("kind") == "point")
    whiteboard.draw("circle", around=[point["id"]])
    ring = whiteboard.state()["items"][-1]
    assert _inside(whiteboard.bounds([point]), whiteboard.bounds([ring]), 8)  # nosec B101


def test_an_arrow_between_two_things_runs_edge_to_edge(tmp_path, monkeypatch):
    _notes(tmp_path, monkeypatch)
    whiteboard.write("Later")
    whiteboard.draw("arrow", between=["g1", "g2"])
    arrow = whiteboard.state()["items"][-1]
    start, end = arrow["strokes"][0][0], arrow["strokes"][0][-1]
    g1 = whiteboard.bounds([i for i in whiteboard.state()["items"] if i.get("group") == "g1"])
    g2 = whiteboard.bounds([i for i in whiteboard.state()["items"] if i.get("group") == "g2"])
    assert start[1] >= g1[3] - 3 and end[1] <= g2[1] + 3  # nosec B101


def test_a_highlight_goes_under_the_ink_and_undo_takes_it(tmp_path, monkeypatch):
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
    assert "g1 (notes) [" in said and "g1.1 (a heading and its points) [" in said  # nosec B101
    assert "i1 title [" in said and "'Whiteboard Test'" in said  # nosec B101


def test_naming_something_not_there_says_so(tmp_path, monkeypatch):
    _notes(tmp_path, monkeypatch)
    import pytest
    with pytest.raises(whiteboard.BoardError):
        whiteboard.draw("box", around=["g9"])


def test_a_board_from_another_chat_is_found_and_copied(tmp_path, monkeypatch):
    _fresh(tmp_path, monkeypatch)
    with whiteboard.using("trip"):
        whiteboard.notes("Lisbon", [{"heading": "Packing", "points": ["Adapter"]}])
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
