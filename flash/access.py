"""Who may reach what, on a Flash shared by a team.

people.py says who a request or a turn is for. This says what that
person may have: which files, which tools, which panels. It is asked
where a file is opened and where a tool runs, whatever the page drew or
the model was told, so asking nicely, guessing a path or having another
program ask changes nothing.

Files. The owner has the whole computer. Everyone else has their own
folder, the folders the owner shared with them, and the projects they
can see; anything else is not there. The rule nearest to a file wins: a
folder shared with everyone can hold one shared with only two people.
Folders are known by what they are on the disk, not by how their name is
typed, so another spelling of a path is the same folder.

Tools. Someone who is not the owner gets the tools listed here and no
others. A tool nobody thought about is refused, an extension's or a
connector's is refused until the owner lets people use it, and what is
the owner's own (their mail, messages, calendar, signed-in browser) is
theirs alone.

Voices. A voice says who is likely asking, never for certain: a
recording can pass. So at a device everyone uses, a voice Flash knows
opens what the whole team may see. Anything private to that person waits
for their yes on a screen they are signed in on. A voice it does not
know, or is not sure of, is a visitor, who has nobody's things.

With no team, none of this asks anything: Flash is its owner's.
"""

from __future__ import annotations

import contextlib
import os
import re
import secrets as _random
import threading
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any, Optional

from . import people, workspace

EVERYONE = "everyone"
MOST_FOLDERS = 200
_SHOWN_ID = re.compile(r"^([0-9a-f]{16})(?:$|[./])")


class AccessError(ValueError):
    """Something about who may use what that can't be done, for the page."""


# --- Panels ---------------------------------------------------------------

# Each panel the owner can close: id, name, what it is, whether a member
# can be given it (the rest are for running Flash, an admin's at most), and
# whether each role has it until the owner says otherwise.
PANELS: tuple[dict, ...] = (
    {"id": "projects", "label": "Projects", "member": True,
     "on": {"admin": True, "member": True},
     "help": "Make projects and open the ones shared with them."},
    {"id": "made", "label": "Made", "member": True,
     "on": {"admin": True, "member": True},
     "help": "Everything Flash made in the chats they can see."},
    {"id": "skills", "label": "Skills", "member": True,
     "on": {"admin": True, "member": True},
     "help": "Members look at skills. Admins also change them."},
    {"id": "sparks", "label": "Sparks", "member": True,
     "on": {"admin": False, "member": False},
     "help": "Sparks work with your files and accounts, and know what "
             "you told them. Whoever has this can ask them."},
    {"id": "extensions", "label": "Extensions", "member": True,
     "on": {"admin": True, "member": True},
     "help": "Members can see installed extensions, read only. Admins with "
             "full access can manage them. Extensions run programs on this "
             "computer as you."},
    {"id": "devices", "label": "Devices", "member": False,
     "on": {"admin": True, "member": False},
     "help": "Pair and remove devices, and say which are shared."},
    {"id": "briefing", "label": "Briefing and inbox reports", "member": False,
     "on": {"admin": False, "member": False},
     "help": "What your mail, calendar and sparks left for you. Their "
             "own task inbox stays available."},
    {"id": "settings", "label": "Settings", "member": False,
     "on": {"admin": True, "member": False},
     "help": "Everything in Settings but People: models, voices, "
             "connectors, network. Whoever has this runs this Flash, and "
             "could find a way to anything on it."},
    {"id": "run", "label": "Run commands", "member": True,
     "on": {"admin": False, "member": False},
     "help": "Commands, code folders and scheduled tasks on this "
             "computer. These can open every file on it, whatever is "
             "shared below."},
)
_PANELS = {p["id"]: p for p in PANELS}

# Which panel a command of the page's belongs to, first match first. One
# that matches none is Settings', so a new command starts out closed.
_COMMAND_PANELS: tuple[tuple[re.Pattern, str], ...] = tuple(
    (re.compile(pattern), panel) for pattern, panel in (
        (r"git-|files$|file-read$|board|task", "run"),
        (r"project-|dirs$|mkdir$", "projects"),
        (r"made$|chat-files$", "made"),
        (r"skill", "skills"),
        (r"spark|team-|hire-|flow", "sparks"),
        (r"extension|ext-|store|shared-remove$|tool-permission$",
         "extensions"),
        (r"device(?!s-)|jingle|headphones", "devices"),
        (r"briefing|inbox|calendar", "briefing"),
    ))


