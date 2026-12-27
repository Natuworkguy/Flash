"""The user's email: read over IMAP, sent over SMTP.

With an address and an app password set (/email in the terminal, or
Settings > Email in the web UI), Flash and its sparks can look through
the inbox, read a message, and send one. Looking never changes anything
on the server: messages are read with BODY.PEEK, so what was unread
stays unread, and nothing is moved or deleted. Sending always asks the
user first, autonomous mode or not.

The password is an app password, made in the account's security
settings, never the account's own. It is kept in ~/.flash/email.json,
readable only by its owner.

Some services have no IMAP or SMTP to sign in to (end-to-end encrypted
ones, mostly). An extension can bring one as a mail provider (docs/
EXTENSIONS.md, Mail providers): a program Flash runs for each thing it
does, with JSON on stdin. Such an account is kept here as its address
and the provider's name alone. The provider signs in with the account's
own password, which Flash hands it and keeps nowhere, and keeps its
session in Flash's vault (vault.keep).
"""

from __future__ import annotations

import email
import email.policy
import imaplib
import json
import os
import re
import smtplib
import ssl
import threading
import time
from email.message import EmailMessage
from email.utils import getaddresses, make_msgid, parseaddr
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Optional
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit

from . import extensions
from .paths import FLASH_DIR

# Per attempt: a server with an IPv6 and an IPv4 address that answers
# on neither takes twice this to give up on.
TIMEOUT_SECONDS = 12
LIST_LIMIT = 15
MAX_LIST = 50
# How much of each message a listing reads, for its first lines: enough
# to get past the headers and into the text of most mail, not so much
# that a listing downloads every attachment in the inbox.
PEEK_BYTES = 16384
SNIPPET_CHARS = 160
BODY_CHARS = 6000
SUBJECT_CHARS = 200
SEND_CHARS = 20000

# Where the big providers keep their servers, by the address's domain.
# Anything else gets imap.<domain> and smtp.<domain>, which is right more
# often than not, and can be changed in the settings.
PROVIDERS = {
    "gmail.com": ("imap.gmail.com", 993, "smtp.gmail.com", 465),
    "googlemail.com": ("imap.gmail.com", 993, "smtp.gmail.com", 465),
    "outlook.com": ("outlook.office365.com", 993, "smtp.office365.com", 587),
    "hotmail.com": ("outlook.office365.com", 993, "smtp.office365.com", 587),
    "live.com": ("outlook.office365.com", 993, "smtp.office365.com", 587),
    "msn.com": ("outlook.office365.com", 993, "smtp.office365.com", 587),
    "icloud.com": ("imap.mail.me.com", 993, "smtp.mail.me.com", 587),
    "me.com": ("imap.mail.me.com", 993, "smtp.mail.me.com", 587),
    "mac.com": ("imap.mail.me.com", 993, "smtp.mail.me.com", 587),
    "yahoo.com": ("imap.mail.yahoo.com", 993, "smtp.mail.yahoo.com", 465),
    "aol.com": ("imap.aol.com", 993, "smtp.aol.com", 465),
    "fastmail.com": ("imap.fastmail.com", 993, "smtp.fastmail.com", 465),
    "zoho.com": ("imap.zoho.com", 993, "smtp.zoho.com", 465),
}

# Where each provider makes an app password, for the settings to link.
APP_PASSWORD_HELP = {
    "imap.gmail.com": "https://myaccount.google.com/apppasswords",
    "imap.mail.me.com": "https://account.apple.com/account/manage",
    "imap.mail.yahoo.com": "https://login.yahoo.com/account/security",
    "imap.fastmail.com": "https://app.fastmail.com/settings/security/apps",
}

NOT_SET_UP = (
    "Email is not set up yet, so nothing can be read or sent. Tell the "
    "user to connect it: Settings > Email in the web UI, or /email "
    "connect in the terminal."
)


class MailError(Exception):
    """Email could not be read or sent, in words the user can act on."""


# A message's uid: an IMAP server's number, or a mail provider's own id.
UID_RE = re.compile(r"^[A-Za-z0-9_=+/-]{1,200}$")


def uid_ok(uid) -> bool:
    """Whether UID can be a message's uid, in some account."""

    return bool(UID_RE.match(str(uid or "")))


# --- Settings ------------------------------------------------------------


def _path() -> Path:
    # FLASH_DIR is looked up here, not bound at import, so a test can
    # point it at a temporary home.
    return FLASH_DIR / "email.json"


def _load() -> dict:
    try:
        data = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _server(text: str, default_port: int) -> tuple[str, int]:
    host, _, port = str(text or "").strip().rpartition(":")
    if not host:
        host, port = port, ""
    if port and not port.isdigit():
        raise MailError(f"{text!r} is not a server: write host or host:port.")
    return host.strip().lower(), int(port) if port else default_port


def servers_for(address: str) -> tuple[str, int, str, int]:
    """(IMAP host, port, SMTP host, port) for ADDRESS's provider."""

    domain = address.rpartition("@")[2].strip().lower()
    return PROVIDERS.get(domain) or (
        f"imap.{domain}", 993, f"smtp.{domain}", 465,
    )


# --- Accounts ------------------------------------------------------------
#
# Any number of addresses, each with its own app password and servers:
# a personal Gmail, a work Outlook. Kept as {"accounts": [...]}; a file
# from when there could be only one, {"address": ...}, reads as a list
# of that one.


def _raw_accounts() -> list[dict]:
    data = _load()
    found = data.get("accounts")
    if isinstance(found, list):
        return [a for a in found if isinstance(a, dict) and a.get("address")]
    return [data] if data.get("address") else []


def _write(accounts: list[dict], default: Optional[str] = None) -> None:
    """Keep ACCOUNTS, and DEFAULT as the default address (None keeps the
    one there is, while it is still one of them)."""

    path = _path()
    if not accounts:
        path.unlink(missing_ok=True)
        return
    if default is None:
        default = str(_load().get("default") or "")
    if not any(_same(a["address"], default) for a in accounts if default):
        default = ""
    path.parent.mkdir(parents=True, exist_ok=True)
    # Made readable by its owner only before a password goes in.
    path.touch(mode=0o600, exist_ok=True)
    os.chmod(path, 0o600)
    data: dict = {"accounts": accounts}
    if default:
        data["default"] = default
    path.write_text(json.dumps(data, indent=1), encoding="utf-8")


def _full(raw: dict) -> dict:
    """RAW, as kept, with its provider's servers filled in."""

    address = str(raw.get("address") or "")
    imap_host, imap_port, smtp_host, smtp_port = servers_for(address)
    return {
        "address": address,
        "password": str(raw.get("password") or ""),
        "provider": str(raw.get("provider") or ""),
        "imap_host": str(raw.get("imap_host") or imap_host),
        "imap_port": int(raw.get("imap_port") or imap_port),
        "smtp_host": str(raw.get("smtp_host") or smtp_host),
        "smtp_port": int(raw.get("smtp_port") or smtp_port),
    }


PROTON_DOMAINS = frozenset({
    "proton.me", "protonmail.com", "protonmail.ch", "pm.me",
})
PROTON_WEB = "https://mail.proton.me/"


def proton_account(account: dict) -> bool:
    """Proton's own addresses and accounts connected through its extension."""
    domain = str(account.get("address") or "").rpartition("@")[2].lower()
    return (str(account.get("provider") or "").strip().lower() == "proton"
            or domain.strip() in PROTON_DOMAINS)


def _shown(raw: dict) -> dict:
    """One account, for the settings to show: never its password."""

    full = _full(raw)
    if full["provider"]:
        found = extensions.find_mail_provider(name=full["provider"])
        return {
            "address": full["address"],
            "has_password": True,
            "provider": full["provider"],
            "provider_label": found[1].label if found else full["provider"],
            "web_only": proton_account(full),
            "provider_missing": found is None,
            "imap": "",
            "smtp": "",
            "help": "",
        }
    return {
        "address": full["address"],
        "has_password": bool(full["password"]),
        "provider": "",
        "web_only": proton_account(full),
        "imap": f"{full['imap_host']}:{full['imap_port']}",
        "smtp": f"{full['smtp_host']}:{full['smtp_port']}",
        "help": APP_PASSWORD_HELP.get(full["imap_host"], ""),
    }


def settings() -> dict:
    """Every account, for the settings to show, whether any works, and
    which is the default."""

    return {
        "accounts": [_shown(a) for a in _raw_accounts()],
        "configured": configured(),
        "default": default_address(),
        # Services an extension signs in to, for the form to know which
        # addresses sign in with their own password.
        "providers": [
            {"name": p.name, "label": p.label, "domains": p.domains}
            for _, p in extensions.mail_providers()
        ],
        # Where the briefing opens mail: the desktop apps found here,
        # and the choice made.
        "apps": desktop_apps(),
        "open": open_settings(),
    }


def default_address() -> str:
    """The user's default address: the one they chose, or the first
    connected. Email goes to it when no one else is named, and from it
    when no account is. "" with none connected."""

    connected = addresses()
    chosen = str(_load().get("default") or "")
    for address in connected:
        if _same(address, chosen):
            return address
    return connected[0] if connected else ""


