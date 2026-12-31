# pylint: disable=C0114,C0116,W0212

import subprocess  # nosec B404

import pytest

from flash import headphone_case as case
from flash import (
    headphone_models,
    headphones_tool,
    page_prefs,
    progress,
    system_headphones,
    triggers,
    workspace,
)

WIRELESS, PLAIN, OVER_EAR = 0x2030, 0x2036, 0x202D


@pytest.fixture(name="mac", autouse=True)
def _mac(monkeypatch, tmp_path):
    """A Mac with the wireless-case earbuds paired and nothing connected."""

    buds = [{"name": "Sam's Buds", "address": "AA:BB:CC:00:11:22",
             "vendor": 0x4C, "product": WIRELESS, "battery": {}}]
    monkeypatch.setattr(case.sys, "platform", "darwin")
    monkeypatch.setattr(system_headphones, "_look",
                        lambda again=False: {"on": [], "off": buds})
    monkeypatch.setattr(workspace, "store", lambda: tmp_path)
    return buds


def _saw(did, now=1000.0, **more):
    return case.seen({"did": did, "model": WIRELESS, "signal": -52,
                      "lid": "closed" if did == "closed" else "open",
                      "both": True, "battery": 60, "charging": False,
                      **more}, now)


def test_the_paired_earbuds_with_a_lid_are_the_ones_that_count(mac):
    mac += [{**mac[0], "name": "Big", "product": OVER_EAR},
            {**mac[0], "name": "Other", "vendor": 0x9E},
            {**mac[0], "name": "New", "product": 0x20FF}]
    assert [(o["name"], o["called"]) for o in case.paired()] == [
        ("Sam's Buds", "AirPods 5 with Wireless Charging Case"),
        ("New", "")]


def test_a_sighting_is_kept_and_said():
    assert case.words() == ""
    assert "Settings, Connectors, Headphones" in case.where()
    _saw("seen", battery=True, charging=True)
    assert case.words(1010) == ("charging, lid open, seen just now right by "
                                "this Mac")
    _saw("closed", signal=-90)
    assert case.words(1000 + 7300) == ("60%, lid closed, seen 2 h ago some "
                                       "way from this Mac")
    with pytest.raises(ValueError):
        _saw("danced")
    with pytest.raises(ValueError):
        case.seen({"did": "opened"})


def test_what_the_lid_did_is_told_to_whoever_follows(monkeypatch):
    told = []
    monkeypatch.setattr(progress, "tell",
                        lambda event, **data: told.append((event, data)))
    assert _saw("opened")["did"] == "open"
    # Closed with one still worn: they were not put away.
    assert _saw("closed", both=False)["did"] == ""
    _saw("closed", battery=None)
    _saw("seen")
    _saw("snapped")
    assert told == [
        ("case", {"did": "open", "both": True, "battery": 60}),
        ("case", {"did": "away", "both": True}),
        ("case", {"did": "snap", "both": True, "battery": 60})]
    for at in range(40):
        _saw("opened", 2000.0 + at)
    assert len(case.moves(0)) == case.KEPT


def test_a_spark_or_a_wait_can_start_on_it(monkeypatch):
    assert triggers.parse("Case:Open case:snap, case:away") == [
        "case:open", "case:snap", "case:away"]
    for wrong in ("case:", "case:lid", "case"):
        with pytest.raises(ValueError):
            triggers.parse(wrong)
    assert "opening" in triggers.words("case:open")
    clock = [1000.0]
    monkeypatch.setattr(triggers.time, "time", lambda: clock[0])
    watcher = triggers.Watcher()
    _saw("opened", 999.0)
    both = {"case:open", "case:away"}
    assert watcher.look(both, 1000.0) == {}     # only learns
    _saw("opened", 1003.0)
    clock[0] = 1005.0
    news = watcher.look(both, 1005.0)
    assert list(news) == ["case:open"]
    assert "case opening" in news["case:open"]
    clock[0] = 1010.0
    assert watcher.look(both, 1010.0) == {}     # told once


def test_the_form_offers_it_once_a_case_was_seen():
    named = [k["event"] for k in triggers.kinds()]
    assert "case:open" not in named
    _saw("seen")
    named = [k["event"] for k in triggers.kinds()]
    assert {"case:open", "case:away", "case:snap"} <= set(named)


def test_ringing_it_opens_find_my_and_never_says_it_rang(monkeypatch, mac):
    ran = []

    def run(argv, **_):
        ran.append(argv)
        return subprocess.CompletedProcess(argv, 0)
    monkeypatch.setattr(case.subprocess, "run", run)
    said = headphones_tool.run("ring_case")
    assert ran == [["/usr/bin/open", "-b", "com.apple.findmy"]]
    assert "Nothing has rung yet" in said and "Sam's Buds" in said
    mac[0]["product"] = PLAIN
    with pytest.raises(headphones_tool.ToolError, match="no speaker"):
        headphones_tool.run("ring_case")
    assert len(ran) == 1
    monkeypatch.setattr(case.sys, "platform", "linux")
    with pytest.raises(headphones_tool.ToolError, match="Only a Mac"):
        headphones_tool.run("ring_case")


def test_the_tool_says_where_it_was(monkeypatch):
    _saw("closed", case.time.time())
    assert "60%, lid closed, seen just now" in headphones_tool.run("case")
    monkeypatch.setattr(headphones_tool, "places", lambda: [
        {"device": "computer", "name": "This computer", "at": 0,
         "headphones": [], "paired": []}])
    assert "Their case: 60%" in headphones_tool.run("list")


def test_what_it_does_is_checked(monkeypatch, tmp_path):
    monkeypatch.setattr(page_prefs, "_path", lambda: tmp_path / "prefs.json")
    page_prefs.put("case-on", "on")
    page_prefs.put("case-snap", "voice")
    assert page_prefs.put("case-open", "ask:  What's  on today ")[
        "case-open"] == "ask:What's on today"
    for wrong in ("ask:", "dance", "ask:" + "x" * 501):
        with pytest.raises(page_prefs.PrefError):
            page_prefs.put("case-away", wrong)


def test_only_cases_with_a_speaker_are_said_to_have_one():
    works = {n: headphone_models.known(headphone_models.APPLE, n)["works"]
             for n in (WIRELESS, PLAIN, OVER_EAR, 0x2019, 0x201B, 0x2027)}
    assert {n for n, w in works.items() if "speaker" in w} == {
        WIRELESS, 0x201B, 0x2027}
    assert {n for n, w in works.items() if "lid" not in w} == {OVER_EAR}
