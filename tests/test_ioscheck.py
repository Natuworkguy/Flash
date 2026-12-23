"""An app tried every way people meet it, with stand-ins for the
simulator and for Flash's hands in it."""

import pytest

from flash import ioscheck, simhands, xcode

SIMS = [{"name": n, "udid": u, "state": "Shutdown", "runtime": r}
        for n, u, r in (
    ("iPhone 17", "OLD", "iOS 26.2"), ("iPhone 18 Pro", "PRO", "iOS 27.2"),
    ("iPhone 18 Pro Max", "MAX", "iOS 27.2"), ("iPhone 17e", "E", "iOS 27.2"),
    ("iPhone Air", "AIR", "iOS 27.2"), ("iPhone Duo", "DUO", "iOS 27.2"),
    ("iPad Air 11-inch (M4)", "PAD", "iOS 27.2"),
    ("iPad mini (A20 Pro)", "MINI", "iOS 27.2"),
    ("Apple Watch Ultra 4", "W", "watchOS 27.2"))]
FINE = {"state": "open", "screen": [402, 874], "seconds": 1.0, "things": []}


class Hands:
    def __init__(self, answer):
        self.answer, self.asked = answer, []

    def ask(self, do, limit=0, /, **what):
        self.asked.append((do, what))
        if what.get("shot"):
            with open(what["shot"], "wb") as f:
                f.write(b"png")
        return {**FINE, **(self.answer(do, what) or {})}


@pytest.fixture
def try_it(tmp_path, monkeypatch):
    """run(ways, steps, answer): the results, and all that was run."""

    monkeypatch.setattr(ioscheck.time, "sleep", lambda s: None)
    monkeypatch.setattr(ioscheck, "memory_gb", lambda: 16)
    monkeypatch.setattr(xcode.Xcode, "crash_files",
                        staticmethod(lambda process="": []))

    def go(ways, steps=(), answer=lambda do, what: None, after=(),
           there=False, offline=True):
        calls, hands = [], Hands(answer)

        def run(argv, seconds):
            calls.append(" ".join(argv))
            if "get_app_container" in argv:
                return "", "", 0 if there else 2
            if "clang" in argv and offline:
                (tmp_path / "offline.txt").write_text("on")
            return "", "", 0

        monkeypatch.setattr(simhands, "hands", lambda *a, **k: hands)
        x = xcode.Xcode(run)
        checker = ioscheck.Checker(
            x, "/b/App.app", "com.me.app", "App", "Xcode 27", tmp_path,
            lambda *a: None, lambda text: None)
        sims = [dict(s) for s in SIMS]
        results = checker.run(sims, sims[1], list(ways), list(steps),
                              list(after))
        return results, calls, hands.asked

    return go


def test_the_usual_phone_is_neither_the_biggest_nor_one_that_folds():
    assert ioscheck.usual(SIMS)["udid"] == "PRO"
    assert ioscheck.of_size(SIMS, False)["udid"] == "E"
    assert ioscheck.of_size(SIMS, True)["udid"] == "MAX"
    assert ioscheck.usual([]) is None
    # 26.10 is newer than 26.9.
    two = [{"name": "iPhone 17", "udid": v, "runtime": f"iOS {v}"}
           for v in ("26.9", "26.10")]
    assert ioscheck.usual(two)["udid"] == "26.10"


def test_every_way_walks_the_same_steps(try_it):
    results, calls, asked = try_it(ioscheck.WAYS, [{"tap": "Add"}],
                                   after=[{"expect": "Milk"}])
    assert [r["way"] for r in results] == list(ioscheck.WAYS)
    assert not any(r["bad"] or r.get("skipped") for r in results), results
    # Six ways with the steps; opened again has its own.
    assert sum(do == "tap" for do, _ in asked) == 6
    assert ("wait", "Milk") in [(d, w.get("what")) for d, w in asked]
    assert "xcrun simctl ui PRO appearance dark" in calls
    # A small and a large phone, each shut down again, never the first.
    assert "xcrun simctl shutdown E" in calls
    assert "xcrun simctl shutdown MAX" in calls
    assert "xcrun simctl shutdown PRO" not in calls
    assert "xcrun simctl ui PRO appearance light" in calls
    said = ioscheck.report(results)
    assert said.startswith("8 of 8 ways of using it worked.")


