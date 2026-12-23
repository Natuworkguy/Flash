"""Exercise usage notices, warnings and tips using the real prompt footer."""

import os
import re
from pathlib import Path

import pytest

PAGE = Path(__file__).parents[1] / "flash/web/index.html"


@pytest.mark.parametrize("width", [360, 740, 1400])
@pytest.mark.skipif(not os.getenv("FLASH_CHOICES_TEST_CHROME"),
                    reason="requires Chromium")
def test_footer_notices_do_not_touch_or_overflow(width):
    from playwright.sync_api import sync_playwright

    html = PAGE.read_text()
    footer = re.search(r'<div class="fine">.*?</div>', html, re.S).group()
    css = html[html.index("<style>") + 7:html.index("</style>")]
    tip = html[html.index("const TIP_MS = "):
               html.index("setInterval(drawTip, 1000);")]
    status = html[html.index("function renderExtStatus()"):
                  html.index("// Dropdowns extensions put in the message box")]
    with sync_playwright() as p:
        browser = p.chromium.launch(
            executable_path=os.environ["FLASH_CHOICES_TEST_CHROME"],
            args=["--no-sandbox", "--disable-dev-shm-usage"],
        )
        page = browser.new_page(viewport={"width": width, "height": 600})
        page.set_content(footer)
        page.add_style_tag(content=css)
        page.add_script_tag(content="""
          const $ = s => document.querySelector(s);
          const el = (t,c,v) => { const n = document.createElement(t);
            n.className=c; n.textContent=v; return n; };
          const calm = {matches:true}, current = 'chat', view = 'chat';
          const chat = {busy: true}, chats = new Map([[current, chat]]);
          const info = {tips: [['System One double-checks every command in '
                                   + 'autonomous mode.', 'Try this']],
            extension_status: [{name:'ChatGPT', text:'Using ChatGPT plan · '
              + 'default · Manage usage in Settings', when_model:'@chatgpt'}]};
          let model = '@chatgpt/gpt';
          const chatModel = () => model;
          let tried = '';
          const typeIn = prompt => { tried = prompt; };
        """ + tip + status)
        page.evaluate("renderExtStatus(); drawTip()")
        notice = page.locator(".fine .ext-status")
        advice = page.locator(".fine .tip")
        caution = page.locator(".fine .caution")
        assert notice.is_visible() and advice.is_visible()
        assert not caution.is_visible()
        a, b = notice.bounding_box(), advice.bounding_box()
        # Same row: a real horizontal gap; separate rows: a real row gap.
        assert (b["x"] >= a["x"] + a["width"] + 10 or
                b["y"] >= a["y"] + a["height"] + 3)
        for box in (a, b):
            assert box["x"] >= 0
            assert box["x"] + box["width"] <= width + 1
        assert notice.evaluate(
            "e => getComputedStyle(e, '::before').content") == "none"
        page.get_by_role("button", name="Try it").click()
        assert page.evaluate("tried") == "Try this"
        page.evaluate("chat.busy = false; drawTip()")
        assert caution.is_visible() and notice.is_visible()
        assert not advice.is_visible()
        page.evaluate("model = 'local'; renderExtStatus(); chat.busy = true;"
                      "drawTip()")
        assert advice.is_visible() and not notice.is_visible()
        browser.close()
