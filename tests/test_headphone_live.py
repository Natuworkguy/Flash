"""Live changes on one read-only connection, with a lease and crash
isolation."""

import json
import os
import signal
import subprocess
import sys
import threading
import time

from flash import headphone_live, headphones
from tests.test_bose_controls import Fixture


def test_headset_changes_trigger_real_readbacks_without_writes():
    f = Fixture()
    clock = [0.0]
    messages = []
    notices = []
    stopped = threading.Event()

    def collect():
        out = notices[:]
        notices.clear()
        return out

    def tick():
        clock[0] += 0.1
        if len(messages) == 1:
            # A physical listening-mode change and an external EQ setting.
            f.current = 1
            f.values[0] = 5
            f.spatial = 1
            notices.append((31, 3, 3, b"\x01"))
        elif len(messages) == 2:
            # Firmware sends no event for this change; periodic GET finds it.
            f.shortcut = 19
        elif len(messages) == 3:
            stopped.set()

    headphone_live.watch_device(
        f.controls,
        lambda: {"current": f.current, "modes": []},
        lambda: f.current,
        collect,
        tick,
        stopped,
        lambda: False,
        emit=lambda m: messages.append(json.loads(json.dumps(m))),
        clock=lambda: clock[0],
    )
    assert [m["basic"]["current"] for m in messages] == [3, 1, 1]
    assert messages[1]["details"]["eq"][0]["value"] == 5
    assert messages[1]["details"]["immersive"] == 1
    assert messages[2]["details"]["shortcut"]["action"] == 19
    assert f.writes == []
    assert clock[0] < 3.0


def test_live_lease_ends_process_and_next_request_opens_new_connection(
    monkeypatch,
):
    original = subprocess.Popen
    # Windows starts nothing in an empty environment.
    env = dict(os.environ)
    started = []

    def start(*args, **kwargs):
        proc = original(
            [
                sys.executable,
                "-u",
                "-c",
                'import sys; print(\'{"state":"live","details":{}}\','
                "flush=True);sys.stdin.read()",
            ],
            **kwargs,
        )
        started.append(proc)
        return proc

    monkeypatch.setattr(headphone_live.subprocess, "Popen", start)
    monkeypatch.setattr(headphone_live, "LEASE_SECONDS", 0.1)
    headphone_live.stop()
    try:
        assert headphone_live.snapshot(env)["state"] == "starting"
        until = time.monotonic() + 2
        while headphone_live.snapshot(env)["state"] != "live":
            assert time.monotonic() < until
            time.sleep(0.01)
        assert len(started) == 1
        until = time.monotonic() + 2
        while started[0].poll() is None:
            assert time.monotonic() < until
            time.sleep(0.01)
        headphone_live.snapshot(env)
        assert len(started) == 2
    finally:
        headphone_live.stop()


def test_crashed_live_helper_does_not_restart_without_manual_check(
    monkeypatch, tmp_path
):
    original = subprocess.Popen
    started = []

    def start(*args, **kwargs):
        p = original(
            [
                sys.executable,
                "-c",
                "import os, signal; os.kill(os.getpid(), signal.SIGABRT)",
            ],
            **kwargs,
        )
        if os.name == "nt":
            # Windows doesn't say which signal ended a program.
            p.wait()
            p.returncode = -signal.SIGABRT
        started.append(p)
        return p

    monkeypatch.setattr(headphone_live.subprocess, "Popen", start)
    monkeypatch.setattr(headphones.sys, "platform", "darwin")
    monkeypatch.setattr(
        headphones, "_crash_mark", lambda: tmp_path / "crashed"
    )
    headphone_live.stop()
    try:
        headphones.live()
        until = time.monotonic() + 2
        while not headphones.crashed():
            headphones.live()
            assert time.monotonic() < until
            time.sleep(0.01)
        assert headphones.live()["state"] == "error"
        assert len(started) == 1
    finally:
        headphone_live.stop()


def test_a_cancelled_old_lease_timer_cannot_close_new_connection(monkeypatch):
    sentinel = object()
    monkeypatch.setattr(headphone_live, "_timer", sentinel)
    monkeypatch.setattr(headphone_live, "_proc", object())
    monkeypatch.setattr(headphone_live, "stop", lambda: (_ for _ in ()).throw(
        AssertionError("stale timer stopped the new connection")))
    headphone_live._expire()
    assert headphone_live._timer is sentinel
