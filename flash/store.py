"""The extension store: catalogs of extensions to browse and install.

A catalog is a plain JSON file anyone can publish. It lists extensions
by their install source, with an icon, pictures and a few words each,
and Flash draws it as a store page. A catalog only points the way: an
extension still installs from its own source, shown and confirmed first
like any other, and any github@ address installs whether a catalog lists
it or not.

The official catalog is the file `flash/web/store/catalog.json` in
Flash's own repository. Flash reads it from the branch it updates from,
so a new listing reaches everyone without a release, and falls back to
the copy that came with this install. Other catalogs are added by their
address in Settings (FLASH_CATALOGS) and shown beside it.

An extension whose source is in the official owner's GitHub account
carries the Official tag, whichever catalog lists it.

Network failures never raise here: a catalog that can't be read comes
back with its problem in words.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Optional

from .version import REPO

# Where the catalog that comes with Flash lives, and its pictures, served
# by the web page under /static/store/.
STORE_DIR = Path(__file__).parent / "web" / "store"
OFFICIAL_FILE = STORE_DIR / "catalog.json"
OFFICIAL_PATH = "flash/web/store/catalog.json"
OFFICIAL_ID = "official"
# Whose extensions are official: the account Flash itself comes from.
OFFICIAL_OWNER = REPO.split("/", 1)[0]

# Other catalogs, by address, separated by commas.
SETTING = "FLASH_CATALOGS"
# A catalog file at the top of a repository, for github@owner/repo.
REPO_FILE = "flash-catalog.json"
MAX_CATALOGS = 12

_TIMEOUT = 6
_MAX_BYTES = 512_000
# Read again after this long; a failed read is tried again sooner.
_FRESH_SECONDS = 600
_RETRY_SECONDS = 60

_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_GITHUB_RE = re.compile(
    r"^github@([A-Za-z0-9-]{1,39})/([A-Za-z0-9._-]{1,100})"
    r"(?:#([A-Za-z0-9._/-]{1,100}))?$")
_IMAGE_TYPES = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg")
MAX_SCREENSHOTS = 8
MAX_ENTRIES = 200

_lock = threading.Lock()
_cache: dict[str, tuple[float, dict]] = {}


class StoreError(ValueError):
    """A catalog address or listing that can't be used."""


# ----------------------------------------------------------- catalogs kept


def added() -> list[str]:
    """The addresses of the catalogs added in Settings, in order."""

    found = []
    for part in os.environ.get(SETTING, "").split(","):
        part = part.strip()
        if part and part not in found:
            found.append(part)
    return found[:MAX_CATALOGS]


def normalize(address: str) -> str:
    """ADDRESS as it is kept: an https address of a JSON file, or
    github@owner/repo (#branch) for a repository's flash-catalog.json."""

    address = (address or "").strip()
    if not address:
        raise StoreError("Type a catalog's address.")
    if address.lower().startswith("github@"):
        found = _GITHUB_RE.match("github@" + address[7:].removesuffix("/"))
        if not found:
            raise StoreError(
                f"{address!r} is not github@owner/repo (#branch).")
        owner, repo, branch = found.groups()
        repo = repo.removesuffix(".git")
        return f"github@{owner}/{repo}" + (f"#{branch}" if branch else "")
    where = urllib.parse.urlsplit(address)
    if where.scheme != "https" or not where.hostname or where.username \
            or where.password:
        raise StoreError(
            "A catalog's address starts https:// (or is "
            "github@owner/repo for one kept in a repository).")
    if "," in address or any(c.isspace() for c in address):
        raise StoreError("A catalog's address has no commas or spaces.")
    return address


def add(address: str) -> str:
    """Keep the catalog at ADDRESS, shown beside the official one."""

    address = normalize(address)
    if address == official_url():
        raise StoreError("That is the official catalog; it is always on.")
    now = added()
    if address in now:
        raise StoreError("That catalog is already added.")
    if len(now) >= MAX_CATALOGS:
        raise StoreError(f"Up to {MAX_CATALOGS} catalogs can be added.")
    _save(now + [address])
    return address


def remove(address: str) -> None:
    """Stop showing the catalog at ADDRESS."""

    now = added()
    wanted = address.strip()
    if wanted not in now:
        try:
            wanted = normalize(wanted)
        except StoreError:
            pass
    if wanted not in now:
        raise StoreError("That catalog isn't added.")
    _save([a for a in now if a != wanted])
    with _lock:
        _cache.pop(wanted, None)


def _save(addresses: list[str]) -> None:
    from . import ai

    ai.set_config_var(SETTING, ",".join(addresses))
    os.environ[SETTING] = ",".join(addresses)


# --------------------------------------------------------------- reading


def official_url() -> str:
    """The official catalog in Flash's repository, on the branch this
    Flash updates from."""

    from . import updater

    branch = updater.channel()
    return (f"https://raw.githubusercontent.com/{REPO}/"
            f"{urllib.parse.quote(branch, safe='/')}/{OFFICIAL_PATH}")


