"""Settings in a real browser, on a Flash of its own: every tab draws with
nothing going wrong in the page, and on Windows with no terminal window
opening. Runs where Chrome or Edge is installed, as on GitHub's machines."""

# pylint: disable=C0114,C0115,C0116

import json
import os
import socket
import subprocess  # nosec B404
import sys
import threading
import time
from pathlib import Path

import pytest

sync_api = pytest.importorskip("playwright.sync_api")
ROOT = Path(__file__).parent.parent
TABS = ["general", "usage", "memory", "email", "connectors", "security",
        "people"]
# Who's talking, as a new Flash has it: voices can be told apart, and none
# has been taught.
NEW = {"on": True, "for": "answers", "people": [], "lines": [], "wanted": 6}


def _consoles() -> set:
    """The terminal windows on this screen (Windows)."""

    import ctypes
    from ctypes import wintypes

    user = ctypes.windll.user32
    found = set()

    def look(window, _):
        name = ctypes.create_unicode_buffer(100)
        user.GetClassNameW(window, name, 100)
        if user.IsWindowVisible(window) and name.value in (
                "ConsoleWindowClass", "CASCADIA_HOSTING_WINDOW_CLASS"):
            found.add(window)
        return True

    user.EnumWindows(ctypes.WINFUNCTYPE(
        ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)(look), 0)
    return found


@pytest.fixture(name="opened")
def _opened():
    """The terminal windows that open during a test, however shortly."""

    before = _consoles() if os.name == "nt" else set()
    opened, over = set(), threading.Event()

    def watch():
        while not over.wait(0.02):
            opened.update(_consoles() - before)

    watching = threading.Thread(target=watch, daemon=True)
    if os.name == "nt":
        watching.start()
    yield opened
    over.set()


@pytest.mark.skipif(os.name != "nt", reason="Windows' consoles")
def test_a_terminal_window_is_seen_when_one_opens(opened):
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    subprocess.run(  # nosec B603
        [str(pythonw), "-c", "import subprocess, sys; subprocess.run("
         "['ping', '-n', '3', '127.0.0.1'])"], timeout=30, check=False)
    assert opened


@pytest.fixture(name="browser", scope="module")
def _browser():
    with sync_api.sync_playwright() as p:
        for channel in ("msedge", "chrome"):
            try:
                found = p.chromium.launch(channel=channel)
            except sync_api.Error:
                continue
            yield found
            found.close()
            return
        pytest.skip("needs Edge or Chrome")


@pytest.fixture(name="link", scope="module")
def _link(tmp_path_factory, browser):  # pylint: disable=unused-argument
    home = tmp_path_factory.mktemp("home")
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    # As its shortcut runs it on Windows: on a Python with no console.
    python = (str(Path(sys.executable).with_name("pythonw.exe"))
              if os.name == "nt" else sys.executable)
    with open(home / "said.log", "wb") as log:
        flash = subprocess.Popen(  # nosec B603
            [python, "-m", "flash", "--web", "--no-open",
             "--port", str(port)],
            cwd=ROOT, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
            env={**os.environ, "HOME": str(home), "USERPROFILE": str(home)})
    running = home / ".flash" / "web" / "running.json"
    try:
        until = time.time() + 60
        while time.time() < until and flash.poll() is None:
            try:
                yield json.loads(running.read_text(encoding="utf-8"))["url"]
                return
            except (OSError, ValueError):
                time.sleep(0.3)
        pytest.fail((home / "said.log").read_text("utf-8", "replace")[-2000:])
    finally:
        flash.terminate()
        flash.wait(20)


def test_every_tab_opens_with_nothing_wrong(browser, link, opened):
    page = browser.new_page()
    wrong = []
    page.on("pageerror", lambda e: wrong.append(e.stack or e.message))
    page.goto(link)
    page.wait_for_function("typeof info === 'object' && !!info.model_titles"
                           " || !loading")
    # a new Flash's welcome, over the page
    page.evaluate("document.getElementById('setup').hidden = true")
    for tab in TABS:
        page.evaluate("""([tab, voices]) => {
          info.voice_print = voices; settingsTab = tab; view = 'settings';
          drawPage(); }""", ["general" if tab == "usage" else "usage", NEW])
        page.click(f'.settings .tabs button[data-tab="{tab}"]')
        page.wait_for_selector(".settings .tab-body > *", state="attached")
        page.wait_for_timeout(1500)
        assert not wrong, tab
    page.evaluate("settingsTab = 'general'; drawPage()")
    assert page.locator(".vp-buttons button").count() == 1
    page.wait_for_selector(".jingle-box select")
    # What is further down, the checks among it, is there and can be pressed.
    page.click(".doctor-box .btn")
    page.wait_for_selector(".doctor-list li", timeout=60000)
    page.click(".remote-speech-box [data-test]")
    page.wait_for_timeout(500)
    assert not wrong
    assert not opened, "a terminal window opened"
    page.close()
