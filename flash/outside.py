"""Skills and slash commands that other tools put on this computer.

The shared skills installer (`npx skills add owner/repo`) and tools
that write slash commands drop plain files into a few well-known
folders, in the work folder and in the home folder, that many coding
agents read. Flash reads them too:

    .agents/skills/<name>/SKILL.md   ~/.agents/skills, ~/.config/agents/skills
    .agents/commands/<name>.md       ~/.agents/commands,
                                     ~/.config/agents/commands

and the same two kinds in the folders of one other widely used agent,
which many of these tools write to first (SKILL_PLACES, COMMAND_PLACES).

A skill there is the same SKILL.md Flash writes for its own: a name and
a description between --- lines, then the steps. It joins the knowledge
base, read with skill_view like any guide. A command file is a prompt:
`/name more words` sends its text with $ARGUMENTS replaced by the more
words, as an extension's prompt command does. One in a subfolder is
named for both, `git/commit.md` as /git-commit.

The skills installer asks which agents to install for, which a command
Flash runs cannot answer. So Flash adds `--agent universal --yes` to
one that names no agent: that puts the skills in .agents/skills, where
Flash reads them.

Nothing here is installed by Flash or removed with its extensions: the
Extensions panel lists them, where they came from, and removing one
there deletes its file or folder.
"""

import os
import re
import shlex
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

SKILL_FILE = "SKILL.md"
# Off in tests, so a clone's own folders stay out of them.
LOOK_IN_PROJECT = True
MOST_EACH = 200
MOST_PROMPT_CHARS = 20000
COMMAND_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
SKILL_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,47}$")

# (folder, in the work folder rather than home)
SKILL_PLACES = (
    (".agents/skills", True), (".claude/skills", True),
    (".agents/skills", False), (".config/agents/skills", False),
    (".claude/skills", False),
)
COMMAND_PLACES = (
    (".agents/commands", True), (".claude/commands", True),
    (".agents/commands", False), (".config/agents/commands", False),
    (".claude/commands", False),
)


@dataclass
class Found:
    """A skill or a command another tool put here."""

    kind: str          # "skill" or "command"
    name: str
    description: str
    path: Path         # the skill's folder, or the command's file
    where: str         # its folder, as the user would write it
    project: bool      # in the work folder rather than home
    body: str = ""


def _home() -> Path:
    return Path(os.path.expanduser("~"))


def _roots(places, folder: Optional[str]) -> list[tuple[Path, str, bool]]:
    """Each place that exists, as (path, shown, project), the work
    folder's first; one reached twice (a link) only once."""

    work = Path(folder or os.getcwd())
    home = _home()
    out, seen = [], set()
    for relative, project in places:
        if project and (work == home or not LOOK_IN_PROJECT):
            continue
        base = work if project else home
        path = base / relative
        try:
            if not path.is_dir():
                continue
            real = path.resolve()
        except OSError:
            continue
        if real in seen:
            continue
        seen.add(real)
        shown = relative if project else f"~/{relative}"
        out.append((path, shown, project))
    return out


def _parse(text: str) -> tuple[dict[str, str], str]:
    """The --- fields at the top, and the rest."""

    fields: dict[str, str] = {}
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end != -1:
            for line in text[3:end].splitlines():
                key, sep, value = line.partition(":")
                if sep and key.strip() and not line.startswith((" ", "\t")):
                    fields[key.strip().lower()] = \
                        value.strip().strip("\"'")
            text = text[end + 4:]
            text = text[text.find("\n") + 1:] if "\n" in text else ""
    return fields, text.strip()


def _read(path: Path) -> Optional[str]:
    try:
        return path.read_text(encoding="utf-8")[:MOST_PROMPT_CHARS]
    except (OSError, UnicodeDecodeError):
        return None


