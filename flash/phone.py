"""Flash's own phone number: texts and calls, in and out.

Off until FLASH_PHONE names one of two ways (in ~/.flash.env, or
Settings, Phone):

twilio
    A number on the user's own Twilio account. TWILIO_ACCOUNT_SID,
    TWILIO_AUTH_TOKEN and FLASH_PHONE_NUMBER say which. Texts and calls
    go out through Twilio's REST API; texts and calls coming in reach
    Flash at /phone/sms and /phone/voice, through a tunnel (tunnel.py),
    with Twilio's signature checked on every one. point_here() tells
    Twilio to send them to the tunnel's address.

google-voice
    Google Voice has no API, and driving its web page by program is
    what gets accounts flagged. What it does offer is mail: with
    "Forward messages to email" on, each text it gets comes to the
    Google account's email, and a reply to that email goes back as a
    text. So Flash reads and answers those emails through the mail
    account connected for that address (mail.py). Texts only, and a
    text can only answer someone who texted first: no calls.

FLASH_PHONE_OWNER lists the user's own numbers. Only a text from one of
them is answered by Flash as a message from the user; anyone else's is
kept for the user to read, never acted on. A call coming in is only
taken from one of them, and only after FLASH_PHONE_PIN is keyed in,
since a caller's number is easy to fake.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import threading
import time
from collections.abc import Callable
from typing import Any, Optional
from xml.sax.saxutils import escape, quoteattr

import httpx

from .paths import FLASH_DIR

SETTING = "FLASH_PHONE"
SERVICES = ("twilio", "google-voice")
SID = "TWILIO_ACCOUNT_SID"
TOKEN = "TWILIO_AUTH_TOKEN"  # nosec B105 -- the setting's name
NUMBER = "FLASH_PHONE_NUMBER"
OWNER = "FLASH_PHONE_OWNER"
PIN = "FLASH_PHONE_PIN"
API = "https://api.twilio.com/2010-04-01"
TIMEOUT = 30
TEXT_CHARS = 1500
# Google Voice's address for the texts it forwards, and the line it ends
# each with.
GV_DOMAIN = "txt.voice.google.com"
GV_FOOTER = re.compile(r"\n\s*(To respond to this text message|YOUR ACCOUNT"
                       r"|Google LLC)", re.I)
GV_EVERY = 60.0
SEEN_FILE = FLASH_DIR / "phone" / "seen.json"


class PhoneError(Exception):
    """Why a text or call could not be made, said for the user."""


# Settings -----------------------------------------------------------------


def service() -> str:
    """"twilio", "google-voice", or "" while it is off."""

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
    }


def missing() -> str:
    """What still has to be set for the chosen way to work, "" if
    nothing."""

    chosen = service()
    if not chosen:
        return "Flash's phone is off. Pick Twilio or Google Voice in "\
            "Settings, Phone."
    if chosen == "twilio":
        gaps = [label for label, name in (
            ("the Account SID", SID), ("the Auth Token", TOKEN),
            ("Flash's number", NUMBER)) if not os.environ.get(name)]
        if gaps:
            return "Twilio needs " + ", ".join(gaps) + " in Settings, Phone."
        return ""
    from . import mail

    if not mail.configured():
        return ("Google Voice texts come through email: connect the "
                "Google account's mail in Settings, Mail.")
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


def listen(action: str, prompt: str = "", digits: int = 0) -> str:
    """A Gather: what is said next (or DIGITS keyed in) goes to ACTION."""

    how = (f'input="dtmf" numDigits="{digits}"' if digits
           else 'input="speech" speechTimeout="auto"')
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
    })
    return f"{own_number()} now reaches Flash at {base}."


# Both ways ----------------------------------------------------------------


def send_text(to: str, text: str) -> str:
    """Text TEXT to TO from Flash's number. Who it went to."""

    text = str(text or "").strip()[:TEXT_CHARS]
    if not text:
        raise PhoneError("The text has nothing in it.")
    chosen = service()
    if chosen == "google-voice":
        return _gv_reply(to, text)
    target = number(to)
    if not target:
        raise PhoneError(f"{to!r} is not a phone number.")
    _twilio("POST", "Messages.json",
            data={"From": own_number(), "To": target, "Body": text})
    return target


