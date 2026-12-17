"""The whiteboard: handwritten notes, the user's pen, paper, and its PDF."""

from flash import handwriting, paths, whiteboard


def _fresh(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "FLASH_DIR", tmp_path)
    monkeypatch.setattr(whiteboard, "_board", None)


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
    assert "# Planning call" in said and "- Moved to March 4" in said  # nosec B101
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
