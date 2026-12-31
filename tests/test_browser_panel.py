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
<style>body{margin:0;font:16px sans-serif;height:3000px}
input,textarea,div,select,button,a{position:absolute;left:20px;width:400px}
</style>
<input id=one style="top:20px;height:40px">
<textarea id=two style="top:90px;height:90px"></textarea>
<div id=three contenteditable style="top:210px;height:60px;
border:1px solid #888"></div>
<select id=four style="top:300px;height:30px"><option>Small<option>Medium
<option>Large</select>
<a id=five href=other.html target=_blank style="top:350px">Another tab</a>
<button id=six style="top:390px;height:30px"
onclick="this.textContent=confirm('Sure?')?'yes':'no'">Ask me</button>
<input id=seven type=file style="top:440px;height:30px">
<div id=eight style="top:490px;height:40px;background:#ddd">Over me</div>
<a id=nine href=other.html style="top:560px">Here</a>
<script>eight.onmouseenter=()=>eight.textContent='hovered'</script>"""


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

    did = []
    real = browser._user_act  # pylint: disable=W0212

    def act(kind, *args, **kwargs):
        did.append((round(time.time() % 1000, 2), kind, args[:4]))
        return real(kind, *args, **kwargs)

    browser._user_act = act

    class Flash:
        done = did
        session = server.session
        url = server.url
        chat = None
        other = here + "/other.html"

        def show(self, target="", width=None, height=None):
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
        def taken():
            return browser.taken(), browser.view.said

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
    from flash import browser

    browser.take_control(False)
    engine = getattr(driver, request.param).launch()
    chat = flash.show()
    page = engine.new_page(viewport={"width": 1500, "height": 950})
    page.wrong = []
    page.set_default_timeout(8000)
    page.on("pageerror", lambda e: page.wrong.append(e.stack or e.message))
    page.on("response", lambda r: r.status >= 400 and print(
        "ANSWER", r.status, r.url, r.request.post_data, r.text()[:300]))
    page.goto(flash.url)
    page.wait_for_function("typeof info === 'object' && !!info.model_titles"
                           " || !loading")
    # A new Flash's welcome would come over the page.
    page.evaluate("window.openSetup = async () => {}; closeSetup()")
    page.evaluate("(id) => switchTo(id)", chat.id)
    page.wait_for_selector(".browser-card")
    page.click(".browser-card")
    page.wait_for_selector("#viewer.open .browser-view")
    page.wait_for_selector(".browser-view.shown")
    still(page)
    yield page
    page.screenshot(path=f"out/{request.node.name}.png".replace("/", "_")
                    .replace("out_", "out/"))
    assert not page.wrong
    engine.close()


def still(page):
    """The panel slides in: pressed on the way, it would be missed."""

    page.wait_for_timeout(700)
    page.wait_for_function("""() => {
      const now = document.querySelector('.browser-shot canvas')
        .getBoundingClientRect().x;
      const same = window.lastx === now;
      window.lastx = now;
      return same; }""", polling=250)


def spot(page, x, y):
    """Where the page being shown has X, Y, on Flash's own page."""

    return page.evaluate("""([x, y]) => {
      const box = document.querySelector('.browser-shot canvas')
        .getBoundingClientRect();
      return [box.left + x * box.width / live.state.width,
              box.top + y * box.height / live.state.height]; }""", [x, y])


def at(page, x, y):
    page.mouse.click(*spot(page, x, y))


def field(flash, what):
    part = "innerText" if what == "#three" else "value"
    return flash.js(f"return document.querySelector('{what}').{part}")


def told(flash, page):
    print("TOLD", flash.taken(), flash.done[-14:], flash.js(
        "return document.activeElement.outerHTML.slice(0, 60)"),
        page.evaluate("JSON.stringify([driving, input.value, document."
                      "activeElement.className, [...document.querySelectorAll"
                      "('.toast')].map((t) => t.textContent)])"))


def value(flash, what, want, seconds=5):
    until = time.time() + seconds
    while time.time() < until and field(flash, what) != want:
        time.sleep(0.1)
    return field(flash, what)


def message_box(page):
    return page.evaluate("input.value")


def take(page, flash):
    """The page is theirs as soon as they press on it."""

    at(page, 900, 700)
    try:
        page.wait_for_function("driving && driving.mine", timeout=8000)
    except sync_api.Error:
        print("STATE", page.evaluate("JSON.stringify([driving, live && "
              "live.state, document.body.className])"), flash.done[-12:])
        raise


SAID = "Hello there, y n j k ? / it works"


@pytest.mark.parametrize("what, y", [("#one", 40), ("#two", 130),
                                     ("#three", 240)])
def test_typing_stays_in_the_page(page, flash, what, y):
    take(page, flash)
    at(page, 100, y)
    page.keyboard.type(SAID, delay=15)
    if value(flash, what, SAID) != SAID:
        told(flash, page)
    assert value(flash, what, SAID) == SAID
    assert message_box(page) == ""


