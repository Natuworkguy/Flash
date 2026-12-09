"""Tests for incognito chats' bookkeeping (flash/incognito.py)."""

import time
from types import SimpleNamespace

from flash import incognito, tools


def test_marked_chats_are_known_until_unmarked():
    incognito.mark("abc123")
    assert incognito.is_on("abc123")
    incognito.mark("abc123", False)
    assert not incognito.is_on("abc123")
    assert not incognito.is_on("") and not incognito.is_on(None)


def test_running_now_follows_the_chat_on_this_thread():
    incognito.mark("quiet1")
    try:
        with tools.running_as("quiet1"):
            assert incognito.running_now()
        with tools.running_as("loud1"):
            assert not incognito.running_now()
        assert not incognito.running_now()
    finally:
        incognito.mark("quiet1", False)


def test_remember_refuses_inside_an_incognito_chat():
    incognito.mark("quiet2")
    try:
        with tools.running_as("quiet2"):
            said = tools.remember("Likes tea.")
    finally:
        incognito.mark("quiet2", False)
    assert said == incognito.REFUSED


def test_only_incognito_chats_past_a_day_expire():
    now = time.time()
    day = incognito.EXPIRES_AFTER
    chats = [
        SimpleNamespace(id="a", incognito=True, updated=now - day - 1),
        SimpleNamespace(id="b", incognito=True, updated=now - 60),
        SimpleNamespace(id="c", incognito=False, updated=now - day - 1),
    ]
    assert incognito.expired(chats, now) == ["a"]
    assert incognito.stale(now - day, now)
    assert not incognito.stale(now - day + 1, now)
