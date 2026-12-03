# pylint: disable=C0114,C0115,C0116,W0212,W0621
"""Typing a saved login into the browser's page: only on its own site, on
https, and with nothing left in the page afterwards."""

import pytest

from flash import browser

pytest.importorskip("playwright")

PASSWORD = "c0rrect-H0rse!"  # nosec B105 -- a made-up test password


class Found:
    def __init__(self, items):
        self.items = list(items)

    def count(self):
        return len(self.items)

    def nth(self, index):
        return self.items[index]

    @property
    def first(self):
        return self.items[0]


class Box:
    """A field or a button on the fake page."""

    def __init__(self, page, name, kind):
        self.page, self.name, self.kind = page, name, kind
        self.value = ""
        self.visible = True

    def is_visible(self):
        return self.visible

    def is_editable(self):
        return self.kind != "button"

    def is_enabled(self):
        return True

    def fill(self, value, timeout=None):
        self.value = value
        self.page.log.append(("fill", self.name))

    def press(self, key, timeout=None):
        self.page.log.append(("press", self.name, key))
        self.page.pressed(self, key)

    def click(self, timeout=None):
        self.page.log.append(("click", self.name))
        self.page.clicked(self)

    def input_value(self, timeout=None):
        return self.value

    def locator(self, selector):
        assert selector.startswith("xpath=ancestor::form")
        return Found([self.page.form] if self.page.form else [])


class Form:
    def __init__(self, page):
        self.page = page

    def locator(self, selector):
        return self.page.locator(selector)


class Page:
    """A sign-in page: what is on it, by the selectors Flash looks for,
    and what happens when Enter is pressed or a button clicked."""

    def __init__(self, url):
        self.url = url
        self.log = []
        self.form = Form(self)
        self.found = {}
        self.sent = None
        self.on_enter = {}
        self.on_click = {}

    def add(self, selector, name, kind="field"):
        box = Box(self, name, kind)
        self.found.setdefault(selector, []).append(box)
        return box

    def locator(self, selector):
        return Found(b for b in self.found.get(selector, []) if b.visible)

    def get_by_role(self, role, name=None):
        return Found([])

    def pressed(self, box, key):
        if key == "Enter" and box.name in self.on_enter:
            self.on_enter[box.name]()

    def clicked(self, box):
        if box.name in self.on_click:
            self.on_click[box.name]()

    def evaluate(self, script, *args):
        if script == browser._FORGET_JS:
            for box in self.found.get(browser._PASSWORD_FIELDS, []):
                box.value = ""
            self.log.append(("forgot",))

    def wait_for_load_state(self, *args, **kwargs):
        pass

    def wait_for_timeout(self, ms):
        pass

    def is_closed(self):
        return False


class Session:
    def __init__(self, page):
        self.page = page
        self.network = []

    def redraw_cursor(self):
        pass


@pytest.fixture
def on(monkeypatch):
    def put(page):
        monkeypatch.setattr(browser, "_session", Session(page))
        return page

    return put


def one_page_form(url="https://github.com/login"):
    page = Page(url)
    user = page.add(browser._USER_FIELDS, "user")
    word = page.add(browser._PASSWORD_FIELDS, "password")

    def send():
        page.sent = (user.value, word.value)
        page.url = "https://github.com/"
        user.visible = word.visible = False

    page.on_enter["password"] = send
    return page


def test_the_username_and_password_are_typed_and_sent(on):
    page = on(one_page_form())

    said = browser._sign_in("github.com", "nathan", PASSWORD)

    assert page.sent == ("nathan", PASSWORD)
    assert said == "Typed the username and the password and sent the form."
    assert PASSWORD not in said


def test_a_site_that_asks_for_the_username_first(on):
    page = on(Page("https://accounts.example.com/signin"))
    user = page.add(browser._USER_FIELDS, "user")
    word = Box(page, "password", "field")

    def next_step():
        page.found[browser._PASSWORD_FIELDS] = [word]
        user.visible = False

    def send():
        page.sent = (user.value, word.value)

    page.on_enter["user"] = next_step
    page.on_enter["password"] = send

    browser._sign_in("example.com", "nathan@example.com", PASSWORD)

    assert page.sent == ("nathan@example.com", PASSWORD)


