# pylint: disable=C0114,C0116

import json
import shutil
import subprocess  # nosec B404
from pathlib import Path

import pytest

PAGE = Path(__file__).parent.parent / "flash" / "web" / "index.html"

node = shutil.which("node")
pytestmark = pytest.mark.skipif(node is None, reason="needs node")


def test_stop_shows_stopped_before_flash_answers():
    page = PAGE.read_text(encoding="utf-8")
    start = page.index("function stoppedHere(")
    end = page.index("function stopReply(", start)
    code = "\n".join([
        "let current = 'a'; const drawn = [];",
        "const renderChats = () => drawn.push('chats');",
        "const drawStreaming = () => drawn.push('stream');",
        "const updateSend = () => drawn.push('send');",
        "const markLatest = () => {};",
        page[start:end],
        "const chat = { id: 'a', busy: true, queued: false, "
        "partial: 'So far', thinking: 'hm' };",
        "stoppedHere(chat);",
        "console.log(JSON.stringify({ chat, drawn }));",
    ])
    done = subprocess.run(  # nosec B603
        [node, "-"], input=code, capture_output=True, text=True,
        encoding="utf-8", errors="replace", check=True,
    )
    said = json.loads(done.stdout)
    chat = said["chat"]
    assert chat["busy"] is False and chat["stopping"] is True  # nosec B101
    # What it had said stays on the page.
    assert chat["partial"] == "So far"  # nosec B101
    assert "send" in said["drawn"]  # nosec B101


def test_nothing_more_is_drawn_once_stopped_until_flash_says():
    page = PAGE.read_text(encoding="utf-8")
    assert ('case "token": if (chat.stopping) return;'  # nosec B101
            in page)
    assert ('case "thinking": if (chat.stopping) return;'  # nosec B101
            in page)
    busy = page.index('case "busy":')
    # Flash's own word on the turn takes over again.
    assert "chat.stopping = false;" in page[busy:busy + 120]  # nosec B101
    # A list of chats read meanwhile does not bring it back as working.
    assert "busy: c.busy && !known.stopping" in page  # nosec B101
    start = page.index("function stopReply(")
    body = page[start:page.index("\n}\n", start)]
    assert body.index("stoppedHere(chat)") < body.index(  # nosec B101
        'command("stop")')
