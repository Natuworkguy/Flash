"""Bringing over what another agent kept, not only what it remembers.

People leave an assistant with more than facts about them: their chats,
their projects and the files in them, the instructions they gave it, the
skills, characters and saved prompts they made, scheduled tasks, the
tool servers it reached and the commands it could run without asking.
This reads whatever of that a source holds and puts each where Flash
keeps the same thing:

    memories       ~/.flash_memory.md              (memory.py)
    instructions   ~/.flash/instructions.md        (instructions.py)
    chats          the web UI's chats               (workspace.py)
    projects       a project, its folder holding its files, its memory
    skills         ~/.flash/skills/<name>/SKILL.md  (skills.py)
    tasks          ~/.flash/tasks.json              (workbench.py)
    connectors     ~/.flash/mcp.json                (connectors.py)
    rules          ~/.flash/rules.json              (rules.py)

A source is a file, a folder or a .zip of either. What is read:

- an app's data export: its conversations in either shape chat apps
  write them (a tree of messages per chat, or a list of messages),
  attached files and pictures, custom instructions where the export
  keeps them, projects with their instructions and documents, and the
  memory it kept about the user and each project; and the activity
  list an account's data download gives (one prompt and its answer
  per entry);
- an agent's own folder on this computer (a dot folder in the home
  folder, say): an instructions file named in capitals at its top
  (NOTES.md, say), a .<name>rules file, rules/*.md, skills/<name>/SKILL.md,
  agents/*.md (characters, kept as skills), commands/ and prompts/
  (saved prompts, as Markdown or TOML, kept as skills), tool servers in
  any JSON with "mcpServers" or TOML with [mcp_servers.<name>], the
  commands it may run ("permissions": {"allow", "ask", "deny"}), a
  memory/ folder, and its saved sessions as JSON Lines;
- chats in the plain shape most tools write: {"title", "messages":
  [{"role", "content"}]}, one or a list;
- Flash's own open bundle, which any script or program can write
  (docs/GUIDE.md, Importing from another agent, has its shape), and an
  extension's importer ("importers" in its manifest), which reads a
  source of its own and answers with a bundle;
- anything else that is text: facts, one a line, as memory takes them.

Nothing is sent anywhere and no model rewrites anything: what is read is
kept as it was written. Bringing the same source over twice adds nothing
the second time (BROUGHT keeps what came over already). Rules let
commands run without asking, so they come over only when picked.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import html
import json
import math
import os
import re
import shutil
import tempfile
import time
import uuid
import zipfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

KINDS = ("memories", "instructions", "chats", "projects", "skills", "tasks",
         "connectors", "rules")
LABELS = {
    "memories": "Memories",
    "instructions": "Custom instructions",
    "chats": "Chats",
    "projects": "Projects and their files",
    "skills": "Skills, characters and saved prompts",
    "tasks": "Scheduled tasks",
    "connectors": "Tool servers",
    "rules": "Commands it could run without asking",
}
# What comes over unless asked otherwise: everything but rules, which let
# a command run without a question, so they are the user's to pick.
DEFAULT_KINDS = tuple(k for k in KINDS if k != "rules")

# The key that marks Flash's open bundle, and its version.
BUNDLE_KEY = "flash_import"
BUNDLE_VERSION = 1

MAX_FILES = 20000
MAX_DEPTH = 7
MAX_JSON_BYTES = 20 * 1024 * 1024
# An export's conversations file holds every chat ever had.
MAX_EXPORT_BYTES = 1024 * 1024 * 1024
# Parse large conversation arrays one conversation at a time, never a
# gigabyte JSON document plus its decoded copy in RAM.
MAX_RECORD_CHARS = 16 * 1024 * 1024
MAX_KEPT_CHARS = 16 * 1024 * 1024
MAX_KEPT_MESSAGES = 100_000
JSON_CHUNK = 64 * 1024
MAX_JSONL_BYTES = 200 * 1024 * 1024
MAX_TEXT_BYTES = 2 * 1024 * 1024
MAX_CHATS = 5000
MAX_MESSAGE_CHARS = 200_000
MAX_PROJECT_FILES = 200
MAX_SKILL_FILES = 30
MAX_ZIP_BYTES = 4 * 1024 * 1024 * 1024
MAX_ZIP_MEMBERS = 200_000
MAX_ATTACHED_BYTES = 20 * 1024 * 1024

# Folders an agent keeps that hold nothing of the user's: caches, logs,
# what its plugins brought (theirs to bring again), version control.
SKIP_DIRS = frozenset({
    ".git", ".hg", ".svn", "node_modules", "__pycache__", ".venv", "venv",
    "cache", "caches", ".cache", "logs", "log", "debug", "tmp", "temp",
    "plugins", "marketplaces", "telemetry", "statsig", "shell-snapshots",
    "todos", "ide", "downloads", "backups", "file-history", "updates",
})
# A capitalised .md at the top of a folder that is not instructions.
NOT_INSTRUCTIONS = frozenset({
    "README", "LICENSE", "LICENCE", "CHANGELOG", "CHANGES", "CONTRIBUTING",
    "SECURITY", "CODE_OF_CONDUCT", "NOTICE", "AUTHORS", "HISTORY", "TODO",
    "SUPPORT", "MAINTAINERS", "COPYING", "INSTALL", "UPGRADING", "SKILL",
})
_CAPITAL_MD = re.compile(r"^[A-Z][A-Z0-9_-]{1,40}\.md$")
_RULES_FILE = re.compile(r"^\.[a-z][a-z0-9-]{1,30}rules$")
# A whole message that is only a tag the tool wrapped around what it put
# in for itself (<context>...</context>): not something the user said.
_WRAPPED = re.compile(r"^(?:\s*<([A-Za-z][\w-]*)[^>]*>.*?</\1>\s*)+$",
                      re.DOTALL)
_TAG = re.compile(r"<[^>]+>")
# A line a chat app puts before what the user wrote in a settings box.
_PREAMBLE = re.compile(r"^the user (?:provided|has provided|shared)\b",
                       re.IGNORECASE)


@dataclass
class Found:
    """What a source holds, in Flash's terms, before any of it is kept.

    chats: {"title", "created", "updated", "key", "project", "cwd",
    "messages": [{"role", "text", "files": [Path], "attached": [{"name",
    "text"}]}]}. projects: {"key", "name", "instructions", "memory":
    [str], "files": [{"name", "text" or "data"}]}. skills: {"name",
    "description", "content", "kind", "files": [{"name", "text"}]}.
    tasks: {"name", "prompt", "schedule"}. connectors: name to its
    server spec. rules: {"kind", "match", "verdict"}.
    """

    memories: list[str] = field(default_factory=list)
    instructions: list[str] = field(default_factory=list)
    chats: list[dict] = field(default_factory=list)
    projects: list[dict] = field(default_factory=list)
    skills: list[dict] = field(default_factory=list)
    tasks: list[dict] = field(default_factory=list)
    connectors: dict = field(default_factory=dict)
    rules: list[dict] = field(default_factory=list)
    # What was read, in words ("2 conversation exports"), and what was
    # left out and why.
    sources: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    # Each project's memory that came apart from the project, by key.
    project_memory: dict = field(default_factory=dict)
    # Files beside an export that its chats point to, by name.
    assets: list[Path] = field(default_factory=list)
    # The newest custom instructions an export's chats carried:
    # (when, about the user, how to reply).
    context: Optional[tuple] = None
    # Counting only: saved sessions are counted, one a file, not read.
    quick: bool = False
    sessions: int = 0
    kept_chars: int = 0
    kept_messages: int = 0

    def source(self, what: str) -> None:
        if what not in self.sources:
            self.sources.append(what)

    def note(self, what: str) -> None:
        if what not in self.notes:
            self.notes.append(what)

    def counts(self) -> dict:
        return {
            "memories": len(self.memories), "instructions": len(
                self.instructions), "chats": len(self.chats),
            "projects": len(self.projects), "skills": len(self.skills),
            "tasks": len(self.tasks), "connectors": len(self.connectors),
            "rules": len(self.rules),
        }

    def counts_all(self) -> dict:
        counted = self.counts()
        counted["chats"] += self.sessions
        return counted

    def empty(self) -> bool:
        if self.sessions:
            return False
        return not any(self.counts().values())


# Readers that extensions or other Python code add (register()): each is
# given the path and the Found, and adds to it.
Reader = Callable[[Path, Found], None]
_readers: list[Reader] = []


def register(reader: Reader) -> Reader:
    """Have READER read every source too, after Flash's own: a function
    of (path, found) that adds what it understands to FOUND. Returns it,
    so it can be used as a decorator."""

    if reader not in _readers:
        _readers.append(reader)
    return reader


def unregister(reader: Reader) -> None:
    if reader in _readers:
        _readers.remove(reader)


def _flash_home() -> Path:
    # Looked up each time, so a test that moves the home moves it.
    return Path.home() / ".flash"


# --- Reading ----------------------------------------------------------------


@contextlib.contextmanager
def reading(source: str, text: str = "",
            quick: bool = False) -> Iterator[Found]:
    """What SOURCE (a path) holds, or with TEXT, what pasted text holds.
    A .zip is unpacked into a folder of its own for as long as this
    lasts. QUICK only counts saved sessions, a file each, for a list to
    show fast. Raises OSError for a path that cannot be read."""

    found = Found(quick=quick)
    made: list[Path] = []
    try:
        if text:
            _read_text("pasted text", text, found)
        else:
            path = Path(os.path.expanduser(str(source or "").strip()))
            if not str(source or "").strip():
                raise OSError("Say which file or folder to bring over.")
            if not path.exists():
                raise OSError(f"{path} is not there.")
            _read_path(path, found, made)
            for reader in list(_readers):
                try:
                    reader(path, found)
                except Exception as exc:  # noqa: BLE001  # pylint: disable=broad-except
                    found.note(f"An importer could not read it: {exc}")
            if not quick:
                _extension_importers(path, found)
        _finish(found)
        yield found
    finally:
        for folder in made:
            shutil.rmtree(folder, ignore_errors=True)


def read(source: str = "", text: str = "", quick: bool = False) -> Found:
    """reading(), for what needs no files beside an export kept: the
    counts, say."""

    with reading(source, text, quick) as found:
        return found


def _read_path(path: Path, found: Found, made: list[Path]) -> None:
    if path.is_dir():
        _read_folder(path, found, made)
        return
    if path.suffix.lower() == ".zip":
        _read_zip(path, found, made)
        return
    _read_file(path, path.parent, found, made, top=True, alone=True)


def _read_zip(path: Path, found: Found, made: list[Path]) -> None:
    folder = Path(tempfile.mkdtemp(prefix="flash-bringover-"))
    made.append(folder)
    try:
        with zipfile.ZipFile(path) as archive:
            members = archive.infolist()
            if len(members) > MAX_ZIP_MEMBERS:
                raise OSError(f"{path.name} holds too many files.")
            if sum(m.file_size for m in members) > MAX_ZIP_BYTES:
                raise OSError(f"{path.name} is too large to unpack.")
            root = folder.resolve()
            for member in members:
                name = member.filename.replace("\\", "/")
                target = (folder / name).resolve()
                # Nothing written outside the folder, and no links.
                if not str(target).startswith(str(root) + os.sep):
                    continue
                if (member.external_attr >> 16) & 0o170000 == 0o120000:
                    continue
                if member.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(member) as given, open(target, "wb") as out:
                    shutil.copyfileobj(given, out)
    except zipfile.BadZipFile as exc:
        raise OSError(f"{path.name} is not a zip that opens: {exc}") from exc
    # A zip of one folder reads as that folder.
    inside = [p for p in folder.iterdir() if not p.name.startswith("__")]
    _read_folder(inside[0] if len(inside) == 1 and inside[0].is_dir()
                 else folder, found, made)


def _walk(root: Path) -> list[tuple[Path, int]]:
    """Every file under ROOT worth a look, with how deep it is, ROOT's
    own at 0."""

    files: list[tuple[Path, int]] = []
    flash = _flash_home().resolve()
    for here, dirs, names in os.walk(root):
        rel = Path(here).relative_to(root)
        depth = len(rel.parts)
        dirs[:] = sorted(
            d for d in dirs
            if d.lower() not in SKIP_DIRS and depth < MAX_DEPTH
            and Path(here, d).resolve() != flash
            and not Path(here, d).is_symlink()
        )
        for name in sorted(names):
            file = Path(here) / name
            if file.is_symlink() or not file.is_file():
                continue
            files.append((file, depth))
            if len(files) >= MAX_FILES:
                return files
    return files


def _read_folder(root: Path, found: Found, made: list[Path]) -> None:
    files = _walk(root)
    found.assets += [p for p, _ in files
                     if p.suffix.lower() not in (".json", ".jsonl", ".md",
                                                 ".toml", ".txt", ".mdc")]
    if (root / ".git").exists():
        # A project's own notes for agents: Flash reads AGENTS.md or
        # FLASH.md there itself, so they are not the user's instructions.
        found.note(f"{root.name} is a project folder: its notes for "
                   "agents stay with it, where Flash reads them.")
    for path, depth in files:
        try:
            _read_file(path, root, found, made, top=depth == 0,
                       repo=(root / ".git").exists())
        except (OSError, UnicodeDecodeError) as exc:
            if path.name.lower().startswith("conversations"):
                raise OSError(f"Could not read {path.name}: {exc}") from exc
            found.note(f"Could not read {path.name}: {exc}")


def _size(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


def _conversation_array(path: Path, found: Found) -> None:
    """Stream a top-level conversation array with a bounded record buffer.

    Refuse an oversized record or malformed array before anything is
    kept, rather than decoding the whole export at once.
    """
    decoder = json.JSONDecoder()
    with path.open(encoding="utf-8-sig") as source:
        buffer = ""
        ended = False

        def more() -> None:
            nonlocal buffer, ended
            chunk = source.read(JSON_CHUNK)
            buffer += chunk
            ended = not chunk
            if len(buffer) > MAX_RECORD_CHARS + JSON_CHUNK:
                raise OSError("One conversation is too large to read safely. "
                              "Import a smaller export.")

        def ready() -> str:
            nonlocal buffer
            while True:
                buffer = buffer.lstrip()
                if buffer or ended:
                    return buffer[:1]
                more()

        if ready() != "[":
            raise OSError("This large export is not a conversation array. "
                          "Import a smaller export.")
        buffer = buffer[1:]
        first = True
        while True:
            mark = ready()
            if mark == "]":
                buffer = buffer[1:]
                if ready():
                    raise OSError("Unexpected data after the "
                                  "conversation array.")
                return
            if not first:
                if mark != ",":
                    raise OSError("The conversation array is incomplete.")
                buffer = buffer[1:]
                ready()
            first = False
            while True:
                try:
                    item, length = decoder.raw_decode(buffer)
                    # A number could end at a chunk boundary; ensure a
                    # delimiter has actually arrived.
                    if length == len(buffer) and not ended:
                        more()
                        continue
                    if length > MAX_RECORD_CHARS:
                        raise OSError("One conversation is too large "
                                      "to read safely.")
                    break
                except json.JSONDecodeError as exc:
                    if ended:
                        raise OSError("The conversation array is not "
                                      "valid JSON.") from exc
                    more()
            buffer = buffer[length:]
            if isinstance(item, dict):
                _read_json([item], path.name, found)


def _as_list(value: Any) -> list:
    return value if isinstance(value, list) else []


def _read_file(path: Path, root: Path, found: Found, made: list[Path],
               top: bool = False, alone: bool = False,
               repo: bool = False) -> None:
    name = path.name
    suffix = path.suffix.lower()
    parts = [p.lower() for p in path.relative_to(root).parts[:-1]] \
        if path.is_relative_to(root) else []
    size = _size(path)

    if suffix == ".zip" and alone:
        _read_zip(path, found, made)
        return
    if suffix == ".json":
        big = name.lower().startswith("conversations")
        if size > (MAX_EXPORT_BYTES if big else MAX_JSON_BYTES):
            found.note(f"{name} is too large to read.")
            return
        if big and size > MAX_JSON_BYTES:
            _conversation_array(path, found)
            return
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
        except ValueError:
            if alone:
                _read_text(name, path.read_text(encoding="utf-8"), found)
            return
        _read_json(data, name, found, alone=alone)
        return
    if suffix == ".jsonl":
        if found.quick:
            found.sessions += 1
        elif size <= MAX_JSONL_BYTES:
            _read_jsonl(path, found)
        return
    if suffix == ".toml" and size <= MAX_TEXT_BYTES:
        _read_toml(path, parts, found)
        return
    if suffix not in (".md", ".mdc", ".txt") or size > MAX_TEXT_BYTES:
        if alone and size <= MAX_TEXT_BYTES:
            with contextlib.suppress(UnicodeDecodeError):
                _read_text(name, path.read_text(encoding="utf-8"), found)
        return

    text = path.read_text(encoding="utf-8")
    if name == "SKILL.md" and len(parts) >= 2 and parts[-2] == "skills":
        _skill_folder(path.parent, text, found)
    elif name == "SKILL.md" and alone:
        _skill_folder(path.parent, text, found)
    elif parts and parts[-1] == "agents" and suffix == ".md":
        _character(path, text, found)
    elif "commands" in parts or "prompts" in parts:
        if suffix == ".md":
            _saved_prompt(path, parts, text, found)
    elif parts and parts[-1] == "rules":
        _instructions(_strip_head(text), f"{path.parent.name}/{name}", found)
    elif parts and parts[-1] in ("memory", "memories"):
        _facts(text, found)
        found.source("memory notes")
    elif (top or alone) and _CAPITAL_MD.match(name) \
            and path.stem.upper() not in NOT_INSTRUCTIONS:
        if not repo:
            _instructions(_strip_head(text), name, found)
    elif top and _RULES_FILE.match(name):
        if not repo:
            _instructions(text, name, found)
    elif alone:
        _read_text(name, text, found)


def _read_text(name: str, text: str, found: Found) -> None:
    """Pasted or plain text: JSON when it is, else facts one a line."""

    stripped = (text or "").strip()
    if stripped[:1] in "[{":
        try:
            data = json.loads(stripped)
        except ValueError:
            data = None
        if data is not None:
            _read_json(data, name, found, alone=True)
            return
    if stripped.startswith("---") and "\nname:" in stripped[:400]:
        # A SKILL.md pasted whole.
        fields, body = _parse_head(stripped)
        if fields.get("description") and body:
            found.skills.append({"name": fields.get("name") or "skill",
                                 "description": fields["description"],
                                 "content": body, "kind": "skill"})
            found.source("a skill")
            return
    before = len(found.memories)
    _facts(stripped, found)
    if len(found.memories) > before:
        found.source("a list of memories")


def _facts(text: str, found: Found) -> None:
    from . import memory  # deferred: memory is light, but keep it so

    for fact in memory.parse_import(text):
        if fact.startswith("**") and fact.endswith("**"):
            continue
        if fact.lower() not in {f.lower() for f in found.memories}:
            found.memories.append(fact)


def _instructions(text: str, where: str, found: Found) -> None:
    text = (text or "").strip()
    if text and text not in found.instructions:
        found.instructions.append(text)
        found.source(f"instructions ({where})")


# --- JSON --------------------------------------------------------------------


def _dicts(data: Any) -> list[dict]:
    return [d for d in data if isinstance(d, dict)] \
        if isinstance(data, list) else []


def _has(items: list[dict], *keys: str) -> bool:
    """Whether most of ITEMS (the first 20) have one of KEYS."""

    sample = items[:20]
    if not sample:
        return False
    hits = sum(any(k in item for k in keys) for item in sample)
    return hits * 2 > len(sample)


def _read_json(data: Any, name: str, found: Found,
               alone: bool = False) -> None:
    if isinstance(data, dict) and data.get(BUNDLE_KEY):
        _bundle(data, found)
        return
    if isinstance(data, dict):
        servers = _mcp_servers(data)
        if servers:
            for key, spec in servers.items():
                found.connectors.setdefault(key, spec)
            found.source("tool servers")
        allowed = data.get("permissions")
        if isinstance(allowed, dict):
            _permissions(allowed, found)
        if isinstance(data.get("conversations"), list):
            _read_json(data["conversations"], name, found)
        if isinstance(data.get("chats"), list):
            _read_json(data["chats"], name, found)
        if isinstance(data.get("messages"), list):
            _plain_chat(data, found)
        if isinstance(data.get("chat"), dict):
            _plain_chat(data, found)
        listed = data.get("memories", data.get("facts"))
        if isinstance(listed, list) and (alone or "memor" in name.lower()):
            _listed_facts(listed, found)
        return

    items = _dicts(data)
    if not items:
        if isinstance(data, list) and data and all(
                isinstance(x, str) for x in data) and (
                alone or "memor" in name.lower()):
            _listed_facts(data, found)
        return
    if _has(items, "mapping"):
        for item in items:
            _tree_chat(item, found)
        found.source("a conversation export")
    elif _has(items, "chat_messages"):
        for item in items:
            _list_chat(item, found)
        found.source("a conversation export")
    elif _has(items, "prompt_template", "docs") and _has(items, "name"):
        for item in items:
            _export_project(item, found)
        found.source("projects")
    elif _has(items, "conversations_memory", "project_memories"):
        for item in items:
            _export_memory(item, found)
        found.source("memory")
    elif _has(items, "safeHtmlItem") and _has(items, "time"):
        _activity(items, found)
    elif _has(items, "messages", "chat"):
        for item in items:
            _plain_chat(item, found)
        found.source("chats")
    elif _has(items, "text") and (alone or "memor" in name.lower()):
        _listed_facts(items, found)


def _listed_facts(items: list, found: Found) -> None:
    for item in items:
        text = item.get("text") or item.get("content") or item.get(
            "memory") if isinstance(item, dict) else item
        fact = " ".join(str(text or "").split())[:500]
        if fact and fact.lower() not in {f.lower() for f in found.memories}:
            found.memories.append(fact)
    found.source("a list of memories")


def _mcp_servers(data: dict, depth: int = 0) -> dict:
    """Every tool server in DATA: its "mcpServers", and those of the
    objects in it (a config that keeps some per project)."""

    out: dict = {}
    servers = data.get("mcpServers")
    if isinstance(servers, dict):
        for key, spec in servers.items():
            if isinstance(spec, dict) and (spec.get("command")
                                           or spec.get("url")):
                out.setdefault(str(key), spec)
    if depth < 2:
        for value in data.values():
            if isinstance(value, dict):
                for key, spec in _mcp_servers(value, depth + 1).items():
                    out.setdefault(key, spec)
    return out


_TOOL_CALL = re.compile(r"^([A-Za-z]+)\((.*)\)$")


def _permissions(allowed: dict, found: Found) -> None:
    """Which shell commands the other agent could run, ask about, or
    never run: "Shell(npm test:*)" style entries, the shell ones only."""

    from . import rules  # deferred: rules reads the home folder

    verdicts = {"allow": "allow", "ask": "ask", "deny": "never"}
    for key, verdict in verdicts.items():
        for entry in allowed.get(key) or []:
            match = _TOOL_CALL.match(str(entry).strip())
            if not match or match.group(1).lower() not in ("bash", "shell"):
                continue
            command = re.sub(r"[:\s]*\*+$", "", match.group(2)).strip()
            if not command:
                continue
            first = command.split()[0].lower()
            if verdict == "allow" and first in rules.NO_ALLOW:
                found.note(f"Left out an allow for `{command}`: Flash "
                           "always asks before it.")
                continue
            rule = {"kind": "command", "match": command, "verdict": verdict}
            if rule not in found.rules:
                found.rules.append(rule)
    if found.rules:
        found.source("command rules")


def _parse_time(value: Any) -> float:
    if isinstance(value, (int, float)):
        try:
            number = float(value) / (1000 if value > 1e11 else 1)
        except OverflowError:
            return 0.0
        return number if math.isfinite(number) else 0.0
    text = str(value or "").strip()
    if not text:
        return 0.0
    try:
        number = float(text)
        return number if math.isfinite(number) else 0.0
    except ValueError:
        pass
    try:
        return dt.datetime.fromisoformat(text.replace("Z", "+00:00")
                                         ).timestamp()
    except ValueError:
        return 0.0


def _key(*parts: Any) -> str:
    return hashlib.sha1("\x1f".join(str(p) for p in parts).encode(
        "utf-8", "replace"), usedforsecurity=False).hexdigest()[:16]


def _add_chat(found: Found, title: Any, messages: list[dict], key: str,
              created: Any = 0, updated: Any = 0, project: str = "",
              cwd: str = "") -> None:
    if not any(m["role"] == "user" for m in messages):
        return
    if len(found.chats) >= MAX_CHATS:
        found.note(f"Only the first {MAX_CHATS} chats come over at once.")
        return
    first = next(m["text"] for m in messages if m["role"] == "user")
    made = _parse_time(created) or _parse_time(messages[0].get("at"))
    amount = sum(len(m["text"]) + sum(
        len(a.get("text") or "") for a in m.get("attached") or [])
        for m in messages)
    found.kept_chars += amount
    found.kept_messages += len(messages)
    if (found.kept_chars > MAX_KEPT_CHARS
            or found.kept_messages > MAX_KEPT_MESSAGES):
        raise OSError("This export is too big to import safely at once. "
                      "Import smaller batches of conversations instead.")
    found.chats.append({
        "title": " ".join(str(title or "").split())[:60]
        or " ".join(first.split())[:60] or "Brought over",
        "messages": messages,
        "created": made or time.time(),
        "updated": _parse_time(updated) or made or time.time(),
        "key": key or _key(first, made),
        "project": project,
        "cwd": cwd,
    })


def _message(role: str, text: str, at: Any = 0,
             files: Optional[list] = None,
             attached: Optional[list] = None) -> dict:
    return {"role": role, "text": (text or "").strip()[:MAX_MESSAGE_CHARS],
            "at": at, "files": files or [], "attached": attached or []}


def _blocks_text(content: Any) -> str:
    """The words in a message's content: a string, or a list of blocks
    of which the text ones count (thinking and tool calls do not)."""

    if isinstance(content, str):
        return content
    if isinstance(content, dict):
        content = [content]
    texts = []
    for block in content if isinstance(content, list) else []:
        if isinstance(block, str):
            texts.append(block)
        elif isinstance(block, dict) and isinstance(block.get("text"), str) \
                and block.get("type", "text") in (
                    "text", "input_text", "output_text"):
            texts.append(block["text"])
    return "\n\n".join(t for t in texts if t.strip())


def _role(value: Any) -> str:
    value = str(value or "").lower()
    if value in ("user", "human", "you"):
        return "user"
    if value in ("assistant", "ai", "bot", "model", "gpt", "agent"):
        return "assistant"
    return ""


def _asset(found: Found, pointer: str) -> Optional[Path]:
    """The file beside an export that POINTER (its "scheme://file-id")
    names, if it is there."""

    file_id = pointer.rsplit("/", 1)[-1].strip()
    if len(file_id) < 6:
        return None
    for path in found.assets:
        if path.name.startswith(file_id) and _size(path) <= MAX_ATTACHED_BYTES:
            return path
    return None


def _tree_chat(item: dict, found: Found) -> None:
    """One conversation from an export that keeps each as a tree of
    messages (every edit a branch): the branch it was left on."""

    mapping = item.get("mapping")
    if not isinstance(mapping, dict):
        return
    node = item.get("current_node")
    if node not in mapping:
        # The newest message is where it was left.
        node = max(mapping, key=lambda k: _parse_time(
            ((mapping[k] or {}).get("message") or {}).get("create_time")),
            default=None)
    chain, seen = [], set()
    while node in mapping and node not in seen:
        seen.add(node)
        chain.append(mapping[node] or {})
        node = (mapping[node] or {}).get("parent")
    chain.reverse()

    messages = []
    for step in chain:
        msg = step.get("message") or {}
        content = msg.get("content") or {}
        kind = content.get("content_type")
        if kind == "user_editable_context":
            when = _parse_time(item.get("update_time"))
            if found.context is None or when >= found.context[0]:
                found.context = (when, str(content.get("user_profile") or ""),
                                 str(content.get("user_instructions") or ""))
            continue
        role = _role((msg.get("author") or {}).get("role"))
        if not role or kind not in ("text", "multimodal_text"):
            continue
        if (msg.get("metadata") or {}).get(
                "is_visually_hidden_from_conversation"):
            continue
        texts, files = [], []
        for part in content.get("parts") or []:
            if isinstance(part, str):
                texts.append(part)
            elif isinstance(part, dict):
                if isinstance(part.get("text"), str):
                    texts.append(part["text"])
                pointer = str(part.get("asset_pointer") or "")
                kept = _asset(found, pointer) if pointer else None
                if kept is not None:
                    files.append(kept)
        text = "\n".join(t for t in texts if t).strip()
        if text or files:
            messages.append(_message(role, text, msg.get("create_time"),
                                     files))
    _add_chat(found, item.get("title"), messages,
              "tree:" + str(item.get("conversation_id") or item.get("id")
                            or _key(item.get("title"),
                                    item.get("create_time"))),
              item.get("create_time"), item.get("update_time"))


def _list_chat(item: dict, found: Found) -> None:
    """One conversation from an export that keeps each as a list of
    messages, with the text of files attached to them."""

    messages = []
    for msg in _as_list(item.get("chat_messages")):
        if not isinstance(msg, dict):
            continue
        role = _role(msg.get("sender") or msg.get("role"))
        if not role:
            continue
        text = _blocks_text(msg.get("content")) or str(msg.get("text") or "")
        attached = []
        for kept in _as_list(msg.get("attachments")):
            if isinstance(kept, dict) and kept.get("extracted_content"):
                attached.append({
                    "name": str(kept.get("file_name") or "attached file"),
                    "text": str(kept["extracted_content"])[:MAX_MESSAGE_CHARS],
                })
        for kept in _as_list(msg.get("files")):
            name = kept.get("file_name") if isinstance(kept, dict) else None
            if name and not any(a["name"] == name for a in attached):
                attached.append({"name": str(name), "text": ""})
        if text.strip() or attached:
            messages.append(_message(role, text, msg.get("created_at"),
                                     attached=attached))
    inside = item.get("project")
    project = item.get("project_uuid") or (
        inside.get("uuid") if isinstance(inside, dict) else "")
    _add_chat(found, item.get("name") or item.get("title"), messages,
              "list:" + str(item.get("uuid") or _key(item.get("name"),
                                                     item.get("created_at"))),
              item.get("created_at"), item.get("updated_at"),
              project=f"list:{project}" if project else "")


def _export_project(item: dict, found: Found) -> None:
    if item.get("is_starter_project"):
        return
    name = " ".join(str(item.get("name") or "").split())
    if not name:
        return
    instructions = str(item.get("prompt_template") or "").strip()
    about = str(item.get("description") or "").strip()
    files = []
    for doc in _as_list(item.get("docs")):
        if isinstance(doc, dict) and doc.get("content"):
            files.append({"name": str(doc.get("filename") or "document.md"),
                          "text": str(doc["content"])})
    found.projects.append({
        "key": f"list:{item.get('uuid') or _key(name)}",
        "name": name,
        "instructions": instructions,
        "about": about,
        "memory": [],
        "files": files,
    })


def _export_memory(item: dict, found: Found) -> None:
    whole = item.get("conversations_memory")
    if isinstance(whole, str):
        _facts(whole, found)
    projects = item.get("project_memories")
    for project, text in (projects if isinstance(projects, dict)
                          else {}).items():
        if isinstance(text, str):
            from . import memory  # deferred: light, but kept so

            facts = [f for f in memory.parse_import(text)
                     if not (f.startswith("**") and f.endswith("**"))]
            found.project_memory.setdefault(f"list:{project}", []).extend(
                facts)


def _activity(items: list[dict], found: Found) -> None:
    """An account data download's activity for an assistant: one entry per
    prompt, its answer as HTML. One chat a day, in order."""

    days: dict[str, list[dict]] = {}
    for item in sorted(items, key=lambda i: _parse_time(i.get("time"))):
        title = str(item.get("title") or "")
        asked = re.sub(r"^\s*(?:Prompted|Asked)\s+", "", title)
        answer = ""
        for part in item.get("safeHtmlItem") or []:
            if isinstance(part, dict) and part.get("html"):
                answer += _plain_html(str(part["html"])) + "\n"
        if not asked.strip() or asked == title and not answer:
            continue
        when = _parse_time(item.get("time"))
        day = time.strftime("%Y-%m-%d", time.localtime(when)) \
            if when else "undated"
        days.setdefault(day, []).append(_message("user", asked, when))
        if answer.strip():
            days[day].append(_message("assistant", answer, when))
    for day, messages in days.items():
        _add_chat(found, "", messages,
                  f"activity:{day}:{_key(messages[0]['text'])}",
                  messages[0]["at"], messages[-1]["at"])
    if days:
        found.source("account activity")


def _plain_html(text: str) -> str:
    text = re.sub(r"(?i)<br\s*/?>|</p>|</li>|</h\d>", "\n", text)
    text = re.sub(r"(?i)<li[^>]*>", "- ", text)
    return re.sub(r"\n{3,}", "\n\n", html.unescape(_TAG.sub("", text))).strip()


def _plain_chat(item: dict, found: Found) -> None:
    """A chat in the shape most tools write: {"title", "messages":
    [{"role", "content"}]}, maybe inside "chat"."""

    inner = item.get("chat") if isinstance(item.get("chat"), dict) else item
    listed = inner.get("messages")
    if not isinstance(listed, list):
        return
    messages = []
    for msg in listed:
        if not isinstance(msg, dict):
            continue
        role = _role(msg.get("role") or msg.get("sender") or msg.get("from"))
        text = _blocks_text(msg.get("content", msg.get("text", "")))
        if role and text.strip():
            messages.append(_message(role, text, msg.get("timestamp")
                                     or msg.get("created_at")
                                     or msg.get("at")))
    title = item.get("title") or inner.get("title") or item.get("name")
    _add_chat(found, title, messages,
              "plain:" + str(item.get("id") or _key(
                  title, messages[0]["text"] if messages else "")),
              item.get("created_at") or item.get("created")
              or item.get("timestamp"),
              item.get("updated_at") or item.get("updated"),
              project=str(item.get("project") or ""))


def _bundle(data: dict, found: Found) -> None:
    """Flash's open bundle: whatever another program gathered, in the
    shape docs/GUIDE.md gives."""

    found.source("an import bundle")
    for fact in data.get("memories") or []:
        fact = " ".join(str(fact).split())[:500]
        if fact and fact.lower() not in {f.lower() for f in found.memories}:
            found.memories.append(fact)
    given = data.get("instructions")
    for text in [given] if isinstance(given, str) else given or []:
        if isinstance(text, str) and text.strip():
            _instructions(text, "the bundle", found)
    for chat in _dicts(data.get("chats")):
        messages = [
            _message(_role(m.get("role")), _blocks_text(
                m.get("text", m.get("content", ""))), m.get("at"))
            for m in _dicts(chat.get("messages"))
        ]
        messages = [m for m in messages if m["role"] and m["text"]]
        _add_chat(found, chat.get("title"), messages,
                  "bundle:" + str(chat.get("id") or _key(
                      chat.get("title"),
                      messages[0]["text"] if messages else "")),
                  chat.get("created"), chat.get("updated"),
                  project=("bundle:" + str(chat["project"])
                           if chat.get("project") else ""))
    for project in _dicts(data.get("projects")):
        name = " ".join(str(project.get("name") or "").split())
        if not name:
            continue
        found.projects.append({
            "key": "bundle:" + str(project.get("id") or name),
            "name": name,
            "instructions": str(project.get("instructions") or ""),
            "about": "",
            "memory": [str(m) for m in project.get("memory") or []
                       if str(m).strip()],
            "files": [f for f in _dicts(project.get("files"))
                      if f.get("name") and ("text" in f or "data" in f)],
        })
    for skill in _dicts(data.get("skills")):
        content = str(skill.get("content") or skill.get("body") or "")
        if skill.get("name") and content.strip():
            found.skills.append({
                "name": str(skill["name"]),
                "description": str(skill.get("description") or ""),
                "content": content, "kind": "skill",
                "files": [f for f in _dicts(skill.get("files"))
                          if f.get("name") and "text" in f],
            })
    for task in _dicts(data.get("tasks")):
        if task.get("prompt") and task.get("schedule"):
            found.tasks.append({
                "name": str(task.get("name") or ""),
                "prompt": str(task["prompt"]),
                "schedule": str(task["schedule"]),
            })
    servers = data.get("connectors")
    if isinstance(servers, dict):
        for key, spec in (_mcp_servers({"mcpServers": servers.get(
                "mcpServers", servers)})).items():
            found.connectors.setdefault(key, spec)
    for rule in _dicts(data.get("rules")):
        if rule.get("kind") in ("command", "files") and rule.get(
                "verdict") in ("allow", "ask", "never") and rule.get("match"):
            entry = {"kind": rule["kind"], "match": str(rule["match"]),
                     "verdict": rule["verdict"]}
            if entry not in found.rules:
                found.rules.append(entry)


# --- An agent's folder -------------------------------------------------------


def _read_jsonl(path: Path, found: Found) -> None:
    """A saved session, one JSON object a line: the messages in it, in
    whichever of the usual places a line keeps one."""

    messages: list[dict] = []
    title, cwd, first = "", "", ""
    with open(path, encoding="utf-8", errors="replace") as lines:
        for line in lines:
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if not isinstance(entry, dict):
                continue
            first = first or line[:4000]
            if entry.get("type") == "summary" and entry.get("summary"):
                title = title or str(entry["summary"])
            if entry.get("isMeta") or entry.get("isSidechain"):
                continue
            payload = entry.get("payload") if isinstance(
                entry.get("payload"), dict) else {}
            cwd = cwd or str(entry.get("cwd") or payload.get("cwd") or "")
            msg = None
            if isinstance(entry.get("message"), dict) and "role" in entry[
                    "message"]:
                msg = entry["message"]
            elif payload.get("type") == "message":
                msg = payload
            elif "role" in entry and "content" in entry:
                msg = entry
            if msg is None:
                continue
            role = _role(msg.get("role"))
            text = _blocks_text(msg.get("content"))
            if not role or not text.strip() or _WRAPPED.match(text):
                continue
            at = entry.get("timestamp") or payload.get("timestamp")
            if messages and messages[-1]["role"] == role:
                # One answer written in several lines.
                messages[-1]["text"] = (messages[-1]["text"] + "\n\n" + text
                                        ).strip()[:MAX_MESSAGE_CHARS]
                continue
            messages.append(_message(role, text, at))
    if not messages:
        return
    before = len(found.chats)
    _add_chat(found, title, messages, "session:" + _key(first),
              messages[0]["at"], messages[-1]["at"], cwd=cwd)
    if len(found.chats) > before:
        found.source("saved sessions")


def _parse_head(text: str) -> tuple[dict[str, str], str]:
    from . import outside  # deferred: it reads the home folder lazily

    return outside._parse(text)  # pylint: disable=protected-access


def _strip_head(text: str) -> str:
    return _parse_head(text)[1] if text.startswith("---") else text.strip()


def _skill_folder(folder: Path, text: str, found: Found) -> None:
    fields, body = _parse_head(text)
    if not body:
        return
    files = []
    try:
        extra = sorted(p for p in folder.rglob("*") if p.is_file()
                       and p.name != "SKILL.md")
    except OSError:
        extra = []
    for path in extra[:MAX_SKILL_FILES]:
        if _size(path) > 200_000:
            continue
        try:
            files.append({"name": str(path.relative_to(folder)),
                          "text": path.read_text(encoding="utf-8")})
        except (OSError, UnicodeDecodeError):
            continue
    found.skills.append({
        "name": fields.get("name") or folder.name,
        "description": fields.get("description") or "",
        "content": body, "kind": "skill", "files": files,
    })
    found.source("skills")


def _character(path: Path, text: str, found: Found) -> None:
    """An agent of the other agent's own: a name, when to use it, and
    who to be. Kept as a skill that says to take that part on."""

    fields, body = _parse_head(text)
    if not body:
        return
    name = fields.get("name") or path.stem
    about = fields.get("description") or f"Take on the {name} role"
    found.skills.append({
        "name": name,
        "description": f"Act as {name}: {about}",
        "content": f"When this fits, take on this role and follow it:\n\n"
                   f"{body}",
        "kind": "character",
    })
    found.source("characters")


def _saved_prompt(path: Path, parts: list[str], text: str,
                  found: Found) -> None:
    fields, body = _parse_head(text)
    _prompt_skill(path, parts, fields.get("description", ""), body, found)


def _prompt_skill(path: Path, parts: list[str], description: str,
                  body: str, found: Found) -> None:
    if not body.strip():
        return
    base = max((i for i, p in enumerate(parts)
                if p in ("commands", "prompts")), default=-1)
    named = "-".join([*parts[base + 1:], path.stem])
    summary = description or " ".join(body.split())[:90]
    content = body
    if "$ARGUMENTS" in body or "{{args}}" in body:
        content = ("A saved prompt. Where it says $ARGUMENTS or {{args}}, "
                   "put what the user asked for with it.\n\n" + body)
    found.skills.append({"name": named, "description": f"Saved prompt "
                         f"/{named}: {summary}", "content": content,
                         "kind": "prompt"})
    found.source("saved prompts")


def _read_toml(path: Path, parts: list[str], found: Found) -> None:
    data = _toml(path.read_text(encoding="utf-8"))
    if not data:
        return
    servers = data.get("mcp_servers")
    if isinstance(servers, dict):
        for key, spec in servers.items():
            if isinstance(spec, dict) and (spec.get("command")
                                           or spec.get("url")):
                kept = {k: v for k, v in spec.items()
                        if k in ("command", "args", "env", "url", "headers",
                                 "cwd")}
                found.connectors.setdefault(str(key), kept)
        if servers:
            found.source("tool servers")
    if ("commands" in parts or "prompts" in parts) and isinstance(
            data.get("prompt"), str):
        _prompt_skill(path, parts, str(data.get("description") or ""),
                      data["prompt"], found)


def _toml(text: str) -> dict:
    try:
        import tomllib  # pylint: disable=import-outside-toplevel
    except ImportError:  # Python 3.10
        return _small_toml(text)
    try:
        return tomllib.loads(text)
    except (ValueError, TypeError):
        return {}


def _small_toml(text: str) -> dict:
    """The TOML this reads, without tomllib: [a.b] tables and keys set
    to strings, numbers, true or false, and lists of strings."""

    out: dict = {}
    here = out
    lines = iter(text.splitlines())
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        table = re.match(r"^\[([^\[\]]+)\]$", line)
        if table:
            here = out
            for part in table.group(1).split("."):
                here = here.setdefault(part.strip().strip('"'), {})
            continue
        key, sep, value = line.partition("=")
        if not sep:
            continue
        value = value.strip()
        if value.startswith('"""'):
            rest = value[3:]
            while '"""' not in rest:
                try:
                    rest += "\n" + next(lines)
                except StopIteration:
                    break
            here[key.strip()] = rest.split('"""', 1)[0].strip("\n")
            continue
        try:
            here[key.strip().strip('"')] = json.loads(
                value.replace("'", '"') if value[:1] in "['" else value)
        except ValueError:
            here[key.strip().strip('"')] = value.strip('"')
    return out


