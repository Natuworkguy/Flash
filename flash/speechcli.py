"""Manage private Flash speech sharing without opening a browser."""

import getpass
import importlib
import json
import os
import subprocess  # nosec B404
import sys
import time
from urllib.parse import parse_qs, urlsplit

import httpx

from . import (
    installer,
    remote_speech,
    speechdirect,
    speechworker,
    vault,
    voice,
)


def _live_command(action: str, **extra):
    """Use the already running local Flash, with its existing owner key."""
    from . import web

    url = web.running_url()
    if not url:
        return None
    where = urlsplit(url)
    token = (parse_qs(where.query).get("token") or [""])[0]
    if (where.scheme != "http"
            or where.hostname not in ("127.0.0.1", "localhost")
            or not token or where.username or where.password):
        raise ValueError("Could not identify the running local Flash.")
    try:
        with httpx.Client(trust_env=False, follow_redirects=False,
                          timeout=45) as client:
            response = client.post(
                f"http://127.0.0.1:{where.port}/api/command",
                headers={"X-Flash-Token": token},
                json={"name": "remote-speech", "arg": action, **extra})
        result = response.json()
    except (httpx.HTTPError, ValueError):
        raise ValueError("Could not reach the running Flash.") from None
    if response.status_code != 200 or "error" in result:
        raise ValueError(str(result.get("error") or
                             "The running Flash could not set up speech."))
    return result


def _address(network: str) -> str:
    from . import web

    tail = [ip for ip in web.tailnet_addresses()
            if speechdirect.private_ip(ip)]
    lan = [ip for ip in web.lan_addresses() if speechdirect.private_ip(ip)
           and not ip.startswith("127.") and ip not in tail]
    choices = (tail if network == "tailscale" else
               lan if network == "lan" else tail + lan)
    if not choices:
        raise ValueError("No private network address found. Connect to "
                         "Tailscale or your local network first.")
    return choices[0]


def _saved() -> dict:
    """The direct listener's public address and certificate, not its key."""
    raw = vault.kept(remote_speech.PRIVATE_OWNER, "direct")
    if raw:
        try:
            record = json.loads(raw)
            return {"url": f"https://{record['address']}:{record['port']}",
                    "cert": record["cert"], "address": record["address"]}
        except (ValueError, TypeError, KeyError):
            pass
    return {}


def _connection() -> dict:
    """Check a saved direct listener with its pinned HTTPS connection."""
    found = _saved()
    key = speechworker.share_key()
    if found and key:
        try:
            ready = remote_speech.check(found["url"], key, found["cert"])
        except ValueError:
            return {}
        return {**found, **ready}
    return {}


def _code(found: dict) -> str:
    return remote_speech.encode_code(
        found["url"], speechworker.share_key(), found["cert"])


def _show_code(found: dict) -> None:
    print("Speech sharing is running at " + found["url"], flush=True)
    print("Copy this private connection code into the other Flash's "
          "Remote speech settings or 'flash speech connect':", flush=True)
    print(_code(found), flush=True)
    print("Keep this code private. 'flash speech stop' revokes it.",
          flush=True)


def _prepare(yes: bool) -> None:
    missing = voice.web_missing()
    if missing:
        print("Speech packages needed: " + ", ".join(missing), flush=True)
        if not yes:
            answer = input("Install these into Flash now? [y/N] ")
            if answer.strip().lower() not in ("y", "yes"):
                raise ValueError("Speech setup cancelled.")
        if any(package not in installer.PACKAGES for package in missing):
            raise ValueError("A speech package is not supported by "
                             "this installer.")
        for argv in installer.commands(missing):
            if subprocess.call(argv) != 0:  # nosec B603 -- fixed package commands
                raise ValueError("Speech package installation failed.")
        importlib.invalidate_caches()
        if voice.web_missing():
            raise ValueError("The speech packages could not load. "
                             "Check the installation output.")
    if not voice.models_present():
        last = None

        def progress(label, percent):
            nonlocal last
            current = label, int(percent) // 10
            if current != last:
                print(f"{label}: {int(percent)}%", flush=True)
                last = current

        why = voice.ensure_models(progress)
        if why:
            raise ValueError("Voice models are not ready: " + why)


