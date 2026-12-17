# pylint: disable=C0114,C0115,C0116,W0212,W0621

import time
from types import SimpleNamespace

import pytest

from flash import dreams


@pytest.fixture
def kept(tmp_path, monkeypatch):
    """Dreams kept in a temp folder, with settings in a dict, not the
    developer's env file."""

    settings: dict[str, str] = {}
    monkeypatch.setattr(dreams, "FLASH_DIR", tmp_path / ".flash")
    monkeypatch.setattr(dreams, "_saved", lambda name: settings.get(name, ""))
    monkeypatch.setattr(dreams, "_set",
                        lambda name, value: settings.__setitem__(name, value))
    monkeypatch.setattr(dreams, "refresh", lambda: None)
    monkeypatch.setattr(dreams, "_conversations", lambda since: [])
    dreams._running.clear()
    dreams._cancel.clear()
    return settings


def at(day, hour, minute=0):
    return time.mktime((2026, 12, day, hour, minute, 0, 0, 0, -1))


class Client:
    """A model that answers with ANSWER, streamed a few words at a time."""

    def __init__(self, answer):
        self.answer = answer
        self.calls = []

    def chat(self, **kwargs):
        self.calls.append(kwargs)
        words = self.answer.split(" ")
        for i, word in enumerate(words):
            yield SimpleNamespace(message=SimpleNamespace(
                content=word + (" " if i < len(words) - 1 else "")))


def convo(*said):
    return [{"role": "user" if i % 2 == 0 else "assistant", "content": text}
            for i, text in enumerate(said)]


# --- What is picked out, by plain code ---------------------------------------


def test_corrections_and_praise_are_found_after_a_reply():
    found = dreams.corrections(convo(
        "write the release notes",
        "Here are the release notes, in five sections...",
        "too long, one paragraph",
        "Shipped: faster search, and a fix for the login loop.",
        "perfect",
        "Anything else?",
        "now the changelog",
    ))
    assert [m.kind for m in found] == ["correction", "praise"]  # nosec B101
    assert found[0].said == "too long, one paragraph"  # nosec B101
    assert "five sections" in found[0].reply  # nosec B101


def test_a_long_message_or_a_first_one_is_not_a_correction():
    found = dreams.corrections(convo(
        "no idea where to start, help me plan the move",
        "Start with the lease.",
        "no, " + "the whole plan from the top please " * 20,
    ))
    assert not found  # nosec B101


def test_ratings_are_kept_only_while_dreams_are_on(kept):
    asked = convo("sum this up", "A long summary.")
    assert not dreams.noted_rating(asked, "A long summary.", False)  # nosec
    kept[dreams.SETTING] = "1"
    assert dreams.noted_rating(asked, "A long summary.", False,  # nosec
                               "way too long", now=at(3, 12))
    [moment] = dreams.gather(now=at(3, 20))
    assert (moment.kind, moment.why, moment.said) == (  # nosec B101
        "bad", "way too long", "sum this up")


def test_a_rating_taken_back_is_not_dreamt_about(kept):
    kept[dreams.SETTING] = "1"
    dreams.noted_rating(convo("hi"), "Hello!", True, now=at(3, 12))
    dreams.unrated("Hello!")
    assert dreams.gather(now=at(3, 20)) == []  # nosec B101


def test_ratings_come_first_and_the_newest_first(kept, monkeypatch):
    kept[dreams.SETTING] = "1"
    dreams.noted_rating(convo("a"), "one", True, now=at(3, 10))
    dreams.noted_rating(convo("b"), "two", False, now=at(3, 11))
    monkeypatch.setattr(dreams, "_conversations", lambda since: [
        (at(3, 12), convo("x", "Done.", "no, the other file"))])
    found = dreams.gather(now=at(3, 20))
    assert [m.kind for m in found] == ["bad", "good", "correction"]  # nosec


def test_only_a_like_or_dislike_is_worth_a_dream():
    fixed = dreams.Moment("correction", "no", "Done.")
    praised = dreams.Moment("praise", "perfect", "Done.")
    assert not dreams.worth([])  # nosec B101
    assert not dreams.worth([fixed] * 10 + [praised] * 10)  # nosec B101
    assert dreams.worth([dreams.Moment("bad", "a", "b")])  # nosec B101
    assert dreams.worth([fixed, dreams.Moment("good", "a", "b")])  # nosec


