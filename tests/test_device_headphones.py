"""Headphones on paired devices: reports, asks and answers, the profiles a
device follows, the headphones tool, and what plays elsewhere on a Mac."""

import json
import threading
import time

import pytest

from flash import device_headphones as dh
from flash import headphone_profiles as hp
from flash import headphones_tool


@pytest.fixture(autouse=True)
def clean():
    dh._reports.clear()
    dh._asks.clear()
    dh._answers.clear()
    dh._waits.clear()
    dh.publish = None
    yield
    dh.publish = None


MODE = {"id": "mode", "label": "Listening mode", "kind": "choice",
        "value": 0, "choices": [{"value": 0, "label": "Quiet"},
                                {"value": 1, "label": "Aware"}]}


def phone_report(**more):
    return {"kind": "phone", "headphones": [
        {"id": "h1", "name": "Work headphones", "kind": "bluetooth",
         "battery": 80, "controls": [MODE, {"id": "bass", "label": "Bass",
                                            "kind": "level", "min": -10,
                                            "max": 10, "value": 2}]}],
        **more}


def test_report_is_kept_to_its_shape():
    said = dh.report("d1", "Nathan's iPhone", {"headphones": [
        {"id": "x", "name": "A" * 200, "battery": 140, "controls": [
            {"id": "mode", "kind": "nope"}, MODE,
            {"id": "lvl", "kind": "level", "min": 5, "max": 1}],
         "junk": "x"}]})
    one = said["headphones"][0]
    assert len(one["name"]) == 60
    assert "battery" not in one
    assert [c["id"] for c in one["controls"]] == ["mode"]
    assert "junk" not in one


def test_only_a_device_reports():
    with pytest.raises(ValueError):
        dh.report("", "x", {})


def test_old_reports_go():
    dh.report("d1", "Phone", phone_report(), now=time.time() - dh.GONE - 5)
    dh.report("d2", "Watch", {"headphones": []})
    assert [r["device"] for r in dh.reports()] == ["d2"]


def test_ask_is_published_and_answered():
    heard = []

    def answer_soon(event):
        heard.append(event)
        threading.Timer(0.05, lambda: dh.answered(
            "d1", "Phone", {"id": event["id"], "ok": True, "said": "Aware",
                            **phone_report()})).start()

    dh.publish = answer_soon
    got = dh.ask("d1", "h1", "mode", 1, wait=2)
    assert heard[0]["type"] == "headphones-ask"
    assert heard[0]["to"] == "d1"
    assert heard[0]["control"] == "mode" and heard[0]["value"] == 1
    assert got["ok"] is True and got["said"] == "Aware"
    assert got["headphones"][0]["id"] == "h1"
    assert dh.reports()[0]["device"] == "d1"  # the answer's report kept


def test_a_device_with_no_stream_fetches_its_asks():
    def fetch_and_answer():
        time.sleep(0.05)
        waiting = dh.asks_for("d9")
        assert len(waiting) == 1
        assert dh.asks_for("d9") == []  # handed over once
        dh.answered("d9", "Watch", {"id": waiting[0]["id"], "ok": False,
                                    "said": "Bluetooth is off."})

    threading.Thread(target=fetch_and_answer).start()
    got = dh.ask("d9", "h1", "mode", 0, wait=2)
    assert got == {"ok": False, "said": "Bluetooth is off."}


def test_no_answer_says_why():
    got = dh.ask("d1", "h1", "mode", 0, wait=0.05)
    assert got["ok"] is False and "open" in got["said"]


def test_pick_value():
    assert dh.pick_value(MODE, "aware") == 1
    assert dh.pick_value(MODE, "0") == 0
    with pytest.raises(ValueError, match="Quiet, Aware"):
        dh.pick_value(MODE, "loud")
    toggle = {"id": "t", "label": "T", "kind": "toggle"}
    assert dh.pick_value(toggle, "on") is True
    assert dh.pick_value(toggle, False) is False
    level = {"id": "b", "label": "Bass", "kind": "level", "min": -10,
             "max": 10}
    assert dh.pick_value(level, "-3") == -3
    with pytest.raises(ValueError):
        dh.pick_value(level, 11)
    with pytest.raises(ValueError):
        dh.pick_value({**MODE, "read_only": True}, "Quiet")


def test_describe():
    text = dh.describe(
        "Phone", dh.clean_headphones(phone_report()["headphones"])
    )
    assert "Work headphones (bluetooth) [h1], battery 80%" in text
    assert "Listening mode [mode]: Quiet (choices: Quiet, Aware)" in text
    assert "Bass [bass]: 2 (-10 to 10)" in text
    assert "no headphones" in dh.describe("Watch", [])


# Profiles -----------------------------------------------------------------


def test_built_in_profiles_are_valid_and_name_nobody():
    found = hp.built_in()
    assert found
    for profile in found:
        assert hp.validate(profile) == profile
    for path in hp.FOLDER.glob("*.json"):
        text = path.read_text(encoding="utf-8").lower()
        assert "quietcomfort" not in text and "bose" not in text


def test_profile_errors():
    good = json.loads(next(hp.FOLDER.glob("*.json")).read_text())
    for broken, says in (
            ({**good, "id": "Bad Id"}, "id"),
            ({**good, "link": {**good["link"], "service": "zz"}}, "UUID"),
            ({**good, "controls": [{**good["controls"][0],
                                    "read": {"send": "1F0G", "ok": [3]}}]},
             "hex"),
            ({**good, "controls": [{**good["controls"][0],
                                    "read": {"send": "1F{v}", "ok": [3]}}]},
             "can't hold"),
            ({**good, "controls": [good["controls"][0]] * 2}, "twice")):
        with pytest.raises(hp.ProfileError, match=says):
            hp.validate(broken)


