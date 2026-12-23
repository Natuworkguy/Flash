# pylint: disable=C0114,C0115,C0116

import json
import os
import subprocess  # nosec B404
import sys

import pytest

from flash import browser, images, tools
from flash.tools import (
    glob_tool,
    grep_tool,
    interact,
    open_page,
    read_tool,
    screenshot,
    send_image,
    shell_tool,
    take_pending_images,
    view_image,
    write_tool,
)


def test_shell_tool_timeout(monkeypatch):
    # This might be tricky to test without actually waiting 15 seconds
    # but we can mock the run to raise TimeoutExpired
    def mock_run(*args, **kwargs):
        raise subprocess.TimeoutExpired(args[0], 15)

    monkeypatch.setattr(tools, "_run_owned", mock_run)
    monkeypatch.setattr(tools, "NO_COMMAND_CONFIRMATION", True)

    result = shell_tool("long_command")
    assert "Command timed out" in result  # nosec B101
    assert "non-interactively" in result  # nosec B101


def test_shell_tool_success(monkeypatch):
    class MockResult:
        stdout = "success"
        stderr = ""
        returncode = 0

    def mock_run(*_, **__):
        return MockResult.stdout, MockResult.stderr, MockResult.returncode, \
            False

    monkeypatch.setattr(tools, "_run_owned", mock_run)
    monkeypatch.setattr(tools, "NO_COMMAND_CONFIRMATION", True)

    result = shell_tool("echo success")
    assert result == "success"  # nosec B101


def test_shell_tool_runs_for_real(monkeypatch):
    monkeypatch.setattr(tools, "NO_COMMAND_CONFIRMATION", True)
    # Windows runs commands in PowerShell, everything else in sh.
    command = ("Write-Output hi; [Console]::Error.WriteLine('oops'); exit 3"
               if os.name == "nt" else "echo hi; echo oops >&2; exit 3")
    assert shell_tool(command) == "(exit 3)\nhi\noops"  # nosec B101


@pytest.mark.skipif(not hasattr(__import__("os"), "killpg"),
                    reason="process groups are POSIX")
def test_stop_ends_a_running_command_and_what_it_started(monkeypatch,
                                                         tmp_path):
    import threading
    import time

    monkeypatch.setattr(tools, "NO_COMMAND_CONFIRMATION", True)
    pid_file = tmp_path / "child"
    # Its child and it, written so that every system's shell can start them.
    script = tmp_path / "starts.py"
    script.write_text(f"""
import pathlib, subprocess, sys
sleeper = [sys.executable, "-c", "import time; time.sleep(30)"]
child = subprocess.Popen(sleeper)
pathlib.Path({str(pid_file)!r}).write_text(str(child.pid))
print("started", flush=True)
child.wait()
""", encoding="utf-8")
    said = {}

    def work():
        with tools.running_as("chat1"):
            said["out"] = shell_tool(
                f'"{sys.executable}" "{script}"', timeout=60)

    runner = threading.Thread(target=work)
    started = time.monotonic()
    runner.start()
    while not pid_file.exists() or not pid_file.read_text(
            encoding="utf-8").strip():
        assert time.monotonic() - started < 10  # nosec B101
        time.sleep(0.05)
    child = int(pid_file.read_text(encoding="utf-8"))

    # Someone else's Stop does nothing to it.
    assert tools.stop_commands("chat2") == 0  # nosec B101
    assert tools.stop_commands("chat1") == 1  # nosec B101
    runner.join(10)
    assert not runner.is_alive()  # nosec B101
    assert time.monotonic() - started < 10  # nosec B101
    assert said["out"].startswith("Stopped by the user")  # nosec B101
    assert "started" in said["out"]  # nosec B101
    # The sleep it started went too.
    time.sleep(0.2)
    assert _ended(child)  # nosec B101


def _ended(pid):
    """Whether PID is gone, or dead and waiting to be reaped."""

    from pathlib import Path

    from flash import sparks

    if not sparks.alive(pid):
        return True
    status = Path(f"/proc/{pid}/status")
    if status.exists():
        return "\nState:\tZ" in status.read_text(encoding="utf-8")
    return False


def test_glob_tool_finds_matching_files(tmp_path):
    (tmp_path / "a.py").write_text("print(1)", encoding="utf-8")
    (tmp_path / "b.txt").write_text("not python", encoding="utf-8")
    sub = tmp_path / "sub"
    sub.mkdir()
    (sub / "c.py").write_text("print(2)", encoding="utf-8")

    result = glob_tool("*.py", str(tmp_path))
    assert "a.py" in result  # nosec B101
    assert "sub/c.py" in result  # nosec B101
    assert "b.txt" not in result  # nosec B101


def test_glob_tool_missing_path():
    result = glob_tool("*.py", "/no/such/directory")
    assert "not found" in result  # nosec B101


def test_grep_tool_finds_matches(tmp_path):
    (tmp_path / "a.py").write_text("def foo():\n    return 1\n",
                                   encoding="utf-8")
    (tmp_path / "b.py").write_text("def bar():\n    return 2\n",
                                   encoding="utf-8")

    result = grep_tool("def foo", str(tmp_path))
    assert "a.py:1:" in result  # nosec B101
    assert "b.py" not in result  # nosec B101


def test_grep_tool_glob_filter(tmp_path):
    (tmp_path / "a.py").write_text("target\n", encoding="utf-8")
    (tmp_path / "a.txt").write_text("target\n", encoding="utf-8")

    result = grep_tool("target", str(tmp_path), glob_filter="*.py")
    assert "a.py:1:" in result  # nosec B101
    assert "a.txt" not in result  # nosec B101


def test_grep_tool_case_insensitive(tmp_path):
    (tmp_path / "a.py").write_text("HELLO world\n", encoding="utf-8")

    assert "No matches" in grep_tool("hello", str(tmp_path))  # nosec B101
    result = grep_tool("hello", str(tmp_path), case_insensitive=True)
    assert "HELLO world" in result  # nosec B101


def test_grep_tool_invalid_regex():
    result = grep_tool("(", ".")
    assert "invalid regex" in result  # nosec B101


def test_grep_tool_missing_path():
    result = grep_tool("x", "/no/such/directory")
    assert "not found" in result  # nosec B101


def test_view_image_queues_the_bytes(tmp_path, monkeypatch):
    take_pending_images()
    # No model name means no /api/show call, keeping the test offline.
    monkeypatch.setattr(tools, "MODEL_NAME", "")
    image = tmp_path / "shot.png"
    data = b"not really a png, but the tool only checks the file"
    image.write_bytes(data)

    result = view_image(str(image))
    assert "Attached shot.png" in result  # nosec B101
    assert take_pending_images() == [data]  # nosec B101
    assert take_pending_images() == []  # nosec B101


