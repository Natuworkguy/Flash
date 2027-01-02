# pylint: disable=C0114,C0116
"""Flash beside Siri and Apple's own apps on a Mac: what goes to them, what
Flash leaves to Siri, and what Siri is told."""

import plistlib
from pathlib import Path

import pytest

from flash import (
    apple_apps,
    launcher,
    mac_shortcuts,
    paths,
    reminders,
    sysclock,
    timers,
    tools,
    voice,
    web,
)

NOW = 1_800_000_000.0


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "FLASH_DIR", tmp_path)
    return tmp_path


# Reminders ------------------------------------------------------------------


@pytest.fixture(name="apple")
def fixture_apple(monkeypatch):
    """Apple Reminders, stood in for."""

    kept = {}

    def add(title, listed="", due="", notes=""):
        ident = f"r{len(kept) + 1}"
        kept[ident] = (title, due)
        return {"list": listed or "Reminders", "id": ident}

    monkeypatch.setenv(timers.APPLE, "on")
    monkeypatch.setattr(reminders, "available", lambda: True)
    monkeypatch.setattr(reminders, "add", add)
    monkeypatch.setattr(reminders, "remove", kept.pop)
    monkeypatch.setattr(timers, "_remind", lambda t: pytest.fail("rang"))
    return kept


def test_a_reminder_goes_to_apple_reminders_and_flash_never_rings_it(apple):
    made = timers.add("Call Sam", "in 1h", now=NOW)
    assert [t for t, _ in apple.values()] == ["Call Sam"]
    # to the minute, and never early
    assert made["at"] >= NOW + 3600 and made["at"] % 60 == 0
    assert "Apple Reminders, Reminders" in timers.words(made)
    assert timers.fire_due(made["at"] + 1) == [] and not timers.upcoming()


def test_one_taken_back_goes_from_there_too(apple):
    made = timers.add("Call Sam", "in 1h", now=NOW)
    assert timers.cancel(made["id"]) and not apple and not timers.upcoming()


def test_flash_rings_what_apple_reminders_will_not_take(monkeypatch, apple):
    timers.add("Tea", "in 1m", now=NOW)     # sooner than it can ring
    assert not apple

    def refuse(*_a, **_k):
        raise reminders.RemindersError("Not allowed.")

    monkeypatch.setattr(reminders, "add", refuse)
    rang = []
    monkeypatch.setattr(timers, "_remind", rang.append)
    assert "kept by Flash" in timers.tool("add", "Bins", "in 1h")
    monkeypatch.setenv(timers.APPLE, "off")
    timers.add("Post", "in 1h", now=NOW)
    assert not any(t.get("apple") for t in timers.upcoming())
    timers.fire_due(9e12)
    assert {t["text"] for t in rang} == {"Tea", "Bins", "Post"}


# Hey Siri -------------------------------------------------------------------


@pytest.mark.parametrize("said, wakes", [
    ("hey flash", True),
    ("hey flash play something", True),
    ("hey siri ask flash about my flight", False),
    ("siri ask flash", False),
    ("hey syria ask flash what is new", False),
    ("hey serie tell flesh to stop", False),
    ("hey siri ask flash hey flash", True),
    ("the new series is on hey flash", True),
])
def test_what_is_said_to_siri_is_siris(said, wakes):
    assert voice._name_heard(said, ["hey flash"]) is wakes


def test_said_to_siri_only_when_the_name_is_in_what_siri_was_asked():
    assert voice._said_to_siri("hey siri ask flash what is new")
    assert not voice._said_to_siri("hey flash")
    assert not voice._said_to_siri("hey siri never mind hey flash")


# Shortcuts ------------------------------------------------------------------


@pytest.fixture(name="cuts")
def fixture_cuts(monkeypatch, tmp_path):
    """The shortcuts command, stood in for."""

    ran = []

    def run(command, **_kw):
        ran.append(command)
        Path(command[command.index("--output-path") + 1]).write_text(
            "21 degrees\n", encoding="utf-8")
        return mac_shortcuts.subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setenv(mac_shortcuts.SETTING, "on")
    monkeypatch.setattr(mac_shortcuts, "usable", lambda: True)
    monkeypatch.setattr(tools, "tool_line", lambda *a, **k: None)
    monkeypatch.setattr(tools, "tool_result", lambda *a, **k: None)
    monkeypatch.setattr(sysclock, "mac_shortcuts", lambda: [
        "Good Night", "Good Morning", "Room Temperature",
        sysclock.shortcut_name()])
    monkeypatch.setattr(mac_shortcuts.subprocess, "run", run)
    return ran


