"""Other Flash servers, opened from this one.

Flash on another computer, or an organization's, is added by the link it
gives out ("Open on phone", an invite) or by its address, and opened from
the Flash servers page (web/servers.html) in this same window.

Each one is reached through a small server of its own here, on this
computer only (http://localhost:PORT), which hands every request on to
the other Flash and its answer back. That way:

- the page is a page on this computer, so the microphone and the camera
  work, which a browser refuses a plain http address on the network;
- the other Flash sees one signed-in browser, as when its own link is
  opened. What it lets that person see and do is its own to decide, and
  its sign-in is its own page: a password typed there goes to it and is
  kept nowhere here;
- the key it signs this computer in with is kept in the vault, never in
  the browser.

The other Flash's page is its own program, so it is given nothing of this
one: it runs under another name (localhost, not 127.0.0.1) and port, so
this Flash's cookies don't come along and none of its requests are taken
here; it isn't told which other servers there are; and what the browser
sends for this computer (cookies) is never handed on. All it has of this
Flash is a link back to the page.
"""

from __future__ import annotations

import contextlib
import hashlib
import html
import http.client
import ipaddress
import json
import os
import re
import secrets
import select
import socket
import ssl
import threading
import time
import urllib.request
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from http import HTTPStatus
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any, Optional
from urllib.parse import parse_qs, quote, unquote, urlencode, urlsplit

from . import paths, vault, workspace
from .quickbind import QuickServer

FILE = "servers.json"
# Whose the keys are, in the vault's private part.
OWNER = "flash-servers"

MAX_SERVERS = 30
MAX_ADDRESSES = 12
NAME_CHARS = 40
# What one with only a number for an address is called, until it says.
UNNAMED = "Flash at "
# The name the forwarders answer to. Not 127.0.0.1, which this Flash's own
# page is opened under: cookies ignore the port, and go by the name.
HOST = "localhost"
# Where a forwarder's own few pages are, out of the way of Flash's.
OWN = "/flash-gate/"
CHIP = Path(__file__).resolve().parent / "web" / "server-chip.js"

CONNECT_SECONDS = 6
LOOK_SECONDS = 8
# A command can take as long as what it does; the event stream says
# something every 15 seconds.
ANSWER_SECONDS = 900
STREAM_SECONDS = 50
# How long a connection may wait to be used again.
IDLE_SECONDS = 15
# How long an opening link lasts, unused, and how many browsers a server
# stays open in.
OPEN_SECONDS = 60
MAX_KEYS = 12
MAX_PAGE = 32 * 1024 * 1024
MAX_SMALL = 2 * 1024 * 1024
CHUNK = 64 * 1024

# What of a request is handed on, besides X-Flash-*.
SENT_ON = {
    "accept", "accept-language", "content-type", "content-length",
    "user-agent", "range", "if-range", "if-none-match", "if-modified-since",
    "last-event-id", "cache-control",
}
# What of an answer is not: what is between two ends of one connection,
# what only means something for the other server's own address, and what
# would let another page read it.
NOT_HANDED_BACK = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-connection",
    "te", "trailer", "transfer-encoding", "upgrade", "content-length",
    "set-cookie", "strict-transport-security", "alt-svc", "clear-site-data",
    "date", "server", "location", "service-worker-allowed",
    "public-key-pins", "report-to", "nel",
}
# The other server's page may ask its own server, and https sites as it
# always could, but not whatever else answers on this computer.
PAGE_POLICY = "connect-src 'self' https: wss: blob: data:"

_SHARED_ADDRESSES = ipaddress.ip_network("100.64.0.0/10")
_TOKEN = re.compile(r"^[A-Za-z0-9_-]{16,128}$")
_CODE = re.compile(r"^[A-Za-z0-9_-]{8,128}$")


class ServerError(ValueError):
    """Something about another server that can't be done, in words for the
    page."""


class Unreachable(ServerError):
    """Nothing answered at an address."""


class InTheClear(ServerError):
    """The way there isn't encrypted: added only once the user says so."""


_lock = threading.RLock()
_gates: dict[str, Gate] = {}
# nonce -> (server id, path to open, until)
_openings: dict[str, tuple[str, str, float]] = {}
# This Flash's own address, for the way back.
_home = ""


# --- The list ----------------------------------------------------------


def _path() -> Path:
    return workspace.store() / FILE


def _read() -> dict:
    try:
        found = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        found = {}
    if not isinstance(found, dict):
        found = {}
    found["servers"] = [
        s for s in found.get("servers") or []
        if isinstance(s, dict) and s.get("id") and s.get("addresses")
    ]
    found["retired"] = [p for p in found.get("retired") or []
                        if isinstance(p, int)]
    return found


def _write(data: dict) -> None:
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_suffix(".json.partial")
    partial.write_text(json.dumps(data, indent=1), encoding="utf-8")
    with contextlib.suppress(OSError):
        partial.chmod(0o600)
    paths.replace(partial, path)


def _find(data: dict, server_id: str) -> dict:
    for s in data["servers"]:
        if s["id"] == server_id:
            return s
    raise ServerError("That server isn't on the list any more.")


def _change(server_id: str, **new: Any) -> dict:
    with _lock:
        data = _read()
        found = _find(data, server_id)
        found.update(new)
        _write(data)
        return dict(found)


def get(server_id: str) -> dict:
    return _find(_read(), server_id)


def _clean_name(name: Any) -> str:
    return " ".join(str(name or "").split())[:NAME_CHARS]


# --- The key each server gave ------------------------------------------


def _jar(server_id: str) -> dict[str, str]:
    try:
        found = json.loads(vault.kept(OWNER, server_id) or "{}")
    except ValueError:
        return {}
    return {str(k): str(v) for k, v in found.items()} \
        if isinstance(found, dict) else {}


