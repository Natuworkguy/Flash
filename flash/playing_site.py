"""Whether what plays in a browser on this Mac is music, or a video that
only shows on Now Playing like any song.

The Mac's Now Playing names the browser, never the site: an ordinary video
and a song look the same there. So the browser is asked for its tabs, by
script, and the tab that carries the title says which site plays. macOS asks
the person once, for each browser, whether Flash may.

A browser that can't be asked (it takes no scripts, or the person said no)
leaves one thing to go by: a song names its album there, a video doesn't.
"""

from __future__ import annotations

import json
import re
import subprocess  # nosec B404
import threading
import time
from typing import Any, Optional
from urllib.parse import urlsplit

# Sites whose tabs are videos, and the music players on the same domain.
VIDEO_SITES = ("youtube.com", "youtu.be")
MUSIC_HOSTS = ("music.youtube.com",)
# Their web apps, kept in the Dock, go by the site's name.
VIDEO_APPS = ("youtube",)

# The first look at a title is waited for this long, so a video doesn't
# show for a moment first; macOS's question can take much longer.
WAIT = 1.5
ASK_SECONDS = 120
# How long an answer holds: the tabs read, not read, or nobody answered
# macOS's question (asking again at once would only bring it back).
KEEP_READ, KEEP_UNREAD, KEEP_UNANSWERED = 600.0, 60.0, 3600.0
MOST = 100

# Prints {"browser": can the app open web pages, "tabs": [[address, title]]
# or null when it doesn't say}. Only a browser that is open is asked. Some
# call a tab's title its name, the others its title.
_TABS_JS = """
ObjC.import("AppKit");
function run(argv) {
  const id = argv[0], page = $.NSURL.URLWithString("https://example.com");
  const space = $.NSWorkspace.sharedWorkspace;
  const apps = ObjC.unwrap(space.URLsForApplicationsToOpenURL(page)) || [];
  const browser = apps.some((one) => {
    const bundle = $.NSBundle.bundleWithURL(one);
    return !bundle.isNil() && ObjC.unwrap(bundle.bundleIdentifier) === id;
  });
  let tabs = null;
  if (browser) {
    try {
      const app = Application(id);
      if (app.running()) {
        const read = [];
        app.windows().forEach((w) => {
          let links, names;
          // A window with no tabs (its settings) has nothing to say.
          try { links = w.tabs.url(); } catch (e) { return; }
          try { names = w.tabs.name(); } catch (e) { names = w.tabs.title(); }
          (links || []).forEach((link, t) =>
            read.push([String(link || ""), String(names[t] || "")]));
        });
        tabs = read.length ? read : null;
      }
    } catch (e) { tabs = null; }
  }
  return JSON.stringify({browser, tabs});
}
"""

_lock = threading.Lock()
_looks: dict[tuple, dict] = {}  # what plays: {"music", "until"}
_asking: dict[str, threading.Event] = {}  # the apps being asked now
_quiet: dict[str, float] = {}  # when one that nobody let Flash ask may be


def kind(address: str) -> str:
    """ "music", "video" or "other": what the site at ADDRESS plays."""

    try:
        host = (urlsplit(address).hostname or "").lower()
    except ValueError:
        return "other"
    if host in MUSIC_HOSTS:
        return "music"
    if any(host == s or host.endswith("." + s) for s in VIDEO_SITES):
        return "video"
    return "other"


def _plain(text: Any) -> str:
    return " ".join(str(text or "").casefold().split())


def judge(title: str, album: str, tabs: Optional[list]) -> bool:
    """Whether TITLE, which a browser plays, is music, by its TABS
    ([address, title] each; None when they can't be read) and by whether it
    names an ALBUM where they don't settle it."""

    named = bool(_plain(album))
    if tabs is None:
        return named
    wanted = re.compile(r"(?<!\w)" + re.escape(_plain(title)) + r"(?!\w)")
    sites = [(kind(link), bool(wanted.search(_plain(name))))
             for link, name in tabs]
    playing = {site for site, carries in sites if carries}
    if playing:
        if "video" not in playing:
            return True
        return named if len(playing) > 1 else False
    # No tab carries the title: a music player whose tab says only its own
    # name, a video playing small on another page, or one inside a page.
    there = {site for site, _ in sites}
    return named or ("music" in there and "video" not in there)


def _look(bundle: str) -> dict:
    done = subprocess.run(  # nosec B603 B607 -- our own script
        ["osascript", "-l", "JavaScript", "-e", _TABS_JS, bundle],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=ASK_SECONDS, check=False, stdin=subprocess.DEVNULL)
    said = json.loads(done.stdout.strip() or "null")
    if done.returncode or not isinstance(said, dict):
        raise OSError((done.stderr.strip() or "no answer")[-200:])
    return said


def _settle(key: tuple, asking: threading.Event) -> None:
    """Keep what the tabs of the app say of the title that KEY holds."""

    bundle, title, _artist, album = key
    music, keep = bool(_plain(album)), KEEP_UNREAD
    try:
        said = _look(bundle)
        tabs = said.get("tabs")
        music = not said.get("browser") or judge(title, album, tabs)
        if tabs is not None or not said.get("browser"):
            keep = KEEP_READ
    except subprocess.TimeoutExpired:
        with _lock:
            _quiet[bundle] = time.monotonic() + KEEP_UNANSWERED
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    with _lock:
        _looks[key] = {"music": music, "until": time.monotonic() + keep}
        while len(_looks) > MOST:
            _looks.pop(next(iter(_looks)))
        _asking.pop(bundle, None)
    asking.set()


def is_music(playing: dict) -> bool:
    """Whether what PLAYING (system_playing.now()) holds is to show as
    music. True for any app but a browser. The browser is asked off to the
    side; until it answers, the album says."""

    if _plain(playing.get("app")) in VIDEO_APPS:
        return False
    bundle = str(playing.get("bundle") or "")
    if not bundle:
        return True
    key = (bundle, *(str(playing.get(k) or "")
                     for k in ("title", "artist", "album")))
    asking = None
    with _lock:
        look, now = _looks.get(key), time.monotonic()
        if (look is None or now > look["until"]) and \
                bundle not in _asking and now >= _quiet.get(bundle, 0.0):
            asking = _asking[bundle] = threading.Event()
            threading.Thread(target=_settle, args=(key, asking),
                             daemon=True, name="playing-site").start()
    if look is None and asking is not None:
        asking.wait(WAIT)
        with _lock:
            look = _looks.get(key)
    return look["music"] if look else bool(_plain(key[3]))
