"""A music video, made live as a song plays.

The page does the filming (web/film): it hears the song, finds its beats,
builds and drops, and draws a directed film to it, cut on the beat. This
is what it needs from Flash's side:

- which song plays and exactly where it is (clock);
- its sound, to hear the beats in (sound): what Flash plays itself, or,
  for a song another app plays, the same recording found elsewhere, when
  its length matches. A page that can't be given either keeps to the
  song's time, or listens through the microphone, and says so;
- a director: Flash's model, handed the shape of the song (never its
  words), plans the story, the places and the light, and plans again when
  you ask for something else (direct);
- the finished film as an MP4 with the song in it (Save).

Extensions add places to film in with "film_places" in their manifest
(docs/EXTENSIONS.md, Film places): lists of parts, drawn by the same
camera.
"""

from __future__ import annotations

import base64
import binascii
import contextlib
import json
import re
import secrets
import subprocess  # nosec B404
import threading
import time
from pathlib import Path
from typing import Any, Optional

RATE = 22050  # what the page hears the song at: 16-bit, one channel
SAME_LENGTH = 3.0  # seconds two copies of one recording may differ by
MOST_KEPT = 6
PLAN_CHARS = 14_000

# What a scene can be made of: the page's own names (web/film).
PLACES = {
    "street": "a city street at walking height: shops, parked cars, signs",
    "rooftop": "a roof above the city: water tank, string lights, skyline",
    "highway": "an empty road through open desert, poles and wires, mesas",
    "forest": "a path through tall trees and ferns, light between trunks",
    "shore": "a beach at the edge of the sea, an old pier, a lighthouse",
    "field": "tall grass in the wind, one tree, a house with a light on",
    "tunnel": "a road tunnel, a ring of light passing on every beat",
    "hall": "a dark hall: a crowd with hands up, one performer, beams",
    "room": "a small room at night: blinds, a lamp, an unmade bed",
    "ridge": "snow on a mountain, pines, a cabin with a light, open sky",
    "bridge": "a long bridge over dark water, cables, city lights ahead",
}
LOOKS = ("night", "neon", "dusk", "dawn", "golden", "grey", "red", "storm")
PEOPLE = ("coat", "dress", "hood", "hat", "bun", "white", "slip")
ACCENTS = ("ember", "rose", "ice", "gold", "teal", "violet", "white")
PARTS = ("towers", "walls", "trees", "pines", "grass", "lamps", "poles",
         "arches", "stones", "columns", "hills", "house", "lights")
GROUNDS = ("road", "sand", "earth", "stone", "snow", "water", "floor")

_lock = threading.RLock()
_sounds: dict[str, dict] = {}  # key: a song's source, for the page to hear
_saves: dict[str, Save] = {}


class FilmError(ValueError):
    """What stops a music video, in words."""


# Asking for one -----------------------------------------------------------

_ASKED = re.compile(
    r"^(?:(?:hey|ok|okay)\s+\w+[,\s]+)?(?:please\s+|can\s+you\s+|could\s+you"
    r"\s+|now\s+|let'?s\s+)*(?:make|create|do|start|draw|direct|film|show|"
    r"play|put\s+on|give\s+me)\s+(?:me\s+|us\s+)?(?:an?\s+|the\s+|another\s+|"
    r"my\s+)?(?:new\s+)?(?:live\s+)?music\s*video(?:\s+live)?(?:\s+(?:for|to|"
    r"of|out\s+of|with)\s+(?P<song>.+?))?(?:\s+(?:live|right\s+now|now|"
    r"please))*\s*[.!?]*$", re.I)
_THIS = re.compile(
    r"^(?:this|it|that|what'?s\s+(?:playing|on)|what\s+i'?m\s+(?:playing|"
    r"listening\s+to)|(?:this|the|my|the\s+current)\s+(?:song|music|track|"
    r"one)|whatever'?s?\s+(?:is\s+)?(?:playing|on))"
    r"(?:\s+(?:song|one|track|playing|now))*$", re.I)