def _keep_jar(server_id: str, jar: dict[str, str]) -> None:
    if jar:
        vault.keep(OWNER, server_id, json.dumps(jar))
    else:
        vault.unkeep(OWNER, server_id)


def _taken_in(jar: dict[str, str], given: list[str]) -> dict[str, str]:
    """JAR once the Set-Cookie headers GIVEN are in it."""

    jar = dict(jar)
    for header in given:
        try:
            cookies = SimpleCookie(header)
        except CookieError:
            continue
        for name, morsel in cookies.items():
            if not morsel.value or morsel["max-age"] in ("0", 0):
                jar.pop(name, None)
            else:
                jar[name] = morsel.value
    return jar


def _cookie_header(jar: dict[str, str]) -> str:
    return "; ".join(f"{k}={v}" for k, v in jar.items())


# --- Addresses and links -------------------------------------------------


def origin(typed: str) -> str:
    """TYPED as "http://name:port", or ServerError."""

    try:
        parts = urlsplit(typed.strip())
        host, port = (parts.hostname or "").lower(), parts.port
    except ValueError:
        host, port, parts = "", None, urlsplit("")
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https") or not host or \
            re.search(r"[\s/\\@%<>\"']", host):
        raise ServerError(f"{typed.strip()[:80]!r} isn't an address, like "
                          "https://flash.example.com or 192.168.1.20.")
    if parts.username or parts.password:
        raise ServerError("Leave the name and password out of the address: "
                          "the other Flash asks for them itself.")
    shown = f"[{host}]" if ":" in host else host
    if port in (None, 443 if scheme == "https" else 80):
        return f"{scheme}://{shown}"
    return f"{scheme}://{shown}:{port}"


def _numeric(host: str) -> Optional[Any]:
    try:
        return ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return None


def nearby(address: str) -> bool:
    """Whether ADDRESS is on this computer, its own network or a private
    one between the user's devices, by its number or its kind of name."""

    host = urlsplit(address).hostname or ""
    number = _numeric(host)
    if number is not None:
        return number.is_private or number.is_loopback \
            or number.is_link_local or (
                number.version == 4 and number in _SHARED_ADDRESSES)
    return "." not in host or host.endswith((".local", ".lan", ".home.arpa",
                                             ".internal"))


def _stays_private(address: str) -> bool:
    """As nearby(), with a name looked up."""

    if nearby(address):
        return True
    host = urlsplit(address).hostname or ""
    try:
        found = {str(info[4][0]) for info in socket.getaddrinfo(
            host, None, type=socket.SOCK_STREAM)}
    except (OSError, UnicodeError):
        return False
    return bool(found) and all(
        nearby(f"http://[{ip}]" if ":" in ip else f"http://{ip}")
        for ip in found)


def read_link(text: str, port: int) -> tuple[list[str], str, str]:
    """What the user pasted: (addresses to try, token, invite code).

    Flash's own link, an invite's, an invite's code as a link for the app
    (flash://join), or an address, whole or only a name; PORT is the one
    Flash usually serves on."""

    text = str(text or "").strip()
    if not text:
        raise ServerError("Paste the other Flash's link, or type its "
                          "address.")
    if len(text) > 4000 or any(c.isspace() for c in text):
        raise ServerError("That isn't one link or address.")
    if text.lower().startswith("flash:"):
        query = parse_qs(urlsplit(text).query)
        code = (query.get("invite") or query.get("code") or [""])[0]
        if not text.lower().startswith("flash://join") or \
                not query.get("a") or not _CODE.match(code):
            raise ServerError("That isn't an invite to a Flash.")
        found = []
        for given in query["a"][:MAX_ADDRESSES]:
            with contextlib.suppress(ServerError):
                found.append(origin(given))
        if not found:
            raise ServerError("That invite has no address in it.")
        return list(dict.fromkeys(found)), "", code

    if "://" not in text:
        # Only a name: on the user's own network Flash is plain http, and
        # anywhere else it is https, as a tunnel or an organization has it.
        named = origin(f"http://{text}")
        rest = text.partition("/")[2]
        has_port = urlsplit(f"http://{text}").port is not None
        bare = named.partition("://")[2]
        if nearby(named):
            tries = [named] if has_port else [f"http://{bare}:{port}", named]
            tries.append(f"https://{bare}")
        elif has_port:
            tries = [f"https://{bare}", f"http://{bare}"]
        else:
            tries = [f"https://{bare}", f"http://{bare}:{port}"]
        _, token, code = read_link(f"http://{text}", port) \
            if rest else ([], "", "")
        return tries, token, code

    parts = urlsplit(text)
    query = parse_qs(parts.query)
    address = origin(text)
    token = (query.get("token") or [""])[0]
    code = (query.get("code") or [""])[0] \
        if parts.path.rstrip("/") == "/join" else ""
    if (token and not _TOKEN.match(token)) or (code and
                                               not _CODE.match(code)):
        raise ServerError("That link isn't whole. Copy it again.")
    return [address], token, code


# --- Asking the other server ---------------------------------------------


_tls: Optional[ssl.SSLContext] = None


def _context() -> ssl.SSLContext:
    """What a certificate is checked against: this computer's own list,
    which has an organization's, and the public one beside it, for a
    Python that comes with none."""

    global _tls  # pylint: disable=W0603
    if _tls is None:
        made = ssl.create_default_context()
        with contextlib.suppress(ImportError, OSError):
            import certifi

            made.load_verify_locations(certifi.where())
        _tls = made
    return _tls