def test_view_image_missing_file(tmp_path):
    take_pending_images()

    result = view_image(str(tmp_path / "nope.png"))
    assert "Image not found" in result  # nosec B101
    assert take_pending_images() == []  # nosec B101


def test_view_image_unsupported_type(tmp_path):
    take_pending_images()
    text_file = tmp_path / "notes.txt"
    text_file.write_text("hello", encoding="utf-8")

    result = view_image(str(text_file))
    assert "Unsupported image type" in result  # nosec B101
    assert take_pending_images() == []  # nosec B101


def test_view_image_too_large(tmp_path, monkeypatch):
    take_pending_images()
    monkeypatch.setattr(images, "MAX_IMAGE_BYTES", 10)
    image = tmp_path / "big.png"
    image.write_bytes(b"x" * 100)

    result = view_image(str(image))
    assert "too large" in result  # nosec B101
    assert take_pending_images() == []  # nosec B101


def test_view_image_refuses_a_model_without_vision(tmp_path, monkeypatch):
    take_pending_images()
    monkeypatch.setattr(tools, "MODEL_NAME", "text-only")
    monkeypatch.setattr(tools, "model_sees_images", lambda *_: False)
    image = tmp_path / "shot.png"
    image.write_bytes(b"data")

    result = view_image(str(image))
    assert "no vision support" in result  # nosec B101
    assert take_pending_images() == []  # nosec B101


def test_view_image_refuses_relative_hidden_and_outside_paths(tmp_path):
    take_pending_images()
    hidden = tmp_path / ".secret"
    hidden.mkdir()
    (hidden / "key.png").write_bytes(b"data")

    assert "not an absolute path" in view_image("shot.png")  # nosec B101
    assert "hidden path" in view_image(  # nosec B101
        str(hidden / "key.png"))
    assert "outside your home" in view_image(  # nosec B101
        os.path.abspath("/etc/shot.png"))
    assert take_pending_images() == []  # nosec B101


def test_view_image_is_a_spark_tool_only():
    assert "view_image" in tools.SPARK_TOOL_NAMES  # nosec B101
    assert "view_image" not in tools.SUBAGENT_TOOL_NAMES  # nosec B101


def _fake_capture(png=b"png bytes", problems=(), error=""):
    """Stand in for a real Chromium run, writing the file it promises."""

    def capture(_url, out, **_kwargs):
        if not error:
            out.write_bytes(png)

        return list(problems), error

    return capture


def test_screenshot_queues_the_rendered_page(tmp_path, monkeypatch):
    take_pending_images()
    monkeypatch.setattr(tools, "MODEL_NAME", "")
    monkeypatch.setattr(tools, "SCRATCH_DIR", str(tmp_path))
    monkeypatch.setattr(tools, "capture", _fake_capture())
    page = tmp_path / "index.html"
    page.write_text("<h1>hi</h1>", encoding="utf-8")

    result = screenshot(str(page))
    assert "Rendered file://" in result  # nosec B101
    assert take_pending_images() == [b"png bytes"]  # nosec B101


def test_screenshot_reports_page_errors(tmp_path, monkeypatch):
    take_pending_images()
    monkeypatch.setattr(tools, "MODEL_NAME", "")
    monkeypatch.setattr(tools, "SCRATCH_DIR", str(tmp_path))
    monkeypatch.setattr(
        tools,
        "capture",
        _fake_capture(problems=["page error: boom is not defined"]),
    )
    page = tmp_path / "broken.html"
    page.write_text("<script>boom()</script>", encoding="utf-8")

    result = screenshot(str(page))
    assert "boom is not defined" in result  # nosec B101
    assert take_pending_images() == [b"png bytes"]  # nosec B101


def test_screenshot_clamps_an_absurd_viewport(tmp_path, monkeypatch):
    take_pending_images()
    monkeypatch.setattr(tools, "MODEL_NAME", "")
    monkeypatch.setattr(tools, "SCRATCH_DIR", str(tmp_path))
    seen = {}

    def capture(_url, out, **kwargs):
        seen.update(kwargs)
        out.write_bytes(b"png")
        return [], ""

    monkeypatch.setattr(tools, "capture", capture)
    page = tmp_path / "index.html"
    page.write_text("<h1>hi</h1>", encoding="utf-8")

    screenshot(str(page), width=999999, height=0, wait_ms="soon")
    assert seen["width"] == tools.MAX_SCREENSHOT_SIDE  # nosec B101
    assert seen["height"] == tools.MIN_SCREENSHOT_SIDE  # nosec B101
    assert seen["wait_ms"] == tools.DEFAULT_SCREENSHOT_WAIT_MS  # nosec B101


def test_screenshot_surfaces_a_capture_failure(tmp_path, monkeypatch):
    take_pending_images()
    monkeypatch.setattr(tools, "MODEL_NAME", "")
    monkeypatch.setattr(tools, "SCRATCH_DIR", str(tmp_path))
    monkeypatch.setattr(
        tools,
        "capture",
        _fake_capture(error=browser.BROWSER_HINT),
    )
    page = tmp_path / "index.html"
    page.write_text("<h1>hi</h1>", encoding="utf-8")

    result = screenshot(str(page))
    assert "playwright install chromium" in result  # nosec B101
    assert take_pending_images() == []  # nosec B101


def test_screenshot_refuses_a_model_without_vision(tmp_path, monkeypatch):
    take_pending_images()
    monkeypatch.setattr(tools, "MODEL_NAME", "text-only")
    monkeypatch.setattr(tools, "model_sees_images", lambda *_: False)
    page = tmp_path / "index.html"
    page.write_text("<h1>hi</h1>", encoding="utf-8")

    result = screenshot(str(page))
    assert "no vision support" in result  # nosec B101
    assert take_pending_images() == []  # nosec B101


def test_resolve_target_accepts_urls_and_local_pages(tmp_path):
    assert browser.resolve_target("https://example.com") == (  # nosec B101
        "https://example.com",
        "",
    )

    page = tmp_path / "index.html"
    page.write_text("<h1>hi</h1>", encoding="utf-8")
    url, why = browser.resolve_target(str(page))
    assert why == ""  # nosec B101
    assert url is not None  # nosec B101
    assert url.startswith("file://")  # nosec B101


