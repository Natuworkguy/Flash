# pylint: disable=C0114,C0116
"""Nods and shakes (flash/headnods.swift), built and run on made movement
(head_moves.py). The phone's app carries the same file."""

import collections
import functools
import math
import shutil
import subprocess  # nosec B404
from pathlib import Path

import pytest

from . import head_moves

HERE = Path(__file__).parent
SOURCE = HERE.parent / "flash" / "headnods.swift"
# Headphones send about 25 a second; more, some of them.
RATES = (25, 50, 100)
EACH = 12

swiftc = shutil.which("swiftc")
needs_swift = pytest.mark.skipif(swiftc is None, reason="needs swiftc")


@functools.cache
def reader(folder):
    program = Path(folder) / "head-nods"
    subprocess.run(  # nosec B603
        [swiftc, "-O", str(HERE / "head" / "main.swift"), str(SOURCE),
         "-o", str(program)], check=True, timeout=600)
    return program


@pytest.fixture(name="run", scope="module")
def _run(tmp_path_factory):
    folder = tmp_path_factory.mktemp("head")

    def run(moves, more=""):
        """Each of MOVES, (firm, opens, holds, samples), as (answer, how
        often it was unsure, when, notes). MORE: what counts as an answer,
        and that its owner walks (head/main.swift)."""

        text = "".join(
            f"= {int(firm)} {opens} {','.join(map(str, holds))}{more}\n"
            + "".join(f"{t:.4f} {p:.2f} {y:.2f} {r:.2f}\n"
                      for t, p, y, r in samples)
            if firm is not None else f"= posture\n{samples}"
            for firm, opens, holds, samples in moves)
        (folder / "moves").write_text(text, encoding="utf-8")
        done = subprocess.run(  # nosec B603
            [str(reader(str(folder))), str(folder / "moves")], check=True,
            capture_output=True, text=True, timeout=300)
        out = []
        for line in done.stdout.splitlines():
            answer, unsure, when, notes = line.split(" ")
            out.append((answer, int(unsure), float(when),
                        [n for n in notes.split(",") if n]))
        assert len(out) == len(moves)
        return out

    return run


@pytest.fixture(name="told", scope="module")
def _told(run):
    """What it made of every kind of movement: {(kind, firm): Counter}."""

    named, moves = [], []
    for kind in head_moves.YES + head_moves.NO + head_moves.OTHER:
        for rate in RATES:
            for seed in range(EACH):
                opens, samples = head_moves.make(kind, seed, rate)
                for firm in (True, False):
                    named.append((kind, firm))
                    moves.append((firm, opens, (), samples))
    told = collections.defaultdict(collections.Counter)
    for name, (answer, unsure, _, _) in zip(named, run(moves)):
        told[name]["unsure" if answer == "-" and unsure else answer] += 1
    for name, counted in told.items():
        print(name, dict(counted))
    return told


ALL = len(RATES) * EACH


@needs_swift
def test_nods_are_yes_and_shakes_are_no(told):
    for kind, answer, least in (
        ("one nod", "yes", 0.95), ("nods", "yes", 0.9),
        ("up first", "yes", 0.95), ("nods, walking", "yes", 0.85),
        ("rough nods", "yes", 0.7), ("shake", "no", 0.95),
        ("shake, walking", "no", 0.9), ("rough shake", "no", 0.8),
    ):
        for firm in (True, False):
            found = told[kind, firm]
            # A small nod to something that matters is asked about again.
            sure = found[answer] + (found["unsure"] if firm else 0)
            assert sure >= least * ALL, (kind, firm, found)
            assert found[answer] >= 0.7 * ALL, (kind, firm, found)
            # Never the other one.
            assert not found["no" if answer == "yes" else "yes"], (
                kind, firm, found)


