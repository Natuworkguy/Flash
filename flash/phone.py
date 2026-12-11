"""Flash's own phone number: texts and calls, in and out.

A number on the user's own Twilio account, off until FLASH_PHONE is
"twilio" (in ~/.flash.env, or Settings, Connectors, Phone).
TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN and FLASH_PHONE_NUMBER say which.
Texts and calls go out through Twilio's REST API; texts and calls coming
in reach Flash at /phone/sms and /phone/voice..., through a tunnel
(tunnel.py), with Twilio's signature checked on every one. point_here()
tells Twilio to send them to the tunnel's address.

FLASH_PHONE_OWNER lists the user's own numbers. Only a text from one of
them is answered by Flash as a message from the user; anyone else's is
shown to the user, never acted on. A call from one of them reaches Flash
itself only after FLASH_PHONE_PIN is keyed in, since a caller's number is
easy to fake. Anyone else who calls gets Flash as an assistant that takes
a message (Talk, unless FLASH_PHONE_ANSWER is "off"), and so does anyone
Flash calls: it talks with them, with no tools, the way it does on its
calls through the Mac (calls.py), and the user is told what was said.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re
import threading
from collections.abc import Callable
from typing import Any, Optional
from xml.sax.saxutils import escape, quoteattr

import httpx

SETTING = "FLASH_PHONE"
SERVICES = ("twilio",)
SID = "TWILIO_ACCOUNT_SID"
TOKEN = "TWILIO_AUTH_TOKEN"  # nosec B105 -- the setting's name
NUMBER = "FLASH_PHONE_NUMBER"
OWNER = "FLASH_PHONE_OWNER"
PIN = "FLASH_PHONE_PIN"
ANSWER = "FLASH_PHONE_ANSWER"
API = "https://api.twilio.com/2010-04-01"
TIMEOUT = 30
TEXT_CHARS = 1500
# Most turns on one call with someone else, and how long Flash waits
# for its own words before the line hears a pause.
TALK_TURNS = 40
TALK_WAIT = 8.0


class PhoneError(Exception):
    """Why a text or call could not be made, said for the user."""


# Settings -----------------------------------------------------------------


def service() -> str:
    """"twilio", or "" while it is off (an old "google-voice" too)."""

    chosen = os.environ.get(SETTING, "").strip().lower()
    return chosen if chosen in SERVICES else ""


def number(text: Any) -> str:
    """TEXT as a phone number, +<country><number>: a ten-digit one is
    taken to be North American. "" if it is not one."""

    raw = str(text or "").strip()
    digits = re.sub(r"\D", "", raw)
    if not 7 <= len(digits) <= 15:
        return ""
    if raw.startswith("+"):
        return "+" + digits
    if len(digits) == 10:
        return "+1" + digits
    if len(digits) == 11 and digits.startswith("1"):
        return "+" + digits
    return "+" + digits


def owners() -> set[str]:
    return {n for n in (number(part) for part in re.split(
        r"[,;\n]+", os.environ.get(OWNER, ""))) if n}


def is_owner(who: Any) -> bool:
    found = number(who)
    return bool(found) and found in owners()


def own_number() -> str:
    return number(os.environ.get(NUMBER, ""))


def settings() -> dict:
    """What Settings shows: never the token itself, only whether it is
    set."""

    return {
        "service": service(),
        "sid": os.environ.get(SID, ""),
        "token": bool(os.environ.get(TOKEN, "")),
        "number": own_number(),
        "owners": sorted(owners()),
        "pin": bool(os.environ.get(PIN, "")),
        "answer": answers_others(),
    }


def answers_others() -> bool:
    """Whether Flash answers calls from numbers not the user's own, and
    takes a message."""

    return os.environ.get(ANSWER, "").strip().lower() not in (
        "off", "0", "no", "false")


def missing() -> str:
    """What still has to be set for the chosen way to work, "" if
    nothing."""

    if not service():
        return "Flash's phone is off. Turn it on in Settings, Connectors, "\
            "Phone."
    gaps = [label for label, name in (
        ("the Account SID", SID), ("the Auth Token", TOKEN),
        ("Flash's number", NUMBER)) if not os.environ.get(name)]
    if gaps:
        return "Add " + ", ".join(gaps) + " in Settings, Connectors, Phone."
    return ""


# Twilio -------------------------------------------------------------------


def _twilio(method: str, path: str, data: Optional[dict] = None,
            params: Optional[dict] = None) -> dict:
    gap = missing()
    if gap:
        raise PhoneError(gap)
    sid = os.environ[SID].strip()
    try:
        reply = httpx.request(
            method, f"{API}/Accounts/{sid}/{path}", data=data,
            params=params, auth=(sid, os.environ[TOKEN].strip()),
            timeout=TIMEOUT,
        )
    except httpx.HTTPError as exc:
        raise PhoneError(f"Twilio could not be reached: {exc}") from None
    try:
        body = reply.json()
    except ValueError:
        body = {}
    if reply.status_code >= 400:
        said = body.get("message") if isinstance(body, dict) else ""
        raise PhoneError(f"Twilio said no: {said or reply.status_code}")
    return body if isinstance(body, dict) else {}


def twiml(*parts: str) -> str:
    return ('<?xml version="1.0" encoding="UTF-8"?><Response>'
            + "".join(parts) + "</Response>")


def say(text: str) -> str:
    return f"<Say>{escape(str(text or '')[:TEXT_CHARS])}</Say>"


def listen(action: str, prompt: str = "", digits: int = 0,
           empty: bool = False) -> str:
    """A Gather: what is said next (or DIGITS keyed in) goes to ACTION;
    with EMPTY, so does saying nothing."""

    how = (f'input="dtmf" numDigits="{digits}"' if digits
           else 'input="speech" speechTimeout="auto"')
    if empty:
        how += ' actionOnEmptyResult="true"'
    inner = say(prompt) if prompt else ""
    return (f"<Gather {how} action={quoteattr(action)} method=\"POST\">"
            f"{inner}</Gather>")


def signature_ok(url: str, params: dict, given: str) -> bool:
    """Whether GIVEN, the X-Twilio-Signature header, is Twilio's for a
    POST of PARAMS to URL: HMAC-SHA1 with the auth token."""

    token = os.environ.get(TOKEN, "").strip()
    if not token or not given:
        return False
    signed = url + "".join(k + str(params[k]) for k in sorted(params))
    wanted = base64.b64encode(hmac.new(
        token.encode(), signed.encode("utf-8"), hashlib.sha1).digest())
    return hmac.compare_digest(wanted.decode(), given.strip())


def point_here(base: str) -> str:
    """Have Twilio send Flash's number's texts and calls to BASE, the
    tunnel's address. What was set."""

    base = base.rstrip("/")
    if not base.startswith("https://"):
        raise PhoneError("Turn on a tunnel first: Twilio needs an https "
                         "address to reach Flash at.")
    found = _twilio("GET", "IncomingPhoneNumbers.json",
                    params={"PhoneNumber": own_number()})
    numbers = found.get("incoming_phone_numbers") or []
    if not numbers:
        raise PhoneError(f"{own_number()} is not a number on this Twilio "
                         "account.")
    _twilio("POST", f"IncomingPhoneNumbers/{numbers[0]['sid']}.json", data={
        "SmsUrl": f"{base}/phone/sms", "SmsMethod": "POST",
        "VoiceUrl": f"{base}/phone/voice", "VoiceMethod": "POST",
        "StatusCallback": f"{base}/phone/voice/status",
        "StatusCallbackMethod": "POST",
    })
    return f"{own_number()} now reaches Flash at {base}."


