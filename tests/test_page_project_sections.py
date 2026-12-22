# pylint: disable=C0114,C0116

from pathlib import Path

PAGE = Path(__file__).parent.parent / "flash" / "web" / "index.html"


def _project_page(page):
    start = page.index("function drawProject() {")
    return page[start:page.index("function showProjects(nav) {", start)]


def test_each_section_of_a_project_folds_away():
    code = _project_page(PAGE.read_text(encoding="utf-8"))
    for key, title in (("instructions", "Instructions"), ("memory", "Memory"),
                       ("sparks", "Sparks"), ("chats", "Chats")):
        assert f'projectSection("{key}", "{title}"' in code  # nosec B101
    # The old headings that could not fold are gone.
    assert 'el("div", "section-label"' not in code  # nosec B101


def test_a_folded_section_is_remembered():
    code = _project_page(PAGE.read_text(encoding="utf-8"))
    helper = code[code.index("function projectSection("):]
    assert 'savePref(prefKey, folded ? "folded" : "open")' in helper  # nosec B101
    assert 'pref(prefKey, "open") === "folded"' in helper  # nosec B101
    assert "aria-expanded" in helper  # nosec B101


def test_a_folded_sections_body_is_hidden_and_spaced():
    page = PAGE.read_text(encoding="utf-8")
    assert ".proj-sec.folded .proj-sec-body { display: none; }" in page  # nosec B101
    assert ".proj-sec { margin-bottom: 22px; }" in page  # nosec B101