def _proxy(address: str) -> Optional[Any]:
    """The proxy this computer goes through for ADDRESS, when it does: an
    https address outside the user's own network."""

    if not address.startswith("https://") or nearby(address):
        return None
    host = urlsplit(address).hostname or ""
    try:
        given = urllib.request.getproxies().get("https", "")
        if not given or urllib.request.proxy_bypass(host):
            return None
        parts = urlsplit(given if "://" in given else f"http://{given}")
        return parts if parts.scheme == "http" and parts.hostname else None
    except (OSError, ValueError):
        return None


def connect(address: str, seconds: float = CONNECT_SECONDS
            ) -> http.client.HTTPConnection:
    """An open connection to ADDRESS. Unreachable, with why, for none."""

    parts = urlsplit(address)
    host = parts.hostname or ""
    shown = parts.netloc
    port = parts.port or (443 if parts.scheme == "https" else 80)
    made: http.client.HTTPConnection
    if parts.scheme == "https":
        proxy = _proxy(address)
        if proxy is not None:
            made = http.client.HTTPSConnection(
                proxy.hostname, proxy.port or 80, timeout=seconds,
                context=_context())
            headers = {}
            if proxy.username:
                import base64

                said = f"{unquote(proxy.username)}:" \
                    f"{unquote(proxy.password or '')}"
                headers["Proxy-Authorization"] = "Basic " + \
                    base64.b64encode(said.encode()).decode()
            made.set_tunnel(host, port, headers)
        else:
            made = http.client.HTTPSConnection(
                host, port, timeout=seconds, context=_context())
    else:
        made = http.client.HTTPConnection(host, port, timeout=seconds)
    try:
        made.connect()
    except ssl.SSLCertVerificationError as exc:
        made.close()
        raise Unreachable(
            f"{shown} answered with a certificate this computer doesn't "
            f"trust ({exc.verify_message}).") from None
    except ssl.SSLError:
        made.close()
        raise Unreachable(f"{shown} doesn't answer over https.") from None
    except socket.gaierror:
        made.close()
        raise Unreachable(
            f"This computer can't find {host}. Check the name.") from None
    except TimeoutError:
        made.close()
        raise Unreachable(
            f"{shown} didn't answer. Is Flash running there, and open to "
            "the network (Settings, General, Network)?") from None
    except (OSError, UnicodeError, http.client.HTTPException) as exc:
        made.close()
        why = getattr(exc, "strerror", "") or str(exc) or "no answer"
        raise Unreachable(f"Nothing answered at {shown} ({why}).") from None
    return made


def _ask(address: str, method: str, path: str, jar: dict[str, str],
         agent: str = "", body: Optional[dict] = None,
         seconds: float = LOOK_SECONDS) -> tuple[int, Any, bytes]:
    """One small question to the Flash at ADDRESS: (status, headers, the
    start of what it said)."""

    made = connect(address, min(seconds, CONNECT_SECONDS))
    try:
        if made.sock is not None:
            made.sock.settimeout(seconds)
        headers = {"Host": urlsplit(address).netloc,
                   "User-Agent": agent or "Flash",
                   "Accept-Encoding": "identity", "Connection": "close"}
        if jar:
            headers["Cookie"] = _cookie_header(jar)
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
            headers["Origin"] = address
        made.request(method, path, body=data, headers=headers)
        got = made.getresponse()
        return got.status, got.headers, got.read(MAX_SMALL)
    except TimeoutError:
        raise Unreachable(f"{urlsplit(address).netloc} stopped answering."
                          ) from None
    except (OSError, http.client.HTTPException):
        raise Unreachable(f"{urlsplit(address).netloc} hung up."
                          ) from None
    finally:
        made.close()


def _said(data: bytes) -> dict:
    try:
        found = json.loads(data)
    except ValueError:
        return {}
    return found if isinstance(found, dict) else {}


def look(address: str, jar: Optional[dict[str, str]] = None) -> str:
    """Whether a Flash is at ADDRESS: "in" when JAR's key still opens it,
    "out" when it wants a sign-in. ServerError, with why, for neither."""

    status, headers, data = _ask(address, "GET", "/api/state?lite=1",
                                 jar or {})
    shown = urlsplit(address).netloc
    kind = str(headers.get("Content-Type", ""))
    told = _said(data) if "json" in kind else {}
    if status == HTTPStatus.OK and "json" in kind and data[:1] == b"{":
        return "in"
    if status in (HTTPStatus.UNAUTHORIZED, HTTPStatus.FORBIDDEN) \
            and told.get("error"):
        return "out"
    if status == HTTPStatus.MISDIRECTED_REQUEST and told.get("error"):
        # In its own words: it says which setting there lets this in.
        raise ServerError(f"The Flash at {shown} turned this away: "
                          f"{str(told['error'])[:400]}")
    if status in (502, 503, 504, 530):
        raise Unreachable(f"{shown} is there, but the Flash behind it isn't "
                          "answering.")
    raise ServerError(f"What answers at {shown} isn't Flash.")


def _ask_all(addresses: list[str]) -> list[tuple[str, Any]]:
    """look() at each of ADDRESSES at once: each with its answer to come,
    so that one that hangs holds nobody up who has another."""

    pool = ThreadPoolExecutor(max_workers=max(1, min(8, len(addresses))))
    asked = [(a, pool.submit(look, a)) for a in addresses]
    pool.shutdown(wait=False)
    return asked


def _first_flash(tries: list[str]) -> tuple[str, str]:
    """The first of TRIES, in their order, a Flash answers at, and what
    look() said of it."""

    problems: list[ServerError] = []
    for address, answer in _ask_all(tries):
        try:
            return address, answer.result()
        except ServerError as exc:
            problems.append(exc)
    # What a server said of itself is worth more than no answer.
    raise next((p for p in problems if not isinstance(p, Unreachable)),
               problems[0])


