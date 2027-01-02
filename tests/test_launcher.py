# pylint: disable=C0114,C0115,C0116

import plistlib
import sys
from pathlib import Path

import pytest

from flash import cli, launcher


def test_the_shortcut_opens_flash_in_the_browser_from_this_flash():
    argv = launcher.command()

    assert argv[-2:] == ["--uri", "flash://open"]
    assert Path(argv[0]).name.startswith(Path(sys.executable).name[:6])


def test_a_mac_gets_an_app_that_opens_flash_and_flash_links(
    monkeypatch, tmp_path
):
    monkeypatch.setattr(launcher, "_host", lambda: "mac")
    # no Swift: the applet, in the browser
    monkeypatch.setattr(launcher, "_swiftc", lambda: None)
    monkeypatch.setattr(launcher.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(launcher, "FLASH_DIR", tmp_path / ".flash")
    ran = []

    def run(argv, **_kw):
        # osacompile, standing in: an applet bundle, as a Mac makes one
        ran.append(argv)
        if argv[0] == "osacompile":
            app = Path(argv[2]) / "Contents"
            (app / "Resources").mkdir(parents=True)
            (app / "MacOS").mkdir()
            (app / "Info.plist").write_bytes(plistlib.dumps(
                {"CFBundleExecutable": "applet", "CFBundleName": "launcher"}))
            ran.append(Path(argv[3]).read_text(encoding="utf-8"))
        return launcher.subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(launcher.subprocess, "run", run)
    said = launcher.install()

    app = tmp_path / "Applications" / "Flash.app" / "Contents"
    info = plistlib.loads((app / "Info.plist").read_bytes())
    script = ran[1]
    assert "~/Applications" in said and "flash:// links" in said
    assert info["CFBundleName"] == "Flash" and info["LSUIElement"]
    assert info["CFBundleSupportedPlatforms"] == ["MacOSX"]
    assert info["CFBundleURLTypes"][0]["CFBundleURLSchemes"] == ["flash"]
    # opened: the web UI; a link: the web UI with its prompt, both in the
    # background
    assert "on run" in script and "launch(\"'" in script
    assert "'--uri' 'flash://open'\")" in script
    # it says why when Flash cannot start, rather than doing nothing
    assert "launcher.log" in script and "display alert" in script
    assert "test -x" in script
    assert "/opt/homebrew/bin" in script
    assert "on open location theURL" in script and "'--web' '--uri'" in script
    assert "quoted form of theURL" in script
    assert (app / "Resources" / "applet.icns").read_bytes()[:4] == b"icns"
    assert any(
        argv[:3] == ["codesign", "--force", "--sign"]
        for argv in ran
        if isinstance(argv, list)
    )
    assert launcher.remove() == "Removed the Flash shortcut."
    assert not (tmp_path / "Applications" / "Flash.app").exists()


def test_linux_gets_an_applications_menu_entry(monkeypatch, tmp_path):
    monkeypatch.setattr(launcher, "_host", lambda: "linux")
    monkeypatch.setattr(launcher, "FLASH_DIR", tmp_path / ".flash")
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))

    launcher.install()

    entry = (tmp_path / "applications" / "flash.desktop").read_text(
        encoding="utf-8")
    assert "Name=Flash" in entry and "flash://open" in entry
    assert "Terminal=false" in entry and "flash-256.png" in entry
    assert launcher.remove().startswith("Removed")
    assert launcher.remove().startswith("There was no")


def test_windows_makes_a_start_menu_shortcut(monkeypatch, tmp_path):
    monkeypatch.setattr(launcher, "_host", lambda: "windows")
    monkeypatch.setattr(launcher, "_known_programs", lambda: None)
    monkeypatch.setattr(launcher, "FLASH_DIR", tmp_path / ".flash")
    monkeypatch.setenv("APPDATA", str(tmp_path))
    ran = {}

    def run(argv, env, **_kw):
        ran.update(env)
        Path(env["FLASH_LNK"]).write_bytes(b"lnk")
        return type("Done", (), {"returncode": 0, "stderr": ""})()

    monkeypatch.setattr(launcher.subprocess, "run", run)
    launcher.install()

    assert ran["FLASH_LNK"].endswith(
        str(Path("Start Menu") / "Programs" / "Flash.lnk"))
    assert "flash://open" in ran["FLASH_ARGS"]
    assert ran["FLASH_ICON"].endswith("flash.ico")
    # Flash's own script, not python -m flash: the home folder it starts in
    # can hold a folder named flash
    assert "open-flash.pyw" in ran["FLASH_ARGS"]
    assert "-m flash" not in ran["FLASH_ARGS"]
    assert (tmp_path / ".flash" / "open-flash.pyw").is_file()
    assert (tmp_path / ".flash" / "shortcut.stamp").is_file()
    assert launcher.remove().startswith("Removed")
    assert not (tmp_path / ".flash" / "open-flash.pyw").exists()


