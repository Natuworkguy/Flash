"""Onyx 3's native model server: chat, speech and typed decisions.

Only a server explicitly connected by the owner/admin receives requests.
The connection is private, and neither its key nor the actual request
content is returned by the settings API or put in errors.
"""

from __future__ import annotations

import base64
import binascii
import io
import json
import os
import re
import threading
import time
import wave
from urllib.parse import urlsplit

import httpx

from . import llamacpp, vault

NAME = "onyx3"
LABEL = "Onyx 3"
PREFIX = "@onyx3/"
LISTEN = PREFIX + "listen"
SPEAK = PREFIX + "speak"
DEFAULT_URL = "http://127.0.0.1:8090"
CHAT_TIMEOUT = 300
LIST_TIMEOUT = 5
MAX_PCM = 120 * 16000 * 2
MAX_REPLY = 16 * 1024 * 1024
MAX_TEXT = 2000
OWNER = "flash-onyx3"
# Keep native audio endpoints available to Onyx itself, but do not expose
# them as Flash microphone/speaker choices until explicitly reintroduced.
VOICE_ROLES_EXPOSED = False
CAPABILITIES = {"completion", "tools", "decision", "audio_input",
                "transcription", "speech", "image_understanding",
                "image_generation", "image_input"}
PICTURE_SETTING = "ONYX3_PICTURE_MODEL"
MAX_IMAGE_DIMENSION = 2048
_ID = re.compile(r"[a-z0-9][a-z0-9_.:-]{0,127}")
_lock = threading.Lock()
_catalog = None
_client = httpx.Client(
    trust_env=False, follow_redirects=False,
    timeout=httpx.Timeout(CHAT_TIMEOUT, connect=5),
    limits=httpx.Limits(max_connections=8, max_keepalive_connections=4),
)


class OnyxError(ValueError):
    """The configured model server could not do what was asked."""

    def __init__(self, message: str, status: int = 502):
        super().__init__(message)
        self.status = status


def clean_url(value: str) -> str:
    raw = str(value or "").strip().rstrip("/")
    if "://" not in raw:
        raw = "http://" + raw
    try:
        parts = urlsplit(raw)
        parts.port
    except ValueError:
        raise OnyxError("Enter Onyx 3's HTTP or HTTPS address.") from None
    if (parts.scheme not in ("http", "https") or not parts.hostname
            or parts.username is not None or parts.password is not None
            or parts.path not in ("", "/v1") or parts.query
            or parts.fragment or any(c.isspace() for c in raw)):
        raise OnyxError("Enter an HTTP or HTTPS server address, not a path.")
    return f"{parts.scheme}://{parts.netloc}"


def _connection() -> tuple[str, str]:
    saved = vault.kept(OWNER, "connection")
    try:
        if saved:
            value = json.loads(saved)
            return clean_url(value["url"]), value["key"]
    except (ValueError, TypeError, KeyError):
        return "", ""
    # Explicit CLI configuration is also supported.
    address = os.getenv("ONYX3_URL", "").strip()
    if address:
        try:
            return clean_url(address), os.getenv("ONYX3_API_KEY", "")
        except OnyxError:
            return "", ""
    return "", ""


def url() -> str:
    return _connection()[0]


def is_loopback() -> bool:
    """Whether this model's configured server is on this computer."""
    address = url()
    return bool(address and urlsplit(address).hostname in llamacpp.LOOPBACK)


def _validated(address: str, key: str) -> tuple[str, str]:
    address = clean_url(address)
    key = str(key or "").strip()
    if len(key) > 4096 or (key and not (key.isascii() and key.isprintable())):
        raise OnyxError("Enter the server's access key.")
    if urlsplit(address).hostname not in llamacpp.LOOPBACK and not key:
        raise OnyxError("A network Onyx 3 server needs its access key.")
    return address, key


def _route(address=None, key=None) -> tuple[str, str]:
    if address is None:
        address, key = _connection()
    if not address:
        raise OnyxError("Connect an Onyx 3 server in Settings first.")
    return _validated(address, key or "")


def _headers(key: str) -> dict:
    return {"Authorization": f"Bearer {key}"} if key else {}


