"""Ordered speech failover, separate directions, and trusted connection
storage."""
import base64
import json

import httpx
import pytest

from flash import remote_speech as speech
from flash import vault

KEY = "primary-test-key-" + "x" * 32
SECOND = "second-test-key-" + "y" * 32
PRIMARY = "https://primary.example"
BACKUP = "https://backup.example"
WAV = b"RIFF0000WAVE"


@pytest.fixture
def setup(monkeypatch):
    secrets = {}
    monkeypatch.setattr(vault, "kept", lambda owner, name: secrets.get(name))
    monkeypatch.setattr(
        vault, "keep", lambda owner, name, value: secrets.update({name: value})
    )
    monkeypatch.setattr(
        vault, "unkeep", lambda owner, name: secrets.pop(name, None)
    )
    monkeypatch.setenv("FLASH_REMOTE_SPEECH_URL", PRIMARY)
    monkeypatch.setenv("FLASH_REMOTE_SPEECH_KEY", KEY)
    monkeypatch.setenv("FLASH_REMOTE_STT", "1")
    monkeypatch.setenv("FLASH_REMOTE_TTS", "1")
    monkeypatch.setattr(speech, "_retry_at", {})
    return secrets


def test_order_direction_cooldown_and_recovery(setup, monkeypatch):
    seen = []
    available = False
    now = [100]
    monkeypatch.setattr(
        speech, "time", type("Clock", (), {"monotonic": lambda: now[0]})
    )

    def response(req):
        seen.append((req.url.host, req.url.path, json.loads(req.content),
                     req.headers["Authorization"]))
        if req.url.path == speech.CHECK_PATH:
            return httpx.Response(
                200, json={"speech": 1, "stt": True, "tts": True}
            )
        if req.url.host == "primary.example" and not available:
            raise httpx.ConnectTimeout("offline", request=req)
        if req.url.path == speech.HEAR_PATH:
            return httpx.Response(
                200, json={"text": "" if available else "backup"}
            )
        return httpx.Response(
            200, json={"audio": base64.b64encode(WAV).decode()}
        )

    with httpx.Client(transport=httpx.MockTransport(response)) as client:
        monkeypatch.setattr(speech, "_client", client)
        speech.change_fallbacks(
            "add-fallback",
            code=speech.encode_code(BACKUP, SECOND),
            stt=True,
            tts=False,
        )
        assert speech.fallbacks() == [
            {"url": BACKUP, "stt": True, "tts": False},
            {"url": "local", "stt": True, "tts": True},
        ]
        assert SECOND not in json.dumps(speech.fallbacks())
        assert seen[-1][2] == {}  # pairing check sends no user data
        seen.clear()
        assert speech.with_fallback(
            "stt", b"\0\0", lambda _: ("local", "")
        ) == ("backup", "")
        assert [r[0] for r in seen] == ["primary.example", "backup.example"]
        assert [r[3] for r in seen] == ["Bearer " + KEY, "Bearer " + SECOND]
        assert all(r[2] == {"audio": "AAA="} for r in seen)
        seen.clear()
        assert speech.with_fallback(
            "stt", b"\0\0", lambda _: ("local", "")
        ) == ("backup", "")
        assert [r[0] for r in seen] == ["backup.example"]
        seen.clear()
        # Listening's cooldown doesn't prevent trying the primary for speech.
        assert speech.with_fallback(
            "tts", "hello", lambda _: (b"local", "")
        ) == (b"local", "")
        assert [r[0] for r in seen] == ["primary.example"]
        # Primary is preferred again after the cooldown, including valid
        # silence.
        now[0] += speech.RETRY_AFTER + 1
        available = True
        seen.clear()
        assert speech.with_fallback(
            "stt", b"\0\0", lambda _: ("local", "")
        ) == ("", "")
        assert [r[0] for r in seen] == ["primary.example"]
        assert speech.with_fallback(
            "tts", "hello", lambda _: (b"local", "")
        ) == (WAV, "")


def test_reorder_local_and_total_failure(setup, monkeypatch):
    monkeypatch.setattr(speech, "check", lambda *a: {"stt": True, "tts": True})
    speech.change_fallbacks(
        "add-fallback", code=speech.encode_code(BACKUP, SECOND)
    )
    speech.change_fallbacks("move-fallback", index=1, direction=-1)
    seen = []

    def remote(value, *, settings, cert):
        seen.append(settings[0])
        return b"", "not ready"
    monkeypatch.setattr(speech, "synthesize", remote)
    assert speech.with_fallback("tts", "test", lambda _: (b"local", "")) == (
        b"local",
        "",
    )
    assert seen == [PRIMARY]
    assert speech.with_fallback(
        "tts", "test", lambda _: (b"", "not installed")
    )[1].startswith("Speech unavailable.")
    assert seen == [PRIMARY, BACKUP]
    speech.change_fallbacks("remove-fallback", index=0)
    speech.change_fallbacks("remove-fallback", index=0)
    assert speech.fallbacks() == []
    assert (
        speech.with_fallback("tts", "test", lambda _: (b"local", ""))[0] == b""
    )
    monkeypatch.setenv("FLASH_REMOTE_TTS", "0")
    assert speech.with_fallback("tts", "test", lambda _: (b"local", "")) == (
        b"local",
        "",
    )


def test_bad_backup_never_saved_and_disconnect_clears(setup, monkeypatch):
    monkeypatch.setattr(
        speech, "check", lambda *a: {"stt": False, "tts": True}
    )
    with pytest.raises(ValueError, match="selected speech models"):
        speech.change_fallbacks(
            "add-fallback", code=speech.encode_code(BACKUP, SECOND)
        )
    assert speech.FALLBACK_KEY not in setup
    speech.change_fallbacks(
        "add-fallback",
        code=speech.encode_code(BACKUP, SECOND),
        stt=False,
        tts=True,
    )
    assert SECOND in setup[speech.FALLBACK_KEY]
    from flash import ai
    monkeypatch.setattr(ai, "set_config_var", monkeypatch.setenv)
    monkeypatch.setattr(
        ai,
        "unset_config_var",
        lambda name: monkeypatch.delenv(name, raising=False),
    )
    speech.disconnect()
    assert speech.FALLBACK_KEY not in setup
    assert not speech.enabled("tts")


def test_invalid_fallbacks_do_not_break_primary(setup, monkeypatch):
    setup[speech.FALLBACK_KEY] = '{"stt":true}'
    monkeypatch.setattr(speech, "transcribe", lambda *a, **kw: ("primary", ""))
    assert speech.with_fallback("stt", b"\0\0", lambda _: ("", "")) == (
        "primary", "")
    monkeypatch.setattr(speech, "transcribe", lambda *a, **kw: ("", "offline"))
    text, why = speech.with_fallback("stt", b"\0\0", lambda _: ("local", ""))
    assert not text and "Saved speech fallbacks are invalid" in why


def test_unexpected_remote_failure_still_uses_authorized_fallback(
        setup, monkeypatch):
    monkeypatch.setattr(speech, "check", lambda *a: {"stt": True, "tts": True})
    speech.change_fallbacks("add-fallback",
                            code=speech.encode_code(BACKUP, SECOND))
    seen = []

    def hear(value, *, settings, cert):
        seen.append(settings[0])
        if settings[0] == PRIMARY:
            raise RuntimeError("private connection detail")
        return "backup", ""

    monkeypatch.setattr(speech, "transcribe", hear)
    assert speech.with_fallback("stt", b"\0\0", lambda _: ("local", "")) == (
        "backup", "")
    assert seen == [PRIMARY, BACKUP]