_THEN = re.compile(
    r"^(?P<this>(?:this|the|my|the\s+current)\s+(?:song|music|track|one)|"
    r"what'?s\s+(?:playing|on)|this|it|that)\s*,?\s+(?P<wish>(?:in|with|at|"
    r"but|set|where|and|about|on|full|all|like)\b.+)$", re.I)


def asked(text: str) -> Optional[dict]:
    """What a plain ask for a music video names: {song, wish}, the song ""
    for the one that is playing. None when TEXT isn't such an ask."""

    said = " ".join(str(text or "").split())
    if len(said) > 160:
        return None
    m = _ASKED.match(said)
    if not m:
        return None
    song = (m.group("song") or "").strip(" .!?\"'“”")
    if not song or _THIS.match(song):
        return {"song": "", "wish": ""}
    then = _THEN.match(song)
    if then:
        return {"song": "", "wish": then.group("wish")}
    return {"song": song, "wish": ""}


def clean_title(title: str) -> str:
    """A video's name without what its uploader adds to it."""

    out = re.sub(
        r"\s*[(\[][^)\]]*\b(?:official|video|audio|lyrics?|visuali[sz]er|"
        r"hd|hq|4k|mv|m/v|remaster(?:ed)?)\b[^)\]]*[)\]]", "",
        str(title or ""), flags=re.I)
    out = re.sub(r"\s*\|\s*(?:official|lyrics?|audio|video).*$", "", out,
                 flags=re.I)
    return " ".join(out.split()).strip(" -|") or str(title or "").strip()


def named(title: str, artist: str) -> tuple[str, str]:
    """(song, who by), out of "Artist - Song" when that is how it came."""

    title = clean_title(title)
    artist = re.sub(r"\s*(?:- Topic|VEVO)$", "", str(artist or "")).strip()
    left, dash, right = title.partition(" - ")
    if dash and right and (not artist or left.lower() in artist.lower()
                           or artist.lower() in left.lower()):
        return right.strip(), left.strip()
    return title, artist


# The song -----------------------------------------------------------------


def _keep(src: str, title: str) -> str:
    key = secrets.token_urlsafe(18)
    with _lock:
        _sounds[key] = {"src": src, "title": title, "at": time.time()}
        while len(_sounds) > MOST_KEPT:
            _sounds.pop(next(iter(_sounds)))
    return key


def _spot() -> dict:
    """Where the song is this moment: {position, paused, title, duration},
    and "age", how long ago that was true. {} when nothing plays."""

    from . import player

    if player.playing():
        seconds = player.spot()
        now = player.now()
        if not now:
            return {}
        return {"title": now["title"], "artist": now["artist"],
                "position": now["position"] if seconds is None else seconds,
                "duration": now["duration"], "paused": now["paused"],
                "starting": now["starting"], "live": now["live"], "age": 0.0}
    began = time.monotonic()
    player.look_again()  # an app's own word, not one a moment old
    now = player.outside()
    if not now:
        return {}
    return {"title": now["title"], "artist": now["artist"],
            "position": now["position"], "duration": now["duration"],
            "paused": now["paused"], "starting": False, "live": False,
            "app": now.get("app", ""),
            # Asked and answered in this long: it was true about halfway.
            "age": round((time.monotonic() - began) / 2, 3)}


def clock() -> dict:
    """Where the song is, for the film to keep to."""

    return {"clock": _spot()}


def _same_recording(title: str, artist: str, duration: float) -> str:
    """The sound of the song TITLE by ARTIST, from the user's own music or
    wherever Flash can play it, when its length says it is the same
    recording; "" when it can't be had or isn't."""

    from . import player

    if not title:
        return ""
    try:
        found = player.find(f"{title} {artist}".strip())
    except Exception:  # noqa: BLE001 -- not to be had: the film goes on
        return ""
    if found.get("live"):
        return ""
    length = float(found.get("duration") or 0) or length_of(found["src"])
    if duration and length and abs(length - duration) > SAME_LENGTH:
        return ""
    return str(found["src"])


