# ruff: noqa: E501 -- page JavaScript
"""The briefing's Open action follows the account's web link."""
import json
import shutil
import subprocess  # nosec B404
from pathlib import Path

import pytest

HERE = Path(__file__).parent
PAGE = HERE.parent / "flash" / "web" / "index.html"
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="needs node")


def test_proton_card_opens_web_on_the_host():
    page = PAGE.read_text(encoding="utf-8")

    def cut(start):
        i = page.index(start)
        return page[i:page.index("\n}\n", i) + 3]

    app = next(line for line in page.splitlines()
               if line.startswith("const mailApp = "))
    source = """
const ON_THIS_COMPUTER = true;
const opened = [], calls = [];
const window = {open: (...args) => opened.push(args)};
const command = (...args) => { calls.push(args); return Promise.resolve({}); };
const briefing = {cards: [
    {kind: "email", app: {}, service: "Proton Mail",
     link: "https://mail.proton.me/"},
    {kind: "email", app: {id: "mail", name: "Mail"}, message_id: "123"}
]};
const toast = () => {};
const showFailure = () => {};
"""
    source += "\n" + app + "\n" + cut("function briefActions(")
    source += cut("function briefAct(") + """
const labels = briefing.cards.map(c => briefActions(c).find(a => a.act === "open").label);
briefAct("open", 0);
briefAct("open", 1);
console.log(JSON.stringify({opened, calls, labels}));
"""
    result = subprocess.run(  # nosec B603
        [NODE, "-"], input=source, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    found = json.loads(result.stdout)
    assert found["opened"] == [
        ["https://mail.proton.me/", "_blank", "noopener"],
    ]
    assert len(found["calls"]) == 1
    assert found["calls"][0][0] == "email-open-app"
    assert found["calls"][0][3]["app"] == "mail"
    assert found["labels"] == ["Open in Proton Mail", "Open in Mail"]
