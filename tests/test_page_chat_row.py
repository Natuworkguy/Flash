# pylint: disable=C0114,C0116

import re
from pathlib import Path

PAGE = Path(__file__).parent.parent / "flash" / "web" / "index.html"


def test_a_chat_rows_buttons_never_cover_its_title_or_dot():
    page = PAGE.read_text(encoding="utf-8")
    start = page.index('const acts = el("span", "acts");')
    buttons = page[start:page.index("row.appendChild(acts);", start)]
    count = buttons.count('button("",')
    size = int(re.search(r"\.chat \.acts button \{ width: (\d+)px",
                         page).group(1))
    gap = int(re.search(r"\.chat \.acts \{[^}]*gap: (\d+)px", page).group(1))
    right = int(re.search(r"\.chat \.acts \{[^}]*right: (\d+)px",
                          page).group(1))
    room = int(re.search(r"--acts-room: (\d+)px", page).group(1))
    # Wider than the buttons, with a gap before them.
    assert room >= count * size + (count - 1) * gap + right + 6  # nosec B101
    assert "padding-right: var(--acts-room)" in page  # nosec B101
    assert "margin-right: var(--acts-room)" in page  # nosec B101
