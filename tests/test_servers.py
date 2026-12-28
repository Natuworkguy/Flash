"""Other Flash servers, opened from this one (servers.py): the links that
add one, what goes to it and what never does, and who may."""

import http.client
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

import pytest

from flash import people, servers, web, workspace


@pytest.fixture(autouse=True)
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(workspace, "FLASH_DIR", tmp_path)
    monkeypatch.setattr(servers.vault, "FLASH_DIR", tmp_path)
    monkeypatch.setattr(servers.vault, "_load_key",
                        lambda: (tmp_path / "key").read_bytes()
                        if (tmp_path / "key").exists() else None)
    monkeypatch.setattr(servers.vault, "_store_key",
                        lambda key: (tmp_path / "key").write_bytes(key))
    servers.vault._cache.clear()
    people._cache.clear()
    yield workspace.store()
    servers.stop()
    servers._openings.clear()
    servers.vault._cache.clear()
    people._cache.clear()


def _serving(server):
    threading.Thread(target=server.serve_forever,
                     kwargs={"poll_interval": 0.02}, daemon=True).start()
    return server


@pytest.fixture
def mine():
    """This Flash."""

    srv = _serving(web.Server(0))
    servers.start(f"http://127.0.0.1:{srv.port}")
    yield srv
    srv.shutdown()
    srv.server_close()


class Other(BaseHTTPRequestHandler):
    """A Flash elsewhere, as far as the forwarder sees one: what it was
    sent is kept."""

    protocol_version = "HTTP/1.1"
    token = "T" * 24
    seen: list = []
    shared = False
    set_cookie = "flash_1=thekey; Path=/; HttpOnly; SameSite=Strict"

    def log_message(self, *args):
        pass

    def _say(self, status, body, kind="application/json", **headers):
        self.send_response(status)
        for name, value in headers.items():
            self.send_header(name.replace("_", "-"), value)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _in(self):
        return "flash_1=thekey" in self.headers.get("Cookie", "")

    def do_GET(self):
        type(self).seen.append((self.path, dict(self.headers.items()), b""))
        path = urlsplit(self.path)
        if path.path == "/signin":
            if self.shared:
                self._say(200, b'<input type="password">', "text/html")
            else:
                self._say(403, b"<html>expired</html>", "text/html")
        elif path.path == "/":
            if path.query == f"token={self.token}":
                self._say(200, b"<html><head></head>hi</html>", "text/html",
                          Set_Cookie=self.set_cookie)
            elif self._in():
                self._say(200, b"<!doctype html><html><head><title>Flash"
                          b"</title></head>hi</html>", "text/html",
                          Strict_Transport_Security="max-age=9",
                          Access_Control_Allow_Origin="*")
            else:
                self._say(403, b"<html><head></head>expired</html>",
                          "text/html")
        elif not self._in():
            self._say(403, b'{"error": "forbidden"}')
        elif path.path == "/api/state":
            self._say(200, b'{"chats": []}')
        elif path.path == "/api/events":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            for n in range(3):
                self.wfile.write(f"data: {n}\n\n".encode())
                self.wfile.flush()
                self.server.step.wait(5)
                self.server.step.clear()
        elif path.path == "/away":
            here = f"http://{self.headers['Host']}"
            self._say(302, b"", Location=f"{here}/c/1")
        else:
            self._say(404, b'{"error": "not found"}')

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        type(self).seen.append((self.path, dict(self.headers.items()), body))
        said = json.loads(body)
        if not self._in():
            self._say(403, b'{"error": "forbidden"}')
        elif said.get("name") == "addresses":
            port = self.server.server_address[1]
            self._say(200, json.dumps({"addresses": [
                f"http://studio.local:{port}", "nonsense",
                "http://127.0.0.1:1"]}).encode())
        else:
            self._say(200, b'{"ok": true}')


@pytest.fixture
def other():
    handler = type("OtherHere", (Other,), {"seen": []})
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    srv.daemon_threads = True
    srv.step = threading.Event()
    srv.handler = handler
    srv.at = f"http://127.0.0.1:{srv.server_address[1]}"
    srv.link = f"{srv.at}/?token={handler.token}"
    _serving(srv)
    yield srv
    srv.shutdown()
    srv.server_close()