def length_of(src: str) -> float:
    """How long a song is, in seconds; 0 when that can't be told."""

    from . import player

    tool = player.ffmpeg()
    if not tool:
        return 0.0
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        said = subprocess.run(  # nosec B603 -- ffmpeg, reading a found song
            [tool, "-nostdin", "-hide_banner", "-i", src],
            capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=20, check=False).stderr
        m = re.search(r"Duration:\s*(\d+):(\d+):([\d.]+)", said or "")
        if m:
            return (int(m.group(1)) * 3600 + int(m.group(2)) * 60
                    + float(m.group(3)))
    return 0.0


def source(query: str = "", page: Optional[dict] = None) -> dict:
    """The song to film to: what QUERY names (played first), else what
    plays now. PAGE is the song the page's own player has ({id, title}).

    "how" says what the film can follow: "own" (Flash has the sound),
    "match" (another app plays it; the beats come from the same recording),
    or "time" (only where the song is: no sound to find beats in)."""

    from . import music, player, tools

    query = str(query or "").strip()
    if query:
        why = player.ready()
        if why:
            raise FilmError(why)
        try:
            found = player.find(query)
            target = tools.music_place()
            player.play(found, *target)
        except (player.PlayerError, music.MusicError) as exc:
            raise FilmError(str(exc)) from None
    now = _spot()
    if not now and page and page.get("id"):
        title, artist = named(str(page.get("title") or ""), "")
        src = ""
        with contextlib.suppress(Exception):
            src = str(player.page_sound(str(page["id"])))
        return {"title": title, "artist": artist, "duration": 0,
                "clock": {}, "page": True,
                "how": "own" if src else "time",
                "sound": _keep(src, title) if src else ""}
    if not now:
        raise FilmError("Play a song first, or name one: “make a music "
                        "video for” and its name.")
    title, artist = named(now["title"], now["artist"])
    shown = {"title": title, "artist": artist, "duration": now["duration"],
             "clock": now, "how": "time", "sound": ""}
    if now["live"]:
        return shown
    src = player.source() if player.playing() else ""
    if src:
        shown.update(how="own", sound=_keep(src, title))
    return shown


def match(title: str, artist: str, duration: float) -> dict:
    """The sound to find a song's beats in, when another app plays it."""

    src = _same_recording(str(title or ""), str(artist or ""),
                          float(duration or 0))
    return {"how": "match" if src else "time",
            "sound": _keep(src, str(title)) if src else ""}


def sound(key: str, start: float = 0.0) -> Optional[subprocess.Popen]:
    """ffmpeg reading the song kept as KEY from START seconds on, as fast
    as it comes, for the page to hear; None when KEY is not one."""

    from . import player

    with _lock:
        kept = _sounds.get(str(key or ""))
    tool = player.ffmpeg()
    if kept is None or not tool:
        return None
    argv = [tool, "-nostdin", "-loglevel", "error", *_reading(kept["src"])]
    if start > 0:
        argv += ["-ss", f"{start:.2f}"]
    argv += ["-i", kept["src"], "-vn", "-ac", "1", "-ar", str(RATE), "-f",
             "s16le", "-"]
    return subprocess.Popen(  # nosec B603 -- ffmpeg, with a source found
        argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL)


def _reading(src: str) -> list[str]:
    return (["-reconnect", "1", "-reconnect_streamed", "1"]
            if re.match(r"https?://", src) else [])


# The director -------------------------------------------------------------

PROMPT = """
You are the director of a music video that is being filmed live while its
song plays. You are given the song's name and its shape: its parts, when
each starts, how strong it is. You choose the story, who it follows, and
where and in what light each part is filmed. The cutting, the camera and
the beat are done for you.

Think like a film director, not an illustrator. One clear idea, told by
where someone goes and how the light changes. Start small, open up on the
choruses, let the break be still, and give the end an image that answers
the beginning. Let the song's name and feeling lead you somewhere
particular. Come back to a place once, changed.

Places: {places}
Light: {looks}
Weather, only where it means something: rain, storm, snow, fog, aurora,
fireflies, embers, leaves
Who (what they wear): {people}. Accent light: {accents}
What they do: walk, run, stand, dance, sit (in room), open (arms wide),
reach, drive (street, highway, tunnel, bridge)
"tunnel", "hall" and "room" bring their own light.
{extra}
Answer with one JSON object and nothing else:
{{"story": "one sentence", "lead": "coat", "other": "bun",
"accent": "gold", "pace": 1.0,
"scenes": [{{"part": 0, "place": "room", "look": "night", "who": "lead",
"doing": "sit"}}, ...]}}
- Give every part one to three scenes, by its number. Two or more in a
  part are cut between, which suits choruses, or two people apart.
- who is lead, other, both or none. "meet": true with both has them walk
  up to each other: once, near the end, if at all.
- pace is 0.6 (long shots) to 1.6 (quick cuts).
- Never write out or quote the song's words, and put no writing in it.
""".strip()

