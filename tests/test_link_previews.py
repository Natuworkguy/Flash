"""Public-only link preview metadata, network boundaries and chat cards."""
import base64
import io
import shutil
import socket
import threading
import time
from types import SimpleNamespace

import pytest

from flash import link_previews as previews
from flash import web


@pytest.mark.parametrize("url", [
    "file:///etc/passwd", "https://127.0.0.1/", "http://169.254.169.254/",
    "http://[::1]/", "https://localhost/", "https://printer.local/",
    "https://machine.tail.ts.net/", "https://host.internal/",
    "https://user:password@example.com/", "https://example.com:8080/",
    "https://example.com/?token=secret", "https://example.com/invite/a",
    "https://example.com/%72eset/password", "https://example.com?private=x",
    "https://www.youtube.com/watch?v=dQw4w9WgXcQ&token=secret",
    "https://example.com/\r\nHost:private",
])
def test_blocked_urls_are_rejected_before_dns(url, monkeypatch):
    monkeypatch.setattr(previews, "_resolve",
                        lambda *args: pytest.fail("resolved private link"))
    assert previews.preview(url) == {}


def test_only_public_video_query_and_no_fragment():
    assert previews.clean_url("https://example.com#private") == (
        "https://example.com/")
    assert previews.clean_url(
        "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
    ) == "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
    expected = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
    assert previews.clean_url(
        "https://youtube.com/shorts/dQw4w9WgXcQ?si=drop&t=2"
    ) == expected
    assert previews.clean_url(
        "https://youtu.be/dQw4w9WgXcQ?feature=share"
    ) == expected
    with pytest.raises(ValueError):
        previews.clean_url(expected, image=True)


@pytest.mark.parametrize("address", [
    "127.0.0.1", "10.0.0.2", "169.254.169.254", "100.64.1.2",
    "224.0.0.1", "::1", "::ffff:10.0.0.2", "2002:0a00:0001::1",
    "64:ff9b::a00:1", "2001:db8::1",
])
def test_dns_mixed_public_and_private_fails_closed(address, monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443)),
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 443)),
    ])
    with pytest.raises(ValueError):
        previews._resolve("example.com", 443)


def test_literal_socket_and_tls_name_no_proxy_or_cookie(monkeypatch):
    connected = []
    requests = []
    wrapped = []
    resolved = []

    def resolve(host, port):
        resolved.append((host, port))
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "",
                 ("93.184.216.34", port))]

    class Sock:
        def __init__(self, *args):
            pass

        def settimeout(self, seconds):
            assert seconds > 0

        def connect(self, address):
            connected.append(address)

        def close(self):
            pass

    class Response:
        status = 200

        def __init__(self):
            self.stream = io.BytesIO(b"<title>Test</title>")

        def read1(self, size):
            return self.stream.read(size)

        def getheader(self, key, default=None):
            return {"Content-Type": "text/html"}.get(key, default)

    class Connection:
        sock = None

        def __init__(self, host, port, **kwargs):
            self._context = SimpleNamespace(
                wrap_socket=lambda sock, server_hostname:
                wrapped.append(server_hostname) or sock)
            assert host == "example.com" and port == 443

        def request(self, method, path, headers):
            assert self.sock is not None
            requests.append((method, path, headers))

        def getresponse(self):
            return Response()

        def close(self):
            pass

    monkeypatch.setattr(previews, "_resolve", resolve)
    monkeypatch.setattr(previews.socket, "socket", Sock)
    monkeypatch.setattr(previews.http.client, "HTTPSConnection", Connection)
    status, mime, data = previews._open(
        "https://example.com/", time.monotonic() + 5, 40, False)
    assert (status, mime, data) == (200, "text/html", b"<title>Test</title>")
    assert resolved == [("example.com", 443)]
    assert connected == [("93.184.216.34", 443)]
    assert wrapped == ["example.com"]
    assert requests[0][:2] == ("GET", "/")
    assert not ({"cookie", "authorization", "referer"} &
                {k.lower() for k in requests[0][2]})


@pytest.mark.parametrize("where", [
    "http://127.0.0.1/", "https://host.local/",
    "https://example.com/?private=key",
])
def test_redirect_checked_again(where, monkeypatch):
    visited = []

    def opened(url, *args):
        visited.append(url)
        return 302, where, b""

    monkeypatch.setattr(previews, "_open", opened)
    with pytest.raises(ValueError):
        previews._get("https://example.com", time.monotonic() + 5)
    assert visited == ["https://example.com/"]