def test_what_is_sent_stays_inside_its_budget():
    many = [dreams.Moment("bad", "ask " * 60, "reply " * 60, "why")
            for _ in range(200)]
    sent, shown = dreams.messages(many, ["Keep replies short."])
    assert len(sent[1]["content"]) <= dreams.INPUT_CHARS + 200  # nosec B101
    assert 0 < len(shown) < len(many)  # nosec B101
    assert "- Keep replies short." in sent[1]["content"]  # nosec B101
    assert "tools" not in sent[0]  # nosec B101


def test_the_answer_becomes_clean_short_lessons():
    found = dreams.parse(
        "Here you go:\n- **Lead** with the answer.\n* Keep `diffs` small\n"
        "1. Lead with the answer.\n" + "".join(
            f"- lesson {i}\n" for i in range(20)))
    assert found[:2] == ["Lead with the answer.",  # nosec B101
                         "Keep diffs small"]
    assert len(found) == dreams.MOST_LESSONS  # nosec B101
    assert dreams.parse(dreams.NO_CHANGE) is None  # nosec B101


# --- Dreaming ----------------------------------------------------------------


def test_a_dream_keeps_the_lessons_and_learns_from_a_moment_once(kept):
    kept[dreams.SETTING] = "1"
    dreams.noted_rating(convo("notes"), "Five long sections.", False,
                        "too long", now=at(3, 12))
    model = Client("- Keep replies to one short paragraph.")
    done = dreams.dream(now=at(4, 3), client=model, model="m")
    assert done.called and not done.error  # nosec B101
    assert dreams.lessons() == [  # nosec B101
        "Keep replies to one short paragraph."]
    assert done.learned == dreams.lessons()  # nosec B101
    options = model.calls[0]["options"]
    assert options["num_predict"] == dreams.OUTPUT_TOKENS  # nosec B101
    assert "tools" not in model.calls[0]  # nosec B101

    # Nothing new since: no call at all.
    again = dreams.dream(now=at(5, 3), client=model, model="m")
    assert not again.called and len(model.calls) == 1  # nosec B101
    assert dreams.lessons() == done.after  # nosec B101


def test_no_change_keeps_the_lessons_as_they_are(kept):
    kept[dreams.SETTING] = "1"
    dreams.save_lessons(["Lead with the answer."])
    dreams.noted_rating(convo("x"), "y", True, now=at(3, 12))
    done = dreams.dream(now=at(4, 3), client=Client("No change."), model="m")
    assert done.called and not done.error  # nosec B101
    assert dreams.lessons() == ["Lead with the answer."]  # nosec B101
    assert done.summary() == "Dreamt, and nothing needed changing."  # nosec


def test_no_like_or_dislike_means_no_dream(kept, monkeypatch):
    kept[dreams.SETTING] = "1"
    monkeypatch.setattr(dreams, "_conversations", lambda since: [
        (at(3, 12), convo("x", "Done.", "no, the other file",
                          "Fixed.", "too long", "Shorter.", "perfect"))])
    model = Client("- unused")
    done = dreams.dream(now=at(4, 3), client=model, model="m")
    assert not done.called and not model.calls  # nosec B101
    assert "liked or disliked" in done.summary()  # nosec B101
    assert "last" not in dreams.state()  # nosec B101
    assert dreams.gather(now=at(4, 4)) == []  # nosec B101
    assert "rated" in dreams.status()  # nosec B101


def test_a_day_with_no_rating_is_left_out_of_a_later_dream(kept,
                                                         monkeypatch):
    kept[dreams.SETTING] = "1"
    monkeypatch.setattr(dreams, "_conversations", lambda since: [
        (at(3, 12), convo("x", "Done.", "no, the other file")),
        (at(4, 12), convo("y", "Done.", "too long"))])
    dreams.noted_rating(convo("notes"), "Five long sections.", False,
                        now=at(4, 13))
    found = dreams.gather(now=at(4, 20))
    assert [(m.kind, m.said) for m in found] == [  # nosec B101
        ("bad", "notes"), ("correction", "too long")]


