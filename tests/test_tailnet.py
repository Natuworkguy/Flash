"""Flash on a tailnet: a private network of the owner's own devices."""

from types import SimpleNamespace

import pytest

from flash import web


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    monkeypatch.setattr(web, "_tailnet_named", (0.0, []))
    monkeypatch.setattr(web, "_interfaces", lambda: ("en0", {
        "en0": ["192.168.1.5"],
        "utun4": ["100.101.2.3"],
        "lo0": ["127.0.0.1"],
    }))


def test_its_address_on_the_tailnet():
    assert web.tailnet_addresses() == ["100.101.2.3"]  # nosec B101


def test_no_tailnet_no_address(monkeypatch):
    monkeypatch.setattr(web, "_interfaces",
                        lambda: ("en0", {"en0": ["192.168.1.5"]}))
    assert web.tailnet_addresses() == []  # nosec B101
    assert web.tailnet_names() == []  # nosec B101


def test_its_name_on_the_tailnet(monkeypatch):
    asked = []

    def lookup(ip):
        asked.append(ip)
        return ("Studio.example.ts.net.", [], [ip])

    monkeypatch.setattr(web.socket, "gethostbyaddr", lookup)
    assert web.tailnet_names() == ["studio.example.ts.net"]  # nosec B101
    # Kept a while: not asked again.
    assert web.tailnet_names() == ["studio.example.ts.net"]  # nosec B101
    assert asked == ["100.101.2.3"]  # nosec B101


def test_a_name_that_is_only_an_address_is_no_name(monkeypatch):
    monkeypatch.setattr(web.socket, "gethostbyaddr",
                        lambda ip: (ip, [], [ip]))
    assert web.tailnet_names() == []  # nosec B101


def test_a_lookup_that_fails_gives_no_name(monkeypatch):
    def fails(ip):
        raise OSError("no name")

    monkeypatch.setattr(web.socket, "gethostbyaddr", fails)
    assert web.tailnet_names() == []  # nosec B101


def test_devices_are_told_the_tailnet_first(monkeypatch):
    monkeypatch.setattr(web, "lan_addresses",
                        lambda every=False: ["192.168.1.5", "100.101.2.3"])
    monkeypatch.setattr(web, "tailnet_names",
                        lambda: ["studio.example.ts.net"])
    monkeypatch.setattr(web.socket, "gethostname", lambda: "studio")
    session = web.Session()
    session.lan, session.port = True, 7433
    found = web.command(session, {"name": "addresses"})["addresses"]
    assert found == [  # nosec B101
        "http://studio.example.ts.net:7433",
        "http://100.101.2.3:7433",
        "http://192.168.1.5:7433",
        "http://studio.local:7433",
    ]


def test_the_tailnet_name_is_a_name_flash_answers_to(monkeypatch):
    monkeypatch.setattr(web, "tailnet_names",
                        lambda: ["studio.example.ts.net"])
    monkeypatch.setattr(web, "own_hosts", lambda: set())
    monkeypatch.setattr(web.socket, "gethostname", lambda: "studio")
    handler = web.Handler.__new__(web.Handler)
    handler.server = SimpleNamespace(
        session=SimpleNamespace(tunnel=SimpleNamespace(host="")),
        server_address=("192.0.2.2", 7433), lan=True)
    named = "studio.example.ts.net:7433"
    assert handler._host_allowed(named)  # nosec B101
    assert not handler._host_allowed("elsewhere.example:7433")  # nosec B101
    handler.server.lan = False
    assert not handler._host_allowed(named)  # nosec B101