def test_resolve_target_rejects_what_it_cannot_render(tmp_path):
    _, why = browser.resolve_target(str(tmp_path / "missing.html"))
    assert "Page not found" in why  # nosec B101

    _, why = browser.resolve_target(str(tmp_path))
    assert "is a directory" in why  # nosec B101

    script = tmp_path / "app.py"
    script.write_text("print('hi')", encoding="utf-8")
    _, why = browser.resolve_target(str(script))
    assert "not a page Flash can render" in why  # nosec B101

    _, why = browser.resolve_target("ftp://example.com/page.html")
    assert "Cannot open a 'ftp:' URL" in why  # nosec B101


def test_read_tool_numbers_lines(tmp_path):
    target = tmp_path / "renderer.py"
    target.write_text("\n".join(f"line {i}" for i in range(1, 21)),
                      encoding="utf-8")

    result = read_tool(str(target), offset=2, limit=19)

    assert "     2\tline 2" in result  # nosec B101
    assert "    20\tline 20" in result  # nosec B101
    assert "line 1\n" not in result  # nosec B101


def test_read_tool_reports_remaining_lines(tmp_path):
    target = tmp_path / "long.txt"
    target.write_text("\n".join(str(i) for i in range(1, 11)),
                      encoding="utf-8")

    result = read_tool(str(target), limit=4)

    assert "6 more lines" in result  # nosec B101
    assert "offset=5" in result  # nosec B101


def test_read_tool_offset_past_end(tmp_path):
    target = tmp_path / "short.txt"
    target.write_text("only one line", encoding="utf-8")

    result = read_tool(str(target), offset=99)

    assert "past the end" in result  # nosec B101


def test_read_tool_missing_and_directory(tmp_path):
    assert "not found" in read_tool(str(tmp_path / "nope.txt"))  # nosec B101
    assert "is a directory" in read_tool(str(tmp_path))  # nosec B101


def test_read_tool_extracts_docx_text(tmp_path):
    import docx

    target = tmp_path / "notes.docx"
    document = docx.Document()
    document.add_paragraph("Hello from docx.")
    document.save(target)

    result = read_tool(str(target))

    assert "Hello from docx." in result  # nosec B101


def test_read_tool_reports_legacy_doc(tmp_path):
    target = tmp_path / "old.doc"
    target.write_bytes(b"not a real .doc file")

    result = read_tool(str(target))

    assert "Save it as .docx" in result  # nosec B101


def test_write_tool_creates_file(tmp_path, monkeypatch):
    monkeypatch.setattr(tools, "NO_COMMAND_CONFIRMATION", True)
    target = tmp_path / "new" / "file.py"

    result = write_tool(str(target), "print(1)\nprint(2)\n")

    assert target.read_text(
            encoding="utf-8") == "print(1)\nprint(2)\n"  # nosec B101
    assert "Created 2 lines" in result  # nosec B101


def test_write_tool_preserves_newlines_verbatim(tmp_path, monkeypatch):
    monkeypatch.setattr(tools, "NO_COMMAND_CONFIRMATION", True)
    target = tmp_path / "verbatim.txt"

    write_tool(str(target), "a\nb\n")

    assert target.read_bytes() == b"a\nb\n"  # nosec B101


def test_write_tool_blocked_leaves_file_untouched(tmp_path, monkeypatch):
    monkeypatch.setattr(tools, "NO_COMMAND_CONFIRMATION", False)
    monkeypatch.setattr("builtins.input", lambda: "n")
    target = tmp_path / "keep.txt"
    target.write_text("original", encoding="utf-8")

    result = write_tool(str(target), "replaced")

    assert target.read_text(encoding="utf-8") == "original"  # nosec B101
    assert "blocked by user" in result  # nosec B101


def test_diff_preview_counts_changes():
    preview, omitted, additions, removals = tools._diff_preview(
        "a\nb\nc", "a\nB\nc", "f.txt"
    )

    assert additions == 1  # nosec B101
    assert removals == 1  # nosec B101
    assert omitted == 0  # nosec B101
    assert "-b" in preview  # nosec B101
    assert "+B" in preview  # nosec B101


def _fake_page(monkeypatch, tmp_path, *, elements=(), problems=()):
    """Stand in for a live Chromium, writing the screenshot it promises."""

    monkeypatch.setattr(tools, "MODEL_NAME", "")
    monkeypatch.setattr(tools, "SCRATCH_DIR", str(tmp_path))
    monkeypatch.setattr(tools, "model_sees_images", lambda *_: True)
    monkeypatch.setattr(tools, "page_is_open", lambda: True)
    monkeypatch.setattr(
        tools, "page_where", lambda: ("http://localhost/page", "Demo")
    )
    monkeypatch.setattr(tools, "page_elements", lambda: (list(elements), ""))
    monkeypatch.setattr(tools, "page_problems", lambda: list(problems))

    def snapshot(out, **_kwargs):
        out.write_bytes(b"png bytes")

        return ""

    monkeypatch.setattr(tools, "page_snapshot", snapshot)


def test_open_page_shows_the_page_and_what_it_can_click(tmp_path, monkeypatch):
    take_pending_images()
    _fake_page(
        monkeypatch,
        tmp_path,
        elements=['[1] button "Add one"'],
        problems=["page error: boom is not defined"],
    )
    monkeypatch.setattr(tools, "browser_open", lambda *_a, **_k: "")
    page = tmp_path / "index.html"
    page.write_text("<button>Add one</button>", encoding="utf-8")

    result = open_page(str(page))

    assert "Opened file://" in result  # nosec B101
    assert '[1] button "Add one"' in result  # nosec B101
    assert "boom is not defined" in result  # nosec B101
    assert take_pending_images() == [b"png bytes"]  # nosec B101


def test_open_page_surfaces_a_browser_that_will_not_start(
    tmp_path, monkeypatch
):
    take_pending_images()
    _fake_page(monkeypatch, tmp_path)
    monkeypatch.setattr(
        tools, "browser_open", lambda *_a, **_k: browser.BROWSER_HINT
    )
    page = tmp_path / "index.html"
    page.write_text("<h1>hi</h1>", encoding="utf-8")

    result = open_page(str(page))

    assert "playwright install chromium" in result  # nosec B101
    assert take_pending_images() == []  # nosec B101


def test_interact_needs_a_page_to_be_open(tmp_path, monkeypatch):
    take_pending_images()
    _fake_page(monkeypatch, tmp_path)
    monkeypatch.setattr(tools, "page_is_open", lambda: False)

    result = interact("click", selector="1")

    assert "No page is open" in result  # nosec B101
    assert take_pending_images() == []  # nosec B101


