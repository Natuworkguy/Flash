"""Admission gate for unattended installation.

Downloading is ordinary background work. Only when every existing
operation has finished can we reserve the process for replacing its
code. A busy check and closing admission happen under one lock.
"""
from __future__ import annotations

import contextlib
import threading
from collections.abc import Callable, Iterator

_lock = threading.Lock()
_active = 0
_reserved = False


@contextlib.contextmanager
def activity() -> Iterator[bool]:
    """Reserve one operation, or tell its caller to try again later."""
    global _active
    with _lock:
        accepted = not _reserved
        if accepted:
            _active += 1
    try:
        yield accepted
    finally:
        if accepted:
            with _lock:
                _active -= 1


def reserve_if_idle(busy: Callable[[], list[str]]) -> bool:
    global _reserved
    with _lock:
        if _reserved or _active or busy():
            return False
        _reserved = True
        return True


def release() -> None:
    global _reserved
    with _lock:
        _reserved = False


def reserved() -> bool:
    with _lock:
        return _reserved


class Keeper:
    """Own the existing Spark keeper lifecycle on a standalone host.

    The scheduler already accepts a stop event and exits between ticks
    and shifts. Request that boundary, rather than cancel a shift or
    alter what it schedules. No new scheduling behavior is introduced.
    """

    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.stop = threading.Event()
        self.thread: threading.Thread | None = None
        self.pausing = False
        self.closed = False
        self.resuming = False

    def start(self) -> bool:
        from . import sparks

        with self.lock, sparks._lock:
            if self.closed or self.pausing:
                return False
            existing = sparks._keeper
            if existing is not None and existing.is_alive():
                return existing is self.thread
            self.stop.clear()
            # Same existing keeper used by sparks.start(), now with its
            # supported stop event so installing cannot race another tick.
            self.thread = threading.Thread(target=sparks._keep,
                                           kwargs={"stop": self.stop},
                                           name="sparks", daemon=True)
            sparks._keeper = self.thread
            self.thread.start()
            return True

    def drain(self) -> bool:
        """Ask a tick to end normally; never terminate a running shift."""
        from . import sparks

        with self.lock, sparks._lock:
            existing = sparks._keeper
            if (existing is not None and existing is not self.thread
                    and existing.is_alive()):
                return False
            self.pausing = True
            self.stop.set()
            sparks.wake()
            return self.thread is None or not self.thread.is_alive()

    def resume(self) -> None:
        """If a prior pause is still ending, restart only after it ends."""
        with self.lock:
            if self.closed or not self.pausing:
                return
            self.pausing = False
            worker = self.thread
            if worker is not None and worker.is_alive():
                if self.resuming:
                    return
                self.resuming = True

                def after() -> None:
                    worker.join()
                    with self.lock:
                        self.resuming = False
                        if not self.pausing and self.thread is worker:
                            self.start()

                threading.Thread(target=after, daemon=True).start()
            else:
                self.start()

    def close(self) -> None:
        from . import sparks

        with self.lock:
            self.closed = True
            self.stop.set()
            sparks.wake()


def dispatch_due(session) -> None:
    """Run the workbench's existing due work, or defer without marking it.

    No task is selected/marked while the updater has closed admission.
    The workbench's own schedule, dispatch, and durable markers are
    otherwise unchanged.
    """
    import time

    from . import workbench

    with activity() as admitted:
        if not admitted:
            return
        now = time.time()
        for task in workbench.due(now):
            try:
                workbench.run_task(session, task, now)
            except Exception as exc:  # noqa: BLE001 -- same keeper handling
                session.hub.note("notify", "A task didn't run",
                                 f"{task.get('name')}: {exc}")