RECIPE = """
You may add one place of your own when none fits, under "places":
{{"places": {{"ruins": {{"ground": "stone", "parts": [{{"kind": "columns",
"x": 6, "high": 9, "every": 8}}, {{"kind": "hills", "high": 60}}]}}}}}}
grounds: {grounds}. kinds: {parts}. Each kind takes some of: x, near, far,
high, every, count, size, lit, colour ("#rrggbb"), snow, bare, light, beat.
Then use its name in scenes, with a look from the list.
""".strip()


def places(extra: Optional[list[dict]] = None) -> dict:
    """The places the director may name: Flash's, and extensions'."""

    more = {p["name"]: p.get("about", "") for p in
            (film_places() if extra is None else extra)}
    return {**PLACES, **more}


def messages(song: dict, notes: dict, wish: str = "",
             now: Optional[dict] = None) -> list[dict]:
    """What the director is asked with: SONG {title, artist}, NOTES the
    page's reading of it, WISH what the user asked for, and NOW, when it
    is already being filmed, {at, part, plan}."""

    listed = "; ".join(f"{name} ({about})" if about else name
                       for name, about in places().items())
    system = PROMPT.format(
        places=listed, looks=", ".join(LOOKS), people=", ".join(PEOPLE),
        accents=", ".join(ACCENTS), extra=RECIPE.format(
            grounds=", ".join(GROUNDS), parts=", ".join(PARTS)))
    parts = [p for p in (notes.get("parts") or []) if isinstance(p, dict)]
    lines = [f"Song: {_line(song.get('title'))}"
             + (f" by {_line(song['artist'])}" if song.get("artist")
                else ""),
             f"{notes.get('bpm', '?')} beats a minute, "
             f"{notes.get('key', 'major')} key, brightness "
             f"{notes.get('bright', '?')} of 1, force "
             f"{notes.get('force', '?')} of 1", "Parts:"]
    lines += [f"{i}: {p.get('kind')} {p.get('from')} to {p.get('to')}, "
              f"strength {p.get('power')}" for i, p in enumerate(parts[:40])]
    if now:
        lines.append(f"It is at part {int(now.get('part') or 0)} now. The "
                     "plan so far: " + json.dumps(now.get("plan") or {},
                                                  ensure_ascii=False)[:4000])
    if wish:
        lines.append("The person watching asked for this: "
                     + _line(wish, 500)
                     + ". Follow it in every part from now on, keeping what "
                     "they didn't ask to change."
                     if now else "They asked for this: " + _line(wish, 500))
    return [{"role": "system", "content": system},
            {"role": "user", "content": "\n".join(lines)}]


def _line(text: Any, most: int = 160) -> str:
    return " ".join(str(text or "").split())[:most]


def read_plan(said: str) -> dict:
    """The plan in what the model said, with only what a plan holds; {} when
    there is none. The page holds each value to what can be filmed."""

    said = re.sub(r"<think>.*?</think>", "", str(said or ""), flags=re.S)
    start = said.find("{")
    found: Any = None
    while start >= 0 and found is None:
        try:
            found, _ = json.JSONDecoder().raw_decode(said[start:])
            if not (isinstance(found, dict) and "scenes" in found):
                found = None
        except ValueError:
            pass
        start = said.find("{", start + 1)
    if found is None:
        found = _mended(said)
    if not isinstance(found, dict) or not isinstance(
            found.get("scenes"), list):
        return {}
    plan = {k: found[k] for k in ("story", "lead", "other", "accent", "pace",
                                  "places") if found.get(k)}
    plan["scenes"] = [
        {k: v for k, v in s.items() if k in (
            "part", "place", "look", "weather", "who", "doing", "camera",
            "meet") and isinstance(v, (str, int, float, bool))}
        for s in found["scenes"][:60] if isinstance(s, dict)]
    if not plan["scenes"] or len(json.dumps(plan)) > PLAN_CHARS:
        return {}
    return plan


