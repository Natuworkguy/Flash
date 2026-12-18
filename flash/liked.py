"""Songs the user likes, kept so "play Midnight Movie" finds the one they
mean: by its whole name, or the first words of it, or any of its words.

Kept in ~/.flash/liked-songs.json, newest first: title, artist, and the
YouTube id where Flash played it from there.
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path

MOST = 500


def _path() -> Path:
    return Path.home() / ".flash" / "liked-songs.json"


def songs() -> list[dict]:
    try:
        found = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [s for s in found if isinstance(s, dict) and s.get("title")] \
        if isinstance(found, list) else []


def _save(kept: list[dict]) -> None:
    _path().parent.mkdir(parents=True, exist_ok=True)
    _path().write_text(json.dumps(kept[:MOST], indent=1), encoding="utf-8")


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9']+", str(text or "").lower())


SMALL = ("by", "the", "a", "an", "song", "of", "and")


def _key(text: str) -> list[str]:
    """Its words, less the small ones, so "a" and "the" never decide."""

    words = _words(text)
    return [w for w in words if w not in SMALL] or words


def _same(a: dict, b: dict) -> bool:
    return _words(a.get("title")) == _words(b.get("title")) and (
        not a.get("artist") or not b.get("artist") or
        _words(a.get("artist")) == _words(b.get("artist")))


def add(title: str, artist: str = "", video: str = "") -> str:
    title, artist = " ".join(str(title).split()), " ".join(str(artist).split())
    if not title:
        raise ValueError("Name the song to like.")
    song = {"title": title, "artist": artist, "at": int(time.time())}
    if video:
        song["id"] = video
    kept = [s for s in songs() if not _same(s, song)]
    _save([song, *kept])
    return f"Liked {named(song)}."


def remove(name: str) -> str:
    song = match(name)
    if song is None:
        raise ValueError(f"{name!r} isn't in your liked songs.")
    _save([s for s in songs() if not _same(s, song)])
    return f"Took {named(song)} out of your liked songs."


def named(song: dict) -> str:
    return song["title"] + (f" by {song['artist']}" if song.get("artist")
                            else "")


def match(name: str) -> dict | None:
    """The liked song NAME means: its whole name (with or without the
    artist), the first words of it, or words all in its name. The most
    recently liked wins a tie; None when none fits."""

    asked = _key(name)
    if not asked:
        return None
    best, rank = None, 0
    for song in songs():
        title, artist = _key(song["title"]), _key(song.get("artist"))
        whole = title + artist
        if asked in (title, whole):
            score = 4
        elif title[:len(asked)] == asked:
            score = 3
        elif all(w in whole for w in asked) and any(w in title for w in asked):
            score = 2
        else:
            continue
        if score > rank:
            best, rank = song, score
    return best
