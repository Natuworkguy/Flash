"""Signing in to websites with a login the user keeps in a password
manager, only when they have turned that on.

Two places a login can come from, each off until the user turns it on
in Settings, Sign-in:

- 1Password, through its own command-line tool, op. With the app's
  Integrate with 1Password CLI setting on, op asks the app, and the app
  asks the user to unlock it (Touch ID, Windows Hello or its password).
- The macOS Keychain, through the system's own security tool: website
  passwords in the login keychain. macOS asks the user to allow each
  one it hands over. Passwords in the Passwords app that sync with
  iCloud are kept where only Apple's own apps can read them, so they
  are not found here.

Flash asks the user before every sign-in, naming the site and the
account, and types the password only into a page on https whose address
is the login's own site or a part of it (browser.sign_in). The password
is read at that moment and held in memory only: the vault hides it from
everything a tool says (vault.hide), so the model, the screen, a log or
a saved chat never has it.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess  # nosec B404
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Optional
from urllib.parse import urlsplit

ONEPASSWORD = "1password"
KEYCHAIN = "keychain"
SETTINGS = {
    ONEPASSWORD: "SIGN_IN_1PASSWORD",
    KEYCHAIN: "SIGN_IN_KEYCHAIN",
}
NAMES = {ONEPASSWORD: "1Password", KEYCHAIN: "the Keychain"}
TITLES = {ONEPASSWORD: "1Password", KEYCHAIN: "Keychain"}
ON = ("1", "on", "true", "yes")

# Long enough for the user to unlock 1Password or answer macOS's
# question; a listing asks nothing once the app is unlocked.
ASK_SECONDS = 120
# Shorter than this, a password is too likely to turn up in ordinary text
# for it to be hidden from what tools say, so it is not typed.
SHORTEST = 4
# Where op lives when Flash was started from the Dock, with no shell's
# PATH to find it on.
OP_PLACES = (
    "/opt/homebrew/bin/op",
    "/usr/local/bin/op",
)
SECURITY = "/usr/bin/security"


class SignInError(Exception):
    """Why a login could not be found or read."""


@dataclass(frozen=True)
class Login:
    """A saved login, without its password: which site, which account,
    and where to read the password from when the user says yes."""

    source: str
    host: str
    account: str
    title: str
    ref: tuple[str, ...]

    def label(self) -> str:
        return self.account or self.title or "(no username)"


# --- Settings -------------------------------------------------------------


def _on(name: str) -> bool:
    return (os.environ.get(name) or "").strip().lower() in ON


def mac() -> bool:
    return sys.platform == "darwin"


def turned_on(source: str) -> bool:
    """Whether the user has turned SOURCE on: the Keychain only on a
    Mac."""

    if source == KEYCHAIN and not mac():
        return False
    return source in SETTINGS and _on(SETTINGS[source])


def sources_on() -> list[str]:
    return [s for s in SETTINGS if turned_on(s)]


def enabled() -> bool:
    """Whether Flash may sign in at all: some source is on."""

    return bool(sources_on())


def set_source(source: str, on: bool) -> dict:
    """Turns SOURCE on or off, kept in the env file, and returns
    status()."""

    from .envfile import set_env_var
    from .paths import ENV_PATH

    if source not in SETTINGS:
        raise SignInError(f"There is no sign-in source called {source!r}.")
    value = "1" if on else "0"
    os.environ[SETTINGS[source]] = value
    set_env_var(ENV_PATH, SETTINGS[source], value)
    return status()


def _op() -> Optional[str]:
    found = shutil.which("op")
    if found:
        return found
    for place in OP_PLACES:
        if Path(place).is_file() and os.access(place, os.X_OK):
            return place
    return None


def _note(source: str) -> tuple[bool, str]:
    """Whether SOURCE can be read on this computer, and what to do if
    not."""

    if source == ONEPASSWORD:
        if _op():
            return True, ("Uses the 1Password CLI. In the 1Password app, "
                          "turn on Settings > Developer > Integrate with "
                          "1Password CLI.")
        return False, ("Install the 1Password CLI (op), then turn on "
                       "Settings > Developer > Integrate with 1Password CLI "
                       "in the 1Password app.")
    if not mac():
        return False, "The Keychain is only on a Mac."
    if not Path(SECURITY).exists():
        return False, "This Mac has no security tool to read the Keychain."
    return True, ("Reads website passwords in your login keychain. Ones "
                  "that sync with iCloud, in the Passwords app, can't be "
                  "read by other apps.")


def status() -> dict:
    """What Settings, Sign-in shows: each source, on or off, and whether
    it can work here."""

    shown = []
    for source in SETTINGS:
        ready, note = _note(source)
        shown.append({
            "key": source, "name": TITLES[source],
            "on": turned_on(source), "ready": ready, "note": note,
        })
    return {"sources": shown}


# --- Which site a page or a login is for ----------------------------------


def host_of(url: str) -> str:
    """The host URL names, lowercased and without a leading www."""

    url = str(url or "").strip()
    if not url:
        return ""
    if "://" not in url:
        url = "https://" + url
    try:
        host = (urlsplit(url).hostname or "").lower().rstrip(".")
    except ValueError:
        return ""
    return host[4:] if host.startswith("www.") else host


def covers(saved: str, page: str) -> bool:
    """Whether a login saved for SAVED may be typed into a page on PAGE:
    the same site, or a part of it (accounts.example.com for
    example.com). Never the other way round, and never a site that only
    ends in the same letters."""

    saved, page = host_of(saved), host_of(page)
    if not saved or not page or "." not in saved:
        return False
    return page == saved or page.endswith("." + saved)


def secure(url: str) -> bool:
    """Whether a page at URL may be given a password: https only."""

    try:
        return urlsplit(str(url or "")).scheme.lower() == "https"
    except ValueError:
        return False


# --- Running the tools ----------------------------------------------------

Runner = Callable[[list[str], int], tuple[int, str, str]]


def _run(argv: list[str],
         seconds: int = ASK_SECONDS) -> tuple[int, str, str]:
    """ARGV's exit code, output and errors. Nothing it prints is logged."""

    try:
        done = subprocess.run(  # nosec B603 -- fixed programs, no shell
            argv, capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=seconds, check=False,
            stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return 124, "", "It took too long to answer."
    except OSError as exc:
        return 127, "", str(exc)
    return done.returncode, done.stdout, done.stderr


# Tests put a fake in its place.
runner: dict[str, Runner] = {"run": _run}


def _call(argv: list[str],
          seconds: int = ASK_SECONDS) -> tuple[int, str, str]:
    return runner["run"](argv, seconds)


def _first(text: str) -> str:
    for line in str(text or "").splitlines():
        line = re.sub(r"^\[\w+\]\s*(\d{4}/\d\d/\d\d \S+\s*)?", "",
                      line.strip())
        if line:
            return line[:200]
    return ""


# --- 1Password ------------------------------------------------------------


def _op_says(code: int, err: str) -> str:
    said = _first(err)
    if code == 124:
        return "1Password did not answer in time. Unlock it and try again."
    low = said.lower()
    if "dismissed" in low or "cancel" in low or "denied" in low:
        return "The unlock was turned down in 1Password."
    if "not currently signed in" in low or "no accounts" in low or (
            "integration" in low) or "authorization" in low:
        return ("1Password did not let Flash in: open the 1Password app, "
                "turn on Settings > Developer > Integrate with 1Password "
                "CLI, and unlock it" + (f" ({said})" if said else "") + ".")
    return "1Password could not answer" + (f": {said}" if said else ".")


def _item_hosts(item: dict) -> list[str]:
    hosts = []
    urls = item.get("urls")
    if isinstance(urls, list):
        for entry in urls:
            href = entry.get("href") if isinstance(entry, dict) else entry
            if isinstance(href, str):
                hosts.append(host_of(href))
    elif isinstance(item.get("url"), str):
        hosts.append(host_of(item["url"]))
    return [h for h in hosts if h]


def _op_logins(page_host: str) -> list[Login]:
    op = _op()
    if not op:
        raise SignInError("The 1Password CLI (op) is not installed.")
    code, out, err = _call([op, "item", "list", "--categories", "Login",
                            "--format", "json"])
    if code:
        raise SignInError(_op_says(code, err))
    try:
        items = json.loads(out or "[]")
    except ValueError as exc:
        raise SignInError("1Password's list could not be read.") from exc
    found = []
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        hosts = [h for h in _item_hosts(item) if covers(h, page_host)]
        if not hosts:
            continue
        vault = item.get("vault") if isinstance(item.get("vault"), dict) \
            else {}
        found.append(Login(
            source=ONEPASSWORD, host=hosts[0],
            account=str(item.get("additional_information") or "").strip(),
            title=str(item.get("title") or "").strip(),
            ref=(str(item["id"]), str(vault.get("id") or ""))))
    return found


def _op_field(fields: list, purpose: str, name: str) -> str:
    for field in fields:
        if not isinstance(field, dict):
            continue
        if str(field.get("purpose") or "").upper() == purpose or (
                str(field.get("id") or "").lower() == name):
            value = field.get("value")
            if isinstance(value, str) and value:
                return value
    return ""


def _op_secret(login: Login) -> tuple[str, str]:
    op = _op()
    if not op:
        raise SignInError("The 1Password CLI (op) is not installed.")
    item, vault = login.ref
    argv = [op, "item", "get", item, "--format", "json"]
    if vault:
        argv += ["--vault", vault]
    code, out, err = _call(argv)
    if code:
        raise SignInError(_op_says(code, err))
    try:
        fields = json.loads(out or "{}").get("fields") or []
    except (ValueError, AttributeError) as exc:
        raise SignInError("1Password's login could not be read.") from exc
    return (_op_field(fields, "USERNAME", "username") or login.account,
            _op_field(fields, "PASSWORD", "password"))


# --- The Keychain ---------------------------------------------------------

_ATTRIBUTE = re.compile(r'^\s*"(\w{4})"<\w+>=(.*)$')


def _keychain_value(raw: str) -> str:
    raw = raw.strip()
    if raw.startswith("0x"):
        digits = raw[2:].split()[0] if raw[2:].strip() else ""
        try:
            return bytes.fromhex(digits).decode("utf-8", "replace")
        except ValueError:
            return ""
    if raw.startswith('"') and raw.endswith('"') and len(raw) >= 2:
        return raw[1:-1]
    return ""


def _keychain_items(dump: str) -> list[dict]:
    """The website passwords in `security dump-keychain`'s output, by
    their attributes: never a password, which it does not print."""

    items: list[dict] = []
    current: Optional[dict] = None
    for line in dump.splitlines():
        if line.startswith("keychain:"):
            current = {"class": ""}
            items.append(current)
            continue
        if current is None:
            continue
        if line.startswith("class:"):
            current["class"] = line.split(":", 1)[1].strip().strip('"')
            continue
        found = _ATTRIBUTE.match(line)
        if found:
            current[found.group(1)] = _keychain_value(found.group(2))
    return [i for i in items if i.get("class") == "inet" and i.get("srvr")]


def _keychain_says(code: int, err: str) -> str:
    said = _first(err)
    if code == 124:
        return "macOS did not get an answer in time."
    if code == 44 or "could not be found" in said.lower():
        return "That password is not in the Keychain any more."
    if code in (45, 51, 128) or "interaction" in said.lower() or (
            "denied" in said.lower() or "cancel" in said.lower()):
        return "macOS was told not to hand over that password."
    return "The Keychain could not answer" + (f": {said}" if said else ".")


def _keychain_logins(page_host: str) -> list[Login]:
    if not mac():
        raise SignInError("The Keychain is only on a Mac.")
    code, out, err = _call([SECURITY, "dump-keychain"], 30)
    if code:
        raise SignInError(_keychain_says(code, err))
    found = []
    seen = set()
    for item in _keychain_items(out):
        server = item["srvr"]
        if not covers(server, page_host):
            continue
        if item.get("ptcl") not in (None, "", "htps", "http"):
            continue
        key = (server, item.get("acct", ""))
        if key in seen:
            continue
        seen.add(key)
        found.append(Login(
            source=KEYCHAIN, host=host_of(server),
            account=item.get("acct", ""), title=server,
            ref=(server, item.get("acct", ""))))
    return found


def _keychain_secret(login: Login) -> tuple[str, str]:
    server, account = login.ref
    argv = [SECURITY, "find-internet-password", "-s", server]
    if account:
        argv += ["-a", account]
    code, out, err = _call(argv + ["-w"])
    if code:
        raise SignInError(_keychain_says(code, err))
    return account, out.rstrip("\r\n")


# --- What tools.sign_in uses ----------------------------------------------


def logins(page_host: str) -> tuple[list[Login], list[str]]:
    """The saved logins for a page on PAGE_HOST, from every source that
    is on, and why any source could not be read."""

    found: list[Login] = []
    problems: list[str] = []
    for source in sources_on():
        try:
            if source == ONEPASSWORD:
                found += _op_logins(page_host)
            else:
                found += _keychain_logins(page_host)
        except SignInError as exc:
            problems.append(f"{TITLES[source]}: {exc}")
    return found, problems


def pick(found: list[Login], account: str = "") -> list[Login]:
    """The logins that ACCOUNT names (its username, or the login's title),
    or all of them when it names none."""

    wanted = str(account or "").strip().lower()
    if not wanted:
        return found
    exact = [f for f in found
             if wanted in (f.account.lower(), f.title.lower())]
    return exact or [f for f in found if wanted in f.account.lower()
                     or wanted in f.title.lower()]


def secret(login: Login) -> tuple[str, str]:
    """LOGIN's username and password, read now: the password manager
    asks the user first. Raises SignInError."""

    if not turned_on(login.source):
        raise SignInError(f"Signing in with {NAMES[login.source]} is off.")
    if login.source == ONEPASSWORD:
        username, password = _op_secret(login)
    else:
        username, password = _keychain_secret(login)
    if not password:
        raise SignInError(f"{TITLES[login.source]} has no password saved "
                          "for that login.")
    if len(password) < SHORTEST:
        raise SignInError("That password is too short for Flash to keep "
                          "it hidden, so it was not typed.")
    return username, password