def test_the_forms_button_sends_it_when_enter_does_not(on):
    page = on(Page("https://github.com/login"))
    user = page.add(browser._USER_FIELDS, "user")
    word = page.add(browser._PASSWORD_FIELDS, "password")
    page.add(browser._SUBMITS, "sign in", "button")

    def send():
        page.sent = (user.value, word.value)

    page.on_click["sign in"] = send

    browser._sign_in("github.com", "nathan", PASSWORD)

    assert page.sent == ("nathan", PASSWORD)
    assert ("click", "sign in") in page.log
    # The field it was typed into holds nothing once the form has gone.
    assert word.value == ""
    assert page.log[-1] == ("forgot",)


def test_a_form_enter_sent_is_never_sent_twice(on):
    page = on(Page("https://github.com/login"))
    user = page.add(browser._USER_FIELDS, "user")
    word = page.add(browser._PASSWORD_FIELDS, "password")
    page.add(browser._SUBMITS, "sign in", "button")
    sent = []

    def fetch():
        # A page that signs in with a request of its own, and stays put.
        sent.append((user.value, word.value))
        browser._session.network.append({"url": "/session"})

    page.on_enter["password"] = fetch
    page.on_click["sign in"] = fetch

    browser._sign_in("github.com", "nathan", PASSWORD)

    assert sent == [("nathan", PASSWORD)]
    assert ("click", "sign in") not in page.log


def test_another_site_gets_nothing(on):
    page = on(one_page_form("https://github.com.evil.test/login"))

    with pytest.raises(browser.PageProblem, match="not github.com"):
        browser._sign_in("github.com", "nathan", PASSWORD)

    assert not [step for step in page.log if step[0] == "fill"]


def test_a_page_not_on_https_gets_nothing(on):
    page = on(one_page_form("http://github.com/login"))

    with pytest.raises(browser.PageProblem, match="https"):
        browser._sign_in("github.com", "nathan", PASSWORD)

    assert not [step for step in page.log if step[0] == "fill"]


def test_a_second_step_on_another_site_gets_no_password(on):
    page = on(Page("https://accounts.example.com/signin"))
    user = page.add(browser._USER_FIELDS, "user")
    word = Box(page, "password", "field")

    def elsewhere():
        page.url = "https://example-login.test/password"
        page.found[browser._PASSWORD_FIELDS] = [word]
        user.visible = False

    page.on_enter["user"] = elsewhere

    with pytest.raises(browser.PageProblem, match="example-login.test"):
        browser._sign_in("example.com", "nathan", PASSWORD)

    assert word.value == ""
    assert ("fill", "password") not in page.log


def test_a_page_with_no_form_says_so(on):
    on(Page("https://github.com/"))

    with pytest.raises(browser.PageProblem, match="no sign-in form"):
        browser._sign_in("github.com", "nathan", PASSWORD)


def test_a_password_field_never_names_itself_by_its_value():
    assert "'password' ? '' : el.value" in browser._SCAN_JS


def test_in_a_real_browser(tmp_path):
    """The same, in Chromium, where it is installed: a page on https
    whose form keeps what it was sent."""

    form = (
        "<form onsubmit=\"event.preventDefault(); document.title = "
        "'sent ' + u.value + ' ' + p.value.length;\">"
        "<input id=u name=username autocomplete=username>"
        "<input id=p name=password type=password>"
        "<button type=submit>Sign in</button></form>"
    )
    blank = tmp_path / "blank.html"
    blank.write_text("<p>start</p>", encoding="utf-8")
    why = browser.open_page(blank.as_uri(), width=500, height=400,
                            wait_ms=0)
    if why:
        pytest.skip(why)

    def to_form():
        page = browser._session.page
        page.route("https://login.example.test/**", lambda route:
                   route.fulfill(status=200, content_type="text/html",
                                 body=form))
        page.goto("https://login.example.test/signin")

    try:
        browser._on_browser_thread(to_form)()
        said = browser.sign_in("example.test", "nathan", PASSWORD)
        url, title = browser.where()
        lines, _ = browser.elements()

        assert said.startswith("Typed the username and the password")
        assert title == f"sent nathan {len(PASSWORD)}"
        assert PASSWORD not in "\n".join(lines)
        value = browser.run_script(
            "document.querySelector('#p').value")[0]
        assert PASSWORD not in value
    finally:
        browser.close_session()
