"""Settings, Memory, Health on the page: what it says before it's on."""

from pathlib import Path

PAGE = Path(__file__).parent.parent / "flash" / "web" / "index.html"


def _health():
    page = PAGE.read_text(encoding="utf-8")
    start = page.index("async function drawHealth(body) {")
    return page[start:page.index("\nfunction drawProfile(", start)]


def test_turning_it_on_says_where_it_goes_first():
    code = _health()
    ask = code.index('title: "Let Flash use your health data?"')
    # What the server says of the model in use, then the change itself.
    assert "${s.goes_to.says}" in code[ask:ask + 200]
    assert "change({ on: true })" in code[ask:ask + 300]
    assert 'title: "Send health data to other models?"' in code


def test_turning_it_off_and_deleting_ask_and_say_what_stays():
    code = _health()
    assert code.count("stay until you delete those chats") == 2
    assert 'command("health-delete")' in code


def test_its_blocks_never_touch():
    page = PAGE.read_text(encoding="utf-8")
    kinds = next(line for line in page.splitlines()
                 if line.startswith(".health-kinds {"))
    foot = next(line for line in page.splitlines()
                if line.startswith(".health-foot {"))
    for rule in (kinds, foot):
        assert "gap:" in rule and "margin: 14px 0" in rule
    assert "justify-content: flex-start" in foot