def _mended(said: str) -> Any:
    """A plan cut off before its end (a small model out of room): the
    scenes it finished."""

    at = said.find('"scenes"')
    if at < 0:
        return None
    scenes = []
    for m in re.finditer(r"\{[^{}]*\}", said[at:]):
        with contextlib.suppress(ValueError):
            scenes.append(json.loads(m.group(0)))
    head = {}
    for key in ("story", "lead", "other", "accent"):
        m = re.search(rf'"{key}"\s*:\s*"([^"]*)"', said)
        if m:
            head[key] = m.group(1)
    return {**head, "scenes": scenes} if scenes else None


def direct(client: Any, model: str, song: dict, notes: dict, wish: str = "",
           now: Optional[dict] = None, options: Optional[dict] = None,
           asker: Any = None) -> dict:
    """The model's plan for the film; {} when it gave none that can be
    filmed, and the built-in stories go on."""

    from . import btw

    said = (asker or btw.ask)(client, model,
                              messages(song, notes, wish, now), options or {})
    return read_plan(said)


# Places from extensions ---------------------------------------------------

_NAME = re.compile(r"^[a-z0-9][a-z0-9 -]{0,38}$")


def validate_place(raw: Any, where: str) -> dict:
    """One place of an extension's "film_places", checked."""

    if not isinstance(raw, dict):
        raise FilmError(f"{where} has to be an object")
    name = str(raw.get("name") or "").strip().lower()
    if not _NAME.match(name):
        raise FilmError(f"{where}: name is 1 to 39 lowercase letters, digits, "
                        "spaces or -")
    if name in PLACES:
        raise FilmError(f"{where}: Flash has a place called {name!r}")
    parts = raw.get("parts")
    if not isinstance(parts, list) or not 1 <= len(parts) <= 12:
        raise FilmError(f"{where}: parts is a list of 1 to 12")
    for part in parts:
        if not isinstance(part, dict) or part.get("kind") not in PARTS:
            raise FilmError(f"{where}: each part's kind is one of "
                            + ", ".join(PARTS))
    ground = raw.get("ground", "earth")
    if ground not in GROUNDS:
        raise FilmError(f"{where}: ground is one of " + ", ".join(GROUNDS))
    looks = raw.get("looks") or []
    if not isinstance(looks, list) or any(x not in LOOKS for x in looks):
        raise FilmError(f"{where}: looks are from " + ", ".join(LOOKS))
    kept = {k: raw[k] for k in ("colour", "wet", "road", "clear", "drive")
            if isinstance(raw.get(k), (int, float, str, bool))}
    out = {"name": name, "about": _line(raw.get("about"), 120),
           "ground": ground, "looks": looks, "parts": parts, **kept}
    if len(json.dumps(out)) > 6000:
        raise FilmError(f"{where} is too long")
    return out


def film_places() -> list[dict]:
    """Every place installed extensions add."""

    from . import extensions

    found: dict[str, dict] = {}
    with contextlib.suppress(Exception):
        for ext in extensions.installed():
            for place in ext.film_places:
                found.setdefault(place["name"], place)
    return list(found.values())[:24]


# Saving it ----------------------------------------------------------------


def folder() -> Path:
    """Where films go: the computer's own folder for videos."""

    home = Path.home()
    for name in ("Movies", "Videos"):
        if (home / name).is_dir():
            return home / name / "Flash"
    return home / "Documents" / "Flash" if (home / "Documents").is_dir() \
        else home / "Flash"


