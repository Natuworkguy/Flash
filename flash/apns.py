"""Opt-in self-hosted APNs. No prompts, replies or tool data leave Flash."""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import re
import stat
import tempfile
import threading
import time
from pathlib import Path
from queue import Full, Queue

from . import paths, people

TTL = 86400
MAX_TOKENS = 128
LOG = logging.getLogger(__name__)
TOKEN = re.compile(r"[0-9a-f]{32,512}\Z")
IDENT = re.compile(r"[A-Za-z0-9._-]{1,128}\Z")


def _supported() -> bool:
    """Owner-only POSIX file checks are not a Windows ACL implementation."""
    return (os.name != "nt" and callable(getattr(os, "getuid", None))
            and hasattr(os, "O_NOFOLLOW"))


def _read(path: Path) -> bytes:
    if not _supported() or path.is_symlink():
        raise ValueError("APNs requires private files on macOS or Linux")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as file:
        info = os.fstat(file.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_mode & 0o077
        ):
            raise ValueError("APNs files must be owner-only")
        return file.read(65537)


def _root() -> Path:
    return paths.FLASH_DIR / "apns"


def _config():
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    root = _root()
    if (
        not _supported()
        or root.is_symlink()
        or root.stat().st_uid != os.getuid()
        or root.stat().st_mode & 0o077
    ):
        raise ValueError("APNs directory must be owner-only")
    data = json.loads(_read(root / "config.json"))
    if data.get("enabled") is not True:
        raise ValueError("APNs disabled")
    env, topic = data["environment"], data["bundle_id"]
    if env not in {"sandbox", "production"} or not IDENT.fullmatch(topic):
        raise ValueError("Invalid APNs configuration")
    team, kid = data["team_id"], data["key_id"]
    if not all(re.fullmatch(r"[A-Z0-9]{10}", value) for value in (team, kid)):
        raise ValueError("Invalid APNs identifiers")
    key = serialization.load_pem_private_key(
        _read(root / "auth.p8"), password=None
    )
    if not isinstance(key, ec.EllipticCurvePrivateKey) or not isinstance(
        key.curve, ec.SECP256R1
    ):
        raise ValueError("Invalid APNs signing key")
    import h2  # noqa: F401 -- httpx requires HTTP/2

    return env, topic, team, kid, key


def configured():
    try:
        _config()
        return True
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        ImportError,
    ):
        return False


def _b64(raw):
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


class Transport:
    """One reusable HTTP/2 connection and a short-lived ES256 provider JWT."""

    def __init__(self):
        self.client = None
        self.signature = ""
        self.issued = 0
        self.identity = None

    def send(self, config, token, kind, payload, collapse):
        import httpx
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec, utils

        env, topic, team, kid, key = config
        identity = (
            env,
            topic,
            team,
            kid,
            key.public_key().public_bytes(
                serialization.Encoding.DER,
                serialization.PublicFormat.SubjectPublicKeyInfo,
            ),
        )
        now = int(time.time())
        if identity != self.identity:
            if self.client:
                self.client.close()
            self.client = httpx.Client(
                http2=True, http1=False, timeout=8.0, trust_env=False
            )
            self.identity, self.issued = identity, 0
        if now - self.issued >= 2700 or now < self.issued:
            head = _b64(json.dumps({"alg": "ES256", "kid": kid}).encode())
            body = _b64(json.dumps({"iss": team, "iat": now}).encode())
            data = f"{head}.{body}"
            r, s = utils.decode_dss_signature(
                key.sign(data.encode(), ec.ECDSA(hashes.SHA256()))
            )
            self.signature = (
                f"{data}.{_b64(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))}"
            )
            self.issued = now
        host = (
            "api.sandbox.push.apple.com"
            if env == "sandbox"
            else "api.push.apple.com"
        )
        response = self.client.post(
            f"https://{host}/3/device/{token}",
            json=payload,
            headers={
                "authorization": "bearer " + self.signature,
                "apns-topic": topic
                + (
                    ".push-type.liveactivity" if kind == "liveactivity" else ""
                ),
                "apns-push-type": kind,
                "apns-priority": "5" if kind == "liveactivity" else "10",
                "apns-expiration": str(now + 120),
                "apns-collapse-id": collapse,
            },
        )
        try:
            reason = response.json().get("reason", "")
        except ValueError:
            reason = ""
        return response.status_code, reason


