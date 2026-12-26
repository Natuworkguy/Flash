"""One Flash, shared by a team of people.

Off until the owner turns it on, and then everything that was there is
still the owner's: their chats, projects, memory and look, as before.
Each person the owner invites gets an account of their own, a name and
a password, and signs in with it at this Flash's address. What they
make is theirs: their chats and projects are private to them until they
share one with the team, and their memory, the profile Flash keeps of
them and the page's look are their own.

Three roles. The owner is whoever opened Flash's own link (the computer
it runs on is theirs), and there is one. An admin invites people and
changes Flash's settings. A member uses Flash: chats, projects, memory,
within the permission mode the owner allows members, so a member's
turn never runs commands with less asking than the owner chose.

Who a request or a turn is for is kept on the thread doing it (acting),
so the code deep inside, a chat looked up, a memory read, can tell
without being handed a person at every step. A thread that never set
one is Flash itself, at work for nobody in particular, and is held back
from nothing.
"""

from __future__ import annotations

import contextlib
import functools
import hashlib
import json
import secrets
import threading
import time
from pathlib import Path
from typing import Any, Optional

from . import paths, workspace

FILE = "people.json"

OWNER = "owner"
ADMIN = "admin"
MEMBER = "member"
# Somebody Flash could not tell: a voice it does not know at a device
# everyone in the place uses. Nobody's account, so nobody's things.
GUEST = "guest"
ROLES = (OWNER, ADMIN, MEMBER)

# The modes, from the most asking to the least, as tools.TURN_MODES.
MODES = ("ask", "careful", "auto", "ultra")
# What a member's turns go by at most, until the owner says otherwise.
MEMBER_MODE = "careful"

NAME_CHARS = 40
PASSWORD_MIN = 8
PASSWORD_MAX = 200
# Hashing a password this many times makes each guess at a stolen file
# slow, and a sign-in still quick.
ROUNDS = 240_000
# How long an invite lasts, unused.
INVITE_DAYS = 7
MAX_PEOPLE = 50
MAX_INVITES = 20
# Wrong passwords: this many from one address in WINDOW seconds, and the
# address waits out the rest of the window.
TRIES = 5
WINDOW = 10 * 60


class TeamError(ValueError):
    """Something about the team that can't be done, said for the page."""


_lock = threading.RLock()
_tried: dict[str, list[float]] = {}
_acting = threading.local()


# Who is asking ----------------------------------------------------------


@contextlib.contextmanager
def acting(person: Optional[str], voice: Optional[dict] = None,
           device: str = ""):
    """Do what follows on this thread for PERSON (an id, OWNER, GUEST, or
    None for Flash itself). VOICE: only a voice at a shared device says it
    is them, with what is needed to ask them (see by_voice). DEVICE: the
    shared device the request came from."""

    before = _context()
    _acting.person, _acting.voice, _acting.device = person, voice, device
    try:
        yield
    finally:
        _acting.person, _acting.voice, _acting.device = before


def _context() -> tuple:
    return (getattr(_acting, "person", None),
            getattr(_acting, "voice", None),
            getattr(_acting, "device", ""))


def set_acting(person: Optional[str], device: str = "") -> None:
    """For a request handler, whose thread serves one request at a time."""

    _acting.person, _acting.voice, _acting.device = person, None, device


def current() -> Optional[str]:
    """Who this thread works for: a person's id, OWNER, GUEST, or None."""

    return getattr(_acting, "person", None)


def by_voice() -> Optional[dict]:
    """When only a voice says who this thread works for: {"device": where
    it was heard, "said": the words, "sure": how sure, "seen": whether a
    face helped, "ok": they have said yes on a screen of their own, "ask":
    a function that asks them there}. None for somebody signed in."""

    return getattr(_acting, "voice", None)


def device() -> str:
    """The shared device this thread's request came from, or ""."""

    return getattr(_acting, "device", "")


def bound(work):
    """WORK, to run on another thread for whoever this one works for. A
    new thread otherwise works for nobody, whom nothing is kept from."""

    person, voice, where = _context()

    @functools.wraps(work)
    def run(*args, **kwargs):
        with acting(person, voice, where):
            return work(*args, **kwargs)

    return run


# The file ---------------------------------------------------------------


def _path() -> Path:
    return workspace.store() / FILE


# The file as last read, by where it is and when it changed: read for
# every event a page is sent, so not read again until it changes.
_cache: dict = {}