def _shared(address: str) -> bool:
    """Whether the Flash at ADDRESS has people of its own, who sign in
    with a name."""

    status, _, data = _ask(address, "GET", "/signin", {})
    return status == HTTPStatus.OK and b'type="password"' in data


def _sign_in(address: str, token: str, agent: str) -> dict[str, str]:
    """The key the Flash at ADDRESS gives for its link's TOKEN."""

    status, headers, _ = _ask(
        address, "GET", "/?" + urlencode({"token": token}), {}, agent)
    jar = _taken_in({}, headers.get_all("Set-Cookie") or [])
    if status != HTTPStatus.OK or not jar:
        raise ServerError("That link has expired. On the other computer, "
                          "open Flash and copy a new one.")
    return jar


def _learn_addresses(server_id: str) -> None:
    """Ask a server signed in to where else it can be reached, so it is
    still found away from home. Quietly: one that won't say is as good."""

    with contextlib.suppress(Exception):
        found = get(server_id)
        status, _, data = _ask(found["addresses"][0], "POST", "/api/command",
                               _jar(server_id),
                               body={"name": "addresses", "arg": ""})
        if status != HTTPStatus.OK:
            return
        more = []
        for given in _said(data).get("addresses") or []:
            with contextlib.suppress(ServerError):
                address = origin(str(given))
                number = _numeric(urlsplit(address).hostname or "")
                if number is None or not number.is_loopback:
                    more.append(address)
        with _lock:
            now = get(server_id)
            every = list(dict.fromkeys([*now["addresses"], *more]))
            new = {"addresses": every[:MAX_ADDRESSES]}
            name = _name_from(every)
            if name and str(now.get("name")).startswith(UNNAMED):
                new["name"] = name
            _change(server_id, **new)


def _name_from(addresses: list[str]) -> str:
    """What to call a server nobody named: its computer's name, or the
    name of its site."""

    hosts = [urlsplit(a).hostname or "" for a in addresses]
    for host in hosts:
        if host.endswith(".local"):
            return _clean_name(host.removesuffix(".local"))
    for host in hosts:
        if host and _numeric(host) is None:
            return _clean_name(host)
    return ""


# --- What the page does ----------------------------------------------------


def listing() -> list[dict]:
    """Every server, as the page shows it."""

    return [{
        "id": s["id"], "name": s.get("name") or "Flash",
        "address": s["addresses"][0], "addresses": s["addresses"],
        "plain": s["addresses"][0].startswith("http://"),
        "added": s.get("added", 0),
    } for s in _read()["servers"]]


def _free_port(retired: list[int]) -> int:
    """A port of its own for a server, never one another server had: what
    a browser keeps for a page goes by its name and port."""

    for _ in range(50):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        if port not in retired:
            return port
    raise ServerError("This computer has no free port.")


def discover(beacon_port: int, own: set[str], seconds: float = 2.5
             ) -> list[dict]:
    """Listen to existing pairing beacons for a short, user-started search.
    Do not send packets, scan hosts or treat a beacon as authentication."""
    candidates: dict[str, dict] = {}
    until = time.monotonic() + seconds
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as incoming:
            incoming.bind(("", beacon_port))
            while time.monotonic() < until and len(candidates) < 20:
                incoming.settimeout(max(0.01, until - time.monotonic()))
                try:
                    packet, sender = incoming.recvfrom(64)
                except TimeoutError:
                    break
                match = re.fullmatch(rb"FLASH-PAIR ([0-9]{1,5})", packet)
                number = _numeric(sender[0])
                if not match or number is None or number.is_loopback or (
                        sender[0] in own or not number.is_private):
                    continue
                port = int(match[1])
                if not 1 <= port <= 65535:
                    continue
                address = f"http://{sender[0]}:{port}"
                candidates[address] = {"address": address,
                                       "name": f"Flash at {sender[0]}"}
    except OSError:
        raise ServerError("Nearby search is unavailable here. Paste a link "
                          "or enter the address instead.") from None
    return list(candidates.values())


def preview(link: str, *, port: int = 7433, own_token: str = "") -> dict:
    """Find a selected address without transmitting any sign-in secret."""
    tries, token, code = read_link(link, port)
    if token and own_token and secrets.compare_digest(token, own_token):
        raise ServerError("That is this Flash's own link. Copy the one the "
                          "other Flash shows.")
    address, _ = _first_flash(tries)
    # Do not ask for a sign-in or reveal a secret until the user confirms.
    clear = address.startswith("http://") and not _stays_private(address)
    return {
        "address": address, "name": _name_from([address])
        or f"{UNNAMED}{urlsplit(address).hostname}",
        "authorization": "link" if token else "invite" if code else
        "account" if _shared(address) else "link-needed",
        "unencrypted": clear,
    }


def pairing_status(server_id: str) -> dict:
    """Only claim a new browser pairing after its saved key works at the
    current address. A beacon or reachable sign-in page is not enough."""
    found = get(server_id)
    jar = _jar(server_id)
    paired = False
    if jar:
        with contextlib.suppress(ServerError):
            paired = look(found["addresses"][0], jar) == "in"
    return {"id": server_id, "name": found["name"], "paired": paired}