def _read(response: httpx.Response) -> bytes:
    out = bytearray()
    for piece in response.iter_bytes():
        if len(out) + len(piece) > MAX_REPLY:
            raise OnyxError("Onyx 3's reply was too large.")
        out.extend(piece)
    if response.status_code != 200:
        # The native server gives its exact trained context on overflow.
        # Recognize only its fixed message: never echo arbitrary server
        # strings, which could include credentials or prompt data.
        try:
            message = json.loads(out).get("error", {}).get("message", "")
        except (ValueError, TypeError, AttributeError):
            message = ""
        if isinstance(message, str) and response.status_code == 400:
            limit = re.fullmatch(
                r"Prompt exceeds the model's (\d{1,8}) token context",
                message)
            if limit:
                raise OnyxError(
                    f"This Onyx 3 checkpoint has a {int(limit[1]):,}-token "
                    "context, too small for this Flash request. Use a "
                    "checkpoint with a longer trained context for full "
                    "Flash chats and tools.", 400)
            if message == "Audio and text do not fit in the model's context":
                raise OnyxError(
                    "Onyx 3's context is too small for this audio and "
                    "text. Use a shorter clip or a larger context.", 400)
        raise OnyxError(f"Onyx 3 returned HTTP {response.status_code}. "
                        "Check the server, its access key and checkpoints.",
                        response.status_code)
    return bytes(out)


def _request(path: str, *, address=None, key=None, timeout=CHAT_TIMEOUT,
             method="POST", **kwargs) -> bytes:
    address, key = _route(address, key)
    try:
        with _client.stream(method, address + path, headers=_headers(key),
                            timeout=httpx.Timeout(timeout, connect=5),
                            **kwargs) as response:
            return _read(response)
    except httpx.HTTPError:
        raise OnyxError("Could not reach the Onyx 3 server.") from None


def _object(data: bytes) -> dict:
    try:
        found = json.loads(data)
    except (ValueError, UnicodeError):
        found = None
    if not isinstance(found, dict) or found.get("error"):
        raise OnyxError("Onyx 3 did not return a valid JSON answer.")
    return found


def _list(address=None, key=None) -> list[dict]:
    found = _object(_request("/v1/models", method="GET", address=address,
                             key=key, timeout=LIST_TIMEOUT))
    entries = found.get("data")
    if not isinstance(entries, list):
        raise OnyxError("That address is not an Onyx 3 model server.")
    models = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        name = entry.get("id")
        capabilities = entry.get("capabilities")
        if not isinstance(name, str) or not _ID.fullmatch(name) or \
                not isinstance(capabilities, list):
            continue
        caps = [c for c in capabilities
                if isinstance(c, str) and c in CAPABILITIES]
        if not caps:
            continue
        # The native server calls attached-image chat "image_input".
        # Flash uses Ollama's "vision" capability for the same routing.
        # Image generation alone is not image-input support.
        if "completion" in caps and "image_input" in caps:
            caps.append("vision")
        model = {"name": name, "capabilities": caps}
        vision = entry.get("vision")
        if isinstance(vision, dict):
            resolution = vision.get("resolution")
            if (type(resolution) is int and
                    1 <= resolution <= MAX_IMAGE_DIMENSION):
                model["image_size"] = f"{resolution}x{resolution}"
        context = entry.get("context") or entry.get("context_length")
        if type(context) is int and context > 0:
            model["context"] = context
        models.append(model)
    if not models:
        raise OnyxError("No native Onyx 3 checkpoints are ready on that "
                        "server.")
    return models


def _remember(pair, models) -> None:
    global _catalog
    with _lock:
        _catalog = (pair, time.monotonic(), models)


def models(*, refresh=False) -> list[dict]:
    """Live capabilities, briefly cached for the voice and model pickers.

    Never reuse a previous server's capabilities after switching servers.
    Runtime failures stay failures instead of trying untrusted servers.
    """
    pair = _connection()
    if not pair[0]:
        return []
    with _lock:
        saved = _catalog
    if not refresh and saved and saved[0] == pair and \
            time.monotonic() - saved[1] < 20:
        return saved[2]
    try:
        found = _list(*pair)
    except OnyxError:
        found = []
    _remember(pair, found)
    return found


def names(capability: str) -> list[str]:
    return [PREFIX + item["name"] for item in models()
            if capability in item["capabilities"]]


def supports_voice(kind: str) -> bool:
    return VOICE_ROLES_EXPOSED and bool(
        names("transcription" if kind == "listening" else "speech"))