def _load() -> dict:
    path = _path()
    try:
        stat = path.stat()
    except OSError:
        return {}
    stamp = (str(path), stat.st_mtime_ns, stat.st_size)
    if _cache.get("stamp") != stamp:
        try:
            found = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            found = {}
        _cache.update(stamp=stamp, data=found)
    return json.loads(json.dumps(_cache["data"]))


def _read() -> dict:
    found = _load()
    if not isinstance(found, dict):
        found = {}
    found.setdefault("on", False)
    found.setdefault("owner_name", "")
    found["people"] = {
        k: v for k, v in dict(found.get("people") or {}).items()
        if isinstance(v, dict) and v.get("role") in (ADMIN, MEMBER)
    }
    found["invites"] = {
        k: v for k, v in dict(found.get("invites") or {}).items()
        if isinstance(v, dict) and float(v.get("until") or 0) > time.time()
    }
    if found.get("member_mode") not in MODES:
        found["member_mode"] = MEMBER_MODE
    return found


def _write(data: dict) -> None:
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_suffix(".json.partial")
    partial.write_text(json.dumps(data, indent=1), encoding="utf-8")
    with contextlib.suppress(OSError):
        partial.chmod(0o600)
    paths.replace(partial, path)
    _cache.clear()


def enabled() -> bool:
    """Whether this Flash is shared by a team at all."""

    return bool(_read().get("on"))


# People -----------------------------------------------------------------


def _clean_name(name: Any) -> str:
    return " ".join(str(name or "").split())[:NAME_CHARS]


def _hash(password: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8", "replace"), bytes.fromhex(salt),
        ROUNDS).hex()


def _check_password(password: Any) -> str:
    password = str(password or "")
    if len(password) < PASSWORD_MIN:
        raise TeamError(
            f"A password needs at least {PASSWORD_MIN} characters.")
    if len(password) > PASSWORD_MAX:
        raise TeamError("That password is too long.")
    return password


def role_of(person: Optional[str]) -> str:
    """PERSON's role, OWNER for the owner (and for Flash itself), "" for
    nobody this Flash knows."""

    if person is None or person == OWNER:
        return OWNER
    if person == GUEST:
        return ""
    found = _read()["people"].get(person)
    return found["role"] if found else ""


def name_of(person: Optional[str]) -> str:
    if person is None or person == OWNER:
        return _read().get("owner_name") or "The owner"
    if person == GUEST:
        return "A visitor"
    found = _read()["people"].get(person)
    return found.get("name", "") if found else ""


def own_folder_only(person: Optional[str] = None) -> bool:
    """An account may only use its own file area, not the host or shares."""
    person = current() if person is None else person
    if not enabled() or person in (None, OWNER, GUEST):
        return False
    found = _read()["people"].get(person, {})
    return bool(found.get("own_folder_only", found.get("role") == MEMBER))


def hide_paths(person: Optional[str] = None) -> bool:
    person = current() if person is None else person
    if not enabled() or person in (None, OWNER, GUEST):
        return False
    found = _read()["people"].get(person, {})
    return bool(found.get("hide_paths", found.get("role") == MEMBER))


def set_file_access(by: Optional[str], person: str, *,
                    own_only: Optional[bool] = None,
                    hide: Optional[bool] = None) -> None:
    if role_of(by) != OWNER:
        raise TeamError("Only the owner decides a person's file access.")
    if any(v is not None and not isinstance(v, bool)
           for v in (own_only, hide)):
        raise TeamError("Choose whether each file permission is on.")
    with _lock:
        data = _read()
        found = data["people"].get(person)
        if found is None:
            raise TeamError("That person isn't on the team.")
        if own_only is not None:
            found["own_folder_only"] = bool(own_only)
            if own_only:
                data["invites"] = {
                    k: v for k, v in data["invites"].items()
                    if v.get("by") != person}
        if hide is not None:
            found["hide_paths"] = bool(hide)
        _write(data)


def is_admin(person: Optional[str] = None) -> bool:
    """Whether PERSON (this thread's, by default) may run Flash: the owner
    or an admin. Always so while there is no team."""

    if not enabled():
        return True
    if person is None:
        person = current()
    return not own_folder_only(person) and role_of(person) in (OWNER, ADMIN)


def known(person: str) -> bool:
    return bool(role_of(person))


def _can_view_people(data: dict, person: str) -> bool:
    """Owner always sees everyone; an explicit account choice wins over
    its role's default. Unknown accounts cannot see the roster."""
    if person == OWNER:
        return True
    found = data["people"].get(person)
    if found is None:
        return False
    choice = found.get("see_people")
    if isinstance(choice, bool):
        return choice
    roles = data.get("people_visibility") or {}
    return not isinstance(roles, dict) or roles.get(found["role"]) is not False