def panel_of(command: str) -> str:
    """The panel the page's command COMMAND belongs to."""

    for pattern, panel in _COMMAND_PANELS:
        if pattern.match(command):
            return panel
    return "settings"


# --- What the owner decided -----------------------------------------------


def _kept(data: Optional[dict] = None) -> dict:
    found = (data if data is not None else people._read()).get("access")
    found = found if isinstance(found, dict) else {}
    for key in ("panels", "person", "extensions", "connectors"):
        if not isinstance(found.get(key), dict):
            found[key] = {}
    if not isinstance(found.get("folders"), list):
        found["folders"] = []
    return found


@contextlib.contextmanager
def _changing():
    with people._lock:
        data = people._read()
        found = _kept(data)
        yield found
        data["access"] = found
        people._write(data)


def _owner_only(by: Optional[str]) -> None:
    if by not in (None, people.OWNER):
        raise AccessError("Only the owner decides who can use what.")


def has_panel(panel: str, person: Optional[str] = None) -> bool:
    """Whether PERSON (this thread's, by default) has PANEL."""

    if person is None:
        person = people.current()
    if person in (None, people.OWNER) or not people.enabled():
        return True
    if people.own_folder_only(person) and panel in (
            "run", "settings", "sparks", "devices", "briefing", "projects",
            "skills"):
        return False
    role = people.role_of(person)
    found = _PANELS.get(panel)
    if found is None or role not in (people.ADMIN, people.MEMBER):
        return False
    if role == people.MEMBER and not found["member"]:
        return False
    kept = _kept()
    own = (kept["person"].get(person) or {}).get(panel)
    if isinstance(own, bool):
        return own
    said = (kept["panels"].get(role) or {}).get(panel)
    return said if isinstance(said, bool) else found["on"][role]


def panels_for(person: Optional[str] = None) -> dict[str, bool]:
    return {p["id"]: has_panel(p["id"], person) for p in PANELS}


def set_panel(by: Optional[str], panel: str, on: Optional[bool],
              role: str = "", person: str = "") -> None:
    """Open or close PANEL for a ROLE, or for one PERSON in place of what
    their role has (ON None: back to their role's)."""

    _owner_only(by)
    found = _PANELS.get(panel)
    if found is None:
        raise AccessError("There is no such panel.")
    if person:
        role = people.role_of(person)
        if person == people.OWNER or not role:
            raise AccessError("That person isn't on the team.")
    if role not in (people.ADMIN, people.MEMBER):
        raise AccessError("Say admins, members, or one person.")
    if on and role == people.MEMBER and not found["member"]:
        raise AccessError(f"{found['label']} is for running Flash. Make "
                          "them an admin first.")
    with _changing() as kept:
        table = kept["person"] if person else kept["panels"]
        row = table.setdefault(person or role, {})
        if on is None:
            row.pop(panel, None)
        else:
            row[panel] = bool(on)


def refuse_command(name: str) -> str:
    """Why whoever this thread works for can't run the page's command
    NAME, for one who has not got its panel; "" when they have."""

    panel = panel_of(name)
    if has_panel(panel):
        return ""
    label = _PANELS[panel]["label"]
    return f"The owner of this Flash hasn't given you {label}."


# Who may use an extension's tools, or a connector's, in their own chats:
# nobody but the owner, until said.
_KINDS = ("extensions", "connectors")


def _who(value: Any) -> Any:
    """VALUE as who something is for: EVERYONE or a list of people."""

    if value == EVERYONE:
        return EVERYONE
    if not isinstance(value, (list, tuple)):
        return []
    return [p for p in dict.fromkeys(str(v) for v in value)
            if p != people.OWNER and people.known(p)]


def let_use(by: Optional[str], kind: str, name: str, who: Any) -> None:
    _owner_only(by)
    if kind not in _KINDS or not name:
        raise AccessError("Say which extension or connector.")
    who = _who(who)
    with _changing() as kept:
        if who:
            kept[kind][name] = who
        else:
            kept[kind].pop(name, None)


def may_use(kind: str, name: str, person: Optional[str] = None) -> bool:
    if person is None:
        person = people.current()
    if person in (None, people.OWNER) or not people.enabled():
        return True
    if not people.known(person) or people.own_folder_only(person):
        return False
    who = _kept()[kind].get(name)
    return who == EVERYONE or (isinstance(who, list) and person in who)


