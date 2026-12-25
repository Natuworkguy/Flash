"""Lease a crash-isolated, read-only Bose control channel to Settings.

The channel is kept open while Settings is visible. A separate helper owns
all macOS Bluetooth objects on its own runloop. Stop it before any one-shot
write, so a user's phone app or Flash never competes for two local channels.
"""

import atexit
import json
import subprocess  # nosec B404 -- our own isolated Bluetooth helper
import sys
import threading
import time

# Read back settings on notifications where the firmware emits them, and
# periodically in case it doesn't. Rare expensive fields are rediscovered.
FAST_SECONDS = 1.5
FULL_SECONDS = 12.0
LEASE_SECONDS = 7.0
RETRY_SECONDS = 8.0
FAST_KEYS = {
    "battery",
    "eq",
    "self_voice",
    "multipoint",
    "shortcut",
    "noise",
    "immersive",
    "pairing",
    "source",
    "can_route",
}
NOTICES = {
    (31, 3),
    (31, 6),
    (31, 8),
    (31, 10),
    (1, 7),
    (1, 9),
    (1, 10),
    (1, 11),
    (5, 15),
    (2, 2),
    (4, 1),
    (4, 2),
    (4, 3),
    (4, 4),
    (4, 8),
    (5, 1),
}
LIST_NOTICES = {(31, 6), (31, 8), (4, 1), (4, 2), (4, 3), (4, 4)}


def watch_device(
    controls,
    modes,
    current,
    collect,
    tick,
    stop,
    closed,
    emit=None,
    clock=time.monotonic,
):
    """Run on the Bluetooth helper's thread, never on a request thread."""
    from .headphones import HeadphoneError

    emit = emit or (lambda value: print(json.dumps(value), flush=True))
    last, full_at, fast_at = None, -FULL_SECONDS, -FAST_SECONDS
    basic, details = {}, {}
    while not stop.is_set():
        if closed():
            emit({"state": "disconnected"})
            return
        notices = {(b, f) for b, f, op, _ in collect() if op in (3, 6)}
        now = clock()
        full = now - full_at >= FULL_SECONDS or bool(notices & LIST_NOTICES)
        quick = (
            full or now - fast_at >= FAST_SECONDS or bool(notices & NOTICES)
        )
        if quick:
            try:
                if full:
                    basic = modes()
                    details = controls.details()
                    full_at = clock()
                else:
                    basic = {**basic, "current": current()}
                    found = controls.details(known=details)
                    # Failed fresh reads are not a fabricated current value.
                    for key in FAST_KEYS:
                        details.pop(key, None)
                    details.update(found)
                fast_at = clock()
                value = {"state": "live", "basic": basic, "details": details}
                if value != last or full:
                    emit(value)
                    # Preserve a detached copy; later updates change details.
                    last = json.loads(json.dumps(value))
            except HeadphoneError:
                if stop.is_set():
                    return
                raise
        tick()


_lock = threading.RLock()
_proc = None
_latest = {"state": "starting"}
_lease = 0.0
_failed_at = -RETRY_SECONDS
_latest_at = 0.0
_timer = None


def _crash(code):
    from . import headphones

    mark = headphones._crash_mark()
    mark.parent.mkdir(parents=True, exist_ok=True)
    mark.write_text(f"{time.time():.0f} {code}\n", encoding="utf-8")
    return {
        "state": "error",
        "error": "Bluetooth helper crashed. Check again to retry.",
    }


def _read(proc):
    """Receive complete JSON snapshots; ignore everything after a stop."""
    global _latest, _failed_at, _latest_at
    try:
        for line in proc.stdout:
            try:
                value = json.loads(line)
            except (TypeError, ValueError):
                continue
            if not isinstance(value, dict) or value.get("state") not in (
                "live",
                "error",
                "disconnected",
            ):
                continue
            with _lock:
                if proc is not _proc:
                    return
                _latest = value
                _latest_at = time.monotonic()
    except (OSError, ValueError):
        pass  # stdout was closed by stop()
    finally:
        code = proc.wait()
        proc.stdout.close()
        with _lock:
            if proc is _proc:
                _failed_at = time.monotonic()
                if code < 0:
                    _latest = _crash(code)
                elif _latest.get("state") not in ("error", "disconnected"):
                    _latest = {
                        "state": "error",
                        "error": "Live headphone connection ended.",
                    }


def _expire():
    global _timer
    with _lock:
        if _timer is not threading.current_thread():
            return
        _timer = None
        if _proc is None:
            return
        remaining = _lease - time.monotonic()
        if remaining <= 0:
            stop()
        else:
            _timer = threading.Timer(remaining, _expire)
            _timer.daemon = True
            _timer.start()


def snapshot(env):
    global _proc, _latest, _lease, _timer, _failed_at, _latest_at
    with _lock:
        now = time.monotonic()
        _lease = now + LEASE_SECONDS
        if _proc is not None and _proc.poll() is not None:
            code = _proc.returncode
            if code < 0:
                _latest = _crash(code)
                return dict(_latest)
            if _latest.get("state") not in ("error", "disconnected"):
                _latest = {"state": "error",
                           "error": "Live headphone connection ended."}
            if _failed_at == -RETRY_SECONDS:
                _failed_at = now
            if now - _failed_at < RETRY_SECONDS:
                return dict(_latest)
            stop()
        if _proc is None:
            if now - _failed_at < RETRY_SECONDS:
                return dict(_latest)
            _latest = {"state": "starting"}
            _latest_at = now
            try:
                _proc = subprocess.Popen(  # nosec B603 -- fixed own module
                    [sys.executable, "-m", "flash.headphones", "--watch"],
                    env=env,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    text=True, encoding="utf-8", errors="replace",
                    bufsize=1,
                )
            except OSError as exc:
                _latest = {"state": "error", "error": str(exc)}
                _failed_at = now
                return dict(_latest)
            threading.Thread(target=_read, args=(_proc,), daemon=True).start()
        if now - _latest_at > 35:
            stop()
            _failed_at = now
            _latest = {
                "state": "error",
                "error": "Live headphone check did not respond.",
            }
            return dict(_latest)
        if _timer is None:
            _timer = threading.Timer(LEASE_SECONDS, _expire)
            _timer.daemon = True
            _timer.start()
        return dict(_latest)


def stop():
    """Release the channel before opening another; never retry writes."""
    global _proc, _latest, _timer, _failed_at
    with _lock:
        proc, _proc = _proc, None
        if _timer is not None:
            _timer.cancel()
            _timer = None
        _latest = {"state": "starting"}
        _failed_at = -RETRY_SECONDS
        if proc is None:
            return
        code = proc.poll()
        if code is not None and code < 0:
            _crash(code)
        try:
            proc.stdin.close()
            proc.wait(timeout=2)
        except (OSError, subprocess.TimeoutExpired):
            # If macOS is stuck in a service query, end the isolated helper.
            try:
                proc.terminate()
                proc.wait(timeout=2)
            except (OSError, subprocess.TimeoutExpired):
                proc.kill()
                proc.wait()


atexit.register(stop)
