"""Run a Flash speech-only worker behind an HTTPS reverse proxy."""

import argparse
import base64
import hmac
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import remote_speech as protocol
from . import voice

_MAX_AUDIO_BODY = 4 * ((protocol.MAX_PCM + 2) // 3) + 512
_MAX_TEXT_BODY = 24_512


class Worker(ThreadingHTTPServer):
    def __init__(self, port: int, key: str):
        if len(key) < 32 or not key.isascii() or not key.isprintable():
            raise ValueError("Set FLASH_SPEECH_WORKER_KEY to a strong key "
                             "of at least 32 ASCII characters.")
        self.key = f"Bearer {key}".encode("ascii")
        self.slots = threading.BoundedSemaphore(2)
        super().__init__(("127.0.0.1", port), SpeechHandler)

    def get_request(self):
        sock, address = super().get_request()
        sock.settimeout(8)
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
        hearing = self.path == protocol.HEAR_PATH
        if not hearing and self.path != protocol.SAY_PATH:
            self._reply(404, {"error": "not found"})
            return
        if not hmac.compare_digest(
            self.headers.get("Authorization", "").encode("utf-8"),
            self.server.key,
        ):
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
        if not 0 < length <= (_MAX_AUDIO_BODY if hearing else _MAX_TEXT_BODY):
            self._reply(413, {"error": "invalid request size"})
            return
        if not self.server.slots.acquire(blocking=False):
            self._reply(429, {"error": "speech worker busy"})
            return
        try:
            try:
                data = json.loads(self.rfile.read(length))
                if not isinstance(data, dict):
                    raise ValueError
                if hearing:
                    if set(data) != {"audio"}:
                        raise ValueError
                    pcm = base64.b64decode(data["audio"], validate=True)
                    if not pcm or len(pcm) > protocol.MAX_PCM or len(pcm) % 2:
                        raise ValueError
                else:
                    if set(data) != {"text"}:
                        raise ValueError
                    said = data["text"]
                    if (not isinstance(said, str) or not said.strip()
                            or len(said) > protocol.MAX_TEXT):
                        raise ValueError
            except (TypeError, ValueError):
                self._reply(400, {"error": "invalid speech input"})
                return
            if hearing:
                text, why = voice.transcribe(pcm)
                response = {"text": text}
            else:
                wav, why = voice.synthesize(said)
                response = {"audio": base64.b64encode(wav).decode("ascii")}
            if why:
                self._reply(503, {"error": "speech engine not ready"})
            else:
                self._reply(200, response)
        finally:
            self.server.slots.release()


def main():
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
