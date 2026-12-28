"""Run the real task card/filter/tab code with the page DOM harness."""
import shutil
import subprocess  # nosec B404
from pathlib import Path

import pytest

PAGE = Path(__file__).parent.parent / "flash" / "web" / "index.html"
DOM = Path(__file__).with_name("page_dom.js")


def test_task_filters_remote_labels_literal_result_and_actions():
    node = shutil.which("node")
    if not node:
        pytest.skip("needs Node")
    page = PAGE.read_text(encoding="utf-8")
    snippets = page[page.index("const TASK_STATES ="):
                    page.index("function drawTaskInbox(")]
    script = DOM.read_text(encoding="utf-8") + """
      const assert = require("node:assert/strict");
      const chats = new Map([["c1", {}]]);
      let openedChat = "", confirmed = true;
      const switchTo = id => { openedChat = id; };
      const secs = n => n + "s";
      const agentText = (tag, cls, text) => {const n=el(tag, cls);
        n.textContent=text; return n;};
      const confirmPop = async () => confirmed;
      const openSparkSafe = () => {};
    """ + snippets + """
      const remote = {key:"agent:a", id:"a", kind:"agent", status:"running",
        title:"Inspect PC", source:"Mac", computer:"Agent1", model:"@m",
        execution:"remote_tools", chat:"c1", chat_title:"Code",
        result:"Real <img src=x> result", action:"stop"};
      assert.ok(matchTask(remote, "running", "all", "agent1 @m"));
      assert.ok(matchTask(remote, "all", "agent", "Inspect"));
      assert.equal(matchTask(remote, "scheduled", "all", ""), false);
      assert.equal(taskGroup({status:"unknown",kind:"agent"}),"attention");
      assert.equal(taskGroup({status:"waiting",kind:"flow"}),"attention");
      assert.equal(taskGroup({status:"waiting",kind:"wait"}),"running");
      assert.equal(taskGroup({status:"done",kind:"background"}),"finished");
      let actions = [];
      const card = taskInboxCard(remote, async row => actions.push(row.key),
        new Set());
      assert.ok(card.textContent.includes("Mac → Agent1"));
      assert.ok(card.textContent.includes("Model at source; tools on target"));
      assert.equal(card.querySelector("pre").textContent, remote.result);
      assert.equal(card.querySelectorAll("img").length, 0);
      const buttons = card.querySelectorAll("button");
      assert.equal(buttons[0].textContent, "Open chat");
      buttons[0].click(); assert.equal(openedChat, "c1");
      (async () => {
        confirmed = false; await buttons[1].click();
        assert.deepEqual(actions, []);
        confirmed = true; await buttons[1].click();
        assert.deepEqual(actions, ["agent:a"]);
        const done = taskInboxCard({...remote, status:"done", action:""},
          async () => {}, new Set());
        assert.equal(done.querySelectorAll("button").length, 1);
      })().catch(e => { console.error(e); process.exitCode = 1; });
    """
    subprocess.run([node, "-e", script], check=True,  # nosec B603
                   capture_output=True, text=True)


def test_inbox_keeps_notifications_gated_but_tasks_available():
    node = shutil.which("node")
    if not node:
        pytest.skip("needs Node")
    page = PAGE.read_text(encoding="utf-8")
    snippets = page[page.index('let inboxTab = "";'):
                    page.index("function openSparkSafe(")]
    script = DOM.read_text(encoding="utf-8") + """
      const assert = require("node:assert/strict");
      let restricted = true, inboxCount = 3, shown = "";
      const panelShut = () => restricted;
      const toolPage = (title, draw) => {
        document.body.textContent = ""; draw(document.body);
      };
      const drawTaskInbox = () => { shown = "tasks"; };
      const drawInboxNotifications = () => { shown = "notifications"; };
      const showPage = () => {};
    """ + snippets + """
      drawInboxPage();
      assert.equal(shown, "tasks");
      assert.deepEqual(document.querySelectorAll("button")
        .map(b=>b.textContent), ["Tasks"]);
      restricted = false; inboxTab = "";
      drawInboxPage();
      assert.equal(shown, "notifications");
      assert.deepEqual(document.querySelectorAll("button")
        .map(b=>b.textContent), ["Tasks","Notifications (3)"]);
      document.querySelectorAll("button")[0].click();
      assert.equal(shown, "tasks");
    """
    subprocess.run([node, "-e", script], check=True,  # nosec B603
                   capture_output=True, text=True)