def ask(port, method, path, body=None, host="localhost", **headers):
    # A Mac looks for a .local name for a few seconds before it gives up.
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=40)
    sent = {k.replace("_", "-"): v for k, v in headers.items()}
    sent["Host"] = f"{host}:{port}"
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        sent["Content-Type"] = "application/json"
    conn.request(method, path, body=data, headers=sent)
    got = conn.getresponse()
    out = got.status, got.headers, got.read()
    conn.close()
    return out


def here(srv, body=None, **headers):
    """/api/servers on this Flash, by its owner."""

    headers.setdefault("X_Flash_Token", srv.token)
    status, _, data = ask(srv.port, "POST" if body else "GET",
                          "/api/servers", body, host="127.0.0.1", **headers)
    return status, json.loads(data)


def opened(url):
    """URL used in a browser: the port it opened on, and the cookie."""

    parts = urlsplit(url)
    status, headers, data = ask(parts.port, "GET", parts.path,
                                Accept="text/html")
    assert status == 200, data
    return parts.port, headers["Set-Cookie"].split(";")[0], data


# Links -----------------------------------------------------------------


@pytest.mark.parametrize("typed, tries, token, code", [
    ("http://192.168.1.20:7433/?token=" + "a" * 20,
     ["http://192.168.1.20:7433"], "a" * 20, ""),
    ("https://Flash.Example.com/join?code=abcdefgh1",
     ["https://flash.example.com"], "", "abcdefgh1"),
    ("192.168.1.20", ["http://192.168.1.20:7433", "http://192.168.1.20",
                      "https://192.168.1.20"], "", ""),
    ("studio.local:9000", ["http://studio.local:9000",
                           "https://studio.local:9000"], "", ""),
    ("flash.example.com", ["https://flash.example.com",
                           "http://flash.example.com:7433"], "", ""),
    ("flash.example.com/join?code=abcdefgh1",
     ["https://flash.example.com", "http://flash.example.com:7433"], "",
     "abcdefgh1"),
    ("flash://join?a=http%3A%2F%2F10.0.0.2%3A7433&a=https%3A%2F%2Fx.example"
     "&invite=abcdefgh1", ["http://10.0.0.2:7433", "https://x.example"], "",
     "abcdefgh1"),
])
def test_links(typed, tries, token, code):
    assert servers.read_link(typed, 7433) == (tries, token, code)


@pytest.mark.parametrize("typed", [
    "", "two words", "ftp://x", "http://", "http://me:pw@host/",
    "http://h/?token=short", "flash://join?a=http://h", "flash://chat/1",
    "javascript:alert(1)", "http://h:99999", "file:///etc/passwd",
])
def test_links_refused(typed):
    with pytest.raises(servers.ServerError):
        servers.read_link(typed, 7433)


@pytest.mark.parametrize("address, near", [
    ("http://192.168.1.4", True), ("http://100.101.1.1:7433", True),
    ("http://studio.local", True), ("http://studio:7433", True),
    ("http://8.8.8.8", False), ("https://flash.example.com", False),
])
def test_nearby(address, near):
    assert servers.nearby(address) is near


# Adding ----------------------------------------------------------------


def test_add_open_and_use(mine, other, store):
    status, said = here(mine, {"do": "add", "link": other.link})
    assert status == 200, said
    port, cookie, page = opened(said["url"])
    assert port != mine.port and b"location.replace" in page
    # The key it gave is in the vault, and nowhere in the clear.
    assert "thekey" not in (store / "servers.json").read_text()
    assert other.handler.token not in (store / "servers.json").read_text()

    status, headers, page = ask(port, "GET", "/", Accept="text/html",
                                Cookie=f"{cookie}; flash_{mine.port}=secret")
    assert status == 200 and page.startswith(b"<!doctype html><html><head>")
    assert b"window.flashServer=" in page and b"chip.js" in page
    # Nothing of this Flash's: not its link, not its cookie.
    assert mine.token.encode() not in page
    sent = other.handler.seen[-1][1]
    assert sent["Cookie"] == "flash_1=thekey"
    assert sent["Host"] == other.at.removeprefix("http://")
    # Nor anything of the other's that is for its own address.
    assert headers["Set-Cookie"] is None
    assert headers["Strict-Transport-Security"] is None
    assert headers["Access-Control-Allow-Origin"] is None
    assert "connect-src 'self'" in headers["Content-Security-Policy"]

    # A post goes on as the other's own page's.
    status, _, data = ask(port, "POST", "/api/command", {"name": "x"},
                          Cookie=cookie, Origin=f"http://localhost:{port}")
    assert (status, data) == (200, b'{"ok": true}')
    path, sent, body = other.handler.seen[-1]
    assert sent["Origin"] == other.at and json.loads(body) == {"name": "x"}
    assert ask(port, "GET", "/away", Cookie=cookie)[1]["Location"] == "/c/1"

    listed = here(mine)[1]["servers"]
    assert [s["name"] for s in listed] == ["studio"]
    assert "http://127.0.0.1:1" not in listed[0]["addresses"]
    assert here(mine, {"do": "check"})[1]["states"][
        listed[0]["id"]]["state"] == "in"


