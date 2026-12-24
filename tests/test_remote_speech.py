"""The speech worker has no chat, and the client sends only one input."""

import base64
import threading

import httpx
import pytest

from flash import remote_speech, speechworker, voice

KEY = "a-test-only-speech-key-that-is-long-enough"
WAV = b"RIFF\x04\x00\x00\x00WAVE"


@pytest.fixture
def worker(monkeypatch):
    monkeypatch.setattr(voice, "transcribe",
                        lambda pcm: (f"Heard {len(pcm)} bytes", ""))
    monkeypatch.setattr(voice, "synthesize", lambda text: (WAV, ""))
    with speechworker.Worker(0, KEY) as server:
        task = threading.Thread(target=server.serve_forever, daemon=True,
                                kwargs={"poll_interval": 0.01})
        task.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            task.join()


def test_worker_is_loopback_only_and_has_no_chat_endpoints(worker):
    with httpx.Client(base_url=worker, trust_env=False) as client:
        assert client.post("/api/send", json={"text": "no"}).status_code == 404
        assert client.post(remote_speech.SAY_PATH,
                           json={"text": "test"}).status_code == 401
        client.headers["Authorization"] = f"Bearer {KEY}"
        extra = client.post(remote_speech.SAY_PATH,
                            json={"text": "test", "history": ["private"]})
        assert extra.status_code == 400
        bad = client.post(remote_speech.HEAR_PATH,
                          json={"audio": base64.b64encode(b"x").decode()})
        assert bad.status_code == 400
        ok = client.post(remote_speech.SAY_PATH, json={"text": "test"})
        assert ok.status_code == 200
        assert ok.headers["cache-control"] == "no-store"


def test_worker_engine_crash_returns_service_error(worker, monkeypatch):
    def crash(pcm):
        raise RuntimeError("private recording details")

    monkeypatch.setattr(voice, "transcribe", crash)
    with httpx.Client(base_url=worker, trust_env=False,
                      headers={"Authorization": f"Bearer {KEY}"}) as client:
        result = client.post(remote_speech.HEAR_PATH, json={"audio": "AAA="})
        assert result.status_code == 503
        assert result.json() == {"error": "speech engine failed"}
        monkeypatch.setattr(voice, "transcribe", lambda pcm: ("heard", ""))
        assert client.post(remote_speech.HEAR_PATH, json={
            "audio": "AAA="}).json() == {"text": "heard"}


def test_client_and_worker_exchange_only_the_clip_or_text(worker, monkeypatch):
    monkeypatch.setenv("FLASH_REMOTE_SPEECH_URL", "https://speech.example:8443")
    monkeypatch.setenv("FLASH_REMOTE_SPEECH_KEY", KEY)
    seen = []

    def to_worker(request):
        assert request.url.host == "speech.example"
        assert request.url.scheme == "https"
        seen.append(request.content)
        with httpx.Client(trust_env=False) as wire:
            return wire.post(worker + request.url.path,
                             content=request.content, headers=request.headers)

    with httpx.Client(transport=httpx.MockTransport(to_worker)) as client:
        monkeypatch.setattr(remote_speech, "_client", client)
        heard = remote_speech.transcribe(b"\x00\x00")
        assert heard == ("Heard 2 bytes", "")
        assert remote_speech.synthesize("hello") == (WAV, "")
    assert seen == [b'{"audio":"AAA="}', b'{"text":"hello"}']


@pytest.mark.parametrize("url", [
    "http://no-tls.example", "https://user@worker.example",
    "https://worker.example/another/path",
])
def test_bad_urls_are_not_contacted(url, monkeypatch):
    monkeypatch.setenv("FLASH_REMOTE_SPEECH_URL", url)
    monkeypatch.setenv("FLASH_REMOTE_SPEECH_KEY", KEY)
    assert remote_speech.synthesize("hello")[1].startswith("Set FLASH")


def test_worker_refuses_a_weak_key():
    with pytest.raises(ValueError, match="strong key"):
        speechworker.Worker(0, "short")


def test_stt_and_tts_can_be_selected_independently(monkeypatch):
    monkeypatch.setenv("FLASH_REMOTE_STT", "1")
    monkeypatch.delenv("FLASH_REMOTE_TTS", raising=False)
    assert remote_speech.enabled("stt")
    assert not remote_speech.enabled("tts")


def test_private_link_pairs_with_certificate_and_revokes(monkeypatch):
    from flash import speechdirect, vault

    secrets = {}
    monkeypatch.setattr(vault, "kept",
                        lambda owner, name: secrets.get((owner, name)))
    monkeypatch.setattr(vault, "keep",
                        lambda owner, name, value: secrets.update(
                            {(owner, name): value}))
    monkeypatch.setattr(vault, "unkeep",
                        lambda owner, name: secrets.pop((owner, name), None))
    monkeypatch.setattr(speechworker, "readiness",
                        lambda: {"speech": 1, "stt": True, "tts": True})
    monkeypatch.setattr(voice, "transcribe", lambda pcm: ("heard", ""))
    monkeypatch.setattr(voice, "synthesize", lambda text: (WAV, ""))
    speechworker.share(True)
    try:
        started = speechdirect.start("127.0.0.1")
        url = started["url"]
        key = speechworker.share_key()
        code = remote_speech.encode_code(url, key, started["cert"])
        paired = remote_speech.decode_connection(code)
        assert paired == (url, key, started["cert"])
        assert remote_speech.check(*paired) == {"stt": True, "tts": True}
        with pytest.raises(ValueError, match="Could not reach"):
            remote_speech.check(url, key)  # not publicly trusted
        wrong_cert, _ = speechdirect._certificate("127.0.0.1")
        with pytest.raises(ValueError, match="Could not reach"):
            remote_speech.check(url, key, wrong_cert)
        with httpx.Client(verify=remote_speech._tls_context(started["cert"]),
                          trust_env=False) as client:
            headers = {"Authorization": f"Bearer {key}"}
            assert client.post(url + "/api/command", headers=headers,
                               json={"name": "model"}).status_code == 404
            assert client.post(url + remote_speech.SAY_PATH, headers=headers,
                               json={"text": "hello"}).status_code == 200
        # Like a restart: saved key, port and cert remain.
        speechdirect._close()
        speechdirect.resume()
        assert speechdirect.status()["url"] == url
        assert remote_speech.check(*paired) == {"stt": True, "tts": True}
        speechworker.share(True, rotate=True)
        with pytest.raises(ValueError, match="denied the key"):
            remote_speech.check(*paired)
    finally:
        speechworker.share(False)
        speechdirect.stop()


@pytest.mark.parametrize("address", ["8.8.8.8", "0.0.0.0",  # nosec B104
                                     "224.0.0.1"])
def test_private_link_never_binds_public_or_wildcard_addresses(address):
    from flash import speechdirect
    assert not speechdirect.private_ip(address)
    with pytest.raises(ValueError, match="private"):
        speechdirect.start(address)
