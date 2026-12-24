"""Optional, speech-only client for another Flash computer."""

import base64
import hashlib
import json
import logging
import os
import ssl
import threading
import time
from contextlib import nullcontext
from urllib.parse import urlsplit

import httpx

from . import vault

MAX_PCM = 120 * 16_000 * 2
MAX_TEXT = 2_000
MAX_REPLY = 16 * 1024 * 1024
HEAR_PATH = "/v1/speech/hear"
SAY_PATH = "/v1/speech/say"
CHECK_PATH = "/v1/speech/check"
PRIVATE_OWNER = "flash-remote-speech"
CODE_PREFIX = "flash-speech:"
FALLBACK_KEY = "fallbacks"
MAX_FALLBACKS = 4
RETRY_AFTER = 20
_health_lock = threading.Lock()
_retry_at: dict[tuple[str, str], float] = {}


# Reuse HTTPS connections for sentence-by-sentence speech.
_client = httpx.Client(
    follow_redirects=False, trust_env=False,
    timeout=httpx.Timeout(30, connect=4),
    limits=httpx.Limits(max_connections=8, max_keepalive_connections=4),
)


def enabled(kind: str) -> bool:
    return os.environ.get(f"FLASH_REMOTE_{kind.upper()}", "").lower() in {
        "1", "true", "yes",
    }


def validate(url: str, key: str) -> tuple[str, str]:
    url, key = url.strip().rstrip("/"), key.strip()
    found = urlsplit(url)
    found.port  # Validate an explicit port before making a request.
    if (found.scheme != "https" or not found.hostname
            or found.username is not None or found.password is not None
            or found.path or found.query or found.fragment
            or any(c.isspace() for c in url)):
        raise ValueError("Set FLASH_REMOTE_SPEECH_URL to an HTTPS origin.")
    if len(key) < 32 or not key.isascii() or not key.isprintable():
        raise ValueError("Set FLASH_REMOTE_SPEECH_KEY to the worker's key.")
    return url, key


def _settings() -> tuple[str, str]:
    url = os.environ.get("FLASH_REMOTE_SPEECH_URL", "")
    key = (os.environ.get("FLASH_REMOTE_SPEECH_KEY")
           or vault.kept(PRIVATE_OWNER, "client") or "")
    return validate(url, key)


def encode_code(url: str, key: str, cert: str = "") -> str:
    try:
        url, key = validate(url, key)
    except ValueError:
        raise ValueError("Enter a private HTTPS address for this Flash."
                         ) from None
    data = {"url": url, "key": key}
    if cert:
        _tls_context(cert)
        data["cert"] = cert
    payload = json.dumps(data).encode()
    return CODE_PREFIX + base64.urlsafe_b64encode(payload).decode()


def decode_code(code: str) -> tuple[str, str]:
    url, key, _ = decode_connection(code)
    return url, key


def decode_connection(code: str) -> tuple[str, str, str]:
    code = code.strip()
    if len(code) > 8192 or not code.startswith(CODE_PREFIX):
        raise ValueError("Paste the connection code from the other Flash.")
    try:
        value = json.loads(base64.b64decode(
            code[len(CODE_PREFIX):], altchars=b"-_", validate=True))
        if set(value) not in ({"url", "key"}, {"url", "key", "cert"}):
            raise ValueError
        url, key = validate(value["url"], value["key"])
        cert = value.get("cert", "")
        if not isinstance(cert, str):
            raise ValueError
        if cert:
            _tls_context(cert)
        return url, key, cert
    except (ValueError, TypeError, AttributeError, KeyError):
        raise ValueError("That speech connection code is invalid.") from None


def check(url: str, key: str, cert: str = "") -> dict:
    """Test only readiness, never sending recordings or reply text."""
    result = _post(CHECK_PATH, {}, settings=validate(url, key), cert=cert)
    if (result.get("speech") != 1
            or type(result.get("stt")) is not bool
            or type(result.get("tts")) is not bool):
        raise ValueError("That address is not a Flash speech worker.")
    return {"stt": result["stt"], "tts": result["tts"]}