# Texts and calls --------------------------------------------------------


def send_text(to: str, text: str) -> str:
    """Text TEXT to TO from Flash's number. Who it went to."""

    text = str(text or "").strip()[:TEXT_CHARS]
    if not text:
        raise PhoneError("The text has nothing in it.")
    target = number(to)
    if not target:
        raise PhoneError(f"{to!r} is not a phone number.")
    _twilio("POST", "Messages.json",
            data={"From": own_number(), "To": target, "Body": text})
    return target


def call(to: str, words: str, converse: str = "", ended: str = "") -> str:
    """Call TO from Flash's number and say WORDS. With CONVERSE, the
    address what they say back goes to (/phone/voice/heard for the
    user, /phone/talk for anyone else); with ENDED, the address told
    when the call is over."""

    target = number(to)
    if not target:
        raise PhoneError(f"{to!r} is not a phone number.")
    words = str(words or "").strip()
    if not words:
        raise PhoneError("There is nothing to say on the call.")
    # Someone else saying nothing is still a turn: Flash decides.
    body = say(words) + (listen(converse, empty="/phone/talk" in converse)
                         if converse else "")
    data = {"From": own_number(), "To": target, "Twiml": twiml(body)}
    if ended:
        data.update(StatusCallback=ended, StatusCallbackMethod="POST")
    _twilio("POST", "Calls.json", data=data)
    return target


