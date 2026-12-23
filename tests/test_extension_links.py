"""An extension's sign-in: the browser opens, and its link can be used.

Flash.app said "the window is the browser" by setting BROWSER to a
program that opens nothing, and every extension inherited it, so no
sign-in page ever opened. Now the app sets no BROWSER, Flash drops one
that opens nothing, and a button's links come back to the panel.
"""

import time

import pytest

from flash import extensions, macapp, web

LINK = ("https://example.com/authorize?client_id=x&redirect_uri="
        "http%3A%2F%2F127.0.0.1%3A63548%2Fauth%2Fcallback&state=abc-_9")


def test_links_in_output():
    text = (f"If the browser does not open, use this link:\n"
            f"Open this sign-in link: {LINK}\n"
            "Then see https://example.org/usage.\n"
            f"Again: {LINK}\n")
    assert extensions.links_in(text) == [LINK, "https://example.org/usage"]


def test_no_links():
    assert extensions.links_in("Signed in.\nhttps:// alone\n") == []
    assert extensions.links_in("") == []


def test_only_the_last_few():
    text = "\n".join(f"https://example.com/{n}" for n in range(9))
    assert extensions.links_in(text) == [
        f"https://example.com/{n}" for n in range(9 - extensions.MAX_LINKS, 9)]


@pytest.mark.parametrize("value", ["/usr/bin/true", "true", " /bin/true "])
def test_opens_nothing(value):
    assert macapp.opens_nothing(value)


@pytest.mark.parametrize("value", ["", "safari", "/usr/bin/open -a Safari"])
def test_a_real_browser(value):
    assert not macapp.opens_nothing(value)


def test_flash_app_browser_dropped_at_start(monkeypatch):
    monkeypatch.setattr(macapp.sys, "platform", "darwin")
    monkeypatch.setenv(macapp.ENV, "/Applications/Flash.app")
    monkeypatch.setenv("BROWSER", "/usr/bin/true")
    macapp.free_browser()
    assert "BROWSER" not in macapp.os.environ
    assert macapp.window_shows_page()


def test_own_browser_kept_outside_the_app(monkeypatch):
    monkeypatch.setattr(macapp.sys, "platform", "darwin")
    monkeypatch.delenv(macapp.ENV, raising=False)
    monkeypatch.setenv("BROWSER", "true")
    macapp.free_browser()
    assert macapp.os.environ["BROWSER"] == "true"
    assert not macapp.window_shows_page()


def _ext(tmp_path, run):
    folder = tmp_path / "signer"
    folder.mkdir()
    (folder / "prompt.md").write_text("Signs in.", encoding="utf-8")
    (folder / "flash-extension.json").write_text(
        '{"name": "signer", "prompt": "prompt.md", "settings": [{"id": '
        '"login", "type": "button", '
        '"button": "Sign in", "run": ' + run + "}]}",
        encoding="utf-8",
    )
    return extensions.load(folder)


def test_extension_gets_no_do_nothing_browser(monkeypatch, tmp_path):
    monkeypatch.setattr(macapp.sys, "platform", "darwin")
    monkeypatch.setenv(macapp.ENV, "/Applications/Flash.app")
    monkeypatch.setenv("BROWSER", "/usr/bin/true")
    ext = _ext(tmp_path, '["python", "./x.py"]')
    assert "BROWSER" not in extensions.environment(ext)


def test_extension_keeps_a_real_browser(monkeypatch, tmp_path):
    monkeypatch.setenv(macapp.ENV, "/Applications/Flash.app")
    monkeypatch.setenv("BROWSER", "firefox")
    ext = _ext(tmp_path, '["python", "./x.py"]')
    assert extensions.environment(ext)["BROWSER"] == "firefox"


def test_press_status_has_its_links(monkeypatch, tmp_path):
    ext = _ext(tmp_path, '["python", "./x.py"]')
    (ext.path / "x.py").write_text(
        f"print('Open this sign-in link: {LINK}', flush=True)\n",
        encoding="utf-8")
    extensions.press(ext, "login")
    for _ in range(100):
        state = extensions.press_status(ext, "login")
        if not state["running"]:
            break
        time.sleep(0.05)
    assert state["code"] == 0
    assert state["links"] == [LINK]


def test_app_opens_no_tab_for_its_own_page(monkeypatch):
    opened = []
    monkeypatch.setattr(web.webbrowser, "open", opened.append)
    monkeypatch.setattr(web, "running_url", lambda: "http://127.0.0.1:1")
    monkeypatch.setattr(web.macapp, "window_shows_page", lambda: True)
    web.open_ui()
    assert opened == []
    monkeypatch.setattr(web.macapp, "window_shows_page", lambda: False)
    monkeypatch.setattr(web, "opens_in_window", lambda: False)
    web.open_ui()
    assert opened == ["http://127.0.0.1:1"]