def configure(code: str, stt: bool, tts: bool, *, test: bool = False) -> dict:
    """Check the selected directions before saving. Callers ask for trust."""
    from . import ai

    if code:
        url, key, cert = decode_connection(code)
    else:
        url, key = _settings()
        cert = ("" if os.environ.get("FLASH_REMOTE_SPEECH_KEY")
                else vault.kept(PRIVATE_OWNER, "client-cert") or "")
    if not (stt or tts):
        raise ValueError("Choose listening, speaking, or both.")
    ready = check(url, key, cert)
    if (stt and not ready["stt"]) or (tts and not ready["tts"]):
        raise ValueError("The other Flash needs to finish setting up "
                         "the selected speech models.")
    if not test:
        vault.keep(PRIVATE_OWNER, "client", key)
        if cert:
            vault.keep(PRIVATE_OWNER, "client-cert", cert)
        else:
            vault.unkeep(PRIVATE_OWNER, "client-cert")
        if os.environ.get("FLASH_REMOTE_SPEECH_KEY"):
            ai.unset_config_var("FLASH_REMOTE_SPEECH_KEY")
        ai.set_config_var("FLASH_REMOTE_SPEECH_URL", url)
        ai.set_config_var("FLASH_REMOTE_STT", "1" if stt else "0")
        ai.set_config_var("FLASH_REMOTE_TTS", "1" if tts else "0")
        with _health_lock:
            _retry_at.clear()
    return {"ok": True, **ready}


def _primary() -> tuple[str, str, str]:
    url, key = _settings()
    cert = ("" if os.environ.get("FLASH_REMOTE_SPEECH_KEY")
            else vault.kept(PRIVATE_OWNER, "client-cert") or "")
    return url, key, cert


def _fallbacks() -> list[dict]:
    raw = vault.kept(PRIVATE_OWNER, FALLBACK_KEY)
    if raw is None:
        # No remote fallback is ever added without explicit trust.
        return [{"url": "local", "stt": True, "tts": True}]
    try:
        items = json.loads(raw)
        if not isinstance(items, list) or len(items) > MAX_FALLBACKS:
            raise ValueError
        for item in items:
            if (not isinstance(item, dict)
                    or type(item.get("stt")) is not bool
                    or type(item.get("tts")) is not bool
                    or not isinstance(item.get("url"), str)):
                raise ValueError
            if item["url"] != "local":
                validate(item["url"], item.get("key", ""))
                if not isinstance(item.get("cert", ""), str):
                    raise ValueError
    except (ValueError, TypeError, AttributeError):
        raise ValueError("Saved speech fallbacks are invalid. Reconnect "
                         "speech in Settings.") from None
    return items


def fallbacks() -> list[dict]:
    """Public settings: never return connection codes, keys or certificates."""
    return [{k: item[k] for k in ("url", "stt", "tts")}
            for item in _fallbacks()]


def _save_fallbacks(items: list[dict]) -> None:
    vault.keep(PRIVATE_OWNER, FALLBACK_KEY, json.dumps(items))
    with _health_lock:
        _retry_at.clear()


