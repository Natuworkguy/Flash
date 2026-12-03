"""The map: the user's projects, chats, files and the people in them, as
one picture, built from what Flash already keeps.

Nothing here asks a model or keeps an index of its own. Each time the
page opens the map, this reads the projects, the page's chats and the
terminal's, the files Flash made and the newest files in each project's
folders, and the people named in the user's own words, and joins them:
a chat to its project, a file to the chat that made or named it and to
its project, a person to every chat they come up in.

People are found by plain cues in what the user wrote ("my brother
Sam", "email Priya", "lunch with Jo"), in memory and in the profile,
so a capitalised word alone is never taken for a name. Anything that
knows people better can add them through PEOPLE_SOURCES.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import time
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Optional

KINDS = ("project", "thread", "file", "person")

MOST_THREADS = 300
MOST_FILES = 300
MOST_FILES_PER_PROJECT = 40
MOST_PEOPLE = 80
# Entries looked at in one project folder before the walk stops.
WALK_ENTRIES = 4000
# The newest characters of a chat read for names and files.
TEXT_CHARS = 20_000
# Files one chat is linked to by naming them, at most.
MOST_NAMED = 12
SKIP_DIRS = {"node_modules", "__pycache__", "venv", "dist", "build",
             "target", "Pods", "DerivedData"}

# Other places that know people: each returns dicts with "name" and, if
# it knows them, "about" (a line on who they are) and "threads" (the ids
# of the page's chats they are in).
PEOPLE_SOURCES: list[Callable[[], Iterable[dict]]] = []

_NAME = r"([A-Z][a-z]+(?:[-'][A-Z]?[a-z]+)?(?: [A-Z][a-z]+(?:-[A-Z][a-z]+)?)?)"
_RELATIONS = (
    "brother|sister|mom|mum|mother|dad|father|wife|husband|partner|boss|"
    "manager|friend|colleague|coworker|co-worker|son|daughter|cousin|uncle|"
    "aunt|grandma|grandpa|grandmother|grandfather|teacher|client|roommate|"
    "flatmate|girlfriend|boyfriend|fiance|fiancee|neighbour|neighbor|"
    "mentor|cofounder|co-founder|teammate|niece|nephew|kid|child|doctor|"
    "tutor|coach|landlord|lawyer|accountant|assistant|intern|designer|"
    "developer|investor"
)
_VERBS = (
    "text|email|e-mail|mail|call|phone|ask|tell|invite|remind|thank|"
    "message|ping|dm|meet|visit|cc|reply to|write to|send it to|"
    "talk to|talked to|speak to|spoke to|hear from|heard from|"
    "meeting with|lunch with|dinner with|coffee with|call with|"
    "chat with|catch up with|met with|met"
)
CUES = (
    # "my brother Sam", "our client Priya Shah"
    re.compile(rf"\b(?i:my|our) (?i:{_RELATIONS}),? {_NAME}"),
    # "my brother is Sam", "her manager, called Jo"
    re.compile(rf"\b(?i:{_RELATIONS}),? (?i:is|named|called),? {_NAME}"),
    # "email Priya", "lunch with Jo"
    re.compile(rf"\b(?i:{_VERBS}) {_NAME}"),
    # "Sam's birthday"
    re.compile(rf"\b{_NAME}'s (?i:birthday|wedding|party|email|message|"
               r"number|address|flight|call|meeting|kids?|family)\b"),
)
# Words a cue can land on that are never a person.
NOT_NAMES = {
    "I", "Me", "You", "We", "Us", "They", "Them", "He", "She", "Him", "Her",
    "It", "This", "That", "These", "Those", "The", "A", "An", "My", "Our",
    "Your", "Their", "Everyone", "Everybody", "Someone", "Somebody",
    "Anyone", "Nobody", "People", "Team", "Them All", "All", "Back", "Now",
    "Today", "Tomorrow", "Tonight", "Yesterday", "Later", "Soon", "Again",
    "Flash", "Please", "Thanks", "Thank", "Hi", "Hey", "Hello", "Yes", "No",
    "Ok", "Okay", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday",
    "Saturday", "Sunday", "January", "February", "March", "April", "May",
    "June", "July", "August", "September", "October", "November",
    "December", "Mom", "Mum", "Dad", "Support", "Sales", "Home", "Work",
}


def _id(prefix: str, key: str) -> str:
    return prefix + hashlib.sha256(key.encode()).hexdigest()[:12]


def _text(message) -> str:
    content = message.get("content") if isinstance(message, dict) else ""
    if isinstance(content, list):
        return " ".join(str(p.get("text") or "") for p in content
                        if isinstance(p, dict))
    return str(content or "")


def _said(messages: Iterable, role: str = "user") -> str:
    """What ROLE wrote in MESSAGES, the newest TEXT_CHARS of it."""

    parts = [_text(m) for m in list(messages or [])
             if isinstance(m, dict) and m.get("role") == role]
    return "\n".join(parts)[-TEXT_CHARS:]


def names_in(text: str) -> list[str]:
    """The people TEXT names by a cue, in order, each once."""

    found: list[str] = []
    for cue in CUES:
        for match in cue.finditer(text or ""):
            name = match.group(1).strip()
            # "Sam Friday": keep the name, not the day after it.
            words = [w for w in name.split() if w not in NOT_NAMES]
            name = " ".join(words)
            if name and name not in found:
                found.append(name)
    return found


def _under(path: str, roots: list[str]) -> bool:
    if not path:
        return False
    try:
        where = Path(path).expanduser().resolve()
    except (OSError, RuntimeError):
        return False
    for root in roots:
        try:
            if where.is_relative_to(Path(root).expanduser().resolve()):
                return True
        except (OSError, RuntimeError):
            continue
    return False


def _walk(folder: str) -> list[tuple[float, Path]]:
    """The files in FOLDER, newest first, looking at no more than
    WALK_ENTRIES entries: hidden ones and build output left out."""

    found: list[tuple[float, Path]] = []
    seen = 0
    root = Path(folder).expanduser()
    if not root.is_dir():
        return found
    for top, dirs, names in os.walk(root):
        dirs[:] = sorted(d for d in dirs
                         if d not in SKIP_DIRS and not d.startswith("."))
        for name in names:
            seen += 1
            if name.startswith("."):
                continue
            path = Path(top) / name
            with contextlib.suppress(OSError):
                found.append((path.stat().st_mtime, path))
        seen += len(dirs)
        if seen >= WALK_ENTRIES:
            break
    found.sort(key=lambda pair: -pair[0])
    return found


class _Map:
    def __init__(self) -> None:
        self.nodes: dict[str, dict] = {}
        self.links: set[tuple[str, str]] = set()

    def add(self, node_id: str, kind: str, label: str, **more) -> dict:
        node = self.nodes.get(node_id)
        if node is None:
            node = {"id": node_id, "kind": kind, "label": label,
                    "weight": 1, **more}
            self.nodes[node_id] = node
        return node

    def link(self, a: str, b: str) -> None:
        if a != b and a in self.nodes and b in self.nodes:
            self.links.add((a, b) if a < b else (b, a))


def _terminal_sessions() -> list[dict]:
    from . import sessions

    found = []
    with contextlib.suppress(OSError):
        for path in sessions.folder().glob("*.json"):
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(raw, dict) and raw.get("messages"):
                found.append(raw)
    return found


def _memory_lines() -> list[str]:
    lines: list[str] = []
    # A map, not a must: memory it cannot read is left off.
    with contextlib.suppress(Exception):
        from . import memory

        lines += memory.list_memory()
    with contextlib.suppress(Exception):
        from . import usermodel

        lines += usermodel.text().splitlines()
    return lines


def build(chats: Optional[list[dict]] = None,
          made: Optional[list[dict]] = None,
          projects: Optional[list] = None,
          terminal: Optional[list[dict]] = None,
          remembered: Optional[list[str]] = None,
          now: Optional[float] = None) -> dict:
    """The map, for the page: {"nodes": [...], "links": [[a, b], ...],
    "counts": {kind: n}}. Each argument left out is read from where Flash
    keeps it; the page passes its own chats and made files, which are
    newer than what is on disk."""

    from . import workspace

    now = time.time() if now is None else now
    if projects is None:
        try:
            projects = workspace.projects()
        except (OSError, ValueError):
            projects = []
    if chats is None:
        try:
            chats = workspace.load_chats()
        except (OSError, ValueError):
            chats = []
    if terminal is None:
        terminal = _terminal_sessions()
    if remembered is None:
        remembered = _memory_lines()

    atlas = _Map()
    roots: dict[str, list[str]] = {}
    for project in projects:
        pid = getattr(project, "id", "")
        if not pid:
            continue
        folders = [getattr(project, "path", "")] + list(
            getattr(project, "folders", []) or [])
        roots[pid] = [f for f in folders if f]
        atlas.add("p:" + pid, "project", getattr(project, "name", pid),
                  sub=getattr(project, "path", ""), at=float(
                      getattr(project, "created", 0) or 0),
                  open={"project": pid})

    # Threads: the page's chats, then the terminal's, newest first.
    threads: list[tuple[float, str, dict, str]] = []
    for chat in chats or []:
        if chat.get("messages") and chat.get("id"):
            threads.append((float(chat.get("updated") or 0), "chat", chat,
                            str(chat.get("project") or "")))
    for kept in terminal or []:
        if not kept.get("id"):
            continue
        project = next((pid for pid, folders in roots.items()
                        if _under(str(kept.get("cwd") or ""), folders)), "")
        threads.append((float(kept.get("updated") or 0), "terminal", kept,
                        project))
    threads.sort(key=lambda t: -t[0])
    said: dict[str, str] = {}
    home: dict[str, str] = {}    # node id: the project it is in
    for at, where, thread, project in threads[:MOST_THREADS]:
        if where == "chat":
            node_id = "t:" + str(thread["id"])
            opens = {"chat": thread["id"]}
        else:
            node_id = "s:" + str(thread["id"])
            opens = {"resume": str(thread.get("title") or thread["id"])}
        messages = thread.get("messages") or []
        node = atlas.add(node_id, "thread",
                         str(thread.get("title") or "Untitled chat"),
                         sub="In the terminal" if where == "terminal"
                         else "", at=at, open=opens)
        node["weight"] = 1 + min(len(messages), 60) // 6
        if project and "p:" + project in atlas.nodes:
            atlas.link(node_id, "p:" + project)
            atlas.nodes["p:" + project]["weight"] += 1
            home[node_id] = project
        said[node_id] = _said(messages) + "\n" + _said(messages,
                                                       "assistant")
        said[node_id + "/user"] = _said(messages)

    # Files: what Flash made, each with its chat, then the newest files in
    # each project's folders, with the project and any chat that names it.
    files = 0
    for found in made or []:
        if files >= MOST_FILES:
            break
        chat_node = "t:" + str(found.get("chat") or "")
        node_id = "m:" + str(found.get("id") or "")
        if node_id == "m:":
            continue
        atlas.add(node_id, "file", str(found.get("name") or "File"),
                  sub="Made in " + str(found.get("chat_title") or "a chat"),
                  at=float(found.get("made") or 0), open={"made": found})
        atlas.link(node_id, chat_node)
        files += 1
    for pid, folders in roots.items():
        kept_here = 0
        for folder in folders:
            for stamp, path in _walk(folder):
                if kept_here >= MOST_FILES_PER_PROJECT or files >= MOST_FILES:
                    break
                try:
                    rel = str(path.relative_to(Path(folder).expanduser()))
                except ValueError:
                    rel = path.name
                node_id = _id("f:", str(path))
                atlas.add(node_id, "file", path.name, sub=rel, at=stamp,
                          open={"path": str(path)})
                atlas.link(node_id, "p:" + pid)
                home[node_id] = pid
                kept_here += 1
                files += 1
    _files_named(atlas, said, home)

    # People: named in the user's own words, in memory and the profile,
    # and by any other source.
    _people(atlas, said, remembered or [])

    nodes = list(atlas.nodes.values())
    counts = {kind: sum(1 for n in nodes if n["kind"] == kind)
              for kind in KINDS}
    return {"nodes": nodes, "links": [list(pair) for pair in
                                      sorted(atlas.links)],
            "counts": counts, "at": now}


def _files_named(atlas: _Map, said: dict[str, str],
                 home: dict[str, str]) -> None:
    """Link each project file to the chats that name it: a chat in the
    same project by its path or a file name distinctive enough to mean
    it, any other chat only by its path, or by a name no other file
    has, so a README.md named in passing is not every project's."""

    files = [n for n in atlas.nodes.values()
             if n["kind"] == "file" and n["id"].startswith("f:")]
    if not files:
        return
    names: dict[str, int] = {}
    for node in files:
        names[node["label"]] = names.get(node["label"], 0) + 1

    def named(name: str, text: str) -> bool:
        return len(name) >= 6 and "." in name.strip(".") and bool(
            re.search(rf"(?<![\w/.-]){re.escape(name)}\b", text))

    for node_id, text in said.items():
        if node_id.endswith("/user") or not text:
            continue
        found = 0
        for node in files:
            sub, name = node.get("sub") or "", node["label"]
            same = home.get(node_id) and home.get(node_id) == home.get(
                node["id"])
            by_path = len(sub) > len(name) and sub in text
            if by_path or (named(name, text)
                           and (same or names[name] == 1)):
                atlas.link(node["id"], node_id)
                found += 1
                if found >= MOST_NAMED:
                    break


