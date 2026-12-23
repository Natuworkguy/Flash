"""The xcode tool as Flash calls it: making an app, using it, checking
it, and asking before anything big is downloaded. Apple's tools and the
simulator are stood in for."""

import json
import os
import sys
import time

import pytest

from flash import iosapp, ioscheck, simhands, theme, tools, xcode

SIM = {"name": "iPhone 18 Pro", "udid": "PRO", "state": "Booted",
       "runtime": "iOS 27.2", "kind": "simulator"}
SCREEN = {"state": "open", "screen": [402, 874], "seconds": 0.5, "things": [
    {"kind": "button", "label": "Add", "at": [340, 62, 44, 44]}]}


@pytest.fixture
def mac(monkeypatch, tmp_path):
    """A Mac with Xcode where nothing real is run; what was, and what the
    page was told."""

    calls, told = [], []

    def run(argv, seconds):
        calls.append(" ".join(argv))
        return ("Xcode 27.2 Build version 27B52" if "-version" in argv
                else ""), "", 0

    monkeypatch.setattr(tools.computer, "system", lambda: "mac")
    monkeypatch.setattr(xcode, "available", lambda: True)
    monkeypatch.setattr(xcode.Xcode, "target",
                        lambda self, name="": dict(SIM))
    monkeypatch.setattr(xcode.Xcode, "sims", lambda self: [dict(SIM)])
    monkeypatch.setattr(xcode.time, "sleep", lambda s: None)
    monkeypatch.setattr(tools, "_xcode_run", run)
    monkeypatch.setattr(tools, "model_sees_images", lambda *a: False)
    monkeypatch.setattr(tools, "auto_mode", lambda: True)
    monkeypatch.setattr(iosapp, "xcode_prefs", dict)
    monkeypatch.setattr(iosapp, "free_gb", lambda where=None: 100.0)
    monkeypatch.setattr(tools, "SCRATCH_DIR", str(tmp_path))
    tools._XCODE_LAST.clear()
    tools._xcode_view.update(run="", app="")
    with theme.capture_tool_output(
            lambda kind, text, style: told.append((kind, text))):
        yield calls, told
    tools._XCODE_LAST.clear()


def frames(told):
    return [json.loads(text) for kind, text in told if kind == "browser"]


def test_a_new_app_is_made_and_its_limits_said(mac, tmp_path):
    said = tools.xcode_tool("new", name="Water log", folder=str(tmp_path),
                            prefix="com.me")
    assert "Bundle id: com.me.waterlog" in said
    assert "Nothing has been built or run yet" in said
    assert "sign in with an Apple Account" in said
    assert (tmp_path / "WaterLog" / "WaterLog.xcodeproj").is_dir()
    # It is what build means now, with nothing else said.
    assert tools._XCODE_LAST["scheme"] == "WaterLog"


def test_in_ask_first_a_new_app_waits_for_a_yes(mac, tmp_path, monkeypatch):
    monkeypatch.setattr(tools, "auto_mode", lambda: False)
    asked = []
    monkeypatch.setattr(tools, "_user_allows",
                        lambda q, **k: asked.append(q) or False)
    said = tools.xcode_tool("new", name="Water log", folder=str(tmp_path))
    assert "said no" in said and "Water log" in asked[0]
    assert not (tmp_path / "WaterLog").exists()


def test_a_simulator_is_never_downloaded_without_a_yes(mac, monkeypatch):
    calls, _ = mac
    answers = iter([False, True])
    monkeypatch.setattr(tools, "_user_allows",
                        lambda q, **k: next(answers))
    monkeypatch.setattr(tools, "ultra_auto", lambda: True)
    assert "said no" in tools.xcode_tool("install_simulator")
    assert not any("downloadPlatform" in c for c in calls)
    tools.xcode_tool("install_simulator")
    assert "xcodebuild -downloadPlatform iOS" in calls


def test_too_little_room_is_said_before_asking(mac, monkeypatch):
    monkeypatch.setattr(iosapp, "free_gb", lambda where=None: 9.0)
    monkeypatch.setattr(tools, "_user_allows",
                        lambda *a, **k: pytest.fail("asked"))
    said = tools.xcode_tool("install_simulator")
    assert said.startswith("Error: only 9 GB")


