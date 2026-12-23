"""Flash's hands in the simulator: the notes it passes to Apple's UI
testing and reads back, with a stand-in for the test's side."""

import json
import subprocess  # nosec B404
import threading
import time
from pathlib import Path

import pytest

from flash import simhands

SCREEN = {"state": "open", "screen": [402, 874], "things": [
    {"kind": "bar", "label": "Water Log", "at": [0, 60, 402, 50]},
    {"kind": "button", "label": "Add", "at": [340, 62, 44, 44]},
    {"kind": "field", "id": "drink", "value": "", "hint": "Drink",
     "at": [16, 200, 370, 44]},
    {"kind": "button", "label": "Save", "off": True,
     "at": [16, 300, 370, 50]},
    {"kind": "text", "label": "Row 30", "away": True,
     "at": [16, 2000, 370, 44]}]}


class UiTest:
    """The UI test, as a thread: answers each note with ANSWER(note)."""

    def __init__(self, answer=lambda ask: SCREEN, ready=True, ends=False):
        self.answer, self.ready, self.ends = answer, ready, ends
        self.asked, self.argv, self.env = [], None, None
        self.over = threading.Event()

    def __call__(self, argv, env, log):
        self.argv, self.env = argv, env
        self.over.clear()
        folder = Path(env["TEST_RUNNER_HANDS_DIR"])
        if self.ends:
            log.write("Testing failed: no such simulator\n")
            log.flush()
            self.over.set()
            return self
        threading.Thread(target=self.work, args=(folder,),
                         daemon=True).start()
        return self

    def work(self, folder):
        if self.ready:
            (folder / "ready.json").write_text('{"ready": true}')
        n = 1
        while folder.is_dir() and not (folder / "stop").exists():
            ask = folder / f"ask-{n}.json"
            if ask.exists():
                self.asked.append(json.loads(ask.read_text()))
                said = self.answer(self.asked[-1])
                if said is not None:
                    draft = folder / "draft"
                    draft.write_text(json.dumps(said))
                    draft.replace(folder / f"answer-{n}.json")
                n += 1
            time.sleep(0.005)
        self.over.set()

    # as a process is asked
    pid = 0

    def poll(self):
        return 0 if self.over.is_set() else None

    def wait(self, timeout=None):
        if not self.over.wait(timeout):
            raise subprocess.TimeoutExpired("test", timeout)
        return 0


@pytest.fixture(autouse=True)
def ended():
    yield
    simhands.let_go()


def hands(tmp_path, test):
    runner = tmp_path / "k" / "built" / "Build" / "Products" / "H.xctestrun"
    runner.parent.mkdir(parents=True)
    runner.write_text("")
    return simhands.Hands("AAAA-BBBB", runner, test)


def test_a_step_goes_there_and_what_is_on_screen_comes_back(tmp_path):
    test = UiTest()
    one = hands(tmp_path, test)
    assert one.ask("tap", what="Add")["things"]
    assert one.ask("look")["state"] == "open"
    assert test.asked == [{"do": "tap", "what": "Add"}, {"do": "look"}]
    assert "test-without-building" in test.argv
    assert "platform=iOS Simulator,id=AAAA-BBBB" in test.argv
    folder = one.folder
    one.stop()
    assert test.over.is_set() and not folder.exists()


def test_a_steps_own_seconds_go_with_it(tmp_path):
    test = UiTest()
    do, what, _ = simhands.asked({"wait_for": "Milk", "seconds": 7})
    hands(tmp_path, test).ask(do, 30, **what)
    assert test.asked[0]["seconds"] == 7


def test_an_app_that_stops_answering_is_said_and_can_be_used_again(tmp_path):
    test = UiTest(lambda ask: None if ask.get("what") == "Hang" else SCREEN)
    one = hands(tmp_path, test)
    with pytest.raises(simhands.NotAnswering, match="stopped answering"):
        one.ask("tap", 0.3, what="Hang")
    assert not one.running()
    assert one.ask("look")["state"] == "open"


def test_a_test_that_cant_start_says_why(tmp_path):
    one = hands(tmp_path, UiTest(ends=True))
    with pytest.raises(simhands.HandsError, match="no such simulator"):
        one.ask("look")