def add(link: str, name: str = "", *, agent: str = "", port: int = 7433,
        own_token: str = "",
        clear: bool = False) -> dict:
    """Add the Flash LINK leads to; {"id", "path"}, where to open it.
    PORT is the one Flash usually serves on; OWN_TOKEN, this Flash's.
    CLEAR: the user said an address that isn't encrypted will do."""

    tries, token, code = read_link(link, port)
    if token and own_token and secrets.compare_digest(token, own_token):
        raise ServerError("That is this Flash's own link. Copy the one the "
                          "other Flash shows.")
    address, _ = _first_flash(tries)
    if not clear and address.startswith("http://") and \
            not _stays_private(address):
        raise InTheClear(
            f"{urlsplit(address).netloc} is on the internet and isn't "
            "encrypted (http, not https), so anyone on the way could read "
            "what you send and sign in as you. Use its https address if it "
            "has one.")
    jar: dict[str, str] = {}
    if token:
        jar = _sign_in(address, token, agent)
        if look(address, jar) != "in":
            raise ServerError("That link did not finish signing in. "
                              "Copy a new link from the other computer.")
    elif not _shared(address):
        if code:
            raise ServerError("That Flash isn't shared with people any "
                              "more, so its invite doesn't work.")
        raise ServerError(
            "That Flash needs its own link. On that computer, open Flash, "
            "choose Open on phone in the sidebar, and copy the link it "
            "shows.")
    addresses = list(dict.fromkeys([address, *(tries if code else [])]))
    given = _clean_name(name)
    with _lock:
        data = _read()
        old = next((s for s in data["servers"]
                    if set(s["addresses"]) & set(addresses)), None)
        if old is not None:
            # Added again: its new link, or another way to the same one.
            old["addresses"] = list(dict.fromkeys(
                [*addresses, *old["addresses"]]))[:MAX_ADDRESSES]
            if given:
                old["name"] = given
            found = old
        else:
            if len(data["servers"]) >= MAX_SERVERS:
                raise ServerError("That is as many servers as the list "
                                  "holds. Remove one first.")
            taken = data["retired"] + [s.get("port") for s in data["servers"]]
            found = {
                "id": secrets.token_hex(4),
                "name": given or _name_from(addresses)
                or f"{UNNAMED}{urlsplit(address).hostname}",
                "addresses": addresses,
                "port": _free_port(taken), "keys": [], "added": time.time(),
            }
            data["servers"].append(found)
        _write(data)
    if jar:
        _set_jar(found["id"], jar)
        _learn_addresses(found["id"])
    return {"id": found["id"], "paired": bool(jar),
            "path": f"/join?code={quote(code)}" if code else "/"}


def _set_jar(server_id: str, jar: dict[str, str]) -> None:
    try:
        _keep_jar(server_id, jar)
    except vault.VaultError as exc:
        raise ServerError(str(exc)) from None
    gate = _gates.get(server_id)
    if gate is not None:
        gate.jar = dict(jar)


def sign_in_again(server_id: str, link: str, *, agent: str = "",
                  port: int = 7433,
                  own_token: str = "",
                  clear: bool = False) -> dict:
    """A new link for a server already on the list."""

    get(server_id)
    made = add(link, agent=agent, port=port, own_token=own_token,
               clear=clear)
    if made["id"] != server_id:
        # The same Flash at an address it wasn't known by: one entry.
        new = get(made["id"])
        jar = _jar(made["id"])
        _drop(made["id"])
        with _lock:
            old = get(server_id)
            _change(server_id, addresses=list(dict.fromkeys(
                [*new["addresses"], *old["addresses"]]))[:MAX_ADDRESSES])
        if jar:
            _set_jar(server_id, jar)
    return {"id": server_id, "path": made["path"]}


def rename(server_id: str, name: str) -> None:
    name = _clean_name(name)
    if not name:
        raise ServerError("A name can't be empty.")
    _change(server_id, name=name)


def _drop(server_id: str) -> None:
    gate = _gates.pop(server_id, None)
    if gate is not None:
        gate.stop()
    with _lock:
        data = _read()
        found = _find(data, server_id)
        data["servers"].remove(found)
        if found.get("port"):
            data["retired"] = [*data["retired"], found["port"]][-500:]
        _write(data)
    with contextlib.suppress(vault.VaultError, OSError):
        vault.unkeep(OWNER, server_id)


def remove(server_id: str) -> None:
    """Take a server off the list, signing this computer out of it first
    when it answers."""

    found, jar = get(server_id), _jar(server_id)
    if jar:
        with contextlib.suppress(ServerError):
            _ask(found["addresses"][0], "POST", "/api/command", jar,
                 body={"name": "people-sign-out", "arg": ""}, seconds=4)
    _drop(server_id)


def check() -> dict[str, dict]:
    """How each server is just now: {id: {"state": "in", "out", "gone" or
    "wrong", "why"}}."""

    def one(s: dict) -> dict:
        jar = _jar(s["id"])
        why = ""
        for number, address in enumerate(s["addresses"]):
            try:
                # The key goes only to the address in use; another one is
                # asked without it (_where makes it the one in use).
                state = look(address, jar if number == 0 else None)
            except Unreachable as exc:
                why = why or str(exc)
                continue
            except ServerError as exc:
                return {"state": "wrong", "why": str(exc)}
            if number and jar:
                state = "in"
            return {"state": state, "why": ""}
        return {"state": "gone", "why": why}

    found = _read()["servers"]
    if not found:
        return {}
    with ThreadPoolExecutor(max_workers=min(8, len(found))) as pool:
        return dict(zip([s["id"] for s in found], pool.map(one, found)))


def start(home: str) -> None:
    """Called as this Flash starts serving at HOME ("http://127.0.0.1:P"):
    every server's forwarder is up again, so a page left open carries on."""

    global _home  # pylint: disable=W0603
    _home = home
    for s in _read()["servers"]:
        with contextlib.suppress(ServerError):
            _gate(s["id"])


def stop() -> None:
    with _lock:
        gates = list(_gates.values())
        _gates.clear()
    for gate in gates:
        gate.stop()