@needs_swift
def test_nothing_else_a_head_does_sends_or_deletes_anything(told):
    """An ask that sends, deletes or pays: over every other movement there
    is, a yes next to never comes of it, and never of a glance, a walk, a
    sneeze or a song."""

    wrong = {k: told[k, True]["yes"] for k in head_moves.OTHER}
    seldom = ("talking", "coughing", "earbud touched")
    assert not any(wrong[k] for k in head_moves.OTHER
                   if k not in seldom), wrong
    assert sum(wrong.values()) <= 0.005 * ALL * len(head_moves.OTHER), wrong


def _dips(*dips, wobble=0.0, long=10):
    """A head that dips at each of DIPS, (when, degrees), and is still
    otherwise, but for rolling a little to and fro before the first."""

    samples = []
    for i in range(long * 50):
        t = i / 50
        pitch = sum(-size * math.pi / 0.5 * math.sin(math.tau * (t - at) / 0.5)
                    for at, size in dips if at < t < at + 0.5)
        roll = wobble * math.sin(math.tau * t) if t < dips[0][0] else 0.0
        samples.append((t, pitch, 0.0, roll))
    return samples


@needs_swift
def test_an_unclear_nod_is_no_yes_however_still_the_head_is_after(run):
    small = _dips((4, 10))
    talking = _dips((4, 16), wobble=40)
    for samples in (small, talking):
        (answer, unsure, *_), = run([(True, 2, (), samples)])
        assert (answer, unsure) == ("-", 1)
    # The same is enough for a question nothing hangs on.
    assert run([(False, 2, (), small)])[0][0] == "yes"


@needs_swift
def test_asked_again_the_same_small_nod_is_a_yes(run):
    (answer, unsure, when, _), = run([(True, 2, (), _dips((4, 10), (7, 10)))])
    assert (answer, unsure) == ("yes", 1) and when > 5
    # But not one that comes long after, out of nowhere.
    late = _dips((4, 10), (17, 10), long=20)
    assert run([(True, 2, (), late)])[0][:2] == ("-", 2)


@needs_swift
def test_an_easy_question_is_seldom_answered_by_mistake(told):
    for kind in head_moves.OTHER:
        found = told[kind, False]
        most = 0.15 if kind == "talking" else 0.09
        assert found["yes"] + found["no"] <= most * ALL, (kind, found)


WHILE_TALKING = " no,tilt"


def _tilts(size, held, long=0.4):
    """A head laid SIZE degrees on one shoulder in LONG seconds, held there
    for HELD, and back up."""

    samples = []
    for i in range(500):
        t = i / 50
        roll = 0.0
        for at, way in ((4, 1), (4 + long + held, -1)):
            if at < t < at + long:
                roll = way * size * math.pi / (2 * long) * math.sin(
                    math.pi * (t - at) / long)
        samples.append((t, 0.0, 0.1 * roll, roll))
    return samples


@needs_swift
def test_an_ear_to_the_shoulder_is_say_that_again(run):
    assert [run([(False, 2, (), _tilts(size, 0.8))], WHILE_TALKING)[0][0]
            for size in (20, -20, 30, 16)] == ["tilt"] * 4
    # A flick of the head, or one a little on one side, is not.
    assert run([(False, 2, (), _tilts(20, 0.05)),
                (False, 2, (), _tilts(8, 3))], WHILE_TALKING) == [
        ("-", 0, 0.0, []), ("-", 0, 0.0, [])]
    # Nor is it anything where only a yes or a no is waited for.
    assert run([(True, 2, (), _tilts(20, 0.8))])[0][:2] == ("-", 0)


@needs_swift
def test_while_flash_talks_only_a_shake_or_a_tilt_is_anything(run):
    for kind, answer, least in (("nods", "-", 1), ("shake", "no", 0.95)):
        moves = []
        for seed in range(40):
            opens, samples = head_moves.make(kind, seed, 50)
            moves.append((False, opens, (), samples))
        found = [a for a, *_ in run(moves, WHILE_TALKING)]
        assert found.count(answer) >= least * len(found), (kind, found)
    # What a head does by itself seldom stops it or has it said again.
    wrong = collections.Counter()
    others = [k for k in head_moves.OTHER if k != "head on one side"]
    for kind in others:     # that one is a tilt
        moves = []
        for seed in range(12):
            opens, samples = head_moves.make(kind, seed, 50)
            moves.append((False, opens, (), samples))
        for answer, *_ in run(moves, WHILE_TALKING):
            wrong[kind, answer] += answer != "-"
    print({k: n for k, n in wrong.items() if n})
    assert sum(wrong.values()) <= 0.01 * 12 * len(others), wrong


