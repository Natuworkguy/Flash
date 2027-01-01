from __future__ import annotations

import base64
import hashlib
import json
import threading
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, utils

from flash import apns, people


@pytest.fixture(params=("platform", "memory"))
def setup(tmp_path, monkeypatch, request):
    monkeypatch.setattr(apns.paths, "FLASH_DIR", tmp_path)
    root = tmp_path / "apns"
    root.mkdir(mode=0o700)
    key = ec.generate_private_key(ec.SECP256R1())
    config = ("sandbox", "com.test.flash", "A123456789", "B123456789", key)
    monkeypatch.setattr(apns, "_config", lambda: config)
    browser = "test-device-key"
    fingerprint = hashlib.sha256(browser.encode()).hexdigest()
    valid = {fingerprint: {"agent": "FlashDevice/1.0 iOS", "product": "iOS"}}
    access = SimpleNamespace(apns_device=lambda k: valid.get(k, {}))
    chat = SimpleNamespace(
        id="test",
        owner=people.OWNER,
        shared=False,
        incognito=False,
        device="",
        busy=True,
        agent_reports={},
    )
    session = SimpleNamespace(access=access, chats={"test": chat}, asks={})
    sent = []

    def send(*args):
        sent.append(args)
        return 200, ""

    delivery = apns.Delivery(session, SimpleNamespace(send=send))
    if request.param == "memory" or not apns._supported():
        # Keep the registration/state-machine tests on Windows using
        # memory only, not a counterfeit POSIX filesystem permission check.
        monkeypatch.setattr(apns, "_supported", lambda: True)
        kept = {}

        def load():
            return json.loads(json.dumps(kept))

        def save():
            kept.clear()
            kept.update(json.loads(json.dumps(delivery.records)))

        monkeypatch.setattr(delivery, "_load", load)
        monkeypatch.setattr(delivery, "_save", save)
        root = None
    args = {
        "arg": "register",
        "server": "phone-server",
        "scope": hashlib.sha256(
            ("phone-server\0" + browser).encode()
        ).hexdigest(),
        "token": "a" * 64,
        "kind": "alert",
        "environment": config[0],
        "topic": config[1],
    }
    return delivery, session, valid, sent, browser, args, root


def test_registration_scope_and_revocation(setup):
    d, session, valid, sent, browser, args, root = setup
    with pytest.raises(ValueError):
        d.command(args, "", "")
    with pytest.raises(ValueError):
        d.command(args, browser, "extension")
    with pytest.raises(ValueError):
        d.command({**args, "scope": "wrong"}, browser, "")
    with pytest.raises(ValueError):
        d.command({**args, "environment": "production"}, browser, "")
    assert d.command(args, browser, "")["registered"]
    if root is not None:
        assert (root / "tokens.json").stat().st_mode & 0o077 == 0
        assert browser not in (root / "tokens.json").read_text()
    assert browser not in json.dumps(d._load())
    d.command({**args, "token": "b" * 64}, browser, "")
    session.asks["approval"] = SimpleNamespace(
        chat="test", done=threading.Event()
    )
    d.deliver({"type": "ask", "chat": "test"})
    assert sent[0][1] == "b" * 64
    assert sent[0][2] == "alert"
    assert sent[0][3]["chat"] == "test"
    assert sent[0][3]["scope"] == args["scope"]
    assert sent[0][3]["aps"]["alert"]["body"] == "Waiting for your review"
    valid.clear()
    d.deliver({"type": "ask", "chat": "test"})
    assert len(sent) == 1


def test_live_updates_only_exact_chat_and_terminal_state(setup):
    d, session, valid, sent, browser, args, root = setup
    assert d.command(
        {**args, "kind": "liveactivity", "chat": "test"}, browser, ""
    )["registered"]
    session.chats["test"].incognito = True
    d.deliver({"type": "ask", "chat": "test"})
    assert not sent
    session.chats["test"].incognito = False
    session.chats["test"].shared = True
    d.deliver({"type": "ask", "chat": "test"})
    assert not sent
    session.chats["test"].shared = False
    session.asks["approval"] = SimpleNamespace(
        chat="test", done=threading.Event()
    )
    d.deliver({"type": "ask", "chat": "test"})
    assert sent[-1][3]["aps"]["content-state"]["needsYou"] is True
    session.asks.clear()
    session.chats["test"].busy = False
    d.deliver({"type": "apns-finished", "chat": "test", "ok": True})
    assert sent[-1][3]["aps"]["event"] == "end"
    assert sent[-1][3]["aps"]["content-state"]["doing"] == "Finished"
    assert d._load() == {}


def test_no_config_and_off(setup, monkeypatch):
    d, _, _, _, browser, args, root = setup
    d.command(args, browser, "")
    monkeypatch.setattr(
        apns, "_config", lambda: (_ for _ in ()).throw(ValueError())
    )
    assert not d.command(args, browser, "")["registered"]
    assert not d.command({"arg": "off"}, browser, "")["registered"]
    assert d._load() == {}


