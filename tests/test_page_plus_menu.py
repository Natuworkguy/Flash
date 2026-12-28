"""Run the real composer plus-menu builder with representative extensions."""
import json
import shutil
import subprocess  # nosec B404
from pathlib import Path

import pytest

PAGE = Path(__file__).parent.parent / "flash" / "web" / "index.html"


def test_plus_menu_keeps_other_tools_but_not_riptide_or_email():
    node = shutil.which("node")
    if not node:
        pytest.skip("needs node")
    page = PAGE.read_text(encoding="utf-8")
    fn = page[page.index("function openPlus()"):
              page.index("function openPlusMenu(")]
    script = """
    const icon = x => x, esc = x => x, ICON = {};
    const matchMedia = () => ({matches:false});
    const navigator = {}, canRecordScreen = () => false, canRecord = false;
    const current = null, board = {chats:new Map()}, dockOpen = "";
    const extDocks = () => [
      {ext:"riptide",key:"riptide/board",label:"Riptide"},
      {ext:"other",key:"other/board",label:"Other dock"}];
    const extButtonsAt = () => [
      {extension:"riptide",label:"Open Riptide"},
      {extension:"other",label:"Other button"}];
    const thinkBtn = {getAttribute:()=> "false",dataset:{}};
    const input = {value:""}, me = {team:false};
    const openChatFiles = () => {}, openSkillPicker = () => {};
    const openSparkPicker = () => {}, openEmailComposer = () => {};
    const openPlusMenu = rows => console.log(JSON.stringify(
      rows.map(row => row.html)));
    """ + fn + "\nopenPlus();"
    done = subprocess.run([node, "-e", script], check=True,  # nosec B603
                          capture_output=True, text=True)
    rows = " ".join(json.loads(done.stdout))
    assert "Riptide" not in rows and "Write email" not in rows
    assert all(s in rows for s in ("Attach files", "Whiteboard",
                                   "Other button", "Other dock"))
    assert "function openEmailComposer()" in page
    assert "function openDock(key" in page
