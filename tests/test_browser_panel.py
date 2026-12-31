"""Flash's browser in the panel beside the chat, driven as a person drives
it: a real page of Flash's in Chromium and in WebKit (what the Mac app
draws with), on a real server, with the agent's own Chromium behind it."""

# pylint: disable=C0114,C0115,C0116,W0621

import os
import sys
import threading
import time

import pytest

sync_api = pytest.importorskip("playwright.sync_api")

if not os.environ.get("FLASH_BROWSER_TESTS"):
    pytest.skip("asks for FLASH_BROWSER_TESTS and Playwright's browsers",
                allow_module_level=True)

# The keys that select, copy and paste where the test runs.
MOD = "Meta" if sys.platform == "darwin" else "Control"

FORM = """<!doctype html><title>Form</title>
<style>body{margin:0;font:16px sans-serif}
input,textarea,div,select{position:absolute;left:20px;width:400px}
</style>
<input id=one style="top:20px;height:40px">
<textarea id=two style="top:90px;height:90px"></textarea>
<div id=three contenteditable style="top:210px;height:60px;
border:1px solid #888"></div>
<script>window.keys=[];addEventListener('keydown',e=>keys.push(e.key))
</script>"""


@pytest.fixture(name="flash", scope="module")
def _flash(tmp_path_factory):
    from flash import browser, theme, web

    folder = tmp_path_factory.mktemp("pages")
    (folder / "form.html").write_text(FORM, encoding="utf-8")
    server = web.Server(0)
    threading.Thread(target=server.serve_forever,
                     kwargs={"poll_interval": 0.02}, daemon=True).start()

    class Flash:
        session = server.session
        url = server.url
        chat = None

        def show(self, target="", width=1280, height=800):
            """The agent opened TARGET: its browser and a card for it."""

            why = browser.open_page(
                target or (folder / "form.html").as_uri(),
                width=width, height=height, wait_ms=0)
            assert not why, why
            shot = folder / "shot.png"
            assert not browser.snapshot(shot, full_page=False)
            kept = web.workspace.keep_file(str(shot))
            self.chat = self.session.new_chat()
            self.session.emit(self.chat, {
                "type": "browser", **kept, "run": os.urandom(4).hex(),
                "url": browser.where()[0], "title": "Form",
                "note": "Opened"})
            return self.chat

        @staticmethod
        def js(code):
            said, why = browser.run_script(code)
            assert not why, why
            return said

    assert theme
    yield Flash()
    browser.take_control(False)
    browser.close_session()
    server.shutdown()
    server.server_close()


@pytest.fixture(name="driver", scope="module")
def _driver():
    with sync_api.sync_playwright() as found:
        yield found


@pytest.fixture(name="page", params=["chromium", "webkit"])
def _page(request, driver, flash):
    engine = getattr(driver, request.param).launch()
    chat = flash.show()
    page = engine.new_page(viewport={"width": 1500, "height": 950})
    page.wrong = []
    page.on("pageerror", lambda e: page.wrong.append(e.stack or e.message))
    page.goto(flash.url)
    page.wait_for_function("typeof info === 'object' && !!info.model_titles"
                           " || !loading")
    page.evaluate("document.getElementById('setup').hidden = true")
    page.evaluate("(id) => switchTo(id)", chat.id)
    page.wait_for_selector(".browser-card")
    page.click(".browser-card")
    page.wait_for_selector("#viewer.open .browser-view")
    page.wait_for_timeout(700)
    yield page
    assert not page.wrong
    engine.close()


def at(page, x, y):
    """Where the page being shown has X, Y, on Flash's own page."""

    box = page.locator(".browser-shot img").bounding_box()
    page.mouse.click(box["x"] + x * box["width"] / 1280,
                     box["y"] + y * box["height"] / 800)


def value(flash, what, want, seconds=8):
    until = time.time() + seconds
    while time.time() < until:
        got = flash.js(f"return document.querySelector('{what}')."
                       + ("innerText" if what == "#three" else "value"))
        if want in got:
            return got
        time.sleep(0.1)
    return got


def test_typing_stays_in_the_page(page, flash):
    page.click(".browser-view .take")
    page.wait_for_timeout(500)
    for what, y in (("#one", 40), ("#two", 130), ("#three", 240)):
        at(page, 100, y)
        page.wait_for_timeout(300)
        page.keyboard.type("Hello there, y n j k ? / it works", delay=30)
        print(what, repr(value(flash, what, "works", 3)),
              "box:", repr(page.evaluate("input.value")),
              "focus:", page.evaluate("document.activeElement.id || "
                                      "document.activeElement.className"))
    page.screenshot(path=f"out/typing-{time.time():.0f}.png")
    assert page.evaluate("input.value") == ""
    assert "Hello there, y n j k ? / it works" in value(flash, "#two", "works")