# Whether a voice alone opens what is private to the person it sounds like.
VOICE_ASK, VOICE_TRUST = "ask", "trust"


def voice_private() -> str:
    return VOICE_TRUST if _kept().get("voice") == VOICE_TRUST else VOICE_ASK


def set_voice_private(by: Optional[str], how: str) -> None:
    _owner_only(by)
    if how not in (VOICE_ASK, VOICE_TRUST):
        raise AccessError("Pick ask or trust.")
    with _changing() as kept:
        kept["voice"] = how


def forget_person(person: str) -> None:
    """Nothing is left shared with someone taken off the team."""

    with _changing() as kept:
        kept["person"].pop(person, None)
        for kind in _KINDS:
            for name, who in list(kept[kind].items()):
                if isinstance(who, list) and person in who:
                    who.remove(person)
                    if not who:
                        del kept[kind][name]
        for folder in kept["folders"]:
            if isinstance(folder.get("who"), list):
                folder["who"] = [p for p in folder["who"] if p != person]


# --- Folders --------------------------------------------------------------


def _home_of(person: str) -> Path:
    return workspace.store() / "people" / person / "files"


def own_folder(person: Optional[str] = None) -> Optional[Path]:
    """PERSON's own folder for files, made if it is not there; None for
    the owner, who has the computer."""

    if person is None:
        person = people.current()
    if person in (None, people.OWNER) or not people.enabled():
        return None
    folder = _home_of(person if people.known(person) else people.GUEST)
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def folders() -> list[dict]:
    """The folders the owner shared: {id, path, who, write}."""

    return [dict(f) for f in _kept()["folders"] if isinstance(f, dict)]


def share_folder(by: Optional[str], path: str, who: Any,
                 write: bool = False) -> dict:
    """Share the folder at PATH with WHO (EVERYONE, or people), or change
    who a shared one is for. WHO may be nobody: a folder inside a shared
    one that stays the owner's."""

    _owner_only(by)
    given = Path(os.path.expanduser(str(path or "").strip()))
    if not str(path or "").strip() or not given.is_absolute():
        raise AccessError("Give the folder's whole path, from ~ or /.")
    real = given.resolve()
    if not real.is_dir():
        raise AccessError(f"There is no folder {given}.")
    if real == Path(real.anchor):
        raise AccessError("That is the whole disk. Pick a folder on it.")
    inside = _key(workspace.store().parent)
    if inside and inside in _keys(real):
        raise AccessError("That is Flash's own folder: it holds everyone's "
                          "chats.")
    entry = {"path": str(real), "who": _who(who), "write": bool(write)}
    with _changing() as kept:
        for old in kept["folders"]:
            if _key(Path(str(old.get("path") or ""))) == _key(real):
                old.update(entry)
                return dict(old)
        if len(kept["folders"]) >= MOST_FOLDERS:
            raise AccessError("That is as many folders as can be shared.")
        entry["id"] = _random.token_hex(4)
        kept["folders"].append(entry)
    return dict(entry)


def unshare_folder(by: Optional[str], folder_id: str) -> None:
    _owner_only(by)
    with _changing() as kept:
        left = [f for f in kept["folders"] if f.get("id") != folder_id]
        if len(left) == len(kept["folders"]):
            raise AccessError("That folder isn't shared any more.")
        kept["folders"] = left


# --- Who may open a file --------------------------------------------------


def _key(path: Path) -> Optional[tuple[int, int]]:
    """What a folder is on the disk, the same however its path is
    written: other capitals, a link to it, another way to the same
    place."""

    try:
        st = os.stat(path)
    except (OSError, ValueError):
        return None
    return (st.st_dev, st.st_ino)


def _keys(path: Path) -> set:
    return {k for k in (_key(p) for p in (path, *path.parents)) if k}


class Look:
    """What a person may do with one file."""

    __slots__ = ("read", "write", "private")

    def __init__(self, read: bool, write: bool = False,
                 private: bool = False) -> None:
        self.read, self.write, self.private = read, write, private


_NO = Look(False)