def file_url(address: str) -> str:
    """Where the catalog at ADDRESS is read from."""

    found = _GITHUB_RE.match(address)
    if found:
        owner, repo, branch = found.groups()
        return (f"https://raw.githubusercontent.com/{owner}/{repo}/"
                f"{urllib.parse.quote(branch or 'HEAD', safe='/')}/"
                f"{REPO_FILE}")
    return address


def _fetch(url: str) -> Any:
    request = urllib.request.Request(  # nosec B310 -- https only
        url, headers={"Accept": "application/json",
                      "User-Agent": "flash-store"})
    if not url.startswith("https://"):
        raise StoreError("Only https addresses are read.")
    try:
        with urllib.request.urlopen(  # nosec B310
                request, timeout=_TIMEOUT) as answer:
            body = answer.read(_MAX_BYTES + 1)
    except urllib.error.HTTPError as exc:
        raise StoreError(
            "Not found there." if exc.code == 404
            else f"The address answered {exc.code}.") from None
    except (OSError, ValueError) as exc:
        raise StoreError(f"Could not reach it ({exc}).") from None
    if len(body) > _MAX_BYTES:
        raise StoreError("The file is too big to be a catalog.")
    try:
        return json.loads(body.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError):
        raise StoreError("It isn't a JSON file.") from None


def _text(value: Any, limit: int) -> str:
    text = " ".join(str(value or "").split())
    return text[:limit].rstrip()


def _image(value: Any, base: str) -> str:
    """An image's address from a catalog, made whole against BASE: only
    https pictures, or the store's own when BASE is."""

    value = str(value or "").strip()
    if not value or any(c.isspace() for c in value):
        return ""
    whole = urllib.parse.urljoin(base, value)
    path = urllib.parse.urlsplit(whole).path.lower()
    if not path.endswith(_IMAGE_TYPES):
        return ""
    if whole.startswith("https://") or (
            base.startswith("/static/store/")
            and whole.startswith("/static/store/") and ".." not in whole):
        return whole
    return ""


def is_official(source: str) -> bool:
    """Whether SOURCE installs from the official owner's own account."""

    found = _GITHUB_RE.match((source or "").strip())
    return bool(found) and found.group(1).lower() == OFFICIAL_OWNER.lower()


def repo_page(source: str) -> str:
    found = _GITHUB_RE.match((source or "").strip())
    if not found:
        return ""
    owner, repo, branch = found.groups()
    return f"https://github.com/{owner}/{repo}" + (
        f"/tree/{branch}" if branch else "")


def parse(data: Any, base: str, official: bool = False) -> dict:
    """A catalog file as the store shows it, checked: what doesn't fit
    is left out, never guessed at."""

    if not isinstance(data, dict) or not isinstance(
            data.get("extensions"), list):
        raise StoreError("It isn't a catalog: no list of extensions.")
    entries = []
    seen = set()
    for item in data["extensions"][:MAX_ENTRIES]:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip().lower()
        source = str(item.get("source") or "").strip()
        # A catalog points at repositories, never at this computer's
        # folders or files.
        if not _NAME_RE.match(name) or name in seen or not (
                _GITHUB_RE.match(source) or source.startswith(
                    ("git@https://", "git@ssh://"))):
            continue
        seen.add(name)
        shots = [_image(s, base) for s in
                 (item.get("screenshots") or [])[:MAX_SCREENSHOTS]
                 if isinstance(s, str)]
        entries.append({
            "name": name,
            "title": _text(item.get("title"), 60) or name,
            "source": source,
            "blurb": _text(item.get("blurb"), 140),
            "about": _text(item.get("about"), 1200),
            "category": _text(item.get("category"), 30),
            "by": _text(item.get("by"), 60),
            "version": _text(item.get("version"), 20),
            "icon": _image(item.get("icon"), base),
            "screenshots": [s for s in shots if s],
            "official": is_official(source),
            "page": repo_page(source),
        })
    return {
        "name": _text(data.get("name"), 60)
        or ("Flash" if official else "Catalog"),
        "about": _text(data.get("about"), 300),
        "extensions": entries,
    }


def _bundled() -> dict:
    data = json.loads(OFFICIAL_FILE.read_text(encoding="utf-8"))
    return parse(data, "/static/store/catalog.json", official=True)


