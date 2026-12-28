"""Run a Flash speech-only worker behind an HTTPS reverse proxy."""

import argparse
import base64
import hmac
import json
import logging
import os
import secrets
import threading
from http.server import BaseHTTPRequestHandler

from . import remote_speech as protocol
from . import vault, voice
from .quickbind import QuickServer

_MAX_AUDIO_BODY = 4 * ((protocol.MAX_PCM + 2) // 3) + 512
_MAX_TEXT_BODY = 24_512


PATHS = {protocol.HEAR_PATH, protocol.SAY_PATH, protocol.CHECK_PATH}
_slots = threading.BoundedSemaphore(2)
_share_lock = threading.RLock()


def share_key() -> str:
    return vault.kept(protocol.PRIVATE_OWNER, "server") or ""


def web_key() -> str:
    # Direct sharing does not also mount speech on the chat host.
    return share_key() if vault.kept(protocol.PRIVATE_OWNER, "web") else ""


def share(on: bool, *, rotate: bool = False, web: bool = False) -> None:
    with _share_lock:
        if not on:
            vault.unkeep(protocol.PRIVATE_OWNER, "server")
            vault.unkeep(protocol.PRIVATE_OWNER, "web")
        else:
            if rotate or not share_key():
                vault.keep(protocol.PRIVATE_OWNER, "server",
                           secrets.token_urlsafe(32))
            if web:
                vault.keep(protocol.PRIVATE_OWNER, "web", "1")


def readiness() -> dict:
    return {"speech": 1,
            "stt": (not voice.web_missing(remote_tts=True)
                    and voice.listening_installed(voice.vosk_model())),
            "tts": (not voice.web_missing(remote_stt=True)
                    and voice.voice_installed(voice.piper_voice()))}


def authorized(key: str, given: str) -> bool:
    return bool(key) and hmac.compare_digest(
        given.encode("utf-8"), f"Bearer {key}".encode())


def body_limit(path: str) -> int:
    return _MAX_AUDIO_BODY if path == protocol.HEAR_PATH else _MAX_TEXT_BODY


def process(path: str, data: dict) -> tuple[int, dict]:
    """The entire speech-only surface, shared by both hosts."""
    try:
        if not isinstance(data, dict):
            raise ValueError
        if path == protocol.CHECK_PATH:
            if data:
                raise ValueError
            try:
                return 200, readiness()
            except Exception as exc:  # noqa: BLE001 -- engine unavailable
                logging.getLogger(__name__).warning(
                    "Speech worker readiness failed: %s", type(exc).__name__)
                return 503, {"error": "speech engine failed"}
        if path == protocol.HEAR_PATH:
            if set(data) != {"audio"}:
                raise ValueError
            pcm = base64.b64decode(data["audio"], validate=True)
            if not pcm or len(pcm) > protocol.MAX_PCM or len(pcm) % 2:
                raise ValueError
        elif path == protocol.SAY_PATH:
            if set(data) != {"text"}:
                raise ValueError
            said = data["text"]
            if (not isinstance(said, str) or not said.strip()
                    or len(said) > protocol.MAX_TEXT):
                raise ValueError
        else:
            return 404, {"error": "not found"}
    except (TypeError, ValueError):
        return 400, {"error": "invalid speech input"}
    if not _slots.acquire(blocking=False):
        return 429, {"error": "speech worker busy"}
    try:
        if path == protocol.HEAR_PATH:
            text, why = voice.transcribe(pcm)
            response = {"text": text}
        else:
            wav, why = voice.synthesize(said)
            response = {"audio": base64.b64encode(wav).decode("ascii")}
        if why:
            return 503, {"error": "speech engine not ready"}
        return 200, response
    except Exception as exc:  # noqa: BLE001 -- failed engine, not a lost link
        logging.getLogger(__name__).warning(
            "Speech worker %s failed: %s", path, type(exc).__name__)
        return 503, {"error": "speech engine failed"}
    finally:
        _slots.release()


class Worker(QuickServer):
    def __init__(self, port: int, key: str, *, bind="127.0.0.1",
                 tls=None, live_key=None):
        if len(key) < 32 or not key.isascii() or not key.isprintable():
            raise ValueError("Set FLASH_SPEECH_WORKER_KEY to a strong key "
                             "of at least 32 ASCII characters.")
        if bind != "127.0.0.1" and tls is None:
            raise ValueError("Network speech sharing requires TLS.")
        self.key = key
        self.live_key = live_key
        self.tls = tls
        super().__init__((bind, port), SpeechHandler)

    def current_key(self):
        return self.live_key() if self.live_key is not None else self.key

    def get_request(self):
        sock, address = super().get_request()
        sock.settimeout(8)
        if self.tls is not None:
            # Let the request thread do the TLS handshake, not the accept loop.
            sock = self.tls.wrap_socket(
                sock, server_side=True, do_handshake_on_connect=False)
        return sock, address


class SpeechHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        # Do not keep transcripts, audio, addresses, or request logs.
        pass

    def _reply(self, code: int, result: dict):
        data = json.dumps(result).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        if code >= 400:
            self.close_connection = True
            self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        if self.path not in PATHS:
            self._reply(404, {"error": "not found"})
            return
        if (self.headers.get("Origin") is not None or
                not authorized(self.server.current_key(),
                               self.headers.get("Authorization", ""))):
            self._reply(401, {"error": "speech worker key required"})
            return
        if (self.headers.get_content_type() != "application/json"
                or self.headers.get("Transfer-Encoding")):
            self._reply(415, {"error": "expected a sized JSON request"})
            return
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            length = -1
        if not 0 < length <= body_limit(self.path):
            self._reply(413, {"error": "invalid request size"})
            return
        try:
            data = json.loads(self.rfile.read(length))
        except (TypeError, ValueError):
            self._reply(400, {"error": "invalid speech input"})
            return
        status, result = process(self.path, data)
        self._reply(status, result)


def main():
    from .paths import migrate_profile

    for conflict in migrate_profile():
        logging.warning("Older Flash data kept separately in %s.", conflict)

    from . import ai  # noqa: F401 - load Flash's local configuration

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=7434)
    parser.add_argument("--setup", action="store_true",
                        help="download this worker's Flash speech models")
    args = parser.parse_args()
    if args.setup:
        why = voice.ensure_models(
            lambda label, percent: print(f"{label}: {percent}%"),
        )
        if why:
            parser.exit(1, f"{why}\n")
        return
    try:
        key = os.environ.get("FLASH_SPEECH_WORKER_KEY", "").strip()
        worker = Worker(args.port, key)
    except (ValueError, OSError) as exc:
        parser.exit(1, f"{exc}\n")
    with worker:
        print(f"Speech worker listening on http://127.0.0.1:{args.port}")
        try:
            worker.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
