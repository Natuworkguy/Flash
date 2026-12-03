# pylint: disable=C0114,C0115,C0116

import array

import pytest

from flash import ai, meeting, voice, web, workspace


def _pcm(seconds: float) -> bytes:
    return array.array(
        "h", [500] * int(seconds * voice.SAMPLE_RATE)
    ).tobytes()


class _Hearing:
    """Hears a new stretch of speech for every second fed to it, the
    last one still being heard, and changes its mind about it once."""

    said = ["hello everyone", "let's ship friday", "Sam writes the notes"]

    def __init__(self):
        self.fed = 0
        self.closed = False

    def feed(self, pcm):
        self.fed += len(pcm) // 2

    def pieces(self):
        if not self.fed:
            return []
        heard = self.said[:self.fed // voice.SAMPLE_RATE + 1]
        if self.fed < voice.SAMPLE_RATE // 2:
            heard = ["hello every"]
        return heard

    def ended(self):
        return self.said[:self.fed // voice.SAMPLE_RATE + 1]

    def close(self):
        self.closed = True


@pytest.fixture
def ready(monkeypatch):
    made = []

    def hearing(live=True):
        made.append(_Hearing())
        return made[-1], ""

    monkeypatch.setattr(voice, "listening_missing", lambda: [])
    monkeypatch.setattr(voice, "listening_installed", lambda name: True)
    monkeypatch.setattr(voice, "_hearing", hearing)
    return made


def post(session, step, **body):
    return web._meeting_post(session, f"/api/meeting/{step}", body)


def test_a_meeting_is_written_down_as_it_is_said(ready):
    session = web.Session()
    started = post(session, "start")

    first = post(session, "hear", id=started["id"], data="", count=0)
    assert first["lines"] == []  # nosec B101

    import base64

    def hear(seconds, count):
        return post(session, "hear", id=started["id"], count=count,
                    data=base64.b64encode(_pcm(seconds)).decode())

    got = hear(0.2, 0)
    assert got["lines"] == [{"at": 0.0, "text": "hello every"}]  # nosec
    got = hear(1.0, 1)
    # The line still being heard is sent again, now it reads better.
    assert got["from"] == 0  # nosec B101
    assert [line["text"] for line in got["lines"]] == [  # nosec B101
        "hello everyone", "let's ship friday",
    ]
    assert got["lines"][1]["at"] == pytest.approx(1.0, abs=0.11)  # nosec
    assert got["seconds"] == pytest.approx(1.2)  # nosec B101


def test_ending_it_starts_the_write_up(ready, monkeypatch):
    session = web.Session()
    sent = []
    monkeypatch.setattr(session, "send",
                        lambda chat, text, files=None: sent.append(
                            (chat.id, text, files)))
    started = post(session, "start")
    import base64
    post(session, "hear", id=started["id"], count=0,
         data=base64.b64encode(_pcm(2.5)).decode())

    ended = post(session, "stop", id=started["id"])

    chat_id, text, files = sent[0]
    assert chat_id == ended["chat"] and text == ""  # nosec B101
    info = workspace.upload_info(files[0])
    assert info["meeting"]["seconds"] == 2  # nosec B101
    assert info["name"].startswith("Meeting ")  # nosec B101
    # The model is asked for the write-up, the transcript in hand.
    said, _ = web.outgoing(ai, "", [{"id": files[0]}])
    assert said.startswith(meeting.PROMPT)  # nosec B101
    assert "[0:00] hello everyone" in said  # nosec B101
    assert "[2:00]" not in said and "Sam writes the notes" in said  # nosec
    # And kept for good, besides.
    kept = list(meeting.folder().glob("*.md"))
    assert len(kept) == 1 and "let's ship friday" in kept[0].read_text(
            encoding="utf-8")
    with pytest.raises(ValueError, match="not being recorded"):
        post(session, "hear", id=started["id"], data="", count=0)


def test_a_long_meeting_is_read_from_its_file(ready, monkeypatch, tmp_path):
    monkeypatch.setattr(meeting, "INLINE_CHARS", 50)
    path = tmp_path / "Meeting.md"
    path.write_text("[0:00] " + "words " * 40 + "\n", encoding="utf-8")

    said = meeting.note({"path": str(path)})

    assert str(path) in said and "read tool" in said  # nosec B101
    assert "words words" not in said  # nosec B101


def test_nothing_heard_keeps_nothing(ready, monkeypatch):
    session = web.Session()
    monkeypatch.setattr(_Hearing, "said", [""])
    started = post(session, "start")

    with pytest.raises(ValueError, match="Nothing was heard"):
        post(session, "stop", id=started["id"])


def test_discarding_keeps_nothing(ready):
    session = web.Session()
    started = post(session, "start")
    import base64
    found = session.meetings.get(started["id"])
    found._saved = -1e9
    post(session, "hear", id=started["id"], count=0,
         data=base64.b64encode(_pcm(0.5)).decode())
    assert list(meeting.folder().glob("*.md"))  # nosec B101  (saved)

    post(session, "discard", id=started["id"])

    assert not list(meeting.folder().glob("*.md"))  # nosec B101
    assert ready[0].closed  # nosec B101


def test_it_says_what_it_needs_first(monkeypatch):
    monkeypatch.setattr(voice, "listening_missing", lambda: ["vosk"])
    with pytest.raises(ValueError, match="needs vosk"):
        post(web.Session(), "start")

    monkeypatch.setattr(voice, "listening_missing", lambda: [])
    monkeypatch.setattr(voice, "listening_installed", lambda name: False)
    with pytest.raises(ValueError, match="listening model"):
        post(web.Session(), "start")


def test_a_meeting_has_a_longest(ready, monkeypatch):
    monkeypatch.setattr(meeting, "LONGEST_SECONDS", 1)
    session = web.Session()
    started = post(session, "start")
    import base64
    data = base64.b64encode(_pcm(1.0)).decode()
    post(session, "hear", id=started["id"], count=0, data=data)

    with pytest.raises(ValueError, match="at most"):
        post(session, "hear", id=started["id"], count=0, data=data)


def test_clock():
    assert meeting.clock(0) == "0:00"  # nosec B101
    assert meeting.clock(754) == "12:34"  # nosec B101
    assert meeting.clock(3725) == "1:02:05"  # nosec B101


def test_it_works_along_when_spoken_to(ready, monkeypatch):
    import base64

    monkeypatch.setattr(_Hearing, "said", [
        "okay let's look at the dates",
        "flash put the launch dates in a sheet",
        "we need a flash drive for the demo",
        "and that's it",
    ])
    session = web.Session()
    sent = []
    monkeypatch.setattr(session, "send", lambda chat, text,
                        **kw: sent.append((chat.id, text, kw)))
    started = post(session, "start", notes=False)
    assert started["chat"] in session.chats  # nosec B101
    assert session.chats[started["chat"]].title.startswith("Meeting, ")  # nosec

    for count in range(4):
        post(session, "hear", id=started["id"], count=count,
             data=base64.b64encode(_pcm(1.0)).decode())
    # Asked once, in the meeting's chat, when the sentence was done; the
    # flash drive was not asked of anyone.
    asks = [text for _, text, _ in sent]
    assert asks == [
        meeting.ASKED.format(ask="put the launch dates in a sheet")
    ]  # nosec
    assert sent[0][0] == started["chat"]  # nosec B101
    # A turn in that chat is told the meeting is going on, and what was said.
    live = session.meetings.in_chat(started["chat"])
    assert "flash put the launch dates" in live.context()  # nosec B101
    assert "happening now" in live.context()  # nosec B101

    post(session, "stop", id=started["id"])
    # The write-up goes to the same chat.
    assert sent[-1][0] == started["chat"] and sent[-1][2]["files"]  # nosec
    assert session.meetings.in_chat(started["chat"]) is None  # nosec B101


def test_live_notes_come_every_so_often(ready, monkeypatch):
    session = web.Session()
    started = post(session, "start", notes=True)
    live = session.meetings.get(started["id"])
    monkeypatch.setattr(live, "words", lambda: 200)
    live._noted_at -= meeting.NOTES_SECONDS + 1  # pylint: disable=W0212
    live._noted_words = 0  # pylint: disable=W0212
    assert live.notes_due()  # nosec B101
    assert not live.notes_due()  # nosec B101  (just brought up to date)
    post(session, "notes", id=started["id"], on=False)
    live._noted_at -= meeting.NOTES_SECONDS + 1  # pylint: disable=W0212
    monkeypatch.setattr(live, "words", lambda: 900)
    assert not live.notes_due()  # nosec B101


def test_past_meetings_are_found_by_what_they_said():
    folder = meeting.folder()
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "2026-11-10 09.00 aaa.md").write_text(
        "# Meeting, November 10, 09:00\n\n12 minutes, written down as it was "
        "said by the listening model on this computer.\n\n"
        "[0:00] morning all\n[3:10] we settled the pricing at nine dollars\n",
        encoding="utf-8")
    (folder / "2026-11-11 09.00 bbb.md").write_text(
        "# Meeting, November 11, 09:00\n\n5 minutes, written down as it was "
        "said by the listening model on this computer.\n\n"
        "[0:00] hiring plan\n", encoding="utf-8")
    newest = meeting.past()
    assert [m["title"] for m in newest] == ["Meeting, November 11, 09:00",
                                            "Meeting, November 10, 09:00"]  # nosec
    found = meeting.past("pricing")
    assert len(found) == 1 and found[0]["length"] == "12 minutes"  # nosec B101
    assert found[0]["matches"] == ["[3:10] we settled the pricing at nine "
                                   "dollars"]  # nosec B101
    from flash import tools

    assert "pricing at nine dollars" in tools.FUNCTIONS["meetings"](
        query="pricing"
    )  # nosec B101