def test_a_command_that_downloads_one_asks_in_every_mode(monkeypatch):
    asked = []
    monkeypatch.setattr(tools, "remote_answer",
                        lambda q: asked.append(q) or "n")
    monkeypatch.setattr(tools, "auto_mode", lambda: True)
    monkeypatch.setattr(tools, "ultra_auto", lambda: True)
    with theme.capture_tool_output(lambda *a: None):
        said = tools.shell_tool("xcodebuild -downloadPlatform iOS")
    assert asked and "blocked" in said


class Hands:
    def __init__(self, answer=None):
        self.asked, self.answer = [], answer or (lambda do, what: {})

    def ask(self, do, limit=0, /, **what):
        self.asked.append(do)
        with open(what["shot"], "wb") as f:
            f.write(b"png")
        return {**SCREEN, **self.answer(do, what)}


def test_using_an_app_shows_each_step_on_one_card(mac, monkeypatch):
    _, told = mac
    hands = Hands()
    monkeypatch.setattr(simhands, "hands", lambda *a, **k: hands)
    said = tools.xcode_tool("use", bundle_id="com.me.app",
                            steps=[{"tap": "Add"}, {"swipe": "up"}])
    assert hands.asked == ["open", "tap", "swipe"]
    assert "Done: Tap Add; Swipe up." in said and '#1 button "Add"' in said
    shown = frames(told)
    assert [f["note"] for f in shown] == ["Tap Add", "Swipe up"]
    assert {f["device"] for f in shown} == {"iPhone 18 Pro"}
    assert len({f["run"] for f in shown}) == 1
    # A second look at the same app goes on with the same card.
    tools.xcode_tool("use", bundle_id="com.me.app")
    assert len({f["run"] for f in frames(told)}) == 1
    assert ("step", "Tap Add") in told


def test_a_step_that_cant_be_done_stops_there(mac, monkeypatch):
    hands = Hands(lambda do, what: {
        "error": 'Nothing on screen goes by "Buy".'} if do == "tap" else {})
    monkeypatch.setattr(simhands, "hands", lambda *a, **k: hands)
    said = tools.xcode_tool("use", bundle_id="com.me.app",
                            steps=[{"tap": "Buy"}, {"swipe": "up"}])
    assert said.startswith("Error: Tap Buy: Nothing on screen")
    assert "swipe" not in hands.asked


def test_a_step_nobody_knows_is_said_before_anything_is_done(mac,
                                                             monkeypatch):
    monkeypatch.setattr(simhands, "hands",
                        lambda *a, **k: pytest.fail("started"))
    said = tools.xcode_tool("use", bundle_id="com.me.app",
                            steps=[{"poke": "Add"}])
    assert said.startswith("Error") and "No such step" in said


def test_check_says_what_failed_first(mac, monkeypatch):
    tools._XCODE_LAST.update(app="/b/App.app", bundle="com.me.app",
                             process="App")
    monkeypatch.setattr(ioscheck.Checker, "run", lambda self, *a, **k: [
        {"way": "dark mode", "on": "iPhone 18 Pro", "notes": [],
         "bad": ["Open the app: the app closed by itself."]}])
    said = tools.xcode_tool("check", ways=["dark mode"])
    assert said.startswith("Error: 1 of 1 ways of using it failed.")
    assert "No steps were given" in said
    said = tools.xcode_tool("check", ways=["upside down"])
    assert "no way called 'upside down'" in said


def test_a_mac_without_xcode_is_told_what_is_missing(monkeypatch):
    monkeypatch.setattr(tools.computer, "system", lambda: "mac")
    monkeypatch.setattr(tools, "_has_xcode", lambda: False)
    offered = [t for t in tools.available_tools()
               if t["function"]["name"] == "xcode"]
    assert offered == tools.XCODE_SETUP_TOOLS
    monkeypatch.setattr(iosapp, "xcode_apps", list)
    with theme.capture_tool_output(lambda *a: None):
        said = tools.xcode_tool("setup")
    assert said.startswith("Missing: Xcode.") and "App Store" in said


def test_xcode_put_in_later_is_found(monkeypatch):
    here = []
    monkeypatch.setattr(xcode, "available", lambda: bool(here))
    monkeypatch.setattr(tools, "_XCODE_SEEN", {})
    monkeypatch.setattr(tools, "_XCODE_NEXT", {})
    assert not tools._has_xcode()
    here.append(1)
    assert not tools._has_xcode()  # asked again after a minute
    tools._XCODE_NEXT["at"] = 0.0
    assert tools._has_xcode()