def test_a_rating_brings_the_corrections_beside_it(kept, monkeypatch):
    kept[dreams.SETTING] = "1"
    monkeypatch.setattr(dreams, "_conversations", lambda since: [
        (at(3, 12), convo("x", "Done.", "no, the other file"))])
    dreams.noted_rating(convo("notes"), "Five long sections.", False,
                        "too long", now=at(3, 13))
    waiting = dreams.gather(now=at(3, 20))
    assert [m.kind for m in waiting] == ["bad", "correction"]  # nosec B101
    model = Client("- Check which file is meant first.")
    done = dreams.dream(now=at(4, 3), client=model, model="m")
    assert done.called and not done.error  # nosec B101
    sent = model.calls[0]["messages"][1]["content"]
    assert "Rated bad" in sent and "They corrected you" in sent  # nosec


def test_an_answer_with_no_lessons_changes_nothing(kept):
    kept[dreams.SETTING] = "1"
    dreams.save_lessons(["Lead with the answer."])
    dreams.noted_rating(convo("x"), "y", False, now=at(3, 12))
    done = dreams.dream(now=at(4, 3), client=Client("I am not sure."),
                        model="m")
    assert "no lessons" in done.error  # nosec B101
    assert dreams.lessons() == ["Lead with the answer."]  # nosec B101


def test_a_dream_stops_for_the_users_turn_and_waits(kept):
    kept[dreams.SETTING] = "1"
    dreams.noted_rating(convo("x"), "y", False, now=at(3, 12))

    class Busy(Client):
        def chat(self, **kwargs):
            dreams.cancel()
            yield from super().chat(**kwargs)

    done = dreams.dream(now=at(4, 3, 5), client=Busy("- a"), model="m",
                        night="2026-12-04")
    assert done.error == "cancelled" and not dreams.lessons()  # nosec B101
    assert dreams.state().get("day") != "2026-12-04"  # nosec B101
    assert not dreams.due(at(4, 3, 20))  # nosec B101
    assert dreams.due(at(4, 3, 40))  # nosec B101


# --- When --------------------------------------------------------------------


def test_a_dream_is_due_once_a_night_at_its_time(kept):
    assert not dreams.due(at(4, 3, 10))  # off  # nosec B101
    kept[dreams.SETTING] = "1"
    assert not dreams.due(at(4, 2, 50))  # nosec B101
    assert dreams.due(at(4, 3, 10))  # nosec B101
    assert not dreams.due(at(4, 9))  # long past: the next night  # nosec

    started = []

    class Thread:
        def __init__(self, target, kwargs, daemon):
            started.append(kwargs)

        def start(self):
            pass

    assert dreams.tick(at(4, 3, 10), start=Thread)  # nosec B101
    assert started == [{"now": at(4, 3, 10), "night": "2026-12-04"}]  # nosec
    dreams.dream(now=at(4, 3, 10), night="2026-12-04")
    assert not dreams.due(at(4, 4))  # nosec B101
    assert dreams.due(at(5, 3, 1))  # nosec B101


def test_a_dream_asked_for_leaves_the_nights_own_to_come(kept):
    kept[dreams.SETTING] = "1"
    dreams.dream(now=at(3, 14))
    assert dreams.due(at(4, 3, 10))  # nosec B101


def test_dream_at_takes_a_time_of_day(kept):
    assert dreams.dream_at() == dreams.DEFAULT_AT  # nosec B101
    assert dreams.set_dream_at("2:30am") == "02:30"  # nosec B101
    assert dreams.dream_at() == "02:30"  # nosec B101
    with pytest.raises(ValueError):
        dreams.set_dream_at("whenever")


# --- In every chat -----------------------------------------------------------


def test_lessons_reach_the_prompt_only_while_dreams_are_on(kept):
    dreams.save_lessons(["Lead with the answer.", "Keep diffs small."])
    assert dreams.prompt_block() == ""  # nosec B101
    kept[dreams.SETTING] = "1"
    block = dreams.prompt_block()
    assert "- Lead with the answer." in block  # nosec B101
    assert "- Keep diffs small." in block  # nosec B101


def test_the_prompt_block_is_kept_short(kept):
    kept[dreams.SETTING] = "1"
    dreams.save_lessons([f"lesson number {i} " + "x" * 150 for i in range(8)])
    block = dreams.prompt_block()
    assert len(block) < dreams.PROMPT_CHARS + 200  # nosec B101


def test_forget_clears_the_lessons_and_the_ratings(kept):
    kept[dreams.SETTING] = "1"
    dreams.save_lessons(["Lead with the answer."])
    dreams.noted_rating(convo("x"), "y", True, now=at(3, 12))
    dreams.forget()
    assert dreams.lessons() == []  # nosec B101
    assert dreams.gather(now=at(3, 20)) == []  # nosec B101