def skills(folder: Optional[str] = None) -> list[Found]:
    """Every skill in the shared folders, the first to take a name
    keeping it."""

    found: list[Found] = []
    taken: set[str] = set()
    for root, shown, project in _roots(SKILL_PLACES, folder):
        try:
            entries = sorted(root.iterdir())[:MOST_EACH]
        except OSError:
            continue
        for entry in entries:
            text = _read(entry / SKILL_FILE)
            if text is None:
                continue
            fields, body = _parse(text)
            name = (fields.get("name") or entry.name).strip().lower()
            if not SKILL_RE.match(name) or not body or name in taken:
                continue
            taken.add(name)
            found.append(Found("skill", name, fields.get("description", ""),
                               entry, shown, project, body))
    return found


def _reserved() -> frozenset:
    try:
        from .repl_input import RESERVED_COMMANDS
    except Exception:  # noqa: BLE001  (no terminal parts here)
        return frozenset()
    return RESERVED_COMMANDS


def commands(folder: Optional[str] = None) -> list[Found]:
    """Every prompt command in the shared folders, the first to take a
    name keeping it; none that would hide one of Flash's own."""

    reserved = _reserved()
    found: list[Found] = []
    taken: set[str] = set()
    for root, shown, project in _roots(COMMAND_PLACES, folder):
        try:
            files = sorted(root.rglob("*.md"))[:MOST_EACH]
        except OSError:
            continue
        for file in files:
            parts = file.relative_to(root).with_suffix("").parts
            if len(parts) > 2 or any(p.startswith(".") for p in parts):
                continue
            name = "-".join(parts).lower()
            name = name.replace(" ", "-").replace(":", "-")
            if (not COMMAND_RE.match(name) or name in taken
                    or f"/{name}" in reserved):
                continue
            text = _read(file)
            if text is None:
                continue
            fields, body = _parse(text)
            if not body:
                continue
            taken.add(name)
            described = fields.get("description") or \
                body.splitlines()[0].lstrip("# ").strip()[:80]
            found.append(Found("command", name, described, file, shown,
                               project, body))
    return found


def listed(folder: Optional[str] = None) -> list[dict]:
    """Both, for the Extensions panel."""

    return [{"kind": f.kind, "name": f.name, "description": f.description,
             "where": f.where, "project": f.project}
            for f in skills(folder) + commands(folder)]


def remove(kind: str, name: str, folder: Optional[str] = None) -> bool:
    """Delete the skill's folder or the command's file. Whether there
    was one."""

    pool = skills(folder) if kind == "skill" else commands(folder) \
        if kind == "command" else []
    hit = next((f for f in pool if f.name == name), None)
    if hit is None:
        return False
    path = hit.path
    if path.is_symlink() or path.is_file():
        path.unlink()
    else:
        shutil.rmtree(path)
    return True


# The shared skills installer, run however: npx, pnpm dlx, bunx, yarn dlx.
_SKILLS_ADD = re.compile(
    r"(?:^|[;&|]\s*|\s)(?:npx|bunx|pnpx|pnpm\s+dlx|yarn\s+dlx)"
    r"(?:\s+(?:-y|--yes))?\s+skills(?:@\S+)?\s+(?:add|install|i)\b"
)


def fit_command(command: str) -> str:
    """COMMAND, with what the skills installer would stop to ask added:
    the agent to install for, and yes to its questions."""

    match = _SKILLS_ADD.search(command)
    if not match:
        return command
    # Only the one call: up to the next ; && || or |.
    start = match.end()
    end = len(command)
    for stop in re.finditer(r"\s*(?:;|&&|\|\||\|)", command[start:]):
        end = start + stop.start()
        break
    call = command[start:end]
    try:
        words = shlex.split(call)
    except ValueError:
        return command
    extra = []
    if not any(w in ("-a", "--agent", "--all") or w.startswith("--agent=")
               for w in words):
        extra += ["--agent", "universal"]
    if not any(w in ("-y", "--yes", "--all") for w in words):
        extra.append("--yes")
    if not extra:
        return command
    return command[:end] + " " + " ".join(extra) + command[end:]
