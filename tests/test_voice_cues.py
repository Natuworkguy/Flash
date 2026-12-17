"""A spoken reply's voice cues ("[warm]", "[laugh]") are for the voice:
said, never shown. Devices, extensions, notifications and exports get
the reply without them; the voice still says it the way it was meant."""

import json

import pytest

from flash import extensions, humanvoice, progress, voice, web
from tests.test_web import request, server  # noqa: F401  (the fixture)

WATCH = "FlashDevice/1.0 watchOS"
ROBOT = "FlashDevice/1.0 FlashBot/0.1"


@pytest.fixture
def bot_installed(monkeypatch):
    monkeypatch.setattr(extensions, "find",
                        lambda name: object() if name == "bot" else None)


def _device(srv, agent=WATCH, ext=""):
    key = srv.session.access.sign_in("10.0.4.46", agent, agent.split()[-1],
                                     ext)
    return {"X-Flash-Device": key, "User-Agent": agent}


class TestStrip:
    def test_a_cue_written_with_spaces_is_a_cue_too(self):
        assert humanvoice.strip("[ warm ] Hi. [Laugh ]That's it.") == (
            "Hi. That's it.")
        assert humanvoice.pieces("[ happy ] Yes!") == (
            "happy", [("say", "Yes!")])

    def test_brackets_that_are_not_cues_stay(self):
        text = "See [the docs](x) and [1], or [warmth]."
        assert humanvoice.strip(text) == text

    def test_a_device_keeps_only_its_own_cues(self, bot_installed):
        reply = "[warm] Oh! [bot:love] Hi."
        assert humanvoice.strip(reply, keep="bot") == "Oh! [bot:love] Hi."
        assert humanvoice.strip(reply) == "Oh! Hi."


class TestStreaming:
    def stream(self, pieces, keep=""):
        shown = humanvoice.Uncued(keep)
        return "".join(shown.feed(p) for p in pieces) + shown.flush()

    def test_a_cue_cut_between_tokens_never_shows(self):
        pieces = ["[", "wa", "rm] He", "llo. *lau", "ghs* Ok [ ha", "ppy ]",
                  " yes."]
        out = []
        shown = humanvoice.Uncued()
        for piece in pieces:
            out.append(shown.feed(piece))
            assert "[" not in "".join(out) and "*" not in "".join(out)
        assert "".join(out) + shown.flush() == "Hello.  Ok yes."

    def test_what_looks_like_a_start_is_let_go_once_it_is_not(self):
        pieces = ["**Bo", "ld** and [Do", "cs](x) and [1", "] (see", ")"]
        assert self.stream(pieces) == "**Bold** and [Docs](x) and [1] (see)"

    def test_the_robot_still_gets_its_face_cues(self, bot_installed):
        assert self.stream(["[warm] Hi [bo", "t:love] there"],
                           keep="bot") == "Hi [bot:love] there"


class TestSentToADevice:
    def test_replies_in_what_a_device_is_sent_lose_their_cues(self):
        sent = humanvoice.uncued({"chats": [{
            "partial": "[ curious ] Hmm",
            "log": [{"type": "assistant", "text": "[sad] Oh no."},
                    {"type": "user", "text": "say [warm]"}],
        }]})
        chat = sent["chats"][0]
        assert chat["partial"] == "Hmm"
        assert chat["log"][0]["text"] == "Oh no."
        assert chat["log"][1]["text"] == "say [warm]"  # the user's own

    def test_a_token_stream_for_a_device(self):
        streams: dict = {}
        got = [web._for_device({"type": "token", "chat": "c", "text": t},
                               streams, "")
               for t in ["[wa", "rm] Hi", " there"]]
        assert got[0] is None
        assert [g["text"] for g in got[1:]] == ["Hi", " there"]
        end = web._for_device({"type": "assistant", "chat": "c",
                               "text": "[warm] Hi there"}, streams, "")
        assert end["text"] == "Hi there" and "c" not in streams

    def test_state_for_a_device_and_for_a_page(self, server):  # noqa: F811
        chat = server.session.new_chat()
        chat.log.append({"type": "assistant", "text": "[ warm ] Hi there."})
        chat.partial = "[laugh] Still going"
        page = json.loads(request(server, "GET", "/api/state")[1])
        status, body = request(server, "GET", "/api/state",
                               headers=_device(server), token=False)
        assert status == 200
        seen = {c["id"]: c for c in json.loads(body)["chats"]}[chat.id]
        assert seen["log"][-1]["text"] == "Hi there."
        assert seen["partial"] == "Still going"
        # The page hides them itself, and says the reply with them.
        mine = {c["id"]: c for c in page["chats"]}[chat.id]
        assert mine["log"][-1]["text"] == "[ warm ] Hi there."


class TestSaidAsMeant:
    def test_cues_go_back_into_what_a_device_reads_out(self):
        reply = "[warm] Hi Nathan! [happy] We won. [laugh] Really."
        assert humanvoice.recue("We won.", [reply]) == "[happy] We won."
        assert humanvoice.recue("**Hi** Nathan!", ["x", reply]) == (
            "[warm] **Hi** Nathan!")
        assert humanvoice.recue("Something else", [reply]) == (
            "Something else")
        assert humanvoice.recue("[sad] We won.", [reply]) == "[sad] We won."

    def test_a_device_asking_for_a_line_gets_it_said_with_feeling(
        self, server, monkeypatch,  # noqa: F811
    ):
        said = []
        monkeypatch.setattr(voice, "synthesize",
                            lambda text, **_: (said.append(text)
                                               or (b"RIFF", "")))
        chat = server.session.new_chat()
        chat.log.append({"type": "assistant",
                         "text": "[excited] It works! [warm] Thanks."})
        status, _ = request(server, "POST", "/api/voice/say",
                            {"text": "It works!"},
                            headers=_device(server, ROBOT, "bot"),
                            token=False)
        assert status == 200
        assert said[-1] == "[excited] It works!"
        # The page sends its lines with their cues: as they are.
        request(server, "POST", "/api/voice/say", {"text": "It works!"})
        assert said[-1] == "It works!"


class TestShownElsewhere:
    def test_a_turn_ends_with_what_was_shown_of_it(self, monkeypatch):
        seen = []
        monkeypatch.setattr(progress, "_queue_event",
                            lambda event, payload: seen.append(payload))
        monkeypatch.setattr(progress, "_subscribers", lambda event: [1])
        progress.begin("web", request="hi")
        progress.end(True, summary="[ warm ]\nHey there [laugh] friend.")
        assert seen[-1]["summary"] == "Hey there friend."

    def test_notifications_leave_them_out(self):
        hub = web.Hub()
        hub.note("reply", "[warm] Flash", "[happy] All done.")
        assert hub.notes[-1]["title"] == "Flash"
        assert hub.notes[-1]["text"] == "All done."

    def test_a_chat_saved_as_markdown_leaves_them_out(self):
        chat = web.Chat(id="c1", title="Hi")
        chat.log = [{"type": "user", "text": "hi"},
                    {"type": "assistant", "text": "[warm] Hello there."}]
        assert "[warm]" not in web.chat_markdown(chat)
        assert "Hello there." in web.chat_markdown(chat)
