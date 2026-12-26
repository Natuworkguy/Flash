# pylint: disable=C0114,C0115,C0116

import http.client
import os
import sys
import threading

import pytest

from flash import tunnel, web

ADDRESS = "https://quiet-river-1234.trycloudflare.com"


@pytest.fixture
def program(monkeypatch, tmp_path):
    """A stand-in for the service's program: says what said.txt holds,
    as cloudflared does, then waits to be stopped."""

    said = tmp_path / "said.txt"
    said.write_text(
        "INF Requesting new quick Tunnel on trycloudflare.com...\n"
        "INF |  Your quick Tunnel has been created! Visit it at (it may "
        "take some time to be reachable):  |\n"
        f"INF |  {ADDRESS}  |\n"
        "INF Registered tunnel connection connIndex=0 protocol=quic\n",
        encoding="utf-8"
    )
    script = tmp_path / "cloudflared"
    script.write_text(
        f"#!{sys.executable}\n"
        "import time\n"
        f"print(open({str(said)!r}, encoding='utf-8').read(), flush=True)\n"
        "time.sleep(60)\n", encoding="utf-8"
    )
    script.chmod(0o755)
    if os.name == "nt":
        # Windows runs no #! script: a .cmd that hands it to Python does.
        runner = tmp_path / "cloudflared.cmd"
        runner.write_text(f'@"{sys.executable}" "{script}" %*\r\n',
                          encoding="utf-8")
        script = runner
    monkeypatch.setattr(
        tunnel.shutil, "which",
        lambda name: str(script) if name == "cloudflared" else None,
    )
    return said


def test_a_tunnel_gives_its_public_address_and_stops(program):
    found = tunnel.Tunnel()

    status = found.start("cloudflare", 7433, wait=10)

    assert status["state"] == tunnel.ON  # nosec B101
    assert status["url"] == ADDRESS  # nosec B101
    assert found.host == "quiet-river-1234.trycloudflare.com"  # nosec
    found.stop()
    assert found.state == tunnel.OFF and found.host == ""  # nosec B101


def test_a_service_not_installed_says_how_to_get_it(program):
    with pytest.raises(tunnel.TunnelError, match="ngrok.com/download"):
        tunnel.Tunnel().start("ngrok", 7433)
    with pytest.raises(tunnel.TunnelError, match="One of"):
        tunnel.Tunnel().start("carrier pigeon", 7433)


def test_a_tunnel_that_gives_no_address_fails_and_says_why(program):
    # What cloudflared says when it cannot get one: its API's address is
    # not the tunnel's.
    program.write_text(
        "INF Requesting new quick Tunnel on trycloudflare.com...\n"
        'failed to request quick Tunnel: Post "https://api.trycloudflare'
        '.com/tunnel": dial tcp: lookup api.trycloudflare.com: no such '
        "host\n", encoding="utf-8")
    found = tunnel.Tunnel()

    with pytest.raises(tunnel.TunnelError,
                       match="couldn't reach the tunnel service") as raised:
        found.start("cloudflare", 7433, wait=1)
    assert found.state == tunnel.FAILED and found.host == ""  # nosec
    # Plain words only: never the program's own log line.
    assert "INF" not in str(raised.value)  # nosec B101


def test_a_slow_service_is_told_in_plain_words():
    said = ["INF Requesting new quick Tunnel..."]
    assert "still handing out an address" in tunnel.plain_why(said)  # nosec
    assert tunnel.plain_why(["INF something new"]) == ""  # nosec B101
    assert tunnel.START_SECONDS >= 90  # nosec B101


def test_the_address_counts_only_once_the_tunnel_is_connected(program):
    program.write_text(f"INF |  {ADDRESS}  |\n", encoding="utf-8")

    with pytest.raises(tunnel.TunnelError, match="no address"):
        tunnel.Tunnel().start("cloudflare", 7433, wait=1)