def texts(limit: int = 20) -> list[dict]:
    """The newest texts to and from Flash's number, newest first: who,
    which way, what, when."""

    limit = max(1, min(int(limit or 20), 50))
    found = _twilio("GET", "Messages.json", params={"PageSize": limit * 2})
    mine = own_number()
    shown = []
    for item in found.get("messages") or []:
        coming = number(item.get("to")) == mine
        if not coming and number(item.get("from")) != mine:
            continue
        shown.append({
            "who": number(item.get("from") if coming else item.get("to")),
            "way": "in" if coming else "out",
            "text": str(item.get("body") or ""),
            "at": str(item.get("date_sent") or item.get("date_created")),
        })
    return shown[:limit]


# Talking with someone else --------------------------------------------------


class Talk:
    """A call on Flash's number with someone who is not the user: one
    Flash made (towards GOAL) or one that came in (to take a message).
    Flash talks a turn at a time, through ASK, the model with no tools,
    told what calls.py tells it on a call; each turn is worked out on a
    thread of its own, so the call's webhook can wait for it a moment
    and then keep the line open."""

    def __init__(self, who: str, goal: str, incoming: bool, user: str,
                 ask: Callable[[list[dict]], str]) -> None:
        from . import calls

        self.calls = calls
        self.call = calls.Call(who=who, number=who, goal=goal,
                               incoming=incoming)
        self.user = user
        self.ask = ask
        self.turns = 0
        self.ready = threading.Event()
        self.ready.set()
        self.said = ""
        self.over = False
        first = calls._first_name(user) or "the user"
        self.call.lines.append((calls.NOTE, (
            f"This call is on Flash's own phone number. You cannot bring "
            f"{first} on the line: when they want {first}, offer to pass "
            "a message on instead.")))

    def opening(self) -> str:
        """The first words on a call that came in: the fixed greeting
        calls.py says, or one saying who Flash is."""

        greeted = self.calls._greeting(self.call, self.user)
        if not greeted:
            first = self.calls._first_name(self.user)
            greeted = ("Hi, you've reached an automated assistant"
                       + (f" for {first}" if first else "")
                       + ". How can I help?")
        self.call.lines.append(("Flash", greeted))
        return greeted

    def started(self, words: str) -> None:
        """Flash's first words on a call it made."""

        self.call.lines.append(("Flash", words))

    def heard(self, said: str) -> None:
        """What they said ("" for a pause): Flash's answer is worked out
        in the background."""

        said = " ".join(str(said or "").split())
        if said:
            self.call.lines.append((self.call.who or "Them", said))
        else:
            self.call.lines.append((self.calls.NOTE, (
                "The line was quiet for a few seconds.")))
        self.turns += 1
        self.ready.clear()

        def work() -> None:
            try:
                written = self.calls._reply(self.call, self.user, self.ask)
            except Exception:  # noqa: BLE001 -- the call goes on
                written = ("Sorry, I lost my train of thought. Could you "
                           "say that again?")
            self.said = written
            self.ready.set()

        threading.Thread(target=work, name="phone-talk", daemon=True).start()

    def answer(self, wait: float = TALK_WAIT) -> Optional[tuple[str, bool]]:
        """Flash's next words and whether it hangs up after them, once
        they are ready within WAIT seconds; None while they are not.
        "" is Flash keeping quiet, still listening."""

        if not self.ready.wait(wait):
            return None
        written = self.said or ""
        lowered = written.lower()
        ends = self.calls.HANG_UP in lowered or self.turns >= TALK_TURNS
        quiet = self.calls.STAY_SILENT in lowered
        spoken = self.calls.plain(written)
        if quiet and not spoken:
            return "", ends
        if spoken:
            self.call.lines.append(("Flash", spoken))
        return spoken, ends

    def end(self, why: str) -> str:
        """The call is over: its transcript kept, and what happened, for
        the user. "" if it was already ended."""

        if self.over:
            return ""
        self.over = True
        self.call.ended = why
        self.call.lines = [line for line in self.call.lines
                           if line[0] != self.calls.NOTE]
        path = self.calls._keep(self.call)
        heard = [said for who, said in self.call.lines if who != "Flash"]
        which = "from" if self.call.incoming else "to"
        if not heard:
            return f"Call {which} {self.call.who}: nothing was said."
        return (f"Call {which} {self.call.who}, {why}. They said: "
                + " / ".join(heard)[:600] + f" (transcript: {path.name})")
