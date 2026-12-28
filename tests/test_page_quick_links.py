"""Exercise the actual sidebar markup and disclosure code."""
import shutil
import subprocess  # nosec B404
from pathlib import Path

import pytest

PAGE = Path(__file__).parent.parent / "flash" / "web" / "index.html"
DOM = Path(__file__).with_name("page_dom.js")


def test_quick_links_fold_and_reload_without_hiding_settings():
    node = shutil.which("node")
    if not node:
        pytest.skip("needs Node for the page's JavaScript")
    page = PAGE.read_text(encoding="utf-8")
    start = page.index('    <div class="side-foot">')
    end = page.index("  </aside>", start)
    footer = page[start:end]
    functions = page[page.index("function foldQuickLinks("):
                     page.index("// Recents folds away")]
    init = page[page.index('$("#quick-links-toggle i").innerHTML'):
                page.index('$("#viewer-download").innerHTML',
                           page.index('$("#quick-links-toggle i").innerHTML'))]
    script = DOM.read_text(encoding="utf-8") + f"""
    const assert = require("node:assert/strict");
    const saved = new Map();
    const pref = (key, fallback) => saved.get(key) ?? fallback;
    const savePref = (key, value) => saved.set(key, value);
    let reflows = 0;
    const rosterMore = () => reflows++;
    const footer = {footer!r};
    {functions}
    function load() {{
      document.body.innerHTML = footer;
      // HTML's hidden attribute is reflected by the real DOM, but our small
      // stand-in stores it separately.
      $("#servers-btn").hidden = true;
      {init}
    }}
    load();
    const b = () => $("#quick-links-toggle");
    const group = () => $("#quick-links");
    const server = () => $("#servers-btn");
    const open = () => $("#phone-btn");
    const help = () => $("#keys-btn");
    const settings = () => $("#settings-btn");
    assert.equal(b().getAttribute("aria-expanded"), "true");
    assert.equal(b().getAttribute("aria-controls"), group().id);
    assert.equal(group().hidden, false);
    assert.equal(b().getAttribute("type"), "button");
    assert.equal(settings().closest("#quick-links"), null);
    let clicked = [];
    for (const btn of [server(), open(), help(), settings()])
      btn.onclick = () => clicked.push(btn.id);
    // Team / remote browser: its server row is unavailable independently.
    assert.equal(server().hidden, true);
    b().click();
    assert.equal(b().getAttribute("aria-expanded"), "false");
    assert.equal(group().hidden, true);
    assert.equal(settings().hidden, false);
    settings().click();
    b().click();
    assert.equal(group().hidden, false);
    assert.equal(server().hidden, true);
    open().click();
    help().click();
    assert.deepEqual(clicked, ["settings-btn", "phone-btn", "keys-btn"]);
    // A permitted server can also become available while the group is shut.
    b().click();
    server().hidden = false;
    b().click();
    assert.equal(server().hidden, false);
    server().click();
    assert.equal(clicked.at(-1), "servers-btn");
    b().click();
    load();
    assert.equal(b().getAttribute("aria-expanded"), "false");
    assert.equal(group().hidden, true);
    b().click();
    load();
    assert.equal(b().getAttribute("aria-expanded"), "true");
    assert.equal(group().hidden, false);
    assert.ok(reflows >= 5);
    """
    subprocess.run([node, "-e", script], check=True,  # nosec B603
                   capture_output=True, text=True)


def test_quick_links_have_visible_keyboard_and_touch_disclosure():
    page = PAGE.read_text(encoding="utf-8")
    # Uses native hidden and button semantics even in narrow / compact
    # sidebars; the collapse is not tied to a desktop hover or CSS layout.
    assert "[hidden] { display: none !important; }" in page
    assert '#quick-links-toggle:focus-visible' in page
    assert '@media (pointer: coarse) { #quick-links-toggle' in page
    assert '#quick-links-toggle[aria-expanded="false"]' in page
    assert 'links.hidden = fold;' in page
    # Native keyboard activation uses the same click handler on the button.
    assert 'id="quick-links-toggle" type="button"' in page