def _people(atlas: _Map, said: dict[str, str],
            remembered: list[str]) -> None:
    people: dict[str, dict] = {}

    def person(name: str) -> dict:
        key = name.lower()
        if key not in people:
            people[key] = {"name": name, "threads": set(), "mentions": 0,
                           "about": ""}
        return people[key]

    for node_id, text in said.items():
        if not node_id.endswith("/user"):
            continue
        thread = node_id[:-len("/user")]
        for name in names_in(text):
            found = person(name)
            found["threads"].add(thread)
            found["mentions"] += 1
    for line in remembered:
        for name in names_in(line):
            found = person(name)
            found["mentions"] += 1
            if not found["about"]:
                found["about"] = line.strip()[:200]
    for source in PEOPLE_SOURCES:
        try:
            given = list(source())
        except Exception:  # noqa: BLE001  (one source may fail)
            continue
        for item in given:
            name = str(item.get("name") or "").strip()
            if not name:
                continue
            found = person(name)
            found["mentions"] += 1
            if item.get("about") and not found["about"]:
                found["about"] = str(item["about"])[:200]
            for chat in item.get("threads") or []:
                found["threads"].add("t:" + str(chat))

    # A one-word name that is the first word of a longer one is them.
    for key, found in list(people.items()):
        if " " in key:
            continue
        fuller = [k for k in people if k.startswith(key + " ")]
        if len(fuller) == 1:
            into = people[fuller[0]]
            into["threads"] |= found["threads"]
            into["mentions"] += found["mentions"]
            into["about"] = into["about"] or found["about"]
            del people[key]

    ranked = sorted(people.values(),
                    key=lambda p: (-len(p["threads"]), -p["mentions"],
                                   p["name"]))
    for found in ranked[:MOST_PEOPLE]:
        node_id = _id("u:", found["name"].lower())
        count = len(found["threads"])
        atlas.add(node_id, "person", found["name"],
                  sub=found["about"] or (
                      f"In {count} chat{'' if count == 1 else 's'}"
                      if count else "In what Flash remembers"),
                  open={})
        atlas.nodes[node_id]["weight"] = 1 + min(found["mentions"], 12)
        for thread in found["threads"]:
            atlas.link(node_id, thread)
