"""Exercise the production agent pill and result cards with the page DOM."""

import shutil
import subprocess  # nosec B404
from pathlib import Path

import pytest


def test_completed_agent_pill_and_literal_report():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is not installed")
    here = Path(__file__).parent
    page = (here.parent / "flash/web/index.html").read_text(encoding="utf-8")
    prod = page[
        page.index("function renderAgents() {") : page.index(
            "// A model's own name"
        )
    ]
    dom = (here / "page_dom.js").read_text(encoding="utf-8")
    world = r"""
const assert = require("node:assert/strict");
FakeNode.prototype.addEventListener = function() {};
FakeNode.prototype.replaceChildren = function(...kids) {
  this.textContent = ""; kids.forEach(k => this.appendChild(k));
};
document.body.innerHTML =
   '<button id="agents-btn"><i class="pulse-dot"></i>' +
   '<span id="agents-count"></span></button>' +
   '<div id="agent-results"><div id="agent-results-body"></div></div>' +
   '<div id="sparks-btn"><span class="count"></span></div>';
$("#agent-results").hidden = true;
let current = "chat1", view = "chat";
const info = {agents: 0}, bgNow = {agents: []};
const chats = new Map([["chat1", {agent_count: 1, agent_running: 0}],
                       ["chat2", {agent_count: 0, agent_running: 0}]]);
const plural = (n, one) => n + " " + one + (n === 1 ? "" : "s");
const secs = (n) => n + "s";
const pollBackground = () => {}, renderBgBar = () => {};
const closeMenu = () => {}, showOverlay = (e) => { e.hidden = false; };
const hideOverlay = (e) => { e.hidden = true; };
const isOpen = (e) => !e.hidden;
const api = async (path) => {
  assert.equal(path, "/api/agents?chat=chat1");
  return { agents: [{ id: "abc123", status: "done",
      task: "Inspect <b>files</b>", model: "local-model",
      source: "Mac", target: "Agent1", execution: "remote_tools",
      seconds: 1, result: "first line\n<img src=x>second line" }] };
};
"""
    checks = r"""
(async () => {
  renderAgents();
  assert.equal($("#agents-btn").hidden, false);
  assert.equal($("#agents-btn .pulse-dot").hidden, true);
  assert.equal($("#agents-count").textContent, "1 agent result");
  openAgents();
  await refreshAgentResults();
  const card = $(".agent-report-card");
  assert.ok(card, "actual result card rendered");
  assert.equal(card.querySelector(".agent-report-status").textContent,
               "Completed");
  assert.equal(card.querySelector(".agent-route").textContent,
               "From Mac to Agent1 · Model runs at source · tools on target");
  assert.equal(card.querySelector(".agent-report-head b").textContent,
               "Inspect <b>files</b>");
  assert.equal(card.querySelector(".agent-output").textContent,
               "first line\n<img src=x>second line");
  assert.equal(card.querySelectorAll("img").length, 0);
  assert.equal($("#agent-results").hidden, false);
  closeAgentResults();
  assert.equal($("#agent-results-body").textContent, "");
  assert.equal($("#agent-results").hidden, true);
  current = "chat2";
  renderAgents();
  assert.equal($("#agents-btn").hidden, true);
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
    done = subprocess.run(
        [node, "-"],
        input="\n".join([dom, world, prod, checks]),  # nosec B603
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert done.returncode == 0, done.stderr