# --- Extensions' importers ---------------------------------------------------


def _extension_importers(path: Path, found: Found) -> None:
    """Every installed extension's importer, asked whether PATH is one
    of its sources: one that is answers with a bundle."""

    try:
        from . import extensions  # deferred: extensions imports a lot

        listed = extensions.importers()
    except Exception:  # noqa: BLE001  # pylint: disable=broad-except
        return
    for extension, importer in listed:
        answer = extensions.call_importer(extension, importer,
                                          {"path": str(path.resolve())})
        if not answer.get("ok"):
            if answer.get("error"):
                found.note(f"{importer.label}: {answer['error']}")
            continue
        bundle = answer.get("bundle")
        if isinstance(bundle, dict) and bundle:
            _bundle({**bundle, BUNDLE_KEY: BUNDLE_VERSION}, found)
            found.source(f"{importer.label}")


def _finish(found: Found) -> None:
    """What only the whole source says: the newest custom instructions,
    and each project's memory put with its project."""

    if found.context is not None:
        _, about, how = found.context
        for line in about.splitlines():
            if _PREAMBLE.match(line.strip()):
                continue
            fact = " ".join(line.split()).lstrip("-* ").strip()
            if fact and not (fact.endswith(":") and len(fact) < 60) and \
                    fact.lower() not in {f.lower() for f in found.memories}:
                found.memories.append(fact[:500])
        kept = "\n".join(line for line in how.splitlines()
                         if not _PREAMBLE.match(line.strip())).strip()
        if kept:
            _instructions(kept, "custom instructions", found)
    by_key = {p["key"]: p for p in found.projects}
    for key, facts in found.project_memory.items():
        if key in by_key:
            by_key[key]["memory"] += [f for f in facts
                                      if f not in by_key[key]["memory"]]
        else:
            for fact in facts:
                if fact.lower() not in {f.lower() for f in found.memories}:
                    found.memories.append(fact)