def test_an_opening_link_works_once(mine, other):
    url = here(mine, {"do": "add", "link": other.link})[1]["url"]
    port, _, _ = opened(url)
    status, _, data = ask(port, "GET", urlsplit(url).path)
    assert status == 403


def test_nobody_else_gets_through(mine, other):
    port, cookie, _ = opened(
        here(mine, {"do": "add", "link": other.link})[1]["url"])
    before = len(other.handler.seen)
    state = "/api/state?lite=1"
    assert ask(port, "GET", state)[0] == 403
    assert ask(port, "GET", state, Cookie=cookie + "x")[0] == 403
    # Another name pointed here, and pages elsewhere.
    assert ask(port, "GET", state, host="evil.example",
               Cookie=cookie)[0] == 403
    assert ask(port, "GET", state, Cookie=cookie,
               Sec_Fetch_Site="same-site", Sec_Fetch_Mode="cors")[0] == 403
    for origin in ("http://evil.example", f"http://127.0.0.1:{mine.port}",
                   "null"):
        assert ask(port, "POST", "/api/command", {"name": "x"},
                   Cookie=cookie, Origin=origin)[0] == 403
    assert ask(port, "GET", "/sw.js", Cookie=cookie,
               Service_Worker="script")[0] == 404
    assert len(other.handler.seen) == before
    # And the other's page gets nowhere with this Flash.
    assert ask(mine.port, "POST", "/api/servers", {"do": "list"},
               Origin=f"http://localhost:{port}",
               X_Flash_Token=mine.token)[0] == 403


def test_events_come_as_they_happen(mine, other):
    port, cookie, _ = opened(
        here(mine, {"do": "add", "link": other.link})[1]["url"])
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request("GET", "/api/events", headers={
        "Host": f"localhost:{port}", "Cookie": cookie})
    got = conn.getresponse()
    for n in range(3):
        assert got.read1(100) == f"data: {n}\n\n".encode()
        other.step.set()
    assert got.read1(100) == b""


def test_signed_out_there_says_so(mine, other):
    port, cookie, _ = opened(
        here(mine, {"do": "add", "link": other.link})[1]["url"])
    other.handler._in = lambda self: False
    status, _, page = ask(port, "GET", "/", Cookie=cookie,
                          Accept="text/html")
    assert status == 403 and b'"locked": true' in page
    states = here(mine, {"do": "check"})[1]["states"]
    assert [s["state"] for s in states.values()] == ["out"]


def test_not_answering_says_so(mine, other):
    port, cookie, _ = opened(
        here(mine, {"do": "add", "link": other.link, "name": "Desk"})[1][
            "url"])
    other.shutdown()
    other.server_close()
    status, _, page = ask(port, "GET", "/", Cookie=cookie,
                          Accept="text/html")
    assert status == 502 and b"reach Desk" in page
    assert f"http://127.0.0.1:{mine.port}/servers".encode() in page
    status, _, data = ask(port, "GET", "/api/state", Cookie=cookie)
    assert status == 502 and "error" in json.loads(data)


def test_its_other_address_is_used_when_the_first_is_gone(mine, other):
    made = here(mine, {"do": "add", "link": other.link})[1]
    port, cookie, _ = opened(made["url"])
    servers._change(made["id"], addresses=["http://127.0.0.1:9", other.at])
    assert ask(port, "GET", "/api/state", Cookie=cookie)[0] == 200
    assert servers.get(made["id"])["addresses"][0] == other.at


def test_what_cannot_be_added(mine, other, monkeypatch):
    def said(link):
        status, out = here(mine, {"do": "add", "link": link})
        assert status == 400
        return out["error"]

    assert "own link" in said(other.at)
    assert "expired" in said(f"{other.at}/?token={'x' * 24}")
    assert "this Flash's own" in said(mine.url)
    assert "answered at" in said("http://127.0.0.1:9")
    monkeypatch.setattr(servers, "_ask", lambda *a, **k: (
        200, {"Content-Type": "text/html"}, b"<html>"))
    assert "isn't Flash" in said("http://127.0.0.1:9")
    assert here(mine)[1]["servers"] == []