def test_metadata_text_and_reencoded_thumbnail(monkeypatch):
    from PIL import Image

    png = io.BytesIO()
    Image.new("RGB", (20, 20), "purple").save(png, "PNG")
    html = b"""
    <html><head><title>fallback</title>
    <meta property="og:title" content="A &amp; B">
    <meta property="og:description" content="&lt;script&gt;not code">
    <meta property="og:site_name" content="Example">
    <meta property="og:image" content="/image.png">
    </head><body><meta property="og:title" content="ignore"></body></html>
    """

    def fake_get(url, deadline, image=False):
        if image:
            assert url == "https://example.com/image.png"
            return url, "image/png", png.getvalue()
        return url, "text/html", html

    monkeypatch.setattr(previews, "_get", fake_get)
    result = previews._preview("https://example.com/", time.monotonic() + 8)
    assert result["title"] == "A & B"
    assert result["description"] == "<script>not code"
    assert "url" not in result
    with Image.open(io.BytesIO(base64.b64decode(result["image"]))) as picture:
        assert picture.format == "JPEG"
    direct = previews._preview(
        "https://example.com/image.png", time.monotonic() + 8)
    assert direct["title"] == "Image" and direct["image"]
    assert not previews._thumbnail(png.getvalue(), "image/jpeg")
    assert not previews._thumbnail(b"<svg></svg>", "image/svg+xml")


def test_url_membership_preserves_bare_url_and_markdown():
    assert previews.in_message("https://example.com",
                               "See https://example.com.")
    assert previews.in_message("https://example.com/",
                               "[link](https://example.com/)next")
    assert previews.in_message("https://example.com/test(foo)",
                               "[link](https://example.com/test(foo))")
    assert not previews.in_message("https://example.com",
                                   "https://example.com.evil.net/")


def test_command_only_urls_in_visible_turns(monkeypatch):
    looked = []
    monkeypatch.setattr(previews, "preview",
                        lambda url, person: looked.append(url) or
                        {"title": "Metadata"})
    session = web.Session()
    chat = session.new_chat()
    chat.log.extend([
        {"type": "user", "text": "See https://example.com"},
        {"type": "assistant", "text": "[test](https://example.org/)"},
        {"type": "result", "text": "https://example.net"},
    ])

    def request(url, at):
        return web.command(session, {"name": "chat-link-preview",
                                     "arg": url, "chat": chat.id, "at": at})

    assert request("https://example.com", 0)["preview"]["title"]
    assert request("https://example.org/", 1)["preview"]["title"]
    assert request("https://example.net", 2) == {"preview": {}}
    assert request("https://example.org/", 0) == {"preview": {}}
    assert request("https://example.com", -1) == {"preview": {}}
    chat.incognito = True
    assert request("https://example.com", 0) == {"preview": {}}
    chat.incognito = False
    monkeypatch.setattr(session, "visible", lambda c: False)
    with pytest.raises(KeyError):
        request("https://example.com", 0)
    assert looked == ["https://example.com", "https://example.org/"]


def test_chat_page_renders_clickable_and_dismissible_cards(monkeypatch):
    sync_api = pytest.importorskip("playwright.sync_api")
    chromium = shutil.which("chromium") or shutil.which("google-chrome")
    looked = []

    def fake(url, person):
        looked.append(url)
        return {"title": "Preview <script>alert(1)</script>",
                "description": "Example description", "site": "Example"}

    monkeypatch.setattr(previews, "preview", fake)
    server = web.Server(0)
    chat = server.session.new_chat()
    chat.log.extend([
        {"type": "user", "text": "Visit https://example.com"},
        {"type": "assistant", "text": (
            "[Read it](https://example.org/) "
            "`https://example.net/` http://127.0.0.1/")},
    ])
    server.session.save(chat)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with sync_api.sync_playwright() as p:
            choices = [{}, {"channel": "chrome"}, {"channel": "msedge"}]
            if chromium:
                choices.append({"executable_path": chromium})
            browser = None
            for options in choices:
                try:
                    browser = p.chromium.launch(
                        args=["--no-sandbox", "--disable-dev-shm-usage"],
                        **options)
                    break
                except sync_api.Error:
                    pass
            if browser is None:
                pytest.skip("needs a working Chromium browser")
            try:
                page = browser.new_page(viewport={"width": 390, "height": 844})
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto(server.url)
                page.wait_for_function(
                    "!loading && typeof drawChat === 'function'")
                page.evaluate(
                    """id => {
                        document.getElementById('setup').hidden = true;
                        switchTo(id);
                    }""", chat.id)
                card = page.locator(".link-embed:not(.loading)")
                card.first.wait_for(timeout=12000)
                page.wait_for_function(
                    "document.querySelectorAll('.link-embed:not(.loading)')"
                    ".length === 2")
                assert page.locator(".link-embed script").count() == 0
                assert card.first.locator(".link-embed-main").get_attribute(
                    "href") == "https://example.com"
                card.first.get_by_role(
                    "button", name="Hide link preview").click()
                assert card.count() == 1
                assert set(looked) == {
                    "https://example.com", "https://example.org/"}
                assert not errors
            finally:
                browser.close()
    finally:
        server.shutdown()
        server.server_close()
