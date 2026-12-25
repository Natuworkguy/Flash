"""What programs and files say is read in the encoding it was written in,
on Windows too, whose own is not UTF-8."""

# pylint: disable=C0114,C0115,C0116

import ast
import json
import subprocess  # nosec B404
import sys
from pathlib import Path

from flash import extensions, tools

SOURCES = sorted((Path(__file__).parent.parent / "flash").rglob("*.py"))


def _calls():
    for path in SOURCES:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call):
                f = node.func
                name = (f.attr if isinstance(f, ast.Attribute)
                        else getattr(f, "id", ""))
                yield (f"{path.name}:{node.lineno}", name, node,
                       {k.arg: k.value for k in node.keywords})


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
    (folder / "prompt.txt").write_text("Wordy.", encoding="utf-8")
    (folder / "flash-extension.json").write_text(json.dumps(
        {"name": "wordy", "description": "says words", "version": "1.0.0",
         "prompt": "prompt.txt"}),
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
    assert done.stdout.strip() == (
        "One \u00b7 caf\u00e9 \u201cquoted\u201d \u00fc")


def test_a_command_in_the_systems_own_encoding_is_still_read(monkeypatch):
    monkeypatch.setattr(tools.locale, "getpreferredencoding",
                        lambda _=True: "cp1252")
    assert b"caf\xe9 \xc3\xbc".decode(
        "utf-8", tools.OWN_WORDS) == "caf\u00e9 \u00fc"