def _serve(address: str) -> None:
    existing = _connection()
    if existing:
        if existing["address"] != address:
            raise ValueError("Speech is already sharing over a different "
                             "network. Stop sharing before switching.")
        _show_code(existing)
        return

    speechworker.share(True)
    found = _saved()
    if found.get("address") == address:
        speechdirect.resume()
    active = {}
    try:
        if not speechdirect.status()["url"]:
            speechdirect.start(address)
        active = speechdirect.status()
        remote_speech.check(active["url"], speechworker.share_key(),
                            active["cert"])
        _show_code(active)
        print("Serving speech. Ctrl+C stops sharing.", flush=True)
        while (speechworker.share_key()
               and _saved().get("url") == active["url"]):
            time.sleep(0.5)
    except KeyboardInterrupt:
        print("\nStopping speech sharing.", flush=True)
    finally:
        # If a different Flash replaced the link, do not revoke that link.
        current = _saved()
        if (not current or current.get("url") ==
                (active.get("url") or found.get("url"))):
            speechworker.share(False)
            speechdirect.stop()


def _share(network: str, yes: bool, *, foreground: bool) -> None:
    address = _address(network)
    existing = _connection()
    if existing:
        if existing["address"] != address:
            raise ValueError("Speech is already sharing over a different "
                             "network. Run flash speech stop first.")
        _show_code(existing)
        return
    _prepare(yes)

    # A running Flash should own the worker if possible, avoiding another
    # process or a second listener. Its local command applies immediately.
    running = _live_command("direct", address=address)
    if running is not None:
        found = _connection()
        if not found:
            raise ValueError("Flash started speech but its private link "
                             "did not respond. Check its network access.")
        _show_code(found)
        return

    if foreground:
        _serve(address)
        return

    # Detached, so an SSH logout does not end the worker. The code and
    # private key are not command arguments, environment, or log output.
    actual = network
    if network == "auto":
        from . import web
        actual = "tailscale" if address in web.tailnet_addresses() else "lan"
    argv = [sys.executable, "-m", "flash", "speech", "serve",
            "--network", actual, "--yes"]
    flags = ({"creationflags": subprocess.DETACHED_PROCESS |
              subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt"
             else {"start_new_session": True})
    was_sharing = bool(speechworker.share_key())
    child = subprocess.Popen(  # nosec B603 -- fixed executable and flags
        argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, **flags)
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        found = _connection()
        if found and found["address"] == address:
            _show_code(found)
            return
        if child.poll() is not None:
            break
        time.sleep(0.25)
    # Only terminate the process we started, not another Flash's worker.
    if child.poll() is None:
        child.terminate()
        try:
            child.wait(timeout=2)
        except subprocess.TimeoutExpired:
            pass
    if not was_sharing and not _connection():
        speechworker.share(False)
        speechdirect.stop()
    raise ValueError("Speech could not start in the background. Run "
                     "flash speech serve to see the reason.")


def _stop() -> None:
    if _live_command("stop-sharing") is None:
        # The detached worker checks for revocation and exits by itself.
        speechworker.share(False)
        speechdirect.stop()
    print("Speech sharing stopped. Previous codes are revoked.")


def _fallback_host():
    """A running desktop can predate the CLI after an update.

    Use the saved local configuration until the desktop is restarted.
    Never send unsupported commands to an old host or mistake it for
    a host that has actually enabled the new speech router.
    """
    status = _live_command("")
    if status is not None and "fallbacks" not in status:
        print("The running Flash app does not support speech fallbacks yet. "
              "Using saved settings; update and restart Flash to apply them.",
              file=sys.stderr)
        return None
    if status is not None and not isinstance(status["fallbacks"], list):
        raise ValueError("Flash returned invalid speech fallback settings.")
    return status


def _edit_fallback(action: str, *, trusted=False, **extra) -> None:
    if action == "add-fallback" and not trusted:
        raise ValueError("Confirm that you trust this speech server.")
    if _fallback_host() is not None:
        fields = (
            {**extra, "trusted": True} if action == "add-fallback" else extra
        )
        if _live_command(action, **fields) is not None:
            return
    # No live host, an older host, or one that exited after the status check.
    remote_speech.change_fallbacks(action, **extra)


def _configure(action: str, mode: str) -> None:
    code = ""
    if action in ("connect", "add-fallback") or not os.environ.get(
        "FLASH_REMOTE_SPEECH_URL"
    ):
        print("Get the connection code from the other Flash.")
        code = getpass.getpass("Paste connection code: ").strip()
        if not code:
            raise ValueError("A connection code is required.")
    print("The other computer can receive your voice recordings or the text "
          "Flash reads aloud, which can include personal information. "
          "Encryption protects the connection, not against its operator.")
    answer = input("Do you trust this computer? [y/N] ")
    if answer.strip().lower() not in ("y", "yes"):
        raise ValueError("Not connected.")
    stt, tts = mode != "tts", mode != "stt"
    if action == "add-fallback":
        _edit_fallback(action, code=code, stt=stt, tts=tts, trusted=True)
    elif _live_command(action, code=code, stt=stt, tts=tts,
                       trusted=True) is None:
        remote_speech.configure(code, stt, tts, test=action == "test")
    if action == "test":
        print("Connection works. No speech was sent.")
    elif action == "add-fallback":
        print("Fallback added. Use flash speech fallbacks to view the order.")
    else:
        print("Connected. Desktop and browser voice mode will use "
              "the other Flash.")


def run(args) -> int:
    try:
        target = args.target
        if target == "prepare":
            _prepare(args.yes)
            print("Speech models ready.")
        elif target in ("share", "serve"):
            _share(args.network or "auto", args.yes,
                   foreground=target == "serve")
        elif target == "code":
            found = _connection()
            if not found:
                raise ValueError("No private speech link is running. "
                                 "Run flash speech share.")
            _show_code(found)
        elif target == "stop":
            _stop()
        elif target == "status":
            found = _connection()
            print("Sharing: " + (found["url"] if found else "off"))
            url = os.environ.get("FLASH_REMOTE_SPEECH_URL", "")
            print("Remote listening: " +
                  (url if remote_speech.enabled("stt") else "off"))
            print("Remote speaking: " +
                  (url if remote_speech.enabled("tts") else "off"))
        elif target == "fallbacks":
            found = _fallback_host()
            routes = (
                found["fallbacks"]
                if found is not None
                else remote_speech.fallbacks()
            )
            for i, route in enumerate(routes, 1):
                modes = ", ".join(name for kind, name in
                                  (("stt", "Listening"), ("tts", "Speaking"))
                                  if route[kind])
                print(f'{i}. {route["url"]} ({modes})')
            if not routes:
                print("No speech fallbacks configured.")
        elif target in ("fallback-local", "move-fallback", "remove-fallback"):
            if target == "fallback-local":
                action = "add-local"
                extra = {"stt": args.speech_mode != "tts",
                         "tts": args.speech_mode != "stt"}
            else:
                action = target
                extra = {"index": args.fallback_index - 1}
                if target == "move-fallback":
                    extra["direction"] = -1 if args.direction == "up" else 1
            _edit_fallback(action, **extra)
            print("Speech fallbacks updated.")
        elif target in ("connect", "test", "add-fallback"):
            mode = args.speech_mode
            if (target == "test" and not mode and
                    os.environ.get("FLASH_REMOTE_SPEECH_URL")):
                stt = remote_speech.enabled("stt")
                tts = remote_speech.enabled("tts")
                mode = ("stt" if stt and not tts else
                        "tts" if tts and not stt else "both")
            _configure(target, mode or "both")
        elif target == "disconnect":
            if _live_command("disconnect") is None:
                remote_speech.disconnect()
            print("Disconnected. Speech runs locally again.")
        return 0
    except (ValueError, OSError, EOFError, vault.VaultError) as exc:
        print(f"Speech: {exc}", file=sys.stderr)
        return 1