def test_a_shortcut_is_asked_about_once_and_flashs_own_are_left_out(
        cuts, monkeypatch):
    asked = []
    monkeypatch.setattr(tools, "_user_allows",
                        lambda q: asked.append(q) or True)
    assert sysclock.shortcut_name() not in mac_shortcuts.names()
    for _ in range(2):
        said = tools.shortcuts_tool("run", "room temperature")
        assert "21 degrees" in said
    assert len(asked) == 1 and "Room Temperature" in asked[0]
    # words handed to it are shown, every time
    tools.shortcuts_tool("run", "Room Temperature", input="kitchen")
    assert "kitchen" in asked[1] and "--input-path" in cuts[-1]


def test_a_no_runs_nothing_and_is_not_kept(cuts, monkeypatch):
    monkeypatch.setattr(tools, "_user_allows", lambda q: False)
    assert "said no" in tools.shortcuts_tool("run", "Good Night")
    assert not cuts and not mac_shortcuts.allowed()


def test_a_name_that_fits_two_is_not_guessed(cuts):
    assert "Say which" in tools.shortcuts_tool("run", "good")
    assert "no shortcut" in tools.shortcuts_tool("run", "Coffee")
    assert not cuts


def test_shortcuts_are_offered_only_where_they_can_run(cuts, monkeypatch):
    assert mac_shortcuts.offered()
    monkeypatch.setenv(mac_shortcuts.SETTING, "off")
    assert not mac_shortcuts.offered()
    assert tools.shortcuts_tool("run", "Good Night").startswith("Error")
    assert not cuts


# Settings -------------------------------------------------------------------


@pytest.fixture(name="mac")
def fixture_mac(monkeypatch, tmp_path):
    monkeypatch.setattr(apple_apps.computer, "system", lambda: "mac")
    monkeypatch.setattr(launcher, "place", lambda: tmp_path / "Flash.app")
    monkeypatch.setattr(launcher, "_macos", lambda: 27)
    monkeypatch.setattr(launcher, "_xcode", lambda: None)
    monkeypatch.setattr(reminders, "available", lambda: True)
    return tmp_path / "Flash.app"


def test_settings_say_and_switch_what_flash_shares(mac, monkeypatch):
    from flash import ai

    monkeypatch.setattr(ai, "set_config_var",
                        lambda name, value: monkeypatch.setenv(name, value))
    monkeypatch.setattr(mac_shortcuts, "usable", lambda: True)
    mac_shortcuts.allow("Good Night")
    said = apple_apps.change()
    assert said["mac"] and not said["siri"]["on"]
    assert "Xcode" in said["siri"]["why"] and not said["siri"]["can_build"]
    assert apple_apps.change("reminders", "on")["reminders"] is True
    assert apple_apps.change("reminders", "off")["reminders"] is False
    assert apple_apps.change("shortcuts", "on")["shortcuts"]["allowed"] == [
        "Good Night"]
    left = apple_apps.change("forget-shortcut", "Good Night")
    assert left["shortcuts"]["allowed"] == []
    with pytest.raises(apple_apps.AppleError):
        apple_apps.change("siri", "on")
    (mac / "Contents" / "Resources" / launcher.ACTIONS).mkdir(parents=True)
    assert apple_apps.change()["siri"] == {
        "on": True, "why": "", "can_build": False}


def test_on_another_computer_there_is_nothing_of_it(monkeypatch):
    monkeypatch.setattr(apple_apps.computer, "system", lambda: "linux")
    assert apple_apps.change() == {"mac": False}
    with pytest.raises(apple_apps.AppleError):
        apple_apps.change("reminders", "on")


# Flash.app, with Siri's part ----------------------------------------------