def can_view_people(person: Optional[str] = None) -> bool:
    """Whether this account may see the other people using Flash."""
    if person is None:
        person = current() or OWNER
    return _can_view_people(_read(), person)


def visibility_settings() -> dict:
    """Owner-facing settings, without account credentials."""
    data = _read()
    roles = data.get("people_visibility") or {}
    if not isinstance(roles, dict):
        roles = {}
    return {
        "roles": {role: roles.get(role) is not False
                  for role in (ADMIN, MEMBER)},
        "person": {pid: p["see_people"]
                   for pid, p in data["people"].items()
                   if isinstance(p.get("see_people"), bool)},
    }


def set_people_visibility(by: Optional[str], *, on: Optional[bool],
                          person: str = "", role: str = "") -> None:
    """Decide who sees the roster. None restores the inherited default."""
    if by not in (None, OWNER):
        raise TeamError("Only the owner decides who sees other people.")
    if bool(person) == bool(role):
        raise TeamError("Pick one person or one role.")
    if on is not None and not isinstance(on, bool):
        raise TeamError("Choose whether other people are visible.")
    with _lock:
        data = _read()
        if person:
            found = data["people"].get(person)
            if found is None:
                raise TeamError("That person isn't on the team.")
            if on is None:
                found.pop("see_people", None)
            else:
                found["see_people"] = on
        else:
            if role not in (ADMIN, MEMBER):
                raise TeamError("Choose admins or members.")
            roles = data.get("people_visibility")
            if not isinstance(roles, dict):
                roles = {}
                data["people_visibility"] = roles
            if on is None:
                roles.pop(role, None)
            else:
                roles[role] = on

        # An admin losing the roster may not use old invites to create
        # another account and then view the roster from there.
        data["invites"] = {
            key: invite for key, invite in data["invites"].items()
            if _can_view_people(data, invite.get("by") or OWNER)
        }
        _write(data)


def listing_for_viewer() -> list[dict]:
    """The roster sent to a page, not an internal account inventory."""
    person = current() or OWNER
    shown = listing()
    if can_view_people(person):
        return shown
    return [p for p in shown if p["id"] == person]


def listing() -> list[dict]:
    """Everyone, the owner first, as the page shows them."""

    data = _read()
    shown = [{"id": OWNER, "name": data.get("owner_name") or "The owner",
              "role": OWNER, "since": float(data.get("since") or 0)}]
    shown += sorted(
        ({"id": k, "name": v.get("name", ""), "role": v["role"],
          "since": float(v.get("since") or 0)}
         for k, v in data["people"].items()),
        key=lambda p: p["since"])
    return shown


def me(person: Optional[str] = None) -> dict:
    """Who the page belongs to, for it to show and hold back by."""

    if person is None:
        person = current()
    data = _read()
    who = person or OWNER
    return {
        "team": bool(data.get("on")),
        "id": who,
        "name": name_of(who),
        "role": role_of(who) or MEMBER,
        "member_mode": data["member_mode"],
        "see_people": _can_view_people(data, who),
        "own_folder_only": own_folder_only(who),
        "hide_paths": hide_paths(who),
    }


def turn_on(owner_name: str) -> dict:
    name = _clean_name(owner_name)
    if not name:
        raise TeamError("Say what the team should call you.")
    with _lock:
        data = _read()
        data["on"] = True
        data["owner_name"] = name
        data.setdefault("since", time.time())
        _write(data)
    return me(OWNER)


def turn_off() -> None:
    """Back to Flash for one. Accounts are kept, unused, for turning it on
    again; until then nobody but the owner can sign in."""

    with _lock:
        data = _read()
        data["on"] = False
        data["invites"] = {}
        _write(data)


def rename(person: str, name: str) -> None:
    name = _clean_name(name)
    if not name:
        raise TeamError("A name can't be empty.")
    with _lock:
        data = _read()
        if person == OWNER:
            data["owner_name"] = name
        elif person in data["people"]:
            if any(v.get("name", "").lower() == name.lower()
                   for k, v in data["people"].items() if k != person):
                raise TeamError("Someone on the team has that name.")
            data["people"][person]["name"] = name
        else:
            raise TeamError("That person isn't on the team.")
        _write(data)