class Reach:
    """Everything PERSON may open, worked out once for looking at many
    files. Rules are {folder on the disk: (who, write)}."""

    def __init__(self, person: str) -> None:
        self.person = person
        self.owner = person == people.OWNER
        self.known = self.owner or people.known(person)
        self.rules: dict[tuple, tuple[Any, bool]] = {}
        # (path, whether everyone has it), as shown to the person.
        self.places: list[tuple[Path, bool]] = []
        self._seen: dict[Path, tuple] = {}
        self._projects: set = set()
        self._store = workspace.store().resolve()
        if not self.known:
            return
        self._add(workspace.store().parent, [], False)
        if people.own_folder_only(person):
            self._add(own_folder(person), [person], True)
            return
        for f in folders():
            self._add(Path(str(f.get("path") or "")), f.get("who"),
                      bool(f.get("write")))
        for p in workspace.projects():
            who = EVERYONE if p.shared else []
            for path in (p.path, *p.folders):
                if not path:
                    continue
                if (p.owner or people.OWNER) == people.OWNER:
                    self._add(Path(path), who, p.shared, narrow=True)
                elif p.shared and self._under(Path(path), _home_of(p.owner)):
                    # What a person shares is what is theirs to share: from
                    # their own folder, never one shared with them.
                    self._add(Path(path), EVERYONE, True)
        if not self.owner:
            self._add(own_folder(person), [person], True)

    @staticmethod
    def _under(path: Path, folder: Path) -> bool:
        key = _key(folder)
        return bool(key) and key in _keys(path.resolve())

    def _add(self, path: Optional[Path], who: Any, write: bool,
             narrow: bool = False) -> None:
        key = _key(path) if path is not None and str(path) else None
        if key is None:
            return
        if narrow and key in self.rules and not (
                who == EVERYONE and key in self._projects):
            # A folder shared by itself: who it is shared with is what the
            # owner said of the files, whatever projects are on it.
            return
        if narrow:
            self._projects.add(key)
        self.rules[key] = (who, write)
        if self._mine(who):
            self.places.append((path, who == EVERYONE))

    def _mine(self, who: Any) -> bool:
        return who == EVERYONE or (isinstance(who, (list, tuple))
                                   and self.person in who)

    def _rule(self, folder: Path) -> tuple:
        """The rule nearest to FOLDER: (rule or None, a hidden folder on
        the way down from it)."""

        found = self._seen.get(folder)
        if found is None:
            key = _key(folder)
            rule = self.rules.get(key) if key else None
            if rule is not None:
                found = (rule, False)
            elif folder.parent == folder:
                found = (None, False)
            else:
                above, hidden = self._rule(folder.parent)
                found = (above, hidden or folder.name.startswith("."))
            self._seen[folder] = found
        return found

    def look(self, path: Path) -> Look:
        """What this person may do with the file or folder at PATH."""

        try:
            real = Path(path).expanduser().resolve()
        except (OSError, RuntimeError, ValueError):
            return _NO
        if not self.known:
            return _NO
        if people.own_folder_only(self.person):
            home = _home_of(self.person)
            # Never inherit another directory by replacing this one.
            expected = self._store / "people" / self.person / "files"
            if home.resolve() != expected:
                return _NO
            # A hard link placed here to another file is not a private
            # copy. Refuse file aliases instead of reading through them.
            with contextlib.suppress(OSError):
                if real.is_file() and real.stat().st_nlink > 1:
                    return _NO
        shown = self._shown(real)
        if shown is not None:
            return shown
        rule, hidden = self._rule(real)
        if rule is None or hidden or not self._mine(rule[0]):
            return _NO
        return Look(True, rule[1], rule[0] != EVERYONE)

    def _shown(self, real: Path) -> Optional[Look]:
        """For a file Flash keeps for a chat (attached, or shown): theirs
        when the chat is. None for any other file."""

        for kind in ("uploads", "files"):
            try:
                rest = real.relative_to(self._store / kind).as_posix()
            except ValueError:
                continue
            match = _SHOWN_ID.match(rest)
            return Look(True, False, True) if match and may_open_kept(
                match.group(1), self.person) else _NO
        return None


def _person_or_none() -> Optional[str]:
    """Whom to hold this thread to, or None for the owner on a screen of
    their own, Flash itself, or a Flash nobody shares."""

    if not people.enabled():
        return None
    person = people.current()
    if person is None:
        return _lost()
    if person == people.OWNER and people.by_voice() is None:
        return None
    return person


def _lost() -> Optional[str]:
    """A thread doing a chat's work that was not told whose: held as a
    visitor's, unless the turn is the owner's own."""

    from . import extensions, tools  # deferred: they import this module

    asked = extensions.turn_from.get(tools.current_owner()) or {}
    person = asked.get("person")
    if not person or (person == people.OWNER and not asked.get("by_voice")):
        return None
    return people.GUEST


