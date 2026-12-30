"""Music: a song by name, played without a browser tab, and stopped by
voice.

YouTube plays in a small player at the foot of Flash's own page: the
song is found by a search, and nothing else opens. In the terminal it
plays through mpv (with yt-dlp), when they are installed. Spotify and
Apple Music play in their own apps on a Mac: Spotify plays the song a web
search finds (nothing to sign in to or set up), and Apple Music plays what
is in the library. Pause, resume, skip and the volume go to whichever is
playing.

Said out loud ("Hey Flash, play some jazz", "pause the music"), it goes to
Flash like anything else, which uses play_music. The page turns the music
down only once it has heard "Hey Flash", so the listening is not touched
until then.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess  # nosec B404
import sys
import tempfile
import time
import unicodedata
from pathlib import Path
from typing import Any, Optional

SERVICES = ("youtube", "spotify", "apple_music", "youtube_music",
            "amazon_music", "pandora", "tidal", "deezer", "soundcloud")
# Services played in your own signed-in web player (or its app), opened at
# the song: none of them has a public way to start a song from outside, so
# it opens on the song where it can, else on its search.
WEB = {
    "youtube_music": ("YouTube Music", "https://music.youtube.com/search?q="),
    "amazon_music": ("Amazon Music", "https://music.amazon.com/search/"),
    "pandora": ("Pandora", "https://www.pandora.com/search/"),
    "tidal": ("Tidal", "https://listen.tidal.com/search?q="),
    "deezer": ("Deezer", "https://www.deezer.com/search/"),
    "soundcloud": ("SoundCloud", "https://soundcloud.com/search?q="),
}
NAMES = {"youtube": "YouTube", "spotify": "Spotify",
         "apple_music": "Apple Music", **{k: v[0] for k, v in WEB.items()}}
ACTIONS = ("play", "pause", "resume", "stop", "next", "volume")
TIMEOUT = 15
_YOUTUBE = re.compile(
    r"(?:youtube\.com/watch\?(?:.*&)?v=|youtu\.be/|youtube\.com/shorts/)"
    r"([\w-]{11})")

# What the terminal plays through, while it does.
_mpv: dict[str, Any] = {"process": None, "socket": "", "title": ""}


class MusicError(Exception):
    """Music that could not be found or played, in words."""


# Finding it -------------------------------------------------------------


def youtube_id(text: str) -> str:
    found = _YOUTUBE.search(str(text or ""))
    return found.group(1) if found else ""


def _simpler(query: str) -> list[str]:
    """QUERY, then the same with less in it: the title and artist without
    the words around them, then the title alone ("X by Y" gives X)."""

    # Letter case never matters to finding a song: "Midnight Movie" and
    # "midnight movie" search the same.
    words = " ".join(str(query or "").split()).casefold()
    out = [words]
    bare = re.sub(r"^(?:play|put on)\s+|\s+(?:song|music video|official "
                  r"video)$", "", words, flags=re.I).strip()
    title, by, _artist = bare.rpartition(" by ")
    for more in (bare, title if by else ""):
        if more and more not in out:
            out.append(more)
    return out


_SEARCH_LIMIT = 10
_VERSIONS = {
    "slow": r"\b(?:slow(?:ed|er)(?:\s+down)?|at half speed)\b",
    "fast": r"\b(?:sped|speed|speeded)\s+up\b",
    "reverb": r"\breverb\b",
}
_VERSION_TAIL = re.compile(
    r"[\s(,\[, -]+(?:super\s+)?(?:" + "|".join(_VERSIONS.values()) +
    r")(?:[\s+&,]+(?:" + "|".join(_VERSIONS.values()) +
    r"))*(?:\s+(?:edit|ver\.?|version))?[\s)\]]*$", re.I)


def _title_words(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).casefold()
    return " ".join(re.findall(r"[^\W_]+", text.replace("’", "").replace(
        "'", ""), re.UNICODE))


def _phrase(phrase: str, words: str) -> bool:
    return bool(phrase) and f" {phrase} " in f" {words} "


def _wanted(query: str) -> tuple[str, str, set[str]]:
    # Search can retry with fewer words, but relevance always uses the
    # original request, including the artist and any requested version.
    bare = re.sub(r"^(?:play|put on)\s+|\s+official (?:music )?video$",
                  "", query.strip(), flags=re.I)
    versions: set[str] = set()

    def without_version(text: str) -> str:
        tail = _VERSION_TAIL.search(text)
        if tail is None:
            return text
        versions.update(key for key, pattern in _VERSIONS.items()
                        if re.search(pattern, tail[0], re.I))
        return text[:tail.start()].strip()

    bare = without_version(bare)
    title, by, artist = bare.casefold().rpartition(" by ")
    if by and title and artist:
        return (
            _title_words(without_version(title)),
            _title_words(artist),
            versions,
        )
    return _title_words(bare), "", versions


def _pick(query: str, candidates) -> Optional[dict]:
    wanted, artist, version = _wanted(query)
    full = f"{wanted} by {artist}" if artist else wanted
    best = None
    best_score = 0
    for video, item in candidates:
        title = str(item.get("title") or "")
        words = _title_words(title)
        if not _phrase(wanted, words):
            continue
        if artist and not (
            _phrase(full, words)
            or any(
                _phrase(artist, _title_words(str(item.get(key) or "")))
                for key in (
                    "title",
                    "artist",
                    "creator",
                    "uploader",
                    "channel",
                    "publisher",
                )
            )
        ):
            continue
        remaining = f" {words} ".replace(f" {wanted} ", " ", 1)
        variants = {key for key, pattern in _VERSIONS.items()
                    if re.search(pattern, remaining)}
        if not version <= variants:
            continue
        # An exact title is strongest; don't prefer an altered version unless
        # requested. Use the source order only for equally relevant matches.
        score = 1 + 2 * (words in (wanted, full)) + (version == variants)
        if score > best_score:
            best_score = score
            best = {"id": video, "title": title,
                    "url": f"https://www.youtube.com/watch?v={video}"}
    return best


def _search_once(query: str, original: str) -> Optional[dict]:
    """One web video search, with candidates checked against ORIGINAL."""

    from ddgs import DDGS

    results = DDGS().videos(f"{query} youtube", max_results=_SEARCH_LIMIT)
    return _pick(original, (
        (video, item) for item in results or []
        if (video := youtube_id(str(item.get("content") or ""))
            or youtube_id(str(item.get("embed_url") or "")))
    ))


def _search_ytdlp(
    query: str, original: str, songs: bool = False
) -> Optional[dict]:
    """YouTube's own search, through yt-dlp, when it is there; with SONGS,
    YouTube Music's search for songs, which finds a song by its title
    better than a search of every video."""

    from urllib.parse import quote

    from . import player

    tool = player.ytdlp()
    if not tool:
        return None
    where = (f"https://music.youtube.com/search?q={quote(query)}#songs"
             if songs else f"ytsearch{_SEARCH_LIMIT}:{query}")
    done = subprocess.run(  # nosec B603 -- the existing search tool
        [*tool, "--flat-playlist", "--playlist-end", str(_SEARCH_LIMIT),
         "--dump-json", where], capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=TIMEOUT * 2, check=False)
    if done.returncode:
        raise MusicError((done.stderr or "").strip().splitlines()[-1]
                         if (done.stderr or "").strip() else
                         "The video search answered nothing")
    candidates = []
    for line in (done.stdout or "").splitlines():
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if isinstance(item, dict) and re.fullmatch(r"[\w-]{11}",
                                                   str(item.get("id") or "")):
            candidates.append((item["id"], item))
    return _pick(original, candidates)


# How many times the web search is tried before YouTube's own: it can say
# "No results found" one minute and find it the next.
TRIES = 2


def find_youtube(query: str) -> dict:
    """The video QUERY names, or a link to one: {id, title, url}. The web's
    video search (twice, a moment apart), then YouTube's own through
    yt-dlp, each with QUERY and then with less in it. Fails only when
    every one of them found nothing, naming what each said."""

    given = youtube_id(query)
    if given:
        return {"id": given, "title": query,
                "url": f"https://www.youtube.com/watch?v={given}"}
    said: list[str] = []
    for words in _simpler(query):
        for attempt in range(TRIES):
            try:
                found = _search_once(words, query)
            except Exception as exc:  # noqa: BLE001 (its own failure)
                found = None
                said.append(str(exc) or type(exc).__name__)
            if found:
                return found
            if attempt + 1 < TRIES:
                time.sleep(0.8)
        for songs in (True, False):
            try:
                found = _search_ytdlp(words, query, songs)
            except (MusicError, OSError, subprocess.SubprocessError) as exc:
                found = None
                said.append(str(exc))
            if found:
                return found
    why = f" ({said[-1]})" if said else ""
    raise MusicError(f"YouTube search found nothing for {query!r}{why}.")


# Saying it ----------------------------------------------------------------

_INTENTS = (
    ("pause", r"\b(pause|stop|halt|mute)\s+(the\s+)?(music|song|track|"
              r"video|playback)\b"),
    ("resume", r"\b(resume|unpause|continue|play)\s+(the\s+)?(music|song|"
               r"track|video|playback)\b"),
    ("next", r"\b(next|skip)\s+(the\s+)?(song|track|one)\b|\bskip\s+(it|"
             r"this)\b"),
    ("louder", r"\b(turn\s+(it|the\s+music)\s+up|louder|volume\s+up)\b"),
    ("quieter", r"\b(turn\s+(it|the\s+music)\s+down|quieter|softer|"
                r"volume\s+down)\b"),
)


def intent(text: str) -> str:
    """What a spoken line asks of the music, or "": "pause", "resume",
    "next", "louder" or "quieter"."""

    said = " ".join(str(text or "").lower().split())
    for name, pattern in _INTENTS:
        if re.search(pattern, said):
            return name
    return ""


# Spotify and Apple Music, on a Mac ------------------------------------------


def _osascript(script: str) -> str:
    try:
        done = subprocess.run(  # nosec B603 B607 -- a fixed program
            ["osascript", "-e", script], capture_output=True, text=True,
            encoding="utf-8", errors="replace",
            timeout=TIMEOUT, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        raise MusicError(f"macOS would not run it: {exc}") from None
    if done.returncode:
        raise MusicError((done.stderr or "").strip().splitlines()[-1]
                         if done.stderr.strip() else "It did not play.")
    return done.stdout.strip()


def _quoted(text: str) -> str:
    return '"' + str(text).replace("\\", "\\\\").replace('"', '\\"') + '"'


def _open(target: str) -> None:
    if sys.platform == "darwin":
        argv = ["open", target]
    elif os.name == "nt":
        argv = ["cmd", "/c", "start", "", target]
    else:
        argv = ["xdg-open", target]
    subprocess.Popen(argv, stdout=subprocess.DEVNULL,  # nosec B603
                     stderr=subprocess.DEVNULL)


_SPOTIFY_TRACK = re.compile(
    r"open\.spotify\.com/(?:intl-[\w-]+/)?track/([A-Za-z0-9]{22})")


def find_spotify(query: str) -> Optional[dict]:
    """The Spotify track QUERY names, found by a web search, so nothing has
    to be signed in or set up: {uri, title}, or None."""

    given = _SPOTIFY_TRACK.search(str(query or ""))
    if given:
        return {"uri": f"spotify:track:{given.group(1)}", "title": query}
    try:
        from ddgs import DDGS

        results = DDGS().text(f"{query} site:open.spotify.com/track",
                              max_results=10)
    except Exception:  # noqa: BLE001 -- the search's own failure
        return None
    for item in results or []:
        found = _SPOTIFY_TRACK.search(str(item.get("href") or ""))
        if found:
            title = str(item.get("title") or query).split(" | ")[0]
            title = title.replace(" - song by ", " by ").replace(
                " - Song by ", " by ")
            return {"uri": f"spotify:track:{found.group(1)}",
                    "title": title.strip() or query}
    return None


def play_spotify(query: str) -> str:
    """QUERY in the Spotify app: the song itself when a search finds it,
    else Spotify's own search for it."""

    from urllib.parse import quote

    from . import player

    track = find_spotify(query)
    if player.app_installed("spotify") is False:
        # No app here: Spotify's web player, signed in as you.
        if track is None:
            _open("https://open.spotify.com/search/" + quote(query, safe=""))
            return (f"Opened Spotify's web player on its search for "
                    f"{query!r}: pick it there.")
        _open("https://open.spotify.com/track/"
              + track["uri"].rsplit(":", 1)[-1])
        return (f"Opened {track['title']} in Spotify's web player: press "
                "play there. The Spotify app isn't on this computer.")
    if track is None:
        _open("spotify:search:" + query.replace(" ", "%20"))
        return f"Opened Spotify's search for {query!r}: pick it there."
    if sys.platform == "darwin":
        _osascript(f'tell application "Spotify" to play track '
                   f'{_quoted(track["uri"])}')
        return f"Playing {track['title']} in Spotify."
    if shutil.which("playerctl"):
        subprocess.run(["playerctl", "-p", "spotify", "open",  # nosec
                        track["uri"]], capture_output=True, check=False,
                       timeout=TIMEOUT)
        return f"Playing {track['title']} in Spotify."
    _open(track["uri"])
    return f"Opened {track['title']} in Spotify: press play there."