def read(address: str, *, fresh: bool = False) -> dict:
    """One catalog: {id, address, official, name, about, extensions,
    ok, problem}. The official one is OFFICIAL_ID."""

    official = address == OFFICIAL_ID
    url = official_url() if official else file_url(address)
    now = time.monotonic()
    with _lock:
        kept = _cache.get(address)
    if kept and not fresh and now < kept[0]:
        return kept[1]
    found: dict = {"id": address, "address": url if official else address,
                   "official": official, "ok": True, "problem": ""}
    try:
        found.update(parse(_fetch(url), url, official=official))
        wait = _FRESH_SECONDS
    except StoreError as exc:
        wait = _RETRY_SECONDS
        if official:
            # The copy that came with Flash, when the repository's can't
            # be read (offline, or a branch without the file yet).
            found.update(_bundled())
            found["problem"] = ""
        else:
            found.update({"name": _host(address), "about": "",
                          "extensions": [], "ok": False,
                          "problem": str(exc)})
    with _lock:
        _cache[address] = (now + wait, found)
    return found


def _host(address: str) -> str:
    found = _GITHUB_RE.match(address)
    if found:
        return f"{found.group(1)}/{found.group(2)}"
    return urllib.parse.urlsplit(address).hostname or address


def catalogs(*, fresh: bool = False) -> list[dict]:
    """The official catalog, then each one added, as the store shows
    them, with what is installed marked."""

    from . import extensions

    have = {e.name: e for e in extensions.installed()}
    found = []
    for address in [OFFICIAL_ID] + added():
        listed = read(address, fresh=fresh)
        shown = dict(listed)
        shown["extensions"] = [_mark(e, have.get(e["name"]))
                               for e in listed.get("extensions") or []]
        found.append(shown)
    return found


def _mark(entry: dict, ext: Any) -> dict:
    marked = dict(entry)
    marked["installed"] = ext is not None
    marked["installed_version"] = getattr(ext, "version", "") or ""
    # Installed under its name from somewhere else: another extension
    # of the same name, which this one would replace.
    marked["other_source"] = bool(
        ext is not None and getattr(ext, "source", "")
        and _same(getattr(ext, "source", "")) != _same(entry["source"]))
    return marked


def _same(source: str) -> str:
    return source.strip().lower().removesuffix(".git")


def find(name: str) -> Optional[dict]:
    """The listing called NAME, the official catalog's first."""

    for listed in catalogs():
        for entry in listed["extensions"]:
            if entry["name"] == name:
                return entry
    return None


# ------------------------------------------------------------- the preview


def preview(source: str) -> dict:
    """What an extension adds, read from its manifest in its repository
    without fetching it: its own words, its commands, tools and models.
    Only for github@ sources; others are shown once fetched to install."""

    found = _GITHUB_RE.match((source or "").strip())
    if not found:
        raise StoreError("Shown when it's fetched to install.")
    owner, repo, branch = found.groups()
    url = (f"https://raw.githubusercontent.com/{owner}/{repo}/"
           f"{urllib.parse.quote(branch or 'HEAD', safe='/')}/"
           "flash-extension.json")
    data = _fetch(url)
    if not isinstance(data, dict):
        raise StoreError("Its manifest isn't a JSON object.")
    return summarize(data)


def _names(items: Any, key: str = "name") -> list[str]:
    if not isinstance(items, list):
        return []
    found = []
    for item in items:
        if isinstance(item, dict) and item.get(key):
            found.append(_text(item.get(key), 40))
        elif isinstance(item, str):
            found.append(_text(item, 40))
    return found[:24]


def summarize(manifest: dict) -> dict:
    """A manifest as a few lists of what it adds."""

    adds = []

    def put(label: str, items: list[str]) -> None:
        if items:
            adds.append({"label": label, "items": items})

    commands = manifest.get("commands")
    put("Commands", ["/" + n.lstrip("/") for n in (
        _names(commands) if isinstance(commands, list)
        else list(commands)[:24] if isinstance(commands, dict) else [])])
    put("Tools", _names(manifest.get("tools")))
    put("Models", _names(manifest.get("providers")))
    put("System One", _names(manifest.get("system_one")))
    put("Email", _names(manifest.get("mail"), "label")
        or _names(manifest.get("mail")))
    put("Pages", _names(manifest.get("ui"), "title")
        or _names(manifest.get("ui"), "id"))
    put("Settings", _names(manifest.get("settings"), "label"))
    extras = []
    if manifest.get("device"):
        extras.append("Pairs a device")
    if manifest.get("network"):
        extras.append("Talks over the network")
    if manifest.get("services"):
        extras.append("Runs a service in the background")
    if manifest.get("prompt"):
        extras.append("Adds to what Flash is told every turn")
    if manifest.get("backgrounds"):
        extras.append("Backgrounds")
    if manifest.get("voice") or manifest.get("speaker"):
        extras.append("Voice")
    if manifest.get("events"):
        extras.append("Hears what Flash is doing")
    put("Also", extras)
    return {
        "name": _text(manifest.get("name"), 64),
        "description": _text(manifest.get("description"), 600),
        "version": _text(manifest.get("version"), 20),
        "adds": adds,
    }


def forget() -> None:
    """Read every catalog again next time (tests, and Refresh)."""

    with _lock:
        _cache.clear()