def test_it_is_built_once_for_each_xcode(tmp_path):
    ran = []

    def run(argv, seconds):
        ran.append(argv)
        built = Path(argv[argv.index("-derivedDataPath") + 1])
        (built / "Build" / "Products").mkdir(parents=True)
        (built / "Build" / "Products" / "H.xctestrun").write_text("")
        return "", "", 0

    first = simhands.build(run, "id=A", "Xcode 27.1", tmp_path)
    assert simhands.build(run, "id=A", "Xcode 27.1", tmp_path) == first
    assert len(ran) == 1 and "build-for-testing" in ran[0]
    later = simhands.build(run, "id=A", "Xcode 27.2", tmp_path)
    assert len(ran) == 2 and later != first and not first.exists()
    made = later.parents[3]
    assert (made / "FlashHands" / "FlashHands.swift").read_text() \
        == simhands.SOURCE.read_text(encoding="utf-8")


def test_a_build_that_fails_says_its_errors(tmp_path):
    with pytest.raises(simhands.HandsError, match="cannot find 'x'"):
        simhands.build(lambda argv, seconds: (
            "/a/FlashHands.swift:3:1: error: cannot find 'x' in scope\n",
            "", 65), "id=A", "Xcode 27", tmp_path)


@pytest.mark.parametrize("step, do, what", [
    ({"tap": "Add"}, "tap", {"what": "Add"}),
    ({"tap": 4}, "tap", {"what": "#4"}),
    ({"tap": {"x": 5, "y": 6}}, "tap", {"x": 5, "y": 6}),
    ("Add", "tap", {"what": "Add"}),
    ("back", "back", {}),
    ({"type": "Milk", "into": "Drink", "clear": True}, "type",
     {"text": "Milk", "clear": True, "submit": False, "what": "Drink"}),
    ({"set": "Volume", "to": "70%"}, "set", {"what": "Volume",
                                             "to": "70%"}),
    ({"swipe": "up", "on": "List"}, "swipe", {"way": "up", "what": "List"}),
    ({"gone": "Loading", "seconds": 400}, "wait",
     {"what": "Loading", "gone": True, "seconds": 60.0}),
    ({"expect": "Milk"}, "wait", {"what": "Milk", "gone": False,
                                  "seconds": 3.0}),
])
def test_steps_as_flash_writes_them(step, do, what):
    asked = simhands.asked(step)
    assert asked[:2] == (do, what) and asked[2]


def test_a_step_nobody_knows_is_refused_with_the_ones_there_are():
    with pytest.raises(simhands.HandsError, match="scroll_to"):
        simhands.asked({"poke": "Add"})
    with pytest.raises(simhands.HandsError):
        simhands.asked(7)


def test_the_test_knows_every_step_flash_can_ask():
    code = simhands.SOURCE.read_text(encoding="utf-8")
    asked = {simhands.asked({kind: "x"})[0] for kind in simhands.STEPS}
    asked |= {"open", "audit"}
    # simctl does the link; opening again is "open".
    for do in asked - {"open_url", "relaunch"}:
        assert f'"{do}"' in code, do


def test_the_screen_in_words():
    said = simhands.in_words(SCREEN)
    assert '#2 button "Add"' in said
    assert "#3 field (empty shows 'Drink') [drink]" in said
    assert '#4 button "Save" disabled' in said
    assert '#5 text "Row 30" off screen' in said
    assert "not running" in simhands.in_words({"state": "not running"})
    assert "blank screen" in simhands.in_words({"state": "open",
                                                "things": []})


def test_what_is_plainly_misplaced_is_noticed():
    things = [
        {"kind": "text", "label": "A long title", "at": [16, 80, 500, 40]},
        {"kind": "button", "label": "Buy", "at": [16, 200, 200, 50]},
        {"kind": "button", "label": "Cancel", "at": [100, 210, 200, 50]},
        {"kind": "button", "id": "gear", "at": [300, 500, 44, 44]}]
    said = " ".join(simhands.layout_faults({"screen": [390, 844],
                                            "things": things}))
    assert "'A long title' runs off the side" in said
    assert "'Buy' and 'Cancel' are on top of each other" in said
    assert "gear" in said and "no name" in said
    assert simhands.layout_faults(SCREEN) == []