def set_default(address: str) -> dict:
    """Make ADDRESS, one of the connected ones, the default."""

    found = next(
        (a for a in addresses() if _same(a, str(address or ""))), None,
    )
    if found is None:
        raise MailError(f"{address} is not connected.")
    _write(_raw_accounts(), found)
    return settings()


def _connected(raw: dict) -> bool:
    """Whether RAW can be used: it has an app password, or a provider."""

    return bool(raw.get("password") or raw.get("provider"))


def configured() -> bool:
    return any(_connected(a) for a in _raw_accounts())


def addresses() -> list[str]:
    """The connected addresses, in the order they were added."""

    return [str(a["address"]) for a in _raw_accounts() if _connected(a)]


def _same(a: str, b: str) -> bool:
    return a.strip().casefold() == b.strip().casefold()


def save(
    address: str, password: Optional[str] = None, imap: str = "",
    smtp: str = "",
) -> dict:
    """Add ADDRESS, or change it if it is already here: its PASSWORD
    unless that is None (to keep the one it has), and IMAP and SMTP as
    host[:port], or "" for the provider's."""

    address = str(address or "").strip()
    name, parsed = parseaddr(address)
    if not parsed or "@" not in parsed or name:
        raise MailError(f"{address!r} is not an email address.")
    accounts = _raw_accounts()
    old = next((a for a in accounts if _same(a["address"], parsed)), None)
    # Changed, it keeps the address as it was first written.
    data: dict = {"address": old["address"] if old else parsed}
    if str(imap or "").strip():
        imap_host, imap_port = _server(imap, 993)
        data.update(imap_host=imap_host, imap_port=imap_port)
    if str(smtp or "").strip():
        smtp_host, smtp_port = _server(smtp, 465)
        data.update(smtp_host=smtp_host, smtp_port=smtp_port)
    if password is None:
        data["password"] = (old or {}).get("password", "")
        # A provider's account stays one, unless servers are given.
        if (old or {}).get("provider") and not (
                str(imap or "").strip() or str(smtp or "").strip()):
            data = {"address": data["address"], "provider": old["provider"]}
    else:
        # App passwords are shown in groups ("abcd efgh ijkl mnop") and
        # used without the spaces.
        data["password"] = "".join(str(password).split())
    if old is not None:
        accounts[accounts.index(old)] = data
    else:
        accounts.append(data)
    _write(accounts)
    return settings()


def forget(address: str = "") -> None:
    """Disconnect ADDRESS: its password goes, and a provider's account
    is signed out. With none, every one."""

    accounts = _raw_accounts()
    if not str(address or "").strip():
        for raw in accounts:
            _sign_out(raw)
        _path().unlink(missing_ok=True)
        return
    kept = [a for a in accounts if not _same(a["address"], address)]
    if len(kept) == len(accounts):
        raise MailError(f"{address} is not connected.")
    for raw in accounts:
        if _same(raw["address"], address):
            _sign_out(raw)
    _write(kept)


def _sign_out(raw: dict) -> None:
    """End RAW's session with its provider, if it has one. Going is not
    held up by a provider that cannot be reached, or is gone."""

    if not raw.get("provider"):
        return
    found = extensions.find_mail_provider(name=str(raw["provider"]))
    if found:
        extensions.call_mail(*found, {"action": "signout",
                                      "address": str(raw["address"])})


# --- Accounts a provider signs in to ------------------------------------


def provider_for(address: str) -> Optional[dict]:
    """{"name", "label"} of the installed mail provider for ADDRESS's
    domain, or None when it is an IMAP and SMTP account."""

    found = extensions.find_mail_provider(address=str(address or ""))
    if found is None:
        return None
    return {"name": found[1].name, "label": found[1].label}


class SignInCancelled(MailError):
    """The user gave the sign-in up while it was going on."""


# The sign-in going on for each address: its program, once started, and
# whether it was cancelled meanwhile.
_signing: dict[str, dict] = {}
_signing_lock = threading.Lock()


def cancel_sign_in(address: str) -> bool:
    """Give up signing ADDRESS in: a program still at it ends, and an
    answer already on its way connects nothing. Whether one was going."""

    with _signing_lock:
        found = _signing.pop(str(address or "").strip().lower(), None)
        if found is None:
            return False
        found["cancelled"] = True
        child = found.get("child")
    if child is not None:
        from . import bgtasks

        bgtasks.end_tree(child)
    return True


def connect_provider(
    address: str, password: str = "", code: str = "",
    mailbox_password: str = "", restart: bool = False, provider: str = "",
) -> dict:
    """Sign ADDRESS in with its provider (PROVIDER, or the one for its
    domain), and connect it once that is done.

    Signing in can take more than one step, each answered with what the
    provider asks for next: {"needs": "code" | "mailbox_password" |
    "verification", "text", maybe "url"}, to be called again with the
    same PASSWORD and what was asked. {"done": True, "text"} when it is
    connected. The password is passed on and kept nowhere.
    """

    address = str(address or "").strip()
    name, parsed = parseaddr(address)
    if not parsed or "@" not in parsed or name:
        raise MailError(f"{address!r} is not an email address.")
    found = extensions.find_mail_provider(name=provider, address=parsed)
    if found is None:
        raise MailError(
            f"No installed extension signs in to {parsed}"
            + (f" with {provider}." if provider else "."))
    extension, chosen = found
    mine: dict = {"cancelled": False}
    with _signing_lock:
        _signing[parsed.lower()] = mine

    def started(child: Any) -> None:
        with _signing_lock:
            mine["child"] = child
            cancelled = mine["cancelled"]
        if cancelled:
            child.kill()

    try:
        answer = extensions.call_mail(extension, chosen, {
            "action": "signin", "address": parsed,
            "password": str(password or ""), "code": str(code or "").strip(),
            "mailbox_password": str(mailbox_password or ""),
            "restart": bool(restart),
        }, started)
    finally:
        with _signing_lock:
            if _signing.get(parsed.lower()) is mine:
                del _signing[parsed.lower()]
    if mine["cancelled"]:
        raise SignInCancelled("The sign-in was cancelled.")
    if not answer.get("ok"):
        raise MailError(str(answer.get("error")))
    out = {
        key: str(answer[key]) for key in ("needs", "text", "url")
        if answer.get(key)
    }
    if not answer.get("done"):
        out.setdefault("needs", "code")
        return out
    accounts = _raw_accounts()
    old = next((a for a in accounts if _same(a["address"], parsed)), None)
    data = {"address": old["address"] if old else parsed,
            "provider": chosen.name}
    if old is not None:
        accounts[accounts.index(old)] = data
    else:
        accounts.append(data)
    _write(accounts)
    out["done"] = True
    out.setdefault("text", f"Connected {data['address']} with "
                   f"{chosen.label}.")
    return out


def _call(account: dict, action: str, **payload) -> dict:
    """The answer of ACCOUNT's provider to ACTION, or a MailError."""

    found = extensions.find_mail_provider(name=account["provider"])
    if found is None:
        raise MailError(
            f"{account['address']} is read through the "
            f"{account['provider']} extension, which is not installed. "
            "Install it again, or disconnect the account.")
    answer = extensions.call_mail(*found, {
        "action": action, "address": account["address"], **payload,
    })
    if not answer.get("ok"):
        raise MailError(str(answer.get("error")))
    return answer


def _account(address: str = "") -> dict:
    """The account to use: ADDRESS, or with none, the default one."""

    found = [a for a in _raw_accounts() if _connected(a)]
    if not found:
        raise MailError(NOT_SET_UP)
    if not str(address or "").strip():
        address = default_address()
    for raw in found:
        if _same(raw["address"], str(address)):
            return _full(raw)
    raise MailError(
        f"{address} is not one of the connected email accounts: "
        f"{', '.join(a['address'] for a in found)}."
    )


def _accounts() -> list[dict]:
    """Every connected account, filled in."""

    found = [_full(a) for a in _raw_accounts() if _connected(a)]
    if not found:
        raise MailError(NOT_SET_UP)
    return found


# --- Links ---------------------------------------------------------------

# Each service's web app, by its IMAP server: its name, and where it
# opens a message. {address} is the account's address and {id} the
# message's Message-ID; a page with no {id} is the service's inbox, for
# a service whose web app has no way to open one message from it.
WEB_MAIL = {
    "imap.gmail.com": (
        "Gmail",
        "https://mail.google.com/mail/?authuser={address}"
        "#search/rfc822msgid%3A{id}",
    ),
    "outlook.office365.com": ("Outlook", "https://outlook.office.com/mail/"),
    "imap.mail.me.com": ("iCloud Mail", "https://www.icloud.com/mail/"),
    "imap.mail.yahoo.com": ("Yahoo Mail", "https://mail.yahoo.com/"),
    "imap.aol.com": ("AOL Mail", "https://mail.aol.com/"),
    "imap.fastmail.com": ("Fastmail", "https://app.fastmail.com/mail/"),
    "imap.zoho.com": ("Zoho Mail", "https://mail.zoho.com/zm/"),
}
# A personal address whose server also serves work accounts opens in the
# personal web app: by the address's domain, before its server.
WEB_MAIL_DOMAINS = {
    domain: ("Outlook", "https://outlook.live.com/mail/0/")
    for domain in ("outlook.com", "hotmail.com", "live.com", "msn.com")
}
# Mail at any other server opens in the computer's mail app, from a
# message: link, as any app that registered for those links does.
MAIL_APP = "Mail"