def test_interact_shows_the_page_after_every_action(tmp_path, monkeypatch):
    take_pending_images()
    _fake_page(monkeypatch, tmp_path, elements=['[1] button "Add one"'])
    monkeypatch.setattr(
        tools, "browser_interact", lambda *_a, **_k: ("Clicked 1.", "")
    )

    result = interact("click", selector="1")

    assert "Clicked 1." in result  # nosec B101
    assert '[1] button "Add one"' in result  # nosec B101
    assert take_pending_images() == [b"png bytes"]  # nosec B101


def test_interact_still_shows_the_page_when_the_action_fails(
    tmp_path, monkeypatch
):
    take_pending_images()
    _fake_page(monkeypatch, tmp_path, elements=['[1] button "Add one"'])
    monkeypatch.setattr(
        tools,
        "browser_interact",
        lambda *_a, **_k: ("", "Nothing on the page matches 'ghost'."),
    )

    result = interact("click", selector="ghost")

    assert "did not work" in result  # nosec B101
    assert '[1] button "Add one"' in result  # nosec B101
    assert take_pending_images() == [b"png bytes"]  # nosec B101


def test_interact_close_shuts_the_browser(tmp_path, monkeypatch):
    take_pending_images()
    _fake_page(monkeypatch, tmp_path)
    closed = []
    monkeypatch.setattr(tools, "close_session", lambda: closed.append(1) or 1)

    result = interact("close")

    assert closed == [1]  # nosec B101
    assert "Closed the browser" in result  # nosec B101
    assert take_pending_images() == []  # nosec B101


class _FakeLocator:
    """The little of Playwright's locator that `_locate` leans on."""

    def __init__(self, count):
        self._count = count
        self.first = self

    def count(self):
        return self._count


class _FakePage:
    """A page where only the given selectors match anything."""

    def __init__(self, matches):
        self.matches = matches
        self.asked = []

    def locator(self, selector):
        self.asked.append(selector)

        return _FakeLocator(self.matches.get(selector, 0))

    def get_by_text(self, text):
        return _FakeLocator(self.matches.get(f"text={text}", 0))


def test_locate_takes_an_element_number():
    page = _FakePage({'[data-flash-id="3"]': 1})

    assert browser._locate(page, "3") is not None  # nosec B101


def test_locate_falls_back_from_a_selector_to_the_visible_text():
    page = _FakePage({"text=Sign in": 1})

    assert browser._locate(page, "Sign in") is not None  # nosec B101
    assert "Sign in" in page.asked  # nosec B101


def test_locate_explains_a_stale_element_number():
    page = _FakePage({})

    with pytest.raises(browser.PageProblem) as caught:
        browser._locate(page, "9")

    assert "no element 9" in str(caught.value)  # nosec B101


def test_interact_turns_down_an_action_it_does_not_have(monkeypatch):
    monkeypatch.setattr(browser, "is_open", lambda: True)

    _, why = browser.interact("frobnicate")

    assert "Unknown action" in why  # nosec B101


class _FakeMouse:
    """Records what the agent did with Playwright's mouse."""

    def __init__(self):
        self.done = []

    def move(self, x, y, steps=1):
        self.done.append(("move", x, y))

    def click(self, x, y):
        self.done.append(("click", x, y))

    def down(self):
        self.done.append(("down",))

    def up(self):
        self.done.append(("up",))


def test_the_mouse_moves_clicks_and_drags_at_points():
    page = type("Page", (), {})()
    page.mouse = _FakeMouse()

    moved = browser._act_move(page, "", "120, 48")
    clicked = browser._act_click(page, "", "(300,200)")
    dragged = browser._act_drag(page, "", "10,20 to 400,20")

    assert moved == "Moved the mouse to 120,48."  # nosec B101
    assert clicked == "Clicked at 300,200."  # nosec B101
    assert dragged == "Dragged from 10,20 to 400,20."  # nosec B101
    assert page.mouse.done == [  # nosec B101
        ("move", 120, 48),
        ("move", 300, 200), ("click", 300, 200),
        ("move", 10, 20), ("down",), ("move", 400, 20), ("up",),
    ]


def test_the_mouse_says_what_it_needs():
    page = type("Page", (), {})()
    page.mouse = _FakeMouse()

    for act, value, needs in (
        (browser._act_click, "", "click needs a selector"),
        (browser._act_move, "somewhere", "move needs a selector"),
        (browser._act_drag, "10,20", "drag needs two points"),
    ):
        with pytest.raises(browser.PageProblem, match=needs):
            act(page, "", value)
    assert page.mouse.done == []  # nosec B101


def test_screenshot_can_rest_the_mouse_first(tmp_path, monkeypatch):
    take_pending_images()
    monkeypatch.setattr(tools, "MODEL_NAME", "")
    monkeypatch.setattr(tools, "SCRATCH_DIR", str(tmp_path))
    seen = {}

    def capture(_url, out, **kwargs):
        seen.update(kwargs)
        out.write_bytes(b"png")
        return [], ""

    monkeypatch.setattr(tools, "capture", capture)
    page = tmp_path / "index.html"
    page.write_text("<button>hi</button>", encoding="utf-8")

    screenshot(str(page))
    assert seen["mouse"] is None  # nosec B101

    screenshot(str(page), mouse="40,12")
    assert seen["mouse"] == (40.0, 12.0)  # nosec B101


def test_each_step_is_a_frame_of_one_run_for_the_user(tmp_path, monkeypatch):
    from flash.theme import capture_tool_output

    take_pending_images()
    _fake_page(monkeypatch, tmp_path)
    monkeypatch.setattr(tools, "browser_open", lambda *_a, **_k: "")
    monkeypatch.setattr(
        tools, "browser_interact", lambda *_a, **_k: ("Clicked at 5,5.", "")
    )
    page = tmp_path / "index.html"
    page.write_text("<h1>hi</h1>", encoding="utf-8")
    sent = []

    with capture_tool_output(lambda kind, text, _style: sent.append(
        (kind, text)
    )):
        open_page(str(page))
        tools.interact("click", value="5,5")
        open_page(str(page))

    frames = [json.loads(text) for kind, text in sent if kind == "browser"]
    assert [f["note"] for f in frames] == [  # nosec B101
        "Opened index.html at 1280x800", "Clicked at 5,5.",
        "Opened index.html at 1280x800",
    ]
    # One run a page opened: a second open_page starts another.
    assert frames[0]["run"] == frames[1]["run"]  # nosec B101
    assert frames[1]["run"] != frames[2]["run"]  # nosec B101
    assert frames[0]["title"] == "Demo"  # nosec B101


