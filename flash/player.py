"""Flash's own player: music Flash plays itself, sent where you want it.

What it plays: your own music (a song in the Music app's library that is a
file on this Mac, or one in your music folder), a radio station, a file or
a link, or a song on YouTube when yt-dlp is installed. Flash reads it with
ffmpeg and sends it to one place at a time:

- a paired device that plays music: its own speaker, over your network (a
  stream it fetches from Flash, with a key made for this song alone);
- this computer: through mpv, else on a Mac the Music app, else ffplay;
- AirPlay speakers, on a Mac, through the Music app.

A music app on a Mac (Apple Music, Spotify, and the desktop apps of
other services) plays its own songs, which nobody else can decode; Flash
can still send what that app plays to a paired device, by listening to the app
alone (a process tap, macOS 14.2 or later) and keeping it quiet on the
Mac while it does.

Any paired device whose extension says it plays music ("plays_music" in
its manifest's device) is a place it can go, beside this computer and the
AirPlay speakers this computer reaches: none is built in. "Move it to the
kitchen" carries on from where it was. A device that can't hear while it
plays holds the music when spoken to, and lets it go when the talk is
over; a pause you asked for stays paused.

The player that shows what plays can be turned off, or kept to what Flash
plays itself (FLASH_PLAYER; Settings, Connectors, Music). Then nothing
looks at what other apps play but a request to: music still plays, and
stops when it is asked to.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import secrets
import shutil
import subprocess  # nosec B404
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, Optional

RATE = 24000  # what a paired device plays: 16-bit mono at this rate
OUTPUTS = ("device", "computer", "airplay")
FOLDER = "FLASH_MUSIC_FOLDER"  # where your own music is, else ~/Music
SOUNDS = (".mp3", ".m4a", ".aac", ".flac", ".wav", ".ogg", ".opus", ".aiff")
MOST_FILES = 20000
TIMEOUT = 20
# Music apps whose sound can be sent to a paired device: the service, and its
# app's name in /Applications.
APPS = {"apple_music": "Music", "spotify": "Spotify",
        "amazon_music": "Amazon Music", "tidal": "TIDAL",
        "deezer": "Deezer", "pandora": "Pandora"}
# The ones Flash can pause and play by script; the rest by the media keys.
SCRIPTED = ("apple_music", "spotify")
# What the player shows: every song ("all"), only what Flash plays itself
# ("own"), or nothing, anywhere ("off").
SHOWS_SETTING = "FLASH_PLAYER"
SHOWS = ("all", "own", "off")
# What a Mac calls them, for whoever is told which app plays.
BUNDLES = {"apple_music": "com.apple.Music", "spotify": "com.spotify.client"}

# Set by the web server as it starts: how to signal a device, and the
# paired devices that play music ({id, name, label, desk, seen, ext}).
publish: Optional[Callable[[dict], None]] = None
devices: Optional[Callable[[], list[dict]]] = None
# Whether the computer's own media controls follow the player (Now Playing
# on a Mac): on with Flash's web server.
system_controls = False
# Wakes a sleeping device by its id (each entry of devices says "awake").
wake: Optional[Callable[[str], None]] = None
# How long a sleeping device is given to wake (one in deep sleep checks in
# every few minutes), and how often Flash looks.
WAKE_WAIT = 300
WAKE_EVERY = 2.0

_lock = threading.RLock()
_now: dict[str, Any] = {}


class PlayerError(Exception):
    """Music Flash couldn't find or play itself, in words."""


def ffmpeg() -> str:
    """ffmpeg: the computer's own, else the one Flash's packages bring."""

    found = shutil.which("ffmpeg")
    if found:
        return found
    try:
        import imageio_ffmpeg

        return str(imageio_ffmpeg.get_ffmpeg_exe())
    except Exception:  # noqa: BLE001 -- not installed, or no binary for it
        return ""


def ytdlp() -> list[str]:
    """How to run yt-dlp: the computer's own, else Flash's package; [] when
    neither is there."""

    found = shutil.which("yt-dlp")
    if found:
        return [found]
    import importlib.util

    if importlib.util.find_spec("yt_dlp") is not None:
        return [sys.executable, "-m", "yt_dlp"]
    return []


def ready() -> str:
    """"" when Flash can play music itself, else why not."""

    if ffmpeg():
        return ""
    return ("Flash plays music itself with ffmpeg: install it (brew install "
            "ffmpeg, winget install ffmpeg, or apt install ffmpeg).")


# Finding it ---------------------------------------------------------------


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", str(text or "").lower())


def _osa(script: str) -> str:
    from .music import _osascript

    return _osascript(script)


def _mac_library(query: str) -> Optional[dict]:
    """A song in the Music app's library that is a file on this Mac (one
    bought or added there; songs streamed from Apple Music can't be)."""

    if sys.platform != "darwin":
        return None
    q = '"' + query.replace("\\", "\\\\").replace('"', '\\"') + '"'
    from . import media

    try:
        with media.music_probe():
            said = _osa(
                'tell application "Music"\n'
                f'set found to (search playlist "Library" for {q})\n'
                "repeat with t in found\n"
                "try\n"
                "if class of t is file track then\n"
                "set loc to location of t\n"
                "if loc is not missing value then return (POSIX path of loc) "
                '& tab & (name of t) & " by " & (artist of t)\n'
                "end if\nend try\nend repeat\n"
                'return ""\nend tell')
    except Exception:  # noqa: BLE001 -- no library, no answer
        return None
    path, _, title = said.partition("\t")
    if not path or not Path(path).is_file():
        return None
    return {"title": title or Path(path).stem, "src": path, "live": False}


def music_folder() -> Path:
    given = os.environ.get(FOLDER, "").strip()
    return Path(given).expanduser() if given else Path.home() / "Music"


def _folder(query: str) -> Optional[dict]:
    """The file in your music folder whose name and folders hold every word
    of QUERY, the shortest such name first."""

    want = _words(query)
    root = music_folder()
    if not want or not root.is_dir():
        return None
    best: Optional[Path] = None
    seen = 0
    for folder, _, files in os.walk(root):
        for name in files:
            seen += 1
            if seen > MOST_FILES:
                break
            if not name.lower().endswith(SOUNDS):
                continue
            path = Path(folder) / name
            have = set(_words(str(path.relative_to(root))))
            if all(w in have for w in want) and (
                    best is None or len(path.name) < len(best.name)):
                best = path
    if best is None:
        return None
    return {"title": best.stem, "src": str(best), "live": False}


def _youtube(query: str) -> Optional[dict]:
    """A song on YouTube, its sound's own address through yt-dlp, when
    yt-dlp is installed (as for Flash's terminal player)."""

    tool = ytdlp()
    if not tool:
        return None
    from . import music

    found = music.find_youtube(query)
    # Its sound's address, then what the player shows: the song's name, who
    # made it, how long it is and its cover.
    done = subprocess.run(  # nosec B603 -- yt-dlp, with a link it was given
        [*tool, "-f", "bestaudio", "--no-playlist", "--print", "urls",
         "--print", "%(track,title)s", "--print",
         "%(artist,creator,uploader)s", "--print", "duration", "--print",
         "thumbnail", found["url"]],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=TIMEOUT * 2, check=False)
    lines = (done.stdout or "").strip().splitlines()
    if done.returncode or not lines or not lines[0].startswith("http"):
        raise PlayerError(f"YouTube's sound for {found['title']} could not "
                          "be read.")
    said = [line if line not in ("NA", "None") else "" for line in lines[1:5]]
    said += [""] * (4 - len(said))
    title, artist, length, art = said
    try:
        duration = float(length)
    except ValueError:
        duration = 0.0
    return {"title": title or found["title"], "src": lines[0], "live": False,
            "id": found.get("id", ""), "artist": artist,
            "duration": duration, "art": art if art.startswith("https://")
            else ""}