def web_link(url) -> str:
    """URL, when it is a web address a page can open; "" otherwise."""

    url = str(url or "").strip()
    return url if re.match(r"^https?://[^\s/]+[^\s]*$", url) else ""


def _web_mail(account: dict) -> tuple[str, str]:
    """(name, page) of ACCOUNT's service's web app, or ("", "")."""

    address = str(account.get("address") or "")
    domain = address.rpartition("@")[2].strip().lower()
    host = str(account.get("imap_host") or servers_for(address)[0])
    return WEB_MAIL_DOMAINS.get(domain) or WEB_MAIL.get(host) or ("", "")


def opener(message_id: str, account: Optional[dict] = None,
           given: str = "") -> dict:
    """Where the message with MESSAGE_ID in ACCOUNT opens, for a button
    to open it: {"link", "service" (the app's name), "opens" ("message",
    or "inbox" when its app can only show the inbox)}, or {} with
    nowhere to open it.

    GIVEN is the link a mail provider gave for the message: the message,
    in its own web app. Without one, a provider's account opens its web
    inbox, if the provider names one. An IMAP account opens the message
    in its service's web app, its inbox where that app cannot open one
    message, and in the computer's mail app at any other server.
    """

    if account is None:
        account = _full((_raw_accounts() or [{}])[0])
    found = message_id.strip().strip("<>").strip()
    if proton_account(account):
        # Old Proton extensions return no link or web inbox. Do not try
        # an Apple Mail message: URL for mail that lives only in Proton.
        given = web_link(given)
        try:
            parsed = urlsplit(given)
            if (parsed.scheme == "https" and parsed.netloc == "mail.proton.me"
                    and parsed.path not in ("", "/")):
                return {"link": given, "service": "Proton Mail",
                        "opens": "message"}
        except ValueError:
            pass
        return {"link": PROTON_WEB, "service": "Proton Mail",
                "opens": "inbox"}
    if account.get("provider"):
        provider = extensions.find_mail_provider(name=str(account["provider"]))
        label = provider[1].label if provider else str(account["provider"])
        if web_link(given):
            return {"link": web_link(given), "service": label,
                    "opens": "message"}
        inbox_page = web_link(provider[1].web) if provider else ""
        return ({"link": inbox_page, "service": label, "opens": "inbox"}
                if inbox_page else {})
    name, page = _web_mail(account)
    if page and "{id}" in page:
        if not found:
            return {}
        return {
            "link": page.format(
                address=quote(str(account.get("address") or ""), safe="@"),
                id=quote(found, safe=""),
            ),
            "service": name, "opens": "message",
        }
    if page:
        return {"link": page, "service": name, "opens": "inbox"}
    if not found:
        return {}
    return {"link": f"message:%3C{quote(found, safe='@')}%3E",
            "service": MAIL_APP, "opens": "message"}


def link(message_id: str, account: Optional[dict] = None) -> str:
    """A link that opens the message with MESSAGE_ID, or "" without one:
    opener()'s link."""

    return opener(message_id, account).get("link", "")


def _opened(message_id: str, account: dict, given: str = "") -> dict:
    """opener()'s link, service and what it opens, as a message's
    fields: each "" with nowhere to open it."""

    found = opener(message_id, account, given)
    return {key: found.get(key, "") for key in ("link", "service", "opens")}


# --- Desktop apps ---------------------------------------------------------

# Mail apps that may be installed on this computer, in the order one is
# picked when none was chosen: (id, name, where it is on a Mac, on
# Windows under Program Files, and its command elsewhere). The
# computer's own mail app comes last, as it is there whether or not it
# is set up.
DESKTOP_APPS = (
    ("outlook", "Outlook", ("Microsoft Outlook.app",),
     ("Microsoft Office/root/Office16/OUTLOOK.EXE",
      "Microsoft Office/Office16/OUTLOOK.EXE"), ""),
    ("spark", "Spark", ("Spark Desktop.app", "Spark.app"), (), ""),
    ("mimestream", "Mimestream", ("Mimestream.app",), (), ""),
    ("airmail", "Airmail", ("Airmail 5.app", "Airmail.app"), (), ""),
    ("proton", "Proton Mail", ("Proton Mail.app",),
     ("Proton/Proton Mail/Proton Mail.exe",), ""),
    ("thunderbird", "Thunderbird", ("Thunderbird.app",),
     ("Mozilla Thunderbird/thunderbird.exe",), "thunderbird"),
    ("evolution", "Evolution", (), (), "evolution"),
    ("geary", "Geary", (), (), "geary"),
    ("mail", "Mail", ("Mail.app",), (), ""),
)
# How mail opens from the briefing: in a desktop app for every account,
# in the one picked for each, or on the web.
OPEN_MODES = ("all", "pick", "web")


def _open_path() -> Path:
    return FLASH_DIR / "mail-open.json"


def _app_place(entry: tuple) -> str:
    """Where ENTRY's app is on this computer, or "" when it is not."""

    import shutil
    import sys

    _, _, mac, windows, command = entry
    if sys.platform == "darwin":
        for name in mac:
            for folder in ("/Applications", "/System/Applications",
                           str(Path.home() / "Applications")):
                if (Path(folder) / name).exists():
                    return str(Path(folder) / name)
        return ""
    if sys.platform == "win32":
        for folder in (os.environ.get("ProgramFiles", ""),
                       os.environ.get("ProgramFiles(x86)", ""),
                       os.environ.get("LOCALAPPDATA", "") + "/Programs"):
            for name in windows:
                if folder and (Path(folder) / name).exists():
                    return str(Path(folder) / name)
        return ""
    return (shutil.which(command) or "") if command else ""


def desktop_apps() -> list[dict]:
    """The mail apps installed on this computer: {"id", "name"} each, in
    the order one is picked."""

    return [{"id": e[0], "name": e[1]} for e in DESKTOP_APPS
            if _app_place(e)]