def restricted() -> bool:
    """Whether this thread works for someone who may not have everything."""

    return _person_or_none() is not None


def reach() -> Optional[Reach]:
    person = _person_or_none()
    return None if person is None else Reach(person)


NOT_THERE = ("Error: {path} is not a file this person can open. Files they "
             "can use are in the places listed for them. Don't try another "
             "way to it, and don't guess what it holds: say you can't find "
             "one they have access to, and that whoever runs this Flash can "
             "share it with them.")


def check(path: Any, write: bool = False, what: str = "open") -> str:
    """Why this thread may not open (or WRITE) the file at PATH, for the
    model; "" when it may. The same words for a file that is not there and
    one that is somebody else's: which of the two is not theirs to know."""

    person = _person_or_none()
    if person is None:
        return ""
    voice = people.by_voice()
    look = Reach(person).look(Path(str(path or ".")))
    if person == people.OWNER and voice is not None and not look.read:
        # The owner has the computer; from across a room, a voice like
        # theirs asks first.
        look = Look(True, True, True)
    if not look.read:
        return NOT_THERE.format(path=path)
    if write and not look.write:
        return (f"Error: {path} is shared with this person to read, not to "
                "change.")
    if look.private and not private_ok(f"{what} {Path(str(path)).name}"):
        return NO_YES
    return ""


def allowed(paths: Iterable[Path]) -> Iterable[Path]:
    """Those of PATHS this thread may open, asking nobody anything: what a
    search goes through."""

    person = _person_or_none()
    if person is None:
        yield from paths
        return
    voice = people.by_voice()
    yes = voice is None or bool(voice.get("ok"))
    found = Reach(person)
    for path in paths:
        look = found.look(path)
        if person == people.OWNER and yes or (
                look.read and (yes or not look.private)):
            yield path


# --- A yes on their own screen --------------------------------------------

NO_YES = ("Error: not opened. It is private to the person this sounded like, "
          "and nobody said yes on a screen they are signed in on. Say that "
          "you couldn't get their yes, and that they can open Flash on "
          "their phone or computer and ask again. Don't name the file or "
          "say what is in it.")


def _trusted(voice: dict) -> bool:
    """Whether the owner said a voice is enough, and this one is a clear
    match by itself, with no face to help it."""

    return voice_private() == VOICE_TRUST and bool(voice.get("strong"))


def private_ok(what: str, question: str = "") -> bool:
    """Whether something private to this person may be used now. Signed in,
    it may. When only a voice says who they are, they are asked on a
    screen of their own, once for each thing they ask Flash for."""

    voice = people.by_voice()
    if voice is None or voice.get("ok"):
        return True
    if voice.get("no"):
        return False
    if _trusted(voice):
        voice["ok"] = True
        return True
    ask: Optional[Callable[[str, str], bool]] = voice.get("ask")
    said = bool(ask and ask(what, question))
    voice["ok" if said else "no"] = True
    return said


def may_print(path: str) -> str:
    """Why this person may not print the file at PATH; "" when it is
    theirs to print, once they have said yes (print_answer)."""

    person = _person_or_none()
    if person is None:
        return ""
    if Reach(person).look(Path(path)).read or (
            person == people.OWNER and Path(path).expanduser().is_file()):
        return ""
    return NOT_THERE.format(path=path)


def print_answer(target: Path, question: str) -> Optional[str]:
    """The answer to QUESTION, whether to print TARGET, when it has to come
    from a screen of the person's own: something private, asked for by a
    voice. "y" or "n"; None to ask as ever."""

    person, voice = _person_or_none(), people.by_voice()
    if person is None or voice is None:
        return None
    look = Reach(person).look(target)
    if look.read and not look.private or _trusted(voice):
        return None
    if voice.get("no"):
        return "n"
    # Asked again though they let Flash look: this says which file, and
    # where the paper comes out.
    ask = voice.get("ask")
    said = bool(ask and ask("print", question))
    voice["ok" if said else "no"] = True
    return "y" if said else "n"


# --- Files Flash keeps for chats ------------------------------------------

# Says whether a chat this person can see shows a file, by its id: the web
# server's, which has the chats.
shows: Optional[Callable[[str, str], bool]] = None
_ids_lock = threading.Lock()