def test_a_blind_model_still_shows_the_user_its_browser(
    tmp_path, monkeypatch
):
    from flash.theme import capture_tool_output

    take_pending_images()
    _fake_page(monkeypatch, tmp_path)
    monkeypatch.setattr(tools, "model_sees_images", lambda *_: False)
    monkeypatch.setattr(tools, "browser_open", lambda *_a, **_k: "")
    page = tmp_path / "index.html"
    page.write_text("<h1>hi</h1>", encoding="utf-8")
    sent = []

    with capture_tool_output(lambda kind, text, _style: sent.append(kind)):
        result = open_page(str(page))

    assert "browser" in sent  # nosec B101
    assert "no vision" in result  # nosec B101
    # The picture is the user's, not the model's.
    assert take_pending_images() == []  # nosec B101


def test_write_tool_appends_instead_of_replacing(tmp_path, monkeypatch):
    monkeypatch.setattr(tools, "NO_COMMAND_CONFIRMATION", True)
    target = tmp_path / "long.py"

    write_tool(str(target), "first\nsecond\n")
    result = write_tool(str(target), "third\n", append=True)

    assert target.read_bytes() == b"first\nsecond\nthird\n"  # nosec B101
    assert "Appended 1 line" in result  # nosec B101
    assert "now has 3 lines" in result  # nosec B101


def test_write_tool_append_creates_a_missing_file(tmp_path, monkeypatch):
    monkeypatch.setattr(tools, "NO_COMMAND_CONFIRMATION", True)
    target = tmp_path / "new" / "part.txt"

    write_tool(str(target), "start\n", append=True)

    assert target.read_bytes() == b"start\n"  # nosec B101


