# pylint: disable=C0114,C0116,W0212
"""A shift's own process finds Flash, and is known running by its beat."""

import os
import subprocess
import sys
import threading
import time

from flash import shiftproc


def test_a_shift_process_finds_flash_from_any_folder(tmp_path):
    env = shiftproc.child_env()
    env.pop("PYTHONHOME", None)
    done = subprocess.run(  # nosec B603
        [sys.executable, "-c", "import flash, sys; print(flash.__file__)"],
        cwd=tmp_path, env=env, capture_output=True, text=True, timeout=60,
        check=False)
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip().startswith(shiftproc.package_root())


def test_child_env_keeps_what_was_on_the_path(monkeypatch):
    monkeypatch.setenv("PYTHONPATH", "/somewhere")
    env = shiftproc.child_env({"EXTRA": "1"})
    parts = env["PYTHONPATH"].split(os.pathsep)
    assert parts == [shiftproc.package_root(), "/somewhere"]
    assert env["EXTRA"] == "1" and env["FLASH_NO_LOADER"] == "1"


def test_a_file_nobody_touches_is_not_a_running_shift(tmp_path,
                                                      monkeypatch):
    monkeypatch.setattr(shiftproc, "home", lambda: tmp_path)
    file = shiftproc._file("s1")
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text("{}", encoding="utf-8")
    # This process is alive, but is not the shift: its file has to be
    # kept fresh.
    said = {"pid": os.getpid()}
    assert shiftproc._going("s1", said)
    old = time.time() - shiftproc.STALE_SECONDS - 5
    os.utime(file, (old, old))
    assert not shiftproc._going("s1", said)
    stop = threading.Event()
    beating = threading.Thread(target=shiftproc.beat, args=("s1", stop))
    beating.start()
    try:
        deadline = time.time() + 5
        while time.time() < deadline and not shiftproc._going("s1", said):
            time.sleep(0.02)
        assert shiftproc._going("s1", said)
    finally:
        stop.set()
        beating.join(5)
