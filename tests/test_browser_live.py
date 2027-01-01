"""Flash's browser as the agent and the panel use it: addresses, sizes,
several steps in one go, tabs, reading, and handing it back."""

# pylint: disable=C0114,C0115,C0116

import pytest

from flash import browser, tools
from flash.browserlive import LEAST_WIDTH, fitted


@pytest.mark.parametrize("typed, goes", [
    ("example.com", "https://example.com"),
    ("example.com/a?b=c", "https://example.com/a?b=c"),
    ("http://example.com", "http://example.com"),
    ("localhost:3000/x", "http://localhost:3000/x"),
    ("192.168.1.4", "http://192.168.1.4"),
    ("about:blank", "about:blank"),
    ("what is a.b", browser.SEARCH + "what+is+a.b"),
    ("weather", browser.SEARCH + "weather"),
    ("javascript:alert(1)", browser.SEARCH + "javascript%3Aalert%281%29"),
])
def test_what_is_typed_into_the_address_bar(typed, goes):
    assert browser.address(typed) == goes


def test_this_computers_files_are_only_for_its_owner(tmp_path):
    page = tmp_path / "a.html"
    page.write_text("<p>hi", encoding="utf-8")
    assert browser.address(str(page)) == page.as_uri()
    for typed in (str(page), page.as_uri(), "view-source:" + page.as_uri()):
        assert browser.address(typed, local=False).startswith(browser.SEARCH)


@pytest.mark.parametrize("typed", [
    r"C:\Users\someone\report.html", "D:/work/report.html",
    r"\\example\share\report.html", r"~\report.html",
])
def test_windows_paths_are_not_web_hosts_for_nonowners(typed, monkeypatch):
    def no_probe(_target):
        pytest.fail("Non-owner must not probe a local file")

    monkeypatch.setattr(browser, "resolve_target", no_probe)
    assert browser.address(typed, local=False).startswith(browser.SEARCH)


def test_the_picture_has_the_pixels_the_screen_has():
    panel = {"width": 1200, "height": 700, "scale": 2}
    assert fitted(panel, None, (1, 1)) == (1200, 700, 2400, 1400)
    # A narrow panel still gets the page as a computer shows it.
    width, height, wide, high = fitted(
        {"width": 640, "height": 800, "scale": 2}, None, (1, 1))
    assert (width, height, wide, high) == (LEAST_WIDTH, 1200, 1280, 1600)
    # The agent asked for a size, and nobody is watching.
    assert fitted(None, (375, 700), (1, 1)) == (375, 700, 0, 0)
    assert fitted(None, None, (1280, 800)) == (1280, 800, 0, 0)


@pytest.mark.parametrize("steps", [
    "no list", '{"action": "click"}', [{"selector": "1"}], ["click"],
    [{"action": "wait"}] * (tools.MOST_STEPS + 1),
    [{"action": "close"}, {"action": "click"}],
])
def test_steps_that_are_no_good_do_nothing(steps):
    todo, why = tools._browser_steps(steps)
    assert why and not todo


def _open(tmp_path, name: str, html: str) -> None:
    pytest.importorskip("playwright")
    page = tmp_path / name
    page.write_text(html, encoding="utf-8")
    why = browser.open_page(page.as_uri())
    if why:
        pytest.skip(why)


def test_a_form_in_one_go_and_where_it_stopped(tmp_path):
    _open(tmp_path, "form.html",
          "<title>Form</title><input id=a><input id=b>"
          "<button onclick=\"document.title=a.value+' '+b.value\">Send"
          "</button>")
    try:
        said = tools.interact(steps=[
            {"action": "fill", "selector": "#a", "value": "one"},
            {"action": "fill", "selector": "#b", "value": "two"},
            {"action": "click", "selector": "Send"}])
        assert "Page: one two" in str(said)
        said = str(tools.interact(steps=[
            {"action": "fill", "selector": "#a", "value": "three"},
            {"action": "click", "selector": "#nowhere"},
            {"action": "click", "selector": "Send"}]))
        assert "Step 2 (click) did not work" in said
        assert "The 1 after it was not done." in said
        assert "Page: one two" in said
    finally:
        browser.close_session()


def test_tabs_reading_and_a_key_held(tmp_path):
    (tmp_path / "two.html").write_text(
        "<title>Two</title><h1>The second page</h1>", encoding="utf-8")
    _open(tmp_path, "one.html",
          "<title>One</title><a href=two.html target=_blank>On</a>"
          "<p id=held></p><script>let at; onkeydown = e => { if (!e.repeat)"
          " at = performance.now(); }; onkeyup = e => { held.textContent ="
          " performance.now() - at > 350 ? 'long' : 'short'; }</script>")
    try:
        assert not browser.interact("hold", value="ArrowRight 400")[1]
        assert "long" in browser.interact("read", selector="#held")[0]
        assert not browser.interact("click", selector="On")[1]
        assert len(browser.tabs()) == 2
        assert "The second page" in browser.interact("read")[0]
        assert not browser.interact("tab", value="1")[1]
        assert "short" not in browser.interact("read")[0]
        assert browser.where()[1] == "One"
        assert not browser.interact("tab", value="2")[1]
        assert not browser.interact("close_tab")[1]
        assert browser.tabs() == []
    finally:
        browser.close_session()


def test_a_message_hands_the_browser_back(tmp_path):
    _open(tmp_path, "a.html", "<title>Secret title</title>")
    try:
        assert browser.turn_began("chat") == ""
        browser.take_control(True, "chat")
        assert browser.taken()
        note = browser.turn_began("chat")
        assert note and not browser.taken()
        # Words off a page are not put into what the model is told to do.
        assert "Secret title" not in note
    finally:
        browser.take_control(False)
        browser.close_session()