class Delivery:
    def __init__(self, session, transport=None):
        self.session = session
        self.transport = transport or Transport()
        self.lock = threading.RLock()
        self.records = {}
        self.queue = Queue(maxsize=64)
        self.worker = None
        self.last = {}

    def _load(self):
        try:
            data = json.loads(_read(_root() / "tokens.json"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save(self):
        if not _supported():
            raise ValueError("APNs requires private files on macOS or Linux")
        root = _root()
        root.mkdir(mode=0o700, exist_ok=True)
        if (
            root.is_symlink()
            or root.stat().st_uid != os.getuid()
            or root.stat().st_mode & 0o077
        ):
            raise ValueError("APNs directory must be owner-only")
        fd, name = tempfile.mkstemp(dir=root)
        try:
            with os.fdopen(fd, "w") as file:
                json.dump(self.records, file)
            os.replace(name, root / "tokens.json")
        finally:
            if os.path.exists(name):
                os.unlink(name)

    def _valid_device(self, fingerprint):
        # Exact credential, not a claimed device id. Access validates the
        # current generation too; revoked/shared/non-phone devices never send.
        about = self.session.access.apns_device(fingerprint)
        return bool(
            about
            and not about.get("person")
            and not about.get("shared")
            and "FlashDevice/" in about.get("agent", "")
            and about.get("product", "").lower().startswith("ios")
        )

    def _chat(self, key):
        chat = self.session.chats.get(key)
        # First version deliberately only supports the owner's own private
        # non-incognito chats. No group, member, guest or cross-owner push.
        if (
            chat
            and not chat.incognito
            and not chat.shared
            and not chat.device
            and chat.owner in ("", people.OWNER)
        ):
            return chat
        return None

    def command(self, body, browser, extension):
        key = hashlib.sha256(browser.encode()).hexdigest()
        if not browser or extension or not self._valid_device(key):
            raise ValueError(
                "Remote notifications require your paired iPhone."
            )
        action = body.get("arg")
        # Still authenticate the exact paired phone above. Never try to
        # create token files or use POSIX mode bits as Windows ACLs.
        if not _supported():
            result = {"configured": False}
            if action != "status":
                result["registered"] = False
            return result
        if action == "status":
            return {"configured": configured()}
        with self.lock:
            self.records = self._load()
            now = time.time()
            self.records = {
                k: v
                for k, v in self.records.items()
                if v["expires"] > now and self._valid_device(v["device"])
            }
            if action == "off":
                if not self.records:
                    return {"configured": configured(), "registered": False}
                self.records = {
                    k: v for k, v in self.records.items() if v["device"] != key
                }
                self._save()
                return {"configured": configured(), "registered": False}
            try:
                cfg = _config()
            except (
                OSError,
                ValueError,
                KeyError,
                TypeError,
                AttributeError,
                ImportError,
            ):
                return {"configured": False, "registered": False}
            if (
                body.get("environment") != cfg[0]
                or body.get("topic") != cfg[1]
            ):
                raise ValueError(
                    "The APNs environment or bundle ID does not match "
                    "this app build."
                )
            kind = body.get("kind")
            server, scope, token = (
                str(body.get(k) or "") for k in ("server", "scope", "token")
            )
            expected = hashlib.sha256(
                (server + "\0" + browser).encode()
            ).hexdigest()
            if (
                not IDENT.fullmatch(server)
                or scope != expected
                or kind not in ("alert", "liveactivity")
            ):
                raise ValueError("Invalid phone notification route.")
            chat = (
                str(body.get("chat") or "") if kind == "liveactivity" else ""
            )
            if (
                kind == "liveactivity"
                and action != "remove"
                and not self._chat(chat)
            ):
                raise ValueError("This chat cannot use remote notifications.")
            ident = key + ":" + kind + ":" + chat
            if action == "remove":
                if self.records.get(ident, {}).get("token") == token:
                    self.records.pop(ident, None)
            elif action == "register":
                if not TOKEN.fullmatch(token) or len(token) % 2:
                    raise ValueError("Invalid APNs token.")
                # Refuse token reuse across credentials. Rotation replaces
                # only this exact authenticated device / chat registration.
                if any(
                    v["token"] == token and k != ident
                    for k, v in self.records.items()
                ):
                    raise ValueError(
                        "This APNs token already has another route."
                    )
                if (
                    ident not in self.records
                    and len(self.records) >= MAX_TOKENS
                ):
                    raise ValueError(
                        "Too many registered notification routes."
                    )
                self.records[ident] = {
                    "device": key,
                    "server": server,
                    "scope": scope,
                    "token": token,
                    "kind": kind,
                    "chat": chat,
                    "expires": now + TTL,
                    "environment": cfg[0],
                    "topic": cfg[1],
                }
            else:
                raise ValueError("Unknown push command.")
            self._save()
            return {"configured": True, "registered": action == "register"}

    def enqueue(self, event):
        if not _supported():
            return
        kind, chat = event.get("type"), event.get("chat")
        if (
            kind
            not in {"ask", "answered", "busy", "agent-state", "apns-finished"}
            or not chat
        ):
            return
        if kind == "agent-state" and event.get("heard_by") != people.OWNER:
            return
        if not self._chat(chat) or not (_root() / "config.json").is_file():
            return
        # Copy only allowlisted state, never raw event/tool text.
        clean = {
            "type": kind,
            "chat": chat,
            "busy": bool(event.get("busy")),
            "running": max(0, min(99, int(event.get("running") or 0))),
            "ok": bool(event.get("ok")),
            "ask": bool(kind == "ask"),
        }
        try:
            self.queue.put_nowait(clean)
        except Full:
            return
        with self.lock:
            if self.worker is None:
                self.worker = threading.Thread(target=self._run, daemon=True)
                self.worker.start()

    def _run(self):
        while True:
            event = self.queue.get()
            try:
                self.deliver(event)
            except Exception:  # noqa: BLE001 -- best-effort delivery
                LOG.debug("Remote phone update was not delivered")
            finally:
                self.queue.task_done()

    def deliver(self, event):
        config = _config()
        chat = self._chat(event["chat"])
        if not chat:
            return
        now = int(time.time())
        kind = event["type"]
        asking = any(
            a.chat == chat.id and not a.done.is_set()
            for a in list(self.session.asks.values())
        )
        agents = sum(
            r.get("status") == "running"
            for r in chat.agent_reports.values()
            if r.get("person") == people.OWNER
        )
        done = (
            not asking
            and not chat.busy
            and not agents
            and (
                kind == "apns-finished"
                or kind == "agent-state"
                or (kind == "busy" and not event["busy"])
            )
        )
        # An actual pending approval takes precedence. A completion is
        # only claimed after the turn's verified outcome was saved.
        message = (
            "Waiting for your review"
            if asking
            else "Finished"
            if kind == "apns-finished" and event["ok"]
            else "Turn ended"
            if done
            else "Agents working"
            if agents
            else "Working"
        )
        if kind == "ask" and not asking:
            return
        with self.lock:
            self.records = self._load()
            entries = list(self.records.items())
        for ident, rec in entries:
            if (
                rec["expires"] <= now
                or rec.get("environment") != config[0]
                or rec.get("topic") != config[1]
                or not self._valid_device(rec["device"])
                or not self._chat(chat.id)
            ):
                continue
            if rec["kind"] == "liveactivity":
                if rec["chat"] != chat.id:
                    continue
                state = {
                    "doing": message,
                    "steps": sum(
                        e.get("type") == "tool" for e in chat.log[-100:]
                    )
                    if hasattr(chat, "log")
                    else 0,
                    "done": done and not asking,
                    "needsYou": asking,
                    "disconnected": False,
                    "agentCount": agents,
                }
                aps = {
                    "timestamp": now,
                    "event": "end" if state["done"] else "update",
                    "content-state": state,
                }
                if state["done"]:
                    aps["dismissal-date"] = now + 60
                else:
                    aps["stale-date"] = now + 90
                payload = {"aps": aps}
            else:
                if kind not in ("ask", "apns-finished") or (
                    kind == "apns-finished" and not done
                ):
                    continue
                payload = {
                    "aps": {
                        "alert": {"title": "Flash", "body": message},
                        "sound": "default",
                        "thread-id": "flash.tasks",
                    },
                    "server": rec["server"],
                    "scope": rec["scope"],
                    "chat": chat.id,
                    "remote_push": True,
                }
            # One update per distinct state, bounded repeats. No retry
            # storms; APNs is best-effort. End and approval bypass throttle.
            tag = ident + ":" + chat.id
            if not done and kind != "ask" and self.last.get(tag, 0) > now - 10:
                continue
            with self.lock:
                # Re-read the registration snapshot in case the app revoked
                # or rotated its token after selection.
                if self.records.get(ident) != rec or not self._valid_device(
                    rec["device"]
                ):
                    continue
            collapse = hashlib.sha256(tag.encode()).hexdigest()
            try:
                code, reason = self.transport.send(
                    config, rec["token"], rec["kind"], payload, collapse
                )
            except Exception:  # noqa: BLE001 -- optional network
                continue
            self.last[tag] = now
            if len(self.last) > 512:
                self.last = {
                    k: v for k, v in self.last.items() if v > now - 300
                }
            if (
                code == 410
                or reason in ("BadDeviceToken", "DeviceTokenNotForTopic")
                or (done and rec["kind"] == "liveactivity" and code == 200)
            ):
                with self.lock:
                    if self.records.get(ident) == rec:
                        self.records.pop(ident, None)
                        self._save()