def _gate(server_id: str) -> Gate:
    with _lock:
        found = _gates.get(server_id)
        if found is None:
            s = get(server_id)
            try:
                found = Gate(server_id, int(s.get("port") or 0))
            except OSError:
                # Another program has the port: a new one, for good.
                data = _read()
                port = _free_port(data["retired"] + [
                    x.get("port") for x in data["servers"]])
                _change(server_id, port=port)
                try:
                    found = Gate(server_id, port)
                except OSError as exc:
                    raise ServerError(
                        f"This computer wouldn't open a port ({exc})."
                    ) from None
            _gates[server_id] = found
        return found


def open_link(server_id: str, path: str = "/") -> str:
    """A link, good once and for a minute, that opens a server at PATH in
    the browser it is given to."""

    gate = _gate(server_id)
    now = time.time()
    nonce = secrets.token_urlsafe(24)
    with _lock:
        for old in [n for n, o in _openings.items() if o[2] < now]:
            del _openings[old]
        _openings[nonce] = (server_id, path, now + OPEN_SECONDS)
    return f"http://{HOST}:{gate.port}{OWN}open/{nonce}"


def _take_opening(server_id: str, nonce: str) -> Optional[str]:
    with _lock:
        found = _openings.pop(nonce, None)
    if found is None or found[0] != server_id or found[2] < time.time():
        return None
    return found[1]


