"""Start a detached Flash web host without opening the app or a browser."""

import contextlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx

from . import sparks, web

START_TIMEOUT = 40


def _record() -> dict | None:
    """Read just the current user's server record; never expose its token."""
    try:
        record = json.loads(web._running_path().read_text(encoding="utf-8"))
        if not isinstance(record, dict):
            return None
        pid = int(record["pid"])
        where = urlsplit(record["url"])
        if (where.scheme == "http"
                and where.hostname in ("127.0.0.1", "localhost")
                and not where.username and not where.password
                and where.port == int(record["port"]) and sparks.alive(pid)):
            return record
    except (OSError, ValueError, KeyError, TypeError, AttributeError,
            OverflowError):
        pass
    return None


def _responding(record: dict) -> bool:
    """Confirm that the recorded host is actually serving, not just bound."""
    url = urlsplit(record["url"])
    token = (parse_qs(url.query).get("token") or [""])[0]
    if not token:
        return False
    try:
        with httpx.Client(trust_env=False, follow_redirects=False,
                          timeout=1.5) as client:
            with client.stream(
                "GET", f"http://127.0.0.1:{url.port}/api/state?lite=1",
                headers={"X-Flash-Token": token},
            ) as reply:
                return reply.status_code == 200
    except httpx.HTTPError:
        return False


def _private_log(path: Path):
    """The foreground server prints a private sign-in link: protect its log."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC
                 | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        if hasattr(os, "fchmod"):
            os.fchmod(fd, 0o600)
        return os.fdopen(fd, "ab")
    except BaseException:
        os.close(fd)
        raise


def _terminate(child) -> None:
    if child.poll() is not None:
        return
    with contextlib.suppress(OSError):
        child.terminate()
    try:
        child.wait(timeout=3)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(OSError):
            child.kill()
        child.wait(timeout=3)


def _say_running(record: dict, *, already=False) -> None:
    status = "already running" if already else "running in the background"
    print(f"Flash is {status} on port {record['port']}.")
    if record.get("network_url"):
        print("Network access is enabled. Keep the sign-in link private.")
    print("Use flash --url for its links or flash --stop to stop it.")


def _start(port: int | None, lan: bool) -> int:
    """Return once the detached host responds to an authenticated request."""
    record = _record()
    if record is not None:
        if _responding(record):
            if port is not None and int(record["port"]) != port:
                print(f"Flash is already running on port {record['port']}. "
                      "Stop it before choosing another port.", file=sys.stderr)
                return 1
            if lan and not record.get("network_url"):
                print("Flash is already running locally. Enable network "
                      "access in Flash or stop it before starting with --lan.",
                      file=sys.stderr)
                return 1
            _say_running(record, already=True)
            return 0
        # A live recorded process could be starting or restarting. Do not
        # overwrite its record or start a second host on another port.
        print("A running Flash host is recorded but is not responding yet. "
              "Wait a moment and retry.", file=sys.stderr)
        return 1

    chosen = port if port is not None else web.DEFAULT_PORT
    log = web._running_path().parent / "background.log"
    args = [sys.executable, *web._safe_path(), "-m", "flash",
            *web.restart_args(chosen, lan)]
    flags = ({"creationflags": subprocess.DETACHED_PROCESS |
              subprocess.CREATE_NEW_PROCESS_GROUP}
             if os.name == "nt" else {"start_new_session": True})
    child = None
    try:
        with _private_log(log) as out:
            child = subprocess.Popen(  # nosec B603 -- current interpreter
                args, stdin=subprocess.DEVNULL, stdout=out,
                stderr=subprocess.STDOUT, **flags)
        deadline = time.monotonic() + START_TIMEOUT
        while time.monotonic() < deadline:
            if child.poll() is not None:
                break
            record = _record()
            if (record is not None and int(record["pid"]) == child.pid
                    and _responding(record)):
                _say_running(record)
                return 0
            time.sleep(0.2)
        _terminate(child)
        print(f"Flash did not start. See {log} for details.", file=sys.stderr)
        return 1
    except (OSError, subprocess.TimeoutExpired) as exc:
        if child is not None:
            with contextlib.suppress(OSError, subprocess.TimeoutExpired):
                _terminate(child)
        print(f"Could not start Flash: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        if child is not None:
            _terminate(child)
        raise


def run(port: int | None, lan: bool) -> int:
    """Serialize launches so two --run commands cannot create two hosts."""
    lock = web._running_path().with_suffix(".start.lock")
    try:
        lock.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(lock, os.O_RDWR | os.O_CREAT
                     | getattr(os, "O_NOFOLLOW", 0), 0o600)
        with os.fdopen(fd, "r+b") as handle:
            try:
                if os.name == "nt":
                    import msvcrt
                    # Lock one byte at the beginning, including beyond EOF.
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                print("Flash is already starting. Wait a moment and retry.",
                      file=sys.stderr)
                return 1
            # Closing the descriptor releases the lock, including on failure.
            return _start(port, lan)
    except OSError as exc:
        print(f"Could not start Flash: {exc}", file=sys.stderr)
        return 1
