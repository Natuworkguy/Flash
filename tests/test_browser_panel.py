"""Flash's browser in the panel beside the chat, driven as a person drives
it: a real page of Flash's in Chromium and in WebKit (what the Mac app
draws with), on a real server, with the agent's own Chromium behind it."""

# pylint: disable=C0114,C0115,C0116,W0621

import os
import sys
import threading
import time
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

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


class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *args):  # pylint: disable=arguments-differ
        pass


@pytest.fixture(name="flash", scope="module")
def _flash(tmp_path_factory):
    from flash import browser, theme, web

    folder = tmp_path_factory.mktemp("pages")
    (folder / "form.html").write_text(FORM, encoding="utf-8")
    (folder / "other.html").write_text("<title>Other</title>Other",
                                       encoding="utf-8")
    files = ThreadingHTTPServer(("127.0.0.1", 0), partial(
        Quiet, directory=str(folder)))
    threading.Thread(target=files.serve_forever, daemon=True).start()
    here = f"http://127.0.0.1:{files.server_address[1]}"
    server = web.Server(0)
    threading.Thread(target=server.serve_forever,
                     kwargs={"poll_interval": 0.02}, daemon=True).start()

    class Flash:
        session = server.session
        url = server.url
        chat = None
        other = here + "/other.html"

        def show(self, target="", width=1280, height=800):
            """The agent opened TARGET: its browser and a card for it."""

            why = browser.open_page(
                target or here + "/form.html",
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
            """What CODE returns on the page being driven."""

            return browser._on_browser_thread(  # pylint: disable=W0212
                lambda: browser._session.page.evaluate(
                    "() => {" + code + "}"))()

    assert theme
    yield Flash()
    browser.take_control(False)
    browser.close_session()
    server.shutdown()
    server.server_close()
    files.shutdown()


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


def field(flash, what):
    part = "innerText" if what == "#three" else "value"
    return flash.js(f"return document.querySelector('{what}').{part}")


def value(flash, what, want, seconds=8):
    until = time.time() + seconds
    while time.time() < until and field(flash, what) != want:
        time.sleep(0.1)
    return field(flash, what)


def message_box(page):
    return page.evaluate("input.value")


def take(page):
    page.click(".browser-view .take")
    page.wait_for_function("!!driving")


SAID = "Hello there, y n j k ? / it works"


@pytest.mark.parametrize("what, y", [("#one", 40), ("#two", 130),
                                     ("#three", 240)])
def test_typing_stays_in_the_page(page, flash, what, y):
    take(page)
    at(page, 100, y)
    page.keyboard.type(SAID, delay=15)
    assert value(flash, what, SAID) == SAID
    assert message_box(page) == ""


def test_the_keys_that_edit(page, flash):
    take(page)
    at(page, 100, 40)
    page.keyboard.type("one two threex")
    page.keyboard.press("Backspace")
    assert value(flash, "#one", "one two three") == "one two three"
    page.keyboard.press("Home")
    page.keyboard.press("ArrowRight")
    page.keyboard.press("Shift+ArrowRight")
    page.keyboard.press("Shift+ArrowRight")
    page.keyboard.type("N")
    page.keyboard.press("Delete")
    assert value(flash, "#one", "oNtwo three") == "oNtwo three"
    # All of it, over with something else, and that taken back.
    page.keyboard.press(f"{MOD}+a")
    page.keyboard.type("new")
    assert value(flash, "#one", "new") == "new"
    # Tab goes to the next field of the page, and Enter is a line there.
    page.keyboard.press("Tab")
    page.keyboard.type("a")
    page.keyboard.press("Enter")
    page.keyboard.type("b")
    assert value(flash, "#two", "a\nb") == "a\nb"
    # Other alphabets and accents arrive whole.
    page.keyboard.insert_text("\u00e9\u6f22\U0001f600")
    want = "a\nb\u00e9\u6f22\U0001f600"
    assert value(flash, "#two", want) == want
    assert message_box(page) == ""


def test_copy_cut_and_paste(page, flash):
    take(page)
    at(page, 100, 40)
    page.keyboard.type("carried")
    value(flash, "#one", "carried")
    page.evaluate("""() => { window.copied = [];
      const kept = async (text) => { window.copied.push(text); };
      navigator.clipboard.writeText = kept;
      navigator.clipboard.write = async (items) => {
        const blob = await items[0].getType('text/plain');
        await kept(await blob.text()); }; }""")
    page.keyboard.press(f"{MOD}+a")
    page.keyboard.press(f"{MOD}+c")
    page.wait_for_function("window.copied.length === 1")
    page.keyboard.press(f"{MOD}+x")
    page.wait_for_function("window.copied.length === 2")
    assert page.evaluate("window.copied") == ["carried", "carried"]
    assert value(flash, "#one", "") == ""
    at(page, 100, 130)
    page.evaluate("""() => { const data = new DataTransfer();
      data.setData('text/plain', 'two\\nlines');
      document.activeElement.dispatchEvent(new ClipboardEvent('paste',
        { clipboardData: data, bubbles: true, cancelable: true })); }""")
    assert value(flash, "#two", "two\nlines") == "two\nlines"
    assert message_box(page) == ""


def test_the_address_bar(page, flash):
    take(page)
    page.click(".browser-view .url")
    page.keyboard.type(flash.other)
    assert page.evaluate("document.activeElement.className") == "url"
    assert page.input_value(".browser-view .url") == flash.other
    page.keyboard.press("Enter")
    page.wait_for_function("(u) => document.querySelector('.browser-view "
                           ".url').value === u", arg=flash.other)
    page.keyboard.press(f"{MOD}+l")
    page.keyboard.type("x")
    assert page.input_value(".browser-view .url") == "x"
    page.keyboard.press("Escape")
    page.wait_for_function("(u) => document.querySelector('.browser-view "
                           ".url').value === u", arg=flash.other)
    assert message_box(page) == ""


def test_typing_elsewhere_is_a_message_as_before(page, flash):
    page.evaluate("document.activeElement.blur()")
    page.keyboard.type("hi")
    assert message_box(page) == "hi"
    page.evaluate("input.value = ''")
    take(page)
    page.keyboard.type("q")
    assert message_box(page) == ""
    page.click(".browser-view .take")
    page.wait_for_function("!driving")
    page.evaluate("document.activeElement.blur()")
    page.keyboard.type("back")
    assert message_box(page) == "back"