def set_password(person: str, password: str, old: str = "") -> None:
    """A member's own new password: OLD must be the one they have."""

    password = _check_password(password)
    with _lock:
        data = _read()
        found = data["people"].get(person)
        if found is None:
            raise TeamError("That person isn't on the team.")
        if not secrets.compare_digest(_hash(str(old or ""), found["salt"]),
                                      found["hash"]):
            raise TeamError("Your current password isn't right.")
        found["salt"] = secrets.token_hex(16)
        found["hash"] = _hash(password, found["salt"])
        _write(data)


def credential_version(person: str) -> str:
    """The generation of PERSON's signed-in devices and extension tokens.

    Empty for older accounts until the first administrative password reset.
    The owner has no team password and its credentials are not changed.
    """

    if not person or person == OWNER:
        return ""
    with _lock:
        found = _read()["people"].get(person) or {}
        return str(found.get("credential_version") or "")


def reset_password(by: Optional[str], person: str, password: str) -> None:
    """Set a new password without knowing the old one, only for somebody
    BY may manage. The credential generation revokes old signed-in keys.
    """

    with _lock:
        data = _read()
        if not data.get("on"):
            raise TeamError("Turn on sharing with a team first.")
        if not may_manage(by, person) or by == person:
            raise TeamError("You can't reset that person's password.")
        found = data["people"].get(person)
        if found is None:
            raise TeamError("That person isn't on the team.")
        password = _check_password(password)
        found["salt"] = secrets.token_hex(16)
        found["hash"] = _hash(password, found["salt"])
        found["credential_version"] = secrets.token_hex(16)
        _write(data)


def may_manage(by: Optional[str], person: str) -> bool:
    """Whether BY may change PERSON's role or take them off the team: the
    owner may change anyone but themself; an admin, members only."""

    if person == OWNER or own_folder_only(by):
        return False
    role = role_of(by)
    if role == OWNER:
        return True
    return (role == ADMIN and can_view_people(by)
            and role_of(person) == MEMBER)


def set_role(by: Optional[str], person: str, role: str) -> None:
    if role not in (ADMIN, MEMBER):
        raise TeamError("A person is an admin or a member.")
    if role == ADMIN and role_of(by) != OWNER:
        raise TeamError("Only the owner makes admins.")
    if not may_manage(by, person):
        raise TeamError("You can't change that person's role.")
    with _lock:
        data = _read()
        data["people"][person]["role"] = role
        _write(data)


def remove(by: Optional[str], person: str) -> None:
    """Take PERSON off the team. Their chats and memory stay on this
    computer, for the owner to look through on disk; nobody signs in as
    them again."""

    if not may_manage(by, person):
        raise TeamError("You can't take that person off the team.")
    with _lock:
        data = _read()
        data["people"].pop(person, None)
        _write(data)
    from . import access  # deferred: it imports this module

    access.forget_person(person)


def set_member_mode(mode: str) -> str:
    mode = str(mode or "").strip().lower()
    if mode not in MODES:
        raise TeamError(f"A mode is one of {', '.join(MODES)}.")
    with _lock:
        data = _read()
        data["member_mode"] = mode
        _write(data)
    return mode


def member_mode() -> str:
    return _read()["member_mode"]


def mode_for(person: Optional[str], chat_mode: str, flash_mode: str) -> str:
    """The mode a turn asked by PERSON goes by: the chat's own (CHAT_MODE,
    "" for Flash's, FLASH_MODE), held to the member mode for a member."""

    if not enabled() or role_of(person) in (OWNER, ADMIN):
        return chat_mode
    cap = member_mode()
    wanted = chat_mode or flash_mode
    if wanted not in MODES or MODES.index(wanted) > MODES.index(cap):
        return cap
    return chat_mode


# Invites and signing in -------------------------------------------------


def invite(by: Optional[str], role: str = MEMBER, *,
           own_only: bool = False, hide_paths: bool = False) -> str:
    """A code for one person to join as ROLE, good for INVITE_DAYS."""

    if not enabled():
        raise TeamError("Turn on sharing with a team first.")
    if role not in (ADMIN, MEMBER):
        raise TeamError("A person joins as an admin or a member.")
    if role == ADMIN and role_of(by) != OWNER:
        raise TeamError("Only the owner invites admins.")
    if not is_admin(by):
        raise TeamError("Only the owner or an admin invites people.")
    code = secrets.token_urlsafe(18)
    with _lock:
        data = _read()
        if not _can_view_people(data, by or OWNER):
            raise TeamError("The owner has hidden other people from you.")
        if len(data["invites"]) >= MAX_INVITES:
            raise TeamError("There are too many invites out. Wait for "
                            "some to be used or run out.")
        data["invites"][_hash(code, "00" * 16)[:40]] = {
            "role": role, "until": time.time() + INVITE_DAYS * 86400,
            "by": by or OWNER, "own_folder_only": bool(own_only),
            "hide_paths": bool(hide_paths),
        }
        _write(data)
    return code