def _ids_path(person: str) -> Path:
    return workspace.store() / "people" / person / "kept-files"


def note_kept(file_id: str) -> None:
    """A file was attached or made for whoever this thread works for: it
    is theirs from then on, before any chat shows it."""

    person = people.current()
    if person in (None, people.OWNER) or not people.enabled() \
            or not people.known(person):
        return
    path = _ids_path(person)
    with _ids_lock, contextlib.suppress(OSError):
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as out:
            out.write(file_id + "\n")


def may_open_kept(file_id: str, person: Optional[str] = None) -> bool:
    """Whether PERSON (this thread's, by default) may have the attached or
    shown file FILE_ID: theirs, or in a chat they can see."""

    if person is None:
        person = people.current()
    if person in (None, people.OWNER) or not people.enabled():
        return True
    if not people.known(person):
        return False
    with contextlib.suppress(OSError):
        if file_id in _ids_path(person).read_text("utf-8").split():
            return True
    if people.own_folder_only(person):
        return False
    return bool(shows and shows(file_id, person))


# --- Tools ----------------------------------------------------------------

# What anyone may use, a visitor at a shared device too: nothing here
# reads or keeps anything of anybody's.
VISITOR_TOOLS = frozenset((
    "web_search", "science", "maps", "get_date", "get_os", "reason",
    "think_harder", "more_output", "play_music", "clock", "teach_chess",
    "play_chess", "debate", "plan", "check_step", "list_printers",
    "end_conversation",
))
# Someone on the team, for themselves: their own chat, memory and look.
PERSON_TOOLS = VISITOR_TOOLS | frozenset((
    "fetch", "refresh_tools", "notes", "tutor", "watch_youtube",
    "find_document", "search_chats", "skill_view", "smart_home",
    "title_chat", "guide_step",
))
# Theirs, and private: by voice, only after their yes.
PRIVATE_TOOLS = frozenset((
    "remember", "recall", "forget", "update_user_model", "search_chats",
))
# Not by voice at all: each starts work that carries on or answers later,
# with no one there to ask.
SIGNED_IN_TOOLS = frozenset((
    "agent", "agent_result", "start_chat", "message_chat", "read_chat",
    "wait_for", "edit_wait", "cancel_wait", "chat_project", "whiteboard",
    "canvas", "image", "make_sound",
))
# Tools that open or write files, and which argument says where.
FILE_TOOLS: dict[str, tuple[tuple[str, bool], ...]] = {
    "read": (("path", False),), "glob": (("path", False),),
    "grep": (("path", False),), "search_files": (("folder", False),),
    "write": (("path", True),), "edit": (("path", True),),
    "multi_edit": (("path", True),), "view_image": (("path", False),),
    "send_image": (("path", False),), "send_pdf": (("path", False),),
    "send_document": (("path", False),), "send_audio": (("path", False),),
    "send_midi": (("path", False),), "send_3d_model": (("path", False),),
    "check_office_file": (("path", False),),
    "listen_to_audio": (("path", False),),
    "read_aloud": (("path", False), ("out", True)),
    "image": (("path", False),), "make_sound": (("out", True),),
    # Asks for itself, naming the file and the printer (print_tool).
    "print": (),
}
# Tools that do not grant arbitrary host access. File tools still pass
# through check() for each named path. Shell, connectors, global Sparks,
# code execution, plugins and arbitrary URL fetching are intentionally out.
OWN_FOLDER_TOOLS = frozenset((
    "web_search", "science", "maps", "get_date", "reason", "think_harder",
    "more_output", "teach_chess", "play_chess", "plan", "check_step",
    "end_conversation", "title_chat", "agent", "agent_result",
    "find_document", "remember", "recall", "forget", "update_user_model",
    "search_chats",
))

OWN_FOLDER_FILE_TOOLS = frozenset((
    "read", "write", "edit", "multi_edit", "glob", "grep", "search_files",
    "view_image", "send_image", "send_pdf", "send_document", "send_audio",
    "send_midi", "send_3d_model",
))

# Those that go by the folder they are in when none is named.
_HERE = frozenset(("glob", "grep", "search_files"))
# Tools behind a panel, whoever has it.
PANEL_TOOLS = {
    "shell": "run", "task_output": "run", "task_stop": "run",
    "verify": "run", "review_code": "run",
    "ask_spark": "sparks", "give_spark": "sparks", "make_spark": "sparks",
    "skill_manage": "skills", "request_extension": "extensions",
    "request_connector": "settings",
}
# A member reads skills; changing them is an admin's.
_ADMIN_TOOLS = frozenset(("skill_manage", "make_spark",
                          "request_extension"))