def _hashed(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8", "replace")).hexdigest()


# --- The forwarder -------------------------------------------------------


class _Listener(QuickServer):
    daemon_threads = True
    # As the web UI's own (web.Server): on Windows it would share a port.
    allow_reuse_address = os.name != "nt"
    gate: Gate

    def handle_error(self, request, client_address) -> None:
        """A browser that hangs up is nothing to say anything about."""


class _Listener6(_Listener):
    address_family = socket.AF_INET6


class Gate:
    """One server's forwarder, listening on this computer only."""

    def __init__(self, server_id: str, port: int) -> None:
        self.id = server_id
        self.jar = _jar(server_id)
        self._lock = threading.Lock()
        # address -> connections open and unused, and since when
        self._idle: list[tuple[str, Any, float]] = []
        first = _Listener(("127.0.0.1", port), _Handler)
        self.stopped = False
        self.port = first.server_address[1]
        self._listeners: list[_Listener] = [first]
        # "localhost" is ::1 as well, and a browser may try that first:
        # answered too, so it waits for nothing and no other program can
        # answer there for this one.
        with contextlib.suppress(OSError):
            self._listeners.append(_Listener6(("::1", self.port), _Handler))
        for listener in self._listeners:
            listener.gate = self
            threading.Thread(target=listener.serve_forever,
                             kwargs={"poll_interval": 0.5}, daemon=True,
                             name=f"flash-server-{server_id}").start()

    def stop(self) -> None:
        self.stopped = True
        for listener in self._listeners:
            threading.Thread(target=self._close, args=(listener,),
                             daemon=True).start()
        with self._lock:
            idle, self._idle = self._idle, []
        for _, made, _ in idle:
            made.close()

    @staticmethod
    def _close(listener: _Listener) -> None:
        listener.shutdown()
        listener.server_close()

    # Which browsers this server is open in ----------------------------

    @property
    def cookie_name(self) -> str:
        return f"flash_gate_{self.id}"

    def let_in(self) -> str:
        """A key for the browser an opening link was used in."""

        key = secrets.token_urlsafe(24)
        with _lock:
            keys = [*(get(self.id).get("keys") or []), _hashed(key)]
            _change(self.id, keys=keys[-MAX_KEYS:])
        return key

    def knows(self, key: str) -> bool:
        if not key:
            return False
        try:
            return _hashed(key) in (get(self.id).get("keys") or [])
        except ServerError:
            return False

    # Connections to the server ------------------------------------------

    def _reused(self, address: str) -> Optional[Any]:
        """A connection to ADDRESS still open and quiet, if there is one."""

        now = time.monotonic()
        with self._lock:
            keep, found, close = [], None, []
            for entry in self._idle:
                if now - entry[2] > IDLE_SECONDS or entry[1].sock is None:
                    close.append(entry[1])
                elif found is None and entry[0] == address:
                    # Something to read before anything was asked: it is
                    # hanging up.
                    try:
                        said = select.select([entry[1].sock], [], [], 0)[0]
                    except (OSError, ValueError):
                        said = [1]
                    if said:
                        close.append(entry[1])
                    else:
                        found = entry[1]
                else:
                    keep.append(entry)
            self._idle = keep
        for made in close:
            made.close()
        return found

    def give_back(self, address: str, made: Any) -> None:
        with self._lock:
            if len(self._idle) < 8:
                self._idle.append((address, made, time.monotonic()))
                return
        made.close()

    def connection(self) -> tuple[str, Any]:
        """(address, an open connection to the server there): the address
        in use, or the first of its others that a Flash answers at, which
        is then the one in use."""

        addresses = list(get(self.id)["addresses"])
        address = addresses[0]
        made = self._reused(address)
        if made is not None:
            return address, made
        try:
            return address, connect(address)
        except Unreachable as exc:
            why = exc
        # Every other address of its own at once, asked without the key
        # first: on another network the same number can be someone else's.
        others = addresses[1:]
        if not others:
            raise why
        for other, answer in _ask_all(others):
            try:
                answer.result()
                made = connect(other)
            except ServerError:
                continue
            _change(self.id, addresses=[
                other, *(a for a in addresses if a != other)])
            return other, made
        raise why

    def keep_cookies(self, given: list[str]) -> None:
        if not given:
            return
        with self._lock:
            jar = _taken_in(self.jar, given)
            changed, was_out = jar != self.jar, not self.jar
            self.jar = jar
        if changed:
            with contextlib.suppress(vault.VaultError, OSError):
                _keep_jar(self.id, jar)
            if jar and was_out:
                # Just signed in, on the server's own page.
                threading.Thread(target=_learn_addresses, args=(self.id,),
                                 daemon=True).start()


_PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Flash</title><style>
body{{margin:0;min-height:100vh;display:grid;place-items:center;
background:#262624;color:#f5f4ef;font:15px/1.6 -apple-system,system-ui,
sans-serif;padding:24px;box-sizing:border-box}}
@media (prefers-color-scheme:light){{body{{background:#faf9f5;
color:#1f1e1d}}}}
main{{width:min(100%,420px);display:flex;flex-direction:column;gap:16px}}
h1{{font-size:22px;margin:0}}p{{margin:0;opacity:.75}}
.row{{display:flex;flex-wrap:wrap;gap:12px;margin-top:4px}}
a{{font-weight:600;border-radius:12px;padding:10px 18px;color:inherit;
text-decoration:none;border:1px solid rgba(128,128,128,.45)}}
a.go{{background:#d97757;border-color:#d97757;color:#fff}}
</style></head><body><main><h1>{title}</h1><p>{said}</p>
<div class="row">{links}</div></main></body></html>"""


def _page(title: str, said: str, again: bool) -> bytes:
    links = ('<a class="go" href="">Try again</a>' if again else "") + (
        f'<a href="{html.escape(_home)}/servers">Flash servers</a>'
        if _home else "")
    return _PAGE.format(title=html.escape(title), said=html.escape(said),
                        links=links).encode()


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: _Listener
    _body_left = 0

    def log_message(self, format, *args) -> None:
        """Said by the other server, if anywhere."""

    # Answers of the forwarder's own --------------------------------------

    def _answer(self, status: int, body: bytes, kind: str,
                headers: Optional[dict] = None) -> None:
        self.send_response(status)
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        if self._body_left:
            self.send_header("Connection", "close")
            self.close_connection = True
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _problem(self, status: int, title: str, said: str,
                 again: bool = False) -> None:
        if self._wants_page():
            self._answer(status, _page(title, said, again),
                         "text/html; charset=utf-8")
        else:
            self._answer(status, json.dumps({
                "error": "forbidden" if status == HTTPStatus.FORBIDDEN
                else said}).encode(), "application/json")

    def _wants_page(self) -> bool:
        return self.command == "GET" and "text/html" in \
            self.headers.get("Accept", "")

    # Who is asking -------------------------------------------------------

    def _from_here(self) -> bool:
        """Whether this comes from the server's own page, or from someone
        opening it, and not from a page elsewhere."""

        own = f"{HOST}:{self.server.gate.port}"
        if self.headers.get("Host", "").lower() != own:
            # Another name pointed at this computer.
            return False
        asked_by = self.headers.get("Origin")
        if asked_by is not None and asked_by != f"http://{own}":
            return False
        where = self.headers.get("Sec-Fetch-Site", "none")
        return where in ("none", "same-origin") or (
            self.command == "GET"
            and self.headers.get("Sec-Fetch-Mode") == "navigate"
            and self.headers.get("Sec-Fetch-Dest") == "document")

    def _key(self) -> str:
        try:
            jar = SimpleCookie(self.headers.get("Cookie", ""))
        except CookieError:
            return ""
        found = jar.get(self.server.gate.cookie_name)
        return found.value if found else ""

    def _open(self, nonce: str) -> None:
        gate = self.server.gate
        path = _take_opening(gate.id, nonce)
        if path is None:
            self._problem(HTTPStatus.FORBIDDEN, "Open it again",
                          "This link was already used. Open the server from "
                          "Flash servers.")
            return
        # A page that goes on by itself, not a redirect: the browser only
        # sends the cookie along once the asking is this page's own.
        going = json.dumps(path).replace("<", "\\u003c")
        self._answer(
            HTTPStatus.OK,
            (f"<!doctype html><meta charset=utf-8><title>Flash</title>"
             f"<body style='background:#262624'><script>"
             f"location.replace({going})</script>").encode(),
            "text/html; charset=utf-8", {
                "Set-Cookie": f"{gate.cookie_name}={gate.let_in()}; Path=/; "
                "HttpOnly; SameSite=Strict"})

    def _handle(self) -> None:
        self._body_left = 0
        if self.headers.get("Transfer-Encoding"):
            self.close_connection = True
            self._answer(HTTPStatus.LENGTH_REQUIRED, b"", "text/plain")
            return
        try:
            self._body_left = max(
                0, int(self.headers.get("Content-Length") or 0))
        except ValueError:
            self.close_connection = True
            self._answer(HTTPStatus.BAD_REQUEST, b"", "text/plain")
            return
        if not self._from_here():
            self._answer(HTTPStatus.FORBIDDEN, b'{"error": "not from here"}',
                         "application/json")
            return
        path = urlsplit(self.path).path
        if self.command == "GET" and path.startswith(f"{OWN}open/"):
            self._open(path.removeprefix(f"{OWN}open/"))
            return
        if not self.server.gate.knows(self._key()):
            self._problem(HTTPStatus.FORBIDDEN, "Open it from Flash",
                          "This server is opened from Flash servers, in "
                          "Flash on this computer.")
            return
        if path == f"{OWN}chip.js":
            self._answer(HTTPStatus.OK, CHIP.read_bytes(),
                         "text/javascript; charset=utf-8")
            return
        if path.startswith(OWN) or \
                self.headers.get("Service-Worker") is not None:
            # A service worker would outlive the server's place on the
            # list; Flash's page has none.
            self._answer(HTTPStatus.NOT_FOUND, b'{"error": "not found"}',
                         "application/json")
            return
        self._forward(path)

    # Handing it on ----------------------------------------------------------

    def _sent_on(self, address: str) -> Iterator[tuple[str, str]]:
        yield "Host", urlsplit(address).netloc
        for name, value in self.headers.items():
            low = name.lower()
            if low in SENT_ON or low.startswith("x-flash-"):
                yield name, value
        if self.headers.get("Origin") is not None:
            yield "Origin", address
        yield "Accept-Encoding", "identity"
        jar = self.server.gate.jar
        if jar:
            yield "Cookie", _cookie_header(jar)

    def _send_on(self, address: str, made: Any) -> Any:
        made.putrequest(self.command, self.path, skip_host=True,
                        skip_accept_encoding=True)
        for name, value in self._sent_on(address):
            made.putheader(name, value)
        made.endheaders()
        while self._body_left:
            piece = self.rfile.read(min(CHUNK, self._body_left))
            if not piece:
                raise ConnectionAbortedError
            self._body_left -= len(piece)
            try:
                made.send(piece)
            except OSError:
                # Turned away before it was all sent: what it said, then.
                break
        return made.getresponse()

    def _forward(self, path: str) -> None:
        gate = self.server.gate
        name = "The other Flash"
        streams = path == "/api/events"
        try:
            name = get(gate.id).get("name") or name
            address, made = gate.connection()
            bodied = self._body_left > 0
            try:
                made.sock.settimeout(STREAM_SECONDS if streams
                                     else ANSWER_SECONDS)
                got = self._send_on(address, made)
            except (http.client.RemoteDisconnected, ConnectionResetError,
                    BrokenPipeError):
                made.close()
                if bodied or self.command == "POST":
                    raise
                # A connection kept from before had just been closed.
                made = connect(address)
                made.sock.settimeout(STREAM_SECONDS if streams
                                     else ANSWER_SECONDS)
                got = self._send_on(address, made)
        except ServerError as exc:
            self._problem(HTTPStatus.BAD_GATEWAY, f"Can't reach {name}",
                          str(exc), again=True)
            return
        except (OSError, http.client.HTTPException):
            self._problem(HTTPStatus.BAD_GATEWAY, f"Can't reach {name}",
                          f"{name} stopped answering.", again=True)
            return
        whole = False
        try:
            gate.keep_cookies(got.headers.get_all("Set-Cookie") or [])
            whole = self._hand_back(address, path, got, name)
        finally:
            if whole and not got.will_close:
                gate.give_back(address, made)
            else:
                made.close()

    def _hand_back(self, address: str, path: str, got: Any,
                   name: str) -> bool:
        """The server's answer, to the browser as it comes. Whether all of
        it was read, so its connection can be used again."""

        kind = str(got.headers.get("Content-Type", ""))
        is_page = (
            self.command == "GET" and kind.startswith("text/html")
            and got.headers.get("Content-Encoding", "identity") == "identity"
            and not path.startswith(("/api/", "/ext/", "/static/")))
        body: Optional[bytes] = None
        if is_page:
            body = got.read(MAX_PAGE + 1)
            if len(body) > MAX_PAGE:
                self._problem(HTTPStatus.BAD_GATEWAY, f"Can't open {name}",
                              "Its page is too large.")
                return False
            body = self._with_chip(body, name, got.status in (
                HTTPStatus.UNAUTHORIZED, HTTPStatus.FORBIDDEN))
        self.send_response(got.status)
        for header, value in got.headers.items():
            low = header.lower()
            if low in NOT_HANDED_BACK or \
                    low.startswith("access-control-"):
                continue
            self.send_header(header, value)
        there = got.headers.get("Location")
        if there:
            # Its own address, said as this one.
            if there == address or there.startswith(address + "/"):
                there = there[len(address):] or "/"
            self.send_header("Location", there)
        if kind.startswith("text/html"):
            self.send_header("Content-Security-Policy", PAGE_POLICY)
        empty = self.command == "HEAD" or got.status in (204, 304)
        length = str(len(body)) if body is not None \
            else got.headers.get("Content-Length")
        if length is not None:
            self.send_header("Content-Length", length)
        elif not empty:
            self.send_header("Connection", "close")
            self.close_connection = True
        self.end_headers()
        if empty:
            got.read()
            return True
        if body is not None:
            self.wfile.write(body)
            return True
        count = 0
        while (piece := got.read1(CHUNK)) and not self.server.gate.stopped:
            count += len(piece)
            self.wfile.write(piece)
            self.wfile.flush()
        if length is not None and count != int(length):
            # Cut short: the browser is told so by the connection ending.
            self.close_connection = True
            return False
        if length is not None:
            # Python 3.10 marks an answer done only when read says so, and
            # its connection takes nothing more until then.
            got.read()
        return True

    def _with_chip(self, page: bytes, name: str, locked: bool) -> bytes:
        """The server's page, told that it is opened from here: whose it is
        and the way back, and a script that shows both on a page that
        doesn't by itself."""

        told = json.dumps({
            "name": name, "locked": locked,
            "back": f"{_home}/servers#{self.server.gate.id}",
        }).replace("<", "\\u003c")
        script = (f"<script>window.flashServer={told}</script>"
                  f'<script src="{OWN}chip.js" defer></script>').encode()
        head = re.search(rb"<head[^>]*>", page[:4096], re.I)
        at = head.end() if head else (
            m.end() if (m := re.match(rb"\s*<!doctype[^>]*>", page, re.I))
            else 0)
        return page[:at] + script + page[at:]

    def _do(self) -> None:
        try:
            self._handle()
        except (BrokenPipeError, ConnectionError, TimeoutError):
            # The browser went away, or the server did mid-answer.
            self.close_connection = True

    do_GET = do_HEAD = do_POST = _do