def free_name(where: Path, name: str) -> Path:
    safe = re.sub(r"[^\w\s.,'&()-]", "", str(name or ""), flags=re.UNICODE)
    safe = " ".join(safe.split()).strip(". ")[:80] or "Music video"
    path = where / f"{safe}.mp4"
    n = 2
    while path.exists():
        path = where / f"{safe} {n}.mp4"
        n += 1
    return path


class Save:
    """A film on its way to a file: pictures in, one after another, and the
    song put under them."""

    def __init__(self, name: str, fps: int, key: str = "",
                 start: float = 0.0, seconds: float = 0.0,
                 where: Optional[Path] = None) -> None:
        from . import player

        tool = player.ffmpeg()
        if not tool:
            raise FilmError("Saving a video needs ffmpeg. Settings, General, "
                            "or updating Flash puts it in.")
        fps = max(12, min(60, int(fps or 30)))
        out = where or folder()
        out.mkdir(parents=True, exist_ok=True)
        for left in out.glob(".*.part.*"):
            # Half a film from a Flash that was closed as it was saving.
            with contextlib.suppress(OSError):
                if time.time() - left.stat().st_mtime > 3600:
                    left.unlink()
        self.path = free_name(out, name)
        self.part = self.path.with_name(f".{self.path.stem}.part.mp4")
        self.next = 0
        self.touched = time.monotonic()
        self.lock = threading.Lock()
        with _lock:
            kept = _sounds.get(str(key or ""))
        self.sound = kept is not None
        argv = [tool, "-y", "-nostdin", "-loglevel", "error", "-f",
                "image2pipe", "-c:v", "mjpeg", "-framerate", str(fps),
                "-i", "pipe:0"]
        if kept is not None:
            argv += [*_reading(kept["src"]), "-ss", f"{max(0.0, start):.3f}"]
            if seconds > 0:
                argv += ["-t", f"{seconds:.3f}"]
            argv += ["-i", kept["src"], "-map", "0:v:0", "-map", "1:a:0?",
                     "-c:a", "aac", "-b:a", "192k"]
        argv += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "17",
                 "-pix_fmt", "yuv420p", "-vf",
                 "scale=trunc(iw/2)*2:trunc(ih/2)*2:out_color_matrix=bt709",
                 "-colorspace", "bt709", "-color_primaries", "bt709",
                 "-color_trc", "bt709", "-movflags", "+faststart",
                 str(self.part)]
        self.argv = [a for a in argv if a != "-nostdin"]
        # What ffmpeg has to say goes to a file: a pipe nobody reads fills
        # up, and the film would stop with it.
        self.log = self.path.with_name(f".{self.path.stem}.part.log")
        with self.log.open("wb") as err:
            self.process = subprocess.Popen(  # nosec B603 -- ffmpeg
                self.argv, stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL, stderr=err)

    def add(self, first: int, frames: list) -> int:
        """Pictures (base64 JPEGs) from number FIRST on; how many it has."""

        with self.lock:
            self.touched = time.monotonic()
            if int(first) != self.next:
                raise FilmError("Pictures of the film came out of order.")
            for frame in frames:
                try:
                    data = base64.b64decode(str(frame), validate=True)
                except (binascii.Error, ValueError):
                    data = b""
                if data[:2] != b"\xff\xd8":
                    raise FilmError("That isn't a picture of the film.")
                try:
                    self.process.stdin.write(data)  # type: ignore[union-attr]
                except (OSError, ValueError):
                    raise FilmError(self._why()) from None
                self.next += 1
            return self.next

    def _why(self) -> str:
        with contextlib.suppress(subprocess.SubprocessError):
            self.process.wait(timeout=5)
        said = ""
        with contextlib.suppress(OSError):
            said = self.log.read_text("utf-8", errors="replace").strip()
        return "The video could not be made: " + (said[-240:] or
                                                  "ffmpeg stopped")

    def end(self) -> dict:
        """The file, finished."""

        with self.lock:
            with contextlib.suppress(OSError):
                self.process.stdin.close()  # type: ignore[union-attr]
            try:
                code = self.process.wait(timeout=600)
            except subprocess.TimeoutExpired:
                self.process.kill()
                code = 1
            if code or not self.part.is_file():
                why = self._why()
                self._tidy()
                raise FilmError(why)
            self.part.replace(self.path)
            self._tidy()
        return {"path": str(self.path), "name": self.path.name,
                "frames": self.next, "sound": self.sound}

    def cancel(self) -> None:
        with contextlib.suppress(OSError):
            self.process.kill()
        with contextlib.suppress(subprocess.SubprocessError, OSError):
            self.process.wait(timeout=10)
        with contextlib.suppress(OSError):
            self.process.stdin.close()  # type: ignore[union-attr]
        self._tidy()

    def _tidy(self) -> None:
        for path in (self.part, self.log):
            with contextlib.suppress(OSError):
                path.unlink(missing_ok=True)