def invites() -> int:
    return len(_read()["invites"])


def cancel_invites() -> None:
    with _lock:
        data = _read()
        data["invites"] = {}
        _write(data)


def _throttled(address: str) -> bool:
    now = time.time()
    with _lock:
        recent = [t for t in _tried.get(address, []) if now - t < WINDOW]
        _tried[address] = recent
        return len(recent) >= TRIES


def _failed(address: str) -> None:
    with _lock:
        _tried.setdefault(address, []).append(time.time())


def join(code: str, name: str, password: str, address: str = "") -> str:
    """Use invite CODE to make an account; the new person's id."""

    if _throttled(address):
        raise TeamError("Too many tries. Wait a few minutes.")
    if not enabled():
        raise TeamError("This Flash isn't shared with a team.")
    name = _clean_name(name)
    if not name:
        raise TeamError("Say what the team should call you.")
    password = _check_password(password)
    key = _hash(str(code or ""), "00" * 16)[:40]
    with _lock:
        data = _read()
        found = data["invites"].pop(key, None)
        if found is None:
            _failed(address)
            raise TeamError("That invite doesn't work. Ask for a new one.")
        if len(data["people"]) >= MAX_PEOPLE:
            raise TeamError("The team is full.")
        taken = {v.get("name", "").lower() for v in data["people"].values()}
        if name.lower() in taken or name.lower() == str(
                data.get("owner_name") or "").lower():
            raise TeamError("Someone on the team has that name. Pick "
                            "another.")
        person = secrets.token_hex(6)
        salt = secrets.token_hex(16)
        data["people"][person] = {
            "name": name, "role": found["role"], "salt": salt,
            "hash": _hash(password, salt), "since": time.time(),
            "own_folder_only": bool(found.get(
                "own_folder_only", found["role"] == MEMBER)),
            "hide_paths": bool(found.get("hide_paths",
                                         found["role"] == MEMBER)),
        }
        _write(data)
    return person


def sign_in(name: str, password: str, address: str = "") -> str:
    """The id of the person NAME, if PASSWORD is theirs."""

    if _throttled(address):
        raise TeamError("Too many tries. Wait a few minutes.")
    data = _read()
    if data.get("on"):
        wanted = _clean_name(name).lower()
        for person, found in data["people"].items():
            if found.get("name", "").lower() == wanted and \
                    secrets.compare_digest(
                        _hash(str(password or ""), found["salt"]),
                        found["hash"]):
                return person
    _failed(address)
    raise TeamError("That name and password don't match.")


# What is whose ----------------------------------------------------------


def can_see(owner: str, shared: bool,
            person: Optional[str] = None) -> bool:
    """Whether PERSON (this thread's, by default) may see what OWNER made
    ("" for the owner of Flash), SHARED with the team or not."""

    if person is None:
        person = current()
    if person is None or not enabled():
        return True
    if person != OWNER and not known(person):
        # A visitor, or someone taken off the team: not even what the
        # team shares.
        return False
    return shared or (owner or OWNER) == person


def home(person: Optional[str] = None) -> Optional[Path]:
    """The folder of PERSON's own memory and look, None for the owner's,
    which stay where they always were."""

    if person is None:
        person = current()
    if person is None or person == OWNER or not enabled():
        return None
    if not known(person):
        # Never the owner's: a visitor has an empty place of their own.
        person = GUEST
    folder = workspace.store() / "people" / person
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def turn_note(person: Optional[str]) -> str:
    """What a turn asked by someone other than the owner tells the model."""

    if person is None or person == OWNER or not enabled():
        return ""
    if person == GUEST:
        return ("(Said at a shared device by someone Flash does not know. "
                "Help with ordinary things. You have nobody's files, chats, "
                "mail or memory for them, and can't print. If they ask for "
                "one of those, say you don't know their voice yet, and that "
                "they can ask on their own Flash.)")
    name = name_of(person)
    if not name:
        return ""
    return (f"(Sent by {name}, who shares this Flash with a team as "
            f"{'an admin' if role_of(person) == ADMIN else 'a member'}. "
            "Your memory and their profile here are theirs; keep anything "
            "from the owner's or other people's private chats out of it.)")
