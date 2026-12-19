"""Optional, speech-only client for another Flash computer."""

import base64
import json
import os
from urllib.parse import urlsplit

import httpx

MAX_PCM = 120 * 16_000 * 2
MAX_TEXT = 2_000
MAX_REPLY = 16 * 1024 * 1024
HEAR_PATH = "/v1/speech/hear"
SAY_PATH = "/v1/speech/say"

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


def _settings() -> tuple[str, str]:
    url = os.environ.get("FLASH_REMOTE_SPEECH_URL", "").strip().rstrip("/")
    key = os.environ.get("FLASH_REMOTE_SPEECH_KEY", "").strip()
    found = urlsplit(url)
    found.port  # Validate an explicit port before making a request.
    if (found.scheme != "https" or not found.hostname
            or found.username is not None or found.password is not None
            or found.path
            or found.query or found.fragment):
        raise ValueError("Set FLASH_REMOTE_SPEECH_URL to an HTTPS origin.")
    if len(key) < 32 or not key.isascii() or not key.isprintable():
        raise ValueError("Set FLASH_REMOTE_SPEECH_KEY to the worker's key.")
    return url, key


def _post(path: str, data: dict) -> dict:
    url, key = _settings()
    try:
        with _client.stream(
            "POST", url + path, json=data,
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
    except httpx.HTTPError:
        raise ValueError("Could not reach the remote speech worker.") from None
    try:
        result = json.loads(out)
    except (UnicodeError, ValueError):
        result = None
    if not isinstance(result, dict):
        raise ValueError("The remote speech worker returned invalid data.")
    return result


def transcribe(pcm: bytes) -> tuple[str, str]:
    if not pcm or len(pcm) > MAX_PCM or len(pcm) % 2:
        return "", "Remote speech needs a valid recording up to 120 seconds."
    try:
        result = _post(HEAR_PATH, {
            "audio": base64.b64encode(pcm).decode("ascii"),
        })
        text = result.get("text")
        if not isinstance(text, str):
            raise ValueError("The remote worker did not return a transcript.")
        return text, ""
    except ValueError as exc:
        return "", str(exc)


def synthesize(text: str) -> tuple[bytes, str]:
    if not text.strip():
        return b"", ""
    if len(text) > MAX_TEXT:
        return b"", "Remote speech accepts up to 2,000 characters at a time."
    try:
        result = _post(SAY_PATH, {"text": text})
        try:
            wav = base64.b64decode(result.get("audio"), validate=True)
        except (TypeError, ValueError):
            wav = b""
        if wav[:4] != b"RIFF" or wav[8:12] != b"WAVE":
            raise ValueError("The remote worker did not return WAV audio.")
        return wav, ""
    except ValueError as exc:
        return b"", str(exc)