NOT_THEIRS = ("Error: not done. {name} uses what belongs to the owner of "
              "this Flash, and this turn is for {who}. Don't try another "
              "way. Tell them it isn't something they have here, and that "
              "whoever runs this Flash can change that in Settings, People.")


def _tool_refusal(name: str, person: str, voice: Optional[dict]) -> str:
    """Why PERSON can't use the tool NAME at all; "" when they can."""

    said = NOT_THEIRS.format(name=name, who=people.name_of(person))
    if people.own_folder_only(person) and name not in (
            OWN_FOLDER_TOOLS | OWN_FOLDER_FILE_TOOLS):
        return ("Error: this account may work only in its own folder. "
                f"{name} is unavailable because it can use other resources.")
    if name in VISITOR_TOOLS:
        return ""
    if person == people.GUEST or not (person == people.OWNER
                                      or people.known(person)):
        return ("Error: not done. Flash doesn't know who is asking, so it "
                "has nobody's things to use. Tell them kindly, and that "
                "they can ask on their own Flash.")
    if name in PERSON_TOOLS or name in PRIVATE_TOOLS or (
            name in FILE_TOOLS and name not in SIGNED_IN_TOOLS):
        return ""
    if voice is not None:
        # The same for the owner: a voice across a room runs nothing.
        return ("Error: not done. This was asked aloud at a device everyone "
                "uses, where a voice is all that says who it is. Tell them "
                "to ask for it on a Flash they are signed in on.")
    if name in SIGNED_IN_TOOLS:
        return ""
    panel = PANEL_TOOLS.get(name)
    if panel is not None:
        if name in _ADMIN_TOOLS and not people.is_admin(person):
            return said
        return "" if has_panel(panel, person) else said
    return "" if _granted(name, person) else said


def _granted(name: str, person: str) -> bool:
    """Whether NAME is a tool of an extension or a connector the owner
    lets PERSON use."""

    from . import connectors, extensions, tools  # deferred: they import this

    if name in tools.FUNCTIONS:
        return False
    found = extensions.find_tool(name, frozenset(tools.FUNCTIONS))
    if found is not None:
        return may_use("extensions", found[0].name, person)
    linked = connectors.find(name)
    return linked is not None and may_use("connectors", linked[0].name, person)


def offers(name: str) -> bool:
    """Whether to offer the model the tool NAME on this thread's turn."""

    person = _person_or_none()
    return person is None or not _tool_refusal(name, person,
                                               people.by_voice())


def refuse_tool(name: str, args: Any) -> Optional[str]:
    """What the model is told instead of running NAME with ARGS for
    whoever this thread works for; None when it may run."""

    person = _person_or_none()
    if person is None:
        return None
    voice = people.by_voice()
    refused = _tool_refusal(name, person, voice)
    if refused:
        return refused
    args = args if isinstance(args, dict) else {}
    if name in PRIVATE_TOOLS and not private_ok("use what I keep about you"):
        return NO_YES
    for key, write in FILE_TOOLS.get(name, ()):
        given = args.get(key)
        if name in _HERE and not given:
            given = "."
        if not given:
            continue
        why = check(given, write)
        if why:
            return why
    return None


# --- What the model is told ----------------------------------------------


def display_paths(text: str) -> str:
    """Presentation only: hide the host username and personal root."""
    person = people.current()
    if not people.hide_paths(person) or person is None:
        return text
    home = str(_home_of(person))
    return str(text).replace(home, ".").replace(str(Path.home()), "~")


def file_arguments(name: str, args: dict) -> dict:
    """Resolve a restricted agent's relative paths in its own folder
    even if another chat has changed the process-wide working directory."""
    person = people.current()
    if not people.own_folder_only(person) or person is None:
        return args
    given = dict(args)
    for key, _ in FILE_TOOLS.get(name, ()):
        path = given.get(key)
        if name in _HERE and not path:
            path = "."
        if path and not Path(str(path)).expanduser().is_absolute():
            given[key] = str(_home_of(person) / str(path))
    return given


