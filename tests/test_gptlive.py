"""No external requests: test extension bridge and authorization."""

from types import SimpleNamespace

import pytest

from flash import gptlive, people


@pytest.fixture
def bridge(monkeypatch, tmp_path):
    (tmp_path / "live.py").write_text("")
    extension = SimpleNamespace(path=tmp_path)
    monkeypatch.setattr(gptlive.extensions, "find", lambda name: extension)
    monkeypatch.setattr(gptlive, "voice_guarded", lambda: False)
    monkeypatch.setattr(people, "current", lambda: people.OWNER)
    monkeypatch.setattr(people, "device", lambda: False)
    calls = []

    def fake(ext, run, label, timeout, request):
        calls.append(request)
        assert ext is extension and run == ["python", "./live.py"]
        return {
            "ok": True,
            "id": "live_test",
            "sdp": "v=0",
            "ready": True,
            "key": "never",
        }

    monkeypatch.setattr(gptlive.extensions, "_ask_program", fake)
    return calls


def test_explicit_session_local_owner_and_only_answer(bridge):
    assert gptlive.handle({"action": "status"}, local_browser=True)["ready"]
    with pytest.raises(ValueError, match="explicitly"):
        gptlive.handle({"action": "start", "sdp": "v=0"}, local_browser=True)
    assert gptlive.handle(
        {"action": "start", "sdp": "v=0", "consent": True, "key": "unused"},
        local_browser=True,
    ) == {"id": "live_test", "sdp": "v=0"}
    assert bridge == [
        {"action": "status"},
        {"action": "start", "sdp": "v=0", "consent": True},
    ]


def test_remote_and_voice_identity_guard_blocks(bridge, monkeypatch):
    assert not gptlive.handle({"action": "status"}, local_browser=False)[
        "ready"
    ]
    with pytest.raises(ValueError, match="local owner"):
        gptlive.handle(
            {"action": "start", "consent": True}, local_browser=False
        )
    monkeypatch.setattr(gptlive, "voice_guarded", lambda: True)
    with pytest.raises(ValueError, match="identity"):
        gptlive.handle(
            {"action": "start", "consent": True}, local_browser=True
        )
    assert not bridge


def test_real_http_requires_local_browser_cookie(bridge):
    import http.client
    import json
    import threading

    from flash import web

    srv = web.Server(0)
    th = threading.Thread(
        target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True
    )
    th.start()
    port = srv.server_address[1]

    def request(method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request(
            method,
            path,
            json.dumps(body) if body else None,
            headers=headers or {},
        )
        reply = conn.getresponse()
        data, cookie = reply.read(), reply.getheader("Set-Cookie")
        conn.close()
        return reply.status, data, cookie

    try:
        status, body, _ = request(
            "POST",
            "/api/voice/gpt-live",
            {"action": "status"},
            {"Content-Type": "application/json", "X-Flash-Token": srv.token},
        )
        assert status == 200 and not json.loads(body)["ready"]
        assert not bridge
        status, _, cookie = request("GET", f"/?token={srv.token}")
        assert status == 200 and cookie
        status, body, _ = request(
            "POST",
            "/api/voice/gpt-live",
            {"action": "status"},
            {
                "Content-Type": "application/json",
                "Cookie": cookie.split(";")[0],
            },
        )
        assert status == 200 and json.loads(body)["ready"]
        assert bridge == [{"action": "status"}]
    finally:
        srv.shutdown()
        srv.server_close()
