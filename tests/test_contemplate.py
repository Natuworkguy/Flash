# pylint: disable=C0114,C0116

import threading
import time

from flash import contemplate


def test_takes_run_at_once_each_from_its_own_angle():
    seen = []
    running = []
    most = [0]
    lock = threading.Lock()

    def asker(_client, _model, messages, stopped=None):
        with lock:
            running.append(1)
            most[0] = max(most[0], len(running))
        seen.append(messages[0]["content"])
        time.sleep(0.05)
        with lock:
            running.pop()
        return f"take on: {messages[-1]['content']}"

    heard = []
    takes = contemplate.run(
        "why is the sky blue?",
        [{"role": "user", "content": "hi"},
         {"role": "assistant", "content": "hello"}],
        None, "m", n=3, asker=asker,
        on_take=lambda i, angle, text: heard.append(angle))

    assert [t["angle"] for t in takes] == [  # nosec B101
        a[0] for a in contemplate.ANGLES[:3]]
    assert all(t["text"] == "take on: why is the sky blue?"  # nosec B101
               for t in takes)
    assert most[0] == 3  # nosec B101
    assert sorted(heard) == sorted(a[0] for a in contemplate.ANGLES[:3])  # nosec
    # Each was told its own angle, and that it has no tools.
    assert len(set(seen)) == 3  # nosec B101
    assert all("no tools" in s for s in seen)  # nosec B101


def test_a_failed_take_is_left_out():
    def asker(_client, _model, messages, stopped=None):
        if "first principles" in messages[0]["content"].lower():
            raise RuntimeError("backend down")
        return "fine"

    takes = contemplate.run("q", [], None, "m", n=3, asker=asker)

    assert len(takes) == 2  # nosec B101
    assert contemplate.summary(takes, 3) == (  # nosec B101
        "2 of 3 takes in. Weighing them.")
    assert contemplate.summary([], 3).startswith("No take")  # nosec B101


def test_the_note_marks_them_as_drafts_to_weigh():
    note = contemplate.note([{"angle": "A", "text": "one"},
                             {"angle": "B", "text": "two"}])

    assert "2 independent takes" in note  # nosec B101
    assert "not words to repeat" in note  # nosec B101
    assert "--- Take 1: A ---\none" in note  # nosec B101
    assert contemplate.note([]) == ""  # nosec B101


def test_the_command_and_how_many(monkeypatch):
    assert contemplate.question_of("/contemplate why?") == "why?"  # nosec
    assert contemplate.question_of("/contemplate") == ""  # nosec B101
    assert contemplate.question_of("/contemplating") is None  # nosec B101
    assert contemplate.question_of("hello") is None  # nosec B101
    monkeypatch.setenv("CONTEMPLATE_TAKES", "50")
    assert contemplate.takes_wanted() == contemplate.MOST_TAKES  # nosec
    monkeypatch.setenv("CONTEMPLATE_TAKES", "nope")
    assert contemplate.takes_wanted() == contemplate.TAKES  # nosec B101


def test_a_long_take_is_cut():
    takes = contemplate.run(
        "q", [], None, "m", n=2,
        asker=lambda *a, **k: "x" * (contemplate.TAKE_CHARS + 50))

    assert all(t["text"].endswith("[cut short]") for t in takes)  # nosec