def test_the_keys_that_edit(page, flash):
    take(page, flash)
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
    take(page, flash)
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
    take(page, flash)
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
    take(page, flash)
    page.keyboard.type("q")
    assert message_box(page) == ""
    page.evaluate("handBack()")
    page.wait_for_function("!driving && !live.state.taken")
    page.evaluate("document.activeElement.blur()")
    page.keyboard.type("back")
    assert message_box(page) == "back"


def test_the_picture_is_as_sharp_as_the_screen(page, flash):
    page.wait_for_timeout(500)
    said = page.evaluate("""() => {
      const canvas = document.querySelector('.browser-shot canvas');
      const box = canvas.getBoundingClientRect();
      return [canvas.width / (box.width * devicePixelRatio),
              live.state.width, box.width]; }""")
    assert 0.97 < said[0] < 1.03
    assert flash.js("return innerWidth") == said[1]


def test_what_the_mouse_does_over_the_page(page, flash):
    take(page, flash)
    page.mouse.move(*spot(page, 100, 510))
    until = time.time() + 5
    while time.time() < until and flash.js(
            "return eight.textContent") != "hovered":
        time.sleep(0.1)
    assert flash.js("return eight.textContent") == "hovered"
    page.mouse.move(*spot(page, 60, 570))
    page.wait_for_function("document.querySelector('.browser-shot canvas')"
                           ".style.cursor === 'pointer'")
    page.mouse.move(*spot(page, 60, 40))
    page.wait_for_function("document.querySelector('.browser-shot canvas')"
                           ".style.cursor === 'text'")
    # Dragged over, words are marked; and a wheel scrolls.
    at(page, 100, 40)
    page.keyboard.type("mark these words")
    value(flash, "#one", "mark these words")
    page.mouse.move(*spot(page, 24, 40))
    page.mouse.down()
    page.mouse.move(*spot(page, 380, 40), steps=5)
    page.mouse.up()
    page.keyboard.type("gone")
    assert value(flash, "#one", "gone") == "gone"
    page.mouse.wheel(0, 300)
    page.wait_for_timeout(500)
    assert flash.js("return scrollY") > 100


def test_a_list_a_question_and_a_file(page, flash, tmp_path):
    take(page, flash)
    at(page, 100, 315)
    page.click(".menu .item:has-text('Large')")
    assert value(flash, "#four", "Large") == "Large"
    at(page, 100, 405)
    page.wait_for_selector(".browser-ask p:has-text('Sure?')")
    page.click(".browser-ask .btn.primary")
    page.wait_for_selector(".browser-ask", state="hidden")
    assert flash.js("return six.textContent") == "yes"
    at(page, 60, 455)
    page.wait_for_selector(".browser-ask p:has-text('wants a file')")
    kept = tmp_path / "notes.txt"
    kept.write_text("hello", encoding="utf-8")
    with page.expect_file_chooser() as chosen:
        page.click(".browser-ask .btn.primary")
    chosen.value.set_files(str(kept))
    until = time.time() + 5
    while time.time() < until and not flash.js("return seven.files.length"):
        time.sleep(0.1)
    assert flash.js("return seven.files[0].name") == "notes.txt"


def test_tabs_and_the_way_back(page, flash):
    take(page, flash)
    at(page, 60, 360)
    page.wait_for_function("(live.state.tabs || []).length === 2 && "
                           "live.state.title === 'Other'")
    assert page.locator(".browser-tab").count() == 2
    page.click(".browser-tab.on .shut")
    page.wait_for_function("live.state.tabs.length === 1 && "
                           "live.state.title === 'Form'")
    page.wait_for_timeout(300)
    at(page, 40, 570)
    page.wait_for_function("live.state.title === 'Other' && live.state.back")
    page.click("[data-back]")
    page.wait_for_function("live.state.title === 'Form' && "
                           "live.state.forward")
    assert flash.js("return innerWidth") == page.evaluate("live.state.width")


def test_a_message_gives_the_page_back(page, flash):
    from flash import browser

    take(page, flash)
    assert browser.taken()
    assert "using it" in browser.turn_began(flash.chat.id)
    assert not browser.taken()
    page.wait_for_function("!driving")
    # And a press takes it again.
    take(page, flash)


def test_the_user_opens_the_browser_themselves(page, flash):
    from flash import browser

    page.click("#viewer-close")
    browser.close_session()
    page.evaluate("newChat()")
    page.evaluate("document.activeElement.blur()")
    page.keyboard.press("Alt+w")
    page.wait_for_selector(".browser-blank:not([hidden])")
    page.wait_for_function("document.activeElement.className === 'url'")
    page.keyboard.type(flash.other)
    page.keyboard.press("Enter")
    page.wait_for_function("live.state.title === 'Other'")
    page.wait_for_selector(".browser-view.shown")
    page.keyboard.press(f"{MOD}+Shift+b")
    page.wait_for_timeout(700)
    assert page.locator("main").is_hidden()
    assert page.evaluate("live.state.width") > 1100
    page.keyboard.press(f"{MOD}+Shift+b")