def play_apple_music(query: str) -> str:
    from . import media

    with media._music_lock:
        return _play_apple_music(query)


def _play_apple_music(query: str) -> str:
    if sys.platform != "darwin":
        raise MusicError("Apple Music is played on a Mac. Try YouTube.")
    words = _quoted(query)
    said = _osascript(
        'tell application "Music"\n'
        f'set found to (search playlist "Library" for {words})\n'
        'if found is {} then return ""\n'
        'play item 1 of found\n'
        'return (name of item 1 of found) & " by " & '
        '(artist of item 1 of found)\nend tell')
    if not said:
        _open("music://music.apple.com/search?term="
              + query.replace(" ", "+"))
        return (f"{query!r} is not in your Music library: opened Apple "
                "Music's search for it.")
    return f"Playing {said} in Music."


def default_service() -> str:
    """The service a song plays on when none is named: Music in Settings,
    else Apple Music on a Mac and YouTube Music elsewhere."""

    from . import page_prefs

    picked = page_prefs.read().get("music-service", "")
    if picked in SERVICES:
        return picked
    return "apple_music" if sys.platform == "darwin" else "youtube_music"


def play_web(service: str, query: str) -> str:
    """SERVICE's own web player, signed in as you, at QUERY: YouTube Music
    plays the song itself; the others open on their search for it."""

    name, search = WEB[service]
    words = str(query or "").strip()
    if service == "youtube_music":
        try:
            found = find_youtube(words)
        except MusicError as exc:
            # Its own search, signed in, rather than nothing: the song is
            # one press away there.
            from urllib.parse import quote

            _open(search + quote(words, safe=""))
            return (f"Couldn't pick the song by itself ({exc}), so YouTube "
                    f"Music is open at its own search for {words!r}: press "
                    "play on it there.")
        _open(f"https://music.youtube.com/watch?v={found['id']}")
        return f"Playing {found['title']} in YouTube Music."
    from urllib.parse import quote

    tail = quote(words, safe="")
    if service == "pandora":
        tail += "/all"
    _open(search + tail)
    return (f"Opened {name} at {words!r}, signed in as you: press play on "
            "the one you want. Pause, skip and the volume then work from "
            "here.")