def begin_save(name: str, fps: int, key: str, start: float,
               seconds: float) -> dict:
    save = Save(name, fps, key, start, seconds)
    job = secrets.token_urlsafe(9)
    with _lock:
        # One left behind by a page that went away.
        stale = [k for k, s in _saves.items()
                 if time.monotonic() - s.touched > 300]
        for old in stale:
            _saves.pop(old).cancel()
        _saves[job] = save
    return {"job": job, "sound": save.sound}


def _save(job: str) -> Save:
    with _lock:
        save = _saves.get(str(job or ""))
    if save is None:
        raise FilmError("That video is no longer being saved.")
    return save


def add_frames(body: dict) -> dict:
    frames = body.get("frames")
    if not isinstance(frames, list) or not 0 < len(frames) <= 64:
        raise FilmError("Send 1 to 64 pictures at a time.")
    return {"have": _save(body.get("job", "")).add(
        int(body.get("first") or 0), frames)}


def end_save(job: str, cancel: bool = False) -> dict:
    save = _save(job)
    with _lock:
        _saves.pop(str(job), None)
    if cancel:
        save.cancel()
        return {"cancelled": True}
    return save.end()


# What the page asks for ---------------------------------------------------


def command(session: Any, arg: str, body: dict, chat: Any = None) -> dict:
    """The page's "music-video" command."""

    if arg == "source":
        page = body.get("page")
        return {**source(str(body.get("query") or ""),
                         page if isinstance(page, dict) else None),
                "places": film_places()}
    if arg == "clock":
        return clock()
    if arg == "asked":
        return {"asked": asked(str(body.get("text") or ""))}
    if arg == "match":
        return match(body.get("title", ""), body.get("artist", ""),
                     body.get("duration") or 0)
    if arg == "direct":
        return _direct(session, body, chat)
    if arg == "save":
        return begin_save(str(body.get("title") or ""),
                          int(body.get("fps") or 30),
                          str(body.get("sound") or ""),
                          float(body.get("from") or 0),
                          float(body.get("seconds") or 0))
    if arg in ("saved", "save-cancel"):
        return end_save(str(body.get("job") or ""), arg == "save-cancel")
    raise FilmError(f"Not a thing to do with a music video: {arg!r}.")


def _direct(session: Any, body: dict, chat: Any) -> dict:
    """Asks the model for a plan, on a thread of its own: it reaches the
    page as a "music-video" event when it is ready."""

    from . import ai
    from .web import chat_model

    model = chat_model(chat)
    film = str(body.get("film") or "")[:40]
    song, notes = body.get("song"), body.get("notes")
    now = body.get("now")
    if not model or not isinstance(song, dict) or not isinstance(notes, dict):
        return {"asked": False}

    def ask() -> None:
        said: dict = {"type": "music-video", "film": film,
                      "ask": str(body.get("ask") or "")[:40]}
        try:
            said["plan"] = direct(
                ai._client(), model, song, notes,
                str(body.get("wish") or ""),
                now if isinstance(now, dict) else None, ai._chat_options())
        except Exception as exc:  # noqa: BLE001 -- the film goes on without
            said["error"] = f"{exc.__class__.__name__}: {exc}"[:200]
        session.hub.publish(said)

    threading.Thread(target=ask, daemon=True, name="film-director").start()
    return {"asked": True}