# --- Looking for agents on this computer -------------------------------------


def _looks_like_agent(folder: Path) -> bool:
    try:
        names = {p.name for p in folder.iterdir()}
    except OSError:
        return False
    if names & {"skills", "agents", "commands", "prompts"}:
        return True
    if any(_CAPITAL_MD.match(n) and n[:-3] not in NOT_INSTRUCTIONS
           for n in names):
        return True
    for name in ("settings.json", "mcp.json", "config.toml"):
        if name in names and _size(folder / name) < 1_000_000:
            text = (folder / name).read_text(encoding="utf-8",
                                             errors="replace")
            if "mcpServers" in text or "mcp_servers" in text:
                return True
    return False


def agents_here(home: Optional[Path] = None) -> list[dict]:
    """Folders on this computer that look like another agent's: a dot
    folder in the home folder or in ~/.config holding skills, agents,
    commands, an instructions file or tool servers. Each as {"path",
    "name", "counts"}, Flash's own left out."""

    home = home or Path.home()
    flash = _flash_home().resolve()
    places = []
    for base in (home, home / ".config"):
        try:
            entries = sorted(base.iterdir())
        except OSError:
            continue
        for entry in entries:
            if base == home and not entry.name.startswith("."):
                continue
            if entry.name in (".config", ".flash", ".cache", ".local",
                              ".npm", ".git", ".Trash", ".ssh", ".gnupg"):
                continue
            try:
                if not entry.is_dir() or entry.resolve() == flash:
                    continue
            except OSError:
                continue
            if _looks_like_agent(entry):
                places.append(entry)
    out = []
    for place in places:
        try:
            found = read(str(place), quick=True)
        except (OSError, ValueError, TypeError, AttributeError,
                KeyError, RecursionError):
            continue
        if found.empty():
            continue
        out.append({"path": str(place), "name": place.name.lstrip("."),
                    "counts": found.counts_all()})
    return out


