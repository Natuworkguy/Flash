"""Small public link previews. Never use the browser, cookies, or its proxy.

Each DNS result is checked before the connection is made to the *literal*
address. Redirects are checked afresh. Only text metadata and an optional,
locally re-encoded thumbnail leave this module; a page cannot run scripts or
make the reader's browser contact a tracking server.
"""
from __future__ import annotations

import base64
import http.client
import io
import ipaddress
import re
import socket
import ssl
import threading
import time
from collections import OrderedDict
from html.parser import HTMLParser
from urllib.parse import (
    parse_qsl,
    quote,
    unquote,
    urljoin,
    urlsplit,
    urlunsplit,
)

MAX_URL = 2048
MAX_HTML = 384 * 1024
MAX_IMAGE = 768 * 1024
MAX_PIXELS = 4_000_000
TIMEOUT = 8
REDIRECTS = 3
CACHE_TTL = 20 * 60
CACHE_SIZE = 96
MAX_ACTIVE = 4
# A conservative allow-list: query strings frequently contain private access
# tokens or personal data. Only a canonical public video ID is ever sent for
# YouTube; known sharing/tracking fields are dropped instead of forwarded.
YOUTUBE = {"youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be"}
YOUTUBE_DROP = {"si", "t", "start", "feature", "pp", "ab_channel"}
BLOCKED_SUFFIXES = (
    ".local", ".localhost", ".internal", ".lan", ".home", ".arpa",
    ".test", ".invalid", ".onion", ".ts.net",
)
URL_RE = re.compile(r"https?://[^\s<>\"'`]+", re.I)
_lock = threading.Lock()
_slots = threading.BoundedSemaphore(MAX_ACTIVE)
_cache: OrderedDict = OrderedDict()
_recent: OrderedDict = OrderedDict()
_busy: set = set()


def clean_url(value: str, *, image: bool = False) -> str:
    """Normalize a public HTTP(S) link, or reject before DNS/network."""
    if (not isinstance(value, str) or len(value) > MAX_URL
            or any(ch.isspace() or ord(ch) < 32 for ch in value)
            or "\\" in value):
        raise ValueError("not a preview URL")
    p = urlsplit(value)
    host = p.hostname or ""
    if (p.scheme not in ("http", "https")
            or not host or p.username is not None or p.password is not None
            or p.port not in (None, 443 if p.scheme == "https" else 80)):
        raise ValueError("not a public preview URL")
    host = host.rstrip(".").encode("idna").decode("ascii").lower()
    if ("." not in host or host.endswith(BLOCKED_SUFFIXES)
            or not re.fullmatch(
                r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
                r"(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+",
                host)):
        raise ValueError("not a public host")
    # No numeric addresses (including unusual alternate spellings).
    if host.split(".")[-1].isdigit():
        raise ValueError("not a named public host")
    if host in YOUTUBE and not image:
        pairs = parse_qsl(p.query, keep_blank_values=True, max_num_fields=8)
        names = [name for name, _ in pairs]
        if len(set(names)) != len(names):
            raise ValueError("duplicate query fields")
        params = dict(pairs)
        video = ""
        if host == "youtu.be":
            video = p.path.strip("/")
        elif p.path == "/watch":
            video = params.pop("v", "")
        elif p.path.startswith("/shorts/"):
            video = p.path[len("/shorts/"):].strip("/")
        if (re.fullmatch(r"[A-Za-z0-9_-]{11}", video)
                and set(params) <= YOUTUBE_DROP):
            return "https://www.youtube.com/watch?v=" + video
        if p.query or video:
            raise ValueError("not a public video link")
    elif p.query:
        raise ValueError("query links aren't previewed")
    if re.search(r"/(?:auth|login|signin|reset|verify|invite|oauth|"
                 r"magic-link|token|password)(?:[/.-]|$)", unquote(p.path),
                 re.I):
        raise ValueError("private-looking URL")
    # Fragments stay on the reader's computer.
    return urlunsplit((p.scheme, host, p.path or "/", p.query, ""))


def in_message(url: str, words: str) -> bool:
    """Check a link came from the visible, completed message."""
    if re.search(r"\]\(" + re.escape(url) + r"\)", words):
        return True
    for match in URL_RE.finditer(words):
        candidate = match.group().rstrip(".,;:!?")
        if candidate == url:
            return True
        while candidate.endswith(")") and (
                candidate.count(")") > candidate.count("(")):
            candidate = candidate[:-1]
            if candidate == url:
                return True
    return False


