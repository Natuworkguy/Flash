"""The extension store: catalogs of extensions to browse and install.

A catalog is a plain JSON file anyone can publish. It lists extensions
by their install source, with an icon, pictures and a few words each,
and Flash draws it as a store page. A catalog only points the way: an
extension still installs from its own source, shown and confirmed first
like any other, and any github@ address installs whether a catalog lists
it or not.

The official catalog (the Approved list) is `catalog.json` in its own
repository, flash-catalog, so it changes without a new Flash. It is
signed: `catalog.json.sig` beside it is an Ed25519 signature of the
file's exact bytes, by a key whose public half ships with Flash
(web/store/catalog-keys.txt). A catalog that doesn't carry a good
signature is never used, wherever it came from or whatever sits between,
so nobody can slip in a list that points at a fake extension. Each
signed catalog has a "serial" that only goes up: an older one, even
signed, isn't taken once a newer one has been, so an old list can't be
replayed either. The last good one is kept on this computer, and the
copy that came with Flash is used when there is none.

Other catalogs are added by their address in Settings (FLASH_CATALOGS)
and shown beside it. They can't approve anything, and a listing there
that takes the name of an approved extension from another repository is
left out.

Every extension in the official catalog is approved by XN Software.
Those XN Software makes itself are marked "official": true there and
carry the Official tag; the rest are community extensions, each locked
to the one commit that was approved ("commit"), so what installs is what
was looked at. An extension can bring its own icon ("icon" in its
manifest), shown in place of the catalog's.

Network failures never raise here: a catalog that can't be read comes
back with its problem in words.
"""

from __future__ import annotations

import base64
import contextlib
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

from .paths import FLASH_DIR
from .version import REPO

# Where the catalog that comes with Flash lives, and its pictures, served
# by the web page under /static/store/.
STORE_DIR = Path(__file__).parent / "web" / "store"
OFFICIAL_FILE = STORE_DIR / "catalog.json"
OFFICIAL_ID = "official"
# Whose extensions are official: the account Flash itself comes from.
OFFICIAL_OWNER = REPO.split("/", 1)[0]
# The Approved list's own repository, read from its main branch.
CATALOG_REPO = f"{OFFICIAL_OWNER}/flash-catalog"
OFFICIAL_URL = (f"https://raw.githubusercontent.com/{CATALOG_REPO}/main/"
                "catalog.json")
SIGNATURE_URL = OFFICIAL_URL + ".sig"
# The public keys a signed catalog is checked against, one to a line.
KEYS_FILE = STORE_DIR / "catalog-keys.txt"
# The last signed catalog taken, and its signature, kept here.
KEPT_DIR = FLASH_DIR / "store"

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
_COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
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
    """The official catalog, in its own repository."""

    return OFFICIAL_URL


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
    try:
        return json.loads(_fetch_raw(url).decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError):
        raise StoreError("It isn't a JSON file.") from None


def _fetch_raw(url: str) -> bytes:
    """The bytes at URL, an https address, up to the catalog limit."""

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
    return body


# --------------------------------------------------------- the signature


def trusted_keys() -> list[bytes]:
    """The Ed25519 public keys a catalog may be signed with: each line
    of KEYS_FILE that isn't empty or a # note, in base64."""

    found = []
    try:
        lines = KEYS_FILE.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    for line in lines:
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        try:
            key = base64.b64decode(line, validate=True)
        except ValueError:
            continue
        if len(key) == 32:
            found.append(key)
    return found


def verify(body: bytes, signature: bytes, keys: Optional[list] = None
           ) -> bool:
    """Whether SIGNATURE (base64, as in catalog.json.sig) is one of KEYS
    (the trusted ones) signing exactly BODY."""

    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import (
        Ed25519PublicKey)

    try:
        raw = base64.b64decode(signature.strip(), validate=True)
    except ValueError:
        return False
    if len(raw) != 64:
        return False
    for key in trusted_keys() if keys is None else keys:
        try:
            Ed25519PublicKey.from_public_bytes(key).verify(raw, body)
            return True
        except (InvalidSignature, ValueError):
            continue
    return False


