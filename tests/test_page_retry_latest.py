# ruff: noqa: E501 -- the page's own JavaScript, on lines as it has them
# pylint: disable=C0114,C0116

import json
import shutil
import subprocess  # nosec B404
from pathlib import Path

import pytest

PAGE = Path(__file__).parent.parent / "flash" / "web" / "index.html"

node = shutil.which("node")
pytestmark = pytest.mark.skipif(node is None, reason="needs node")

# A small stand-in for the chat's page: blocks in order, each reply with
# its row of actions and a Retry in it.
FAKE_PAGE = """
const order = [];
const Node = { DOCUMENT_POSITION_PRECEDING: 2, DOCUMENT_POSITION_FOLLOWING: 4 };
function make(cls, parent) {
  const n = { cls: new Set(cls.split(" ")), parent, hidden: false, i: order.length };
  n.classList = { add: (c) => n.cls.add(c), remove: (c) => n.cls.delete(c),
    contains: (c) => n.cls.has(c) };
  n.closest = (sel) => { let x = n; while (x && !x.cls.has(sel.slice(1))) x = x.parent; return x || null; };
  n.compareDocumentPosition = (o) => (o.i < n.i ? 2 : 4);
  order.push(n);
  return n;
}
const pick = {
  ".actions.keep": (n) => n.cls.has("actions") && n.cls.has("keep"),
  "[data-reply] .actions:not(.gone)": (n) => n.cls.has("actions") && !n.cls.has("gone") && n.parent && n.parent.cls.has("reply"),
  ".user-wrap": (n) => n.cls.has("user-wrap"),
  ".actions .reply-retry": (n) => n.cls.has("reply-retry"),
};
const messagesEl = { querySelectorAll: (sel) => order.filter(pick[sel]) };
const placeActions = () => {};
function ask() { make("block user-wrap turn", null); }
function answer() {
  const block = make("block reply", null);
  const row = make("actions", block);
  return make("icon-btn reply-retry", row);
}
"""


def run(script):
    page = PAGE.read_text(encoding="utf-8")
    start = page.index("function markLatest(")
    end = page.index("\n}\n", start) + 3
    done = subprocess.run(  # nosec B603
        [node, "-"], input=FAKE_PAGE + page[start:end] + script,
        capture_output=True, text=True, encoding="utf-8",
        errors="replace", check=True,
    )
    return json.loads(done.stdout)


def test_only_the_latest_response_offers_retry():
    shown = run("""
ask(); const first = answer(); ask(); const second = answer(); ask(); const last = answer();
markLatest();
console.log(JSON.stringify([first, second, last].map((b) => !b.hidden)));
""")
    assert shown == [False, False, True]  # nosec B101


def test_a_message_waiting_for_its_answer_leaves_no_retry():
    shown = run("""
ask(); const first = answer(); ask(); const second = answer();
markLatest(); const before = [first, second].map((b) => !b.hidden);
ask(); markLatest();
console.log(JSON.stringify({ before, after: [first, second].map((b) => !b.hidden) }));
""")
    assert shown["before"] == [False, True]  # nosec B101
    assert shown["after"] == [False, False]  # nosec B101


def test_each_reply_row_marks_its_retry_and_new_replies_are_marked():
    page = PAGE.read_text(encoding="utf-8")
    start = page.index("function replyActions(")
    body = page[start:page.index("\n}\n", start)]
    assert 'button("icon-btn reply-retry", "retry", "Retry"' in body  # nosec B101
    # A reply that lands is marked at once, so the one before it hides
    # its Retry.
    assert ('if (entry.type === "assistant") { markLatest(); markSeen(); }'  # nosec B101
            in page)
