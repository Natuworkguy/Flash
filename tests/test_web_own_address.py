"""Flash through a tunnel its owner runs: a paired watch gets in under any
name with its key, a page on another site still does not, and an address
Flash is told of is answered to and handed to devices."""

# pylint: disable=C0116,W0621

import http.client
import json
import threading

import pytest

from flash import ai, web


@pytest.fixture
def server(tmp_path, monkeypatch):
    monkeypatch.setattr(ai, "ENV_PATH", str(tmp_path / ".flash.env"))
    # Set through the monkeypatch, so whatever a test keeps goes after it.
    monkeypatch.setenv(web.OWN_ADDRESS_SETTING, "")
    srv = web.Server(0)
    thread = threading.Thread(
        target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True
    )
    thread.start()
    yield srv
    srv.shutdown()
    srv.server_close()


def request(srv, method, path, body=None, headers=None):
    port = srv.server_address[1]
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    sent = {"Host": f"127.0.0.1:{port}"}
    if body is not None:
        sent["Content-Type"] = "application/json"
    sent.update(headers or {})
    conn.request(method, path,
                 body=json.dumps(body) if body is not None else None,
                 headers=sent)
    response = conn.getresponse()
    data = response.read()
    conn.close()
    return response.status, data


WATCH = "FlashDevice/1.0 watchOS"
TUNNEL = "flash-home.example.net"


def paired_watch(srv) -> str:
    code = web.command(srv.session, {"name": "device-pair"})["code"]
    status, data = request(srv, "POST", "/api/pair",
                           {"code": code, "name": "Wrist"},
                           headers={"User-Agent": WATCH})
    assert status == 200  # nosec B101
    return json.loads(data)["key"]


def test_typed_addresses_are_kept_plainly():
    assert web.own_address("flash.example.com") == "https://flash.example.com"  # nosec B101
    assert web.own_address(" HTTPS://Flash.Example.com/x?y ") == "https://flash.example.com"  # nosec B101
    assert web.own_address("https://a.example:443") == "https://a.example"  # nosec B101
    assert web.own_address("http://1.2.3.4:8080") == "http://1.2.3.4:8080"  # nosec B101
    assert web.own_address("  ") == ""  # nosec B101
    with pytest.raises(ValueError):
        web.own_address("ftp://flash.example.com")


def test_a_paired_watch_gets_in_through_a_tunnel_flash_was_not_told_of(server):
    key = paired_watch(server)
    status, data = request(server, "GET", "/api/state?lite=1", headers={
        "Host": TUNNEL, "X-Flash-Device": key, "User-Agent": WATCH,
        "X-Forwarded-For": "203.0.113.9"})
    assert status == 200, data  # nosec B101
    # Where it was, as the tunnel says, not this machine.
    assert server.session.access.about(key)["address"] == "203.0.113.9"  # nosec B101
    status, _ = request(server, "POST", "/api/command", {"name": "addresses"},
                        headers={"Host": TUNNEL, "X-Flash-Device": key,
                                 "User-Agent": WATCH})
    assert status == 200  # nosec B101


def test_a_page_on_another_site_still_cannot_get_in(server):
    key = paired_watch(server)
    # A browser always says where a request comes from: even with a key,
    # a rebinding page is turned away.
    status, _ = request(server, "GET", "/api/state", headers={
        "Host": f"evil.example:{server.port}", "X-Flash-Device": key,
        "Origin": f"http://evil.example:{server.port}"})
    assert status == 421  # nosec B101
    # A made-up key, a browser's token or nothing: turned away too.
    for headers in ({"X-Flash-Device": "guess"},
                    {"X-Flash-Token": server.token}, {}):
        status, data = request(server, "GET", "/api/state",
                               headers={"Host": TUNNEL, **headers})
        assert status == 421  # nosec B101
        assert b"Your own public address" in data  # nosec B101


def test_a_signed_in_browsers_key_is_no_device_key(server):
    key = server.session.access.sign_in("127.0.0.1", "Mozilla/5.0")
    status, _ = request(server, "GET", "/api/state",
                        headers={"Host": TUNNEL, "X-Flash-Device": key})
    assert status == 421  # nosec B101


def test_turned_away_under_a_strange_name_is_not_a_sign_out(server):
    # The watch forgets its key on "forbidden": a name Flash doesn't know
    # is said as itself, with what to do.
    status, data = request(server, "POST", "/api/pair", {"code": "123456"},
                           headers={"Host": TUNNEL})
    assert status == 421  # nosec B101
    said = json.loads(data)["error"]
    assert TUNNEL in said and "Settings" in said  # nosec B101
    status, data = request(server, "GET", "/c/0123abcd",
                           headers={"Host": TUNNEL})
    assert status == 421  # nosec B101
    assert b"doesn't know this address" in data  # nosec B101


def test_an_address_of_your_own_is_answered_to_and_handed_on(server):
    said = web.command(server.session, {"name": "public-address",
                                        "arg": f"{TUNNEL}, {TUNNEL}"})
    assert said["own"] == [f"https://{TUNNEL}"]  # nosec B101
    assert f"https://{TUNNEL}" in said["addresses"]  # nosec B101
    assert web.tunnel_info(server.session)["own"] == [f"https://{TUNNEL}"]  # nosec B101
    # Kept, so it lasts past a restart.
    with open(ai.ENV_PATH, encoding="utf-8") as kept:
        assert TUNNEL in kept.read()  # nosec B101

    # Pairing through it, and the page with its token.
    code = web.command(server.session, {"name": "device-pair"})["code"]
    token = server.session.access.token
    for host in (TUNNEL, TUNNEL + ":443"):
        status, _ = request(server, "GET", "/api/state",
                            headers={"Host": host, "X-Flash-Token": token})
        assert status == 200  # nosec B101
    status, data = request(server, "POST", "/api/pair",
                           {"code": code, "name": "Wrist"},
                           headers={"Host": TUNNEL, "User-Agent": WATCH})
    assert status == 200, data  # nosec B101

    web.command(server.session, {"name": "public-address", "arg": "off"})
    assert web.own_addresses() == []  # nosec B101
    status, _ = request(server, "GET", "/api/state",
                        headers={"Host": TUNNEL,
                                 "X-Flash-Token": server.session.access.token})
    assert status == 421  # nosec B101


def test_a_port_of_your_own_is_matched_with_its_port(server):
    web.command(server.session, {"name": "public-address",
                                 "arg": "http://203.0.113.4:8433"})
    token = server.session.access.token
    assert request(server, "GET", "/api/state", headers={
        "Host": "203.0.113.4:8433", "X-Flash-Token": token})[0] == 200  # nosec B101
    assert request(server, "GET", "/api/state", headers={
        "Host": "203.0.113.4", "X-Flash-Token": token})[0] == 421  # nosec B101


def test_junk_is_not_kept(server):
    with pytest.raises(ValueError):
        web.command(server.session, {"name": "public-address",
                                     "arg": "ftp://nope.example"})
    assert web.own_addresses() == []  # nosec B101


def test_why_a_name_is_turned_away_says_what_to_do():
    assert "Your own public address" in web.misdirected("x.example.net")  # nosec B101
    assert "from your network" in web.misdirected("192.168.1.20:7433")  # nosec B101
    assert "from your network" in web.misdirected("my-mac.local:7433")  # nosec B101
    # On the network already: a name it doesn't know is a tunnel's.
    assert "Your own public address" in web.misdirected(  # nosec B101
        "x.example.net", lan=True)
    assert "port" in web.misdirected("127.0.0.1")  # nosec B101