def _public(address: str) -> bool:
    ip = ipaddress.ip_address(address)
    if ip.version == 6:
        # Translation and transition addresses can encode an IPv4 destination.
        return (ip in ipaddress.ip_network("2000::/3") and ip.is_global
                and not ip.is_multicast and not ip.sixtofour
                and not ip.teredo and not ip.ipv4_mapped)
    return ip.is_global and not ip.is_multicast and not ip.is_reserved


def _resolve(host: str, port: int) -> list[tuple]:
    records = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    if not records or any(not _public(r[4][0]) for r in records):
        raise ValueError("not a public address")
    return records


def _left(deadline: float) -> float:
    seconds = deadline - time.monotonic()
    if seconds <= 0:
        raise TimeoutError("preview timed out")
    return seconds


def _open(url: str, deadline: float, limit: int, image: bool) -> tuple:
    """GET once, pinning the socket to a validated address."""
    p = urlsplit(url)
    host = p.hostname
    port = 443 if p.scheme == "https" else 80
    records = _resolve(host, port)
    # A literal sockaddr from the checked DNS lookup, never a second lookup
    # of the host, including for TLS. No proxy environment is consulted.
    conn = (http.client.HTTPSConnection(host, port,
                                        timeout=_left(deadline),
                                        context=ssl.create_default_context())
            if p.scheme == "https" else
            http.client.HTTPConnection(host, port, timeout=_left(deadline)))
    try:
        # Prefer IPv4 on machines without an IPv6 route. Try only validated
        # addresses, a bounded number within the same deadline.
        last_error = None
        for family, socktype, proto, _, addr in sorted(
                records, key=lambda row: row[0] != socket.AF_INET)[:4]:
            sock = socket.socket(family, socktype, proto)
            try:
                sock.settimeout(min(2, _left(deadline)))
                sock.connect(addr)
                if p.scheme == "https":
                    sock = conn._context.wrap_socket(  # pylint: disable=protected-access
                        sock, server_hostname=host)
                sock.settimeout(_left(deadline))
                conn.sock = sock
                break
            except OSError as exc:
                sock.close()
                last_error = exc
        else:
            raise OSError("preview connection failed") from last_error
        path = quote(p.path, safe="/%:@!$&'()*+,;=-._~")
        if p.query:
            path += "?" + p.query
        conn.request("GET", path, headers={
            "User-Agent": "Flash-LinkPreview/1.0",
            "Accept": "image/jpeg,image/png,image/webp" if image
            else "text/html,application/xhtml+xml",
            "Accept-Encoding": "identity", "Connection": "close",
        })
        response = conn.getresponse()
        mime = response.getheader("Content-Type", "").split(";")[0].lower()
        if response.status in (301, 302, 303, 307, 308):
            return response.status, response.getheader("Location", ""), b""
        types = ({"image/png", "image/jpeg", "image/webp"} if image
                 else {"text/html", "application/xhtml+xml"})
        if (response.status != 200 or mime not in types
                or response.getheader("Content-Encoding", "identity").lower()
                != "identity"):
            raise ValueError("not a preview resource")
        length = response.getheader("Content-Length")
        if image and length and int(length) > limit:
            raise ValueError("thumbnail too large")
        chunks = bytearray()
        while len(chunks) < limit + 1:
            _left(deadline)
            data = response.read1(min(32 * 1024, limit + 1 - len(chunks)))
            if not data:
                break
            chunks.extend(data)
        if image and len(chunks) > limit:
            raise ValueError("thumbnail too large")
        return response.status, mime, bytes(chunks[:limit])
    finally:
        conn.close()


def _get(url: str, deadline: float, *, image=False) -> tuple:
    for _ in range(REDIRECTS + 1):
        url = clean_url(url, image=image)
        code, kind, raw = _open(
            url, deadline, MAX_IMAGE if image else MAX_HTML, image)
        if code == 200:
            return url, kind, raw
        if not kind:
            break
        url = urljoin(url, kind)
    raise ValueError("too many redirects")


def _words(value: str, limit: int) -> str:
    # Metadata is text, not HTML. Don't retain bidi overrides/control marks.
    value = "".join(ch for ch in value if ch.isprintable() or ch.isspace())
    return " ".join(value.split())[:limit]


