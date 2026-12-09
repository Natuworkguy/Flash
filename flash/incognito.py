"""Incognito chats: a conversation Flash keeps no trace of.

An incognito chat lives only in the running Flash. It is never written
to disk, so Recall, past-chat search, the morning rundown and the
nightly Dream never see it: each of them reads chats from their files.
While it runs, nothing in it teaches Flash anything either: no learning
review after a turn, no rating kept for a dream, no work notes on disk,
and the remember tool says no. It goes when it is deleted, when Flash
stops, or after a day with nothing said in it.

What Flash already knows (memory, the user's profile, the project's
notes) it still reads: incognito is about what the chat leaves behind,
not about Flash forgetting who it is talking to.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Iterable
from typing import Optional

# A day without a message, and an incognito chat is gone.
EXPIRES_AFTER = 24 * 60 * 60

PROMPT = (
    "This chat is incognito. It is not saved, and when it is closed it is "
    "gone. Nothing said in it goes into memory, so do not call remember, "
    "and do not tell the user you will remember something from it. If they "
    "ask you to remember something, say that you can't from an incognito "
    "chat and that they can tell you again in a normal one."
)

REFUSED = (
    "Not remembered: this chat is incognito, so nothing from it goes "
    "into memory. Tell the user they can ask again in a normal chat."
)

_lock = threading.Lock()
# The incognito chats running now, by id.
_chats: set[str] = set()


def mark(chat_id: str, on: bool = True) -> None:
    """Note CHAT_ID as incognito, or no longer."""

    if not chat_id:
        return
    with _lock:
        if on:
            _chats.add(chat_id)
        else:
            _chats.discard(chat_id)


def is_on(chat_id: Optional[str]) -> bool:
    """Whether the chat with this id is incognito."""

    if not chat_id:
        return False
    with _lock:
        return chat_id in _chats


def running_now() -> bool:
    """Whether the work on this thread is an incognito chat's: the chat
    whose turn runs here, as the tools know it."""

    from . import tools  # deferred: tools imports half of Flash

    return is_on(tools.current_owner())


def stale(updated: float, now: Optional[float] = None) -> bool:
    """Whether an incognito chat last changed at UPDATED has had its day."""

    now = time.time() if now is None else now
    return now - float(updated or 0) >= EXPIRES_AFTER


def expired(chats: Iterable, now: Optional[float] = None) -> list[str]:
    """The ids of the incognito chats among CHATS that have had their day."""

    return [
        c.id for c in chats
        if getattr(c, "incognito", False) and stale(c.updated, now)
    ]