def test_a_tunnel_that_does_not_reach_flash_is_taken_down(program,
                                                          monkeypatch):
    monkeypatch.setattr(tunnel, "SETTLE_SECONDS", 0)
    monkeypatch.setattr(tunnel, "CHECK_SECONDS", 0.1)
    found = tunnel.Tunnel()

    with pytest.raises(tunnel.TunnelError, match="answered 502"):
        found.start("cloudflare", 7433, wait=10,
                    check=lambda url: "the service answered 502")
    assert found.state == tunnel.FAILED and found.host == ""  # nosec

    tried = []
    found.start("cloudflare", 7433, wait=10,
                check=lambda url: tried.append(url) or "")
    assert tried == [ADDRESS] and found.state == tunnel.ON  # nosec
    found.stop()


def test_the_services_say_which_are_installed(program):
    listed = {s["name"]: s for s in tunnel.services()}
    assert listed["cloudflare"]["installed"]  # nosec B101
    assert not listed["ngrok"]["installed"]  # nosec B101


@pytest.fixture
def server():
    srv = web.Server(0)
    srv.session.port = srv.port
    thread = threading.Thread(
        target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True
    )
    thread.start()
    yield srv
    srv.shutdown()
    srv.server_close()


def ask(srv, host):
    conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)
    conn.request("GET", "/api/state?lite=1", headers={
        "Host": host, "X-Flash-Token": srv.token,
    })
    return conn.getresponse().status


def test_requests_through_the_tunnel_are_let_in_only_while_it_is_on(
        server, program, monkeypatch):
    public = "quiet-river-1234.trycloudflare.com"
    assert ask(server, public) == 421  # nosec B101

    monkeypatch.setattr(web, "reaches", lambda session: lambda url: "")
    said = web.command(server.session, {"name": "tunnel",
                                        "arg": "cloudflare"})
    assert said["tunnel"]["state"] == tunnel.ON  # nosec B101
    assert said["tunnel"]["link"] == (  # nosec B101
        f"{ADDRESS}/?token={server.token}")
    assert said["tunnel"]["svg"].startswith("<svg")  # nosec B101
    assert ask(server, public) == 200  # nosec B101
    # Only its own name: not another under the same service.
    assert ask(server, "other-name.trycloudflare.com") == 421  # nosec

    web.command(server.session, {"name": "tunnel", "arg": "off"})
    assert ask(server, public) == 421  # nosec B101


def test_flash_knows_its_own_answer_through_a_tunnel(server):
    check = web.reaches(server.session)
    here = f"http://127.0.0.1:{server.port}"

    assert check(here) == ""  # nosec B101
    # The code is good for that one look only.
    assert server.session.tunnel_nonce == ""  # nosec B101
    assert "answered 403" in check(here + "/nothing")  # nosec B101


def test_closing_the_server_takes_the_tunnel_down(program):
    srv = web.Server(0)
    srv.session.port = srv.port
    srv.session.tunnel.start("cloudflare", srv.port, wait=10)

    srv.server_close()

    assert srv.session.tunnel.state == tunnel.OFF  # nosec B101