@needs_swift
def test_walking_one_dip_is_no_clear_yes_to_what_matters(run):
    one, two = _dips((4, 16)), _dips((4, 16), (4.55, 16))
    walks = " yes,no moving"
    assert run([(True, 2, (), one)])[0][0] == "yes"
    assert run([(True, 2, (), one)], walks)[0][:2] == ("-", 1)
    assert run([(True, 2, (), two)], walks)[0][0] == "yes"
    assert run([(False, 2, (), one)], walks)[0][0] == "yes"


@needs_swift
def test_a_head_bent_down_for_long_is_said_once(run):
    def told(parts):
        """PARTS: (minutes, how far down), one after another."""

        samples, t = [], 1000.0
        for minutes, bow in parts:
            for _ in range(int(minutes * 60 * 4)):
                samples.append((t, bow))
                t += 0.25
        lines = "".join(f"{t:.2f} {bow}\n" for t, bow in samples)
        return run([(None, None, None, lines)])[0][0]

    up, down = 8, 34
    assert told([(20, up)]) == told([(20, up), (9, down), (10, up)]) == "-"
    when = told([(15, up), (30, down)])
    # Twelve minutes of it, and not a second time straight after.
    assert when.count(",") == 0 and 10 * 60 < int(when) - 1000 - 900 < 780


@needs_swift
def test_a_nod_counts_only_while_flash_waits(run):
    moves = []
    for seed in range(20):
        _, samples = head_moves.make("nods", seed, 50)
        # The question comes after the nod is over, and not at all.
        moves += [(True, samples[0][0] + late, (), samples)
                  for late in (7.4, 99)]
    assert {answer for answer, *_ in run(moves)} == {"-"}


@needs_swift
def test_a_nod_while_somebody_talks_is_no_answer(run):
    moves = []
    for seed in range(20):
        opens, samples = head_moves.make("nods", seed, 50)
        talk = [opens + i / 10 for i in range(40)]
        moves.append((True, opens, talk, samples))
    assert {answer for answer, *_ in run(moves)} == {"-"}


@needs_swift
def test_up_and_down_plays_high_and_left_and_right_plays_low(run):
    up, side, quiet = [], [], []
    for seed in range(20):
        for kind, into in (("nods", up), ("shake", side),
                           ("still", quiet), ("walking", quiet)):
            opens, samples = head_moves.make(kind, seed, 50)
            (_, _, _, notes), = run([(True, opens, (), samples)])
            into.append([(n[0], abs(int(n[1:].split(":")[0])),
                          int(n.split(":")[1])) for n in notes])
    assert all(any(way == "u" for way, *_ in notes) for notes in up)
    assert all(any(way == "s" for way, *_ in notes) for notes in side)
    # Further is higher one way and lower the other, and every high note is
    # above every low one.
    high = {step: hz for notes in up for way, step, hz in notes if way == "u"}
    low = {step: hz for notes in side for way, step, hz in notes
           if way == "s"}
    assert [high[s] for s in sorted(high)] == sorted(high.values())
    assert [low[s] for s in sorted(low)] == sorted(low.values(), reverse=True)
    assert min(high.values()) > max(low.values())
    # A head that rests, or walks, plays next to nothing.
    assert sum(map(len, quiet)) <= len(quiet)


def test_both_swift_files_stay_out_of_what_app_they_are_in():
    """The phone's app has the same two files, so neither may name one."""

    for name in ("headnods.swift", "headmotion.swift"):
        text = (SOURCE.parent / name).read_text(encoding="utf-8")
        assert "import AppKit" not in text and "import Cocoa" not in text
        assert "UIKit" not in text and "WebKit" not in text