def _mac_app(monkeypatch, tmp_path, xcode_works):
    """Flash.app made on a Mac with Xcode: what ran, and the app."""

    monkeypatch.setattr(launcher, "_host", lambda: "mac")
    monkeypatch.setattr(launcher.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(launcher, "FLASH_DIR", tmp_path / ".flash")
    monkeypatch.setattr(launcher, "_swiftc", lambda: "/usr/bin/swiftc")
    monkeypatch.setattr(launcher, "_xcode", lambda: Path("/X/Developer"))
    monkeypatch.setattr(launcher, "_macos", lambda: 27)
    ran = []

    def run(argv, **_kw):
        ran.append(argv)
        code = 0
        if argv[0] == "/usr/bin/swiftc":
            Path(argv[argv.index("-o") + 1]).write_bytes(b"plain")
        elif argv[0].endswith("xcodebuild"):
            root = next(a for a in argv if a.startswith("SYMROOT="))[8:]
            app = Path(root) / "Release" / "Flash.app" / "Contents"
            source = Path(argv[argv.index("-project") + 1]).parent / "Flash"
            assert sorted(f.name for f in source.iterdir()) == [
                "main.swift", "siri_actions.swift", "siri_mac.swift"]
            (app / "MacOS").mkdir(parents=True)
            (app / "MacOS" / "Flash").write_bytes(b"with siri")
            if xcode_works:
                (app / "Resources" / launcher.ACTIONS).mkdir(parents=True)
            else:
                code = 65
        return launcher.subprocess.CompletedProcess(
            argv, code, "x.swift:1: error: no", "")

    monkeypatch.setattr(launcher.subprocess, "run", run)
    launcher.install()
    return ran, tmp_path / "Applications" / "Flash.app" / "Contents"


def test_with_xcode_flash_app_tells_siri_what_it_can_do(
        monkeypatch, tmp_path):
    ran, app = _mac_app(monkeypatch, tmp_path, True)
    assert (app / "MacOS" / "Flash").read_bytes() == b"with siri"
    assert (app / "Resources" / launcher.ACTIONS).is_dir()
    info = plistlib.loads((app / "Info.plist").read_bytes())
    assert info["LSMinimumSystemVersion"] == "14.0"
    assert info["CFBundleSupportedPlatforms"] == ["MacOSX"]
    xcode = next(a for a in ran if a[0].endswith("xcodebuild"))
    assert xcode[xcode.index("-sdk") + 1] == "macosx"
    assert not any(a[0] == "/usr/bin/swiftc" for a in ran)
    assert launcher.siri_status()["on"]
    assert launcher.refresh() is False


def test_when_xcode_will_not_the_window_is_built_as_before(
        monkeypatch, tmp_path):
    _ran, app = _mac_app(monkeypatch, tmp_path, False)
    assert (app / "MacOS" / "Flash").read_bytes() == b"plain"
    said = launcher.siri_status()
    assert not said["on"] and said["can_build"]
    assert "error: no" in (tmp_path / ".flash" / "siri-build.log").read_text(
        encoding="utf-8")
    # and isn't tried again at every start
    assert launcher.refresh() is False


def test_the_xcode_project_names_only_things_it_has():
    import re

    text = launcher._xcode_project()
    ids = set(re.findall(r"F1A5[0-9A-F]{20}", text))
    made = set(re.findall(r"(F1A5[0-9A-F]{20}) = \{isa", text))
    assert ids == made and len(made) == 12
    assert text.count("{") == text.count("}") and "@" not in text
    assert "SUPPORTED_PLATFORMS = macosx;" in text
    assert "SUPPORTS_MACCATALYST = NO;" in text


# What Siri and Spotlight are told of the chats ------------------------------


def test_the_chats_an_app_may_show_leave_out_what_is_private():
    session = web.Session()

    def chat(title, **more):
        made = web.Chat(id=title.lower(), title=title)
        made.log = [{"type": "user", "text": "hi"},
                    {"type": "assistant", "text": f"About {title}."}]
        for key, value in more.items():
            setattr(made, key, value)
        session.chats[made.id] = made
        return made

    session.chats.clear()
    chat("Old", updated=1.0)
    asked = chat("Budget", updated=9.0)
    chat("Private", incognito=True)
    chat("Away", archived=True)
    chat("Doctor", health=True)
    session.asks["a"] = type("A", (), {"chat": asked.id})()
    rows = web.command(session, {"name": "chats-brief"})["chats"]
    assert [(r["title"], r["asks"]) for r in rows] == [
        ("Budget", True), ("Old", False)]
    assert rows[0]["reply"] == "About Budget."


def test_settings_reach_it_by_a_name_of_its_own(monkeypatch):
    monkeypatch.setattr(apple_apps, "change",
                        lambda what, value: {"asked": (what, value)})
    said = web.command(web.Session(), {
        "name": "siri-and-apple", "arg": "reminders", "value": "off"})
    assert said == {"asked": ("reminders", "off")}