# --- Keeping ----------------------------------------------------------------

BROUGHT = "brought-over.json"


def _ledger() -> dict:
    try:
        data = json.loads((_flash_home() / BROUGHT).read_text(
            encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    for kind in ("chats", "projects", "tasks"):
        if not isinstance(data.get(kind), dict):
            data[kind] = {}
    return data


def _keep_ledger(data: dict) -> None:
    path = _flash_home() / BROUGHT
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".partial")
    temp.write_text(json.dumps(data, indent=1), encoding="utf-8")
    os.replace(temp, path)


def move_project(source: str, target: str) -> None:
    """What was brought over as project SOURCE now lives in TARGET, as
    when SOURCE is merged into TARGET: bringing the same export over
    again adds it there, not as SOURCE made anew."""

    if not source or not target or source == target:
        return
    ledger = _ledger()
    if source not in ledger["projects"].values():
        return
    ledger["projects"] = {key: target if made == source else made
                          for key, made in ledger["projects"].items()}
    _keep_ledger(ledger)


_UNSAFE = re.compile(r"[^\w .,()+-]+")


def _safe_name(name: str, fallback: str = "file") -> str:
    clean = _UNSAFE.sub("_", Path(str(name or "")).name).strip(" ._")[:100]
    return clean or fallback


def _skill_name(name: str) -> str:
    clean = re.sub(r"[^a-z0-9-]+", "-", str(name or "").lower()).strip("-")
    clean = re.sub(r"-{2,}", "-", clean)[:48].strip("-")
    return clean or "brought-over"


def summary(found: Found) -> dict:
    """What FOUND holds, for a page to show before anything is kept:
    counts by kind, a few names of each, and the notes."""

    def names(items: list, key: str, most: int = 6) -> list[str]:
        return [str(i.get(key) or "")[:80] for i in items[:most]]

    return {
        "counts": found.counts(),
        "labels": LABELS,
        "kinds": list(KINDS),
        "default": list(DEFAULT_KINDS),
        "sources": found.sources,
        "notes": found.notes,
        "examples": {
            "memories": [m[:80] for m in found.memories[:6]],
            "instructions": [" ".join(t.split())[:80]
                             for t in found.instructions[:3]],
            "chats": names(sorted(found.chats, key=lambda c: -c["updated"]),
                           "title"),
            "projects": names(found.projects, "name"),
            "skills": names(found.skills, "name"),
            "tasks": names(found.tasks, "name"),
            "connectors": list(found.connectors)[:6],
            "rules": [f"{r['verdict']}: {r['match']}"[:80]
                      for r in found.rules[:6]],
        },
    }


def keep(found: Found, kinds: Optional[list] = None,
         owner: str = "") -> dict:
    """Keep what FOUND holds of KINDS (DEFAULT_KINDS when None), as
    OWNER's on a Flash shared by a team ("" for Flash's owner). Returns
    {"added": {kind: n}, "known": {kind: n}, "notes", "chats": [the
    chats' saved records]}."""

    wanted = [k for k in (DEFAULT_KINDS if kinds is None else kinds)
              if k in KINDS]
    added = dict.fromkeys(KINDS, 0)
    known = dict.fromkeys(KINDS, 0)
    notes = list(found.notes)
    made_chats: list[dict] = []
    ledger = _ledger()

    if "memories" in wanted and found.memories:
        _keep_memories(found.memories, None, added, known)
    if "instructions" in wanted and found.instructions:
        _keep_instructions(found.instructions, added, known, notes)
    projects: dict[str, str] = dict(ledger["projects"])
    if "projects" in wanted:
        for project in found.projects:
            _keep_project(project, owner, ledger, projects, added, known,
                          notes)
    if "chats" in wanted:
        for chat in found.chats:
            made = _keep_chat(chat, owner, ledger, projects, added, known,
                              notes)
            if made:
                made_chats.append(made)
    if "skills" in wanted:
        for skill in found.skills:
            _keep_skill(skill, added, known, notes)
    if "tasks" in wanted:
        for task in found.tasks:
            _keep_task(task, ledger, projects, added, known, notes)
    if "connectors" in wanted and found.connectors:
        _keep_connectors(found.connectors, added, known, notes)
    if "rules" in wanted:
        from . import rules

        listed = {(r["kind"], r["match"], r["verdict"]) for r in rules.load()}
        for rule in found.rules:
            if (rule["kind"], rule["match"], rule["verdict"]) in listed:
                known["rules"] += 1
                continue
            try:
                rules.add(rule["kind"], rule["match"], rule["verdict"])
                added["rules"] += 1
            except ValueError as exc:
                notes.append(f"Rule {rule['match']}: {exc}")
    _keep_ledger(ledger)
    if added["memories"] or added["instructions"] or added["skills"]:
        with contextlib.suppress(Exception):
            from . import learning

            learning.refresh()
    return {"added": added, "known": known, "notes": notes,
            "chats": made_chats}


def _keep_memories(facts: list[str], path: Optional[Path], added: dict,
                   known: dict) -> None:
    from . import memory

    # memory.import_memory takes up to MAX_IMPORTED at a time.
    step = memory.MAX_IMPORTED
    for start in range(0, len(facts), step):
        new, had = memory.import_memory(json.dumps(facts[start:start + step]),
                                        path)
        added["memories"] += len(new)
        known["memories"] += had


def _keep_instructions(blocks: list[str], added: dict, known: dict,
                       notes: list[str]) -> None:
    from . import instructions

    kept = instructions.read()
    for block in blocks:
        if block in kept:
            known["instructions"] += 1
            continue
        joined = f"{kept}\n\n{block}".strip()
        if len(joined) <= instructions.MAX_CHARS:
            kept = joined
            added["instructions"] += 1
            continue
        # Too long to go with every message: a skill, read when it fits.
        skill = {"name": "brought-over-instructions",
                 "description": "Standing instructions brought over from "
                 "another agent: read and follow them for every task",
                 "content": block, "kind": "skill"}
        before = added["skills"]
        _keep_skill(skill, added, known, notes)
        if added["skills"] > before:
            notes.append("Some instructions were too long to go with "
                         "every message, so they became a skill.")
    instructions.save(kept)


def _keep_project(project: dict, owner: str, ledger: dict,
                  projects: dict, added: dict, known: dict,
                  notes: list[str]) -> None:
    from . import memory, workspace

    key = project["key"]
    if key in ledger["projects"] and workspace.project(
            ledger["projects"][key]) is not None:
        known["projects"] += 1
        return
    base = _flash_home() / "brought-over"
    folder = base / _safe_name(project["name"], "project")
    number = 2
    while folder.exists():
        folder = base / f"{_safe_name(project['name'], 'project')}-{number}"
        number += 1
    folder.mkdir(parents=True)
    import base64

    for given in project.get("files", [])[:MAX_PROJECT_FILES]:
        target = folder / _safe_name(given.get("name"), "document.md")
        if target.exists():
            target = target.with_name(f"{target.stem}-{uuid.uuid4().hex[:4]}"
                                      f"{target.suffix}")
        try:
            if "data" in given:
                target.write_bytes(base64.b64decode(str(given["data"])))
            else:
                target.write_text(str(given.get("text") or ""),
                                  encoding="utf-8")
        except (ValueError, OSError) as exc:
            notes.append(f"{project['name']}: could not keep "
                         f"{given.get('name')}: {exc}")
    how = "\n\n".join(t for t in (project.get("instructions", ""),
                                  project.get("about", "")) if t.strip())
    if len(how) > workspace.MAX_INSTRUCTIONS:
        (folder / "INSTRUCTIONS.md").write_text(how, encoding="utf-8")
        how = ("This project's instructions are in INSTRUCTIONS.md in its "
               "folder. Read them before working on it.")
    made = workspace.create_project(project["name"], str(folder), how,
                                    owner=owner)
    projects[key] = made.id
    ledger["projects"][key] = made.id
    added["projects"] += 1
    if project.get("memory"):
        _keep_memories(project["memory"], memory.project_path(made.id),
                       {"memories": 0}, {"memories": 0})


def _keep_chat(chat: dict, owner: str, ledger: dict, projects: dict,
               added: dict, known: dict, notes: list[str]) -> Optional[dict]:
    from . import sessions, workspace

    key = chat["key"]
    if key in ledger["chats"]:
        known["chats"] += 1
        return None
    project = projects.get(chat.get("project") or "", "")
    if not project and chat.get("cwd"):
        try:
            where = str(Path(chat["cwd"]).resolve())
        except OSError:
            where = ""
        project = next((p.id for p in workspace.projects()
                        if where and p.path == where), "")
    log: list[dict] = []
    messages: list[dict] = []
    for msg in chat["messages"]:
        text = msg["text"]
        event: dict = {"type": msg["role"], "text": text}
        files = []
        for path in msg.get("files") or []:
            try:
                files.append(workspace.keep_upload(path.name,
                                                   path.read_bytes()))
            except (OSError, ValueError) as exc:
                notes.append(f"{chat['title']}: left out {path.name}: {exc}")
        content = text
        for attached in msg.get("attached") or []:
            if attached.get("text"):
                content += (f"\n\n--- {attached['name']} ---\n"
                            f"{attached['text']}")
            else:
                content += f"\n\n[{attached['name']} was attached]"
        if msg["role"] == "user":
            event["turn"] = uuid.uuid4().hex[:8]
            if files:
                event["files"] = files
            named = [a["name"] for a in msg.get("attached") or []]
            if named and not files:
                event["text"] = (text + "\n\n" + "\n".join(
                    f"(attached: {n})" for n in named)).strip()
        if files and not content.strip():
            content = sessions.IMAGE_NOTE
        log.append(event)
        messages.append({"role": msg["role"], "content": content.strip()
                         or sessions.IMAGE_NOTE})
    chat_id = uuid.uuid4().hex[:8]
    while workspace.chat_saved(chat_id):
        chat_id = uuid.uuid4().hex[:8]
    saved = {
        "id": chat_id, "title": chat["title"], "messages": messages,
        "log": log, "created": chat["created"], "updated": chat["updated"],
        "project": project, "also": [], "spark": "", "branches": {},
        "named": True, "pinned": False, "archived": False, "forks": {},
        "fork": "", "seen": len(log), "model": "", "mode": "",
        "worktree": "",
        **({"owner": owner} if owner else {}),
    }
    workspace.save_chat(saved)
    ledger["chats"][key] = chat_id
    added["chats"] += 1
    return saved


def _keep_skill(skill: dict, added: dict, known: dict,
                notes: list[str]) -> None:
    from . import skills

    name = _skill_name(skill["name"])
    content = str(skill.get("content") or "").strip()
    description = " ".join(str(skill.get("description") or "").split()) \
        or " ".join(content.split())[:90]
    existing = skills.find(name)
    if existing is not None and existing.body.strip() == content:
        known["skills"] += 1
        return
    try:
        if skills.find(name, guides=False) is not None:
            name = skills.free_name(name)
        skills.manage("create", name, description=description[:300],
                      content=content)
    except skills.SkillError as exc:
        notes.append(f"Skill {skill['name']}: {exc}")
        return
    folder = skills.skills_dir() / name
    for given in skill.get("files") or []:
        relative = Path(str(given["name"]))
        if relative.is_absolute() or ".." in relative.parts:
            continue
        target = folder / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(str(given.get("text") or ""), encoding="utf-8")
    added["skills"] += 1


def _keep_task(task: dict, ledger: dict, projects: dict, added: dict,
               known: dict, notes: list[str]) -> None:
    from . import workbench

    key = _key(task["name"], task["prompt"], task["schedule"])
    if key in ledger["tasks"]:
        known["tasks"] += 1
        return
    try:
        made = workbench.task_save({
            "name": task["name"], "prompt": task["prompt"],
            "schedule": task["schedule"],
            "project": projects.get(str(task.get("project") or ""), ""),
        })
    except workbench.WorkbenchError as exc:
        notes.append(f"Task {task['name'] or task['prompt'][:40]}: {exc}")
        return
    ledger["tasks"][key] = made["task"]["id"]
    added["tasks"] += 1


def _keep_connectors(servers: dict, added: dict, known: dict,
                     notes: list[str]) -> None:
    from . import connectors

    whole = connectors.read_config()
    changed = False
    for name, spec in servers.items():
        clean = {k: v for k, v in spec.items() if k in connectors.KEPT_KEYS}
        try:
            name = connectors.check_name(re.sub(r"[^A-Za-z0-9_-]+", "-",
                                                name).strip("-")[:32])
        except connectors.ConnectorError as exc:
            notes.append(f"Tool server {name}: {exc}")
            continue
        if name in whole:
            if whole[name] == clean:
                known["connectors"] += 1
            else:
                known["connectors"] += 1
                notes.append(f"Kept your own tool server {name}; the other "
                             "agent's of that name was left out.")
            continue
        whole[name] = clean
        added["connectors"] += 1
        changed = True
    if changed:
        connectors.write_config(whole)
        with contextlib.suppress(Exception):
            connectors.start()


def said(result: dict) -> str:
    """What keep() did, in a sentence or two."""

    added, known = result["added"], result["known"]
    words = {
        "memories": ("memory", "memories"),
        "instructions": ("set of instructions", "sets of instructions"),
        "chats": ("chat", "chats"), "projects": ("project", "projects"),
        "skills": ("skill", "skills"), "tasks": ("task", "tasks"),
        "connectors": ("tool server", "tool servers"),
        "rules": ("rule", "rules"),
    }
    parts = [f"{n} {words[k][n != 1]}" for k, n in added.items() if n]
    had = sum(known.values())
    if not parts:
        return ("All of it was here already." if had
                else "Nothing in it to bring over.")
    line = "Brought over " + _join(parts) + "."
    if had:
        line += f" {had} already here."
    return line


def _join(parts: list[str]) -> str:
    return parts[0] if len(parts) == 1 else \
        ", ".join(parts[:-1]) + " and " + parts[-1]
