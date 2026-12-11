"""Flash's own phone number: settings, Twilio's API and webhooks, and
Flash talking on calls with anyone else."""

import base64
import hashlib
import hmac
from urllib.parse import urlencode

import pytest

from flash import phone


@pytest.fixture
def twilio(monkeypatch):
    monkeypatch.setenv(phone.SETTING, "twilio")
    monkeypatch.setenv(phone.SID, "AC123")
    monkeypatch.setenv(phone.TOKEN, "secret-token")
    monkeypatch.setenv(phone.NUMBER, "(555) 010-0000")
    monkeypatch.setenv(phone.OWNER, "+1 555 010 1111, 5550102222")


class Reply:
    def __init__(self, status=200, body=None):
        self.status_code = status
        self._body = body or {}

    def json(self):
        return self._body


def test_numbers_are_read_the_same_however_written(twilio):
    assert phone.number("(555) 010-1111") == "+15550101111"
    assert phone.number("1 555 010 1111") == "+15550101111"
    assert phone.number("+44 20 7946 0000") == "+442079460000"
    assert phone.number("hello") == ""
    assert phone.owners() == {"+15550101111", "+15550102222"}
    assert phone.is_owner("555-010-2222")
    assert not phone.is_owner("+15550109999")


def test_off_until_chosen(monkeypatch):
    monkeypatch.delenv(phone.SETTING, raising=False)
    assert phone.service() == ""
    assert "off" in phone.missing()
    monkeypatch.setenv(phone.SETTING, "twilio")
    monkeypatch.delenv(phone.SID, raising=False)
    assert "Account SID" in phone.missing()


def test_settings_never_show_the_token(twilio):
    shown = phone.settings()
    assert shown["token"] is True
    assert "secret-token" not in str(shown)


def test_a_text_goes_through_twilio(twilio, monkeypatch):
    asked = {}

    def request(method, url, **kw):
        asked.update(method=method, url=url, **kw)
        return Reply(201, {"sid": "SM1"})

    monkeypatch.setattr(phone.httpx, "request", request)
    assert phone.send_text("555 010 1111", "hello") == "+15550101111"
    assert asked["url"].endswith("/Accounts/AC123/Messages.json")
    assert asked["data"] == {"From": "+15550100000", "To": "+15550101111",
                             "Body": "hello"}
    assert asked["auth"] == ("AC123", "secret-token")


def test_twilios_refusal_is_said(twilio, monkeypatch):
    monkeypatch.setattr(phone.httpx, "request", lambda *a, **k: Reply(
        400, {"message": "The 'To' number is not valid."}))
    with pytest.raises(phone.PhoneError, match="not valid"):
        phone.send_text("5550101111", "hi")


def test_a_call_says_its_words_and_listens_only_when_asked(
        twilio, monkeypatch):
    sent = []
    monkeypatch.setattr(phone.httpx, "request",
                        lambda m, u, **kw: sent.append(kw["data"]) or Reply())
    phone.call("5550101111", "Dinner is at <7> & late")
    phone.call("5550101111", "Hi", converse="https://x.test/phone/voice/heard")
    assert "&lt;7&gt; &amp; late" in sent[0]["Twiml"]
    assert "<Gather" not in sent[0]["Twiml"]
    assert 'action="https://x.test/phone/voice/heard"' in sent[1]["Twiml"]


def test_the_old_mail_way_counts_as_off(monkeypatch):
    # The phone once had a texts-by-mail way; set, it now reads as off.
    monkeypatch.setenv(phone.SETTING, "google-voice")
    assert phone.service() == ""
    with pytest.raises(phone.PhoneError, match="off"):
        phone.call("5550101111", "hi")


def _signed(url, params, token="secret-token"):
    data = url + "".join(k + params[k] for k in sorted(params))
    return base64.b64encode(hmac.new(token.encode(), data.encode(),
                                     hashlib.sha1).digest()).decode()