def test_a_public_address_in_the_clear_is_asked_about(mine, other,
                                                      monkeypatch):
    monkeypatch.setattr(servers, "_stays_private", lambda a: False)
    status, said = here(mine, {"do": "add", "link": other.link})
    assert status == 200 and "isn't encrypted" in said["in_the_clear"]
    assert here(mine)[1]["servers"] == []
    assert not [s for s in other.handler.seen if "token" in s[0]]
    assert "url" in here(mine, {"do": "add", "link": other.link,
                                "clear": True})[1]


def test_an_invite_opens_the_others_own_page(mine, other):
    other.handler.shared = True
    url = here(mine, {"do": "add",
                      "link": f"{other.at}/join?code=abcdefgh1"})[1]["url"]
    _, _, page = opened(url)
    assert b'location.replace("/join?code=abcdefgh1")' in page


def test_adding_again_is_the_same_server(mine, other):
    first = here(mine, {"do": "add", "link": other.link})[1]["id"]
    assert here(mine, {"do": "add", "link": other.link,
                       "name": "Den"})[1]["id"] == first
    assert here(mine, {"do": "again", "id": first,
                       "link": other.link})[1]["id"] == first
    assert [s["name"] for s in here(mine)[1]["servers"]] == ["Den"]


def test_remove_signs_out_and_forgets(mine, other):
    made = here(mine, {"do": "add", "link": other.link})[1]
    port, cookie, _ = opened(made["url"])
    assert here(mine, {"do": "remove", "id": made["id"]})[1]["servers"] == []
    assert json.loads(other.handler.seen[-1][2])["name"] == "people-sign-out"
    assert servers._jar(made["id"]) == {}
    # Its port is never another server's: a browser keeps things by it.
    assert port in servers._read()["retired"]
    with pytest.raises(ValueError):
        servers.open_link(made["id"])


def test_a_restart_carries_on(mine, other):
    port, cookie, _ = opened(
        here(mine, {"do": "add", "link": other.link})[1]["url"])
    for gate in servers._gates.values():
        for listener in gate._listeners:
            listener.shutdown()
            listener.server_close()
    servers._gates.clear()
    servers.start(f"http://127.0.0.1:{mine.port}")
    assert ask(port, "GET", "/api/state", Cookie=cookie)[0] == 200


# Who may -----------------------------------------------------------------


def test_only_here_and_only_the_owner(mine):
    assert here(mine)[0] == 200
    access = mine.session.access
    device = access.sign_in("127.0.0.1", "FlashDevice/1.0 watchOS")
    assert here(mine, X_Flash_Token="", X_Flash_Device=device)[0] == 400
    people.turn_on("Nat")
    who = people.join(people.invite(people.OWNER), "Ada", "password1")
    key = access.sign_in("127.0.0.1", "Browser", person=who)
    status, said = here(mine, X_Flash_Token="",
                        Cookie=f"{mine.cookie_name}={key}")
    assert status == 400 and "owner" in said["error"]
    assert here(mine)[0] == 200


def test_the_page_opens_without_a_key_and_tells_nothing(mine):
    status, headers, page = ask(mine.port, "GET", "/servers",
                                host="127.0.0.1")
    assert status == 200 and b"Flash servers" in page
    assert headers["X-Frame-Options"] == "DENY"
    assert mine.token.encode() not in page
    assert ask(mine.port, "GET", "/api/servers", host="127.0.0.1")[0] == 403


# Two real ones -------------------------------------------------------------


def test_a_real_flash_with_people(mine):
    """The other Flash's own sign-in, through here, and what it holds a
    member back from it still does."""

    there = _serving(web.Server(0))
    try:
        people.turn_on("Nat")
        people.join(people.invite(people.OWNER), "Ada", "password1")
        made = here(mine, {"do": "add",
                           "link": f"http://127.0.0.1:{there.port}"})[1]
        port, cookie, _ = opened(made["url"])
        own = {"Cookie": cookie, "Origin": f"http://localhost:{port}"}
        status, _, page = ask(port, "GET", "/", Cookie=cookie,
                              Accept="text/html")
        assert status == 403 and b'type="password"' in page
        assert ask(port, "POST", "/api/signin", {
            "name": "Ada", "password": "wrongwrong"}, **own)[0] == 403
        status, headers, _ = ask(port, "POST", "/api/signin", {
            "name": "Ada", "password": "password1"}, **own)
        assert status == 200 and headers["Set-Cookie"] is None
        assert ask(port, "GET", "/", Cookie=cookie,
                   Accept="text/html")[0] == 200
        status, _, data = ask(port, "POST", "/api/command",
                              {"name": "people"}, **own)
        assert json.loads(data)["me"]["role"] == "member"
        status, _, data = ask(port, "POST", "/api/command", {
            "name": "people-member-mode", "arg": "ultra"}, **own)
        assert status == 400
    finally:
        there.shutdown()
        there.server_close()