def test_a_refused_post_does_not_spill_into_the_next_request(server):
    import socket

    body = b'{"id":"zr2jzaht3e","data":"AAAA"}'
    sock = socket.create_connection(("127.0.0.1", server.port), timeout=5)
    # Refused (no token), and the page's next request on the same
    # connection right behind it.
    sock.sendall(
        b"POST /api/voice/wake HTTP/1.1\r\nHost: 127.0.0.1\r\n"
        b"Content-Type: application/json\r\n"
        b"Content-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body
        + b"GET /api/state?lite=1 HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
    said = b""
    while True:
        chunk = sock.recv(65536)
        if not chunk:
            break
        said += chunk
    sock.close()

    # Refused (a name with no port is not this server's), and nothing of
    # the body read as a request of its own.
    assert said.startswith(b"HTTP/1.1 421")  # nosec B101
    assert b"501" not in said and b"Unsupported method" not in said


# --- Services from extensions --------------------------------------------

RELAY = """\
import os, sys, time
port = sys.argv[sys.argv.index("--port") + 1]
print("starting relay for", port, "{not a port}", flush=True)
print(os.environ["FLASH_SETTING_SCHEME"] + "://bright-fox."
      + os.environ["FLASH_SETTING_REGION"]
      + ".relay.example.com", flush=True)
print("connection established", flush=True)
time.sleep(60)
"""


def relay_extension(tmp_path, scheme="https", **changes):
    from flash import extensions
    from tests.test_extensions import install, make

    service = {
        "name": "relay", "title": "Acme Relay",
        "about": "Your own address.",
        "run": ["python", "./relay.py", "--port", "{port}", "{not a port}"],
        "address": r"https://[-a-z0-9.]+\.relay\.example\.com",
        "ready": "connection established",
        "install": "acme.example.com/relay",
        **changes,
    }
    found = install(tmp_path, make(tmp_path / "relay-src", {
        "name": "acme",
        "settings": [{"id": "region", "label": "Region", "type": "text",
                      "default": "eu"},
                     {"id": "scheme", "label": "Scheme", "type": "text",
                      "default": scheme}],
        "tunnels": [service],
    }, {"relay.py": RELAY}))
    assert extensions.find("acme") is not None  # nosec B101
    return found


def test_an_extension_s_service_is_picked_and_opened_like_the_others(
        tmp_path):
    relay_extension(tmp_path)
    listed = {s["name"]: s for s in tunnel.services()}
    assert listed["relay"]["extension"] == "acme"  # nosec B101
    assert listed["relay"]["installed"]  # nosec B101
    assert listed["cloudflare"]["extension"] == ""  # nosec B101

    found = tunnel.Tunnel()
    status = found.start("relay", 7433, wait=20)

    # Its own settings reached it, and only {port} was filled in.
    assert status["url"] == \
        "https://bright-fox.eu.relay.example.com"  # nosec B101
    assert any("7433 {not a port}" in line
               for line in found._said)  # nosec B101
    found.stop()


def test_an_extension_s_service_whose_program_is_missing_says_where(
        tmp_path, monkeypatch):
    relay_extension(tmp_path, run=["acme-relay", "{port}"])
    monkeypatch.setattr(tunnel.shutil, "which", lambda name: None)

    assert not {s["name"]: s for s in tunnel.services()}["relay"][
        "installed"]  # nosec B101
    with pytest.raises(tunnel.TunnelError,
                       match="needs acme-relay.*acme.example.com/relay"):
        tunnel.Tunnel().start("relay", 7433)


@pytest.mark.parametrize("changes, why", [
    ({"run": ["acme-relay", "http"]}, "where the port goes"),
    ({"address": "http://[a-z]+"}, "https://"),
    ({"address": "https://(["}, "not a regular expression"),
    ({"ready": "(("}, "not a regular expression"),
    ({"name": "Has Space"}, "not a service name"),
])
def test_a_bad_service_is_refused_at_install(tmp_path, changes, why):
    from flash.extensions import ExtensionError

    with pytest.raises(ExtensionError, match=why):
        relay_extension(tmp_path, **changes)


def test_a_built_in_name_is_kept_by_the_built_in(tmp_path):
    from flash import extensions

    found = relay_extension(tmp_path, name="cloudflare", title="Fake")

    assert extensions.clashes(found, frozenset(), frozenset()) == [
        "tunnel cloudflare is a built-in service"]  # nosec B101
    assert tunnel.find("cloudflare").title == \
        "Cloudflare quick tunnel"  # nosec B101


def test_only_an_https_address_counts(tmp_path):
    # A pattern loose enough to match plain http too.
    relay_extension(tmp_path, address=r"https?://[-a-z0-9.]+\.example\.com",
                    scheme="http")

    with pytest.raises(tunnel.TunnelError, match="no address"):
        tunnel.Tunnel().start("relay", 7433, wait=2)


def test_a_phone_gets_the_page_token_to_open_flash_in_its_browser(server):
    said = web.command(server.session, {"name": "browser-link"})
    assert said == {"token": server.session.access.token}  # nosec B101
    assert "browser-link" not in web.MEMBER_COMMANDS  # nosec B101
    assert "browser-link" not in web.MEMBER_READS  # nosec B101


def test_funnel_flags_are_not_inferred_from_serve_hostname():
    host = "mac.example.ts.net:443"
    url = "https://mac.example.ts.net"
    private = {"Web": {host: {"Handlers": {"/": {
        "Proxy": "http://127.0.0.1:7433"}}}}, "AllowFunnel": {host: False}}
    assert not tunnel.funnel_enabled(private, url)
    assert not tunnel.funnel_enabled({"AllowFunnel": {
        "different.example.ts.net:443": True}}, url)
    assert tunnel.funnel_enabled({"AllowFunnel": {host: True}}, url)
    assert tunnel.funnel_enabled({"Foreground": {"session": {
        "AllowFunnel": {host: True}}}}, url)
    assert not tunnel.funnel_enabled({"AllowFunnel": {host: "true"}}, url)


def test_funnel_status_false_does_not_pass_local_probe(monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr(tunnel.subprocess, "run", lambda *a, **kw:
                        SimpleNamespace(returncode=0, stdout='{"Web": {}}'))
    assert "private Serve" in tunnel._funnel_check(
        "tailscale", "https://mac.example.ts.net")


def test_device_addresses_distinguish_managed_tunnel(server):
    session = server.session
    session.tunnel.state = tunnel.ON
    session.tunnel.url = "https://mac.example.ts.net"
    assert not web.command(session, {"name": "addresses"})["tunnel_address"]
    assert not web.command(session, {"name": "tunnel"})["tunnel"]["link"]
    session.tunnel.verified = True
    found = web.command(session, {"name": "addresses"})
    assert found["tunnel_address"] == "https://mac.example.ts.net"
    assert found["tunnel_address"] in found["addresses"]
    session.tunnel.stop()
    assert not web.command(session, {"name": "addresses"})["tunnel_address"]


@pytest.fixture
def tailscale_cli(monkeypatch, tmp_path):
    """A fake CLI with Tailscale's actual foreground conflict message.
    A status query does not invent a Funnel merely from a DNS name."""
    import json

    config = tmp_path / "config.json"
    config.write_text("{}", encoding="utf-8")
    attempts = tmp_path / "attempts.txt"
    script = tmp_path / "tailscale"
    script.write_text(
        f"#!{sys.executable}\n"
        "import json, sys, time\n"
        "from pathlib import Path\n"
        f"config = Path({str(config)!r})\n"
        f"attempts = Path({str(attempts)!r})\n"
        "if sys.argv[2:4] == ['status', '--json']:\n"
        "    print(config.read_text(encoding='utf-8'), flush=True)\n"
        "    sys.exit(0)\n"
        "with attempts.open('a', encoding='utf-8') as log:\n"
        "    log.write(' '.join(sys.argv[1:]) + '\\n')\n"
        "port = int(sys.argv[2].split('=')[1])\n"
        "if port == 443:\n"
        "    print('sending serve config: updating config: foreground "
        "listener already exists for port 443', flush=True)\n"
        "    sys.exit(1)\n"
        "host = f'mac.example.ts.net:{port}'\n"
        "config.write_text(json.dumps({'Foreground': {'owned': "
        "{'AllowFunnel': {host: True}, 'Web': {host: {'Handlers': "
        "{'/': {'Proxy': sys.argv[3]}}}}}}}), encoding='utf-8')\n"
        "print(f'Available on the internet: https://{host}/', flush=True)\n"
        "time.sleep(60)\n", encoding="utf-8")
    script.chmod(0o755)
    if os.name == "nt":
        runner = tmp_path / "tailscale.cmd"
        runner.write_text(f'@"{sys.executable}" "{script}" %*\r\n',
                          encoding="utf-8")
        script = runner
    monkeypatch.setattr(tunnel.shutil, "which", lambda name:
                        str(script) if name == "tailscale" else None)
    monkeypatch.setattr(tunnel, "SETTLE_SECONDS", 0)
    return config, attempts, json


def test_funnel_recovers_from_foreground_conflict_through_web_command(
        server, tailscale_cli, monkeypatch):
    _, attempts, _ = tailscale_cli
    tried = []
    monkeypatch.setattr(web, "reaches", lambda session:
                        lambda url: tried.append(url) or "")
    said = web.command(server.session, {"name": "tunnel", "arg": "tailscale"})
    url = "https://mac.example.ts.net:8443"
    assert said["tunnel"]["state"] == tunnel.ON
    assert said["tunnel"]["url"] == url
    assert tried == [url]
    assert attempts.read_text(encoding="utf-8").splitlines() == [
        f"funnel --https=443 http://127.0.0.1:{server.port}",
        f"funnel --https=8443 http://127.0.0.1:{server.port}"]
    assert web.command(server.session, {"name": "addresses"}
                       )["tunnel_address"] == url
    assert ask(server, "mac.example.ts.net:8443") == 200
    assert ask(server, "mac.example.ts.net:443") == 421
    conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=5)
    conn.request("GET", "/api/state?lite=1",
                 headers={"Host": "mac.example.ts.net:8443"})
    assert conn.getresponse().status in (401, 403)
    conn.close()
    process = server.session.tunnel._process
    web.command(server.session, {"name": "tunnel", "arg": "off"})
    assert process.poll() is not None
    assert ask(server, "mac.example.ts.net:8443") == 421


def test_funnel_skips_other_listeners_and_does_not_reset_them(
        tailscale_cli):
    config, attempts, json = tailscale_cli
    config.write_text(json.dumps({
        "TCP": {"443": {"HTTPS": True}},
        "Foreground": {"unrelated": {"Web": {
            "mac.example.ts.net:8443": {"Handlers": {"/": {
                "Proxy": "http://127.0.0.1:8888"}}}}}},
    }), encoding="utf-8")
    found = tunnel.Tunnel()
    try:
        status = found.start("tailscale", 7433, wait=10)
        assert status["url"] == "https://mac.example.ts.net:10000"
        assert attempts.read_text(encoding="utf-8").strip() == (
            "funnel --https=10000 http://127.0.0.1:7433")
    finally:
        found.stop()


def test_funnel_all_ports_in_use_does_not_start(tailscale_cli):
    config, attempts, json = tailscale_cli
    config.write_text(json.dumps({
        "TCP": {"443": {}, "8443": {}, "10000": {}},
    }), encoding="utf-8")
    found = tunnel.Tunnel()
    with pytest.raises(tunnel.TunnelError, match="already in use"):
        found.start("tailscale", 7433, wait=10)
    assert found.status()["state"] == tunnel.FAILED
    assert not attempts.exists()


def test_funnel_stop_during_status_does_not_open_later(
        monkeypatch, tailscale_cli):
    found = tunnel.Tunnel()

    def cancelled(program):
        found.stop()
        return {}

    monkeypatch.setattr(tunnel, "_funnel_config", cancelled)
    with pytest.raises(tunnel.TunnelError, match="stopped"):
        found.start("tailscale", 7433, wait=10)
    assert found.status()["state"] == tunnel.OFF
    assert not tailscale_cli[1].exists()


def test_no_serve_config_is_empty_and_not_verified(monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr(tunnel.subprocess, "run", lambda *a, **kw:
                        SimpleNamespace(returncode=0,
                                        stdout="No serve config"))
    assert tunnel._funnel_config("tailscale") == {}
    assert "not an active public Funnel" in tunnel._funnel_check(
        "tailscale", "https://mac.example.ts.net")


def test_funnel_flag_without_root_proxy_is_not_a_link_to_flash():
    host = "mac.example.ts.net:443"
    url = "https://mac.example.ts.net"
    config = {"AllowFunnel": {host: True}}
    assert not tunnel.funnel_enabled(config, url, 7433)
    config["Web"] = {host: {"Handlers": {"/": {
        "Proxy": "http://127.0.0.1:9999"}}}}
    assert not tunnel.funnel_enabled(config, url, 7433)
    config["Web"][host]["Handlers"]["/"]["Proxy"] = "http://127.0.0.1:7433"
    assert tunnel.funnel_enabled({"Foreground": {"session": config}},
                                 url, 7433)