@pytest.mark.skipif(os.name == "nt", reason="a shell script")
def test_a_long_build_says_what_it_is_doing_and_stop_ends_it(tmp_path,
                                                             monkeypatch):
    import threading

    script = tmp_path / "xcodebuild"
    script.write_text(
        f"#!{sys.executable}\nimport time\n"
        "print('SwiftCompile normal arm64 /a/b/Page.swift (in target)', "
        "flush=True)\n"
        "print('note: nothing', flush=True)\n"
        "print('CodeSign /b/App.app (in target)', flush=True)\n"
        "time.sleep(60)\n")
    script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    told = []

    def stop_soon():
        for _ in range(200):
            if len(told) > 1:
                break
            time.sleep(0.05)
        tools.stop_commands("chat-x")

    threading.Thread(target=stop_soon, daemon=True).start()
    began = time.monotonic()
    with theme.capture_tool_output(
            lambda kind, text, style: told.append((kind, text))):
        with tools.running_as("chat-x"):
            out, _err, code = tools._xcode_run(["xcodebuild", "build"], 50)
    assert told == [("step", "Compiling Page.swift"), ("step", "Signing")]
    assert "Page.swift" in out and code != 0
    assert time.monotonic() - began < 30


@pytest.mark.parametrize("line, said", [
    ("SwiftCompile normal arm64 /a/Page.swift (in target 'A')",
     "Compiling Page.swift"),
    ("CompileAssetCatalogVariant thinned /b (in target 'A')",
     "Making the pictures and icon"),
    ("Ld /b/Build/Products/A.app/A normal (in target 'A')",
     "Putting A together"),
    ("Test Case '-[AUITests.AUITests testItOpens]' started.",
     "Testing testItOpens"),
    ("◇ Test theAppKnowsItsOwnName() started.",
     "Testing theAppKnowsItsOwnName()"),
    ("Test Suite 'All tests' started at 2026-12-23 10:00:00.000.", ""),
    ("    cd /a", ""),
])
def test_a_builds_lines_in_a_few_words(line, said):
    assert xcode.phase(line) == said


def test_a_test_runs_own_record_is_read():
    said = xcode.result_summary(json.dumps({
        "totalTestCount": 5, "passedTests": 3, "failedTests": 1,
        "skippedTests": 1, "result": "Failed", "testFailures": [
            {"testName": "testItOpens()", "targetName": "AUITests",
             "failureText": "XCTAssertTrue\nfailed"}]}))
    assert said["tests"] == "5 run, 1 failed, 1 skipped"
    assert said["failures"] == [
        "AUITests testItOpens(): XCTAssertTrue failed"]
    assert xcode.result_summary("not json") == {}
    assert xcode.result_summary("{}") == {}


def test_a_phone_build_is_signed_by_the_team_xcode_has(tmp_path,
                                                       monkeypatch):
    monkeypatch.setattr(iosapp, "team", lambda prefs=None: {
        "id": "ABCDE12345", "name": "Sam", "free": True})
    phone = {"kind": "device", "id": "DEV", "name": "My Phone"}
    x = xcode.Xcode(lambda argv, seconds: ("", "", 0))
    args, notes = x.signing(str(tmp_path), phone)
    assert "DEVELOPMENT_TEAM=ABCDE12345" in args and "7 days" in notes
    (tmp_path / "App.xcconfig").write_text("DEVELOPMENT_TEAM = ZZZZZ99999\n")
    args, _ = x.signing(str(tmp_path), phone)
    assert args == ["-allowProvisioningUpdates"]
    assert x.signing(str(tmp_path), SIM) == ([], "")


def test_tests_wait_for_the_simulator_and_a_slow_open_is_tried_again(
        monkeypatch, tmp_path):
    monkeypatch.setattr(xcode, "DERIVED", tmp_path)
    monkeypatch.setattr(xcode.Xcode, "_project_args", lambda self, p: [])
    calls = []

    def run(argv, seconds):
        calls.append(argv)
        if argv[:1] != ["xcodebuild"] or argv[-1] != "test":
            return "", "", 0
        tries = sum(1 for a in calls if a[-1] == "test")
        if tries == 1:
            return "Timed out while launching application via Xcode.", "", 65
        return "Executed 2 tests, with 0 failures", "", 0

    result = xcode.Xcode(run).build(
        "", "WaterLog", {**SIM, "state": "Shutdown"}, test=True)
    order = [" ".join(a) for a in calls]
    first = next(i for i, a in enumerate(order) if a.endswith(" test"))
    assert any("bootstatus" in a for a in order[:first])
    assert sum(a.endswith(" test") for a in order) == 2
    assert result["ok"] and result["tests"] == "2 run, 0 failed"