def _mix(video: str) -> list[str]:
    """The songs YouTube plays after VIDEO (its mix), by id."""

    tool = ytdlp()
    if not tool or not video:
        return []
    done = subprocess.run(  # nosec B603 -- yt-dlp, with the song's own mix
        [*tool, "--flat-playlist", "--print", "id", "--playlist-end", "25",
         f"https://www.youtube.com/watch?v={video}&list=RD{video}"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=TIMEOUT * 2, check=False)
    return [line.strip() for line in (done.stdout or "").splitlines()
            if re.fullmatch(r"[\w-]{11}", line.strip())]


def find(query: str, service: str = "") -> dict:
    """What QUERY names, for Flash to play itself: {title, src, live}."""

    query = str(query or "").strip()
    if not query:
        raise PlayerError("Name the song or station.")
    if service == "radio":
        from . import media

        station = media.find_station(query)
        return {"title": station["name"], "src": station["url"], "live": True}
    path = Path(query).expanduser()
    if path.is_file():
        return {"title": path.stem, "src": str(path), "live": False}
    from . import music

    if re.match(r"https?://", query) and not music.youtube_id(query):
        return {"title": query, "src": query, "live": True}
    if not music.youtube_id(query) and service != "youtube":
        for look in (_mac_library, _folder):
            hit = look(query)
            if hit:
                return hit
    hit = _youtube(query)
    if hit:
        return hit
    raise PlayerError(
        f"Flash found {query!r} in none of your own music ({music_folder()}"
        + (" or the Music app's library" if sys.platform == "darwin" else "")
        + "). Songs from YouTube need yt-dlp, which updating Flash puts in; "
        "or ask for a radio station.")


# A music app's sound ------------------------------------------------------


def app_installed(service: str) -> Optional[bool]:
    """Whether SERVICE's own app is on this computer: True, False, or None
    when Flash can't tell (Windows)."""

    app = APPS.get(service)
    if not app:
        return False
    if sys.platform == "darwin":
        places = [Path("/Applications"), Path("/System/Applications"),
                  Path.home() / "Applications"]
        return any((place / f"{app}.app").exists() for place in places)
    if os.name == "nt":
        return None
    return bool(shutil.which(app.lower().replace(" ", "-")))


def apps_ready() -> str:
    """"" when this Mac can send a music app's sound to a paired device, else
    why not."""

    from . import calltap

    if sys.platform != "darwin":
        return "Sending a music app's sound to a device needs a Mac."
    version = calltap._mac_version()  # pylint: disable=W0212
    if version and version < (14, 2):
        return ("Sending a music app's sound to a device needs macOS 14.2 "
                "or later.")
    if not (calltap._target().exists()  # pylint: disable=W0212
            or shutil.which("swiftc")):
        return ("Sending a music app's sound to a device needs Xcode's "
                "command line tools: xcode-select --install")
    return ""


def app_pids(service: str) -> list[int]:
    """The processes of SERVICE's app, its helpers too (one of them may be
    the one making the sound)."""

    app = APPS.get(service)
    tool = shutil.which("pgrep")
    if not app or not tool:
        return []
    found = subprocess.run(  # nosec B603 -- pgrep, with a fixed name
        [tool, "-f", f"/{app}.app/Contents/"], capture_output=True,
        text=True, encoding="utf-8", errors="replace", timeout=5, check=False)
    return [int(p) for p in found.stdout.split() if p.isdigit()]


def from_app(service: str) -> dict:
    """What SERVICE's app plays, as something to play on a paired device."""

    from .music import NAMES

    if service == ELSEWHERE:
        raise PlayerError("Flash can play, pause and skip what another app "
                          "or a browser tab plays, but can't send its sound "
                          "to a device yet.")
    if service not in APPS:
        raise PlayerError(
            "A paired device can play the sound of Apple Music, Spotify, "
            "Amazon Music, Tidal, Deezer or Pandora's Mac app.")
    why = apps_ready()
    if why:
        raise PlayerError(why)
    if app_installed(service) is False:
        raise PlayerError(f"{NAMES.get(service, service)}'s app isn't on "
                          "this Mac, so Flash can't send it on.")
    if not app_pids(service):
        raise PlayerError(f"{NAMES.get(service, service)} isn't open on "
                          "this Mac.")
    return {"title": f"{NAMES.get(service, service)} on this Mac",
            "src": "app:" + service, "live": True, "app": service}


def app_playing() -> str:
    """The music app playing now on this Mac (one Flash can ask), or ""."""

    if sys.platform != "darwin":
        return ""
    for service in SCRIPTED:
        if not app_pids(service):
            continue
        with contextlib.suppress(Exception):
            app = APPS[service]
            state = _osa(f'if application "{app}" is running then\n'
                         f'tell application "{app}" to return '
                         "player state as text\nend if")
            if state.strip() == "playing":
                return service
    return ""


def _app_say(service: str, verb: str) -> None:
    """Pause or play SERVICE's app ("pause" or "play")."""

    with contextlib.suppress(Exception):
        if service in SCRIPTED:
            _osa(f'tell application "{APPS[service]}" to {verb}')
            return
        from . import computer

        computer.do("pause" if verb == "pause" else "play")


# What Music and Spotify say they play: name, artist, album, length, where
# it is, its state and volume (and Spotify's cover), one line, by tabs.
_TRACK = (
    'tell application "{app}"\nif player state is stopped then return ""\n'
    "set t to current track\nreturn (name of t) & tab & (artist of t) & tab "
    "& (album of t) & tab & ((duration of t{ms}) as text) & tab & "
    "((player position) as text) & tab & (player state as text) & tab & "
    "((sound volume) as text){art}\nend tell")
_tracks: dict[str, tuple] = {}  # service: (read when, the song)
_covers: dict[tuple, str] = {}  # (title, artist): a cover's address
_heard: dict[str, float] = {}  # service: when it was last seen playing
_put_away: dict[str, str] = {}  # service: the paused song closed here
RECENT = 1800  # a paused app's song shows this long after it played


def _on_mac() -> bool:
    return sys.platform == "darwin"


def _number(text: str) -> float:
    try:
        return float(text.strip().replace(",", "."))
    except ValueError:
        return 0.0


def app_track(service: str) -> dict:
    """The song SERVICE's app (Music or Spotify on this Mac) has now:
    title, artist, album, duration, position, paused, volume and art; {}
    when none. The app is asked only when it is open, at most every 2 s."""

    if service not in SCRIPTED or not _on_mac():
        return {}
    at, seen = _tracks.get(service, (0.0, {}))
    if time.monotonic() - at < 2:
        return seen
    seen = {}
    if app_pids(service):
        script = _TRACK.format(
            app=APPS[service], ms=" / 1000" if service == "spotify" else "",
            art=" & tab & (artwork url of t)" if service == "spotify" else "")
        with contextlib.suppress(Exception):
            # A poll that raced a quit must not relaunch the app.
            guarded = (f'if application "{APPS[service]}" is running then\n'
                       + script + '\nend if')
            parts = _osa(guarded).strip("\r\n").split("\t")
            if len(parts) >= 7 and parts[0]:
                art = parts[7].strip() if len(parts) > 7 else ""
                seen = {"title": parts[0], "artist": parts[1],
                        "album": parts[2], "duration": _number(parts[3]),
                        "position": _number(parts[4]),
                        "paused": parts[5].strip() != "playing",
                        "volume": int(_number(parts[6])),
                        "art": art if art.startswith("https://") else ""}
    if seen and not seen["art"]:
        seen["art"] = _cover(seen["title"], seen["artist"])
    if seen and not seen["paused"]:
        _heard[service] = time.monotonic()
    _tracks[service] = (time.monotonic(), seen)
    return seen


def _cover(title: str, artist: str) -> str:
    """A cover for the song from Apple's public search, looked up once, out
    of the way: "" until it is found."""

    key = (title, artist)
    if key in _covers:
        return _covers[key]
    _covers[key] = ""

    def look() -> None:
        import httpx

        with contextlib.suppress(Exception):
            items = httpx.get("https://itunes.apple.com/search", params={
                "term": f"{title} {artist}", "media": "music",
                "entity": "song", "limit": 1}, timeout=8).json().get(
                    "results") or []
            if items:
                _covers[key] = str(items[0].get("artworkUrl100") or "") \
                    .replace("100x100bb", "600x600bb")
        while len(_covers) > 200:
            _covers.pop(next(iter(_covers)))

    threading.Thread(target=look, daemon=True, name="player-cover").start()
    return ""


def _by(service: str = "", name: str = "", ident: str = "") -> dict:
    """Whose song it is, for anything that shows it: Flash itself, or the
    app of SERVICE (or the one NAMEd, IDENT its id on this Mac)."""

    if not service and not name:
        return {"own": True, "player": "Flash", "player_id": ""}
    from .music import NAMES

    return {"own": False, "player": name or NAMES.get(service, service),
            "player_id": ident or BUNDLES.get(service, "")}


def outside() -> dict:
    """A song Music or Spotify plays itself on this Mac, with the fields
    now() has (out "app", app its service), so the page can show and
    control it; {} when none. A paused one shows for a while after it
    played, and not once it is closed here."""

    from .music import NAMES

    found = [(s, t) for s in SCRIPTED if (t := app_track(s))]
    found.sort(key=lambda st: st[1]["paused"])  # what plays first
    for service, t in found:
        if t["paused"] and (
                _put_away.get(service) == t["title"] or
                time.monotonic() - _heard.get(service, -RECENT) > RECENT):
            continue
        if not t["paused"]:
            _put_away.pop(service, None)
        return {"title": t["title"], "app": service, "out": "app",
                **_by(service),
                "where": f"{NAMES.get(service, service)} on this Mac",
                "device": "", "paused": t["paused"], "held": False,
                "waking": "", "starting": False, "live": False,
                "volume": t["volume"], "artist": t["artist"],
                "album": t["album"], "art": t["art"],
                "position": round(min(t["position"], t["duration"] or
                                      t["position"]), 1),
                "duration": t["duration"], "can_seek": t["duration"] > 0,
                "has_next": True, "has_previous": True,
                "at": round(time.time(), 2)}
    return elsewhere()


def shows() -> str:
    """What the player shows, one of SHOWS."""

    found = (os.environ.get(SHOWS_SETTING) or "").strip().lower()
    return found if found in SHOWS else "all"


def outside_shown() -> dict:
    """outside(), for a player to show: {}, with no app looked at, unless
    the player shows other apps' songs."""

    return outside() if shows() == "all" else {}


def news(mine: Optional[dict] = None) -> dict:
    """What a player is told (docs/NOW_PLAYING.md): the song to show, what
    the player shows at all, and, shown or not, whether Flash itself plays
    something ("playing", "paused" or ""). MINE is now(), when it is known."""

    if mine is None:
        mine = now()
    level = shows()
    return {"now": {} if level == "off" else mine or outside_shown(),
            "shows": level,
            "own_state": "" if not mine else
            "paused" if mine.get("paused") else "playing"}


def set_shows(level: str) -> dict:
    """Show LEVEL (one of SHOWS) from now on, told to everyone who shows
    the player. What plays goes on playing."""

    if level not in SHOWS:
        raise PlayerError("The player shows all, own or off.")
    from . import ai

    ai.set_config_var(SHOWS_SETTING, level)
    _announce()
    return news()


# What the Mac's own Now Playing shows when neither scripted app has a
# song: any other app, or a tab in any browser (system_playing.py).
ELSEWHERE = "elsewhere"
_put_away_elsewhere: dict[str, str] = {}


def elsewhere() -> dict:
    """The song another app or a browser tab plays on this Mac, with the
    fields outside() has (app "elsewhere"); {} when none, when it is
    Flash's own, a scripted app's or a video site's, or not on a Mac."""

    if not _on_mac():
        return {}
    from . import playing_site, system_playing

    try:
        t = system_playing.now()
    except Exception:  # noqa: BLE001 -- a look, never a failure
        return {}
    if not t or not t.get("title"):
        return {}
    path = str(t.get("path") or "")
    pid = int(t.get("pid") or 0)
    # Flash's own player shows itself on Now Playing; Music and Spotify
    # are asked themselves above.
    if "flash-now-playing" in path or pid == os.getpid():
        return {}
    if pid and any(pid in app_pids(s) for s in SCRIPTED):
        return {}
    if not playing_site.is_music(t):
        return {}
    paused = not t.get("playing")
    app = str(t.get("app") or "") or "Another app"
    key = str(t.get("bundle") or app)
    if paused and _put_away_elsewhere.get(key) == t["title"]:
        return {}
    if not paused:
        _put_away_elsewhere.pop(key, None)
    duration = float(t.get("duration") or 0)
    art = _cover(t["title"], str(t.get("artist") or ""))
    return {"title": t["title"], "app": ELSEWHERE, "out": "app",
            **_by(name=app, ident=str(t.get("bundle") or "")),
            "where": f"{app} on this Mac", "source": app,
            "device": "", "paused": paused, "held": False,
            "waking": "", "starting": False, "live": False,
            "artist": str(t.get("artist") or ""),
            "album": str(t.get("album") or ""), "art": art,
            "position": round(float(t.get("position") or 0), 1),
            "duration": duration, "can_seek": duration > 0,
            "has_next": True, "has_previous": True,
            "at": round(time.time(), 2)}


def video_elsewhere() -> str:
    """The video a browser tab plays on this Mac, which elsewhere() leaves
    out, as words ("Title in Browser"), or ""."""

    if not _on_mac():
        return ""
    from . import playing_site, system_playing

    with contextlib.suppress(Exception):
        t = system_playing.now()
        if t.get("title") and t.get("playing") and \
                not playing_site.is_music(t):
            return f"{t['title']} in {t.get('app') or 'a browser'}"
    return ""


def _elsewhere_control(shown: dict, action: str, value: Any) -> str:
    from . import system_playing

    where = shown.get("source") or "the other app"
    verb = {"pause": "pause", "resume": "play", "next": "next",
            "previous": "previous", "stop": "pause",
            "seek": "seek"}.get(action)
    if verb is None:
        raise PlayerError(
            "Flash can pause, play, skip and seek what another app or a "
            "browser tab plays, but not set its volume.")
    try:
        system_playing.send(verb, float(value or 0))
    except (OSError, ValueError) as exc:
        raise PlayerError(f"Couldn't reach {where}: {exc}") from None
    if action == "stop":
        _put_away_elsewhere[str(shown.get("source") or "")] = shown["title"]
    if action in ("next", "previous"):
        time.sleep(0.6)  # the tab moves on
        moved = elsewhere()
        return f"Playing {moved.get('title') or 'the next one'} in {where}."
    return {"pause": f"Paused {shown['title']} in {where}.",
            "stop": f"Paused {shown['title']} in {where}.",
            "resume": f"Playing {shown['title']} in {where} again.",
            "seek": f"{shown['title']} from {int(float(value or 0)) // 60}:"
                    f"{int(float(value or 0)) % 60:02d}."}[action]


_APP_VERBS = {"pause": "pause", "resume": "play", "next": "next track",
              "previous": "previous track"}


def app_control(action: str, value: Any = 0) -> str:
    """pause, resume, stop, next, previous, seek (VALUE, seconds) or volume
    (VALUE, 0-100) for the song a music app plays itself (outside())."""

    from .music import NAMES

    shown = outside()
    if not shown:
        raise PlayerError("No music app on this Mac is playing a song.")
    service = shown["app"]
    if service == ELSEWHERE:
        return _elsewhere_control(shown, action, value)
    app, named = APPS[service], NAMES.get(service, service)
    if action in _APP_VERBS:
        _osa(f'tell application "{app}" to {_APP_VERBS[action]}')
    elif action == "stop":
        _osa(f'tell application "{app}" to pause')
        _put_away[service] = shown["title"]
    elif action == "seek":
        _osa(f'tell application "{app}" to set player position to '
             f"{max(0, int(float(value or 0)))}")
    elif action == "volume":
        _osa(f'tell application "{app}" to set sound volume to '
             f"{max(0, min(100, int(float(value or 0))))}")
    else:
        raise PlayerError(f"{named} can't {action}.")
    _tracks.pop(service, None)
    if action in ("next", "previous"):
        time.sleep(0.4)  # the app moves on
        _tracks.pop(service, None)
        now_on = app_track(service)
        return f"Playing {now_on.get('title') or 'the next song'} in {named}."
    return {"pause": f"Paused {shown['title']} in {named}.",
            "stop": f"Paused {shown['title']} in {named}.",
            "resume": f"Playing {shown['title']} in {named} again.",
            "seek": f"{shown['title']} from {int(float(value or 0)) // 60}:"
                    f"{int(float(value or 0)) % 60:02d}.",
            "volume": f"{named}'s volume {int(float(value or 0))}."}[action]


_watching = threading.Event()


def watch_apps() -> None:
    """On a Mac, tell the pages when the song in Music or Spotify changes
    (or a device playing one of them gets a new one): a look every 4 s."""

    if not _on_mac() or _watching.is_set():
        return
    _watching.set()

    def follow() -> None:
        last: Any = None
        while True:
            time.sleep(4)
            with contextlib.suppress(Exception):
                with _lock:
                    mine = _now.get("from_app", "") if playing() else ""
                    busy = bool(_now) and not mine
                if busy:
                    last = None
                    continue
                t = app_track(mine) if mine else outside_shown()
                key = (mine, t.get("title"), t.get("paused"), t.get("app"))
                if last is not None and key != last:
                    _announce(bool(mine))
                last = key

    threading.Thread(target=follow, daemon=True, name="player-apps").start()


def _app_stream(service: str) -> Optional[subprocess.Popen]:
    """The app's sound alone, as a paired device plays it, the app kept quiet
    on the Mac meanwhile; None when it can't be heard."""

    from . import calltap

    pids = app_pids(service)
    if not pids:
        return None
    try:
        helper = calltap.build()
    except calltap.TapError:
        return None
    return subprocess.Popen(  # nosec B603 -- our own helper
        [str(helper), str(RATE), "--only", "--mute", *map(str, pids)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL)


# Where it goes -------------------------------------------------------------


def device_list() -> list[dict]:
    if devices is None:
        return []
    try:
        return list(devices() or [])
    except Exception:  # noqa: BLE001 -- none paired is not a failure
        return []


# Words that mean "the one that plays", whichever it is.
GENERIC = (["robot"], ["the", "robot"], ["bot"], ["device"], ["speaker"])


def find_device(name: str = "", device: str = "") -> dict:
    """The device that plays music NAMEd (its own name, or what its
    extension calls it), or with id DEVICE, else the one on the desk, else
    the one seen most lately."""

    found = device_list()
    if not found:
        raise PlayerError("No paired device plays music: it plays on this "
                          "computer or AirPlay speakers.")
    words = _words(name)
    for r in found:
        if device and r.get("id") == device:
            return r
    if words and words not in GENERIC:
        for r in found:
            if all(w in _words(r.get("name", "")) for w in words):
                return r
        for r in found:
            if all(w in _words(r.get("label", "")) for w in words):
                return r
        raise PlayerError(f"Nothing called {name!r} plays music: "
                          + ", ".join(r.get("name", "?") for r in found)
                          + ".")
    return next((r for r in found if r.get("desk")), None) or max(
        found, key=lambda r: r.get("seen", 0))


def outputs() -> list[dict]:
    """Every place music can be sent: {id, label}."""

    out = [{"id": "", "label": "Where I ask"},
           {"id": "computer", "label": "This computer"}]
    for r in device_list():
        name = r.get("name") or r.get("label") or "Device"
        asleep = r.get("awake") is False
        out.append({"id": f"device:{r.get('id', '')}",
                    "label": f"{name} (Asleep)" if asleep else name,
                    **({"asleep": True} if asleep else {})})
    if sys.platform == "darwin":
        from . import media

        with contextlib.suppress(Exception), media.music_probe():
            names = media.airplay_devices()
            local = set(media.music_devices("computer"))
            bluetooth = set(media.music_devices("Bluetooth device"))
            for name in names:
                if name.lower() != "computer" and name not in local:
                    kind = "Bluetooth" if name in bluetooth else "AirPlay"
                    out.append({"id": f"airplay:{name}",
                                "label": f"{name} ({kind})"})
    return out


def _signal(which: str, **data: Any) -> None:
    if publish is None:
        raise PlayerError("Paired devices are reached through Flash's web "
                          "page, which isn't running.")
    with _lock:
        to = _now.get("device", "")
        ext = _now.get("ext", "")
    publish({"type": "extension-signal", "name": ext, "signal": which,
             "data": data, **({"to": to} if to else {})})


def _base() -> str:
    return os.environ.get("FLASH_WEB_URL", "http://127.0.0.1:7433").rstrip(
        "/")


def stream_path(form: str = "pcm") -> str:
    with _lock:
        return f"/api/music/stream?k={_now.get('key', '')}&as={form}"


# Playing --------------------------------------------------------------------


def _elapsed() -> float:
    with _lock:
        if not _now or _now.get("live"):
            return 0.0
        if _now.get("paused") or _now.get("waiting"):
            # Paused, or not heard yet: it is where it will start.
            return _now.get("offset", 0.0)
        return _now.get("offset", 0.0) + time.monotonic() - _now.get(
            "started", time.monotonic())


def heard(key: str = "", seconds: float = 0.0) -> None:
    """The sound is being heard now, SECONDS into what started at the
    offset (ffmpeg's own count, or the robot's): the clock runs from there,
    so moving it elsewhere carries on from the very spot."""

    with _lock:
        if not _now or (key and key != _now.get("key")) or _now.get("paused"):
            return
        if not key and _now.get("out") != "device":
            return  # only the robot says so without the key
        _now["waiting"] = False
        _now["started"] = time.monotonic() - max(0.0, float(seconds))


def _follow(process: subprocess.Popen, key: str) -> None:
    """ffmpeg's progress as it plays to the speakers: how far it is."""

    def read() -> None:
        with contextlib.suppress(Exception):
            for line in process.stdout:  # type: ignore[union-attr]
                name, _, value = line.decode(errors="ignore").partition("=")
                if name.strip() != "out_time_us":
                    continue
                with contextlib.suppress(ValueError):
                    played = int(value.strip()) / 1e6
                    if played > 0:
                        heard(key, played)

    threading.Thread(target=read, daemon=True, name="player-clock").start()


# Seconds a song is given to die at once (a link that can't be played),
# so the chat says why rather than "Playing".
SETTLE = 1.5

# Why the last song stopped before its end, for the page and the chat.
_failed: dict = {}
LOG = Path.home() / ".flash" / "player.log"


def _spawn(argv: list, **kw: Any) -> subprocess.Popen:
    """The player program, its own words about what went wrong kept in a
    file, so a song that dies says why."""

    err = tempfile.NamedTemporaryFile(
        prefix="flash-player-", suffix=".log", delete=False)
    process = subprocess.Popen(  # nosec B603 -- a player, a found source
        argv, stderr=err, **kw)
    err.close()
    process.flash_err = err.name  # type: ignore[attr-defined]
    return process


def _said(process: subprocess.Popen) -> str:
    """The last thing PROCESS wrote about its trouble, short."""

    path = getattr(process, "flash_err", "")
    text = ""
    with contextlib.suppress(OSError):
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    with contextlib.suppress(OSError):
        Path(path).unlink()
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return lines[-1][:240] if lines else ""


def _note(title: str, why: str) -> None:
    with contextlib.suppress(OSError):
        LOG.parent.mkdir(parents=True, exist_ok=True)
        if LOG.exists() and LOG.stat().st_size > 200_000:
            LOG.write_text("", encoding="utf-8")
        with LOG.open("a", encoding="utf-8") as out:
            out.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {title}: "
                      f"{why}\n")


def _watch(process: subprocess.Popen, key: str) -> None:
    """When the player program ends: at the song's end it is over, before
    it the song died, and the page and chat are told why."""

    def wait() -> None:
        process.wait()
        why = _said(process)
        with _lock:
            if _now.get("app") is not process or _now.get("key") != key:
                return  # stopped or moved on purpose
            length = float(_now.get("duration") or 0)
            ended = process.returncode == 0 or (
                length and _elapsed() >= length - 5)
            title = _now.get("title", "")
            was = dict(_now)
            _now.clear()
            if not ended:
                why = why or f"the player stopped (code {process.returncode})"
                _note(title, why)
                _failed.clear()
                _failed.update(title=title, why=why, at=time.time())
        if ended:
            _ended(was)
        else:
            _announce(True)

    threading.Thread(target=wait, daemon=True, name="player-watch").start()


def failure(since: float = 0.0) -> str:
    """Why the last song stopped before its end, if it did after SINCE
    (seconds since 1970), else ""."""

    with _lock:
        if not _failed or _failed.get("at", 0) < since:
            return ""
        return f"{_failed['title']} stopped: {_failed['why']}"


def stream(key: str, form: str) -> Optional[subprocess.Popen]:
    """ffmpeg reading what plays now as FORM ("pcm" for a paired device, "mp3"
    for the Music app), for the one who holds its KEY; None otherwise."""

    with _lock:
        if not _now or not key or _now.get("paused") or not secrets.\
                compare_digest(key, _now.get("key", "")):
            return None
        # The robot starts from where it was told to (a robot coming back
        # for more carries on from where it got to). The clock waits for
        # the sound to reach it.
        if _now.get("streamed"):
            _now["offset"] = _elapsed()
        _now["streamed"] = True
        _now["waiting"] = True
        src, offset = _now["src"], _now.get("offset", 0.0)
        live = _now.get("live")
    if src.startswith("app:"):
        process = _app_stream(src[4:]) if form == "pcm" else None
        if process is not None:
            with _lock:
                _now.setdefault("procs", []).append(process)
        return process
    tool = ffmpeg()
    if not tool:
        return None
    argv = [tool, "-nostdin", "-loglevel", "error"]
    if re.match(r"https?://", src):
        argv += ["-reconnect", "1", "-reconnect_streamed", "1"]
    if offset > 1 and not live:
        argv += ["-ss", f"{offset:.1f}"]
    argv += ["-i", src, "-vn"]
    if form == "mp3":
        argv += ["-ac", "2", "-ar", "44100", "-b:a", "192k", "-f", "mp3", "-"]
    else:
        argv += ["-ac", "1", "-ar", str(RATE), "-f", "s16le", "-"]
    process = subprocess.Popen(  # nosec B603 -- ffmpeg, with a source found
        argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL)
    with _lock:
        _now.setdefault("procs", []).append(process)
    return process


def flowing(key: str) -> None:
    """The first sound left for the robot: it plays once it has a second
    of it, so the clock starts then (the robot says exactly when, if its
    firmware knows how)."""

    with _lock:
        if _now and key == _now.get("key") and _now.get("waiting"):
            _now["waiting"] = False
            _now["started"] = time.monotonic() + 0.15


def finished(key: str, ran_out: bool) -> None:
    """A stream to a paired device ended: RAN_OUT (the song is over), it is
    done."""

    with _lock:
        if not (ran_out and _now and _now.get("key") == key and
                not _now.get("paused") and _now.get("out") == "device"):
            return
        was = dict(_now)
        # The device still has a little of it to play.
        was["left"] = max(0.0, float(_now.get("duration") or 0) - _elapsed())
        _now.clear()
    _ended(was)  # the next song, or every player puts itself away


def _app_start() -> None:
    """On this computer: mpv, else the Music app on a Mac, else ffplay."""

    src, offset, volume = _now["src"], _elapsed(), _now.get("volume")
    if shutil.which("mpv"):
        folder = Path(tempfile.mkdtemp(prefix="flash-player-"))
        sock = str(folder / "mpv.sock")
        argv = ["mpv", "--no-video", "--msg-level=all=error",
                f"--input-ipc-server={sock}"]
        if offset > 1:
            argv.append(f"--start={offset:.1f}")
        if volume is not None:
            argv.append(f"--volume={volume}")
        _now["app"] = _spawn([*argv, src], stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL,
                             start_new_session=True)
        _now["sock"] = sock
        _watch(_now["app"], _now.get("key", ""))
        return
    if shutil.which("ffplay"):
        argv = ["ffplay", "-nodisp", "-autoexit", "-loglevel", "error"]
        if offset > 1:
            argv += ["-ss", f"{offset:.1f}"]
        if volume is not None:
            argv += ["-volume", str(volume)]
        _now["app"] = _spawn([*argv, src], stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL,
                             start_new_session=True)
        _watch(_now["app"], _now.get("key", ""))
        return
    if sys.platform == "darwin" and ffmpeg():
        # No window and no app: ffmpeg plays to the Mac's own speakers.
        argv = [ffmpeg(), "-nostdin", "-loglevel", "error"]
        if re.match(r"https?://", src):
            argv += ["-reconnect", "1", "-reconnect_streamed", "1"]
        if offset > 1:
            argv += ["-ss", f"{offset:.1f}"]
        argv += ["-i", src, "-vn"]
        if volume is not None:
            argv += ["-af", f"volume={max(0, int(volume)) / 100:.2f}"]
        # Its progress says how far it has played, so the spot is exact.
        argv += ["-progress", "pipe:1", "-nostats", "-f", "audiotoolbox", "-"]
        process = _spawn(argv, stdin=subprocess.DEVNULL,
                         stdout=subprocess.PIPE, start_new_session=True)
        _now["waiting"] = True
        _follow(process, _now.get("key", ""))
        time.sleep(0.4)
        if process.poll() is None:
            _now["app"] = process
            _watch(process, _now.get("key", ""))
            return
        _said(process)
        _now["waiting"] = False
        # This ffmpeg can't play to the speakers: the Music app does.
    if sys.platform == "darwin":
        if _now.get("avoid_music_app"):
            raise PlayerError("Local playback unavailable; use YouTube Music.")
        _music_app(["Computer"])
        return
    raise PlayerError("This computer plays it through mpv or ffplay: "
                      "install mpv (brew install mpv, winget install mpv, "
                      "or apt install mpv).")


def _music_app(speakers: list[str]) -> None:
    from . import media

    with media._music_lock:
        owned = media.music_running() is False
        try:
            media.set_airplay(speakers)
            media.mac_play_stream(_base() + stream_path("mp3"), _now["title"])
        except Exception:
            if owned:
                media.quit_idle_music()
            raise
        _now["music_app"] = True
        _now["music_app_owned"] = owned
        if _now.get("volume") is not None:
            with contextlib.suppress(Exception):
                _osa(f'tell application "Music" to set sound volume to '
                     f'{int(_now["volume"])}')
        _name_stream(_now.get("key", ""), _now["title"],
                     _now.get("artist", ""), _now.get("art", ""))


def _quoted(text: str) -> str:
    return '"' + str(text).replace("\\", "\\\\").replace('"', '\\"') + '"'


def _name_stream(key: str, title: str, artist: str, art: str) -> None:
    """The Music app names a stream by its address, and AirPlay speakers
    and TVs show that: give the track the song's name, artist and cover
    once it plays."""

    def name() -> None:
        time.sleep(1.5)  # the stream is a track by then
        with _lock:
            if _now.get("key") != key:
                return
        sets = [f"set name of t to {_quoted(title)}"]
        if artist:
            sets.append(f"set artist of t to {_quoted(artist)}")
        cover = ""
        if art.startswith("https://"):
            with contextlib.suppress(Exception):
                import httpx

                got = httpx.get(art, timeout=8, follow_redirects=True)
                if got.status_code == 200 and got.content:
                    fd, cover = tempfile.mkstemp(prefix="flash-cover-",
                                                 suffix=".jpg")
                    with os.fdopen(fd, "wb") as out:
                        out.write(got.content)
        if cover:
            sets.append(f"set data of artwork 1 of t to (read (POSIX file "
                        f"{_quoted(cover)}) as picture)")
        script = 'tell application "Music"\nset t to current track\n' + \
            "".join(f"try\n{line}\nend try\n" for line in sets) + \
            "end tell"
        from . import media

        with _lock, media._music_lock, contextlib.suppress(Exception):
            # Cover lookup can outlive the song: don't reopen Music after it
            # was stopped, or rename a different song.
            if _now.get("key") == key and _now.get("music_app") and \
                    media.music_running() is True:
                _osa(script)
        if cover:
            with contextlib.suppress(OSError):
                os.remove(cover)

    threading.Thread(target=name, daemon=True, name="player-name").start()


def _start() -> None:
    """Send what plays now to where it goes, from where it was."""

    _now["key"] = secrets.token_urlsafe(24)
    _now["started"] = time.monotonic()
    _now["paused"] = False
    _now["held"] = False
    _now["waiting"] = False
    _now.pop("streamed", None)
    out = _now["out"]
    if _now.get("from_app"):
        _app_say(_now["from_app"], "play")
    if out == "device":
        _now["waiting"] = True  # until the robot has the sound
        data: dict[str, Any] = {"path": stream_path("pcm"), "rate": RATE,
                                "title": _now["title"],
                                "artist": _now.get("artist", ""),
                                "position": round(_now.get("offset", 0.0), 1),
                                "duration": float(_now.get("duration") or 0),
                                "next": bool(_now.get("id")),
                                "seek": not _now.get("live") and bool(
                                    _now.get("duration"))}
        if _now.get("volume") is not None:
            data["volume"] = _now["volume"]
        _signal("music", **data)
    elif out == "airplay":
        _music_app(_now.get("speakers") or ["Computer"])
    else:
        _app_start()


def _halt() -> None:
    """Stop the sound wherever it is, keeping what plays."""

    for process in _now.pop("procs", []):
        with contextlib.suppress(Exception):
            process.kill()
    app = _now.pop("app", None)
    if app is not None and app.poll() is None:
        with contextlib.suppress(Exception):
            app.terminate()
    _now.pop("sock", None)
    if _now.pop("music_app", False):
        from . import media

        owned = _now.pop("music_app_owned", False)
        with media._music_lock, contextlib.suppress(Exception):
            # If Music was closed manually, stopping must not reopen it.
            if media.music_running() is True:
                _osa('tell application "Music" to stop')
                if owned:
                    media.quit_idle_music()
    if _now.get("out") == "device":
        with contextlib.suppress(PlayerError):
            _signal("music-stop")


def _where() -> str:
    out = _now.get("out")
    if out == "device":
        return _now.get("device_name") or "the device"
    if out == "airplay":
        return ", ".join(_now.get("speakers") or ["AirPlay"])
    return "this computer"


def _aim(out: str, device: str = "", speakers: Optional[list] = None) -> None:
    if out not in OUTPUTS:
        raise PlayerError("It plays on this computer, AirPlay speakers, or "
                          "a paired device that plays music.")
    if _now.get("from_app") and out != "device":
        raise PlayerError("A music app plays on this Mac and its speakers "
                          "itself: Flash sends it on only to a paired "
                          "device.")
    _now["out"] = out
    if out == "device":
        found = (find_device(device=device[3:]) if device.startswith("id:")
                 else find_device(name=device))
        _now["device"] = found.get("id", "")
        _now["ext"] = found.get("ext", "")
        _now["device_name"] = found.get("name") or found.get("label") or \
            "the device"
    elif out == "airplay":
        if sys.platform != "darwin":
            raise PlayerError("AirPlay speakers are played to from a Mac.")
        _now["speakers"] = list(speakers or [])
    # Each place keeps its own volume: right on one can be loud on another.
    saved = _volumes().get(_place_key())
    if isinstance(saved, int):
        _now["volume"] = saved
    else:
        _now.pop("volume", None)  # the place's own level until one is set


def _place_key() -> str:
    out = _now.get("out", "")
    if out == "device":
        return "device:" + str(_now.get("device") or "")
    if out == "airplay":
        return "airplay:" + ",".join(sorted(_now.get("speakers") or []))
    return out


def _volumes_path() -> Path:
    return Path.home() / ".flash" / "volumes.json"


def _volumes() -> dict:
    try:
        found = json.loads(_volumes_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def _keep_volume(level: int) -> None:
    kept = _volumes()
    kept[_place_key()] = level
    with contextlib.suppress(OSError):
        _volumes_path().parent.mkdir(parents=True, exist_ok=True)
        _volumes_path().write_text(json.dumps(kept), encoding="utf-8")


def _asleep(out: str, device: str) -> Optional[dict]:
    """The device OUT and DEVICE name, when it sleeps and can be woken."""

    if out != "device" or wake is None:
        return None
    found = (find_device(device=device[3:]) if device.startswith("id:")
             else find_device(name=device))
    return found if found.get("awake") is False else None


def _wake_then_move(found: dict) -> str:
    """Wake the sleeping device FOUND, and move what plays there once it
    answers; meanwhile it plays where it is."""

    name = found.get("name") or found.get("label") or "the device"
    ident = found.get("id", "")
    with _lock:
        _now["waking"] = name
    try:
        wake(ident)  # type: ignore[misc]
    except Exception as exc:  # said, not raised
        with _lock:
            _now.pop("waking", None)
        raise PlayerError(f"{name} couldn't be woken: {exc}") from exc

    def wait() -> None:
        ends = time.monotonic() + WAKE_WAIT
        while time.monotonic() < ends:
            time.sleep(WAKE_EVERY)
            with _lock:
                if _now.get("waking") != name:
                    return  # stopped, or sent somewhere else meanwhile
            if any(r.get("id") == ident and r.get("awake")
                   for r in device_list()):
                with _lock:
                    _now.pop("waking", None)
                try:
                    move("device", f"id:{ident}")
                except PlayerError as exc:
                    _tell(f"{name} woke, but the music couldn't move there: "
                          f"{exc}")
                return
        with _lock:
            if _now.get("waking") != name:
                return
            _now.pop("waking", None)
        _tell(f"{name} didn't wake up, so it keeps playing on {_where()}. "
              "It may be off, or out of reach of Wi-Fi.")

    threading.Thread(target=wait, daemon=True, name="player-wake").start()
    _announce()
    return f"Waking {name}: the music moves there once it answers."


def _tell(why: str) -> None:
    _note(_now.get("title", ""), why)
    if publish is not None:
        with contextlib.suppress(Exception):
            publish({"type": "now-playing", **news(), "error": why})


def play(found: dict, out: str, device: str = "",
         speakers: Optional[list] = None) -> str:
    """Play FOUND (find()) on OUT: "device" (DEVICE names it, or
    "id:..."), "computer", or "airplay" (to SPEAKERS). A device asleep is
    woken, and it plays here until it answers."""

    sleeping = _asleep(out, device)
    if sleeping is not None:
        said = play(found, "computer")
        return said + " " + _wake_then_move(sleeping)
    why = ready()
    if why and out != "computer":
        raise PlayerError(why)
    with _lock:
        if _now:
            _halt()
        volume = _now.get("volume")
        _now.clear()
        _now.update(title=found["title"], src=found["src"],
                    live=bool(found.get("live")), offset=0.0)
        _now.update({k: found[k] for k in SHOWN if found.get(k)})
        if found.get("avoid_music_app"):
            _now["avoid_music_app"] = True
        if found.get("app"):
            _now["from_app"] = found["app"]
        if volume is not None:
            _now["volume"] = volume
        try:
            _aim(out, device, speakers)
            _start()
        except Exception:
            _now.clear()
            raise
        said = f"Playing {found['title']} on {_where()}."
        began, app = time.time(), _now.get("app")
    _announce()
    if app is not None:
        # A song that can't be played dies at once: say why, not "Playing".
        for _ in range(int(SETTLE * 10)):
            time.sleep(0.1)
            if app.poll() is not None:
                break
        for _ in range(20):  # its watch, to say why
            with _lock:
                if app.poll() is None or _now.get("app") is not app:
                    break
            time.sleep(0.05)
        why = failure(began)
        if why:
            raise PlayerError(why)
    return said


def playing() -> bool:
    with _lock:
        if not _now:
            return False
        app = _now.get("app")
        if app is not None and not _now.get("paused") and \
                app.poll() is not None:
            if not hasattr(app, "flash_err"):
                _now.clear()  # it played to its end
            return False  # (its watch says whether it ended or died)
        length = float(_now.get("duration") or 0)
        if app is None and length and not _now.get("paused") and \
                _elapsed() > length + 3:
            _halt()
            was = dict(_now)
            _now.clear()  # played to its end elsewhere (on a paired device)
            _ended(was, tell=False)
            return False
        return True


def now() -> dict:
    """What Flash plays itself now, or {} (fields in docs/NOW_PLAYING.md)."""

    if not playing():
        return {}
    with _lock:
        song = app_track(_now["from_app"]) if _now.get("from_app") else {}
        if song:
            # An app's sound on a device: the song the app says it plays.
            return {"title": song["title"], "where": _where(),
                    **_by(_now["from_app"]),
                    "out": _now.get("out", ""),
                    "device": _now.get("device", ""),
                    "paused": bool(_now.get("paused")) or song["paused"],
                    "held": bool(_now.get("held")), "waking": "",
                    "starting": False, "live": False,
                    "volume": int(_now.get("volume", 70)),
                    "artist": song["artist"], "art": song["art"],
                    "position": round(song["position"], 1),
                    "duration": song["duration"], "can_seek": False,
                    "has_next": True, "has_previous": True,
                    "at": round(time.time(), 2)}
        length = float(_now.get("duration") or 0)
        live = bool(_now.get("live"))
        return {"title": _now.get("title", ""), "where": _where(),
                **_by(_now.get("from_app", "")),
                "out": _now.get("out", ""),
                "device": _now.get("device", ""),
                "paused": bool(_now.get("paused")),
                "held": bool(_now.get("held")),
                # A device asked for, being woken to take it.
                "waking": _now.get("waking", ""),
                # Started, but no sound heard yet.
                "starting": bool(_now.get("waiting")) and
                not _now.get("paused"),
                "live": live,
                "volume": int(_now.get("volume", 70)),
                "artist": _now.get("artist", ""),
                "art": _now.get("art", ""),
                "position": round(min(_elapsed(), length) if length
                                  else _elapsed(), 1),
                "duration": length,
                "can_seek": not live and length > 0 and
                not _now.get("from_app"),
                "has_next": bool(_now.get("id")) and not live,
                "has_previous": not live,
                # When POSITION was true (seconds since 1970), to count on.
                "at": round(time.time(), 2)}


def can_play_here() -> str:
    """"" when Flash can play a YouTube song itself on this computer, with
    no window, else why not."""

    if not ytdlp():
        return "yt-dlp isn't installed: updating Flash puts it in."
    if not ffmpeg():
        return ready()
    if shutil.which("mpv") or shutil.which("ffplay") or \
            sys.platform == "darwin":
        return ""
    return "This computer plays it through mpv or ffplay."


def playing_id() -> str:
    """The YouTube id of what Flash plays itself, or "" when it has none."""

    with _lock:
        return str(_now.get("id") or "") if playing() else ""


def volume() -> int:
    """The volume Flash plays at itself, 0-100 (70 until one is set)."""

    with _lock:
        return int(_now.get("volume", 70))


def move(out: str, device: str = "", speakers: Optional[list] = None) -> str:
    """Carry on with what plays, on OUT, from where it was."""

    with _lock:
        if not playing():
            raise PlayerError("Flash isn't playing anything itself.")
        _now.pop("waking", None)  # sent here instead
        sleeping = _asleep(out, device)
        if sleeping is not None:
            return _wake_then_move(sleeping)
        offset = _elapsed()
        if _now.get("from_app") and out != "device":
            # Back to the Mac: the app plays there itself again.
            title = _now["title"]
            _halt()
            _now.clear()
            return f"{title} plays on this Mac's own speakers again."
        _halt()
        _now["offset"] = offset
        _aim(out, device, speakers)
        if not _now.get("paused"):
            _start()
        said = f"{_now['title']} is playing on {_where()} now."
    _announce(True)
    return said


def control(action: str, value: Any = 0) -> str:
    """pause, resume, stop, previous, next, seek (VALUE, seconds) or volume
    (VALUE, 0-100) for what Flash plays itself; "hold" and "release" for a
    robot that was spoken to. Everyone showing it hears what changed."""

    with _lock:
        service = _now.get("from_app", "") if playing() else ""
    if action in ("next", "previous") and service in SCRIPTED:
        from .music import NAMES

        _osa(f'tell application "{APPS[service]}" to {_APP_VERBS[action]}')
        _tracks.pop(service, None)
        time.sleep(0.4)
        _tracks.pop(service, None)
        _announce(True)
        return f"Skipped in {NAMES.get(service, service)}."
    if action == "next":
        return next_song()
    was_device = _now.get("out") == "device"
    said = _control(action, value)
    _announce(was_device)
    return said


def _announce(to_device: bool = False) -> None:
    """What plays now, to every page and paired app ("now-playing"), and to
    the robot it plays on, for its screen ("music-state")."""

    if publish is None:
        return
    shown = now()
    if system_controls and sys.platform == "darwin":
        from . import nowplaying

        with contextlib.suppress(Exception):
            nowplaying.show(shown)  # Control Center, and the media keys
    told: dict[str, Any] = {"type": "now-playing", **news(shown)}
    if not shown:
        why = failure(time.time() - 3)
        if why:
            told["error"] = why
    with contextlib.suppress(Exception):
        publish(told)
    if to_device or shown.get("out") == "device":
        # Played elsewhere now (or stopped): the robot puts its player away.
        mine = shown if shown.get("out") == "device" else {}
        with contextlib.suppress(PlayerError):
            _signal("music-state", **_for_device(mine))


def _for_device(shown: dict) -> dict:
    """What the robot's screen shows of SHOWN: short names, no addresses."""

    return {"title": shown.get("title", ""), "artist": shown.get("artist", ""),
            "position": shown.get("position", 0),
            "duration": shown.get("duration", 0),
            "paused": shown.get("paused", False),
            "volume": shown.get("volume", 70),
            "next": shown.get("has_next", False),
            "seek": shown.get("can_seek", False)}


def _control(action: str, value: Any = 0) -> str:
    with _lock:
        if not playing():
            raise PlayerError("Flash isn't playing anything itself.")
        if action in ("pause", "hold"):
            if _now.get("paused"):
                if action == "pause":
                    _now["held"] = False  # yours now: it stays paused
                return "Paused."
            _now["offset"] = _elapsed()
            _halt()
            if _now.get("from_app"):
                _app_say(_now["from_app"], "pause")
            _now["paused"] = True
            _now["held"] = action == "hold"
            return "Paused."
        if action in ("resume", "release"):
            if not _now.get("paused"):
                return f"{_now['title']} is playing on {_where()}."
            if action == "release" and not _now.get("held"):
                return "Paused, as you asked."
            _start()
            return f"Playing {_now['title']} on {_where()} again."
        if action == "stop":
            _halt()
            if _now.get("from_app"):
                _app_say(_now["from_app"], "pause")
            _now.clear()
            return "Stopped."
        if action == "volume":
            level = max(0, min(100, int(value or 0)))
            _now["volume"] = level
            _keep_volume(level)
            if _now.get("paused"):
                return f"Volume {level}."
            if _now.get("out") == "device":
                _signal("music-volume", volume=level)
            elif _now.get("music_app"):
                _osa(f'tell application "Music" to set sound volume to '
                     f"{level}")
            elif _now.get("sock"):
                from . import music

                saved = dict(music._mpv)
                music._mpv.update(process=_now["app"], socket=_now["sock"])
                try:
                    music._mpv_say(["set_property", "volume", level])
                finally:
                    music._mpv.update(saved)
            elif _now.get("out") == "computer" and not _now.get("live"):
                # ffplay and ffmpeg take it from the start: again, from here.
                _now["offset"] = _elapsed()
                _halt()
                _start()
            return f"Volume {level}."
        if action in ("previous", "seek"):
            if _now.get("live"):
                return "A station plays live: there is no start to go to."
            if action == "previous" and _elapsed() < 4 and _history:
                return _switch(_history.pop(), remember=False)
            length = float(_now.get("duration") or 0)
            to = 0.0 if action == "previous" else max(0.0, float(value or 0))
            if length:
                to = min(to, max(0.0, length - 1))
            _halt()
            _now["offset"] = to
            if not _now.get("paused"):
                _start()
            if action == "previous":
                return f"{_now['title']} from the start."
            return f"{_now['title']} from {int(to) // 60}:{int(to) % 60:02d}."
        raise PlayerError("One song plays at a time: play another.")


# What a song brings that the player shows, kept while it plays.
SHOWN = ("id", "artist", "duration", "art", "mix")
# The songs played before this one (by previous and next), newest last.
_history: list[dict] = []
# Kept about where it plays, from one song to the next.
_PLACE = ("out", "device", "ext", "device_name", "speakers", "volume",
          "avoid_music_app")


def next_song() -> str:
    """The song YouTube plays after this one (its mix), in the same place.
    Looked up without holding the player, so it answers meanwhile."""

    with _lock:
        if not playing():
            raise PlayerError("Flash isn't playing anything itself.")
        if not _now.get("id") or _now.get("live"):
            raise PlayerError("One song plays at a time: play another.")
        was = dict(_now)
        video = was["id"]
    found = _following(was)
    with _lock:
        if not playing() or _now.get("id") != video:
            return "Something else is playing now."
        said = _switch(found)
    _announce()
    return said


def _following(was: dict) -> dict:
    """The song YouTube plays after WAS (its mix), not one heard lately."""

    video = was.get("id", "")
    with _lock:
        heard = {f.get("id") for f in _history} | {video}
    mix = list(was.get("mix") or []) or _mix(video)
    after = [v for v in mix if v not in heard]
    if not after:
        raise PlayerError("YouTube has nothing more after this one.")
    found = _youtube(f"https://www.youtube.com/watch?v={after[0]}")
    found["mix"] = mix
    return found


# What happens when a song plays to its end: "next" (the default), "loop"
# or "stop", as Settings say ("music-after").
AFTER = ("next", "loop", "stop")


def after_song() -> str:
    from . import page_prefs

    with contextlib.suppress(Exception):
        how = page_prefs.read().get("music-after", "")
        if how in AFTER:
            return how
    return "next"


def _ended(was: dict, tell: bool = True) -> None:
    """WAS played to its end: the next song in the same place, the same
    one again, or nothing (and every player puts itself away). The page and
    the device hear only of the next song, so nothing flickers away."""

    how = after_song()
    if how == "next" and not was.get("id"):
        how = "stop"  # a file or a station: nothing comes after
    if how == "stop" or was.get("live") or was.get("from_app"):
        if tell:
            _announce(True)
        return

    def carry_on() -> None:
        begun = time.monotonic()
        try:
            found = ({k: was[k] for k in ("title", "src", *SHOWN) if k in was}
                     if how == "loop" else _following(was))
        except Exception:  # noqa: BLE001 (nothing more: it ends)
            found = {}
        wait = min(15.0, float(was.get("left") or 0)) - (
            time.monotonic() - begun)
        if found and wait > 0:
            time.sleep(wait)
        with _lock:
            if found and not _now:  # nothing else asked for meanwhile
                if how == "next":
                    _history.append({k: was.get(k) for k in (
                        "title", "src", "live", *SHOWN)
                        if was.get(k) is not None})
                    del _history[:-20]
                _now.update({k: was[k] for k in _PLACE if k in was})
                _now.update(title=found["title"], src=found["src"],
                            live=False, offset=0.0)
                _now.update({k: found[k] for k in SHOWN if found.get(k)})
                try:
                    _start()
                except Exception:  # noqa: BLE001 (it ends here)
                    _now.clear()
        _announce(True)

    threading.Thread(target=carry_on, daemon=True,
                     name="player-after").start()


def _switch(found: dict, remember: bool = True) -> str:
    """Another song in place of this one, in the same place."""

    with _lock:
        if remember:
            _history.append({k: _now.get(k) for k in (
                "title", "src", "live", *SHOWN) if _now.get(k) is not None})
            del _history[:-20]
        place = {k: _now[k] for k in _PLACE if k in _now}
        _halt()
        _now.clear()
        _now.update(place)
        _now.update(title=found["title"], src=found["src"],
                    live=bool(found.get("live")), offset=0.0)
        _now.update({k: found[k] for k in SHOWN if found.get(k)})
        _start()
        return f"Playing {found['title']} on {_where()}."