class Metadata(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.values: dict[str, str] = {}
        self.title = ""
        self.in_title = False
        self.done = False

    def handle_starttag(self, tag, attrs):
        if self.done:
            return
        if tag == "body":
            self.done = True
        if tag == "title":
            self.in_title = True
        if tag == "meta":
            attributes = dict(attrs)
            key = (attributes.get("property") or attributes.get("name")
                   or "").lower()
            content = attributes.get("content") or ""
            if key in {
                "og:title", "og:description", "og:site_name", "og:image",
                "og:image:secure_url", "twitter:title", "twitter:description",
                "twitter:image", "description",
            } and key not in self.values:
                self.values[key] = content[:MAX_URL]

    def handle_endtag(self, tag):
        if tag == "title":
            self.in_title = False
        if tag == "head":
            self.done = True

    def handle_data(self, data):
        if self.in_title and not self.done:
            self.title = (self.title + data)[:512]

    def first(self, *values):
        return next((self.values[k] for k in values if self.values.get(k)),
                    "")


def _thumbnail(raw: bytes, mime: str) -> str:
    """Decode only bounded raster images, downsize and erase metadata."""
    try:
        from PIL import Image
    except ImportError:
        return ""
    try:
        with Image.open(io.BytesIO(raw)) as picture:
            expected = {"image/jpeg": "JPEG", "image/png": "PNG",
                        "image/webp": "WEBP"}
            if (picture.format != expected[mime]
                    or picture.width * picture.height > MAX_PIXELS
                    or getattr(picture, "is_animated", False)):
                return ""
            picture.thumbnail((400, 240))
            output = io.BytesIO()
            picture.convert("RGB").save(output, "JPEG", quality=78)
            return base64.b64encode(output.getvalue()).decode("ascii")
    except (OSError, ValueError, KeyError, OverflowError, SyntaxError,
            Image.DecompressionBombError):
        return ""


def _preview(url: str, deadline: float) -> dict:
    if re.search(r"\.(?:png|jpe?g|webp)$", urlsplit(url).path, re.I):
        final, mime, raw = _get(url, deadline, image=True)
        encoded = _thumbnail(raw, mime)
        if encoded:
            return {"title": "Image", "description": "", "site": "",
                    "host": urlsplit(final).hostname, "image": encoded}
        return {}
    final, _, raw = _get(url, deadline)
    parser = Metadata()
    parser.feed(raw.decode("utf-8", "replace"))
    title = _words(parser.first("og:title", "twitter:title")
                   or parser.title, 180)
    description = _words(parser.first(
        "og:description", "twitter:description", "description"), 320)
    site = _words(parser.first("og:site_name"), 80)
    if not title and not description:
        return {}
    result = {"title": title, "description": description, "site": site,
              "host": urlsplit(final).hostname}
    image = parser.first("og:image:secure_url", "og:image", "twitter:image")
    if image:
        try:
            _, mime, data = _get(urljoin(final, image), deadline, image=True)
            encoded = _thumbnail(data, mime)
            if encoded:
                result["image"] = encoded
        except (OSError, ValueError, http.client.HTTPException):
            pass
    return result


def preview(value: str, person: str = "") -> dict:
    """Bound lookups, memory, and wait time, even for unresponsive DNS."""
    try:
        url = clean_url(value)
    except (ValueError, UnicodeError):
        return {}
    key = (person, url)
    now = time.monotonic()
    with _lock:
        cached = _cache.get(key)
        if cached and now - cached[0] < CACHE_TTL:
            _cache.move_to_end(key)
            return cached[1]
        if key in _busy or not _slots.acquire(blocking=False):
            return {}
        recent = [t for t in _recent.get(person, ()) if now - t < 60]
        if len(recent) >= 12:
            _slots.release()
            return {}
        _recent[person] = recent + [now]
        _recent.move_to_end(person)
        while len(_recent) > 128:
            _recent.popitem(last=False)
        _busy.add(key)
    done = threading.Event()
    result: dict = {}

    def work():
        try:
            result.update(_preview(url, now + TIMEOUT))
        except (OSError, ValueError, http.client.HTTPException,
                UnicodeError, OverflowError):
            pass
        finally:
            with _lock:
                _busy.discard(key)
                _cache[key] = (time.monotonic(), dict(result))
                _cache.move_to_end(key)
                while len(_cache) > CACHE_SIZE:
                    _cache.popitem(last=False)
            _slots.release()
            done.set()

    threading.Thread(target=work, daemon=True).start()
    # DNS and response headers may outlive the deadline on some platforms;
    # those jobs keep their slots until they really finish, not unlimited.
    if done.wait(TIMEOUT):
        return dict(result)
    return {}