def change_fallbacks(action: str, *, code="", stt=True, tts=True,
                     index=None, direction=None) -> None:
    """Only callers with owner/admin authorization may change this list."""
    items = _fallbacks()
    if action in ("add-fallback", "add-local"):
        if not (stt or tts):
            raise ValueError("Choose listening, speaking, or both.")
        if action == "add-local":
            url, key, cert = "local", "", ""
        else:
            url, key, cert = decode_connection(code)
            if url == os.environ.get("FLASH_REMOTE_SPEECH_URL", ""):
                raise ValueError("That is already your primary speech server.")
            ready = check(url, key, cert)
            if (stt and not ready["stt"]) or (tts and not ready["tts"]):
                raise ValueError(
                    "The fallback needs its selected speech models."
                )
        item = {"url": url, "key": key, "cert": cert,
                "stt": stt, "tts": tts}
        existing = next((i for i, entry in enumerate(items)
                         if entry["url"] == url), None)
        if existing is not None:
            items[existing] = item
        else:
            if len(items) >= MAX_FALLBACKS:
                raise ValueError("Up to four fallback choices are supported.")
            # New servers precede local by default. Any order can be chosen.
            at = next((i for i, entry in enumerate(items)
                       if entry["url"] == "local"), len(items))
            items.insert(at, item)
    elif action in ("remove-fallback", "move-fallback"):
        if type(index) is not int or not 0 <= index < len(items):
            raise ValueError("Choose a saved fallback.")
        if action == "remove-fallback":
            items.pop(index)
        else:
            if (type(direction) is not int or direction not in (-1, 1)
                    or not 0 <= index + direction < len(items)):
                raise ValueError("Choose a valid position.")
            items[index], items[index + direction] = (
                items[index + direction], items[index])
    else:
        raise ValueError("Unknown fallback action.")
    _save_fallbacks(items)


def with_fallback(kind: str, value, local):
    """Try the primary then authorized fallbacks in order, on failure only.

    Empty transcription is successful silence, not a failed server.
    Cool down each failed route separately for listening and speaking.
    The next request retries the preferred route after its cooldown.
    """
    empty = "" if kind == "stt" else b""

    def local_result():
        try:
            return local(value)
        except Exception as exc:  # noqa: BLE001 -- speech engine failure
            logging.getLogger(__name__).warning(
                "Local speech %s failed: %s", kind, type(exc).__name__)
            label = "listening" if kind == "stt" else "speaking"
            return empty, (f"The local {label} engine failed. Choose another "
                           "model in Settings > Voice models.")

    if not enabled(kind):
        return local_result()
    if kind == "stt" and (not value or len(value) > MAX_PCM or len(value) % 2):
        return (
            empty,
            "Remote speech needs a valid recording up to 120 seconds.",
        )
    if kind == "tts":
        if not value.strip():
            return empty, ""
        if len(value) > MAX_TEXT:
            return (
                empty,
                "Remote speech accepts up to 2,000 characters at a time.",
            )
    errors = []
    routes = []
    try:
        routes.append(_primary())
    except ValueError as exc:
        errors.append(str(exc))
    primary_url = routes[0][0] if routes else ""
    try:
        items = _fallbacks()
    except ValueError as exc:
        errors.append(str(exc))
        items = []
    for item in items:
        if item[kind] and item["url"] != primary_url:
            routes.append(
                (item["url"], item.get("key", ""), item.get("cert", ""))
            )
    for url, key, cert in routes:
        if url == "local":
            result, why = local_result()
            if not why:
                return result, ""
            errors.append("Local: " + why)
            continue
        identity = hashlib.sha256(
            json.dumps([url, key, cert]).encode()
        ).hexdigest()
        route = (kind, identity)
        now = time.monotonic()
        with _health_lock:
            cooling = _retry_at.get(route, 0) > now
            # Expired routes need not accumulate in this process.
            for expired in [
                k for k, until in _retry_at.items() if until <= now
            ]:
                _retry_at.pop(expired, None)
        if cooling:
            errors.append(url + ": temporarily unavailable")
            continue
        operation = transcribe if kind == "stt" else synthesize
        try:
            result, why = operation(value, settings=(url, key), cert=cert)
        except Exception as exc:  # noqa: BLE001 -- try the next trusted route
            logging.getLogger(__name__).warning(
                "Remote speech %s failed: %s", kind, type(exc).__name__)
            result, why = empty, "The remote speech request failed."
        if not why:
            return result, ""
        errors.append(url + ": " + why)
        with _health_lock:
            _retry_at[route] = time.monotonic() + RETRY_AFTER
    return empty, "Speech unavailable. " + "; ".join(errors)