def test_a_step_that_cant_be_done_fails_that_way_with_the_screen(try_it):
    def answer(do, what):
        return {"error": "Nothing on screen goes by \"Add\"."} \
            if do == "tap" else None

    results, _, _ = try_it(["first open"], [{"tap": "Add"}], answer)
    said = ioscheck.report(results)
    assert said.startswith("Error: 1 of 1 ways of using it failed.")
    assert "FAILED first open (iPhone 18 Pro): Step 1, Tap Add" in said


def test_an_app_that_closes_by_itself_is_a_failure(try_it):
    results, _, _ = try_it(["dark mode"], [], lambda do, what: {
        "state": "not running"})
    assert "closed by itself" in results[0]["bad"][0]


def test_a_hang_is_said_as_one(try_it):
    def answer(do, what):
        if do == "tap":
            raise simhands.NotAnswering("The app stopped answering")

    results, calls, _ = try_it(["first open"], [{"tap": "Go"}], answer)
    assert "(a hang)" in results[0]["bad"][0]
    assert "xcrun simctl terminate PRO com.me.app" in calls


def test_with_no_network_only_a_crash_or_a_hang_is_a_failure(try_it):
    def answer(do, what):
        return {"error": "\"Tip\" is not on screen."} \
            if do == "wait" else None

    steps = [{"wait_for": "Tip"}]
    [found], _, asked = try_it(["no network"], steps, answer)
    assert not found["bad"] and "does the app say why" in found["look"]
    env = asked[0][1]["env"]
    assert env["DYLD_INSERT_LIBRARIES"].endswith("offline.dylib")


def test_no_network_is_not_claimed_when_it_did_not_take(try_it):
    [found], _, _ = try_it(["no network"], offline=False)
    assert "could not be cut off" in found["skipped"]
    assert "NOT TRIED no network" in ioscheck.report([found])


def test_data_that_was_there_before_is_left_alone(try_it):
    _, calls, _ = try_it(["first open", "dark mode"], there=True)
    assert not any("uninstall" in c for c in calls)
    assert any(c.startswith("xcrun simctl install PRO") for c in calls)


def test_apples_check_is_passed_on_as_things_to_look_at(try_it):
    def answer(do, what):
        return {"audit": [{"kind": "contrast", "text": "Contrast failed",
                           "on": "Save"}]} if do == "audit" else None

    [found], _, _ = try_it(["accessibility"], [], answer)
    assert found["notes"] == ["contrast: Contrast failed (Save)"]
    assert not found["bad"]


def test_with_little_memory_one_simulator_runs_at_a_time(try_it,
                                                         monkeypatch):
    monkeypatch.setattr(ioscheck, "memory_gb", lambda: 7)
    results, calls, _ = try_it(["first open", "small phone", "large phone"])
    assert not any(r["bad"] or r.get("skipped") for r in results), results
    assert calls.index("xcrun simctl shutdown PRO") < \
        calls.index("xcrun simctl boot E")
    assert calls.index("xcrun simctl shutdown E") < \
        calls.index("xcrun simctl boot MAX")


def test_a_simulator_too_slow_to_be_ready_is_not_the_apps_fault(try_it):
    def answer(do, what):
        raise simhands.NotStarted("Flash's hands didn't start")

    [found], _, _ = try_it(["large phone"], [], answer)
    assert not found["bad"] and "not the app's" in found["skipped"]


def test_a_hang_without_a_network_is_still_a_failure(try_it):
    def answer(do, what):
        if do == "tap":
            raise simhands.NotAnswering("The app stopped answering")

    [found], _, _ = try_it(["no network"], [{"tap": "Go"}], answer)
    assert "(a hang)" in found["bad"][0]
