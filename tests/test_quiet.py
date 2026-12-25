"""No console windows from what Flash starts on Windows, and no words read
in an encoding they were not written in."""

# pylint: disable=C0114,C0115,C0116

import ast
import json
import os
import subprocess  # nosec B404
import sys
from pathlib import Path

import pytest

from flash import extensions, quiet, tools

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


def _calls():
    for path in SOURCES:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call):
                f = node.func
                name = (f.attr if isinstance(f, ast.Attribute)
                        else getattr(f, "id", ""))
                yield (f"{path.name}:{node.lineno}", name, node,
                       {k.arg: k.value for k in node.keywords})


def test_nothing_goes_round_it():
    """quiet.py sees what subprocess starts. These start programs without
    it, or with no console at all."""

    for path in SOURCES:
        if path.name == "quiet.py":
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            name = getattr(node, "attr", None) or getattr(
                node, "value", None)
            assert name != "DETACHED_PROCESS", (
                f"{path.name}:{node.lineno}: use quiet.apart()")
    round_it = {"system", "popen"}
    found = [where for where, name, node, _ in _calls()
             if isinstance(node.func, ast.Attribute)
             and getattr(node.func.value, "id", "") == "os"
             and (name in round_it or name.startswith("spawn"))]
    assert not found, "start it with subprocess"


def test_every_program_and_file_is_read_as_utf8():
    """Left out, it is the system's own encoding: on Windows another one,
    where a word with an accent is garbled, or fails the read."""

    found = []
    for where, name, node, given in _calls():
        said = given.get("text") or given.get("universal_newlines")
        if isinstance(said, ast.Constant) and said.value is True \
                and "encoding" not in given:
            found.append(where)
        places = {"read_text": 1, "write_text": 2}.get(name)
        if places and isinstance(node.func, ast.Attribute) \
                and len(node.args) < places and "encoding" not in given:
            found.append(where)
    assert not found, 'say encoding="utf-8"'


def _extension(tmp_path):
    folder = tmp_path / "wordy"
    folder.mkdir()
    (folder / "flash-extension.json").write_text(json.dumps(
        {"name": "wordy", "description": "says words", "version": "1.0.0"}),
        encoding="utf-8")
    return extensions.load(folder)


def test_an_extensions_words_arrive_as_it_wrote_them(tmp_path, monkeypatch):
    # Whatever the system would have it write in: Windows' own encoding is
    # where the dots of a status line came out as marks.
    monkeypatch.setenv("PYTHONIOENCODING", "cp1252")
    done = subprocess.run(  # nosec B603
        [sys.executable, "-c",
         "print('One \u00b7 caf\u00e9 \u201cquoted\u201d ' + input())"],
        input="\u00fc", capture_output=True, text=True, encoding="utf-8",
        errors="replace", env=extensions.environment(_extension(tmp_path)),
        check=True)
    assert done.stdout.strip() == "One \u00b7 caf\u00e9 \u201cquoted\u201d \u00fc"


def test_a_command_in_the_systems_own_encoding_is_still_read(monkeypatch):
    monkeypatch.setattr(tools.locale, "getpreferredencoding",
                        lambda _=True: "cp1252")
    assert b"caf\xe9 \xc3\xbc".decode(
        "utf-8", tools.OWN_WORDS) == "caf\u00e9 \u00fc"