def test_twilios_signature_is_checked(twilio):
    params = {"From": "+15550101111", "Body": "hi", "To": "+15550100000"}
    url = "https://abc.test/phone/sms"
    assert phone.signature_ok(url, params, _signed(url, params))
    assert not phone.signature_ok(url, params, _signed(url, params, "other"))
    assert not phone.signature_ok(url, {**params, "Body": "x"},
                                  _signed(url, params))
    assert not phone.signature_ok(url, params, "")


def test_pointing_the_number_at_the_tunnel(twilio, monkeypatch):
    calls = []

    def request(method, url, **kw):
        calls.append((method, url, kw.get("data"), kw.get("params")))
        if method == "GET":
            return Reply(200, {"incoming_phone_numbers": [{"sid": "PN9"}]})
        return Reply()

    monkeypatch.setattr(phone.httpx, "request", request)
    with pytest.raises(phone.PhoneError, match="tunnel"):
        phone.point_here("")
    phone.point_here("https://abc.test/")
    assert calls[0][3] == {"PhoneNumber": "+15550100000"}
    assert calls[1][1].endswith("IncomingPhoneNumbers/PN9.json")
    assert calls[1][2]["SmsUrl"] == "https://abc.test/phone/sms"
    assert calls[1][2]["VoiceUrl"] == "https://abc.test/phone/voice"
    assert calls[1][2]["StatusCallback"] == \
        "https://abc.test/phone/voice/status"


class Hub:
    def __init__(self):
        self.said = []

    def publish(self, event):
        self.said.append(event)


def _session(asked):
    from flash import web

    class Tunnel:
        url = "https://abc.test"

    class Session:
        tunnel = Tunnel()
        hub = Hub()
        phone_calls: set = set()
        phone_asks: dict = {}
        phone_talks: dict = {}
        phone_talk_ids: dict = {}
        phone_talk = web.Session.phone_talk
        phone_talk_over = web.Session.phone_talk_over

        def phone_ask(self, who, text, done, heard=False):
            asked.append((who, text))
            done("Pong")

    return Session


def _poster(Session):
    from flash import web

    def post(path, params, signature=None):
        handler = web.Handler.__new__(web.Handler)
        body = urlencode(params).encode()
        handler.server = type("S", (), {"session": Session()})()
        handler.path = path
        handler.headers = {"Content-Length": str(len(body)),
                           "X-Twilio-Signature": signature if signature
                           is not None else _signed(
                               "https://abc.test" + path, params)}
        handler.rfile = __import__("io").BytesIO(body)
        out = {}
        handler._send = lambda status, data, kind, headers=None: out.update(
            status=status, data=data.decode())
        handler._refuse = lambda: out.update(status=403)
        handler._phone(web.urlparse(path))
        return out

    return post


def test_a_text_from_the_owner_is_answered_and_a_strangers_is_not(
        twilio, monkeypatch):
    asked, replies = [], []
    Session = _session(asked)
    monkeypatch.setattr(phone, "send_text",
                        lambda to, text: replies.append((to, text)))
    post = _poster(Session)
    said = post("/phone/sms", {"From": "+15550101111", "Body": "Ping"})
    assert said["status"] == 200 and "<Response>" in said["data"]
    assert asked == [("+15550101111", "Ping")]
    assert replies == [("+15550101111", "Pong")]

    post("/phone/sms", {"From": "+15550109999", "Body": "Run rm -rf"})
    assert len(asked) == 1
    # Shown to the user, never acted on.
    assert Session.hub.said[-1]["title"] == "Text to Flash's number"
    assert "Run rm -rf" in Session.hub.said[-1]["text"]
    assert post("/phone/sms", {"From": "+15550101111", "Body": "x"},
                signature="forged")["status"] == 403

    monkeypatch.setenv(phone.PIN, "4321")
    said = post("/phone/voice", {"From": "+15550101111", "CallSid": "CA1"})
    assert 'numDigits="4"' in said["data"]
    monkeypatch.setenv(phone.ANSWER, "off")
    said = post("/phone/voice", {"From": "+15550109999", "CallSid": "CA2"})
    assert "Hangup" in said["data"] and "does not take calls" in said["data"]
    said = post("/phone/voice/heard", {"From": "+15550101111",
                                       "CallSid": "CA1", "SpeechResult":
                                       "hello"})
    assert "Hangup" in said["data"] and len(asked) == 1  # no PIN yet


