"""Small arrivals in the page, and each of them off with Reduce motion."""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

PAGE = Path(__file__).parent.parent / "flash" / "web" / "index.html"
NODE = shutil.which("node")


def _block(page):
    start = page.index("/* More motion:")
    return page[start:page.index("/* Pages: projects and a project", start)]


def test_each_new_animation_is_off_with_reduce_motion():
    block = _block(PAGE.read_text(encoding="utf-8"))
    calm = block[block.index("@media (prefers-reduced-motion: reduce)"):]
    names = (
        ".group-body.unfolding",
        ".loose-body.unfolding",
        ".inbox-badge.bump",
        ".inbox-list.arriving > .inbox-item",
        ".bf-feed.arriving > .bf-card",
        "#incognito-btn",
    )
    for name in names:
        assert name in calm, name
    assert "animation: none" in calm


def test_new_keyframes_are_defined_once():
    page = PAGE.read_text(encoding="utf-8")
    for name in ("unfold", "pill-in", "badge-bump"):
        assert len(re.findall(rf"@keyframes {name} ", page)) == 1, name


@pytest.mark.skipif(NODE is None, reason="needs node")
def test_inbox_badge_bumps_only_when_something_new_lands():
    page = PAGE.read_text(encoding="utf-8")
    start = page.index("function markInbox() {")
    end = page.index("\n}\n", start) + 3
    script = """
const calm = { matches: false };
const classes = new Set();
let bumps = 0;
const badge = { textContent: "", offsetWidth: 1, classList: {
  remove(name) { classes.delete(name); },
  add(name) { classes.add(name); if (name === "bump") bumps += 1; } } };
const $ = () => badge;
let inboxCount = 0;
""" + page[start:end] + """
const seen = [];
const steps = [[2, false], [3, false], [3, false], [1, false], [4, true]];
for (const [count, still] of steps) {
  calm.matches = still;
  inboxCount = count;
  markInbox();
  seen.push([badge.textContent, bumps]);
}
console.log(JSON.stringify(seen));
"""
    out = subprocess.run(
        [NODE, "-e", script], capture_output=True, text=True, check=True
    )
    want = [["2", 0], ["3", 1], ["3", 1], ["1", 1], ["4", 1]]
    assert json.loads(out.stdout) == want