# Connecting them ---------------------------------------------------------

# What each service can do, said plainly: none of them lets another
# program play its songs, so they play in their own app or player.
_CAN = {
    "youtube": "Flash plays it itself, anywhere, paired devices included "
               "(with yt-dlp installed).",
    "youtube_music": "Plays the song in your signed-in player in the "
                     "browser, Premium included. On a paired device, Flash "
                     "plays the song from YouTube.",
    "amazon_music": "Has no way for Flash to pick a song: it opens your "
                    "signed-in player on its search.",
    "pandora": "Has no way for Flash to pick a song: it opens your "
               "signed-in player on its search.",
    "tidal": "Has no way for Flash to pick a song: it opens your "
             "signed-in player on its search.",
    "deezer": "Has no way for Flash to pick a song: it opens your "
              "signed-in player on its search.",
    "soundcloud": "Opens your signed-in player on its search.",
}


def services() -> list[dict]:
    """Each music service: {id, name, state, said}. A service whose app
    isn't on this computer says so, and where it plays instead."""

    from . import player

    mac = sys.platform == "darwin"
    to_bot = player.apps_ready() if mac else "needs a Mac"
    out = []
    for service in SERVICES:
        row = {"id": service, "name": NAMES[service], "state": "Ready",
               "said": ""}
        has_app = player.app_installed(service) \
            if service in player.APPS else None
        if service == "apple_music":
            row["said"] = ("Plays in the Music app on this Mac."
                           if mac else "Plays only on a Mac.")
            row["state"] = "Ready" if mac else "Mac only"
        elif service == "spotify":
            if has_app is False:
                row["state"] = "No app"
                row["said"] = ("The Spotify app isn't on this computer, so "
                               "a song opens in Spotify's web player in "
                               "your browser, where you press play.")
            else:
                row["said"] = ("Plays the song in the Spotify app, with "
                               "nothing to sign in to or set up.")
        else:
            row["said"] = _CAN[service]
        if service in player.APPS and mac:
            if has_app is False:
                if service != "spotify":
                    row["said"] += (f" Its Mac app isn't here, so a paired "
                                    f"device can't play {NAMES[service]}.")
                else:
                    row["said"] += " A paired device needs the app."
            elif not to_bot:
                row["said"] += " A paired device plays what its Mac app plays."
            else:
                row["said"] += (" Its Mac app can't reach a paired device "
                                "here: " + to_bot)
        out.append(row)
    return out


