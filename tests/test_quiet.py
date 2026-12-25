"""No console windows from what Flash starts on Windows."""

# pylint: disable=C0114,C0115,C0116

import ast
import json
import os
import subprocess  # nosec B404
import sys
from pathlib import Path

import pytest

from flash import quiet

ROOT = Path(__file__).parent.parent
SOURCES = sorted((ROOT / "flash").rglob("*.py")) + [ROOT / "run.py"]
windows = pytest.mark.skipif(os.name != "nt", reason="Windows' consoles")


def test_a_program_starts_without_a_window_unless_it_asks(monkeypatch):
    monkeypatch.setattr(quiet, "in_terminal", lambda: False)
    assert quiet.flags() == quiet.NO_WINDOW
    assert quiet.flags(quiet.NEW_GROUP) == quiet.NEW_GROUP | quiet.NO_WINDOW
    # the updater's, which is there to be watched
    assert quiet.flags(quiet.NEW_CONSOLE) == quiet.NEW_CONSOLE
    # in a terminal, what it starts shares the terminal
    monkeypatch.setattr(quiet, "in_terminal", lambda: True)
    assert quiet.flags() == 0


def test_flashs_own_python_has_a_console_to_share(tmp_path):
    windowless = tmp_path / "pythonw.exe"
    assert quiet.console_python(str(windowless)) == str(windowless)
    (tmp_path / "python.exe").touch()
    assert quiet.console_python(str(windowless)) == str(
        tmp_path / "python.exe")
    other = str(tmp_path / "python3.12")
    assert quiet.console_python(other) == other


def test_flash_loads_with_nowhere_to_print():
    # pythonw has no stdout, and every "pythonw -m flash" ended here.
    done = subprocess.run(  # nosec B603
        [sys.executable, "-c",
         "import sys; sys.stdout = None; import flash; sys.exit(7)"],
        cwd=ROOT, check=False)
    assert done.returncode == 7


# What Flash on pythonw starts, each saying the window of its console:
# a program, one started by a program, one through the shell, and one of a
# package that starts its own.
STARTS = r"""
import asyncio, json, subprocess, sys
import flash
from flash import quiet
SAY = "import ctypes; print(ctypes.windll.kernel32.GetConsoleWindow())"
VIA = ("import subprocess, sys; print(subprocess.run([sys.executable, '-c', "
       + repr(SAY) + "], capture_output=True, text=True).stdout)")
def ran(*args, **more):
    return int(subprocess.run(
        *args, capture_output=True, text=True, **more).stdout)
async def later():
    p = await asyncio.create_subprocess_exec(
        sys.executable, "-c", SAY, stdout=asyncio.subprocess.PIPE)
    return int((await p.communicate())[0])
found = {
    "python": sys.executable,
    "one": ran([sys.executable, "-c", SAY]),
    "its own": ran([sys.executable, "-c", VIA]),
    "shell": ran(f'"{sys.executable}" -c "{SAY}"', shell=True),
    "asyncio": asyncio.run(later()),
    "apart": ran([sys.executable, "-c", VIA], **quiet.apart()),
}
open(sys.argv[1], "w", encoding="utf-8").write(json.dumps(found))
"""


@windows
def test_nothing_opens_a_console_window(tmp_path):
    script, out = tmp_path / "starts.pyw", tmp_path / "found.json"
    script.write_text(STARTS, encoding="utf-8")
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    subprocess.run(  # nosec B603
        [str(pythonw), str(script), str(out)], timeout=120, check=True,
        env={**os.environ, "PYTHONPATH": str(ROOT)})
    found = json.loads(out.read_text(encoding="utf-8"))
    assert Path(found.pop("python")).name.lower() == "python.exe"
    assert found == {"one": 0, "its own": 0, "shell": 0, "asyncio": 0,
                     "apart": 0}


def test_nothing_goes_round_it():
    """quiet.py sees what subprocess starts. These start programs without
    it, or with no console at all."""

    found = []
    for path in SOURCES:
        if path.name == "quiet.py":
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Attribute):
                continue
            of_os = getattr(node.value, "id", "") == "os"
            if node.attr == "DETACHED_PROCESS" or (of_os and (
                    node.attr in ("system", "popen")
                    or node.attr.startswith("spawn"))):
                found.append(f"{path.name}:{node.lineno}")
    assert not found, "use subprocess, and quiet.apart() to outlive Flash"
