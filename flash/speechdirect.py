"""Private TLS speech sharing without a tunnel, terminal, or public CA.

The connection code carries the server's certificate. Clients explicitly
trust that certificate for this one connection, not for their other traffic.
"""

import datetime
import ipaddress
import json
import ssl
import tempfile
import threading
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from . import remote_speech, speechworker, vault

_OWNER = remote_speech.PRIVATE_OWNER
_lock = threading.RLock()
_worker = None
_thread = None
_record = None
_external = None
_error = ""


def private_ip(address: str) -> bool:
    try:
        ip = ipaddress.IPv4Address(address)
        return (ip.is_private or ip in ipaddress.ip_network("100.64.0.0/10")
                ) and not (ip.is_unspecified or ip.is_multicast)
    except ValueError:
        return False


def _certificate(address: str) -> tuple[str, str]:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME,
                                        "Flash Speech")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
            .public_key(key.public_key()).serial_number(
                x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(minutes=5))
            .not_valid_after(now + datetime.timedelta(days=365))
            .add_extension(x509.SubjectAlternativeName([
                x509.IPAddress(ipaddress.ip_address(address))]),
                           critical=False)
            .add_extension(x509.BasicConstraints(ca=True, path_length=0),
                           critical=True)
            .sign(key, hashes.SHA256()))
    return (cert.public_bytes(serialization.Encoding.PEM).decode(),
            key.private_bytes(serialization.Encoding.PEM,
                              serialization.PrivateFormat.PKCS8,
                              serialization.NoEncryption()).decode())


def _context(record: dict) -> ssl.SSLContext:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    with tempfile.TemporaryDirectory(prefix="flash-speech-tls-") as folder:
        cert = Path(folder) / "cert.pem"
        key = Path(folder) / "key.pem"
        cert.write_text(record["cert"], encoding="ascii")
        key.write_text(record["private"], encoding="ascii")
        key.chmod(0o600)
        context.load_cert_chain(cert, key)
    return context


def _open(record: dict) -> None:
    global _worker, _thread, _record, _error
    if not private_ip(record["address"]):
        raise ValueError("Choose a private network address.")
    worker = speechworker.Worker(
        int(record["port"]), speechworker.share_key(), bind=record["address"],
        tls=_context(record), live_key=speechworker.share_key)
    record["port"] = worker.server_port
    thread = threading.Thread(target=worker.serve_forever,
                              kwargs={"poll_interval": 0.1}, daemon=True)
    thread.start()
    _worker, _thread, _record, _error = worker, thread, record, ""


def _public(record: dict) -> dict:
    return {"url": f"https://{record['address']}:{record['port']}",
            "cert": record["cert"]}


def _alive(record: dict) -> bool:
    public = _public(record)
    try:
        remote_speech.check(public["url"], speechworker.share_key(),
                            public["cert"])
    except ValueError:
        return False
    return True


def status() -> dict:
    with _lock:
        if _record and _worker:
            return _public(_record)
        if _external and speechworker.share_key():
            saved = vault.kept(_OWNER, "direct")
            try:
                if saved and json.loads(saved) == _external:
                    return _public(_external)
            except (ValueError, TypeError):
                pass
        return {"url": "", "error": _error}


def _close() -> None:
    global _worker, _thread, _record, _external
    if _worker:
        _worker.shutdown()
        _worker.server_close()
        if _thread:
            _thread.join(timeout=2)
    _worker = _thread = _record = _external = None


def start(address: str) -> dict:
    """Bind only to the chosen private interface; never change a firewall."""
    if not private_ip(address):
        raise ValueError("No private network address is available.")
    with _lock:
        if _record and _record["address"] == address:
            return status()
        if (_external and _external["address"] == address
                and _alive(_external)):
            return status()
        _close()
        cert, key = _certificate(address)
        record = {"address": address, "port": 0,
                  "cert": cert, "private": key}
        try:
            _open(record)
            vault.keep(_OWNER, "direct", json.dumps(record))
        except (OSError, ValueError, vault.VaultError) as exc:
            _close()
            raise ValueError("Could not start private speech sharing: "
                             "check this computer's network access.") from exc
        return status()


def resume() -> None:
    """Restore an explicitly shared listener after restarting Flash."""
    global _error, _external
    with _lock:
        if _worker or not speechworker.share_key():
            return
        saved = vault.kept(_OWNER, "direct")
        if not saved:
            return
        try:
            record = json.loads(saved)
            _open(record)
        except (OSError, ValueError, KeyError, TypeError):
            # A detached CLI worker may already own the exact TLS listener.
            # Prove its certificate and key before reusing it.
            try:
                if _alive(json.loads(saved)):
                    _external = json.loads(saved)
                    _error = ""
                    return
            except (ValueError, KeyError, TypeError):
                pass
            _error = ("Private speech address changed or is unavailable. "
                      "Start a new link.")


def stop() -> None:
    global _error
    with _lock:
        _close()
        vault.unkeep(_OWNER, "direct")
        _error = ""