# The terminal's player --------------------------------------------------


def terminal_can_play() -> bool:
    return bool(shutil.which("mpv") and shutil.which("yt-dlp"))


def _mpv_say(command: list) -> None:
    path = _mpv["socket"]
    if not path or _mpv["process"] is None or \
            _mpv["process"].poll() is not None:
        raise MusicError("Nothing is playing here.")
    import socket

    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as link:
        link.settimeout(2)
        link.connect(path)
        link.sendall((json.dumps({"command": command}) + "\n").encode())


def terminal_play(found: dict) -> str:
    terminal_stop()
    folder = Path(tempfile.mkdtemp(prefix="flash-music-"))
    sock = str(folder / "mpv.sock")
    _mpv.update(process=subprocess.Popen(  # nosec B603 B607
        ["mpv", "--no-video", "--really-quiet",
         f"--input-ipc-server={sock}", found["url"]],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, start_new_session=True),
        socket=sock, title=found["title"])
    return f"Playing {found['title']}."


def terminal_stop() -> None:
    process = _mpv["process"]
    if process is not None and process.poll() is None:
        process.terminate()
    _mpv.update(process=None, socket="", title="")


def terminal_control(action: str, value: int = 0) -> str:
    if action == "stop":
        terminal_stop()
        return "Stopped."
    if action in ("pause", "resume"):
        _mpv_say(["set_property", "pause", action == "pause"])
        return "Paused." if action == "pause" else "Playing again."
    if action == "volume":
        _mpv_say(["set_property", "volume", max(0, min(100, value))])
        return f"Volume {value}."
    raise MusicError("One song plays at a time here: play another.")


def playing_here() -> bool:
    process = _mpv["process"]
    return process is not None and process.poll() is None


def wait_until_started(seconds: float = 3.0) -> bool:
    """Whether mpv is still going a moment on: it quits at once on a
    link it cannot play."""

    time.sleep(max(0.0, min(seconds, 3.0)))
    return playing_here()