def test_version_changes_with_profiles():
    found = hp.built_in()
    assert hp.version(found) == hp.version(json.loads(json.dumps(found)))
    assert hp.version(found) != hp.version(found[:0])


def test_an_extension_adds_profiles(tmp_path):
    from flash import extensions

    good = json.loads(next(hp.FOLDER.glob("*.json")).read_text())
    folder = tmp_path / "ext"
    folder.mkdir()
    (folder / "flash-extension.json").write_text(json.dumps({
        "name": "more-headphones", "description": "d", "version": "1",
        "headphone_profiles": [{**good, "id": "another"}]}))
    ext = extensions.load(folder)
    assert [p["id"] for p in ext.headphone_profiles] == ["another"]
    assert any("headphone controls" in line for line in ext.contents())


# The tool -----------------------------------------------------------------


@pytest.fixture
def no_computer(monkeypatch):
    monkeypatch.setattr(headphones_tool.here, "report", lambda: {})


def test_tool_lists(no_computer):
    assert "No headphones anywhere" in headphones_tool.run("list")
    dh.report("d1", "Nathan's iPhone", phone_report())
    text = headphones_tool.run("list")
    assert "Nathan's iPhone: Work headphones" in text


def test_tool_sets_through_the_device(no_computer):
    dh.report("d1", "Nathan's iPhone", phone_report())

    def answer(event):
        changed = phone_report()
        changed["headphones"][0]["controls"][0] = {**MODE, "value": 1}
        threading.Timer(0.02, lambda: dh.answered(
            "d1", "Nathan's iPhone", {"id": event["id"], "ok": True,
                                      **changed})).start()

    dh.publish = answer
    said = headphones_tool.run("set", control="listening mode", value="Aware")
    assert "Listening mode [mode]: Aware" in said


def test_tool_refuses_what_isnt_listed(no_computer):
    dh.report("d1", "Phone", phone_report())
    with pytest.raises(headphones_tool.ToolError, match="no 'treble'"):
        headphones_tool.run("set", control="treble", value="2")
    with pytest.raises(headphones_tool.ToolError, match="Quiet, Aware"):
        headphones_tool.run("set", control="mode", value="loud")
    dh.report("d2", "Watch", phone_report())
    with pytest.raises(headphones_tool.ToolError, match="more than one"):
        headphones_tool.run("set", control="mode", value="Aware")


def test_tool_is_offered():
    from flash import tools

    names = [t["function"]["name"] for t in tools.TIMER_TOOLS]
    assert "headphones" in names
    assert tools.FUNCTIONS["headphones"] is tools.headphones_tool


# What plays elsewhere on a Mac ---------------------------------------------


def test_elsewhere_reads_another_app(monkeypatch):
    from flash import player, playing_site, system_playing

    monkeypatch.setattr(playing_site, "is_music", lambda t: True)
    monkeypatch.setattr(player, "_on_mac", lambda: True)
    monkeypatch.setattr(player, "app_pids", lambda s: [])
    monkeypatch.setattr(player, "_cover", lambda t, a: "")
    monkeypatch.setattr(system_playing, "now", lambda: {
        "title": "A song", "artist": "Someone", "duration": 200,
        "position": 12.3, "playing": True, "pid": 4242, "app": "A browser",
        "bundle": "org.example.browser", "path": "/Applications/x"})
    shown = player.elsewhere()
    assert shown["title"] == "A song"
    assert shown["app"] == player.ELSEWHERE
    assert shown["where"] == "A browser on this Mac"
    assert shown["paused"] is False and shown["can_seek"] is True


def test_elsewhere_leaves_out_flash_and_scripted_apps(monkeypatch):
    from flash import player, system_playing

    monkeypatch.setattr(player, "_on_mac", lambda: True)
    monkeypatch.setattr(player, "_cover", lambda t, a: "")
    song = {"title": "Mine", "playing": True, "pid": 77,
            "path": "/x/bin/flash-now-playing-abc"}
    monkeypatch.setattr(system_playing, "now", lambda: song)
    monkeypatch.setattr(player, "app_pids", lambda s: [])
    assert player.elsewhere() == {}
    song["path"] = "/Applications/Other"
    monkeypatch.setattr(player, "app_pids", lambda s: [77])
    assert player.elsewhere() == {}


def test_elsewhere_control(monkeypatch):
    from flash import player, system_playing

    sent = []
    monkeypatch.setattr(system_playing, "send",
                        lambda verb, at=0.0: sent.append((verb, at)))
    shown = {"title": "A song", "source": "A browser", "app": "elsewhere"}
    monkeypatch.setattr(player, "outside", lambda: shown)
    assert "Paused A song in A browser" in player.app_control("pause")
    player.app_control("seek", 75)
    assert sent == [("pause", 0.0), ("seek", 75.0)]
    with pytest.raises(player.PlayerError, match="volume"):
        player.app_control("volume", 30)


def test_system_playing_off_a_mac(monkeypatch):
    from flash import system_playing

    monkeypatch.setattr(system_playing.sys, "platform", "linux")
    assert system_playing.now() == {}
    with pytest.raises(ValueError):
        system_playing.send("dance")