def test_windows_asks_where_its_start_menu_is(monkeypatch, tmp_path):
    monkeypatch.setattr(launcher, "_host", lambda: "windows")
    monkeypatch.setattr(launcher, "_known_programs",
                        lambda: tmp_path / "Moved" / "Programs")
    assert launcher.place() == tmp_path / "Moved" / "Programs" / "Flash.lnk"


def test_the_flag_adds_and_removes():
    assert cli.parse_args(["--shortcut"]).shortcut == "add"
    assert cli.parse_args(["--shortcut", "remove"]).shortcut == "remove"
    with pytest.raises(SystemExit):
        cli.parse_args(["--shortcut", "sideways"])


def test_with_no_console_flash_writes_to_a_log(monkeypatch, tmp_path):
    from flash import __main__ as entry

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)

    entry._no_console()  # pylint: disable=protected-access
    print("hello from the background", flush=True)
    sys.stdout.close()

    log = tmp_path / ".flash" / "background.log"
    assert "hello from the background" in log.read_text(encoding="utf-8")


def test_the_mac_app_is_made_again_when_out_of_date(monkeypatch, tmp_path):
    monkeypatch.setattr(launcher, "_host", lambda: "mac")
    monkeypatch.setattr(launcher, "_swiftc", lambda: None)
    monkeypatch.setattr(launcher.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(launcher, "FLASH_DIR", tmp_path / ".flash")
    made = []
    monkeypatch.setattr(launcher, "_mac",
                        lambda target, argv: made.append(argv))
    # no app yet: nothing to refresh
    assert launcher.refresh() is False and not made
    (tmp_path / "Applications" / "Flash.app").mkdir(parents=True)
    # an app made by an older Flash
    assert launcher.refresh() is True and made
    (tmp_path / ".flash").mkdir(exist_ok=True)
    (tmp_path / ".flash" / "launcher.applescript").write_text(
        launcher._applescript(launcher.base_command()), encoding="utf-8")
    assert launcher.refresh() is False  # already current


def test_a_mac_with_swift_gets_flash_in_a_window_of_its_own(
    monkeypatch, tmp_path
):
    """Where Apple's Swift compiler is there, Flash.app is window.swift built:
    the web UI in a native window."""

    import json

    monkeypatch.setattr(launcher, "_host", lambda: "mac")
    monkeypatch.setattr(launcher.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(launcher, "FLASH_DIR", tmp_path / ".flash")
    monkeypatch.setattr(launcher, "_swiftc", lambda: "/usr/bin/swiftc")
    ran = []

    def run(argv, **_kw):
        ran.append(argv)
        if argv[0] == "/usr/bin/swiftc":
            Path(argv[argv.index("-o") + 1]).write_bytes(
                b"\xcf\xfa\xed\xfe binary"
            )
        return launcher.subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(launcher.subprocess, "run", run)
    said = launcher.install()
    app = tmp_path / "Applications" / "Flash.app" / "Contents"
    info = plistlib.loads((app / "Info.plist").read_bytes())
    launch = json.loads(
        (app / "Resources" / "launch.json").read_text(encoding="utf-8")
    )
    assert "in a window of its own" in said and "flash:// links" in said
    assert (app / "MacOS" / "Flash").read_bytes().startswith(b"\xcf\xfa")
    # a Dock icon, as an app has
    assert info["CFBundleExecutable"] == "Flash" and "LSUIElement" not in info
    assert info["CFBundleSupportedPlatforms"] == ["MacOSX"]
    assert (info["CFBundleURLTypes"][0]["CFBundleURLSchemes"] == ["flash"]
            and info["NSMicrophoneUsageDescription"])
    assert launch["command"][-2:] == ["--uri", "flash://open"] and launch[
        "running"
    ].endswith("running.json")
    swift = next(a for a in ran if a[0] == "/usr/bin/swiftc")
    assert str(launcher.WINDOW_SOURCE) in swift and "WebKit" in swift
    assert "CoreMotion" in swift
    assert "headphones" in info["NSMotionUsageDescription"]
    # up to date now; a different Flash makes it again
    made = []
    monkeypatch.setattr(launcher, "_mac", lambda target,
                        argv: made.append(argv))
    assert launcher.refresh() is False and not made
    monkeypatch.setattr(launcher, "base_command",
                        lambda: ["/new/python", "-m", "flash"])
    assert launcher.refresh() is True and made


def test_the_mac_window_takes_back_flash_links_as_it_opens():
    """A phone app built on the same Mac can say it opens flash:// too, and
    macOS would then refuse to open it: Flash.app asks to be the one."""

    swift = launcher.WINDOW_SOURCE.read_text(encoding="utf-8")
    opened = swift.split("func applicationDidFinishLaunching")[1]
    assert opened.index("claimLinks()") < opened.index("        start()")
    claim = swift.split("func claimLinks()")[1].split("\n    }\n")[0]
    assert "urlForApplication(toOpen: link)" in claim
    assert ('setDefaultApplication(at: mine, toOpenURLsWithScheme: "flash")'
            in claim)


def test_mac_links_recheck_on_foreground_without_repeated_consent():
    swift = launcher.WINDOW_SOURCE.read_text(encoding="utf-8")
    active = swift.split("func applicationDidBecomeActive")[1].split(
        "    }")[0]
    assert "claimLinks()" in active and "window != nil" in active
    claim = swift.split("func claimLinks()")[1].split("\n    }\n")[0]
    assert "linkClaimAttemptedHandler != handler" in claim
    assert "!linkClaimInFlight" in claim
    assert "linkClaimAttemptedHandler = nil" in claim
    assert "linkClaimInFlight = false" in claim
    # No repeated unattended default-app prompt from the periodic health check.
    assert "claimLinks()" not in swift.split("func look()")[1].split(
        "\n    }\n")[0]


def test_without_swift_or_when_it_fails_the_mac_still_gets_the_applet(
    monkeypatch, tmp_path
):
    monkeypatch.setattr(launcher, "_host", lambda: "mac")
    monkeypatch.setattr(launcher.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(launcher, "FLASH_DIR", tmp_path / ".flash")
    monkeypatch.setattr(launcher, "_swiftc", lambda: "/usr/bin/swiftc")

    def run(argv, **_kw):
        if argv[0] == "/usr/bin/swiftc":
            return launcher.subprocess.CompletedProcess(
                argv, 1, "", "error: no SDK"
            )
        if argv[0] == "osacompile":
            app = Path(argv[2]) / "Contents"
            (app / "Resources").mkdir(parents=True)
            (app / "Info.plist").write_bytes(
                plistlib.dumps({"CFBundleExecutable": "applet"})
            )
        return launcher.subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(launcher.subprocess, "run", run)
    assert "in your browser" in launcher.install()
    info = plistlib.loads(
        (
            tmp_path / "Applications" / "Flash.app" / "Contents" / "Info.plist"
        ).read_bytes()
    )
    assert (info["LSUIElement"]
            and not (tmp_path / ".flash" / "window.stamp").exists())


def test_what_the_shortcuts_run_starts_flash_when_none_is_running(
        monkeypatch):
    """flash://open, which the Mac app, the applet and the Start menu
    shortcut run, goes to the web UI (open_ui starts one when none is
    running); it once went to flash --url, which only said that none was."""

    from flash import ai, web

    opened, printed = [], []
    monkeypatch.setattr(sys, "argv", ["flash", *launcher.OPEN])
    monkeypatch.setattr(web, "open_ui", lambda **kw: opened.append(kw))
    monkeypatch.setattr(web, "print_links",
                        lambda: printed.append(True) or False)
    monkeypatch.setattr(launcher, "refresh", lambda: False)

    ai.main()

    assert opened and not printed  # nosec B101

    monkeypatch.setattr(sys, "argv", ["flash", "--url"])
    with pytest.raises(SystemExit):
        ai.main()
    assert printed  # nosec B101


def test_desktop_entries_quote_as_the_spec_says():
    arg = launcher._desktop_arg  # pylint: disable=protected-access
    assert arg("/usr/bin/python3") == "/usr/bin/python3"
    assert arg("/home/a b/x.pyw") == '"/home/a b/x.pyw"'
    assert arg("100%") == "100%%"
    assert arg('/a "b"') == '"/a \\\\"b\\\\""'
    assert arg("/a$b") == '"/a\\\\$b"'


def test_the_shortcut_is_made_again_when_out_of_date(monkeypatch, tmp_path):
    monkeypatch.setattr(launcher, "_host", lambda: "linux")
    monkeypatch.setattr(launcher, "FLASH_DIR", tmp_path / ".flash")
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    # none made: nothing to do
    assert launcher.refresh() is False
    launcher.install()
    assert launcher.refresh() is False  # current
    # one made by an older Flash, which ran python -m flash
    (tmp_path / ".flash" / "shortcut.stamp").unlink()
    assert launcher.refresh() is True
    assert "open-flash.pyw" in (
        tmp_path / "applications" / "flash.desktop").read_text("utf-8")
    assert launcher.refresh() is False


def _entry(monkeypatch, tmp_path, checkout="None"):
    monkeypatch.setattr(launcher, "FLASH_DIR", tmp_path / ".flash")
    text = launcher.ENTRY.format(
        checkout=checkout,
        log=repr(str(tmp_path / ".flash" / "background.log")))
    script = tmp_path / ".flash" / "open-flash.pyw"
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text(text, encoding="utf-8")
    return script


def test_the_script_finds_flash_from_a_folder_with_one_named_flash(
        monkeypatch, tmp_path):
    import subprocess

    repo = Path(launcher.__file__).resolve().parent.parent
    script = _entry(monkeypatch, tmp_path, repr(str(repo)))
    home = tmp_path / "home"
    home.mkdir()
    # what python -m flash, started here, took for Flash
    (home / "flash.py").write_text("raise SystemExit(7)\n", encoding="utf-8")
    done = subprocess.run(
        [sys.executable, str(script), "--version"], cwd=home,
        capture_output=True, text=True, timeout=120, check=False,
        env={**__import__("os").environ, "HOME": str(home),
             "USERPROFILE": str(home)})
    assert done.returncode == 0, done.stderr
    said = (tmp_path / ".flash" / "background.log").read_text("utf-8")
    assert "Flash" in said
    taken = subprocess.run([sys.executable, "-m", "flash"], cwd=home,
                           capture_output=True, timeout=60, check=False)
    assert taken.returncode == 7  # as the old shortcut did


def test_the_script_says_why_when_flash_cant_start(monkeypatch, tmp_path):
    import types

    script = _entry(monkeypatch, tmp_path)
    space = {"__name__": "entry", "__file__": str(script)}
    exec(compile(script.read_text("utf-8"), str(script), "exec"),  # nosec B102
         space)
    said = []
    space["_say"] = lambda title, words: said.append((title, words))
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setattr(sys, "argv", ["open-flash.pyw", "--uri", "x"])
    monkeypatch.setattr(sys, "stdout", sys.stdout)
    monkeypatch.setattr(sys, "stderr", sys.stderr)

    def stops():
        print("could not listen on port 7433")
        raise SystemExit(1)

    monkeypatch.setitem(sys.modules, "flash.__main__",
                        types.SimpleNamespace(main=stops))
    assert space["main"]() == 1
    sys.stdout.flush()
    assert said and said[0][0] == "Flash stopped as it started"
    assert "port 7433" in said[0][1] and "background.log" in said[0][1]
    # a Flash that ran and stopped as asked says nothing
    said.clear()
    monkeypatch.setitem(sys.modules, "flash.__main__",
                        types.SimpleNamespace(main=lambda: None))
    assert space["main"]() == 0 and not said


def test_the_shortcut_opens_flash_as_its_own_app_by_default(monkeypatch):
    from flash import web

    monkeypatch.delenv(web.WINDOW_SETTING, raising=False)
    assert web.opens_in_window()
    monkeypatch.setenv(web.WINDOW_SETTING, "0")
    assert not web.opens_in_window()


def test_a_second_press_opens_the_flash_the_first_is_starting(monkeypatch):
    from flash import macapp, web

    def taken(**_kw):
        raise OSError("could not listen on port 7433")

    answers = iter([None, None, "http://127.0.0.1:7433/?t=x"])
    opened = []
    monkeypatch.setattr(web, "running_url", lambda: next(answers, None))
    monkeypatch.setattr(web, "serve", taken)
    monkeypatch.setattr(web.time, "sleep", lambda _s: None)
    monkeypatch.setattr(web, "open_page", opened.append)
    monkeypatch.setattr(macapp, "window_shows_page", lambda: False)
    web.open_ui()
    assert opened == ["http://127.0.0.1:7433/?t=x"]

    monkeypatch.setattr(web, "running_url", lambda: None)
    monkeypatch.setattr(web, "_await_running", lambda _s: None)
    with pytest.raises(OSError):
        web.open_ui()
