"""Who is talking: the owner, someone of the household, or a guest.

The wake word check (wake_voice) knows how the owner says two words. This
knows their voice saying anything. Each person Flash knows reads a few lines
aloud once, on the training screen in Settings, Voice. From those it keeps a
small model of how their voice sounds: a mixture of Gaussians over the shape
of the spectrum ten milliseconds at a time (MFCCs and how they move, the
room's colour taken out), and how high they speak. Nothing leaves this
computer and nothing is downloaded.

How close a new turn has to come is measured on the person's own lines: each
one is scored against a model of the others (how far the owner is from
themselves), and against their lines played slower and quicker, which moves
both pitch and the shape of the voice the way a different person's would
(how near someone else could come). The threshold sits between the two.

This is a light check, not a lock. A recording of the owner, or a voice
very like theirs, can pass it. So it only ever takes away: a voice it does
not know gets less (no mail, messages, files or memories, no unlocking),
and a door still asks before it opens, whoever is talking.

What it is for is a setting (VOICE_PRINT_FOR). "answers", the default, is
the above. "wake" leaves every voice the owner's answers and uses the voice
only for the wake word (voice.hear_wake, wake_check): a Hey Flash the
listening model half heard wakes Flash when it is the owner's voice, and one
in a voice Flash does not know (a TV, a video, someone at the door) does not.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import threading
import time
from pathlib import Path
from typing import Any, Optional

import numpy as np

from . import voicelines

RATE = 16000
FRAME, HOP = 400, 160            # 25 ms windows, 10 ms apart
MELS, CEPS = 40, 20
MIXES = 8                        # Gaussians in each person's model
LINES_WANTED = 6
MOST_PEOPLE = 50
MOST_CLIPS = 80
# Seconds of speech: a line read for training, and a turn worth judging.
CLIP_SECONDS, TURN_SECONDS = 1.2, 0.8
CLIP_LONGEST = 15.0
# On a Flash shared by a team: how much nearer one person has to come than
# the next, in the spread of their own lines, to be told apart from them.
TOO_CLOSE = 0.5
# How long a heard verdict waits for the turn it belongs to.
VERDICT_SECONDS = 120.0
SETTING = "VOICE_PRINT"
# What knowing voices is for: who gets what (answers), or only the wake
# word (wake), leaving everyone the owner's answers.
FOR_SETTING = "VOICE_PRINT_FOR"
FOR_ANSWERS, FOR_WAKE = "answers", "wake"
FOR_CHOICES = (FOR_ANSWERS, FOR_WAKE)

# Lines to read while training: a big pool (voicelines), read until the
# person says they're done.
LINES = voicelines.LINES

_lock = threading.Lock()
_cache: dict = {"at": None, "people": None}
# Verdicts waiting for the turn they were heard for, by token.
_heard: dict[str, tuple[float, dict]] = {}


class VoiceError(ValueError):
    """Something said to the person: why a line or a step did not work."""


def _home() -> Path:
    # Looked up each time, as routines does, so a test's home is used.
    return Path.home() / ".flash" / "voiceprint"


def enabled() -> bool:
    return (os.environ.get(SETTING) or "on").strip().lower() != "off"


def set_enabled(on: bool) -> None:
    from . import ai

    ai.set_config_var(SETTING, "on" if on else "off")


def used_for() -> str:
    """What knowing voices is for: FOR_ANSWERS or FOR_WAKE."""

    found = (os.environ.get(FOR_SETTING) or "").strip().lower()
    return FOR_WAKE if found == FOR_WAKE else FOR_ANSWERS


def set_used_for(how: str) -> None:
    from . import ai

    if how not in FOR_CHOICES:
        raise VoiceError("pick answers or wake")
    if how == FOR_ANSWERS:
        ai.unset_config_var(FOR_SETTING)
    else:
        ai.set_config_var(FOR_SETTING, how)


def guards() -> bool:
    """Whether who is talking changes what they get."""

    return enabled() and used_for() == FOR_ANSWERS


def helps_wake() -> bool:
    """Whether the voice is heard with the wake word, and only then."""

    return enabled() and used_for() == FOR_WAKE


# ---------------------------------------------------------------- sound


def _mel_bank() -> np.ndarray:
    def mel(f):
        return 2595 * np.log10(1 + f / 700)

    def hz(m):
        return 700 * (10 ** (m / 2595) - 1)

    n_fft = 512
    pts = hz(np.linspace(mel(60), mel(7600), MELS + 2))
    bins = np.floor((n_fft + 1) * pts / RATE).astype(int)
    bank = np.zeros((MELS, n_fft // 2 + 1))
    for i in range(MELS):
        a, b, c = bins[i], bins[i + 1], bins[i + 2]
        if b > a:
            bank[i, a:b] = (np.arange(a, b) - a) / (b - a)
        if c > b:
            bank[i, b:c] = (c - np.arange(b, c)) / (c - b)
    return bank


_BANK = _mel_bank()
_DCT = np.cos(np.pi / MELS * (np.arange(MELS) + .5)[None, :]
              * np.arange(CEPS)[:, None])
_WINDOW = np.hamming(FRAME)


def samples(pcm: bytes) -> np.ndarray:
    whole = pcm[:len(pcm) - len(pcm) % 2]
    return np.frombuffer(whole, "<i2").astype(np.float64) / 32768.0


def _frames(x: np.ndarray) -> np.ndarray:
    if len(x) < FRAME:
        return np.zeros((0, FRAME))
    n = 1 + (len(x) - FRAME) // HOP
    idx = np.arange(FRAME)[None, :] + HOP * np.arange(n)[:, None]
    return x[idx]


def _speech(fr: np.ndarray) -> np.ndarray:
    """Which frames are speech: loud against the quiet around them."""

    e = 10 * np.log10(np.mean(fr * fr, axis=1) + 1e-10)
    floor = np.percentile(e, 10)
    return e > max(floor + 10, -52)


def _pitch(fr: np.ndarray) -> float:
    """How high the voice is, as log2 of the median pitch over the voiced
    frames given, or nan when too few are voiced."""

    lo, hi = RATE // 400, RATE // 60          # 60 to 400 Hz
    picked = fr[::2][:400]
    found = []
    for f in picked:
        f = f - f.mean()
        energy = float(f @ f)
        if energy <= 1e-8:
            continue
        ac = np.correlate(f, f, "full")[FRAME - 1:]
        lag = lo + int(np.argmax(ac[lo:hi]))
        if ac[lag] / energy > .45:
            found.append(RATE / lag)
    if len(found) < 5:
        return float("nan")
    return float(np.log2(np.median(found)))


def features(pcm: bytes) -> tuple[np.ndarray, float, float]:
    """The speech in PCM as rows of MFCCs and their deltas, the room's
    colour taken out; its median pitch (log2 Hz, nan if unvoiced); and how
    many seconds of speech there were."""

    x = samples(pcm)
    if len(x) < FRAME * 4:
        return np.zeros((0, 2 * (CEPS - 1))), float("nan"), 0.0
    raw = _frames(x)
    keep = _speech(raw)
    x = np.append(x[0], x[1:] - .97 * x[:-1])
    fr = _frames(x)[keep]
    seconds = float(keep.sum() * HOP / RATE)
    if len(fr) < 10:
        return np.zeros((0, 2 * (CEPS - 1))), float("nan"), seconds
    spec = np.abs(np.fft.rfft(fr * _WINDOW, 512)) ** 2
    c = (np.log(spec @ _BANK.T + 1e-10) @ _DCT.T)[:, 1:]
    c = c - c.mean(axis=0, keepdims=True)
    padded = np.vstack([c[:1], c[:1], c, c[-1:], c[-1:]])
    delta = (padded[3:-1] - padded[1:-3] + 2 * (padded[4:] - padded[:-4])) / 10
    return np.hstack([c, delta]), _pitch(raw[keep]), seconds


def quality(pcm: bytes) -> dict:
    """How a line read for training came out: seconds of speech, how loud,
    whether it clipped, and a word for the person if it will not do."""

    x = samples(pcm)
    feats, pitch, seconds = features(pcm)
    peak = float(np.max(np.abs(x))) if len(x) else 0.0
    rms = float(np.sqrt(np.mean(x * x))) if len(x) else 0.0
    clipped = float(np.mean(np.abs(x) > .98)) if len(x) else 0.0
    problem = ""
    if peak < .02 or seconds < .3:
        problem = ("That was too quiet to hear. Come a little closer to the "
                   "mic.")
    elif seconds < CLIP_SECONDS:
        problem = "That was too short. Read the whole line."
    elif clipped > .01:
        problem = ("That was so loud it crackled. Move back from the mic a "
                   "little.")
    elif len(x) / RATE > CLIP_LONGEST + 1:
        problem = "That ran on. Read just the line, then stop."
    elif np.isnan(pitch):
        problem = "Flash couldn't hear a voice in that. Read it out once more."
    return {"seconds": round(seconds, 2), "level": round(min(1.0, rms * 8), 2),
            "ok": not problem, "problem": problem}


def _shifted(pcm: bytes, factor: float) -> bytes:
    """PCM played FACTOR times as fast: higher and smaller-sounding above
    1, lower and bigger below, like another person's voice."""

    x = samples(pcm)
    n = int(len(x) / factor)
    if n < FRAME:
        return b""
    y = np.interp(np.arange(n) * factor, np.arange(len(x)), x)
    return (np.clip(y, -1, 1) * 32767).astype("<i2").tobytes()