def _serial(data: Any) -> int:
    value = data.get("serial") if isinstance(data, dict) else None
    return value if isinstance(value, int) and value >= 0 else 0


def _kept() -> Optional[tuple[bytes, bytes]]:
    try:
        return ((KEPT_DIR / "catalog.json").read_bytes(),
                (KEPT_DIR / "catalog.json.sig").read_bytes())
    except OSError:
        return None


def _keep(body: bytes, signature: bytes) -> None:
    try:
        KEPT_DIR.mkdir(parents=True, exist_ok=True)
        for name, data in (("catalog.json", body),
                           ("catalog.json.sig", signature)):
            part = KEPT_DIR / (name + ".part")
            part.write_bytes(data)
            part.replace(KEPT_DIR / name)
    except OSError:
        pass


def _signed(body: bytes, signature: bytes) -> Any:
    """BODY's catalog when SIGNATURE is good, else StoreError."""

    if not verify(body, signature):
        raise StoreError("The Approved list didn't carry a good signature, "
                         "so it wasn't used.")
    try:
        return json.loads(body.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError):
        raise StoreError("The Approved list isn't a JSON file.") from None


def _official() -> tuple[Any, str, str]:
    """The Approved list to show: (data, base for its pictures, problem).
    The online one when it is signed and no older than the last taken,
    else the last taken, else the copy that came with Flash."""

    bundled = json.loads(OFFICIAL_FILE.read_text(encoding="utf-8"))
    kept = None
    have = _kept()
    if have:
        with contextlib.suppress(StoreError):
            kept = _signed(*have)
    floor = max(_serial(bundled), _serial(kept))
    problem = ""
    try:
        body = _fetch_raw(OFFICIAL_URL)
        signature = _fetch_raw(SIGNATURE_URL)
        data = _signed(body, signature)
        if _serial(data) < floor:
            raise StoreError("The Approved list online is older than one "
                             "already taken, so it wasn't used.")
        if kept is None or body != have[0]:
            _keep(body, signature)
        return data, OFFICIAL_URL, ""
    except StoreError as exc:
        problem = str(exc)
    if kept is not None and _serial(kept) >= _serial(bundled):
        return kept, OFFICIAL_URL, problem
    return bundled, "/static/store/catalog.json", problem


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


def _repo_of(source: str) -> str:
    """owner/repo of a github@ SOURCE, in lower case, without its #."""

    found = _GITHUB_RE.match((source or "").strip())
    return f"{found.group(1)}/{found.group(2)}".lower() if found else ""