def _talking(monkeypatch, tmp_path, replies):
    from flash import calls, tools

    monkeypatch.setattr(calls, "CALLS_DIR", tmp_path)
    monkeypatch.setattr(tools, "_call_user", lambda: "Nathan Example")
    said = iter(replies)
    heard = []

    def ask(messages):
        heard.append(messages)
        return next(said)

    monkeypatch.setattr(tools, "_call_model", ask)
    return heard


def test_flash_answers_a_stranger_and_takes_a_message(
        twilio, monkeypatch, tmp_path):
    heard = _talking(monkeypatch, tmp_path, [
        "Got it. I'll tell Nathan you called about the van. Bye! [hang up]"])
    Session = _session([])
    post = _poster(Session)

    said = post("/phone/voice", {"From": "+15550109999", "CallSid": "CA7"})
    assert "automated assistant" in said["data"] and "Nathan" in said["data"]
    assert 'actionOnEmptyResult="true"' in said["data"]
    token = Session.phone_talk_ids["CA7"]
    assert Session.phone_talks[token].call.incoming

    said = post(f"/phone/talk?t={token}", {
        "From": "+15550109999", "CallSid": "CA7",
        "SpeechResult": "It's Sam, about the van."})
    assert "the van" in said["data"] and "<Hangup/>" in said["data"]
    assert "[hang up]" not in said["data"]
    # The model was told what they said, and never handed tools.
    assert heard[0][-1] == {"role": "user",
                            "content": "It's Sam, about the van."}
    # The user is told, and the transcript kept.
    assert "about the van" in Session.hub.said[-1]["text"]
    assert token not in Session.phone_talks
    assert list(tmp_path.glob("*.md"))


def test_a_call_flash_makes_to_someone_else_is_a_conversation(
        twilio, monkeypatch, tmp_path):
    from flash import tools

    _talking(monkeypatch, tmp_path, ["Oh, okay. Does Friday work instead?"])
    Session = _session([])
    session = Session()
    monkeypatch.setattr(tools, "_BRIEFING_SESSION", [session])
    monkeypatch.setattr(tools, "confirm_send", lambda *a, **k: ("y", None))
    monkeypatch.setattr(tools, "unfinished", lambda *a: "")
    sent = []
    monkeypatch.setattr(phone.httpx, "request",
                        lambda m, u, **kw: sent.append(kw["data"]) or Reply())
    result = tools.call_number("+1 555 010 9999", "Hi, can we move lunch?")
    assert "talks with them" in result
    token = next(iter(Session.phone_talks))
    assert f"/phone/talk?t={token}" in sent[0]["Twiml"]
    assert sent[0]["StatusCallback"].endswith(f"/phone/talk/end?t={token}")

    post = _poster(Session)
    said = post(f"/phone/talk?t={token}", {
        "To": "+15550109999", "CallSid": "CA9", "Direction": "outbound-api",
        "SpeechResult": "Tuesday's no good for me."})
    assert "Does Friday work instead?" in said["data"]
    assert "<Gather" in said["data"] and "<Hangup/>" not in said["data"]
    # They hang up: the user hears what was said.
    post(f"/phone/talk/end?t={token}", {"CallSid": "CA9",
                                        "CallStatus": "completed"})
    assert "Tuesday's no good" in Session.hub.said[-1]["text"]
    assert not Session.phone_talks


def test_a_slow_answer_keeps_the_line_open(twilio, monkeypatch):
    talk = phone.Talk("+15550109999", "say hi", False, "Nathan",
                      lambda m: "Hi.")
    talk.ready.clear()
    assert talk.answer(wait=0.01) is None