def disconnect() -> None:
    from . import ai

    ai.set_config_var("FLASH_REMOTE_STT", "0")
    ai.set_config_var("FLASH_REMOTE_TTS", "0")
    ai.unset_config_var("FLASH_REMOTE_SPEECH_URL")
    ai.unset_config_var("FLASH_REMOTE_SPEECH_KEY")
    vault.unkeep(PRIVATE_OWNER, "client")
    vault.unkeep(PRIVATE_OWNER, "client-cert")
    vault.unkeep(PRIVATE_OWNER, FALLBACK_KEY)
    with _health_lock:
        _retry_at.clear()


def _tls_context(cert: str) -> ssl.SSLContext:
    if not isinstance(cert, str) or len(cert) > 5000:
        raise ValueError("Invalid speech certificate.")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    try:
        context.load_verify_locations(cadata=cert)
    except (ssl.SSLError, ValueError):
        raise ValueError("Invalid speech certificate.") from None
    return context


def _post(path: str, data: dict, *, settings=None, cert=None) -> dict:
    url, key = settings or _settings()
    if cert is None:
        cert = ("" if os.environ.get("FLASH_REMOTE_SPEECH_KEY") else
                vault.kept(PRIVATE_OWNER, "client-cert") or "")
    # A directly paired server uses the certificate carried in its code.
    # Never disable TLS validation or trust it for other services.
    timeout = (httpx.Timeout(5, connect=2) if path == CHECK_PATH
               else httpx.Timeout(30, connect=4))
    connection = (httpx.Client(verify=_tls_context(cert), trust_env=False,
                               follow_redirects=False, timeout=timeout)
                  if cert else nullcontext(_client))
    try:
        with connection as client, client.stream(
            "POST", url + path, json=data, timeout=timeout,
            headers={"Authorization": f"Bearer {key}"},
        ) as response:
            if response.status_code in (401, 403):
                raise ValueError("Remote speech denied the key.")
            if response.status_code == 429:
                raise ValueError("Remote speech is busy. Try again shortly.")
            if response.status_code == 503:
                raise ValueError("The remote speech engine is not ready.")
            if response.status_code != 200:
                raise ValueError("Unexpected response from remote speech.")
            out = bytearray()
            for piece in response.iter_bytes():
                out.extend(piece)
                if len(out) > MAX_REPLY:
                    raise ValueError("The remote speech reply was too large.")
    except httpx.ReadTimeout:
        raise ValueError("The remote speech worker timed out while "
                         "processing speech.") from None
    except httpx.HTTPError:
        raise ValueError("Could not reach the remote speech worker.") from None
    try:
        result = json.loads(out)
    except (UnicodeError, ValueError):
        result = None
    if not isinstance(result, dict):
        raise ValueError("The remote speech worker returned invalid data.")
    return result


def transcribe(pcm: bytes, *, settings=None, cert=None) -> tuple[str, str]:
    if not pcm or len(pcm) > MAX_PCM or len(pcm) % 2:
        return "", "Remote speech needs a valid recording up to 120 seconds."
    try:
        result = _post(HEAR_PATH, {
            "audio": base64.b64encode(pcm).decode("ascii"),
        }, settings=settings, cert=cert)
        text = result.get("text")
        if not isinstance(text, str):
            raise ValueError("The remote worker did not return a transcript.")
        return text, ""
    except ValueError as exc:
        return "", str(exc)


def synthesize(text: str, *, settings=None, cert=None) -> tuple[bytes, str]:
    if not text.strip():
        return b"", ""
    if len(text) > MAX_TEXT:
        return b"", "Remote speech accepts up to 2,000 characters at a time."
    try:
        result = _post(SAY_PATH, {"text": text}, settings=settings, cert=cert)
        try:
            wav = base64.b64decode(result.get("audio"), validate=True)
        except (TypeError, ValueError):
            wav = b""
        if wav[:4] != b"RIFF" or wav[8:12] != b"WAVE":
            raise ValueError("The remote worker did not return WAV audio.")
        return wav, ""
    except ValueError as exc:
        return b"", str(exc)