def is_official(source: str) -> bool:
    """Whether SOURCE is an extension XN Software makes: one the official
    catalog marks official."""

    repo = _repo_of(source)
    if not repo:
        return False
    listed = read(OFFICIAL_ID).get("extensions") or []
    return any(e.get("official") and _repo_of(e["source"]) == repo
               for e in listed)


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
        mark = official and item.get("official") is True
        if official and not mark:
            # A community extension is approved as one commit, and
            # installs as exactly that.
            commit = str(item.get("commit") or "").strip().lower()
            if not _COMMIT_RE.match(commit) or not _GITHUB_RE.match(source):
                continue
            source = source.partition("#")[0] + "#" + commit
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
            "official": mark,
            # In the official catalog: approved by XN Software.
            "approved": official,
            "commit": source.partition("#")[2] if official and not mark
            else "",
            "page": repo_page(source),
        })
    return {
        "name": "Approved" if official
        else _text(data.get("name"), 60) or "Catalog",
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
    if official:
        data, base, problem = _official()
        found.update(parse(data, base, official=True))
        # Said when the list shown isn't the newest signed one: offline,
        # or one that didn't pass its check.
        found["problem"] = problem
        wait = _RETRY_SECONDS if problem else _FRESH_SECONDS
        with _lock:
            _cache[address] = (now + wait, found)
        return found
    try:
        found.update(parse(_fetch(url), url, official=official))
        wait = _FRESH_SECONDS
    except StoreError as exc:
        wait = _RETRY_SECONDS
        if official:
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
    approved: dict[str, str] = {}
    for address in [OFFICIAL_ID] + added():
        listed = read(address, fresh=fresh)
        shown = dict(listed)
        entries = listed.get("extensions") or []
        if address == OFFICIAL_ID:
            approved = {e["name"]: _repo_of(e["source"]) or e["source"]
                        for e in entries}
        else:
            # Another catalog's listing under an approved extension's
            # name, from somewhere else: a look-alike, left out.
            entries = [e for e in entries if e["name"] not in approved
                       or approved[e["name"]] == (
                           _repo_of(e["source"]) or e["source"])]
        shown["extensions"] = [_mark(e, have.get(e["name"]))
                               for e in entries]
        _with_own_icons(shown["extensions"])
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


_manifests: dict[str, tuple[float, Any]] = {}


def _raw_base(source: str) -> str:
    """Where SOURCE's files are read from, at its branch or commit."""

    found = _GITHUB_RE.match((source or "").strip())
    if not found:
        raise StoreError("Shown when it's fetched to install.")
    owner, repo, branch = found.groups()
    return (f"https://raw.githubusercontent.com/{owner}/{repo}/"
            f"{urllib.parse.quote(branch or 'HEAD', safe='/')}/")


def manifest(source: str, *, fresh: bool = False) -> dict:
    """SOURCE's flash-extension.json, read from its repository without
    fetching it, kept for a while like a catalog."""

    base = _raw_base(source)
    now = time.monotonic()
    with _lock:
        kept = _manifests.get(base)
    if kept and not fresh and now < kept[0]:
        if isinstance(kept[1], StoreError):
            raise kept[1]
        return kept[1]
    try:
        data = _fetch(base + "flash-extension.json")
        if not isinstance(data, dict):
            raise StoreError("Its manifest isn't a JSON object.")
        found, wait = data, _FRESH_SECONDS
    except StoreError as exc:
        found, wait = exc, _RETRY_SECONDS
    with _lock:
        _manifests[base] = (now + wait, found)
    if isinstance(found, StoreError):
        raise found
    return found


def current_source(source: str) -> str:
    """Where an extension installed from SOURCE updates from. The same,
    except for a community extension locked to a commit the Approved
    list no longer names: that one moves to the commit approved now."""

    found = _GITHUB_RE.match((source or "").strip())
    if not found or not _COMMIT_RE.match(found.group(3) or ""):
        return source
    repo = _repo_of(source)
    for entry in read(OFFICIAL_ID).get("extensions") or []:
        if not entry["official"] and _repo_of(entry["source"]) == repo:
            return entry["source"]
    return source


def latest_version(source: str) -> str:
    """The version an extension installed from SOURCE would update to,
    read from its manifest in its repository (github@ sources only:
    StoreError for others, which have to be fetched to know)."""

    data = manifest(current_source(source), fresh=True)
    return _text(data.get("version"), 40)


def own_icon(source: str, data: dict) -> str:
    """The picture an extension names as its own in its manifest, as an
    address, or ""."""

    icon = data.get("icon")
    if not isinstance(icon, str) or ".." in icon or icon.startswith("/"):
        return ""
    return _image(icon, _raw_base(source))


def preview(source: str) -> dict:
    """What an extension adds, read from its manifest in its repository
    without fetching it: its own words, its commands, tools and models.
    Only for github@ sources; others are shown once fetched to install."""

    data = manifest(source)
    found = summarize(data)
    found["icon"] = own_icon(source, data)
    return found


def _with_own_icons(entries: list[dict]) -> None:
    """Each listing's icon, the extension's own where its manifest names
    one: read side by side, and kept, so the store opens quickly."""

    from concurrent.futures import ThreadPoolExecutor

    def look(entry: dict) -> None:
        try:
            icon = own_icon(entry["source"], manifest(entry["source"]))
        except StoreError:
            return
        if icon:
            entry["icon"] = icon

    github = [e for e in entries if _GITHUB_RE.match(e["source"])]
    if github:
        with ThreadPoolExecutor(max_workers=min(8, len(github))) as pool:
            list(pool.map(look, github))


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
        _manifests.clear()
