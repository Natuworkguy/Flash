# pylint: disable=C0114,C0116

import re
from pathlib import Path

PAGE = Path(__file__).parent.parent / "flash" / "web" / "index.html"


def _body(page, name):
    start = re.search(r"(async )?function " + name + r"\(", page).start()
    end = re.search(r"\n(async )?function \w+\(", page[start + 1:]).start()
    return page[start:start + 1 + end]


def test_phone_lives_in_connectors():
    page = PAGE.read_text(encoding="utf-8")
    connectors = _body(page, "drawConnectors")
    general = _body(page, "drawGeneral")
    assert 'class="phone-box"' in connectors  # nosec B101
    assert "drawPhone(" in connectors  # nosec B101
    assert "phone-box" not in general  # nosec B101
    assert "drawPhone(" not in general  # nosec B101


def test_phone_help_points_to_connectors():
    from flash import phone

    assert "Settings, Phone" not in Path(phone.__file__).read_text(  # nosec B101
        encoding="utf-8")


def test_phone_setup_has_steps_and_labelled_boxes():
    page = PAGE.read_text(encoding="utf-8")
    drawn = _body(page, "drawPhone")
    # One way only now: a switch, not a menu of services.
    assert "<select" not in drawn and 'el("select")' not in drawn  # nosec B101
    assert "Google Voice" not in page  # nosec B101
    for step in ("Make a Twilio account", "Get a number with Voice and SMS",
                 "Paste in its details", "Connect it to Flash"):
        assert step in drawn  # nosec B101
    # Every box says what goes in it.
    assert drawn.count("placeholder") >= 2  # nosec B101
    assert "Answer other callers" in drawn  # nosec B101