# ---------------------------------------------------------------- models


def _fit(x: np.ndarray, mixes: int = MIXES, rounds: int = 12) -> dict:
    """A mixture of diagonal Gaussians over the rows of X."""

    n, d = x.shape
    k = max(1, min(mixes, n // 40))
    floor = np.maximum(x.var(axis=0) * .02, 1e-4)
    rng = np.random.default_rng(7)
    means = x[rng.choice(n, k, replace=False)]
    for _ in range(4):                       # a few rounds of k-means first
        near = np.argmin(((x[:, None, :] - means[None]) ** 2).sum(-1), axis=1)
        means = np.array([x[near == j].mean(0) if (near == j).any()
                          else means[j] for j in range(k)])
    var = np.tile(x.var(axis=0), (k, 1))
    weight = np.full(k, 1 / k)
    for _ in range(rounds):
        logp = _component_logp(x, means, var, weight)
        top = logp.max(1, keepdims=True)
        r = np.exp(logp - top)
        r /= r.sum(1, keepdims=True)
        nk = r.sum(0) + 1e-6
        weight = nk / n
        means = (r.T @ x) / nk[:, None]
        var = np.maximum((r.T @ (x * x)) / nk[:, None] - means ** 2, floor)
    return {"means": means, "var": var, "weight": weight}


def _component_logp(x, means, var, weight) -> np.ndarray:
    d = x.shape[1]
    inv = 1 / var
    quad = ((x * x) @ inv.T - 2 * x @ (means * inv).T
            + (means * means * inv).sum(1))
    return (np.log(weight) - .5 * (d * np.log(2 * np.pi)
                                   + np.log(var).sum(1))
            - .5 * quad)


def _loglik(model: dict, x: np.ndarray) -> np.ndarray:
    logp = _component_logp(x, model["means"], model["var"], model["weight"])
    top = logp.max(1)
    return top + np.log(np.exp(logp - top[:, None]).sum(1))


def _score(model: dict, feats: np.ndarray, pitch: float) -> float:
    """How like the person FEATS and PITCH sound: how well their model
    explains each frame against a plain Gaussian of the turn itself, so
    what was said and the room count less, less a cost for a pitch far
    from theirs."""

    if len(feats) < 10:
        return float("-inf")
    var = np.maximum(feats.var(axis=0), model["floor"])
    mean = feats.mean(axis=0)
    own = -.5 * (np.log(2 * np.pi * var).sum()
                 + (((feats - mean) ** 2) / var).sum(1))
    s = float(np.mean(_loglik(model, feats) - own))
    if not np.isnan(pitch) and not np.isnan(model["pitch"]):
        off = abs(pitch - model["pitch"]) / max(model["pitch_spread"], .12)
        s -= 2.0 * max(0.0, off - 1.5)
    return s


def _train(clips: list[bytes]) -> dict:
    """A person's model from the lines they read, with the threshold a
    turn has to reach to be taken as them."""

    got = [features(c) for c in clips]
    got = [g for g in got if len(g[0]) >= 20]
    if len(got) < 3:
        raise VoiceError("Flash needs at least three clear lines to learn a "
                         "voice.")

    def build(parts) -> dict:
        x = np.vstack([g[0] for g in parts])
        model = _fit(x)
        pitches = [g[1] for g in parts if not np.isnan(g[1])]
        model["pitch"] = float(np.median(pitches)) if pitches else float("nan")
        model["pitch_spread"] = float(np.std(pitches)) if len(pitches) > 1 \
            else .12
        model["floor"] = np.maximum(x.var(axis=0) * .02, 1e-4)
        return model

    whole = build(got)
    # How far they are from themselves: each line against the others (in
    # five groups once there are many, so a long session stays quick).
    folds = len(got) if len(got) <= 10 else 5
    own = []
    for k in range(folds):
        held = [g for i, g in enumerate(got) if i % folds == k]
        rest = [g for i, g in enumerate(got) if i % folds != k]
        model = build(rest)
        own += [_score(model, g[0], g[1]) for g in held]
    # How near another voice could come: their lines, slower and quicker.
    near = []
    for clip in clips[:8]:
        for factor in (.88, .93, 1.08, 1.13):
            moved = _shifted(clip, factor)
            if moved:
                f, p, _ = features(moved)
                if len(f) >= 20:
                    near.append(_score(whole, f, p))
    own_mean = float(np.mean(own))
    own_spread = max(float(np.std(own)), .15)
    own_low = min(own_mean - 2 * own_spread, min(own))
    other_high = float(np.percentile(near, 90)) if near else own_low - 2
    if other_high < own_low:
        threshold = (own_low + other_high) / 2
    else:
        threshold = own_low
    # How far apart they came out: 1 or more is a voice easy to tell apart.
    apart = (own_mean - other_high) / max(own_mean - threshold, .3) \
        if near else 1.0
    whole.update(threshold=float(threshold), band=float(own_spread),
                 apart=round(float(apart), 2))
    return whole


# ---------------------------------------------------------------- people


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:30] or "voice"


def _index_path() -> Path:
    return _home() / "people.json"


def _read_index() -> list[dict]:
    try:
        data = json.loads(_index_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [p for p in data.get("people", []) if isinstance(p, dict)] \
        if isinstance(data, dict) else []


def _write_index(people: list[dict]) -> None:
    home = _home()
    home.mkdir(parents=True, exist_ok=True)
    tmp = _index_path().with_suffix(".tmp")
    tmp.write_text(json.dumps({"people": people}, indent=1), encoding="utf-8")
    tmp.replace(_index_path())
    with _lock:
        _cache["at"] = None


def _clips_of(person_id: str) -> list[bytes]:
    folder = _home() / person_id
    return [p.read_bytes() for p in sorted(folder.glob("*.pcm"))]


def people() -> list[dict]:
    """Everyone Flash knows the voice of, the owner first, as the page shows
    them: id, name, owner, trusted, lines read, and how distinct."""

    return [{k: p.get(k) for k in ("id", "name", "owner", "trusted",
                                   "lines", "apart", "taught", "account")}
            for p in _read_index()]


def owner_taught() -> bool:
    return any(p.get("owner") for p in _read_index())


def _models() -> list[tuple[dict, dict]]:
    """Each person with their model, trained once and kept until the list
    changes."""

    try:
        stamp = _index_path().stat().st_mtime_ns
    except OSError:
        return []
    with _lock:
        if _cache["at"] == stamp and _cache["people"] is not None:
            return _cache["people"]
    out = []
    for person in _read_index():
        try:
            out.append((person, _train(_clips_of(person["id"]))))
        except (VoiceError, OSError, KeyError, ValueError):
            continue
    with _lock:
        _cache["at"], _cache["people"] = stamp, out
    return out


def teach(name: str, clips: list[bytes], trusted: bool = False,
          person: str = "", add: bool = False, account: str = "") -> dict:
    """Learn a voice from the lines read (CLIPS). The first voice taught is
    the owner's. PERSON names one already known: ADD keeps their earlier
    lines and adds these, else these replace them. ACCOUNT: whose it is on
    a Flash shared by a team (people.py). Returns the person as
    people() gives them; raises VoiceError saying why not."""

    name = " ".join(str(name or "").split())[:40]
    clips = [c for c in clips if c][:MOST_CLIPS]
    good = [c for c in clips if quality(c)["ok"]]
    # Adding to a voice already known: a line or two more is fine.
    if len(good) < (1 if add and person else 3):
        raise VoiceError("Flash needs at least three clear lines to learn a "
                         "voice. Try again somewhere quieter.")
    everyone = _read_index()
    found = next((p for p in everyone if p.get("id") == person), None) \
        if person else None
    if person and found is None:
        raise VoiceError("Flash doesn't know that voice any more.")
    if found is None:
        if len(everyone) >= MOST_PEOPLE:
            raise VoiceError(f"Flash knows {MOST_PEOPLE} voices already. "
                             "Remove one first.")
        is_owner = not any(p.get("owner") for p in everyone)
        if not name:
            name = "You" if is_owner else ""
        if not name:
            raise VoiceError("Say whose voice this is.")
        base = _slug(name)
        taken = {p["id"] for p in everyone}
        pid = base
        while pid in taken:
            pid = f"{base}-{secrets.token_hex(2)}"
        found = {"id": pid, "name": name, "owner": is_owner,
                 "trusted": True if is_owner else bool(trusted)}
        everyone.append(found)
    folder = _home() / found["id"]
    kept = _clips_of(found["id"]) if add else []
    every = (kept + good)[-MOST_CLIPS:]
    model = _train(every)           # raises before anything is written
    if folder.exists() and not add:
        shutil.rmtree(folder)
    folder.mkdir(parents=True, exist_ok=True)
    for old in folder.glob("*.pcm"):
        old.unlink()
    for i, clip in enumerate(every):
        (folder / f"{i:02d}.pcm").write_bytes(clip)
    if name and not found.get("owner"):
        found["name"] = name
    found.update(lines=len(every), apart=model["apart"],
                 taught=time.strftime("%Y-%m-%d"))
    if account and not found.get("owner"):
        found["account"] = _account(account)
    _write_index(everyone)
    return {k: found.get(k) for k in ("id", "name", "owner", "trusted",
                                      "lines", "apart", "taught",
                                      "account")}


def _account(given: str) -> str:
    from . import people as team

    if given and (given == team.OWNER or not team.known(given)):
        raise VoiceError("That person isn't on the team.")
    return given


def change(person: str, name: Optional[str] = None,
           trusted: Optional[bool] = None,
           account: Optional[str] = None) -> dict:
    everyone = _read_index()
    found = next((p for p in everyone if p.get("id") == person), None)
    if found is None:
        raise VoiceError("Flash doesn't know that voice any more.")
    if name is not None and " ".join(name.split()):
        found["name"] = " ".join(name.split())[:40]
    if trusted is not None and not found.get("owner"):
        found["trusted"] = bool(trusted)
    if account is not None and not found.get("owner"):
        found["account"] = _account(str(account))
    _write_index(everyone)
    return {k: found.get(k) for k in ("id", "name", "owner", "trusted",
                                      "lines", "apart", "taught",
                                      "account")}


def forget(person: str) -> bool:
    """Forget one voice. Forgetting the owner forgets everyone, since the
    others were only told apart from them."""

    everyone = _read_index()
    found = next((p for p in everyone if p.get("id") == person), None)
    if found is None:
        return False
    gone = everyone if found.get("owner") else [found]
    for p in gone:
        shutil.rmtree(_home() / p["id"], ignore_errors=True)
    _write_index([p for p in everyone if p not in gone])
    return True


# ---------------------------------------------------------------- hearing


# Names an extension sees right now (a camera's faces): an "unsure" voice
# that comes closest to one of them is taken as them. Never a guest's.
HINT_LONGEST = 30.0
_hint: dict = {"names": set(), "until": 0.0}


def hint(names: Any, seconds: float = 10.0, owner: bool = False) -> list[str]:
    """Who is in view, for the next SECONDS (30 at most): NAMES of people
    Flash knows the voice of, and with OWNER the owner (whatever name a
    camera knows them by). Returns the names it knows of them."""

    wanted = {" ".join(str(n).split()).lower() for n in (names or [])
              if str(n).strip()} if isinstance(names, (list, tuple)) else set()
    everyone = _read_index()
    known = {p["name"].lower(): p["name"] for p in everyone}
    if owner:
        wanted |= {p["name"].lower() for p in everyone if p.get("owner")}
    kept = {n for n in wanted if n in known}
    with _lock:
        _hint["names"] = kept
        longest = min(float(seconds or 0), HINT_LONGEST)
        _hint["until"] = time.time() + max(0.0, longest)
    return sorted(known[n] for n in kept)


def _in_view() -> set:
    with _lock:
        return set(_hint["names"]) if time.time() < _hint["until"] else set()


def identify(pcm: bytes) -> Optional[dict]:
    """Who said PCM. None when no owner's voice is taught or this is off.
    Otherwise {"who": a name, "guest" or "unsure", "id", "owner",
    "trusted", "sure"}: "unsure" when too little was said, or it came close
    to someone without reaching them."""

    if not enabled():
        return None
    known = _models()
    if not any(p.get("owner") for p, _ in known):
        return None
    feats, pitch, seconds = features(pcm)
    if seconds < TURN_SECONDS or len(feats) < 20:
        return {"who": "unsure", "id": "", "owner": False, "trusted": False,
                "sure": 0.0, "why": "short"}
    best, best_margin, near = None, float("-inf"), False
    second = float("-inf")
    for person, model in known:
        s = _score(model, feats, pitch)
        margin = (s - model["threshold"]) / max(model["band"], .15)
        if margin > best_margin:
            best, best_margin, second = person, margin, best_margin
        else:
            second = max(second, margin)
        if s >= model["threshold"] - model["band"]:
            near = True
    from . import people as team

    shared = team.enabled()
    if shared and second >= 0 and best_margin - second < TOO_CLOSE:
        # Two people on the team it could be: which has what is not for a
        # coin to say.
        return {"who": "unsure", "id": "", "owner": False, "trusted": False,
                "sure": round(float(best_margin), 2), "why": "two"}
    whose = {"account": str(best.get("account") or "")} \
        if shared and best is not None else {}
    if best is not None and best_margin >= 0:
        return {"who": best["name"], "id": best["id"],
                "owner": bool(best.get("owner")),
                "trusted": bool(best.get("trusted") or best.get("owner")),
                "sure": round(float(best_margin), 2), **whose}
    # Close to someone without reaching them, and they are in view: them.
    if near and best is not None and best_margin >= -1 and \
            str(best.get("name", "")).lower() in _in_view():
        return {"who": best["name"], "id": best["id"],
                "owner": bool(best.get("owner")),
                "trusted": bool(best.get("trusted") or best.get("owner")),
                "sure": round(float(best_margin), 2), "seen": True, **whose}
    return {"who": "unsure" if near else "guest", "id": "", "owner": False,
            "trusted": False, "sure": round(float(best_margin), 2)}


def keep(verdict: Optional[dict]) -> str:
    """A token for VERDICT, which the page sends back with the turn it
    belongs to. "" for none, and when who is talking changes nothing."""

    if verdict is None or not guards():
        return ""
    token = secrets.token_urlsafe(12)
    now = time.time()
    with _lock:
        for old in [k for k, (at, _) in _heard.items()
                    if now - at > VERDICT_SECONDS]:
            _heard.pop(old, None)
        _heard[token] = (now, verdict)
    return token


def take(token: Any) -> Optional[dict]:
    """The verdict kept for TOKEN, once: None if there is none."""

    if not isinstance(token, str) or not token:
        return None
    with _lock:
        got = _heard.pop(token, None)
    if got is None or not guards() or time.time() - got[0] > VERDICT_SECONDS:
        return None
    return got[1]


# ------------------------------------------------------------ wake word


def wake_check(pcm: bytes) -> str:
    """With knowing voices used for the wake word only, whose voice said
    the wake word in PCM: "owner", "known" (someone else Flash knows),
    "stranger" (a voice it does not know at all), or "" when it can't
    tell or this is not what knowing voices is for."""

    if not helps_wake():
        return ""
    verdict = identify(pcm)
    if verdict is None:
        return ""
    if verdict.get("owner"):
        return "owner"
    if verdict.get("id"):
        return "known"
    return "stranger" if verdict.get("who") == "guest" else ""


# ---------------------------------------------------------------- turns


def limited(speaker: Optional[dict]) -> bool:
    """Whether a turn said by SPEAKER gets a guest's tools only."""

    return bool(speaker) and not speaker.get("trusted") and guards()


def turn_note(speaker: Optional[dict]) -> str:
    """For the model, with what was said: who said it, when it was not the
    owner. "" for the owner or a turn nobody heard."""

    if not speaker or speaker.get("owner") or not guards():
        return ""
    who = str(speaker.get("who") or "")
    if speaker.get("trusted"):
        return (f"(Said by {who}, of the household, whom the user trusts "
                "with everything. Talk to them by name.)")
    private = ("Do not read out or share the user's mail, messages, "
               "calendar, notes, memories or files, and do not unlock, "
               "disarm or open anything.")
    if who == "unsure":
        return ("(Flash could not tell who said this: too little was said, "
                "or it was close to a voice it knows without reaching it. "
                f"Until they say more, treat them as a guest. {private} If "
                "they ask for one of those, ask them to say it again a "
                "little longer, or to type it.)")
    if who == "guest":
        return ("(Said by a guest: a voice Flash does not know. Help them "
                f"with ordinary things. {private})")
    return (f"(Said by {who}, of the household. {private} Talk to them by "
            "name.)")


def refusal(speaker: dict) -> str:
    """What a tool says back when a guest's turn asks for it."""

    who = str(speaker.get("who") or "")
    if who == "unsure":
        return ("Not done: Flash could not tell who was talking, and only "
                "the owner can ask for this by voice. Ask them to say it "
                "again a little longer, or to type it.")
    return ("Not done: only the owner can ask for this by voice, and this "
            f"was {'a guest' if who == 'guest' else who}. Tell them "
            "kindly it isn't something you can do for them.")