def test_write_tool_append_joins_a_file_with_no_trailing_newline(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(tools, "NO_COMMAND_CONFIRMATION", True)
    target = tmp_path / "seam.txt"
    target.write_bytes(b"tail")

    write_tool(str(target), "ing\n", append=True)

    assert target.read_bytes() == b"tailing\n"  # nosec B101


def test_write_tool_append_blocked_leaves_the_file_untouched(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(tools, "NO_COMMAND_CONFIRMATION", False)
    monkeypatch.setattr("builtins.input", lambda: "n")
    target = tmp_path / "keep.txt"
    target.write_bytes(b"original\n")

    result = write_tool(str(target), "more\n", append=True)

    assert target.read_bytes() == b"original\n"  # nosec B101
    assert "blocked by user" in result  # nosec B101


def _png(tmp_path, name="art.png", data=b"pretend png bytes"):
    image = tmp_path / name
    image.write_bytes(data)
    return image


@pytest.fixture
def plain_terminal(monkeypatch):
    """A tty that speaks no graphics protocol."""

    for name in ("TMUX", "STY", "KITTY_WINDOW_ID", "LC_TERMINAL"):
        monkeypatch.delenv(name, raising=False)
    # Patching isatty below makes rich think it can animate, and the
    # sweep would then sleep through every one of these tests.
    monkeypatch.setenv("FLASH_NO_ANIMATION", "1")
    monkeypatch.setenv("TERM", "xterm-256color")
    monkeypatch.setenv("TERM_PROGRAM", "Apple_Terminal")
    monkeypatch.setattr(tools.sys.stdout, "isatty", lambda: True)


def test_graphics_protocol_reads_kitty(monkeypatch, plain_terminal):
    monkeypatch.setenv("KITTY_WINDOW_ID", "1")

    assert tools._graphics_protocol() == "kitty"  # nosec B101


def test_graphics_protocol_reads_iterm(monkeypatch, plain_terminal):
    monkeypatch.setenv("TERM_PROGRAM", "iTerm.app")

    assert tools._graphics_protocol() == "iterm"  # nosec B101


def test_graphics_protocol_gives_up_inside_tmux(monkeypatch, plain_terminal):
    # An unwrapped graphics escape corrupts the pane, so tmux gets the
    # viewer fallback rather than a mangled screen.
    monkeypatch.setenv("KITTY_WINDOW_ID", "1")
    monkeypatch.setenv("TMUX", "/tmp/tmux-501/default,123,0")  # nosec B108

    assert tools._graphics_protocol() == ""  # nosec B101


def test_graphics_protocol_gives_up_when_piped(monkeypatch, plain_terminal):
    monkeypatch.setenv("KITTY_WINDOW_ID", "1")
    monkeypatch.setattr(tools.sys.stdout, "isatty", lambda: False)

    assert tools._graphics_protocol() == ""  # nosec B101


def test_inline_payload_chunks_kitty_over_the_limit():
    data = b"x" * 9000
    out = tools._inline_payload("kitty", data, "big.png")

    # Every chunk but the last is flagged m=1, and the last is m=0.
    assert out.count(b"\033_G") > 1  # nosec B101
    assert b"a=T,f=100,m=1;" in out  # nosec B101
    assert out.rstrip(b"\n").endswith(b"\033\\")  # nosec B101
    assert b"m=0;" in out  # nosec B101


def test_inline_payload_iterm_carries_the_byte_count():
    data = b"pretend png bytes"
    out = tools._inline_payload("iterm", data, "art.png")

    assert b"]1337;File=inline=1" in out  # nosec B101
    assert str(len(data)).encode() in out  # nosec B101
    assert out.endswith(b"\a\n")  # nosec B101


def test_send_image_draws_inline_when_the_terminal_can(
    tmp_path, monkeypatch, plain_terminal
):
    monkeypatch.setenv("KITTY_WINDOW_ID", "1")
    written = []

    def draw(protocol, data, name, indent=0):
        written.append((protocol, data, name, indent))
        return True

    monkeypatch.setattr(tools, "_draw_inline", draw)

    result = send_image(str(_png(tmp_path)))

    assert written and written[0][0] == "kitty"  # nosec B101
    # Drawn inside the result gutter, not out at column zero.
    assert written[0][3] == tools.RESULT_INDENT  # nosec B101
    assert "drawn in the user's terminal" in result  # nosec B101
    assert "view_image" in result  # nosec B101


def test_send_image_opens_the_viewer_when_it_cannot(
    tmp_path, monkeypatch, plain_terminal
):
    opened = []
    monkeypatch.setattr(
        tools, "_open_in_viewer", lambda path: opened.append(path) or ""
    )

    result = send_image(str(_png(tmp_path)))

    assert opened == [tmp_path / "art.png"]  # nosec B101
    assert "image viewer" in result  # nosec B101


def test_send_image_reports_a_viewer_that_failed(
    tmp_path, monkeypatch, plain_terminal
):
    monkeypatch.setattr(
        tools, "_open_in_viewer", lambda path: "the viewer failed (OSError)"
    )

    result = send_image(str(_png(tmp_path)))

    assert "could not display it" in result  # nosec B101
    assert "the viewer failed" in result  # nosec B101


def test_send_image_falls_back_when_the_draw_fails(
    tmp_path, monkeypatch, plain_terminal
):
    # The escape went nowhere, so the file still has to reach the user.
    monkeypatch.setenv("KITTY_WINDOW_ID", "1")
    monkeypatch.setattr(
        tools, "_draw_inline", lambda p, d, n, i=0: False
    )
    opened = []
    monkeypatch.setattr(
        tools, "_open_in_viewer", lambda path: opened.append(path) or ""
    )

    result = send_image(str(_png(tmp_path)))

    assert opened  # nosec B101
    assert "image viewer" in result  # nosec B101


def test_send_image_missing_file(tmp_path):
    result = send_image(str(tmp_path / "nope.png"))

    assert "Image not found" in result  # nosec B101


def test_send_image_unsupported_type(tmp_path):
    notes = tmp_path / "notes.txt"
    notes.write_text("hello", encoding="utf-8")

    result = send_image(str(notes))

    assert "Unsupported image type" in result  # nosec B101


def test_send_image_never_queues_it_for_the_model(
    tmp_path, monkeypatch, plain_terminal
):
    # send_image shows the user; only view_image attaches to the chat.
    take_pending_images()
    monkeypatch.setattr(tools, "_open_in_viewer", lambda path: "")

    send_image(str(_png(tmp_path)))

    assert take_pending_images() == []  # nosec B101


def test_send_image_is_registered():
    assert tools.FUNCTIONS["send_image"] is send_image  # nosec B101
    names = {
        entry["function"]["name"]
        for entry in tools.tools
        if entry.get("type") == "function"
    }
    assert "send_image" in names  # nosec B101


PNG_2X2 = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000020000000208020000"
    "00fdd49a730000000a49444154789c6360000000020001e221bc3300"
    "00000049454e44ae426082"
)


def test_image_size_reads_a_png():
    assert tools._image_size(PNG_2X2) == (2, 2)  # nosec B101


def test_image_size_reads_a_gif():
    # GIF carries width and height little-endian at byte 6.
    gif = b"GIF89a" + (640).to_bytes(2, "little") + (480).to_bytes(2, "little")

    assert tools._image_size(gif + b"\x00" * 8) == (640, 480)  # nosec B101


def test_image_size_reads_a_bmp():
    import struct

    bmp = b"BM" + b"\x00" * 16 + struct.pack("<ii", 800, -600)

    # A negative height is a top-down BMP, still 600 pixels tall.
    assert tools._image_size(bmp + b"\x00" * 8) == (800, 600)  # nosec B101


def test_image_size_reads_every_webp_layout():
    head = b"RIFF" + b"\x00" * 4 + b"WEBP"

    lossy = head + b"VP8 " + b"\x00" * 10 + (300).to_bytes(2, "little") \
        + (200).to_bytes(2, "little")
    assert tools._image_size(lossy) == (300, 200)  # nosec B101

    bits = (300 - 1) | ((200 - 1) << 14)
    lossless = head + b"VP8L" + b"\x00" * 5 + bits.to_bytes(4, "little")
    assert tools._image_size(lossless) == (300, 200)  # nosec B101

    extended = head + b"VP8X" + b"\x00" * 8 \
        + (299).to_bytes(3, "little") + (199).to_bytes(3, "little")
    assert tools._image_size(extended) == (300, 200)  # nosec B101


def test_image_size_shrugs_at_a_truncated_header():
    # A half-written file must label the result, never raise.
    assert tools._image_size(b"\x89PNG\r\n\x1a\n") == (0, 0)  # nosec B101
    assert tools._image_size(b"") == (0, 0)  # nosec B101
    assert tools._image_size(b"\xff\xd8\xff") == (0, 0)  # nosec B101


def test_display_path_shortens_home(tmp_path, monkeypatch):
    monkeypatch.setattr(tools.Path, "home", classmethod(lambda cls: tmp_path))
    inside = tmp_path / "shots" / "art.png"
    inside.parent.mkdir()
    inside.touch()

    shown = tools._display_path(inside)

    assert shown.startswith("~")  # nosec B101
    assert "shots" in shown  # nosec B101


def test_display_path_is_absolute_outside_home(tmp_path, monkeypatch):
    monkeypatch.setattr(
        tools.Path, "home", classmethod(lambda cls: tmp_path / "elsewhere")
    )
    art = tmp_path / "art.png"
    art.touch()

    assert tools._display_path(art) == str(art.resolve())  # nosec B101


def test_animation_is_off_without_a_terminal(monkeypatch):
    monkeypatch.delenv("FLASH_NO_ANIMATION", raising=False)
    monkeypatch.setattr(
        type(tools.console), "is_terminal", property(lambda self: False)
    )

    assert not tools._animating()  # nosec B101


def test_animation_is_off_when_switched_off(monkeypatch):
    monkeypatch.setenv("FLASH_NO_ANIMATION", "1")
    monkeypatch.setattr(
        type(tools.console), "is_terminal", property(lambda self: True)
    )

    assert not tools._animating()  # nosec B101


def test_sweep_still_prints_the_settled_line_without_motion(monkeypatch):
    monkeypatch.setenv("FLASH_NO_ANIMATION", "1")
    printed = []
    monkeypatch.setattr(tools.console, "print", printed.append)

    tools._sweep_in("  L  art.png  2x2", tools.Text("settled"))

    # One line, and it is the styled one, not a glimmer frame.
    assert len(printed) == 1  # nosec B101
    assert printed[0].plain == "settled"  # nosec B101


def test_sweep_animates_then_settles(monkeypatch):
    # The one test that actually runs the Live loop, so the animated
    # path is covered without every other test paying for it.
    monkeypatch.delenv("FLASH_NO_ANIMATION", raising=False)
    monkeypatch.setattr(
        type(tools.console), "is_terminal", property(lambda self: True)
    )
    monkeypatch.setattr(tools, "SWEEP_FRAME_SECONDS", 0.001)
    frames = []

    class FakeLive:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def update(self, renderable):
            frames.append(renderable)

    monkeypatch.setattr(tools, "Live", FakeLive)
    printed = []
    monkeypatch.setattr(tools.console, "print", printed.append)

    tools._sweep_in("art.png", tools.Text("settled"))

    assert len(frames) > 1  # nosec B101
    assert printed[-1].plain == "settled"  # nosec B101


def test_apart_separates_only_distinct_colors():
    assert tools._apart((0, 0, 0), (255, 255, 255))  # nosec B101
    assert not tools._apart((2, 4, 8), (3, 5, 9))  # nosec B101


def test_palette_is_empty_without_pillow(monkeypatch):
    import builtins

    real = builtins.__import__

    def no_pil(name, *args, **kwargs):
        if name == "PIL" or name.startswith("PIL."):
            raise ImportError("no PIL")
        return real(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", no_pil)

    assert tools._palette(PNG_2X2) == []  # nosec B101


def test_swatch_row_paints_one_block_per_color():
    row = tools._swatch_row(["#d97757", "#1f6feb"])

    assert row.plain.startswith(" " * tools.RESULT_INDENT)  # nosec B101
    styles = [str(span.style) for span in row.spans]
    assert "on #d97757" in styles  # nosec B101
    assert "on #1f6feb" in styles  # nosec B101


def _fake_devtools_session(monkeypatch):
    """A page that is open, as far as the devtools can tell, with a few
    requests and messages already recorded."""

    class Page:
        def is_closed(self):
            return False

    session = browser._Session(None, None)
    session.page = Page()
    session.network = [
        {"n": 1, "method": "GET", "url": "https://x.test/",
         "type": "document", "status": 200, "failure": "",
         "ms": 12, "started": 0},
        {"n": 2, "method": "GET", "url": "https://x.test/api/items",
         "type": "fetch", "status": 404, "failure": "",
         "ms": 30, "started": 0},
        {"n": 3, "method": "GET", "url": "https://cdn.test/a.js",
         "type": "script", "status": None, "failure": "net::ERR_FAILED",
         "ms": 5, "started": 0},
    ]
    session.seq = 3
    session.console = [
        {"type": "log", "text": "hello", "at": 0, "where": ""},
        {"type": "warning", "text": "careful", "at": 0, "where": "a.js:3"},
        {"type": "pageerror", "text": "boom", "at": 0, "where": ""},
    ]
    monkeypatch.setattr(browser, "_session", session)
    return session


def test_devtools_needs_an_open_page(monkeypatch):
    monkeypatch.setattr(browser, "_session", None)

    for action in ("network", "console", "run", "inspect"):
        result = tools.devtools(action, target="1", value="1")
        assert result.startswith("Error: No page is open")  # nosec B101


def test_devtools_refuses_an_unknown_action():
    result = tools.devtools("sources")

    assert "unknown action 'sources'" in result  # nosec B101
    assert "network, request, console, run, inspect" in result  # nosec B101


def test_devtools_lists_the_pages_requests(monkeypatch):
    _fake_devtools_session(monkeypatch)

    result = tools.devtools("network")

    assert "3 requests since the page opened, 2 failed" in result  # nosec B101
    assert (  # nosec B101
        "#2 GET 404 fetch 30ms https://x.test/api/items" in result
    )
    assert "#3 GET failed (net::ERR_FAILED) script" in result  # nosec B101


def test_devtools_filters_requests(monkeypatch):
    _fake_devtools_session(monkeypatch)

    by_address = tools.devtools("network", target="api")
    failed = tools.devtools("network", failed_only=True)
    by_type = tools.devtools("network", target="document")

    assert "#2" in by_address and "#1 " not in by_address  # nosec B101
    assert "#2" in failed and "#3" in failed  # nosec B101
    assert "#1 " not in failed  # nosec B101
    assert "#1 GET 200 document" in by_type  # nosec B101
    assert "#2" not in by_type  # nosec B101


def test_devtools_request_needs_a_known_number(monkeypatch):
    _fake_devtools_session(monkeypatch)

    missing = tools.devtools("request")
    unknown = tools.devtools("request", target="#9")

    assert "needs a request's number" in missing  # nosec B101
    assert "no request #9" in unknown  # nosec B101


def test_devtools_shows_the_console_by_level(monkeypatch):
    session = _fake_devtools_session(monkeypatch)

    everything = tools.devtools("console")
    warnings = tools.devtools("console", level="warn")
    errors = tools.devtools("console", level="error")

    assert "3 messages:" in everything  # nosec B101
    assert "[warning] careful (a.js:3)" in warnings  # nosec B101
    assert "hello" not in warnings  # nosec B101
    assert "[pageerror] boom" in errors  # nosec B101
    session.console.clear()
    assert "logged nothing" in tools.devtools("console")  # nosec B101


def test_devtools_run_needs_code(monkeypatch):
    _fake_devtools_session(monkeypatch)

    assert "needs the JavaScript" in tools.devtools("run")  # nosec B101


def test_ways_to_run_reads_code_as_a_console_would():
    assert browser._ways_to_run("1 + 1") == [  # nosec B101
        "return (1 + 1\n);", "1 + 1",
    ]
    ways = browser._ways_to_run("const a = 2; a * 3")
    assert "const a = 2;\nreturn (a * 3\n);" in ways  # nosec B101
    assert ways[-1] == "const a = 2; a * 3"  # nosec B101
    # A last statement is not a value to hand back.
    ways = browser._ways_to_run("let a = 1;\nreturn a")
    assert all("return (return" not in w for w in ways)  # nosec B101


class TestACallMissingAnArgument:
    """A write cut off at the reply's output limit arrives with its path
    never written; the model must hear that, not a Python TypeError it
    reads as having got the syntax wrong."""

    def test_a_long_write_without_its_path_was_cut_off(self, tmp_path,
                                                       monkeypatch):
        monkeypatch.chdir(tmp_path)

        said = tools.run_tool(("write", {"content": "<html>" + "x" * 5000}))

        assert said.startswith("Error: the write call arrived without "
                               "`path`.")
        assert "cut off" in said and "append=true" in said
        assert list(tmp_path.iterdir()) == []

    def test_a_short_call_is_asked_again_in_full(self):
        said = tools.run_tool(("write", {"content": "hi"}))

        assert "without `path`" in said
        assert "Call it again with every required argument." in said
        assert "cut off" not in said

    def test_missing_arguments_are_checked_before_system_one(self,
                                                             monkeypatch):
        reviewed = []
        monkeypatch.setattr(tools, "_review",
                            lambda name, args: reviewed.append(name))

        tools.run_tool(("write", {"content": "hi"}))

        assert reviewed == []

    def test_optional_arguments_are_not_missing(self):
        assert tools._missing_arguments(
            tools.write_tool, {"path": "a", "content": "b"},
        ) == []


def test_a_parts_move_in_words():
    import math

    still = {"centre": [0, 0, 0], "turn": [0, 0, 0, 1]}
    half = math.radians(-100) / 2
    turned = {"centre": [0.3, 0, 0.3],
              "turn": [0, math.sin(half), 0, math.cos(half)]}
    assert tools._moved(still, still) == ""  # nosec B101
    assert tools._moved(still, turned) == \
        "moved 0.42 m, turned -100° about y"  # nosec B101
    assert tools._moved(turned, still) == \
        "moved 0.42 m, turned 100° about y"  # nosec B101


def test_trying_a_model_needs_a_model_and_steps(tmp_path):
    assert tools.test_3d_model(str(tmp_path / "gone.glb"),
                               [{"click": "door"}]).startswith("Error")
    made = tmp_path / "box.glb"
    made.write_bytes(tools.model3d.to_glb(tools.model3d.build_parts(
        [{"name": "box", "shape": "box"}]), "Box"))
    assert "give steps" in tools.test_3d_model(str(made), [])  # nosec B101


# Printing: subprocess is always faked, so nothing ever prints.

_LPSTAT = ("printer Office_Laser is idle.  enabled since today\n"
           "printer Home_Inkjet is idle.  enabled since today\n"
           "system default destination: Office_Laser\n")


def _fake_print(monkeypatch, lpstat=_LPSTAT, answer="y"):
    calls = []

    def run(command, **_kwargs):
        calls.append(command)
        out = lpstat if command[0] == "lpstat" else "request id is X-1"
        return subprocess.CompletedProcess(command, 0, out, "")

    monkeypatch.setattr(tools.subprocess, "run", run)
    monkeypatch.setattr(tools, "ultra_auto", lambda: False)
    monkeypatch.setattr(tools, "notify_needs_input", lambda: None)
    monkeypatch.setattr(tools, "remote_answer", lambda _q: answer)
    return calls


def test_list_printers_marks_the_default(monkeypatch):
    _fake_print(monkeypatch)
    out = tools.list_printers()
    assert "Office_Laser (default)" in out  # nosec B101
    assert "Home_Inkjet" in out  # nosec B101


def test_list_printers_with_none_set_up(monkeypatch):
    _fake_print(monkeypatch, lpstat="")
    assert "No printer is set up" in tools.list_printers()  # nosec B101


def test_print_asks_then_runs_lp_with_the_options(tmp_path, monkeypatch):
    calls = _fake_print(monkeypatch)
    doc = tmp_path / "ticket.pdf"
    doc.write_bytes(b"%PDF")
    out = tools.print_tool(str(doc), printer="Home_Inkjet", copies=2,
                           pages="1-3, 5", two_sided=True)
    assert out.startswith("Sent to Home_Inkjet")  # nosec B101
    assert calls[-1] == [  # nosec B101
        "lp", "-d", "Home_Inkjet", "-n", "2", "-P", "1-3,5",
        "-o", "sides=two-sided-long-edge", "--", str(doc.resolve())]


def test_print_does_nothing_when_the_user_says_no(tmp_path, monkeypatch):
    calls = _fake_print(monkeypatch, answer="n")
    doc = tmp_path / "a.txt"
    doc.write_text("hi", encoding="utf-8")
    assert "Not printed" in tools.print_tool(str(doc))  # nosec B101
    assert all(c[0] != "lp" for c in calls)  # nosec B101


def test_print_refuses_bad_paths_and_options(tmp_path, monkeypatch):
    calls = _fake_print(monkeypatch)
    doc = tmp_path / "a.txt"
    doc.write_text("hi", encoding="utf-8")
    assert "absolute" in tools.print_tool("a.txt")  # nosec B101
    assert "hidden" in tools.print_tool(str(tmp_path / ".k"))  # nosec B101
    outside = os.path.abspath("/etc/hosts")
    assert "outside" in tools.print_tool(outside)  # nosec B101
    assert "does not exist" in tools.print_tool(  # nosec B101
        str(tmp_path / "gone.pdf"))
    assert "copies" in tools.print_tool(str(doc), copies=0)  # nosec B101
    assert "pages" in tools.print_tool(str(doc), pages="all")  # nosec B101
    assert "no printer called" in tools.print_tool(  # nosec B101
        str(doc), printer="Nope")
    assert all(c[0] != "lp" for c in calls)  # nosec B101


def test_print_with_no_printer_set_up(tmp_path, monkeypatch):
    _fake_print(monkeypatch, lpstat="")
    doc = tmp_path / "a.txt"
    doc.write_text("hi", encoding="utf-8")
    assert "no printer is set up" in tools.print_tool(str(doc))  # nosec B101


def test_print_finds_a_made_document(tmp_path, monkeypatch):
    from flash import sparks

    calls = _fake_print(monkeypatch)
    monkeypatch.setattr(sparks, "sparks_dir", lambda: tmp_path)
    made = tmp_path / "docs" / "s1" / "weekly-brief.md"
    made.parent.mkdir(parents=True)
    made.write_text("# Weekly brief", encoding="utf-8")
    assert tools.print_tool(document="Weekly brief").startswith(  # nosec B101
        "Sent to Office_Laser")
    assert calls[-1][-1] == str(made)  # nosec B101
    assert "no document" in tools.print_tool(document="Other")  # nosec B101


def test_print_always_asks_and_sparks_have_it():
    assert "print" in tools.ALWAYS_ASK_TOOL_NAMES  # nosec B101
    assert "print" in tools.SPARK_TOOL_NAMES  # nosec B101
    assert "print" not in tools.SUBAGENT_TOOL_NAMES  # nosec B101


@pytest.mark.skipif(not hasattr(__import__("os"), "killpg"),
                    reason="process groups are POSIX")
def test_stop_goes_on_at_once_and_ends_what_the_turn_runs(monkeypatch):
    import subprocess
    import time

    monkeypatch.setattr(tools, "STOP_GRACE", 0.3)
    # A provider's program that will not end when asked, and has started
    # one of its own.
    proc = subprocess.Popen(
        ["sh", "-c", "trap '' TERM; sleep 30 & sleep 30; wait"],
        **tools.own_group())
    try:
        with tools.running_as("chat9"), tools.owned_process(proc):
            # Not a command: the Background panel does not list it.
            assert all(row["pid"] != proc.pid  # nosec B101
                       for row in tools.running_shells())
            started = time.monotonic()
            # Not a command, so not counted; ended all the same.
            assert tools.stop_commands("chat9") == 0  # nosec B101
            assert time.monotonic() - started < 0.2  # nosec B101
            proc.wait(timeout=5)
    finally:
        if proc.poll() is None:
            proc.kill()
    # Not left behind for the next Stop.
    assert not tools._helpers.get("chat9")  # nosec B101
