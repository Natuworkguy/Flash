# pylint: disable=C0114,C0116,W0212

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from flash import shiftproc, sparks

_REPO = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def processes_on(monkeypatch):
    monkeypatch.setenv("FLASH_SHIFT_PROCESSES", "1")


def _sleeper(seconds: float):
    def popen(_spark_id, _log):
        return subprocess.Popen(  # nosec B603
            [sys.executable, "-c", f"import time; time.sleep({seconds})"])
    return popen


def _wait_until(check, seconds: float = 5.0) -> bool:
    deadline = time.time() + seconds
    while time.time() < deadline:
        if check():
            return True
        time.sleep(0.02)
    return check()


def test_a_shift_is_a_process_the_keeper_knows_by_its_file():
    assert shiftproc.launch("scout", popen=_sleeper(30))
    try:
        assert shiftproc.running("scout")
        assert shiftproc.busy() == ["scout"]
        # One shift of a spark at a time.
        assert not shiftproc.launch("scout", popen=_sleeper(30))
    finally:
        shiftproc._children["scout"].kill()
    assert _wait_until(lambda: not shiftproc.running("scout"))
    assert shiftproc.finished()[0][0] == "scout"
    # Said once.
    assert shiftproc.finished() == []
    assert shiftproc.busy() == []


def test_an_ended_shift_is_heard_by_a_keeper_that_did_not_start_it():
    shiftproc.home().mkdir(parents=True, exist_ok=True)
    gone = subprocess.Popen([sys.executable, "-c", "pass"])  # nosec B603
    gone.wait()
    (shiftproc.home() / "scout.json").write_text(
        f'{{"pid": {gone.pid}, "started": 5.0}}', encoding="utf-8")

    assert shiftproc.finished() == [("scout", 5.0)]


def test_at_most_a_few_shifts_run_at_once(monkeypatch):
    monkeypatch.setenv("FLASH_PARALLEL_SHIFTS", "2")
    made = [sparks.create(name, "Watch the issues.")
            for name in ("Scout", "Scribe", "Janitor")]
    started = []
    monkeypatch.setattr(shiftproc, "launch", lambda spark_id: (
        started.append(spark_id), shiftproc._file(spark_id).parent.mkdir(
            parents=True, exist_ok=True), shiftproc._file(spark_id).write_text(
                f'{{"pid": {os.getpid()}, "started": 1.0}}',
                encoding="utf-8"))[0] or True)

    sparks._run_due()

    assert len(started) == 2
    assert set(started) <= {s.id for s in made}
    # The third waits for room; the two going are not started again.
    sparks._run_due()
    assert len(started) == 2


def test_the_keeper_says_when_a_shift_process_ends(monkeypatch):
    made = sparks.create("Scout", "Watch the issues.")
    heard = []
    began = time.time()
    shiftproc.home().mkdir(parents=True, exist_ok=True)
    gone = subprocess.Popen([sys.executable, "-c", "pass"])  # nosec B603
    gone.wait()
    (shiftproc.home() / f"{made.id}.json").write_text(
        f'{{"pid": {gone.pid}, "started": {began}}}', encoding="utf-8")
    sparks._edit(made.id, lambda s: s.reports.append(
        sparks.Report(at=began + 1, text="Found one.")))

    sparks._announce_done(lambda spark, report: heard.append(
        (spark.name, report.text)))

    assert heard == [("Scout", "Found one.")]


def test_a_shift_that_died_without_a_report_is_not_left_working():
    made = sparks.create("Scout", "Watch the issues.")
    shiftproc.home().mkdir(parents=True, exist_ok=True)
    gone = subprocess.Popen([sys.executable, "-c", "pass"])  # nosec B603
    gone.wait()
    (shiftproc.home() / f"{made.id}.json").write_text(
        f'{{"pid": {gone.pid}, "started": {time.time()}}}', encoding="utf-8")
    sparks._edit(made.id, lambda s: setattr(s, "status", sparks.WORKING))
    heard = []

    sparks._announce_done(lambda spark, report: heard.append(spark.name))

    assert sparks.find(made.id).status == sparks.IDLE
    assert heard == []


def test_a_keeper_leaves_a_spark_working_whose_shift_process_is_going(
        monkeypatch):
    made = sparks.create("Scout", "Watch the issues.")
    sparks._edit(made.id, lambda s: setattr(s, "status", sparks.WORKING))
    shiftproc.home().mkdir(parents=True, exist_ok=True)
    (shiftproc.home() / f"{made.id}.json").write_text(
        f'{{"pid": {os.getpid()}, "started": 1.0}}', encoding="utf-8")
    import threading
    stop = threading.Event()
    monkeypatch.setattr(sparks, "TICK_SECONDS", 0.05)
    keeper = threading.Thread(target=sparks._keep, kwargs={
        "always": True, "stop": stop})
    keeper.start()
    try:
        assert _wait_until(lambda: sparks.keeper() is not None)
        time.sleep(0.3)
        assert sparks.find(made.id).status == sparks.WORKING
    finally:
        stop.set()
        sparks.wake()
        keeper.join(5)


def test_stop_reaches_the_shift_process(monkeypatch):
    sent = []
    shiftproc.home().mkdir(parents=True, exist_ok=True)
    (shiftproc.home() / "scout.json").write_text(
        f'{{"pid": {os.getpid()}, "started": 1.0}}', encoding="utf-8")
    monkeypatch.setattr(os, "kill", lambda pid, sig: sent.append((pid, sig)))

    if not hasattr(signal, "SIGUSR1"):
        # Windows has no such signal: it says so, and sends nothing.
        assert not shiftproc.stop_commands("scout")
        assert sent == []
        return
    assert shiftproc.stop_commands("scout")
    assert sent[-1][0] == os.getpid()


def test_a_worker_for_no_such_spark_ends_at_once():
    home = str(sparks.FLASH_DIR.parent)
    done = subprocess.run(  # nosec B603
        [sys.executable, "-m", "flash.spark_worker", "nosuchspark"],
        capture_output=True, text=True, timeout=120, cwd=_REPO,
        env={**os.environ, "HOME": home, "USERPROFILE": home,
             "PYTHONPATH": os.pathsep.join(p for p in sys.path if p)})
    assert done.returncode == 1


def test_a_shift_that_died_gives_back_what_it_was_asked():
    made = sparks.create("Scout", "Watch the issues.")

    def interrupted(s):
        s.status = sparks.WORKING
        s.asked = False
        s.active_request = {"why": "Fix the login page.", "inbox": [
            {"from": "Lead", "text": "And the footer.", "at": 1.0}]}
        s.inbox = [{"from": "Lead", "text": "Newer.", "at": 2.0}]
    sparks._edit(made.id, interrupted)

    sparks._edit(made.id, sparks._recover_shift)

    back = sparks.find(made.id)
    assert back.status == sparks.IDLE
    assert back.why == "Fix the login page."
    assert [m["text"] for m in back.inbox] == ["And the footer.", "Newer."]
    assert back.asked
    assert back.active_request == {}


def test_a_shift_that_died_with_nothing_asked_is_not_run_again_at_once():
    made = sparks.create("Scout", "Watch the issues.")
    sparks._edit(made.id, lambda s: (setattr(s, "status", sparks.WORKING),
                                     setattr(s, "asked", False)))

    sparks._edit(made.id, sparks._recover_shift)

    assert not sparks.find(made.id).asked
