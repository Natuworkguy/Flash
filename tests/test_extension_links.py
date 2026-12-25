"""An extension's sign-in: the browser opens, and its link can be used.

Flash.app said "the window is the browser" by setting BROWSER to a
program that opens nothing, and every extension inherited it, so no
sign-in page ever opened. Now the app sets no BROWSER, Flash drops one
that opens nothing, and a button's links come back to the panel.
"""

import json
import os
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


# --- given up -------------------------------------------------------------


WAITS = """
import subprocess, sys, time
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
open("helper.pid", "w").write(str(child.pid))
print("Open this sign-in link: https://example.com/authorize", flush=True)
time.sleep(60)
"""


@pytest.fixture
def waiting(tmp_path):
    folder = tmp_path / "waits"
    folder.mkdir()
    (folder / "wait.py").write_text(WAITS)
    (folder / "p.md").write_text("hi")
    (folder / extensions.MANIFEST).write_text(json.dumps({
        "name": "waits", "prompt": "p.md",
        "settings": [{"id": "login", "label": "Sign in", "type": "button",
                      "run": ["python", "./wait.py"], "timeout": 50}],
    }))
    ext = extensions.load(folder)
    yield ext
    extensions.press_stop(ext, "login")
    extensions.pressed.pop(("waits", "login"), None)


def until(check, seconds=8.0):
    end = time.time() + seconds
    while time.time() < end:
        if check():
            return True
        time.sleep(0.05)
    return False


def alive(pid):
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    try:  # ended, but not yet waited for
        with open(f"/proc/{pid}/stat", encoding="utf-8") as file:
            return file.read().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return True


def test_a_sign_in_can_be_cancelled_and_started_again(waiting):
    extensions.press(waiting, "login")
    assert until(lambda: extensions.press_status(waiting, "login")["links"])
    first = extensions.pressed[("waits", "login")]
    said = extensions.press_stop(waiting, "login")
    # Over at once, with its dead link gone.
    assert not said["running"] and said["stopped"]
    assert said["links"] == [] and said["output"] == ""
    again = extensions.press(waiting, "login")
    assert again["running"] and not again["stopped"]
    assert until(lambda: extensions.press_status(waiting, "login")["links"])
    # The one given up ended, and never wrote over the new one.
    assert until(lambda: first["code"] is not None)
    assert extensions.press_status(waiting, "login")["running"]


@pytest.mark.skipif(os.name == "nt", reason="asks by pid")
def test_cancelling_ends_what_the_sign_in_started(waiting):
    extensions.press(waiting, "login")
    note = waiting.path / "helper.pid"
    assert until(lambda: note.exists() and note.read_text().strip())
    helper = int(note.read_text())
    assert alive(helper)
    extensions.press_stop(waiting, "login")
    assert until(lambda: not alive(helper))


def test_cancelling_with_nothing_running_is_no_error(waiting):
    said = extensions.press_stop(waiting, "login")
    assert not said["running"] and not said["stopped"]
    with pytest.raises(extensions.ExtensionError):
        extensions.press_stop(waiting, "nothing")