def places_note() -> str:
    """Where the files of whoever this thread works for are, for the
    model; "" for the owner on a screen of their own."""

    found = reach()
    if found is None or not found.known:
        return ""
    voice = people.by_voice()
    lines = []
    for path, everyone in found.places:
        shown = ("Your files (.)" if people.hide_paths(found.person)
                 and path == _home_of(found.person)
                 else display_paths(str(path)))
        lines.append(f"- {shown} " + (
            "(shared with everyone)" if everyone else
            "(private to them" + (
                ": they are asked on their own screen before it opens)"
                if voice is not None else ")")))
    return ("(Files this person can use, and no others:\n"
            + ("\n".join(lines) or "- none yet") + "\n"
            "find_document looks through all of them at once: use it when "
            "they mean a document and don't say where it is.)")


# --- Finding a document ---------------------------------------------------

_WORD = re.compile(r"\w+", re.UNICODE)
_EMPTY = frozenset("a an and at by can could document documents doc file for "
                   "from in it me my of on one please print that the this to "
                   "we with you your".split())
_DOCUMENTS = frozenset((
    ".pdf", ".doc", ".docx", ".odt", ".rtf", ".xls", ".xlsx", ".ods",
    ".csv", ".ppt", ".pptx", ".odp", ".txt", ".md", ".html", ".png",
    ".jpg", ".jpeg", ".heic", ".tif", ".tiff"))
MOST_LOOKED_AT = 20_000
MOST_FOUND = 8


def _stem(word: str) -> str:
    return word[:-1] if len(word) > 3 and word.endswith("s") else word


def _words(text: str) -> list[str]:
    return [_stem(w) for w in _WORD.findall(
        text.lower().replace("_", " ")) if w not in _EMPTY]


def find(query: str, private: bool = False) -> tuple[list[dict], str]:
    """The files matching QUERY this thread may open, best first: {path,
    changed, everyone}; and a line for the model on what was left out.
    By voice, what is private is looked through only when asked for
    (PRIVATE), after their yes."""

    import time  # only here

    from . import filesearch

    wanted = _words(query)
    if not wanted:
        return [], "Say a word or two from its name or what it says."
    person = _person_or_none()
    voice = people.by_voice()
    found = Reach(person or people.OWNER)
    places = list(found.places)
    if person is None:
        # The owner, on a screen of their own: what they shared, and their
        # projects.
        places += [(Path(p.path), p.shared) for p in workspace.projects()
                   if p.path and (p.owner or people.OWNER) == people.OWNER]
    note = ""
    hidden = [p for p, everyone in places if not everyone]
    if voice is not None and hidden or person == people.OWNER:
        if private and private_ok("look through your private files"):
            pass
        elif private:
            return [], NO_YES
        else:
            places = [(p, e) for p, e in places if e]
            note = ("Their private files were not looked through. If nothing "
                    "above is it, call this again with private true: they "
                    "are asked on their own screen first.")
    scored: dict[Path, float] = {}
    looked = 0
    for place, _ in places:
        for root, dirs, names in os.walk(place):
            dirs[:] = [d for d in dirs if not d.startswith(".")
                       and d not in filesearch.SKIP_DIRS]
            for name in names:
                if Path(name).suffix.lower() not in _DOCUMENTS \
                        or name.startswith((".", "~$")):
                    continue
                looked += 1
                if looked > MOST_LOOKED_AT:
                    break
                path = Path(root) / name
                inside = set(_words(path.stem))
                near = set(_words(str(path.parent.relative_to(place))))
                hits = sum(1.0 if w in inside else .4 if w in near else 0
                           for w in wanted)
                if hits:
                    scored[path] = max(scored.get(path, 0), hits)
        # And by what is written in them.
        with contextlib.suppress(OSError, ValueError):
            for rank, hit in enumerate(filesearch.search(
                    query, str(place), MOST_FOUND)[0]):
                path = Path(place) / hit.path
                scored[path] = scored.get(path, 0) + .8 / (1 + rank)
    listed: list[dict] = []
    seen: set = set()
    ranked = sorted(scored, key=lambda p: scored[p], reverse=True)
    for path in allowed(ranked):
        real = path.resolve()
        if real in seen:
            continue
        seen.add(real)
        try:
            changed = time.strftime("%Y-%m-%d",
                                    time.localtime(real.stat().st_mtime))
        except OSError:
            continue
        look = found.look(path)
        listed.append({"path": str(path), "changed": changed,
                       "everyone": look.read and not look.private})
        if len(listed) >= MOST_FOUND:
            break
    return listed, note