def test_pairing_preview_and_verified_success(mine, other, store):
    status, found = here(mine, {"do": "preview", "link": other.link})
    assert status == 200
    assert found == {
        "address": other.at,
        "name": "Flash at 127.0.0.1",
        "authorization": "link",
        "unencrypted": False,
    }
    assert here(mine)[1]["servers"] == []
    assert all("token=" not in path for path, _, _ in other.handler.seen)
    assert other.handler.token not in json.dumps(found)
    made = here(mine, {"do": "add", "link": other.link, "name": "Studio"})[1]
    assert made["paired"] is True
    assert made["name"] == "Studio"
    assert here(mine, {"do": "confirm", "id": made["id"]})[1]["paired"]
    assert other.handler.token not in (store / "servers.json").read_text()
    other.handler._in = lambda self: False
    assert not here(mine, {"do": "confirm", "id": made["id"]})[1]["paired"]


def test_pairing_link_without_authentication_not_saved(mine, other):
    other.handler._in = lambda self: False
    status, result = here(mine, {"do": "add", "link": other.link})
    assert status == 400
    assert "finish signing in" in result["error"]
    assert here(mine)[1]["servers"] == []


def test_pending_account_only_confirmed_after_real_sign_in(mine):
    there = _serving(web.Server(0))
    try:
        people.turn_on("Nat")
        people.join(people.invite(people.OWNER), "Ada", "password1")
        link = f"http://127.0.0.1:{there.port}"
        assert here(mine, {"do": "preview", "link": link})[1][
            "authorization"] == "account"
        made = here(mine, {"do": "add", "link": link, "name": "Lab"})[1]
        check = {"do": "confirm", "id": made["id"]}
        assert not made["paired"]
        assert not here(mine, check)[1]["paired"]
        port, cookie, _ = opened(made["url"])
        own = {"Cookie": cookie, "Origin": f"http://localhost:{port}"}
        assert ask(port, "POST", "/api/signin", {
            "name": "Ada", "password": "wrongwrong"}, **own)[0] == 403
        assert not here(mine, check)[1]["paired"]
        assert ask(port, "POST", "/api/signin", {
            "name": "Ada", "password": "password1"}, **own)[0] == 200
        assert here(mine, check)[1]["paired"]
    finally:
        there.shutdown()
        there.server_close()


def test_discovery_only_accepts_nearby_pairing_announcements(monkeypatch):
    received = iter([
        (b"FLASH-PAIR 7433", ("192.168.0.11", 1234)),
        (b"FLASH-PAIR 7433", ("192.168.0.11", 1234)),
        (b"FLASH-PAIR 7433", ("192.168.0.10", 1234)),
        (b"FLASH-PAIR 7433", ("8.8.8.8", 1234)),
        (b"FLASH-PAIR 99999", ("192.168.0.12", 1234)),
        (b"FLASH-PAIR 7433 token=abc", ("192.168.0.13", 1234)),
        (b"FLASH-PAIR 7434", ("192.168.0.14", 1234)),
    ])

    class Listener:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def bind(self, addr):
            assert addr == ("", web.PAIR_BEACON_PORT)

        def settimeout(self, seconds):
            assert seconds > 0

        def recvfrom(self, size):
            assert size == 64
            try:
                return next(received)
            except StopIteration:
                raise TimeoutError from None

    monkeypatch.setattr(servers.socket, "socket", lambda *_: Listener())
    assert servers.discover(web.PAIR_BEACON_PORT, {"192.168.0.10"}) == [
        {"address": "http://192.168.0.11:7433",
         "name": "Flash at 192.168.0.11"},
        {"address": "http://192.168.0.14:7434",
         "name": "Flash at 192.168.0.14"},
    ]