def test_real_signature_and_fake_http2_client(monkeypatch):
    import httpx

    requests = []

    class Client:
        def __init__(self, **kwargs):
            assert (
                kwargs["http2"]
                and not kwargs["http1"]
                and not kwargs["trust_env"]
            )

        def post(self, url, **kwargs):
            requests.append((url, kwargs))
            return SimpleNamespace(status_code=200, json=lambda: {})

    monkeypatch.setattr(httpx, "Client", Client)
    key = ec.generate_private_key(ec.SECP256R1())
    cfg = ("sandbox", "com.test.flash", "A123456789", "B123456789", key)
    t = apns.Transport()
    t.send(cfg, "a" * 64, "liveactivity", {"aps": {"event": "end"}}, "a")
    t.send(cfg, "b" * 64, "alert", {"aps": {"alert": "Flash"}}, "b")
    url, request = requests[0]
    headers = request["headers"]
    assert url.startswith("https://api.sandbox.push.apple.com/3/device/")
    assert headers["apns-topic"] == "com.test.flash.push-type.liveactivity"
    assert headers["apns-push-type"] == "liveactivity"
    assert requests[1][1]["headers"]["apns-topic"] == "com.test.flash"
    assert (
        requests[1][1]["headers"]["authorization"] == headers["authorization"]
    )
    head, body, sig = headers["authorization"].split()[1].split(".")
    raw = base64.urlsafe_b64decode(sig + "==")
    signature = utils.encode_dss_signature(
        int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big")
    )
    key.public_key().verify(
        signature, f"{head}.{body}".encode(), ec.ECDSA(hashes.SHA256())
    )


def test_private_key_permissions(tmp_path):
    path = tmp_path / "config"
    path.write_text("secret")
    path.chmod(0o644)
    with pytest.raises(ValueError):
        apns._read(path)
    path.chmod(0o600)
    if not apns._supported():
        with pytest.raises(ValueError, match="private files"):
            apns._read(path)
        return
    assert apns._read(path) == b"secret"
    symlink = tmp_path / "link"
    symlink.symlink_to(path)
    with pytest.raises(ValueError):
        apns._read(symlink)


def test_authenticated_command_over_http(tmp_path, monkeypatch):
    import http.client

    from flash import web

    monkeypatch.setattr(apns.paths, "FLASH_DIR", tmp_path)
    monkeypatch.setattr(
        apns,
        "_config",
        lambda: ("sandbox", "com.test.flash", None, None, None),
    )
    session = web.Session(watch=False)
    server = web.Server(0, session=session)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    browser = session.access.sign_in(
        "127.0.0.1", "FlashDevice/1.0 iOS", product="iOS", app=True
    )
    scope = hashlib.sha256(("device\0" + browser).encode()).hexdigest()
    payload = {
        "name": "phone-push",
        "arg": "register",
        "kind": "alert",
        "token": "a" * 64,
        "server": "device",
        "scope": scope,
        "environment": "sandbox",
        "topic": "com.test.flash",
    }

    def call(headers):
        conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=5)
        conn.request(
            "POST",
            "/api/command",
            json.dumps(payload),
            {"Content-Type": "application/json", **headers},
        )
        r = conn.getresponse()
        content = json.loads(r.read())
        conn.close()
        return r.status, content

    try:
        assert call({})[0] == 403
        assert call({"X-Flash-Token": server.token})[0] != 200
        status, body = call(
            {"X-Flash-Device": browser, "User-Agent": "FlashDevice/1.0 iOS"}
        )
        assert status == 200
        assert body["configured"] is apns._supported()
        assert body["registered"] is apns._supported()
        if not apns._supported():
            assert not (tmp_path / "apns" / "tokens.json").exists()
        device = session.access.about(browser)
        session.access.sign_out(device["id"])
        assert (
            call(
                {
                    "X-Flash-Device": browser,
                    "User-Agent": "FlashDevice/1.0 iOS",
                }
            )[0]
            == 403
        )
    finally:
        server.shutdown()
        server.server_close()


def test_unsupported_platform_never_reads_or_writes_tokens(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(apns.paths, "FLASH_DIR", tmp_path)
    monkeypatch.setattr(apns.os, "name", "nt")
    assert not apns._supported()
    browser = "authenticated-device"
    fingerprint = hashlib.sha256(browser.encode()).hexdigest()
    valid = {fingerprint: {"agent": "FlashDevice/1.0 iOS", "product": "iOS"}}
    access = SimpleNamespace(apns_device=lambda k: valid.get(k, {}))
    delivery = apns.Delivery(SimpleNamespace(access=access))
    with pytest.raises(ValueError, match="paired iPhone"):
        delivery.command({"arg": "register"}, "", "")
    assert delivery.command({"arg": "status"}, browser, "") == {
        "configured": False}
    for action in ("register", "off", "remove"):
        assert delivery.command({"arg": action}, browser, "") == {
            "configured": False, "registered": False}
    assert not apns.configured()
    with pytest.raises(ValueError, match="private files"):
        delivery._save()
    delivery.enqueue({"type": "ask", "chat": "ignored"})
    assert delivery.worker is None
    assert not (tmp_path / "apns").exists()
