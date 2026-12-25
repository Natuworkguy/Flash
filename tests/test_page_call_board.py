# ruff: noqa: E501 -- the page's own JavaScript, on lines as it has them
# pylint: disable=C0114,C0116

import json
import re
import shutil
import subprocess  # nosec B404
from pathlib import Path

import pytest

PAGE = Path(__file__).parent.parent / "flash" / "web" / "index.html"

node = shutil.which("node")


@pytest.mark.skipif(node is None, reason="needs node")
def test_a_call_leaves_one_board_button():
    page = PAGE.read_text(encoding="utf-8")
    i = page.index("function tcBoardButton(")
    script = """
const pad = { hidden: false, setAttribute() {} };
const $ = () => pad, boardUp = () => false, board = {}, tcBoardKey = (t) => t;
const tcDmSpark = (id) => id.startsWith("dm-") ? id.slice(3) : "";
const teamChat = { id: "" }, sparkCall = { on: false, team: "" };
const hidden = (chat, call) => { teamChat.id = chat; sparkCall.on = !!call; sparkCall.team = call; tcBoardButton(); return pad.hidden; };
""" + page[i:page.index("\n}\n", i) + 3] + """
console.log(JSON.stringify([hidden("t1", ""), hidden("t1", "t1"), hidden("t1", "t2"), hidden("dm-s", ""), hidden("dm-s", "dm-s")]));
"""
    done = subprocess.run(  # nosec B603
        [node, "-"], input=script, capture_output=True, text=True,
        encoding="utf-8", errors="replace", check=True)
    # In the chat's header: a team's board, except on a call with that team.
    assert json.loads(done.stdout) == [False, True, False, True, True]


def test_voice_modes_own_board_button_is_not_in_a_call():
    page = PAGE.read_text(encoding="utf-8")
    hidden = [rule for rule in re.findall(r"([^{}]+)\{ display: none; \}", page)
              if ".sc #voice .voice-orb" in rule]
    assert hidden and ".sc #voice .voice-board" in hidden[0]
    # The call's own stays, minimised too.
    call = page[page.index('<div id="spark-call"'):]
    assert call[:call.index("</section>")].count("sc-board") == 1
    assert ".sc-wrap.mini .sc-board" not in page