def call(to: str, words: str, converse: str = "") -> str:
    """Call TO from Flash's number and say WORDS. With CONVERSE, the
    address of /phone/voice/heard, what they say back goes to Flash."""

    if service() != "twilio":
        raise PhoneError("Calls need Twilio: Google Voice can only text "
                         "through email.")
    target = number(to)
    if not target:
        raise PhoneError(f"{to!r} is not a phone number.")
    words = str(words or "").strip()
    if not words:
        raise PhoneError("There is nothing to say on the call.")
    body = say(words) + (listen(converse) if converse else "")
    _twilio("POST", "Calls.json",
            data={"From": own_number(), "To": target, "Twiml": twiml(body)})
    return target


def texts(limit: int = 20) -> list[dict]:
    """The newest texts to and from Flash's number, newest first: who,
    which way, what, when."""

    limit = max(1, min(int(limit or 20), 50))
    if service() == "google-voice":
        return _gv_texts(limit)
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


# Google Voice, through the mail -------------------------------------------


def _gv_sender(item: dict) -> str:
    """Who sent a text Google Voice forwarded: the name it shows is
    their number, or the address carries it."""

    said = str(item.get("from") or "")
    shown = number(said.split("<")[0])
    if shown:
        return shown
    address = said.split("<")[-1].rstrip(">")
    parts = [number(p) for p in address.split("@")[0].split(".")]
    others = [p for p in parts if p and p != own_number()]
    return others[-1] if others else ""


def _gv_text(body: str) -> str:
    return GV_FOOTER.split(str(body or ""), maxsplit=1)[0].strip()


def _gv_mail(limit: int, unread: bool = False) -> list[dict]:
    from . import mail

    try:
        found = mail.inbox(unread=unread, query=GV_DOMAIN, limit=limit)
    except mail.MailError as exc:
        raise PhoneError(str(exc)) from None
    return [m for m in found if GV_DOMAIN in str(m.get("from", "")).lower()]


def _gv_texts(limit: int) -> list[dict]:
    return [{"who": _gv_sender(m), "way": "in",
             "text": _gv_text(m.get("preview") or m.get("snippet", "")),
             "at": str(m.get("date", ""))} for m in _gv_mail(limit)]


def _gv_reply(to: str, text: str) -> str:
    from . import mail

    target = number(to)
    for item in _gv_mail(30):
        if _gv_sender(item) == target:
            try:
                original = mail.read(item["uid"], account=item["account"])
                mail.send(mail.compose(body=text, reply_to=original))
            except mail.MailError as exc:
                raise PhoneError(str(exc)) from None
            return target
    raise PhoneError(
        f"Google Voice can only answer someone who texted first, and "
        f"there is no text from {to} in the mail.")


def _seen() -> set[str]:
    try:
        return set(json.loads(SEEN_FILE.read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError):
        return set()


def _keep_seen(seen: set[str]) -> None:
    SEEN_FILE.parent.mkdir(parents=True, exist_ok=True)
    SEEN_FILE.write_text(json.dumps(sorted(seen)[-500:]), encoding="utf-8")


def gv_look(answer: Callable[[str, str], None], first: bool) -> None:
    """One look for new Google Voice texts: each from the user's own
    number goes to ANSWER(number, text). The FIRST look only learns
    what is already there."""

    seen = _seen()
    fresh = [m for m in _gv_mail(20)
             if f"{m['account']}:{m['uid']}" not in seen]
    for item in reversed(fresh):
        seen.add(f"{item['account']}:{item['uid']}")
        who = _gv_sender(item)
        if not first and is_owner(who):
            text = _gv_text(item.get("preview") or item.get("snippet", ""))
            if text:
                answer(who, text)
    _keep_seen(seen)


_watching = threading.Event()


def gv_watch(answer: Callable[[str, str], None]) -> None:
    """Look for Google Voice texts every minute while it is chosen."""

    if _watching.is_set():
        return
    _watching.set()

    def run() -> None:
        first = not SEEN_FILE.exists()
        while True:
            if service() == "google-voice" and owners():
                try:
                    gv_look(answer, first)
                    first = False
                except PhoneError:
                    pass
            time.sleep(GV_EVERY)

    threading.Thread(target=run, name="phone-gv", daemon=True).start()
