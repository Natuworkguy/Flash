"""Chats can be put away under Archived, and downloaded as a file."""

import re
from pathlib import Path

from flash import web

PAGE = (Path(__file__).resolve().parent.parent / "flash" / "web"
        / "index.html").read_text(encoding="utf-8")


def test_an_archived_chat_stays_archived_and_leaves_pinned():
    session = web.Session()
    chat = session.new_chat()
    web.command(session, {"name": "pin", "arg": "on", "chat": chat.id})

    said = web.command(
        session, {"name": "archive", "arg": "", "chat": chat.id}
    )
    assert said == {"archived": True, "pinned": False}  # nosec B101
    assert chat.summary()["archived"] is True  # nosec B101
    assert web.Chat.restore(chat.saved()).archived  # nosec B101

    said = web.command(session, {"name": "archive", "arg": "off",
                                 "chat": chat.id})
    assert said["archived"] is False  # nosec B101
    assert not web.Chat.restore(chat.saved()).archived  # nosec B101


def test_a_chat_downloads_as_markdown_of_what_each_side_said():
    session = web.Session()
    chat = session.new_chat()
    chat.title = "Trip: Lisbon / Porto?"
    chat.log += [
        {"type": "user", "text": "Plan two days",
         "files": [{"name": "map.png"}]},
        {"type": "tool", "name": "search", "text": "hidden step"},
        {"type": "assistant", "text": "Day one: Alfama."},
    ]

    said = web.command(session, {"name": "chat-export", "chat": chat.id})

    assert said["name"] == "Trip Lisbon Porto.md"  # nosec B101
    text = said["text"]
    assert text.startswith("# Trip: Lisbon / Porto?\n")  # nosec B101
    assert "## You\n\nPlan two days\n\n(attached: map.png)" in text  # nosec B101
    assert "## Flash\n\nDay one: Alfama." in text  # nosec B101
    assert "hidden step" not in text  # nosec B101


def test_the_page_lists_archived_chats_apart_and_offers_a_menu():
    assert "!c.archived && (c.log.length" in PAGE  # nosec B101
    assert 'sectionHead("Archived"' in PAGE  # nosec B101
    assert 'pref("archived-chats", "folded")' in PAGE  # nosec B101
    assert "archived: !!c.archived" in PAGE  # nosec B101
    menu = re.search(r"function chatRowMenu\(.*?\n}\n", PAGE, re.S).group(0)
    for words in ("Download as Markdown", "Download as JSON", "Archive",
                  "Unarchive"):
        assert words in menu  # nosec B101
    assert '$("#chats").addEventListener("contextmenu"' in PAGE  # nosec B101
