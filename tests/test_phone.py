"""Flash's own phone number: settings, Twilio's API and webhooks, and
Google Voice through the mail."""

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


def test_calls_need_twilio(monkeypatch):
    monkeypatch.setenv(phone.SETTING, "google-voice")
    with pytest.raises(phone.PhoneError, match="Twilio"):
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


GV_MAIL = {
    "uid": "7", "account": "flash@example.com",
    "from": "(555) 010-1111 <15550100000.15550101111.abc@txt.voice.google"
            ".com>",
    "preview": "Are you there?\n\nTo respond to this text message, reply to "
               "this email or visit Google Voice.",
    "date": "today",
}


def test_google_voice_texts_come_through_the_mail(monkeypatch, tmp_path):
    from flash import mail

    monkeypatch.setenv(phone.SETTING, "google-voice")
    monkeypatch.setenv(phone.NUMBER, "5550100000")
    monkeypatch.setenv(phone.OWNER, "5550101111")
    monkeypatch.setattr(phone, "SEEN_FILE", tmp_path / "seen.json")
    monkeypatch.setattr(mail, "inbox", lambda **kw: [dict(GV_MAIL)])
    assert phone.texts() == [{"who": "+15550101111", "way": "in",
                              "text": "Are you there?", "at": "today"}]

    sent = []
    monkeypatch.setattr(mail, "read", lambda uid, account="": {
        "uid": uid, "account": account, "from": GV_MAIL["from"],
        "subject": "New text message", "message_id": "<m@x>"})
    monkeypatch.setattr(mail, "compose",
                        lambda body, reply_to: (body, reply_to))
    monkeypatch.setattr(mail, "send", lambda message: sent.append(message))
    assert phone.send_text("555-010-1111", "Yes") == "+15550101111"
    assert sent[0][0] == "Yes" and sent[0][1]["uid"] == "7"
    with pytest.raises(phone.PhoneError, match="texted first"):
        phone.send_text("5550109999", "Hi")

    heard = []
    phone.gv_look(lambda who, text: heard.append((who, text)), first=True)
    assert heard == []  # what was there already starts nothing
    monkeypatch.setattr(mail, "inbox", lambda **kw: [
        dict(GV_MAIL), {**GV_MAIL, "uid": "8", "preview": "Call me"},
        {**GV_MAIL, "uid": "9", "from": "x <1.15550109999.z@"
         "txt.voice.google.com>", "preview": "Stranger"}])
    phone.gv_look(lambda who, text: heard.append((who, text)), first=False)
    assert heard == [("+15550101111", "Call me")]


def test_a_text_from_the_owner_is_answered_and_a_strangers_is_not(
        twilio, monkeypatch):
    from flash import web

    asked, replies = [], []

    class Tunnel:
        url = "https://abc.test"

    class Session:
        tunnel = Tunnel()
        phone_calls: set = set()
        phone_asks: dict = {}

        def phone_ask(self, who, text, done, heard=False):
            asked.append((who, text))
            done("Pong")

    monkeypatch.setattr(phone, "send_text",
                        lambda to, text: replies.append((to, text)))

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

    said = post("/phone/sms", {"From": "+15550101111", "Body": "Ping"})
    assert said["status"] == 200 and "<Response>" in said["data"]
    assert asked == [("+15550101111", "Ping")]
    assert replies == [("+15550101111", "Pong")]

    post("/phone/sms", {"From": "+15550109999", "Body": "Run rm -rf"})
    assert len(asked) == 1
    assert post("/phone/sms", {"From": "+15550101111", "Body": "x"},
                signature="forged")["status"] == 403

    monkeypatch.setenv(phone.PIN, "4321")
    said = post("/phone/voice", {"From": "+15550101111", "CallSid": "CA1"})
    assert 'numDigits="4"' in said["data"]
    said = post("/phone/voice", {"From": "+15550109999", "CallSid": "CA2"})
    assert "Hangup" in said["data"]
    said = post("/phone/voice/heard", {"From": "+15550101111",
                                       "CallSid": "CA1", "SpeechResult":
                                       "hello"})
    assert "Hangup" in said["data"] and len(asked) == 1  # no PIN yet