def open_settings() -> dict:
    """How mail opens: {"mode", "app" (for every account), "accounts"
    (the app picked for each, or "web")}."""

    try:
        data = json.loads(_open_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    data = data if isinstance(data, dict) else {}
    mode = data.get("mode") if data.get("mode") in OPEN_MODES else "all"
    picked = data.get("accounts") if isinstance(
        data.get("accounts"), dict) else {}
    return {"mode": mode, "app": str(data.get("app") or ""),
            "accounts": {str(k): str(v) for k, v in picked.items()}}


def set_open_settings(mode: str, app: str = "",
                      accounts: Optional[dict] = None) -> dict:
    """Save how mail opens. Raises MailError for a mode or an app that
    is not there."""

    if mode not in OPEN_MODES:
        raise MailError("Open mail in a desktop app for every account "
                        "(all), the one picked for each (pick), or on "
                        "the web (web).")
    known = {e[0] for e in DESKTOP_APPS} | {"web", ""}
    picked = {str(k): str(v) for k, v in (accounts or {}).items()}
    for value in [app, *picked.values()]:
        if value not in known:
            raise MailError(f"{value!r} is not a mail app Flash knows.")
    data = {"mode": mode, "app": app, "accounts": picked}
    _open_path().parent.mkdir(parents=True, exist_ok=True)
    _open_path().write_text(json.dumps(data, indent=1), encoding="utf-8")
    return open_settings()


def app_for(address: str, installed: Optional[list] = None) -> dict:
    """The desktop app mail to ADDRESS opens in, {"id", "name"}, or {}
    when it opens on the web: the one picked for it, the one picked for
    every account, or the first installed."""

    # The Proton extension is not an account in Apple Mail or the other
    # desktop clients. Even an old global desktop preference must not
    # send a Proton card to a different inbox.
    account = next((a for a in _raw_accounts()
                    if _same(a["address"], address)), {"address": address})
    if proton_account(account):
        return {}
    installed = desktop_apps() if installed is None else installed
    if not installed:
        return {}
    chosen = open_settings()
    if chosen["mode"] == "web":
        return {}
    by_id = {a["id"]: a for a in installed}
    if chosen["mode"] == "pick":
        wanted = next((v for k, v in chosen["accounts"].items()
                       if _same(k, address)), "")
        if wanted == "web":
            return {}
        if wanted in by_id:
            return by_id[wanted]
    return by_id.get(chosen["app"]) or installed[0]


def open_in_app(app_id: str, message_id: str = "") -> str:
    """Open the message with MESSAGE_ID in the desktop app APP_ID, or the
    app itself where it cannot be told which message. What it opened:
    "message" or "inbox". Raises MailError for an app that is not
    installed."""

    import subprocess  # nosec B404 -- a fixed app, given as arguments
    import sys

    entry = next((e for e in DESKTOP_APPS if e[0] == app_id), None)
    place = _app_place(entry) if entry else ""
    if not place:
        raise MailError(f"{app_id!r} is not installed on this computer.")
    found = str(message_id or "").strip().strip("<>").strip()
    if not re.match(r"^[^\s<>\"']{3,300}$", found):
        found = ""
    args: list[str]
    opens = "inbox"
    if sys.platform == "darwin":
        args = ["open", "-a", place]
        if app_id == "mail" and found:
            args.append(f"message://%3C{quote(found, safe='@')}%3E")
            opens = "message"
    elif app_id in ("thunderbird",) and found:
        args = [place, f"mid:{found}"]
        opens = "message"
    else:
        args = [place]
    try:
        subprocess.Popen(  # nosec B603
            args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True)
    except OSError as exc:
        raise MailError(f"Could not open {entry[1]}: {exc}") from None
    return opens


# --- Reading -------------------------------------------------------------


def _imap(account: dict) -> imaplib.IMAP4:
    try:
        box = imaplib.IMAP4_SSL(
            account["imap_host"], account["imap_port"],
            ssl_context=ssl.create_default_context(),
            timeout=TIMEOUT_SECONDS,
        )
    except (OSError, imaplib.IMAP4.error) as e:
        raise MailError(
            f"Could not reach {account['imap_host']}: {e}. Check the IMAP "
            "server in the email settings."
        ) from None
    try:
        box.login(account["address"], account["password"])
    except imaplib.IMAP4.error as e:
        _close(box)
        raise MailError(
            f"{account['imap_host']} refused the login: "
            f"{_said(e)}. Use an app password, not the account's own, "
            "and check that IMAP is switched on for the account."
        ) from None
    return box


def _close(box: imaplib.IMAP4) -> None:
    for step in (box.close, box.logout):
        try:
            step()
        except (OSError, imaplib.IMAP4.error):
            pass


def _said(error: Exception) -> str:
    text = error.args[0] if error.args else error
    if isinstance(text, bytes):
        text = text.decode("utf-8", "replace")
    return str(text).strip() or error.__class__.__name__


def _select(box: imaplib.IMAP4, folder: str) -> None:
    quoted = '"' + folder.replace("\\", "\\\\").replace('"', '\\"') + '"'
    status, _ = box.select(quoted, readonly=True)
    if status != "OK":
        raise MailError(f"There is no folder called {folder!r}.")


def _search(box: imaplib.IMAP4, unread: bool, query: str) -> list[bytes]:
    criteria: list = ["UNSEEN"] if unread else ["ALL"]
    if query:
        criteria = [*criteria[:1], "TEXT"]
        if query.isascii():
            criteria.append('"' + query.replace('"', "") + '"')
            status, data = box.uid("SEARCH", *criteria)
        else:
            box.literal = query.encode("utf-8")
            status, data = box.uid("SEARCH", "CHARSET", "UTF-8", *criteria)
    else:
        status, data = box.uid("SEARCH", *criteria)
    if status != "OK":
        raise MailError("The server would not search the folder.")
    return (data[0] or b"").split()


class _Text(HTMLParser):
    """An HTML email's words, without its markup, styles or scripts."""

    SKIP = {"style", "script", "head", "title"}
    BREAK = {"br", "p", "div", "tr", "li", "h1", "h2", "h3", "table"}

    def __init__(self) -> None:
        super().__init__()
        self.out: list[str] = []
        self.skipping = 0

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skipping += 1
        elif tag in self.BREAK:
            self.out.append("\n")

    def handle_endtag(self, tag):
        if tag in self.SKIP and self.skipping:
            self.skipping -= 1

    def handle_data(self, data):
        if not self.skipping:
            self.out.append(data)


def _html_text(html: str) -> str:
    parser = _Text()
    try:
        parser.feed(html)
        parser.close()
    except (ValueError, AssertionError):
        pass
    text = "".join(parser.out)
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    return re.sub(r"\n\s*\n+", "\n\n", text).strip()


class _Markdown(HTMLParser):
    """An HTML email as markdown: its headings, emphasis, links and lists
    kept, its styles, scripts and pictures (tracking pixels among them)
    left out, and so is what it hides (a preview line set to show only in
    the inbox list) and the earlier messages quoted under a reply."""

    SKIP = {"style", "script", "head", "title", "noscript", "template",
            "svg", "object", "iframe"}
    BLOCK = {"p", "div", "table", "tr", "section", "article", "header",
             "footer", "blockquote", "ul", "ol", "center"}
    HEAD = {"h1": "## ", "h2": "## ", "h3": "### ", "h4": "### "}
    # Tags with no end tag of their own.
    VOID = {"br", "hr", "img", "meta", "link", "input", "wbr", "col",
            "area", "base", "source", "track", "embed", "param"}
    HIDDEN = re.compile(
        r"display\s*:\s*none|visibility\s*:\s*hidden|mso-hide\s*:\s*all"
        r"|max-height\s*:\s*0(?:px)?\s*(?:;|$)|font-size\s*:\s*0(?:px)?"
        r"\s*(?:;|$)", re.I)

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.skipping = 0
        self.href: list[str] = []
        self.lists: list[list] = []
        # The tag a hidden or quoted part started at, and how deep
        # inside others of its name it is.
        self.hiding: Optional[list] = None

    def _gap(self, lines: int = 2) -> None:
        self.out.append("\n" * lines)

    def _hides(self, tag: str, attrs) -> bool:
        found = dict(attrs)
        if "hidden" in found and tag not in ("input",):
            return True
        if self.HIDDEN.search(str(found.get("style") or "")):
            return True
        kind = str(found.get("class") or "")
        return (tag == "blockquote" and str(found.get("type")) == "cite") \
            or bool(re.search(r"\b[\w-]+_quoted?\b|\bcite-prefix\b",
                              kind))

    def handle_starttag(self, tag, attrs):
        if self.hiding is not None:
            if tag == self.hiding[0]:
                self.hiding[1] += 1
            return
        if tag not in self.VOID and self._hides(tag, attrs):
            self.hiding = [tag, 1]
            return
        if tag in self.SKIP:
            self.skipping += 1
            return
        if self.skipping:
            return
        if tag == "br":
            self.out.append("\n")
        elif tag in self.HEAD:
            self._gap()
            self.out.append(self.HEAD[tag])
        elif tag in ("ul", "ol"):
            self.lists.append([tag, 0])
            self._gap(1)
        elif tag == "li":
            kind = self.lists[-1] if self.lists else ["ul", 0]
            kind[1] += 1
            self.out.append("\n" + ("  " * max(0, len(self.lists) - 1))
                            + (f"{kind[1]}. " if kind[0] == "ol" else "- "))
        elif tag in self.BLOCK:
            self._gap()
        elif tag in ("td", "th"):
            self.out.append(" ")
        elif tag in ("b", "strong"):
            self.out.append("**")
        elif tag in ("i", "em"):
            self.out.append("*")
        elif tag == "hr":
            self._gap()
        elif tag == "a":
            href = str(dict(attrs).get("href") or "").strip()
            ok = re.match(r"^https?://\S+$", href)
            self.href.append(_md_url(clean_link(href)) if ok else "")
            if ok:
                self.out.append("[")

    def handle_endtag(self, tag):
        if self.hiding is not None:
            if tag == self.hiding[0]:
                self.hiding[1] -= 1
                if self.hiding[1] <= 0:
                    self.hiding = None
            return
        if tag in self.SKIP:
            self.skipping = max(0, self.skipping - 1)
            return
        if self.skipping:
            return
        if tag in self.HEAD or tag in self.BLOCK:
            if tag in ("ul", "ol") and self.lists:
                self.lists.pop()
            self._gap()
        elif tag in ("b", "strong"):
            self.out.append("**")
        elif tag in ("i", "em"):
            self.out.append("*")
        elif tag == "a" and self.href:
            href = self.href.pop()
            if href:
                self.out.append(f"]({href})")

    def handle_data(self, data):
        if not self.skipping and self.hiding is None:
            # Square brackets of the mail's own would read as links.
            self.out.append(re.sub(r"\s+", " ", data)
                            .replace("[", "(").replace("]", ")"))


def _html_markdown(html: str) -> str:
    parser = _Markdown()
    try:
        parser.feed(html)
        parser.close()
    except (ValueError, AssertionError):
        pass
    text = "".join(parser.out)
    # Emphasis or a link round nothing but spaces is only markup.
    text = re.sub(r"\*\*(\s*)\*\*", r"\1", text)
    text = re.sub(r"(?<!\*)\*(\s+)\*(?!\*)", r"\1", text)
    # Spaces just inside the marks would stop them reading as bold.
    text = re.sub(r"\*\*([ \t]*)([^*\n]+?)([ \t]*)\*\*", r"\1**\2**\3",
                  text)
    # A link's words on lines of their own read as one.
    text = re.sub(r"\[([^\]]*)\]\(", lambda m: "[" + " ".join(
        m.group(1).split()) + "](", text)
    text = re.sub(r"\[\s*\]\([^)]*\)", "", text)
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    text = re.sub(r" *\n *", "\n", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


# How much of a message a preview shows, as markdown.
PREVIEW_CHARS = 2000
_QUOTED = re.compile(
    r"^(?:On .{4,200}wrote:\s*$|-{2,} ?Original Message ?-{2,}|_{8,}\s*$"
    r"|From: .+\n(?:Sent|Date): )", re.M)
_INVISIBLE = re.compile("[\u200b-\u200f\u2060\ufeff\u034f\u00ad\u2007]")

# Query parameters that only tell a sender who clicked: taken off links.
_TRACKING = re.compile(
    r"^(?:utm_\w+|fbclid|gclid|gclsrc|dclid|msclkid|yclid|igshid|twclid"
    r"|mc_cid|mc_eid|_hsenc|_hsmi|__hssc|__hstc|__hsfp|hsctatracking"
    r"|mkt_tok|vero_\w+|oly_\w+|ck_subscriber_id|sc_cid|s_cid|cmpid"
    r"|ref_src|trk|trkcampaign|trkemail|spm|_bta_\w+|wt\.mc_id"
    r"|mbid|rid|elqtrackid|elqtrack|cid_track)$", re.I)


def clean_link(url: str) -> str:
    """URL without the query parameters that only track a click."""

    url = str(url or "")
    try:
        parts = urlsplit(url)
    except ValueError:
        return url
    if not parts.query:
        return url
    pairs = parse_qsl(parts.query, keep_blank_values=True)
    kept = [(k, v) for k, v in pairs if not _TRACKING.match(k)]
    if len(kept) == len(pairs):
        return url
    return urlunsplit(parts._replace(query=urlencode(kept)))


def _md_url(url: str) -> str:
    """URL as a markdown link can hold it: no bracket would end it."""

    return url.replace("(", "%28").replace(")", "%29")


def link_site(url: str) -> str:
    """The site URL is at, as a person would say it: example.com."""

    try:
        host = urlsplit(url).hostname or ""
    except ValueError:
        host = ""
    return re.sub(r"^www\d?\.", "", host) or "link"


# A link's words, as it may already be written in markdown; a link in
# angle brackets or brackets, as plain-text mail writes one; and a bare one.
_LABEL = r"((?:[^\[\]\n]|\[[^\[\]\n]*\])*)"
_LINKS = re.compile(
    r"\[" + _LABEL + r"\]\((https?://[^\s)]+)\)"
    r"|<(https?://[^\s<>]+)>"
    r"|\((https?://[^\s()]+)\)"
    r"|(?<![\w/\[\]=\"'])(https?://[^\s<>()\[\]\"']+)")
# Links that only lead out of the message: to read it elsewhere, or a
# sender's own pages, shown at the top or the foot of a newsletter.
_NAV = re.compile(
    r"^(?:view|read|open|see)\b.{0,30}\b(?:browser|online|web|"
    r"web ?version|as a web ?page)$|^(?:view|read) (?:this |the )?"
    r"(?:e-?mail|message|newsletter)(?: online)?$|^having trouble"
    r"|^web ?version$|^online version$", re.I)
_FOOT_LINK = re.compile(
    r"^(?:your )?(?:account|help(?: center| centre| forum)?|support"
    r"|forum|faq|faqs|privacy(?: policy| notice)?|terms(?: of (?:use|"
    r"service))?|contact(?: us)?|preferences|(?:email |notification )?"
    r"settings|unsubscribe|manage .{0,30}|about(?: us)?|careers|blog"
    r"|press|legal|cookies?(?: policy)?|(?:download|get) (?:the|our) app"
    r"|follow us|[\w.-]+\.(?:com|org|net|io|co))$",
    re.I)
# Where a mail's boilerplate starts: why it was sent, how to stop it,
# and the sender's address and rights.
_FOOTER = re.compile(
    r"\bunsubscribe\b|\bthis (?:e-?mail|message) (?:was|is) (?:sent|"
    r"intended)\b|\byou(?:'|’)?re receiving this|\byou are receiving "
    r"this|\byou received this (?:e-?mail|message)|\bwhy (?:did|do) "
    r"I (?:get|receive) this|\bmanage (?:your )?(?:e-?mail )?(?:"
    r"preferences|subscriptions?|notifications?)|\bupdate your (?:e-?mail"
    r" )?(?:notification )?(?:settings|preferences)\b|\bto stop "
    r"receiving\b|\bif you (?:don(?:'|’)?t|do not|no longer) (?:want|"
    r"wish) to receive\b|\byou (?:indicated|signed up|subscribed)\b.{0,"
    r"60}\b(?:e-?mails?|updates|notifications|newsletter)\b|(?:©|\(c\)|"
    r"\bcopyright\b) ?(?:\d{4}|[A-Z])|\ball rights reserved\b", re.I)
# What a footer needs before it, of the message's own words, to be one.
_FOOTER_AFTER = 80


_LABEL_STOPS = ".!?:;|•·,–—=*#>)]"


def _label_from(before: str) -> tuple[str, str]:
    """BEFORE, the words written ahead of a bare link on its line, as
    what stays before the link and the words that name it: the last few,
    back to where a sentence, a list or a number ends them."""

    cut = max(before.rfind(c) for c in _LABEL_STOPS)
    head, tail = before[:cut + 1], before[cut + 1:]
    taken: list[str] = []
    for word in reversed(tail.split()):
        if len(taken) == 4 or re.fullmatch(r"[\W\d_]+", word):
            break
        taken.insert(0, word)
    if not taken:
        return before, ""
    kept = tail.rstrip()
    at = len(kept)
    for word in reversed(taken):
        at = kept.rfind(word, 0, at)
    label = " ".join(taken)
    if label.isupper() and len(label) > 1:
        label = label.capitalize()
    return head + tail[:at], label


def _tidy_links(text: str) -> str:
    """TEXT with each link written as markdown, named by its own words or,
    with none, by its site, and with its click tracking taken off."""

    out = []
    for line in text.split("\n"):
        made, at = [], 0
        for match in _LINKS.finditer(line):
            before = line[at:match.start()]
            at = match.end()
            if match.group(2):
                label, url = match.group(1).strip(), match.group(2)
                if not label or re.match(r"^(?:https?://|www\.)", label):
                    label = link_site(url)
            else:
                url = match.group(3) or match.group(4) or match.group(5)
                if match.group(5):
                    # A bare link's last stop or comma is the sentence's.
                    tail = re.search(r"[.,;:!?'\"]+$", url)
                    if tail:
                        at -= len(tail.group(0))
                        url = url[:tail.start()]
                    label = link_site(url)
                else:
                    before, label = _label_from(before)
                    label = label or link_site(url)
            made.append(before)
            made.append(f"[{label}]({_md_url(clean_link(url))})")
        made.append(line[at:])
        out.append("".join(made))
    return "\n".join(out)


_MD_LINK = re.compile(r"\[" + _LABEL + r"\]\((https?://[^\s)]+)\)")


def _words(text: str) -> str:
    """TEXT as it reads, with each link only its name."""

    return _MD_LINK.sub(lambda m: m.group(1), text)


def _masthead(line: str) -> bool:
    """Whether LINE is only links to the sender's site or to read the
    message elsewhere, with the marks between them."""

    labels = [m.group(1).strip() for m in _MD_LINK.finditer(line)]
    rest = re.sub(r"[\s|•·/\\\-–—_*]+", "", _MD_LINK.sub("", line))
    return not rest and all(
        _NAV.match(label) or re.fullmatch(r"(?:www\.)?[\w-]+(?:\.[\w-]+)*"
                                          r"\.[a-z]{2,}", label, re.I)
        for label in labels)


def _drop_nav(text: str) -> str:
    """TEXT without its links to read it elsewhere, and without the lines
    of nothing but its sender's site at its top: a newsletter's masthead."""

    kept, top = [], True
    for line in text.split("\n"):
        if top and line.strip() and _masthead(line):
            continue
        if len(_words(line).split()) >= 5:
            top = False
        kept.append(line)
    text = "\n".join(kept)
    return _MD_LINK.sub(
        lambda m: "" if _NAV.match(m.group(1).strip()) else m.group(0), text)


def _cut_footer(text: str) -> str:
    """TEXT without the boilerplate at its foot: why it was sent, how to
    stop it, the sender's street address, and the row of links over it."""

    for found in _FOOTER.finditer(text):
        if len(_words(text[:found.start()]).strip()) < _FOOTER_AFTER:
            continue
        # Its sentence or its line, from its start.
        start = found.start()
        head = text[:start]
        ends = [head.rfind("\n")] + [m.end() - 1 for m in re.finditer(
            r"[.!?](?=\s)|\)(?=\s)", head)]
        cut = max(ends) + 1 if ends else 0
        # Inside a link's own words, the link goes too.
        open_at = head.rfind("[")
        if open_at > head.rfind("]") and open_at >= 0:
            cut = min(cut, open_at)
        text = text[:cut]
        break
    else:
        return text
    # The links just over it that only lead to the sender's pages.
    while True:
        trimmed = text.rstrip(" \t\n|•·/-–—")
        last = None
        for last in _MD_LINK.finditer(trimmed):
            pass
        if last is None or last.end() != len(trimmed) or \
                not _FOOT_LINK.match(last.group(1).strip()):
            return trimmed
        text = trimmed[:last.start()]


def _breaks(text: str) -> str:
    """TEXT with each line that ends short on purpose kept on its own:
    a line break a reader would see, where a line that only wraps reads
    on into the next."""

    lines = text.split("\n")
    out = []
    for i, line in enumerate(lines):
        out.append(line)
        if i + 1 >= len(lines):
            break
        nxt = lines[i + 1]
        if not line.strip() or not nxt.strip():
            continue
        if re.match(r"^\s*(?:[-*+]|\d+[.)])\s+|^\s*#", nxt):
            continue
        shown = _words(line).strip()
        if len(shown) < 50 or (re.search(r"[.!?:]$", shown)
                               and len(shown) < 66):
            out.append("")
    return "\n".join(out)


def _looks_html(text: str) -> bool:
    return bool(re.search(r"<(?:html|body|div|table|p|br|span|td)\b[^>]*>",
                          text, re.I)) and len(re.findall(
                              r"</?[a-z][a-z0-9]*\b[^>]*>", text, re.I)) >= 3


def _cut(text: str, most: int) -> str:
    """TEXT cut to MOST characters at a word, never inside a link."""

    if len(text) <= most:
        return text
    text = text[:most - 1]
    # A link the cut fell in goes whole.
    last = text.rfind("[")
    if last > text.rfind(")") or last > text.rfind("]"):
        whole = _MD_LINK.match(text, last)
        if not whole:
            text = text[:last]
    text = text.rsplit(" ", 1)[0] if " " in text else text
    return text.rstrip(" \t\n|•·,;:-") + "…"


def preview(text: str, most: int = PREVIEW_CHARS) -> str:
    """TEXT as it reads best in a preview: without the earlier messages
    quoted under a reply, the signature, pictures, invisible filler or
    the boilerplate at its foot, with each link named by its words (or
    its site) rather than its address, and its click tracking taken off."""

    text = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    if _looks_html(text):
        text = _html_markdown(text)
    text = _INVISIBLE.sub("", text).replace(" ", " ")
    cut = _QUOTED.search(text)
    if cut and cut.start() > 0:
        text = text[:cut.start()]
    text = "\n".join(line for line in text.split("\n")
                     if not line.lstrip().startswith(">"))
    text = re.split(r"\n-- ?\n", text, maxsplit=1)[0]
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", text)
    # A link a plain-text mail broke over two lines, whole again.
    for _ in range(4):
        joined = re.sub(r"<(https?://[^\s<>]*)\n([^\s<>]+>)", r"<\1\2",
                        text)
        if joined == text:
            break
        text = joined
    text = _tidy_links(text)
    text = _drop_nav(text)
    text = _cut_footer(text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r" *\n *", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    text = _breaks(text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return _cut(text, most)


def _readable(message: email.message.EmailMessage) -> str:
    """MESSAGE's text for reading in a preview: its HTML as markdown, as
    the sender laid it out, or its plain text when it has no HTML (or
    the HTML says nothing)."""

    plain, html = "", ""
    for part in message.walk():
        if part.is_multipart() or part.get_filename() or \
                part.get_content_disposition() == "attachment":
            continue
        kind = part.get_content_type()
        if kind not in ("text/plain", "text/html"):
            continue
        try:
            text = str(part.get_content())
        except (LookupError, ValueError, AssertionError):
            text = (part.get_payload(decode=True) or b"").decode(
                "utf-8", "replace")
        if kind == "text/plain" and not plain:
            plain = text
        elif kind == "text/html" and not html:
            html = text
    marked = _html_markdown(html) if html else ""
    # HTML with fewer words than the plain text left the message out
    # (a picture of it, or a page to open): the plain text says it.
    if marked and len(_words(marked).split()) * 2 >= \
            len(plain.split()):
        return preview(marked)
    return preview(plain.strip() or marked)


def _body(message: email.message.EmailMessage) -> tuple[str, list[str]]:
    """MESSAGE's text, plain when it has it, and its attachments' names."""

    plain, html, attached = "", "", []
    for part in message.walk():
        if part.is_multipart():
            continue
        name = part.get_filename()
        if name or part.get_content_disposition() == "attachment":
            attached.append(name or "(unnamed)")
            continue
        kind = part.get_content_type()
        if kind not in ("text/plain", "text/html"):
            continue
        try:
            text = part.get_content()
        except (LookupError, ValueError, AssertionError):
            payload = part.get_payload(decode=True) or b""
            text = payload.decode("utf-8", "replace")
        if kind == "text/plain" and not plain:
            plain = str(text)
        elif kind == "text/html" and not html:
            html = str(text)
    text = plain.strip() or _html_text(html)
    return text, attached


def _header(message, name: str) -> str:
    return " ".join(str(message.get(name, "") or "").split())


def _when(message) -> float:
    """When MESSAGE was sent, as a timestamp; 0 when it does not say."""

    try:
        when = email.utils.parsedate_to_datetime(message.get("Date", ""))
    except (TypeError, ValueError, IndexError):
        return 0.0
    return when.timestamp() if when is not None else 0.0


def _date(message) -> str:
    try:
        when = email.utils.parsedate_to_datetime(message.get("Date", ""))
    except (TypeError, ValueError, IndexError):
        return ""
    if when is None:
        return ""
    return time.strftime(
        "%a %d %b %H:%M", time.localtime(when.timestamp())
    )


def _parse(raw: bytes) -> email.message.EmailMessage:
    return email.message_from_bytes(raw, policy=email.policy.default)


def _fetched(data: list) -> list[tuple[bytes, bytes, bytes]]:
    """(uid, flags, raw) for each message an IMAP FETCH answered with."""

    out = []
    for item in data:
        if not isinstance(item, tuple) or len(item) < 2:
            continue
        head = item[0] if isinstance(item[0], bytes) else b""
        uid = re.search(rb"UID (\d+)", head)
        flags = re.search(rb"FLAGS \(([^)]*)\)", head)
        out.append((
            uid.group(1) if uid else b"",
            flags.group(1) if flags else b"",
            item[1] if isinstance(item[1], bytes) else b"",
        ))
    return out


def inbox(
    unread: bool = False, query: str = "", limit: int = LIST_LIMIT,
    folder: str = "INBOX", account: str = "",
    problems: Optional[list] = None,
) -> list[dict]:
    """The newest messages in FOLDER, newest first: only UNREAD ones, or
    ones matching QUERY, if asked. Nothing is marked read.

    From ACCOUNT, by its address, or with none from every account, each
    message saying which it is in. An account that cannot be read then
    goes in PROBLEMS, as (address, why), rather than costing the rest;
    when none can be, the first one's MailError is raised.
    """

    limit = max(1, min(int(limit or LIST_LIMIT), MAX_LIST))
    if str(account or "").strip():
        return _inbox(_account(account), unread, query, limit, folder)
    found: list[dict] = []
    failed: list[tuple[str, MailError]] = []
    every = _accounts()
    for one in every:
        try:
            found += _inbox(one, unread, query, limit, folder)
        except MailError as exc:
            failed.append((one["address"], exc))
    if failed and len(failed) == len(every):
        raise failed[0][1]
    if problems is not None:
        problems.extend((who, str(why)) for who, why in failed)
    found.sort(key=lambda m: m["at"], reverse=True)
    return found[:limit]


def _inbox(
    account: dict, unread: bool, query: str, limit: int, folder: str,
) -> list[dict]:
    """inbox(), from ACCOUNT alone."""

    if account["provider"]:
        return _provider_inbox(account, unread, query, limit, folder)
    box = _imap(account)
    try:
        _select(box, folder)
        uids = _search(box, unread, str(query or "").strip())[-limit:]
        if not uids:
            return []
        status, data = box.uid(
            "FETCH", b",".join(uids),
            f"(UID FLAGS BODY.PEEK[]<0.{PEEK_BYTES}>)",
        )
        if status != "OK":
            raise MailError("The server would not hand over the messages.")
    except imaplib.IMAP4.error as e:
        raise MailError(f"Reading {folder} failed: {_said(e)}") from None
    finally:
        _close(box)

    found = []
    for uid, flags, raw in _fetched(data):
        message = _parse(raw)
        text, attached = _body(message)
        found.append({
            "uid": uid.decode(),
            "from": _header(message, "From"),
            "subject": _header(message, "Subject")[:SUBJECT_CHARS],
            "date": _date(message),
            "unread": b"\\Seen" not in flags,
            "snippet": " ".join(text.split())[:SNIPPET_CHARS],
            "preview": _readable(message),
            "message_id": _header(message, "Message-ID"),
            "attachments": len(attached),
            **_opened(_header(message, "Message-ID"), account),
            "account": account["address"],
            "at": _when(message),
        })
    found.sort(key=lambda m: (m["at"], int(m["uid"] or 0)), reverse=True)
    return found


def _provider_inbox(
    account: dict, unread: bool, query: str, limit: int, folder: str,
) -> list[dict]:
    answer = _call(account, "inbox", unread=bool(unread),
                   query=str(query or "").strip(), limit=limit,
                   folder=folder)
    found = []
    for message in answer.get("messages") or []:
        if not isinstance(message, dict) or not uid_ok(message.get("uid")):
            continue
        try:
            at = float(message.get("at") or 0)
        except (TypeError, ValueError):
            at = 0.0
        found.append({
            "uid": str(message["uid"]),
            "from": str(message.get("from") or ""),
            "subject": str(message.get("subject") or "")[:SUBJECT_CHARS],
            "date": str(message.get("date") or ""),
            "unread": bool(message.get("unread")),
            "snippet": " ".join(
                str(message.get("snippet") or "").split())[:SNIPPET_CHARS],
            "preview": preview(str(message.get("preview")
                                   or message.get("body")
                                   or message.get("snippet") or "")),
            "message_id": "",
            "attachments": int(message.get("attachments") or 0),
            **_opened("", account, str(message.get("link") or "")),
            "account": account["address"],
            "at": at,
        })
    found.sort(key=lambda m: m["at"], reverse=True)
    return found[:limit]


def next_uids(folder: str = "INBOX") -> dict[str, int]:
    """The uid the next email to FOLDER will get, in each account, by its
    address: a change means something came in. A quick question of the
    server, reading no email. An account that cannot be asked is left
    out."""

    found: dict[str, int] = {}
    quoted = '"' + folder.replace("\\", "\\\\").replace('"', '\\"') + '"'
    for account in _accounts():
        if account["provider"]:
            # A provider's number is when the newest message came, not
            # a uid: a message is new when it came after (later_than).
            try:
                found[account["address"]] = int(
                    _call(account, "latest", folder=folder).get("next") or 0)
            except (MailError, TypeError, ValueError):
                pass
            continue
        try:
            box = _imap(account)
        except MailError:
            continue
        try:
            status, data = box.status(quoted, "(UIDNEXT)")
            said = b" ".join(d for d in data if isinstance(d, bytes))
            number = re.search(rb"UIDNEXT (\d+)", said)
            if status == "OK" and number:
                found[account["address"]] = int(number.group(1))
        except (imaplib.IMAP4.error, OSError):
            pass
        finally:
            try:
                box.logout()
            except (OSError, imaplib.IMAP4.error):
                pass
    return found


def read(uid: str, folder: str = "INBOX", account: str = "") -> dict:
    """The whole of message UID in ACCOUNT: its headers, its text, and
    the names of its attachments. It stays unread if it was.

    A uid is only one account's, so with more than one connected, ACCOUNT
    has to say which.
    """

    uid = str(uid or "").strip()
    _one_account_or(account)
    account = _account(account)
    if account["provider"] and uid_ok(uid):
        return _provider_read(account, uid)
    if not uid.isdigit():
        raise MailError(f"{uid!r} is not a message's uid.")
    box = _imap(account)
    try:
        _select(box, folder)
        status, data = box.uid("FETCH", uid, "(UID FLAGS BODY.PEEK[])")
    except imaplib.IMAP4.error as e:
        raise MailError(f"Reading message {uid} failed: {_said(e)}") from None
    finally:
        _close(box)
    fetched = _fetched(data) if status == "OK" else []
    if not fetched:
        raise MailError(f"There is no message {uid} in {folder}.")
    _, flags, raw = fetched[0]
    message = _parse(raw)
    text, attached = _body(message)
    return {
        "uid": uid,
        "from": _header(message, "From"),
        "to": _header(message, "To"),
        "cc": _header(message, "Cc"),
        "subject": _header(message, "Subject"),
        "date": _date(message),
        "message_id": _header(message, "Message-ID"),
        **_opened(_header(message, "Message-ID"), account),
        "references": _header(message, "References"),
        "reply_to": _header(message, "Reply-To"),
        "unread": b"\\Seen" not in flags,
        "body": text,
        "attachments": attached,
        "account": account["address"],
    }


def _provider_read(account: dict, uid: str) -> dict:
    message = _call(account, "read", uid=uid).get("message")
    if not isinstance(message, dict):
        raise MailError(f"There is no message {uid}.")
    out = {key: str(message.get(key) or "") for key in (
        "from", "to", "cc", "subject", "date", "message_id",
        "references", "reply_to", "body")}
    out.update(
        _opened("", account, str(message.get("link") or "")),
        uid=uid,
        unread=bool(message.get("unread")),
        attachments=[str(a) for a in message.get("attachments") or []],
        account=account["address"],
    )
    return out


# What servers call the trash, when the server does not mark it \Trash itself.
TRASH_NAMES = ("Trash", "[Gmail]/Trash", "[Google Mail]/Trash",
               "Deleted Items", "Deleted Messages", "Deleted",
               "INBOX.Trash", "Bin", "[Gmail]/Bin")


def _trash_folder(box: imaplib.IMAP4) -> str:
    return _marked_folder(box, "\\trash", TRASH_NAMES)


def _marked_folder(box: imaplib.IMAP4, flag: str, usual: tuple) -> str:
    """The folder the server marks with FLAG (\\trash, \\sent), else
    the first of the USUAL names it has; "" with neither."""

    status, data = box.list()
    if status != "OK":
        return ""
    names = []
    for line in data or []:
        text = (
            line.decode("utf-8", "replace")
            if isinstance(line, bytes)
            else str(line or "")
        )
        found = re.match(
            r'\((?P<flags>[^)]*)\)\s+(?:"[^"]*"|NIL)\s+(?P<name>.+)$', text
        )
        if not found:
            continue
        name = found.group("name").strip()
        if name.startswith('"') and name.endswith('"'):
            name = name[1:-1].replace('\\"', '"')
        if flag in found.group("flags").lower():
            return name
        names.append(name)
    for wanted in usual:
        for name in names:
            if name.lower() == wanted.lower():
                return name
    return ""


def trash(uid: str, account: str = "", folder: str = "INBOX") -> str:
    """Message UID moved to ACCOUNT's trash (the folder the server marks as
    its trash, else the usual names), where it can still be got back."""

    uid = str(uid or "").strip()
    _one_account_or(account)
    account = _account(account)
    if account["provider"] and uid_ok(uid):
        return str(_call(account, "trash", uid=uid, folder=folder)
                   .get("folder") or "Trash")
    if not uid.isdigit():
        raise MailError(f"{uid!r} is not a message's uid.")
    box = _imap(account)
    try:
        bin_name = _trash_folder(box)
        if not bin_name:
            raise MailError(f"{account['address']} has no trash folder Flash "
                            "can find.")
        quoted = '"' + folder.replace("\\", "\\\\").replace('"', '\\"') + '"'
        status, _ = box.select(quoted)
        if status != "OK":
            raise MailError(f"There is no folder called {folder!r}.")
        target = '"' + bin_name.replace("\\", "\\\\").replace('"', '\\"') + '"'
        if "MOVE" in getattr(box, "capabilities", ()):
            status, _ = box.uid("MOVE", uid, target)
        else:
            status, _ = box.uid("COPY", uid, target)
            if status == "OK":
                box.uid("STORE", uid, "+FLAGS.SILENT", "(\\Deleted)")
                box.expunge()
        if status != "OK":
            raise MailError(f"Moving message {uid} to {bin_name} failed.")
    except imaplib.IMAP4.error as e:
        raise MailError(
            f"Moving message {uid} to the trash failed: {_said(e)}"
        ) from None
    finally:
        _close(box)
    return bin_name


# --- Looking back (the recall index, lookback.py) ---------------------------

SENT_NAMES = ("Sent", "[Gmail]/Sent Mail", "[Google Mail]/Sent Mail",
              "Sent Items", "Sent Messages", "Sent Mail", "INBOX.Sent")
# How much of each email the recall index reads: its headers and the
# start of its text, not its attachments.
LOOK_BACK_BYTES = 8192
LOOK_BACK_BATCH = 50
LOOK_BACK_TEXT = 1500


def look_back(cursors: dict, since: float, most: int = 1500,
              problems: Optional[list] = None
              ) -> tuple[list[dict], dict, list[str]]:
    """The email to add to the recall index: from every account, the inbox
    and the folder sent mail is kept in. CURSORS holds, for each
    "address|folder", the folder's UIDVALIDITY and the last uid read; a
    folder with none yet gives its newest MOST since SINCE (a timestamp),
    and one with a cursor what came after it. Nothing is marked read.

    Returns the messages, the cursors to keep, and each "address|folder"
    whose numbers changed under it (its kept messages are stale). An
    account that cannot be read goes in PROBLEMS as (address, why)."""

    found: list[dict] = []
    kept = dict(cursors or {})
    stale: list[str] = []
    for account in _accounts():
        try:
            if account["provider"]:
                found += _provider_look_back(account, kept)
            else:
                found += _imap_look_back(account, kept, stale, since, most)
        except MailError as exc:
            if problems is not None:
                problems.append((account["address"], str(exc)))
    return found, kept, stale


def _imap_look_back(account: dict, kept: dict, stale: list, since: float,
                    most: int) -> list[dict]:
    box = _imap(account)
    out: list[dict] = []
    try:
        sent = _marked_folder(box, "\\sent", SENT_NAMES)
        also = [sent] if sent and sent.upper() != "INBOX" else []
        for folder in ["INBOX", *also]:
            key = f"{account['address']}|{folder}"
            try:
                _select(box, folder)
            except MailError:
                continue
            validity = int((box.response("UIDVALIDITY")[1] or [b"0"])[0] or 0)
            had = kept.get(key) or [0, 0]
            last = int(had[1]) if int(had[0]) == validity else 0
            if had[0] and int(had[0]) != validity:
                stale.append(key)
            if last:
                status, data = box.uid("SEARCH", f"UID {last + 1}:*")
            else:
                status, data = box.uid("SEARCH", "SINCE", _imap_day(since))
            if status != "OK":
                continue
            uids = [u for u in (data[0] or b"").split()
                    if int(u) > last][-max(1, most):]
            for at in range(0, len(uids), LOOK_BACK_BATCH):
                batch = uids[at:at + LOOK_BACK_BATCH]
                part = f"(UID BODY.PEEK[]<0.{LOOK_BACK_BYTES}>)"
                status, data = box.uid("FETCH", b",".join(batch), part)
                if status != "OK":
                    break
                for uid, _, raw in _fetched(data):
                    message = _parse(raw)
                    text, _ = _body(message)
                    out.append({
                        "key": f"{key}|{uid.decode()}",
                        "uid": uid.decode(),
                        "folder": folder,
                        "sent": folder != "INBOX",
                        "account": account["address"],
                        "from": _header(message, "From"),
                        "to": _header(message, "To"),
                        "cc": _header(message, "Cc"),
                        "subject": _header(message, "Subject")[:SUBJECT_CHARS],
                        "text": " ".join(text.split())[:LOOK_BACK_TEXT],
                        "at": _when(message),
                        **_opened(_header(message, "Message-ID"), account),
                    })
            kept[key] = [validity, max([last] + [int(u) for u in uids])]
    except imaplib.IMAP4.error as e:
        raise MailError(f"Reading mail failed: {_said(e)}") from None
    finally:
        _close(box)
    return out


def _imap_day(stamp: float) -> str:
    """STAMP's day as IMAP writes one, 02-Jan-2025, in English whatever
    this computer's language."""

    day = time.gmtime(max(0.0, stamp))
    months = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
    return f"{day.tm_mday:02d}-{months[day.tm_mon - 1]}-{day.tm_year}"


def _provider_look_back(account: dict, kept: dict) -> list[dict]:
    """A provider's newest mail since the newest kept: it can only be
    asked for its newest, not all of it."""

    key = f"{account['address']}|INBOX"
    newest = float((kept.get(key) or [0, 0])[1] or 0)
    out = []
    for message in _provider_inbox(account, False, "", MAX_LIST, "INBOX"):
        if message["at"] <= newest:
            continue
        out.append({
            "key": f"{key}|{message['uid']}", "uid": message["uid"],
            "folder": "INBOX", "sent": False, "account": account["address"],
            "from": message["from"], "to": "", "cc": "",
            "subject": message["subject"], "text": message["snippet"],
            "at": message["at"], "link": message.get("link", ""),
            "service": message.get("service", ""),
        })
    kept[key] = [0, max([newest] + [m["at"] for m in out])]
    return out


def _one_account_or(account: str) -> None:
    """Refuse a message's uid without its account, when there are
    several: the same uid is a different message in each."""

    if str(account or "").strip():
        return
    connected = addresses()
    if len(connected) > 1:
        raise MailError(
            "Say which account the message is in: one of "
            f"{', '.join(connected)}."
        )


def test(address: str = "") -> str:
    """Log in to ADDRESS, or the first account, and look: how many
    messages wait, or a MailError."""

    account = _account(address)
    if account["provider"]:
        return str(_call(account, "test").get("text") or
                   f"Connected as {account['address']}.")
    box = _imap(account)
    try:
        _select(box, "INBOX")
        unread = len(_search(box, True, ""))
    finally:
        _close(box)
    return (
        f"Connected as {account['address']}: {unread} unread "
        f"message{'' if unread == 1 else 's'} in the inbox."
    )


# --- Sending -------------------------------------------------------------


def _addresses(text: str) -> list[str]:
    text = str(text or "")
    if "\r" in text or "\n" in text:
        raise MailError("Use commas between email addresses, not new lines.")
    found = [a for _, a in getaddresses([text])]
    if not found or any(not a or a.count("@") != 1 or
                        not all(a.split("@")) or any(c.isspace() for c in a)
                        or any(ord(c) < 32 for c in a) for a in found):
        raise MailError(f"{text!r} holds no email address to send to.")
    return found


def compose(
    to: str = "", subject: str = "", body: str = "",
    reply_to: Optional[dict] = None, cc: str = "", account: str = "",
    bcc: str = "", *, require_recipient: bool = False,
) -> EmailMessage:
    """The message as it would be sent, from ACCOUNT, or the default one.
    REPLY_TO is the message read() gave for the one being answered: it
    threads the reply, is sent from the account it came to, and fills
    in who it goes to and its subject when they are left out. Anything
    else with no one to send TO goes to the user's default address."""

    account = _account(account or (reply_to or {}).get("account", ""))
    message = EmailMessage()
    message["From"] = account["address"]
    if reply_to:
        if not require_recipient:
            to = to or reply_to.get("reply_to") or reply_to.get("from", "")
            subject = subject or reply_to.get("subject", "")
            if not subject.lower().startswith("re:"):
                subject = f"Re: {subject}"
        original = reply_to.get("message_id", "")
        if original:
            message["In-Reply-To"] = original
            message["References"] = " ".join(
                part for part in (reply_to.get("references", ""), original)
                if part
            )
    if not any(str(value or "").strip() for value in (to, cc, bcc)):
        if require_recipient:
            raise MailError("Add a recipient in To, Cc or Bcc before sending.")
        # Nobody named: the user's own default address, as "email me
        # this" means.
        to = default_address()
    if str(to or "").strip():
        message["To"] = ", ".join(_addresses(to))
    if str(cc or "").strip():
        message["Cc"] = ", ".join(_addresses(cc))
    if str(bcc or "").strip():
        _check_bcc(account)
        blind = _addresses(bcc)
        visible = {a.casefold() for key in ("To", "Cc")
                   for _, a in getaddresses([str(message.get(key) or "")])
                   if a}
        if any(address.casefold() in visible for address in blind):
            raise MailError("A Bcc recipient is also in To or Cc. "
                            "Remove the visible copy to keep them private.")
        message["Bcc"] = ", ".join(blind)
    if require_recipient and len(str(subject or "")) > SUBJECT_CHARS:
        raise MailError(f"Subject must be {SUBJECT_CHARS} characters or less.")
    message["Subject"] = " ".join(str(subject or "").split())[:SUBJECT_CHARS]
    message["Date"] = email.utils.formatdate(localtime=True)
    message["Message-ID"] = make_msgid(
        domain=account["address"].rpartition("@")[2] or None,
    )
    body = str(body or "").strip()
    if not body:
        raise MailError("The email has nothing in it.")
    if require_recipient and len(body) > SEND_CHARS:
        raise MailError(f"Message must be {SEND_CHARS} characters or less.")
    message.set_content(body[:SEND_CHARS] + "\n")
    return message


def _check_bcc(account: dict) -> None:
    if account.get("provider"):
        found = extensions.find_mail_provider(name=account["provider"])
        if not found or not found[1].bcc:
            raise MailError(
                "This email extension has not advertised private Bcc support. "
                "Update it or choose another From account; nothing was sent.")


def composer_accounts() -> dict:
    """Only the addresses and send capabilities (never credentials)."""
    accounts = []
    for raw in _raw_accounts():
        if not _connected(raw):
            continue
        account = _shown(raw)
        if account.get("provider_missing"):
            continue
        found = (extensions.find_mail_provider(name=account["provider"])
                 if account.get("provider") else None)
        accounts.append({"address": account["address"],
                         "label": account.get("provider_label", ""),
                         "bcc": not account.get("provider") or
                         bool(found and found[1].bcc)})
    default = default_address()
    if default not in {a["address"] for a in accounts}:
        default = accounts[0]["address"] if accounts else ""
    return {"accounts": accounts, "default": default}


def send(message: EmailMessage) -> str:
    """Send MESSAGE, as compose() made it, through the account it is
    from. Who it went to."""

    account = _account(str(message["From"] or ""))
    if message.get("Bcc"):
        _check_bcc(account)
    recipients = ", ".join(str(message.get(key) or "")
                           for key in ("To", "Cc", "Bcc") if message.get(key))
    if account["provider"]:
        # The provider explicitly declares support for Bcc. It must map
        # those recipients into its private envelope, not forward the header.
        said = _call(account, "send", raw=message.as_string()).get("text")
        return str(said or recipients)
    port = account["smtp_port"]
    context = ssl.create_default_context()
    try:
        if port == 465:
            server = smtplib.SMTP_SSL(
                account["smtp_host"], port, context=context,
                timeout=TIMEOUT_SECONDS,
            )
        else:
            server = smtplib.SMTP(
                account["smtp_host"], port, timeout=TIMEOUT_SECONDS,
            )
            server.starttls(context=context)
        with server:
            server.login(account["address"], account["password"])
            refused = server.send_message(message)
            if refused:
                raise MailError("Some recipients were refused: " +
                                ", ".join(refused) + ". Other recipients "
                                "may have received the email; check Sent.")
    except smtplib.SMTPAuthenticationError:
        raise MailError(
            f"{account['smtp_host']} refused the login. Use an app "
            "password, not the account's own."
        ) from None
    except (OSError, smtplib.SMTPException) as e:
        raise MailError(
            f"Sending through {account['smtp_host']} failed: {e}"
        ) from None
    return recipients