def status(*, refresh=False) -> dict:
    address, key = _connection()
    return {"url": address, "has_key": bool(key),
            "models": models(refresh=refresh),
            "voice_roles": VOICE_ROLES_EXPOSED,
            "picture_model": picture_model()}


def connect(address: str, key: str = "", *, trusted=False) -> dict:
    """Check the server without sending any chat, audio or reply text."""
    if not trusted:
        raise OnyxError("Only connect an Onyx 3 server you trust.")
    address = clean_url(address)
    old, old_key = _connection()
    # A blank password field may keep the existing key only on the same
    # server. Never carry a secret to a changed origin.
    pair = _validated(address, key or (old_key if address == old else ""))
    found = _list(*pair)
    vault.keep(OWNER, "connection",
               json.dumps({"url": pair[0], "key": pair[1]}))
    _remember(pair, found)
    return status()


def disconnect() -> None:
    from . import ai

    vault.unkeep(OWNER, "connection")
    if os.getenv("ONYX3_URL"):
        ai.set_config_var("ONYX3_URL", "")
    _remember(("", ""), [])


def lines(request: dict, timeout: float = CHAT_TIMEOUT):
    """Native model provider protocol; reuse Flash's OpenAI chat mapping."""
    try:
        if request.get("action") == "models":
            listed = models(refresh=True)
            if not listed:
                raise OnyxError("No Onyx 3 model is ready on the server.")
            yield {"models": [item for item in listed
                              if "completion" in item["capabilities"]]}
            return
        address, key = _route()
        body = llamacpp.body_for(request)
        # Preserve native audio parts instead of stringifying them.
        for source, made in zip(request.get("messages") or [],
                                body["messages"]):
            if (isinstance(source, dict) and source.get("role") == "user"
                    and isinstance(source.get("content"), list)):
                made["content"] = source["content"]
        has_image = any(
            part.get("type") == "image_url"
            for message in body["messages"]
            if isinstance(message.get("content"), list)
            for part in message["content"] if isinstance(part, dict))
        if has_image and not any(
                item["name"] == body["model"] and
                "image_input" in item["capabilities"]
                for item in _list(address, key)):
            raise OnyxError("This Onyx 3 chat checkpoint has no ready "
                            "image-input component.", 400)
        if body["stream"]:
            with _client.stream(
                "POST", address + "/v1/chat/completions", json=body,
                headers=_headers(key),
                timeout=httpx.Timeout(timeout, connect=5),
            ) as response:
                if response.status_code != 200:
                    _read(response)
                yield from llamacpp.pieces_from(response.iter_lines())
        else:
            found = _object(_request("/v1/chat/completions",
                                     address=address, key=key,
                                     timeout=timeout, json=body))
            if not found.get("choices"):
                raise OnyxError("Onyx 3 returned no chat choices.")
            yield llamacpp.answer_from(found)
    except OnyxError as exc:
        yield {"error": str(exc), "status": exc.status}
    except httpx.HTTPError:
        yield {"error": "Onyx 3 could not answer. Check your server, "
                        "access key and checkpoints.", "status": 502}


def picture_model() -> str:
    """The image role the user explicitly assigned to native Onyx."""
    name = os.getenv(PICTURE_SETTING, "").strip()
    return name if name.startswith(PREFIX) else ""


def choose_picture_model(name: str) -> None:
    """A separate, explicit role; choosing chat does not choose pictures."""
    from . import ai

    if not name:
        if picture_model():
            ai.set_config_var(PICTURE_SETTING, "")
        return
    if not any(PREFIX + m["name"] == name
               and "image_generation" in m["capabilities"]
               for m in models(refresh=True)):
        raise OnyxError("That Onyx 3 image checkpoint is not ready.")
    ai.set_config_var(PICTURE_SETTING, name)


def generate_picture(name: str, prompt: str, size: str = "square",
                     steps=None) -> bytes:
    """Generate one real native PNG; no other provider is ever tried."""
    if name != picture_model() or not name.startswith(PREFIX):
        raise OnyxError("Select Onyx 3 for pictures in Settings first.")
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 8000:
        raise OnyxError("Enter an image prompt up to 8,000 characters.")
    if steps is not None and (type(steps) is not int or not 1 <= steps <= 200):
        raise OnyxError("Enter image steps between 1 and 200.")
    pair = _route()
    item = next((m for m in _list(*pair)
                 if PREFIX + m["name"] == name
                 and "image_generation" in m["capabilities"]), None)
    if item is None:
        raise OnyxError("That Onyx 3 image checkpoint is not ready.")
    native = item.get("image_size")
    body = {"model": item["name"], "prompt": prompt.strip(),
            "n": 1, "response_format": "b64_json"}
    # The current native checkpoint trains at one resolution. Leave it
    # unspecified for a square image; never silently resize a result.
    size = str(size or "square").strip().lower()
    if size != "square":
        if not re.fullmatch(r"[1-9][0-9]{0,3}x[1-9][0-9]{0,3}", size):
            raise OnyxError("Onyx 3 generates at its native square size.")
        if native and size != native:
            raise OnyxError(f"Onyx 3 generates at {native}, not {size}.")
        body["size"] = size
    if steps is not None:
        body["steps"] = steps
    found = _object(_request("/v1/images/generations",
                             address=pair[0], key=pair[1], json=body))
    from PIL import Image

    try:
        entries = found["data"]
        if not isinstance(entries, list) or len(entries) != 1:
            raise ValueError("one image expected")
        raw = base64.b64decode(entries[0]["b64_json"], validate=True)
        if not raw.startswith(b"\x89PNG\r\n\x1a\n"):
            raise ValueError("not PNG")
        with Image.open(io.BytesIO(raw)) as image:
            width, height = image.size
            if (image.format != "PNG" or
                    not 1 <= width <= MAX_IMAGE_DIMENSION or
                    not 1 <= height <= MAX_IMAGE_DIMENSION or
                    (native and f"{width}x{height}" != native) or
                    (size != "square" and f"{width}x{height}" != size)):
                raise ValueError("unexpected dimensions or format")
            image.verify()
        # Loading detects damaged data that verify() alone may miss.
        with Image.open(io.BytesIO(raw)) as image:
            image.load()
    except (ValueError, KeyError, IndexError, TypeError, OSError,
            binascii.Error, Image.DecompressionBombError):
        raise OnyxError("Onyx 3 returned an invalid native PNG.") from None
    return raw


def system_one(name: str, state, questions: dict) -> dict:
    return _object(_request("/v1/systemone", timeout=60, json={
        "model": name.removeprefix(PREFIX), "state": state,
        "questions": questions,
    }))


def _voice_model(capability: str) -> str:
    if not VOICE_ROLES_EXPOSED:
        raise OnyxError("Onyx 3 is not a Flash speech model at present.")
    found = names(capability)
    if not found:
        raise OnyxError("The Onyx 3 server's selected speech checkpoint "
                        "is not ready.")
    return found[0].removeprefix(PREFIX)


def transcribe(pcm: bytes) -> str:
    if not pcm:
        return ""
    if len(pcm) > MAX_PCM or len(pcm) % 2:
        raise OnyxError("Onyx 3 needs valid audio up to 120 seconds.")
    model = _voice_model("transcription")
    out = io.BytesIO()
    with wave.open(out, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(16000)
        wav.writeframes(pcm)
    found = _object(_request("/v1/audio/transcriptions",
                             data={"model": model},
                             files={"file": ("voice.wav", out.getvalue(),
                                             "audio/wav")}))
    if not isinstance(found.get("text"), str):
        raise OnyxError("Onyx 3 returned no transcription.")
    return found["text"]


def speak_pcm(text: str) -> tuple[bytes, int]:
    text = text.strip()
    if not text:
        return b"", 22050
    if len(text) > MAX_TEXT:
        raise OnyxError("Onyx 3 accepts up to 2,000 characters at a time.")
    model = _voice_model("speech")
    data = _request("/v1/audio/speech", json={
        "model": model, "input": text, "voice": "default",
        "response_format": "wav",
    })
    try:
        with wave.open(io.BytesIO(data), "rb") as wav:
            rate = wav.getframerate()
            frames = wav.getnframes()
            if (wav.getnchannels() != 1 or wav.getsampwidth() != 2
                    or not 8000 <= rate <= 96000 or frames > MAX_REPLY // 2):
                raise wave.Error("Not mono PCM")
            pcm = wav.readframes(frames)
            if not pcm or len(pcm) != frames * 2:
                raise wave.Error("Incomplete WAV")
            return pcm, rate
    except (wave.Error, EOFError):
        raise OnyxError("Onyx 3 returned invalid WAV audio.") from None
