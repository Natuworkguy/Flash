"""Extensions: slash commands, tools, prompts, and scenes from outside.

An extension is a folder with a `flash-extension.json` at its root,
usually a GitHub repository, installed with

    flash install github@owner/repo

or `/extension install github@owner/repo` from inside a session. It is
copied into ~/.flash/extensions/<name>, and from then on every session
picks up whatever the manifest declares:

    {
      "name": "standup",
      "description": "Daily standup helpers",
      "version": "1.0.0",
      "prompt": "prompt.md",
      "commands": [
        {"name": "standup", "description": "draft today's standup",
         "prompt": "commands/standup.md"},
        {"name": "deploy", "description": "ship the current branch",
         "run": ["./scripts/deploy.sh"], "timeout": 300}
      ],
      "tools": [
        {"name": "jira_issue", "description": "Look up a Jira issue.",
         "parameters": {"type": "object",
                        "properties": {"key": {"type": "string"}},
                        "required": ["key"]},
         "run": ["python", "./tools/jira.py"]}
      ],
      "backgrounds": "scenes",
      "themes": "themes.json",
      "loaders": [
        {"name": "rocket", "label": "Rocket", "interval": 0.15,
         "frames": [">   ", " >  ", "  > ", "   >"]}
      ]
    }

"knowledge" is a folder of guides for Flash's knowledge base, each a
<name>.md with a description of when to read it:

    ---
    name: deploy
    description: Ship a branch to staging and production with Acme
    ---
    1. Run /deploy staging first ...

The model sees each guide's name and description on every turn, named
<extension>-<name> (here "standup-deploy"), and reads one in full when
a task matches it, as it does the user's own skills.

"settings" are choices the user makes for the extension, each a
switch, a line of text, a number or a pick from a list; the web UI
shows them in the extension's own settings panel, and /extension set
changes one in the terminal:

      "settings": [
        {"id": "banners", "label": "Banners", "type": "switch",
         "default": true, "help": "A banner when it finishes."},
        {"id": "color", "label": "Colour", "type": "text",
         "default": "d97757"},
        {"id": "every", "label": "Check every", "type": "number",
         "default": 5, "min": 1, "max": 60},
        {"id": "size", "label": "Size", "type": "select",
         "options": ["small", "large"], "default": "small"},
        {"id": "login", "label": "Sign in", "type": "button",
         "button": "Log in", "run": ["python3", "login.py"],
         "timeout": 600}
      ]

A button is no value but a program: pressing it in the panel, or
/extension press <name> <id> in the terminal, runs it (with the other
settings handed over as usual), and the panel shows what it prints as
it goes. It is for a step the user starts themselves, such as signing
in.

Every program the extension runs is handed them: all of them as JSON
in FLASH_SETTINGS, and each in FLASH_SETTING_<ID> ("1" or "0" for a
switch). They are kept outside the extension's folder, so an update
keeps them.

"themes" are colour themes for the web UI (see flash/themes.py) and
"loaders" are loading animations for both the terminal and the page
(see flash/loaders.py). Either can be the list itself or a JSON file
holding it.

Everything an extension runs is a program, not Python loaded into
Flash, so an extension can be written in anything, cannot take the
session down with it, and needs nothing installed into Flash's own
environment. A tool gets its arguments as JSON on stdin and answers
on stdout; a command gets whatever was typed after it as arguments.
"""

import atexit
import contextlib
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess  # nosec B404
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from .paths import FLASH_DIR


def _remove_tree(path) -> None:
    """A folder gone, whatever is in it: on Windows git keeps its objects
    read-only, which would otherwise stay behind."""

    def writable(func, target, _exc):
        with contextlib.suppress(OSError):
            os.chmod(target, stat.S_IWRITE)
            func(target)

    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=writable)
    else:
        shutil.rmtree(path, onerror=writable)


MANIFEST = "flash-extension.json"

# Where an installed extension remembers what it was installed from, so
# installing it again from the same place is how it is updated.
SOURCE_FILE = ".flash-source"

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
COMMAND_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")

# Ollama and the models behind it take tool names in this shape; a name
# outside it is refused by some backends and mangled by others.
TOOL_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]{0,63}$")

# GitHub's own rules: an owner is letters, digits and single hyphens, a
# repository may also use dots and underscores.
GITHUB_RE = re.compile(
    r"^(?P<owner>[A-Za-z0-9](?:[A-Za-z0-9-]{0,38}))/"
    r"(?P<repo>[A-Za-z0-9._-]{1,100})$"
)

DEFAULT_TIMEOUT = 30

SETTING_TYPES = ("switch", "text", "number", "select", "button")
# A button's program may take a while: a sign-in waits on the browser.
BUTTON_TIMEOUT = 600
BUTTON_OUTPUT = 20000
SETTING_ID_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
MAX_OPTIONS = 24
SETTING_CHARS = 500
# A text setting can ask for more room ("max" on a text setting: an
# extension's own records, such as a robot's NFC cards), up to this.
SETTING_CHARS_MOST = 20000
MAX_TIMEOUT = 600
# A provider answers a whole turn, which a big model can take minutes on.
DEFAULT_PROVIDER_TIMEOUT = 300

# Every extension's prompt rides along on every turn, and Flash runs
# on local models with windows measured in thousands of tokens. A
# prompt past this is a document, and belongs behind a tool instead.
MAX_PROMPT_CHARS = 8000

CLONE_TIMEOUT_SECONDS = 120

# Stands for whatever was typed after a prompt command's name.
ARGUMENTS = "$ARGUMENTS"

PYTHON_NAMES = ("python", "python3")


class ExtensionError(ValueError):
    """An extension that could not be fetched, read, or installed."""


@dataclass
class Command:
    """A slash command: a prompt for the model, or a program to run."""

    name: str
    description: str
    prompt: Optional[str] = None
    run: Optional[list[str]] = None
    timeout: int = DEFAULT_TIMEOUT


@dataclass
class Tool:
    """A tool the model can call, answered by a program."""

    name: str
    description: str
    parameters: dict
    run: list[str]
    timeout: int = DEFAULT_TIMEOUT
    confirm: bool = False
    # Whether it needs the user's permission, as its extension says: ""
    # not beyond confirm, "ask" before every call, autonomous mode or not
    # (UltraAuto aside), "always" even in UltraAuto. The user can change
    # it (tool_permission).
    permission: str = ""


@dataclass
class Events:
    """A program told of the turn's milestones (progress.py has them),
    one JSON event on stdin at a time."""

    run: list[str]
    on: tuple[str, ...]
    timeout: int = DEFAULT_TIMEOUT


@dataclass
class Voice:
    """A program in the middle of a voice conversation: told of each
    moment, and for some asked what to do (voicehooks.py has them), one
    JSON event on stdin at a time."""

    run: list[str]
    on: tuple[str, ...]
    timeout: int = 5
    # It only shows or notes the conversation, and changes none of it: it
    # is never waited for.
    follows: bool = False


@dataclass
class Speaker:
    """A device voice mode can speak through instead of this computer (a
    desk robot), while the extension's switch SETTING is on. Voice mode
    hands it each line as an "extension-signal" ("say", {text, id}) and
    waits for "said" ({id}) back; "hush" stops it.

    While its switch MICROPHONE is on, voice mode listens through the
    device too: the page sends it "listen" ({chat}) and the device hears,
    sends what it heard to that chat, and says the replies itself."""

    setting: str
    label: str
    microphone: str = ""


@dataclass
class Setting:
    """One choice in an extension's settings panel."""

    id: str
    label: str
    type: str
    default: Any
    help: str = ""
    options: list[str] = field(default_factory=list)
    minimum: Optional[float] = None
    maximum: Optional[float] = None
    # A text setting that is a secret, such as an API key: shown as
    # bullets, and its value never sent to a page or printed.
    secret: bool = False
    # Kept by the extension's own page (records it manages there), so
    # left out of Flash's settings panel; and for a text setting, how
    # long it may be.
    hidden: bool = False
    chars: int = SETTING_CHARS
    # A button: what it says, the program it runs and for how long.
    button: str = ""
    run: Optional[list[str]] = None
    timeout: int = BUTTON_TIMEOUT
    # A text setting may discover the saved account names at panel-open time.
    # Keeping it a text setting also lets older Flash versions use it.
    choices_run: Optional[list[str]] = None
    choices_custom: bool = False
    advanced: bool = False

    def check(self, value: Any) -> Any:
        """VALUE as this setting keeps it, or ExtensionError."""

        if self.type == "switch":
            if isinstance(value, str) and value.lower() in (
                "1", "on", "yes", "true", "0", "off", "no", "false",
            ):
                return value.lower() in ("1", "on", "yes", "true")
            if not isinstance(value, bool):
                raise ExtensionError(f"{self.label} is on or off")
            return value
        if self.type == "number":
            try:
                number = float(value)
            except (TypeError, ValueError):
                raise ExtensionError(f"{self.label} is a number") from None
            if number != number or number in (float("inf"), float("-inf")):
                raise ExtensionError(f"{self.label} is a number")
            if self.minimum is not None and number < self.minimum:
                raise ExtensionError(
                    f"{self.label} is at least {_plain(self.minimum)}")
            if self.maximum is not None and number > self.maximum:
                raise ExtensionError(
                    f"{self.label} is at most {_plain(self.maximum)}")
            return int(number) if number.is_integer() else number
        text = " ".join(str(value if value is not None else "").split())
        if self.type == "select":
            if text not in self.options:
                raise ExtensionError(
                    f"{self.label} is one of: {', '.join(self.options)}")
            return text
        if self.chars != SETTING_CHARS and len(text) > self.chars:
            # Asked-for room is a record kept whole, never cut short.
            raise ExtensionError(
                f"{self.label} is at most {self.chars} characters")
        return text[:self.chars]

    def summary(self) -> dict:
        return {
            "id": self.id, "label": self.label, "type": self.type,
            "default": self.default, "help": self.help,
            "options": self.options, "min": self.minimum,
            "max": self.maximum, "secret": self.secret,
            "hidden": self.hidden,
            **({"advanced": True} if self.advanced else {}),
            **({"default": ""} if self.secret else {}),
            **({"button": self.button} if self.type == "button" else {}),
            **({"dynamic_choices": True, "choices_custom": self.choices_custom}
               if self.choices_run else {}),
        }


def _plain(number: float) -> str:
    return str(int(number)) if float(number).is_integer() else str(number)


@dataclass
class Provider:
    """Models from somewhere other than Ollama, answered by a program:
    asked for its models, and to chat, with JSON on stdin (providers.py
    has the protocol)."""

    name: str
    description: str
    run: list[str]
    timeout: int = DEFAULT_PROVIDER_TIMEOUT
    # Which account of a service its models are, when more than one
    # provider reaches the same service: {"group", "label", "detail"}.
    # Model pickers show them under one name with an account badge.
    account: Optional[dict] = None


@dataclass
class Speech:
    """A voice to speak with, or a model to listen with, run by a
    program. A voice is given {"text", "pace"} as JSON on stdin and
    writes the speech to stdout: a WAV file, or raw 16-bit mono audio at
    RATE. A listening model is given 16 kHz mono 16-bit audio on stdin
    and writes what was said."""

    name: str
    kind: str
    label: str
    run: list[str]
    rate: int = 22050
    timeout: int = DEFAULT_TIMEOUT


@dataclass
class SystemOne:
    """A System One model, answered by a program: given {"model",
    "state", "questions"} as JSON on stdin, it writes {"answers"}
    (systemone_api has the types, and checks them)."""

    name: str
    description: str
    run: list[str]
    timeout: int = DEFAULT_TIMEOUT


@dataclass
class TunnelService:
    """A tunnel service, started like the built-in ones: RUN, with
    {port} where the port goes, prints a public https address that
    ADDRESS matches, and maybe READY once it can be reached."""

    name: str
    title: str
    about: str
    run: list[str]
    address: str
    install: str = ""
    ready: str = ""


@dataclass
class Briefing:
    """A program that adds cards to the briefing: run when it is read,
    it writes a JSON list of {"title", "body"}, and maybe "id", "at" (a
    Unix time), "url" and "label"."""

    run: list[str]
    timeout: int = 10


@dataclass
class Inbox:
    """A program that puts items in the inbox: run when it is read, with
    {"event": "list"} on stdin, it writes a JSON list of {"title",
    "body"} and maybe "id", "url", "at", "ask", "detail", "colour",
    "label"; run again with {"event": "answer", "id", "yes", "why"}
    when the user answers one that asked."""

    run: list[str]
    timeout: int = 10


@dataclass
class MailProvider:
    """An email service Flash reads and sends through a program instead
    of IMAP and SMTP: one whose mail is end-to-end encrypted, say. Run
    once per thing Flash does, with {"action", "address", ...} as JSON
    on stdin, it writes one JSON answer (mail.py has the protocol).
    DOMAINS are the addresses it is for, and WEB the service's web inbox,
    to open a message that came with no link of its own."""

    name: str
    label: str
    domains: list[str]
    run: list[str]
    timeout: int = 120
    web: str = ""
    bcc: bool = False


@dataclass
class VideoCallEngine:
    """What places and holds video calls for Flash, which has no way of
    its own to: run once per step of a call, with {"action", ...} as
    JSON on stdin, it writes one JSON answer, {"ok": true, ...} or {"ok":
    false, "error"} (docs/EXTENSIONS.md, Video call engines, has the
    protocol)."""

    name: str
    label: str
    run: list[str]
    timeout: int = 60


@dataclass
class Importer:
    """What reads another agent's things for Flash to bring over: run
    with {"path"} as JSON on stdin (a file or folder the user picked),
    it writes one JSON line, {"ok": true, "bundle": {...}} in the shape
    bringover.py reads, an empty bundle for a source that is not its
    own, or {"ok": false, "error"}."""

    name: str
    label: str
    run: list[str]
    timeout: int = 60


@dataclass
class Jingle:
    """A sound an alarm or timer can play, chosen in Settings beside
    Flash's own: a .wav, .mp3, .m4a, .aiff or .caf file in the
    extension's folder, up to 4 MB."""

    name: str
    label: str
    file: Path


# The sounds a jingle can be, and how big. jingles.py keeps the same.
JINGLE_KINDS = (".wav", ".mp3", ".m4a", ".aiff", ".aif", ".caf")
JINGLE_MOST_BYTES = 4 * 1024 * 1024
MOST_JINGLES = 20


# What a video call engine is asked to do, and the statuses a call has.
VIDEO_CALL_ACTIONS = ("call", "say", "listen", "status", "hang_up")
VIDEO_CALL_STATUSES = ("ringing", "connected", "ended")


# A domain an email address can be at: labels of letters, digits and
# inner hyphens, with at least one dot.
MAIL_DOMAIN_RE = re.compile(
    r"^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+$"
)


@dataclass
class Device:
    """A device the extension brings (a watch, a robot, a TV): shown on
    Flash's Devices page with how to connect one, a pairing code of its
    own, and the ones paired."""

    label: str
    # Words in what its devices say they are ("GoogleTV"), to know ones
    # paired before each extension had its own code.
    matches: list[str] = field(default_factory=list)
    # How to connect a new one, a step a line.
    connect: list[str] = field(default_factory=list)
    # Where to get its app, if it has one.
    app: str = ""
    # A link its app opens to pair itself with one tap, with {address}
    # and {code} filled in ("myapp://pair?address={address}&code={code}"):
    # Flash makes a code and opens it on this computer.
    pair_link: str = ""
    icon: str = ""
    # What the model is told with each message said or typed on one of
    # its devices ("this TV is the one they are talking to...").
    prompt: str = ""
    # One plugged into this computer can be given the Wi-Fi and signed in
    # from the Devices page: the extension hears signal "usb-setup".
    usb_setup: bool = False
    # Its devices play music: Flash's own player can send songs to one
    # (docs/NOW_PLAYING.md, "A device that plays").
    plays_music: bool = False
    # What its paired ones are: "device" (a thing you hold or set down) or
    # "app" (software on a computer or phone), which the Devices page lists
    # apart, as apps.
    kind: str = "device"


MAX_DEVICE_STEPS = 8
# What a paired one can be: a device, or software that works with Flash.
DEVICE_KINDS = ("device", "app")
# An app's own link with the code in it: its own scheme, never one a
# browser or the system runs (http, file, javascript and the like).
_PAIR_LINK = re.compile(
    r"^(?!(?:https?|file|javascript|data|vbscript|about|ftp|smb|ms-[a-z-]*)"
    r":)[a-z][a-z0-9+.-]{1,30}://[^\s<>\"']*\{code\}[^\s<>\"']*$")
DEVICE_STEP_CHARS = 300
MAX_DEVICE_PROMPT_CHARS = 2000


def _device(entry: Any, name: str) -> Device:
    if not isinstance(entry, dict):
        raise ExtensionError('"device" has to be an object')
    label = _text(entry.get("label"), "device.label") or name
    matches = entry.get("matches") or []
    if isinstance(matches, str):
        matches = [matches]
    if not isinstance(matches, list) or not all(
        isinstance(m, str) and m.strip() for m in matches
    ):
        raise ExtensionError('"device": "matches" has to be a list of words')
    steps = entry.get("connect") or []
    if isinstance(steps, str):
        steps = [steps]
    if not isinstance(steps,
                      list) or not all(isinstance(t, str) for t in steps):
        raise ExtensionError('"device": "connect" has to be a list of steps')
    if len(steps) > MAX_DEVICE_STEPS:
        raise ExtensionError(f'"device": at most {MAX_DEVICE_STEPS} steps to '
                             'connect')
    if any(len(t) > DEVICE_STEP_CHARS for t in steps):
        raise ExtensionError('"device": a step is at most '
                             f'{DEVICE_STEP_CHARS} characters')
    app = _text(entry.get("app"), "device.app")
    if app and not app.startswith(("https://", "http://")):
        raise ExtensionError('"device": "app" has to be a web address')
    pair_link = _text(entry.get("pair_link"), "device.pair_link")
    if pair_link and not _PAIR_LINK.match(pair_link):
        raise ExtensionError('"device": "pair_link" has to be an app\'s own '
                             'link, like myapp://pair?code={code}')
    if len(pair_link) > 300:
        raise ExtensionError('"device": "pair_link" is at most 300 '
                             'characters')
    usb_setup = entry.get("usb_setup", False)
    if not isinstance(usb_setup, bool):
        raise ExtensionError('"device": "usb_setup" has to be true or false')
    plays_music = entry.get("plays_music", False)
    if not isinstance(plays_music, bool):
        raise ExtensionError('"device": "plays_music" has to be true or '
                             'false')
    kind = _text(entry.get("kind"), "device.kind") or "device"
    if kind not in DEVICE_KINDS:
        raise ExtensionError('"device": "kind" has to be "device" or "app"')
    prompt = _text(entry.get("prompt"), "device.prompt")
    if len(prompt) > MAX_DEVICE_PROMPT_CHARS:
        raise ExtensionError(f'"device": "prompt" is at most '
                             f'{MAX_DEVICE_PROMPT_CHARS} characters')
    return Device(label=label[:40],
                  matches=[m.strip()[:40] for m in matches][:6],
                  connect=[t.strip() for t in steps if t.strip()], app=app,
                  icon=_text(entry.get("icon"), "device.icon")[:24],
                  prompt=prompt, usb_setup=usb_setup,
                  plays_music=plays_music, pair_link=pair_link, kind=kind)


@dataclass
class Service:
    """A program that runs for as long as Flash's web page does: started
    with it, started again if it stops, stopped with it (services.py)."""

    name: str
    run: list[str]


@dataclass
class Extension:
    """One installed (or about to be installed) extension."""

    name: str
    path: Path
    description: str = ""
    version: str = ""
    source: str = ""
    prompt: str = ""
    commands: list[Command] = field(default_factory=list)
    tools: list[Tool] = field(default_factory=list)
    backgrounds: Optional[Path] = None
    providers: list[Provider] = field(default_factory=list)
    themes: list = field(default_factory=list)
    loaders: list = field(default_factory=list)
    events: Optional[Events] = None
    voice: Optional[Voice] = None
    speaker: Optional[Speaker] = None
    settings: list[Setting] = field(default_factory=list)
    # What it changes of the web page and the terminal (ext_ui.UI).
    ui: Any = None
    speech: list[Speech] = field(default_factory=list)
    system_one: list[SystemOne] = field(default_factory=list)
    tunnels: list[TunnelService] = field(default_factory=list)
    briefing: Optional[Briefing] = None
    inbox: Optional[Inbox] = None
    mail: list[MailProvider] = field(default_factory=list)
    video_calls: list[VideoCallEngine] = field(default_factory=list)
    jingles: list[Jingle] = field(default_factory=list)
    importers: list[Importer] = field(default_factory=list)
    # How a phone or watch reaches the controls of headphones that speak a
    # known protocol (headphone_profiles.py): data, each checked.
    headphone_profiles: list[dict] = field(default_factory=list)
    services: list[Service] = field(default_factory=list)
    # A folder of guides for the knowledge base (skills.knowledge).
    knowledge: Optional[Path] = None
    # Flash's web UI is opened to the network when Flash starts, as with
    # --lan: for a device it pairs, a watch say, that reaches it there.
    network: bool = False
    # A device it brings, for the Devices page.
    device: Optional[Device] = None
    # Its own picture, a file in it: the store and the Extensions page
    # show it in place of a default.
    icon: Optional[Path] = None

    def contents(self) -> list[str]:
        """What installing this adds, one line per kind of thing."""

        lines = []
        if self.device:
            lines.append(f"devices: {self.device.label}, on the Devices page "
                         "with a pairing code of its own")
            if self.device.prompt:
                lines.append(
                    f"device prompt: {len(self.device.prompt)} characters "
                    f"added to each message asked on a {self.device.label}"
                )

        if self.network:
            lines.append(
                "opens Flash's web UI to your network when Flash starts, "
                "as --lan does"
            )
        if self.commands:
            lines.append(
                "commands: "
                + ", ".join(f"/{c.name}" for c in self.commands)
            )
        if self.tools:
            lines.append(
                "tools: " + ", ".join(t.name for t in self.tools)
            )
        if self.prompt:
            lines.append(
                f"system prompt: {len(self.prompt)} characters added to "
                "every turn"
            )
        if self.backgrounds is not None:
            lines.append(f"backgrounds: {self.backgrounds.name}/")
        if self.knowledge is not None:
            guides = sorted(p.stem for p in self.knowledge.glob("*.md"))
            lines.append("knowledge base: " + ", ".join(guides))
        if self.providers:
            lines.append(
                "model providers: "
                + ", ".join(f"@{p.name}" for p in self.providers)
            )
        if self.themes:
            lines.append(
                "themes: " + ", ".join(t.name for t in self.themes)
            )
        if self.loaders:
            lines.append(
                "loading animations: "
                + ", ".join(loader.name for loader in self.loaders)
            )
        if self.events is not None:
            lines.append("follows turns: " + ", ".join(self.events.on))
        if self.voice is not None:
            lines.append(
                "in the middle of voice mode: " + ", ".join(self.voice.on)
            )
        if self.services:
            lines.append(
                "runs in the background while Flash is open: "
                + ", ".join(s.name for s in self.services)
            )
        if self.settings:
            lines.append(
                "settings: " + ", ".join(s.label for s in self.settings)
            )
        for kind, said in (("speaking", "voices"),
                           ("listening", "listening models")):
            names = [s.name for s in self.speech if s.kind == kind]
            if names:
                lines.append(f"{said}: " + ", ".join(
                    f"@{self.name}/{n}" for n in names))
        if self.system_one:
            lines.append("System One models: " + ", ".join(
                f"@{self.name}/{m.name}" for m in self.system_one))
        if self.tunnels:
            lines.append("tunnel services: " + ", ".join(
                t.name for t in self.tunnels))
        if self.briefing is not None:
            lines.append("cards in the briefing")
        if self.inbox is not None:
            lines.append("notes and questions in the inbox")
        for provider in self.mail:
            lines.append(
                f"email accounts: {provider.label}, for "
                + ", ".join(provider.domains)
                + " addresses (Settings > Email, or /email connect)")
        for engine in self.video_calls:
            lines.append(f"video calls: {engine.label}")
        if self.jingles:
            lines.append("alarm and timer jingles: "
                         + ", ".join(j.label for j in self.jingles)
                         + " (Settings > General, Timers and alarms)")
        if self.headphone_profiles:
            lines.append("headphone controls for a phone or watch: "
                         + ", ".join(p["label"] for p in
                                     self.headphone_profiles))
        if self.ui is not None:
            lines += self.ui.contents()

        return lines


def extensions_dir() -> Path:
    return FLASH_DIR / "extensions"


# An extension's own picture: a small image file in it.
ICON_TYPES = (".png", ".jpg", ".jpeg", ".webp", ".svg")
ICON_MAX_BYTES = 512_000


def _icon(root: Path, value: Any) -> Optional[Path]:
    """The picture the manifest names as "icon", a file in the extension,
    or None when it names none."""

    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ExtensionError('"icon" has to be the path of an image file')
    path = _inside(root, value.strip(), '"icon"')
    if path.suffix.lower() not in ICON_TYPES:
        raise ExtensionError(
            '"icon" has to be a png, jpg, webp or svg file')
    if not path.is_file():
        raise ExtensionError(f'"icon": {value} is not a file')
    if path.stat().st_size > ICON_MAX_BYTES:
        raise ExtensionError('"icon" is bigger than 500 KB')
    return path


def _inside(root: Path, relative: str, where: str) -> Path:
    """RELATIVE resolved under ROOT, refusing anything that climbs out.

    A manifest that points at ../../.ssh/id_rsa as its prompt would
    otherwise read a file into every conversation it had no business
    reading.
    """

    base = root.resolve()
    path = (base / relative).resolve()

    if path != base and base not in path.parents:
        raise ExtensionError(f"{where}: {relative!r} is outside the extension")

    return path


def _text(value: Any, where: str, *, required: bool = False) -> str:
    if value is None and not required:
        return ""
    if not isinstance(value, str) or (required and not value.strip()):
        raise ExtensionError(f"{where} has to be text")
    return value.strip()


def _timeout(value: Any, where: str) -> int:
    if value is None:
        return DEFAULT_TIMEOUT
    if isinstance(value, bool) or not isinstance(value, int):
        raise ExtensionError(f"{where}: timeout has to be whole seconds")
    if not 1 <= value <= MAX_TIMEOUT:
        raise ExtensionError(
            f"{where}: timeout has to be 1 to {MAX_TIMEOUT} seconds"
        )
    return value


def _argv(value: Any, root: Path, where: str) -> list[str]:
    """A `run` list, checked now so it cannot fail at call time.

    A list rather than a command line: nothing here goes through a
    shell, so there is no quoting to get wrong on either platform.
    """

    if (
        not isinstance(value, list)
        or not value
        or not all(isinstance(part, str) and part for part in value)
    ):
        raise ExtensionError(
            f'{where}: "run" has to be a list of arguments, like '
            '["python", "./tool.py"]'
        )

    for part in value:
        if part.startswith("./"):
            _inside(root, part[2:], where)

    return list(value)


def _file_text(root: Path, relative: Any, where: str) -> str:
    if not isinstance(relative, str) or not relative:
        raise ExtensionError(f"{where} has to be a file path")

    path = _inside(root, relative, where)

    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise ExtensionError(f"{where}: could not read {relative}: {exc}")


def _command(entry: Any, root: Path, index: int) -> Command:
    where = f"commands[{index}]"

    if not isinstance(entry, dict):
        raise ExtensionError(f"{where} has to be an object")

    name = _text(entry.get("name"), f"{where}.name", required=True)
    name = name.removeprefix("/")

    if not COMMAND_RE.match(name):
        raise ExtensionError(
            f"{where}: {name!r} is not a command name (lowercase letters, "
            "digits, - and _)"
        )

    where = f"/{name}"
    has_prompt = "prompt" in entry
    has_run = "run" in entry

    if has_prompt == has_run:
        raise ExtensionError(
            f'{where} needs exactly one of "prompt" or "run"'
        )

    return Command(
        name=name,
        description=_text(entry.get("description"), f"{where}.description"),
        prompt=(
            _file_text(root, entry["prompt"], f"{where}.prompt")
            if has_prompt else None
        ),
        run=_argv(entry["run"], root, where) if has_run else None,
        timeout=_timeout(entry.get("timeout"), where),
    )


def _tool(entry: Any, root: Path, index: int) -> Tool:
    where = f"tools[{index}]"

    if not isinstance(entry, dict):
        raise ExtensionError(f"{where} has to be an object")

    name = _text(entry.get("name"), f"{where}.name", required=True)

    if not TOOL_RE.match(name):
        raise ExtensionError(
            f"{where}: {name!r} is not a tool name (letters, digits, - "
            "and _, starting with a letter)"
        )

    where = f"tool {name}"
    parameters = entry.get("parameters", {"type": "object", "properties": {}})

    if not isinstance(parameters, dict) or parameters.get("type") != "object":
        raise ExtensionError(
            f'{where}: "parameters" has to be a JSON schema of type object'
        )

    confirm = entry.get("confirm", False)
    if not isinstance(confirm, bool):
        raise ExtensionError(f'{where}: "confirm" has to be true or false')

    permission = entry.get("permission", False)
    if permission not in (True, False, "ask", "always"):
        raise ExtensionError(
            f'{where}: "permission" is true, false or "always"')

    return Tool(
        name=name,
        description=_text(
            entry.get("description"), f"{where}.description", required=True
        ),
        parameters=parameters,
        run=_argv(entry.get("run"), root, where),
        timeout=_timeout(entry.get("timeout"), where),
        confirm=confirm,
        permission="ask" if permission is True else permission or "",
    )


def _provider(entry: Any, root: Path, index: int) -> Provider:
    where = f"providers[{index}]"

    if not isinstance(entry, dict):
        raise ExtensionError(f"{where} has to be an object")

    name = _text(entry.get("name"), f"{where}.name", required=True).lower()

    if not NAME_RE.match(name):
        raise ExtensionError(
            f"{where}: {name!r} is not a provider name (lowercase letters, "
            "digits, - and _)"
        )

    where = f"provider {name}"
    timeout = DEFAULT_PROVIDER_TIMEOUT
    if entry.get("timeout") is not None:
        timeout = _timeout(entry.get("timeout"), where)

    return Provider(
        name=name,
        description=_text(entry.get("description"), f"{where}.description"),
        run=_argv(entry.get("run"), root, where),
        timeout=timeout,
        account=_account(entry.get("account"), where),
    )


ACCOUNT_LABEL_CHARS = 24
ACCOUNT_DETAIL_CHARS = 80


def _account(entry: Any, where: str) -> Optional[dict]:
    """A provider's "account": which service it reaches (group), the
    account's short name for its badge (label), and a line about it
    (detail). None when it declares none."""

    if entry is None:
        return None
    where = f"{where}.account"
    if not isinstance(entry, dict):
        raise ExtensionError(f"{where} has to be an object")
    group = _text(entry.get("group"), f"{where}.group", required=True).lower()
    if not NAME_RE.match(group):
        raise ExtensionError(
            f"{where}: {group!r} is not a group name (lowercase letters, "
            "digits, - and _)")
    label = _text(entry.get("label"), f"{where}.label", required=True)
    detail = _text(entry.get("detail"), f"{where}.detail")
    if len(label) > ACCOUNT_LABEL_CHARS:
        raise ExtensionError(
            f"{where}.label: at most {ACCOUNT_LABEL_CHARS} characters")
    return {"group": group, "label": label,
            "detail": detail[:ACCOUNT_DETAIL_CHARS]}


def _events(entry: Any, root: Path) -> Events:
    from .progress import EVENTS

    where = '"events"'
    if not isinstance(entry, dict):
        raise ExtensionError(f"{where} has to be an object")
    wanted = entry.get("on", list(EVENTS))
    if not isinstance(wanted, list) or not all(
        isinstance(name, str) for name in wanted
    ):
        raise ExtensionError(
            f'{where}: "on" has to list some of {", ".join(EVENTS)}'
        )
    # One this Flash does not know yet is left out, so an extension made
    # for a newer Flash still installs; it needs one it knows.
    wanted = [name for name in wanted if name in EVENTS]
    if not wanted:
        raise ExtensionError(
            f'{where}: "on" has to list some of {", ".join(EVENTS)}'
        )
    timeout = DEFAULT_TIMEOUT
    if entry.get("timeout") is not None:
        timeout = _timeout(entry.get("timeout"), where)
    return Events(
        run=_argv(entry.get("run"), root, where),
        on=tuple(dict.fromkeys(wanted)), timeout=timeout,
    )


def _services(entry: Any, root: Path) -> list[Service]:
    """"services": one {"name", "run"} or a list of them."""

    entries = entry if isinstance(entry, list) else [entry]
    found = []
    for index, one in enumerate(entries):
        where = f'"services"[{index}]'
        if not isinstance(one, dict):
            raise ExtensionError(f"{where} has to be an object")
        name = (_text(one.get("name"), f"{where}.name")
                or f"service {index + 1}")
        found.append(Service(
            name=name, run=_argv(one.get("run"), root, where)))
    _unique([s.name for s in found], "service")
    return found


def _voice(entry: Any, root: Path) -> Voice:
    from .voicehooks import DEFAULT_TIMEOUT as VOICE_TIMEOUT
    from .voicehooks import EVENTS as VOICE_EVENTS

    where = '"voice"'
    if not isinstance(entry, dict):
        raise ExtensionError(f"{where} has to be an object")
    wanted = entry.get("on", list(VOICE_EVENTS))
    if not isinstance(wanted, list) or not wanted or not all(
        isinstance(name, str) and name in VOICE_EVENTS for name in wanted
    ):
        raise ExtensionError(
            f'{where}: "on" has to list some of {", ".join(VOICE_EVENTS)}'
        )
    timeout = VOICE_TIMEOUT
    if entry.get("timeout") is not None:
        # Someone is waiting to be answered: never as long as a tool.
        timeout = min(_timeout(entry.get("timeout"), where), 30)
    follows = entry.get("follows", False)
    if not isinstance(follows, bool):
        raise ExtensionError(f'{where}: "follows" has to be true or false')
    return Voice(
        run=_argv(entry.get("run"), root, where),
        on=tuple(dict.fromkeys(wanted)), timeout=timeout, follows=follows,
    )


SPEECH_KINDS = ("speaking", "listening")


def _speech(entry: Any, root: Path, index: int) -> Speech:
    where = f"speech[{index}]"
    if not isinstance(entry, dict):
        raise ExtensionError(f"{where} has to be an object")
    name = _text(entry.get("name"), f"{where}.name", required=True).lower()
    if not NAME_RE.match(name):
        raise ExtensionError(
            f"{where}: {name!r} is not a name (lowercase letters, digits, "
            "- and _)")
    kind = entry.get("kind")
    if kind not in SPEECH_KINDS:
        raise ExtensionError(
            f'{where}: "kind" is "speaking" (a voice) or "listening"')
    rate = entry.get("rate", 22050)
    if not isinstance(rate, int) or isinstance(rate, bool) \
            or not 8000 <= rate <= 96000:
        raise ExtensionError(f'{where}: "rate" is a sample rate, in Hz')
    timeout = DEFAULT_TIMEOUT
    if entry.get("timeout") is not None:
        timeout = _timeout(entry.get("timeout"), where)
    return Speech(
        name=name, kind=kind,
        label=_text(entry.get("label"), f"{where}.label") or name,
        run=_argv(entry.get("run"), root, where), rate=rate,
        timeout=timeout,
    )


def _system_one(entry: Any, root: Path, index: int) -> SystemOne:
    where = f"system_one[{index}]"
    if not isinstance(entry, dict):
        raise ExtensionError(f"{where} has to be an object")
    name = _text(entry.get("name"), f"{where}.name", required=True).lower()
    if not NAME_RE.match(name):
        raise ExtensionError(
            f"{where}: {name!r} is not a model name (lowercase letters, "
            "digits, - and _)")
    where = f"System One model {name}"
    return SystemOne(
        name=name,
        description=_text(entry.get("description"), f"{where}.description"),
        run=_argv(entry.get("run"), root, where),
        timeout=_timeout(entry.get("timeout"), where),
    )


PORT = "{port}"


def _pattern(value: Any, where: str, *, required: bool = False) -> str:
    text = _text(value, where, required=required)
    if text:
        try:
            re.compile(text)
        except re.error as exc:
            raise ExtensionError(f"{where} is not a regular expression: "
                                 f"{exc}") from None
    return text


def _tunnel(entry: Any, root: Path, index: int) -> TunnelService:
    where = f"tunnels[{index}]"
    if not isinstance(entry, dict):
        raise ExtensionError(f"{where} has to be an object")
    name = _text(entry.get("name"), f"{where}.name", required=True).lower()
    if not NAME_RE.match(name):
        raise ExtensionError(
            f"{where}: {name!r} is not a service name (lowercase letters, "
            "digits, - and _)")
    where = f"tunnel {name}"
    run = _argv(entry.get("run"), root, where)
    if not any(PORT in part for part in run[1:]):
        raise ExtensionError(
            f'{where}: "run" has to say where the port goes, as {PORT}')
    address = _pattern(entry.get("address"), f"{where}.address",
                       required=True)
    if not address.startswith("https"):
        raise ExtensionError(
            f'{where}: "address" has to match an https:// address, '
            r'like "https://[-a-z0-9]+\\.example\\.com"')
    return TunnelService(
        name=name,
        title=_text(entry.get("title"), f"{where}.title") or name,
        about=_text(entry.get("about"), f"{where}.about"),
        run=run,
        address=address,
        install=_text(entry.get("install"), f"{where}.install"),
        ready=_pattern(entry.get("ready"), f"{where}.ready"),
    )


def _briefing(entry: Any, root: Path) -> Briefing:
    where = '"briefing"'
    if not isinstance(entry, dict):
        raise ExtensionError(f"{where} has to be an object")
    timeout = 10
    if entry.get("timeout") is not None:
        # Run while someone waits for the feed to open.
        timeout = min(_timeout(entry.get("timeout"), where), 30)
    return Briefing(run=_argv(entry.get("run"), root, where),
                    timeout=timeout)


def _inbox(entry: Any, root: Path) -> Inbox:
    where = '"inbox"'
    if not isinstance(entry, dict):
        raise ExtensionError(f"{where} has to be an object")
    timeout = 10
    if entry.get("timeout") is not None:
        # Run while someone waits for the inbox to open.
        timeout = min(_timeout(entry.get("timeout"), where), 30)
    return Inbox(run=_argv(entry.get("run"), root, where), timeout=timeout)


def _mail(entry: Any, root: Path, index: int) -> MailProvider:
    where = f"mail[{index}]"
    if not isinstance(entry, dict):
        raise ExtensionError(f"{where} has to be an object")
    name = _text(entry.get("name"), f"{where}.name", required=True).lower()
    if not NAME_RE.match(name):
        raise ExtensionError(
            f"{where}: {name!r} is not a mail provider name (lowercase "
            "letters, digits, - and _)")
    where = f"mail provider {name}"
    domains = entry.get("domains")
    if not isinstance(domains, list) or not domains or not all(
            isinstance(d, str) and MAIL_DOMAIN_RE.match(d.strip().lower())
            for d in domains):
        raise ExtensionError(
            f'{where}: "domains" has to list the email domains it is for, '
            'like "example.com"')
    timeout = 120
    if entry.get("timeout") is not None:
        timeout = _timeout(entry.get("timeout"), where)
    web = _text(entry.get("web"), f"{where}.web")
    if web and not re.match(r"^https://[^\s/]+[^\s]*$", web):
        raise ExtensionError(f'{where}: "web" has to be an https address')
    return MailProvider(
        name=name,
        label=_text(entry.get("label"), f"{where}.label") or name,
        domains=sorted({d.strip().lower() for d in domains}),
        run=_argv(entry.get("run"), root, where),
        timeout=timeout,
        web=web,
        bcc=entry.get("bcc") is True,
    )


def _video_call(entry: Any, root: Path, index: int) -> VideoCallEngine:
    where = f"video_calls[{index}]"
    if not isinstance(entry, dict):
        raise ExtensionError(f"{where} has to be an object")
    name = _text(entry.get("name"), f"{where}.name", required=True).lower()
    if not NAME_RE.match(name):
        raise ExtensionError(
            f"{where}: {name!r} is not a video call engine name (lowercase "
            "letters, digits, - and _)")
    where = f"video call engine {name}"
    timeout = 60
    if entry.get("timeout") is not None:
        timeout = _timeout(entry.get("timeout"), where)
    return VideoCallEngine(
        name=name,
        label=_text(entry.get("label"), f"{where}.label") or name,
        run=_argv(entry.get("run"), root, where),
        timeout=timeout,
    )


def _importer(entry: Any, root: Path, index: int) -> Importer:
    where = f"importers[{index}]"
    if not isinstance(entry, dict):
        raise ExtensionError(f"{where} has to be an object")
    name = _text(entry.get("name"), f"{where}.name", required=True).lower()
    if not NAME_RE.match(name):
        raise ExtensionError(
            f"{where}: {name!r} is not an importer name (lowercase "
            "letters, digits, - and _)")
    where = f"importer {name}"
    timeout = 60
    if entry.get("timeout") is not None:
        timeout = _timeout(entry.get("timeout"), where)
    return Importer(
        name=name,
        label=_text(entry.get("label"), f"{where}.label") or name,
        run=_argv(entry.get("run"), root, where),
        timeout=timeout,
    )


def _jingle(entry: Any, root: Path, index: int) -> Jingle:
    where = f"jingles[{index}]"
    if not isinstance(entry, dict):
        raise ExtensionError(f"{where} has to be an object")
    name = _text(entry.get("name"), f"{where}.name", required=True).lower()
    if not NAME_RE.match(name):
        raise ExtensionError(
            f"{where}: {name!r} is not a jingle name (lowercase letters, "
            "digits, - and _)")
    where = f"jingle {name}"
    relative = _text(entry.get("file"), f"{where}.file", required=True)
    file = _inside(root, relative, f"{where}.file")
    if file.suffix.lower() not in JINGLE_KINDS:
        raise ExtensionError(
            f"{where}: a jingle is a .wav, .mp3, .m4a, .aiff or .caf file")
    try:
        size = file.stat().st_size if file.is_file() else -1
    except OSError:
        size = -1
    if size < 0:
        raise ExtensionError(f"{where}: there's no file at {relative}")
    if not size or size > JINGLE_MOST_BYTES:
        raise ExtensionError(f"{where}: {relative} has to be 1 byte to 4 MB")
    return Jingle(name=name,
                  label=_text(entry.get("label"), f"{where}.label")[:60]
                  or name,
                  file=file)


def _setting(entry: Any, index: int, root: Path) -> Setting:
    where = f"setting {index + 1}"
    if not isinstance(entry, dict):
        raise ExtensionError(f"{where} has to be an object")
    setting_id = _text(entry.get("id"), f"{where} id", required=True)
    if not SETTING_ID_RE.match(setting_id):
        raise ExtensionError(
            f"{where}: {setting_id!r} is not a setting id (lowercase "
            "letters, digits and _, starting with a letter)"
        )
    where = f"setting {setting_id!r}"
    kind = _text(entry.get("type"), f"{where} type") or "text"
    if kind not in SETTING_TYPES:
        raise ExtensionError(
            f"{where}: type is one of {', '.join(SETTING_TYPES)}")
    options: list[str] = []
    if kind == "select":
        raw = entry.get("options")
        if not isinstance(raw, list) or not raw:
            raise ExtensionError(f"{where}: a select needs its options")
        options = [" ".join(str(o).split())[:SETTING_CHARS]
                   for o in raw[:MAX_OPTIONS]]
    bounds = []
    for key in ("min", "max"):
        value = entry.get(key)
        if value is not None and (
            isinstance(value, bool) or not isinstance(value, (int, float))
        ):
            raise ExtensionError(f"{where}: {key} has to be a number")
        bounds.append(value)
    setting = Setting(
        id=setting_id,
        label=_text(entry.get("label"), f"{where} label") or setting_id,
        type=kind,
        default=None,
        help=_text(entry.get("help"), f"{where} help"),
        options=options,
        minimum=bounds[0] if kind == "number" else None,
        maximum=bounds[1] if kind == "number" else None,
        secret=kind == "text" and entry.get("secret") is True,
        hidden=entry.get("hidden") is True,
        advanced=entry.get("advanced") is True,
        chars=(min(SETTING_CHARS_MOST, max(1, int(bounds[1])))
               if kind == "text" and bounds[1] is not None else SETTING_CHARS),
    )
    if "choices_run" in entry:
        if kind != "text" or setting.secret or setting.hidden:
            raise ExtensionError(
                f"{where}: choices_run needs a visible, non-secret text "
                f"setting"
            )
        setting.choices_run = _argv(entry["choices_run"], root, where)
        setting.choices_custom = entry.get("choices_custom") is True
    if kind == "button":
        setting.button = (_text(entry.get("button"), f"{where} button")
                          or setting.label)[:40]
        setting.run = _argv(entry.get("run"), root, where)
        timeout = entry.get("timeout", BUTTON_TIMEOUT)
        setting.timeout = _timeout(timeout, where)
        return setting
    fallback = {"switch": False, "text": "", "number": 0,
                "select": options[0] if options else ""}[kind]
    default = entry.get("default", fallback)
    try:
        setting.default = setting.check(default)
    except ExtensionError as exc:
        raise ExtensionError(f"{where}: its default does not fit: {exc}")
    return setting


def _entries(manifest: dict, key: str) -> list:
    value = manifest.get(key, [])
    if not isinstance(value, list):
        raise ExtensionError(f'"{key}" has to be a list')
    return value


def _unique(names: list[str], what: str) -> None:
    seen: set[str] = set()
    for name in names:
        if name in seen:
            raise ExtensionError(f"{what} {name!r} is declared twice")
        seen.add(name)


def _listed(manifest: dict, key: str, root: Path) -> list:
    """KEY's entries: written into the manifest, or in a JSON file it
    names."""

    value = manifest.get(key)
    if value is None:
        return []
    if isinstance(value, str):
        text = _file_text(root, value, f'"{key}"')
        try:
            value = json.loads(text)
        except ValueError as exc:
            raise ExtensionError(f'"{key}": {value} is not JSON: {exc}')
    if not isinstance(value, list):
        raise ExtensionError(f'"{key}" has to be a list, or a file of one')
    return value


def _headphone_profiles(manifest: dict, root: Path) -> list[dict]:
    from . import headphone_profiles

    found = []
    for index, raw in enumerate(_listed(manifest, "headphone_profiles", root)):
        try:
            found.append(headphone_profiles.validate(
                raw, f"headphone_profiles[{index}]"))
        except headphone_profiles.ProfileError as exc:
            raise ExtensionError(f'"headphone_profiles": {exc}') from None
    if len(found) > 8:
        raise ExtensionError('"headphone_profiles": at most 8')
    _unique([p["id"] for p in found], "headphone profile")
    return found


MOST_GUIDES = 50


def _knowledge(root: Path, folder: Any) -> Path:
    """The extension's folder of guides, each checked as a skill is."""

    from . import skills

    if not isinstance(folder, str) or not folder:
        raise ExtensionError('"knowledge" has to be a folder path')
    path = _inside(root, folder, '"knowledge"')
    if not path.is_dir():
        raise ExtensionError(f'"knowledge": {folder} is not a folder')
    guides = sorted(path.glob("*.md"))
    if not guides:
        raise ExtensionError(f'"knowledge": {folder} has no .md guides')
    if len(guides) > MOST_GUIDES:
        raise ExtensionError(f'"knowledge": at most {MOST_GUIDES} guides')
    for guide in guides:
        try:
            fields, body = skills._parse(guide.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError) as exc:
            raise ExtensionError(f'"knowledge": {guide.name}: {exc}')
        name = (fields.get("name") or guide.stem).strip().lower()
        if not skills.NAME_RE.match(name):
            raise ExtensionError(
                f'"knowledge": {guide.name}: {name!r} is not a name '
                "(lowercase letters, digits and -)")
        if not fields.get("description"):
            raise ExtensionError(
                f'"knowledge": {guide.name} needs a description: line at '
                "the top, between --- lines, saying when to read it")
        if not body:
            raise ExtensionError(
                f'"knowledge": {guide.name} has to hold a guide')
    return path


def load(root: Path) -> Extension:
    """Read and check the extension at ROOT.

    Everything is checked here, at install time, so a broken manifest
    is refused with a reason instead of failing halfway through some
    later conversation.
    """

    path = root / MANIFEST

    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ExtensionError(f"no {MANIFEST} in its top folder")
    except OSError as exc:
        raise ExtensionError(f"could not read {MANIFEST}: {exc}")
    except ValueError as exc:
        raise ExtensionError(f"{MANIFEST} is not valid JSON: {exc}")

    if not isinstance(manifest, dict):
        raise ExtensionError(f"{MANIFEST} has to be a JSON object")

    name = _text(manifest.get("name"), '"name"', required=True).lower()

    if not NAME_RE.match(name):
        raise ExtensionError(
            f"{name!r} is not an extension name (lowercase letters, "
            "digits, - and _)"
        )

    prompt = ""
    if manifest.get("prompt") is not None:
        prompt = _file_text(root, manifest["prompt"], '"prompt"')
        if len(prompt) > MAX_PROMPT_CHARS:
            raise ExtensionError(
                f"the prompt is {len(prompt)} characters; the limit is "
                f"{MAX_PROMPT_CHARS}, since it is sent on every turn"
            )

    backgrounds = None
    if manifest.get("backgrounds") is not None:
        folder = manifest["backgrounds"]
        if not isinstance(folder, str) or not folder:
            raise ExtensionError('"backgrounds" has to be a folder path')
        backgrounds = _inside(root, folder, '"backgrounds"')
        if not backgrounds.is_dir():
            raise ExtensionError(f'"backgrounds": {folder} is not a folder')

    icon = _icon(root, manifest.get("icon"))

    knowledge = None
    if manifest.get("knowledge") is not None:
        knowledge = _knowledge(root, manifest["knowledge"])

    commands = [
        _command(entry, root, index)
        for index, entry in enumerate(_entries(manifest, "commands"))
    ]
    tools = [
        _tool(entry, root, index)
        for index, entry in enumerate(_entries(manifest, "tools"))
    ]

    providers = [
        _provider(entry, root, index)
        for index, entry in enumerate(_entries(manifest, "providers"))
    ]

    from . import loaders as loading  # deferred: both read this module
    from . import themes as colours

    try:
        themes = [
            colours.from_manifest(entry, f"theme {index + 1}", name)
            for index, entry in enumerate(_listed(manifest, "themes", root))
        ]
        loaders = [
            loading.from_manifest(entry, f"loader {index + 1}", name)
            for index, entry in enumerate(
                _listed(manifest, "loaders", root)
            )
        ]
    except ValueError as exc:
        if isinstance(exc, ExtensionError):
            raise
        raise ExtensionError(str(exc))

    _unique([c.name for c in commands], "command")
    _unique([t.name for t in tools], "tool")
    _unique([p.name for p in providers], "provider")
    _unique([t.id for t in themes], "theme")
    _unique([loader.id for loader in loaders], "loader")

    events = (
        _events(manifest["events"], root)
        if manifest.get("events") is not None else None
    )

    voice = (
        _voice(manifest["voice"], root)
        if manifest.get("voice") is not None else None
    )

    settings = [
        _setting(entry, index, root)
        for index, entry in enumerate(_entries(manifest, "settings"))
    ]
    _unique([s.id for s in settings], "setting")

    speaker = None
    if manifest.get("speaker") is not None:
        entry = manifest["speaker"]
        if not isinstance(entry, dict):
            raise ExtensionError('"speaker" has to be an object')
        which = str(entry.get("setting") or "")
        if not any(s.id == which and s.type == "switch" for s in settings):
            raise ExtensionError(
                '"speaker": "setting" has to be one of its switch settings')
        mic = str(entry.get("microphone") or "")
        if mic and not any(
                s.id == mic and s.type == "switch" for s in settings):
            raise ExtensionError(
                '"speaker": "microphone" has to be one of its switch settings')
        speaker = Speaker(setting=which, label=_text(
            entry.get("label"), "speaker.label") or name, microphone=mic)

    speech = [
        _speech(entry, root, index)
        for index, entry in enumerate(_entries(manifest, "speech"))
    ]
    _unique([s.name for s in speech], "speech model")
    system_one = [
        _system_one(entry, root, index)
        for index, entry in enumerate(_entries(manifest, "system_one"))
    ]
    _unique([m.name for m in system_one], "System One model")
    tunnels = [
        _tunnel(entry, root, index)
        for index, entry in enumerate(_entries(manifest, "tunnels"))
    ]
    _unique([t.name for t in tunnels], "tunnel service")
    briefing = (
        _briefing(manifest["briefing"], root)
        if manifest.get("briefing") is not None else None
    )
    inbox = (
        _inbox(manifest["inbox"], root)
        if manifest.get("inbox") is not None else None
    )
    mail = [
        _mail(entry, root, index)
        for index, entry in enumerate(_entries(manifest, "mail"))
    ]
    _unique([m.name for m in mail], "mail provider")
    video_calls = [
        _video_call(entry, root, index)
        for index, entry in enumerate(_entries(manifest, "video_calls"))
    ]
    _unique([v.name for v in video_calls], "video call engine")
    jingles = [
        _jingle(entry, root, index)
        for index, entry in enumerate(_entries(manifest, "jingles"))
    ]
    if len(jingles) > MOST_JINGLES:
        raise ExtensionError(
            f'"jingles": {len(jingles)} jingles; the most is {MOST_JINGLES}')
    _unique([j.name for j in jingles], "jingle")
    importers = [
        _importer(entry, root, index)
        for index, entry in enumerate(_entries(manifest, "importers"))
    ]
    _unique([i.name for i in importers], "importer")
    headphone_profiles = _headphone_profiles(manifest, root)

    ui = None
    if manifest.get("ui") is not None:
        from . import ext_ui  # deferred: it reads this module's helpers

        ui = ext_ui.parse(manifest["ui"], root, {c.name for c in commands},
                          settings)

    services = (_services(manifest["services"], root)
                if manifest.get("services") is not None else [])
    device = (_device(manifest["device"], name)
              if manifest.get("device") is not None else None)
    if not (commands or tools or prompt or backgrounds or providers
            or themes or loaders or events or voice or ui or speech
            or system_one or tunnels or briefing or inbox or knowledge
            or services or device or mail or video_calls or jingles
            or importers or headphone_profiles):
        raise ExtensionError(
            f"{MANIFEST} declares nothing: no commands, tools, prompt, "
            "backgrounds, providers, themes, loaders, events, voice, "
            "speech, system_one, tunnels, briefing, inbox, mail, "
            "video_calls, jingles, importers, headphone_profiles, ui, "
            "knowledge, services or device"
        )

    try:
        source = (root / SOURCE_FILE).read_text(encoding="utf-8").strip()
    except OSError:
        source = ""

    return Extension(
        name=name,
        path=root,
        description=_text(manifest.get("description"), '"description"'),
        version=_text(manifest.get("version"), '"version"'),
        source=source,
        icon=icon,
        prompt=prompt,
        commands=commands,
        tools=tools,
        backgrounds=backgrounds,
        knowledge=knowledge,
        providers=providers,
        themes=themes,
        loaders=loaders,
        events=events,
        voice=voice, speaker=speaker,
        settings=settings,
        ui=ui,
        speech=speech,
        system_one=system_one,
        tunnels=tunnels,
        briefing=briefing,
        inbox=inbox,
        mail=mail,
        video_calls=video_calls,
        jingles=jingles,
        importers=importers,
        headphone_profiles=headphone_profiles,
        services=services,
        network=_network(manifest.get("network", False)),
        device=device,
    )


def _network(value: Any) -> bool:
    if not isinstance(value, bool):
        raise ExtensionError('"network" has to be true or false')
    return value


def wanting_network() -> list[str]:
    """The installed extensions that want Flash on the network."""

    return [e.name for e in installed() if e.network]


# What is installed, read once and kept until something changes it:
# the tool list is asked for on every turn, and the command list on
# every keystroke the completion menu sees.
_cache: Optional[tuple[list[Extension], list[str]]] = None
# What the manifests on disk looked like when they were read, and when that
# was last looked at: an extension updated while Flash runs (a new setting,
# say) is read again, not kept as it was until a restart.
_stamp: tuple = ()
_looked = 0.0
LOOK_EVERY = 2.0
# How many times it was forgotten: a thread that was reading the disk at
# that moment doesn't keep what it read.
_reloads = 0


def reload() -> None:
    """Forget what was read, so the next call reads the disk again."""

    global _cache, _reloads
    _reloads += 1
    _cache = None


def _manifests_stamp() -> tuple:
    try:
        folders = sorted(p for p in extensions_dir().iterdir() if p.is_dir())
    except OSError:
        return ()
    out = []
    for folder in folders:
        try:
            out.append((folder.name, (folder / MANIFEST).stat().st_mtime_ns))
        except OSError:
            out.append((folder.name, 0))
    return tuple(out)


def _scan() -> tuple[list[Extension], list[str]]:
    found: list[Extension] = []
    problems: list[str] = []

    try:
        folders = sorted(p for p in extensions_dir().iterdir() if p.is_dir())
    except OSError:
        return found, problems

    for folder in folders:
        if folder.name.startswith("."):
            continue
        # An extension removed while something held its folder open:
        # emptied, and nothing to report.
        if not any(folder.iterdir()):
            continue
        try:
            found.append(load(folder))
        except ExtensionError as exc:
            problems.append(f"{folder.name}: {exc}")

    return found, problems


def _read() -> tuple[list[Extension], list[str]]:
    """What is installed, and why the rest does not load."""

    global _cache, _stamp, _looked
    now = time.monotonic()
    kept = _cache
    if kept is not None and now - _looked > LOOK_EVERY:
        _looked = now
        if _manifests_stamp() != _stamp:
            kept = None
    if kept is None:
        before = _reloads
        stamp = _manifests_stamp()
        kept = _scan()
        if before == _reloads:
            _cache, _stamp, _looked = kept, stamp, now
    return kept


def installed() -> list[Extension]:
    """Every extension that loads, in name order."""

    return _read()[0]


def problems() -> list[str]:
    """Why each installed extension that does not load does not."""

    return _read()[1]


def find(name: str) -> Optional[Extension]:
    wanted = name.strip().lower()
    return next((e for e in installed() if e.name == wanted), None)


def providers() -> list[tuple[Extension, Provider]]:
    """Every extension's model providers, the first to claim a name
    winning, which install already keeps from mattering."""

    taken: set[str] = set()
    found = []

    for extension in installed():
        for provider in extension.providers:
            if provider.name not in taken:
                taken.add(provider.name)
                found.append((extension, provider))

    return found


def commands() -> list[tuple[Extension, Command]]:
    """Every extension command, the first extension to claim a name
    winning, which install already keeps from mattering."""

    taken: set[str] = set()
    found = []

    for extension in installed():
        for command in extension.commands:
            if command.name not in taken:
                taken.add(command.name)
                found.append((extension, command))

    # Prompt commands other tools put in the shared folders (outside.py),
    # after every extension's.
    from . import outside

    for item in outside.commands():
        if item.name not in taken:
            taken.add(item.name)
            found.append((
                Extension(name=item.where, path=item.path.parent,
                          description="Commands another tool added"),
                Command(name=item.name, description=item.description,
                        prompt=item.body),
            ))

    return found


def find_command(line: str) -> Optional[tuple[Extension, Command, str]]:
    """The extension command LINE invokes, and what followed its name."""

    if not line.startswith("/"):
        return None

    name, _, rest = line[1:].partition(" ")

    for extension, command in commands():
        if command.name == name:
            return extension, command, rest.strip()

    return None


def tools(reserved: frozenset = frozenset()) -> list[tuple[Extension, Tool]]:
    """Every extension tool whose name is not RESERVED or already taken.

    Built-in tools always win: a later Flash that adds a tool of the
    same name should not have it quietly replaced by an extension.
    """

    taken = set(reserved)
    found = []

    for extension in installed():
        for tool in extension.tools:
            if tool.name not in taken:
                taken.add(tool.name)
                found.append((extension, tool))

    return found


def tool_schemas(reserved: frozenset = frozenset()) -> list[dict[str, Any]]:
    """The extension tools as the chat API takes them."""

    return [
        {
            "type": "function",
            "function": {
                "name": tool.name,
                "description": tool.description,
                "parameters": tool.parameters,
            },
        }
        for _extension, tool in tools(reserved)
    ]


def find_tool(
    name: str, reserved: frozenset = frozenset()
) -> Optional[tuple[Extension, Tool]]:
    return next(
        ((e, t) for e, t in tools(reserved) if t.name == name), None
    )


# How much a tool asks first, as the user can set it for one: "off" never,
# "confirm" only in Ask first mode, "ask" in every mode but UltraAuto,
# "always" even in UltraAuto.
PERMISSIONS = ("off", "confirm", "ask", "always")
PERMISSION_WORDS = {
    "off": "Doesn't ask",
    "confirm": "Asks in Ask first only",
    "ask": "Needs permission, not in UltraAuto",
    "always": "Needs permission, even in UltraAuto",
}


def own_permission(tool: Tool) -> str:
    """What TOOL's extension says it asks: one of PERMISSIONS."""

    return tool.permission or ("confirm" if tool.confirm else "off")


def _permissions_path() -> Path:
    return FLASH_DIR / "tool-permissions.json"


def _chosen_permissions() -> dict[str, str]:
    try:
        saved = json.loads(_permissions_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(saved, dict):
        return {}
    return {str(k): str(v) for k, v in saved.items() if v in PERMISSIONS}


def tool_permission(extension: Extension, tool: Tool) -> str:
    """How much TOOL asks first: the user's choice for it, or else what
    its extension says. One of PERMISSIONS."""

    return _chosen_permissions().get(
        f"{extension.name}/{tool.name}") or own_permission(tool)


def set_tool_permission(extension: Extension, tool_name: str,
                        level: str) -> str:
    """Set how much EXTENSION's tool TOOL_NAME asks first, for good; ""
    goes back to what the extension says. What it is now."""

    tool = next((t for t in extension.tools if t.name == tool_name), None)
    if tool is None:
        raise ExtensionError(f"{extension.name} has no tool {tool_name!r}")
    if level and level not in PERMISSIONS:
        raise ExtensionError(
            f"{level!r} is not one of {', '.join(PERMISSIONS)}")
    chosen = _chosen_permissions()
    key = f"{extension.name}/{tool_name}"
    if level and level != own_permission(tool):
        chosen[key] = level
    else:
        chosen.pop(key, None)
    path = _permissions_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(chosen, indent=2), encoding="utf-8")
    return tool_permission(extension, tool)


def tool_permissions(extension: Extension) -> list[dict]:
    """Each of EXTENSION's tools, with how much it asks first: as its
    extension says, and as it is now."""

    return [{"name": t.name, "description": t.description,
             "own": own_permission(t),
             "now": tool_permission(extension, t)}
            for t in extension.tools]


def system_prompt() -> str:
    """Every extension's prompt, each under a header naming it."""

    from . import ext_ui  # deferred: it imports this module

    parts = [f"=== Extension: {e.name} ===\n\n{e.prompt}"
             for e in installed() if e.prompt]
    blocks = ext_ui.block_prompt()
    if blocks:
        parts.append(blocks)
    return "\n\n".join(parts)


def background_dirs() -> list[Path]:
    return [e.backgrounds for e in installed() if e.backgrounds is not None]


def expand_prompt(command: Command, arguments: str) -> str:
    """A prompt command's text with what was typed after it filled in.

    A prompt that never mentions $ARGUMENTS still gets them, on a line
    of their own at the end, so `/review focus on errors` is not
    silently cut to `/review`.
    """

    text = command.prompt or ""

    if ARGUMENTS in text:
        return text.replace(ARGUMENTS, arguments)

    if arguments:
        return f"{text}\n\n{arguments}"

    return text


def argv(extension: Extension, run: list[str]) -> list[str]:
    """RUN ready for subprocess.

    `./` means inside the extension, since the program runs in the
    user's working directory, where the extension's own files are not.
    A bare `python` is the Python Flash runs on, which is there on
    every platform, unlike a `python3` on Windows.
    """

    resolved = [
        str(extension.path / part[2:]) if part.startswith("./") else part
        for part in run
    ]

    if resolved[0] in PYTHON_NAMES:
        resolved[0] = sys.executable

    return resolved


def settings_dir() -> Path:
    return FLASH_DIR / "extension-settings"


def _settings_path(name: str) -> Path:
    return settings_dir() / f"{name}.json"


def settings_values(extension: Extension) -> dict[str, Any]:
    """EXTENSION's settings as the user left them, each one's default
    where they have not, or where what was kept no longer fits."""

    try:
        saved = json.loads(
            _settings_path(extension.name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        saved = {}
    if not isinstance(saved, dict):
        saved = {}
    values = {}
    for setting in extension.settings:
        if setting.type == "button":
            continue
        try:
            values[setting.id] = setting.check(
                saved.get(setting.id, setting.default))
        except ExtensionError:
            values[setting.id] = setting.default
    return values


def setting_choices(extension: Extension, setting_id: str) -> list[dict]:
    """List safe display choices on demand, never credentials or logs."""
    setting = next((s for s in extension.settings if s.id == setting_id), None)
    if setting is None or not setting.choices_run:
        raise ExtensionError("That setting has no saved choices.")
    # Only local account names are needed. Don't pass provider tokens,
    # user secrets or the Flash control token to this display helper.
    allowed = {"HOME", "PATH", "USERPROFILE", "APPDATA", "LOCALAPPDATA",
               "SYSTEMROOT", "WINDIR", "XDG_CONFIG_HOME", "GH_CONFIG_DIR"}
    env = {key: value for key, value in os.environ.items()
           if key.upper() in allowed}
    key = "FLASH_SETTING_" + setting.id.upper()
    env[key] = str(settings_values(extension).get(setting.id) or "")
    env["FLASH_EXTENSION_DIR"] = str(extension.path)
    try:
        result = subprocess.run(  # nosec B603 -- installed extension program
            argv(extension, setting.choices_run), input=b"",
            capture_output=True, timeout=10, check=False,
            env=env, cwd=extension.path)
        if result.returncode or len(result.stdout) > 65536:
            raise ValueError
        raw = json.loads(result.stdout)
        if not isinstance(raw, list) or len(raw) > 128:
            raise ValueError
        choices, seen = [], set()
        for item in raw:
            if not isinstance(item, dict) or set(item) != {"value", "label"}:
                raise ValueError
            value, label = item["value"], item["label"]
            if (not isinstance(value, str) or not isinstance(label, str)
                    or setting.check(value) != value
                    or not label.strip() or len(label) > 160
                    or any(ord(c) < 32 or ord(c) == 127 for c in value + label)
                    or value in seen):
                raise ValueError
            seen.add(value)
            choices.append({"value": value, "label": label})
        return choices
    except (OSError, ValueError, subprocess.TimeoutExpired, ExtensionError):
        # The selector only accepts exact display metadata, never the
        # script's raw stdout or stderr (which could include credentials).
        raise ExtensionError(
            "Couldn't read the saved choices. Try again."
        ) from None


def set_setting(extension: Extension, setting_id: str,
                value: Any) -> dict[str, Any]:
    """Change one of EXTENSION's settings; every value, as now."""

    setting = next(
        (s for s in extension.settings if s.id == setting_id), None)
    if setting is None:
        raise ExtensionError(
            f"{extension.name} has no setting {setting_id!r}")
    if setting.type == "button":
        raise ExtensionError(f"{setting.label} is a button: press it")
    values = settings_values(extension)
    values[setting.id] = setting.check(value)
    path = _settings_path(extension.name)
    path.parent.mkdir(parents=True, exist_ok=True)
    # Only this user may read it: a secret setting is kept in it.
    path.touch(mode=0o600)
    path.write_text(json.dumps(values, indent=2), encoding="utf-8")
    with contextlib.suppress(OSError):
        os.chmod(path, 0o600)
    return values


def shown_values(extension: Extension) -> dict[str, Any]:
    """EXTENSION's settings as a page or a list may show them: a secret
    one only as whether it is set ("" or SECRET_SET), never itself."""

    values = settings_values(extension)
    for setting in extension.settings:
        # One of the vault's secrets, by name, is no secret itself: it is
        # shown as which, so the page can say so.
        if setting.secret and not secret_ref(values.get(setting.id)):
            values[setting.id] = SECRET_SET if values.get(setting.id) else ""
    return values


SECRET_SET = "\u2022" * 8
# A text setting can be one of the vault's secrets instead of a value of
# its own: {{secret:NAME}}, handed to its programs as the secret.
SECRET_REF_RE = re.compile(r"^\{\{secret:([A-Za-z0-9_.-]{1,64})\}\}$")


def secret_ref(value: Any) -> str:
    """The vault secret VALUE names, as {{secret:NAME}}; "" if none."""

    found = SECRET_REF_RE.match(value.strip()) if isinstance(value, str) \
        else None
    return found.group(1) if found else ""


def _env_value(value: Any) -> str:
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, str) and "{{secret:" in value:
        from . import vault

        try:
            return vault.expand(value)
        except vault.VaultError:
            # A secret since taken out of the vault: none, not its name.
            return ""
    return str(value)


# The web page's token, set as it starts: given to extension programs as
# FLASH_WEB_TOKEN, so they can call Flash's API (FLASH_WEB_URL).
web_token = ""
# Where the token comes from now, when Flash's page runs: it changes while
# Flash runs (a new link, signing out other browsers), and a program
# started after that needs the new one.
web_token_source: Optional[Callable[[], str]] = None


# On a Flash shared by a team: a token for a program of an extension's
# (its name) at work on one person's turn, which reaches Flash as them.
web_token_for: Optional[Callable[[str, str], str]] = None


def current_web_token() -> str:
    if web_token_source is not None:
        try:
            return web_token_source() or ""
        except Exception:  # noqa: BLE001 -- the page going away is no crash
            return web_token
    return web_token


# Where each chat's turn running now was asked from, by chat id: {"from":
# "robot" (said to a paired robot), "voice" (voice mode here), "typed"},
# and the device it came from: its id, name and kind ("tv", "watch"),
# and for a paired device, what it showed (asked_on). A turn nobody asked
# for has none.
turn_from: dict[str, dict] = {}


def environment(extension: Extension, chat: str = "") -> dict[str, str]:
    env = dict(os.environ)
    # A BROWSER that opens nothing (what an app showing Flash in its own
    # window may set, so Flash opens no tab of its own) would stop an
    # extension's sign-in from opening the browser: its programs get the
    # system's own.
    from . import macapp

    if macapp.inside() and macapp.opens_nothing(env.get("BROWSER", "")):
        env.pop("BROWSER", None)
    env["FLASH_EXTENSION_DIR"] = str(extension.path)
    # Flash's own process, for what an extension starts that should end
    # with it (a live activity in another app, say).
    env["FLASH_PID"] = str(os.getpid())
    token = current_web_token()
    if token:
        env["FLASH_WEB_TOKEN"] = token
    # The chat it runs for: the one its button was pressed in, or whose
    # turn called its tool (a chat's commands run as that chat). An
    # extension keeps things of its own per chat by it.
    if not chat:
        from . import tools

        owner = getattr(tools._owner, "name", "") or ""
        chat = owner if re.fullmatch(r"[0-9a-f]{8}", owner) else ""
    if chat:
        env["FLASH_CHAT"] = chat
    else:
        env.pop("FLASH_CHAT", None)
    # How the turn it runs for was asked for: FLASH_TURN_FROM is robot,
    # voice, typed, or empty (nobody asked: a spark, a schedule, another
    # chat), with the device it came from.
    asked = turn_from.get(chat, {}) if chat else {}
    env["FLASH_TURN_FROM"] = str(asked.get("from", ""))
    env["FLASH_TURN_DEVICE"] = str(asked.get("device", ""))
    env["FLASH_TURN_DEVICE_NAME"] = str(asked.get("name", ""))
    env["FLASH_TURN_DEVICE_KIND"] = str(asked.get("kind", ""))
    # Whose turn it is, on a Flash shared by a team: their role (owner,
    # admin, member, or visitor for someone Flash doesn't know), their id
    # and name. A program that reaches what is one person's goes by it.
    from . import people

    person = people.current()
    env["FLASH_TURN_ROLE"] = people.role_of(person) or "visitor"
    env["FLASH_TURN_PERSON"] = person or people.OWNER
    env["FLASH_TURN_PERSON_NAME"] = people.name_of(person) \
        if people.enabled() else ""
    if extension.settings:
        values = settings_values(extension)
        env["FLASH_SETTINGS"] = json.dumps(
            {k: _env_value(v) if isinstance(v, str) else v
             for k, v in values.items()})
        for setting_id, value in values.items():
            env[f"FLASH_SETTING_{setting_id.upper()}"] = _env_value(value)
    # Run on Flash's own Python, a Python program can import flash too,
    # and use what it has: its email account, say.
    here = str(Path(__file__).resolve().parent.parent)
    env["PYTHONPATH"] = os.pathsep.join(
        part for part in (here, env.get("PYTHONPATH", "")) if part
    )
    # Flash reads what a program says as UTF-8, and writes to it so. A
    # Python program on Windows would use the system's own, where every
    # "·", "é" or curly quote it prints came out as a mark.
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def call_tool(extension: Extension, tool: Tool, arguments: dict) -> str:
    """Run TOOL with ARGUMENTS as JSON on stdin; return what it said."""

    from . import access, people

    env = environment(extension)
    if access.restricted():
        # Never the owner's key in a program doing someone else's asking.
        env.pop("FLASH_WEB_TOKEN", None)
        person = people.current() or ""
        if web_token_for is not None:
            # By voice, one that only reaches the extension's own device:
            # what is private to them is not opened by a program either.
            env["FLASH_WEB_TOKEN"] = web_token_for(
                person if people.known(person) and people.by_voice() is None
                else people.GUEST, extension.name)
    try:
        result = subprocess.run(  # nosec B603
            argv(extension, tool.run),
            input=json.dumps(arguments),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=tool.timeout,
            check=False,
            env=env,
        )
    except subprocess.TimeoutExpired:
        return f"Error: {tool.name} timed out after {tool.timeout} seconds."
    except OSError as exc:
        return f"Error: could not start {tool.name}: {exc}"

    output = result.stdout.strip()

    if result.returncode:
        detail = "\n".join(
            part for part in (output, result.stderr.strip()) if part
        )
        return f"(exit {result.returncode})\n{detail}".rstrip()

    return output or "(no output)"


# Buttons ----------------------------------------------------------------

# What each pressed button is doing, by (extension, setting id): whether
# it still runs, what it printed so far, how it ended, and whether the
# user stopped it. Beside it the program itself, to stop.
pressed: dict[tuple[str, str], dict[str, Any]] = {}
_pressed_lock = threading.Lock()
_programs: dict[tuple[str, str], subprocess.Popen] = {}


def button(extension: Extension, setting_id: str) -> Setting:
    """EXTENSION's button SETTING_ID, or ExtensionError."""

    found = next((s for s in extension.settings
                  if s.id == setting_id and s.type == "button"), None)
    if found is None:
        raise ExtensionError(
            f"{extension.name} has no button {setting_id!r}")
    return found


# A web link in what a button's program prints (a sign-in page, say), up
# to the first space or quote. What ends a sentence after it is not part
# of it.
_LINK = re.compile(r"https?://[^\s<>\"'`]+")
MAX_LINKS = 3


def links_in(text: str) -> list[str]:
    """The web links TEXT prints, each once, in the order printed (the
    last few if there are many): the panel shows each as a link to open
    and copy, since a sign-in link printed as plain text cannot be
    pressed."""

    found: list[str] = []
    for match in _LINK.finditer(text or ""):
        link = match.group(0).rstrip(".,;:!?)]}")
        if len(link) > len("https://") and link not in found:
            found.append(link)
    return found[-MAX_LINKS:]


def press_status(extension: Extension, setting_id: str) -> dict[str, Any]:
    """How the button's last press is going: running, output, code, and
    the links its output gives."""

    with _pressed_lock:
        state = pressed.get((extension.name, setting_id))
        state = dict(state) if state else {"running": False, "output": "",
                                           "code": None}
        state.setdefault("stopped", False)
    state["links"] = links_in(state.get("output", ""))
    return state


def press(extension: Extension, setting_id: str) -> dict[str, Any]:
    """Run the button's program in the background, its output kept for
    press_status. Pressing it again while it runs changes nothing."""

    setting = button(extension, setting_id)
    key = (extension.name, setting_id)
    with _pressed_lock:
        if pressed.get(key, {}).get("running"):
            return dict(pressed[key])
        # This press's own: one stopped and pressed again never writes
        # over the new one.
        mine = pressed[key] = {
            "running": True, "output": "", "code": None, "stopped": False,
            "started": time.time()}

    def add(text: str) -> None:
        with _pressed_lock:
            if not mine["stopped"]:
                mine["output"] = (mine["output"] + text)[-BUTTON_OUTPUT:]

    def finish(code: Optional[int]) -> None:
        with _pressed_lock:
            mine["running"] = False
            mine["code"] = code
            if pressed.get(key) is mine:
                _programs.pop(key, None)

    def run() -> None:
        try:
            child = subprocess.Popen(  # nosec B603
                argv(extension, setting.run or []),
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                errors="replace", env=environment(extension),
                cwd=str(extension.path),
                # Stopped with whatever it started: a sign-in's own
                # helper, still listening for the browser, say.
                start_new_session=os.name != "nt",
            )
        except OSError as exc:
            add(f"Could not start it: {exc}\n")
            finish(-1)
            return
        with _pressed_lock:
            stopped = mine["stopped"]
            if not stopped:
                _programs[key] = child
        if stopped:
            _end_program(child)
        timer = threading.Timer(setting.timeout, _end_program, (child,))
        timer.daemon = True
        timer.start()
        try:
            assert child.stdout is not None  # nosec B101
            for line in child.stdout:
                add(line)
            code = child.wait()
        finally:
            timer.cancel()
        if code and code < 0:
            add(f"Stopped after {setting.timeout} seconds.\n")
        finish(code)

    threading.Thread(target=run, name=f"press-{extension.name}",
                     daemon=True).start()
    return press_status(extension, setting_id)


def _end_program(child: subprocess.Popen) -> None:
    """End CHILD and everything it started."""

    from . import bgtasks

    bgtasks.end_tree(child)


def press_stop(extension: Extension, setting_id: str) -> dict[str, Any]:
    """Stop the button's program, a sign-in given up on, say: it and what
    it started end, and the button is free to press again. Nothing
    running is no error."""

    button(extension, setting_id)
    key = (extension.name, setting_id)
    with _pressed_lock:
        state = pressed.get(key)
        child = _programs.pop(key, None)
        if state and state["running"]:
            # What it said (a link that no longer leads anywhere) goes.
            state.update(running=False, stopped=True, output="")
    if child is not None:
        _end_program(child)
    return press_status(extension, setting_id)


def _stop_all_pressed() -> None:
    """Flash is closing: no button's program is left behind."""

    with _pressed_lock:
        left = list(_programs.values())
        _programs.clear()
    for child in left:
        _end_program(child)


atexit.register(_stop_all_pressed)


def press_here(extension: Extension, setting_id: str) -> int:
    """Run the button's program in this terminal, where it can ask."""

    setting = button(extension, setting_id)
    try:
        return subprocess.run(  # nosec B603
            argv(extension, setting.run or []), check=False,
            env=environment(extension), cwd=str(extension.path),
            timeout=setting.timeout,
        ).returncode
    except subprocess.TimeoutExpired:
        return -1


# Speech -----------------------------------------------------------------


def speech_models(kind: str) -> list[tuple[Extension, Speech]]:
    """Every installed extension's voices ("speaking") or listening
    models ("listening")."""

    return [(e, s) for e in installed() for s in e.speech if s.kind == kind]


def speech_name(extension: Extension, speech: Speech) -> str:
    """How Settings and VOICE_* name it: @extension/name."""

    return f"@{extension.name}/{speech.name}"


def find_speech(name: str, kind: str = ""
                ) -> Optional[tuple[Extension, Speech]]:
    for extension, speech in speech_models(kind) if kind else [
            (e, s) for e in installed() for s in e.speech]:
        if speech_name(extension, speech) == name:
            return extension, speech
    return None


# System One and tunnels -------------------------------------------------


def system_one_name(extension: Extension, model: SystemOne) -> str:
    """How the user picks MODEL: @<extension>/<model>."""

    return f"@{extension.name}/{model.name}"


def system_one_models() -> list[tuple[Extension, SystemOne]]:
    """Every installed extension's System One models."""

    return [(e, m) for e in installed() for m in e.system_one]


def find_system_one(name: str) -> Optional[tuple[Extension, SystemOne]]:
    wanted = (name or "").strip().lower()
    return next(((e, m) for e, m in system_one_models()
                 if system_one_name(e, m) == wanted), None)


def ask_system_one(extension: Extension, model: SystemOne,
                   request: dict) -> Any:
    """REQUEST put to MODEL's program, and what it wrote back, read as
    JSON. Raises ExtensionError when it could not be had."""

    what = system_one_name(extension, model)
    try:
        result = subprocess.run(  # nosec B603
            argv(extension, model.run), input=json.dumps(request),
            capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=model.timeout, check=False,
            env=environment(extension),
        )
    except subprocess.TimeoutExpired:
        raise ExtensionError(
            f"{what} took longer than {model.timeout} seconds") from None
    except OSError as exc:
        raise ExtensionError(f"could not start {what}: {exc}") from None
    said = result.stdout.strip()
    try:
        reply = json.loads(said) if said else None
    except ValueError:
        reply = None
    if isinstance(reply, dict) and isinstance(reply.get("error"), str):
        raise ExtensionError(f"{what} could not answer: {reply['error']}")
    if result.returncode:
        why = result.stderr.strip()
        raise ExtensionError(
            f"{what} stopped with exit {result.returncode}"
            + (f": {why.splitlines()[-1]}" if why else ""))
    if reply is None:
        raise ExtensionError(f"{what} did not write a JSON reply")
    return reply


def tunnel_services() -> list[tuple[Extension, TunnelService]]:
    """Every extension's tunnel services, the first to claim a name
    winning, which install already keeps from mattering."""

    taken: set[str] = set()
    found = []
    for extension in installed():
        for service in extension.tunnels:
            if service.name not in taken:
                taken.add(service.name)
                found.append((extension, service))
    return found


def _run_bytes(extension: Extension, run: list[str], given: bytes,
               timeout: int, what: str) -> bytes:
    try:
        result = subprocess.run(  # nosec B603
            argv(extension, run), input=given, capture_output=True,
            timeout=timeout, check=False, env=environment(extension),
        )
    except subprocess.TimeoutExpired:
        raise ExtensionError(
            f"{what} took longer than {timeout} seconds") from None
    except OSError as exc:
        raise ExtensionError(f"could not start {what}: {exc}") from None
    if result.returncode:
        why = result.stderr.decode("utf-8", "replace").strip()
        raise ExtensionError(
            f"{what} stopped with exit {result.returncode}"
            + (f": {why.splitlines()[-1]}" if why else ""))
    return result.stdout


def speak_pcm(extension: Extension, speech: Speech, text: str,
              pace: float = 1.0) -> tuple[bytes, int]:
    """TEXT said by the extension's voice: 16-bit mono audio, and its
    sample rate."""

    out = _run_bytes(extension, speech.run, json.dumps(
        {"text": text, "pace": pace}).encode("utf-8"), speech.timeout,
        speech_name(extension, speech))
    if out[:4] == b"RIFF":
        import io
        import wave

        with wave.open(io.BytesIO(out)) as wav:
            if wav.getsampwidth() != 2 or wav.getnchannels() != 1:
                raise ExtensionError(
                    f"{speech_name(extension, speech)} has to write 16-bit "
                    "mono audio")
            return wav.readframes(wav.getnframes()), wav.getframerate()
    return out[:len(out) - len(out) % 2], speech.rate


def transcribe_pcm(extension: Extension, speech: Speech,
                   pcm: bytes) -> str:
    """What was said in PCM (16 kHz mono 16-bit), as the extension's
    listening model hears it."""

    out = _run_bytes(extension, speech.run, pcm, speech.timeout,
                     speech_name(extension, speech))
    return " ".join(out.decode("utf-8", "replace").split())


# The briefing --------------------------------------------------------------


def briefing_cards() -> list[tuple[Extension, list[dict]]]:
    """What each extension with a briefing program has for it now, as
    the program wrote it; one that fails is left out."""

    found = []
    for extension in installed():
        if extension.briefing is None:
            continue
        try:
            out = _run_bytes(extension, extension.briefing.run, b"",
                             extension.briefing.timeout,
                             f"{extension.name}'s briefing")
            cards = json.loads(out.decode("utf-8", "replace") or "[]")
        except (ExtensionError, ValueError):
            continue
        if isinstance(cards, dict):
            cards = [cards]
        if isinstance(cards, list):
            found.append((extension, [c for c in cards
                                      if isinstance(c, dict)]))
    return found


# The inbox ---------------------------------------------------------------


def inbox_items() -> list[tuple[Extension, list[dict]]]:
    """What each extension with an inbox program puts there now, as the
    program wrote it; one that fails is left out."""

    found = []
    for extension in installed():
        if extension.inbox is None:
            continue
        try:
            out = _run_bytes(extension, extension.inbox.run,
                             b'{"event": "list"}',
                             extension.inbox.timeout,
                             f"{extension.name}'s inbox")
            items = json.loads(out.decode("utf-8", "replace") or "[]")
        except (ExtensionError, ValueError):
            continue
        if isinstance(items, dict):
            items = [items]
        if isinstance(items, list):
            found.append((extension,
                          [i for i in items if isinstance(i, dict)]))
    return found


def inbox_answer(extension: Extension, item_id: str, yes: bool,
                 why: str = "") -> None:
    """Tell EXTENSION's inbox program the user's answer to ITEM_ID."""

    if extension.inbox is None:
        return
    _run_bytes(extension, extension.inbox.run,
               json.dumps({"event": "answer", "id": item_id, "yes": bool(yes),
                           "why": why}).encode(),
               extension.inbox.timeout, f"{extension.name}'s inbox")


# Installing ------------------------------------------------------------


# A branch to install from, after the repository: github@owner/repo#dev.
BRANCH_RE = re.compile(r"^[A-Za-z0-9._/-]{1,100}$")


def mail_providers() -> list[tuple[Extension, MailProvider]]:
    """Every extension's mail providers, the first to claim a name
    winning, which install already keeps from mattering."""

    taken: set[str] = set()
    found = []
    for extension in installed():
        for provider in extension.mail:
            if provider.name not in taken:
                taken.add(provider.name)
                found.append((extension, provider))
    return found


def find_mail_provider(name: str = "", address: str = ""
                       ) -> Optional[tuple[Extension, MailProvider]]:
    """The mail provider called NAME, or with none, the one for
    ADDRESS's domain."""

    domain = address.rpartition("@")[2].strip().lower()
    for extension, provider in mail_providers():
        if name and provider.name == name:
            return extension, provider
        if not name and domain and domain in provider.domains:
            return extension, provider
    return None


def call_mail(extension: Extension, provider: MailProvider, request: dict,
              started: Optional[Callable[[subprocess.Popen], None]] = None,
              ) -> dict:
    """PROVIDER's answer to REQUEST: {"ok": True, ...}, or {"ok": False,
    "error"} however it went wrong. STARTED is given its program, for
    whoever may have to stop it."""

    return _ask_program(extension, provider.run, provider.label,
                        provider.timeout, request, started)


def _ask_program(extension: Extension, run: list[str], label: str,
                 timeout: int, request: dict,
                 started: Optional[Callable[[subprocess.Popen], None]] = None,
                 ) -> dict:
    """RUN's answer to REQUEST, sent as JSON on its stdin: the last JSON
    line it writes, {"ok": True, ...}, or {"ok": False, "error"} however
    it went wrong."""

    try:
        child = subprocess.Popen(  # nosec B603
            argv(extension, run), stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            encoding="utf-8", errors="replace", env=environment(extension),
            # On its own, to be ended with whatever it started.
            start_new_session=os.name != "nt",
        )
    except OSError as exc:
        return {"ok": False, "error": f"Could not start {label}: {exc}"}
    with child:
        try:
            if started is not None:
                started(child)
            out, err = child.communicate(json.dumps(request),
                                         timeout=timeout)
        except subprocess.TimeoutExpired:
            _end_program(child)
            return {"ok": False, "error": f"{label} took longer than "
                    f"{timeout} seconds to answer."}
        except BaseException:
            # Ctrl+C while it was waited on, say: it goes too.
            _end_program(child)
            raise
    lines = [line for line in out.strip().splitlines() if line]
    try:
        found = json.loads(lines[-1]) if lines else None
    except ValueError:
        found = None
    if not isinstance(found, dict):
        said = (err.strip().splitlines() or [""])[-1]
        return {"ok": False, "error": f"{label} gave no answer"
                + (f": {said}" if said else ".")}
    if not found.get("ok"):
        found["ok"] = False
        found["error"] = str(found.get("error") or
                             f"{label} did not say what went wrong.")
    return found


def video_call_engines() -> list[tuple[Extension, VideoCallEngine]]:
    """Every installed extension's video call engines, the first to claim
    a name winning."""

    taken: set[str] = set()
    found = []
    for extension in installed():
        for engine in extension.video_calls:
            if engine.name not in taken:
                taken.add(engine.name)
                found.append((extension, engine))
    return found


def importers() -> list[tuple[Extension, Importer]]:
    """Every installed extension's importers, for bringing over what
    another agent kept (bringover.py)."""

    return [(e, i) for e in installed() for i in e.importers]


def call_importer(extension: Extension, importer: Importer,
                  request: dict) -> dict:
    """IMPORTER's answer to REQUEST ({"path"}): {"ok": True, "bundle"},
    or {"ok": False, "error"} however it went wrong."""

    return _ask_program(extension, importer.run, importer.label,
                        importer.timeout, request)


def jingles() -> list[tuple[Extension, Jingle]]:
    """Every installed extension's alarm and timer jingles."""

    return [(e, j) for e in installed() for j in e.jingles]


def find_jingle(extension: str, name: str) -> Optional[Jingle]:
    found = find(extension)
    if found is None:
        return None
    return next((j for j in found.jingles if j.name == name), None)


def find_video_call_engine(name: str = ""
                           ) -> Optional[tuple[Extension, VideoCallEngine]]:
    """The engine called NAME (as "name" or "@extension/name"), or with
    none, the first installed."""

    name = name.strip().lower().lstrip("@")
    for extension, engine in video_call_engines():
        if not name or name in (
            engine.name,
            f"{extension.name}/{engine.name}",
        ):
            return extension, engine
    return None


def call_video_engine(extension: Extension, engine: VideoCallEngine,
                      request: dict) -> dict:
    """ENGINE's answer to REQUEST, one step of a video call."""

    if request.get("action") not in VIDEO_CALL_ACTIONS:
        return {"ok": False, "error": f"No video call action "
                f"{request.get('action')!r}."}
    found = _ask_program(extension, engine.run, engine.label,
                         engine.timeout, request)
    if found.get("ok") and found.get("status") is not None and \
            found["status"] not in VIDEO_CALL_STATUSES:
        found["status"] = str(found["status"])[:40]
    return found


COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")


def is_commit(ref: str) -> bool:
    """Whether REF, after a source's #, is one commit (its full hash)
    rather than a branch: such a source stays on that commit, updates
    included."""

    return bool(COMMIT_RE.match(ref or ""))


def split_branch(target: str) -> tuple[str, str]:
    """TARGET without the branch after its #, and that branch ("" for
    the repository's default)."""

    where, _, branch = target.partition("#")
    branch = branch.strip()
    if branch and (not BRANCH_RE.match(branch) or ".." in branch
                   or branch.startswith("-")):
        raise ExtensionError(f"{branch!r} is not a branch name.")
    return where.strip(), branch


def parse_source(spec: str) -> tuple[str, str]:
    """`github@owner/repo`, `git@<any git URL>` or `path@folder`, as
    (kind, target). A repository can name a branch after a #:
    `github@owner/repo#dev`, `git@https://host/x.git#next`. A path can
    also be a git bundle, a file with `.bundle` in its name, as `git
    bundle create` makes to carry a repository about as one file."""

    kind, at, target = spec.strip().partition("@")
    kind = kind.lower()
    target = target.strip()

    if not at or not target:
        raise ExtensionError(
            f"{spec!r} is not an extension source. Use "
            "github@owner/repo, git@<repository URL>, or "
            "path@/some/folder or path@/some/file.bundle for one on disk."
        )

    if kind == "github":
        where, branch = split_branch(target)
        where = where.removesuffix("/").removesuffix(".git")
        if not GITHUB_RE.match(where):
            raise ExtensionError(
                f"{where!r} is not a GitHub repository; expected "
                "owner/repo"
            )
        return kind, where + (f"#{branch}" if branch else "")

    if kind == "git":
        where, branch = split_branch(target)
        # git@github.com:owner/repo.git, as GitHub shows it to copy: the
        # @ that split it off was the URL's own.
        if re.match(r"^[\w.-]+:[^/]", where):
            where = f"git@{where}"
        # Any host git can clone from: https, ssh (git@host:x/y.git), or
        # a file:// URL. Never something git would read as an option.
        if where.startswith("-") or not re.match(
                r"^(https?://|ssh://|git://|file://|[\w.-]+@[\w.-]+:)",
                where):
            raise ExtensionError(
                f"{where!r} is not a git repository URL: it starts "
                "https://, ssh://, git://, file://, or user@host:")
        return kind, where + (f"#{branch}" if branch else "")

    if kind == "path":
        return kind, str(Path(target).expanduser().resolve())

    raise ExtensionError(
        f"Unknown extension source {kind!r}. Use github@owner/repo, "
        "git@<repository URL>, path@/some/folder, or "
        "path@/some/file.bundle."
    )


def is_bundle(target: str) -> bool:
    """Whether the path TARGET names a git bundle rather than a folder:
    `.bundle` in its name, and not a folder (macOS calls some folders
    bundles too)."""

    path = Path(target)
    return ".bundle" in path.name.lower() and not path.is_dir()


def _github_dns_failure(result: subprocess.CompletedProcess) -> bool:
    """Git could not resolve GitHub itself (not its proxy or credentials)."""
    from . import macapp

    return bool(result.returncode and macapp.github_dns_failed(
        result.stderr or result.stdout or "",
    ))


def _git(args: list[str]) -> subprocess.CompletedProcess:
    git = shutil.which("git")
    if not git:
        raise ExtensionError(
            "git is needed to install from GitHub or a bundle, but was "
            "not found."
        )
    # A repository that does not exist, or is private, makes git ask
    # for a username on the terminal, which would hang a session that
    # is only waiting for a clone.
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0")

    def run(executable: str, timeout: float) -> subprocess.CompletedProcess:
        return subprocess.run(  # nosec B603
            [executable, *args], capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout,
            check=False, env=env, stdin=subprocess.DEVNULL,
        )

    try:
        started = time.monotonic()
        result = run(git, CLONE_TIMEOUT_SECONDS)
        from . import macapp

        # Finder's PATH puts Homebrew ahead of /usr/bin, even when the
        # user's terminal selects Apple's Git. Those builds may use
        # different DNS resolvers. Retry a public GitHub DNS failure with
        # the other installed Git, under the SAME app permissions and
        # environment. Never retry certificate, proxy or auth failures.
        if (macapp.inside() and _github_dns_failure(result)
                and any(arg.startswith("https://github.com/")
                        for arg in args)):
            for other in macapp.alternate_git(git):
                remaining = CLONE_TIMEOUT_SECONDS - (
                    time.monotonic() - started)
                if remaining <= 0:
                    break
                try:
                    result = run(other, remaining)
                except OSError:
                    # A tool that no longer exists is not a DNS answer.
                    continue
                if not _github_dns_failure(result):
                    return result
        if (_github_dns_failure(result)
                and any(arg.startswith("https://github.com/")
                        for arg in args)):
            from . import netenv

            # What the login shell sets up (a proxy, say), which Flash.app
            # lacks and Terminal has.
            terminal = netenv.like_terminal(env)
            remaining = CLONE_TIMEOUT_SECONDS - (time.monotonic() - started)
            if terminal is not None and remaining > 0:
                env = terminal
                retry = run(git, remaining)
                if not _github_dns_failure(retry):
                    return retry
        return result
    except subprocess.TimeoutExpired:
        raise ExtensionError(
            f"git took longer than {CLONE_TIMEOUT_SECONDS} seconds."
        ) from None


def _last_line(result: subprocess.CompletedProcess) -> str:
    detail = (result.stderr or result.stdout).strip()
    why = detail.splitlines()[-1] if detail else ""
    if _github_dns_failure(result):
        from . import macapp

        if macapp.inside():
            why += (" (Flash.app could not resolve GitHub. Try updating "
                    "from Terminal with flash update <name>.)")
    return why


def bundle_branch(target: str) -> str:
    """The branch a bundle's extension is installed from: the one its
    HEAD points at, else main, master, or the first it holds."""

    path = Path(target)
    if not path.is_file():
        raise ExtensionError(f"There is no bundle at {target}.")
    result = _git(["bundle", "list-heads", str(path)])
    if result.returncode:
        why = _last_line(result)
        raise ExtensionError(
            f"{path.name} is not a git bundle" + (f": {why}" if why else ".")
        )
    heads = {}
    for line in result.stdout.splitlines():
        sha, _, ref = line.strip().partition(" ")
        if sha and ref:
            heads[ref] = sha
    branches = [r for r in heads if r.startswith("refs/heads/")]
    if not branches:
        raise ExtensionError(f"{path.name} holds no branch to install.")
    if "HEAD" in heads:
        pointed = [r for r in branches if heads[r] == heads["HEAD"]]
        if pointed:
            return pointed[0].removeprefix("refs/heads/")
    for name in ("main", "master"):
        if f"refs/heads/{name}" in heads:
            return name
    return branches[0].removeprefix("refs/heads/")


def source_note(spec: str) -> str:
    """A line to show before installing from SPEC, when there is
    something worth knowing about where it comes from: "" otherwise."""

    try:
        kind, target = parse_source(spec)
    except ExtensionError:
        return ""
    if kind != "path" or not is_bundle(target):
        return ""
    try:
        branch = bundle_branch(target)
    except ExtensionError:
        branch = ""
    on = f" of its {branch} branch" if branch else ""
    return (
        f"{Path(target).name} is a git bundle: this installs the copy{on} "
        "it carries. To update, install a newer bundle the same way."
    )


def canonical(spec: str) -> str:
    """SPEC as it is recorded, so `path@.` still means the same folder
    when the extension is installed again from somewhere else."""

    kind, target = parse_source(spec)
    return f"{kind}@{target}"


def fetch(spec: str) -> Path:
    """Put the extension SPEC names in a new temporary folder.

    The caller owns that folder and removes it. Nothing is installed
    yet: this is what gets read, shown, and confirmed first.
    """

    kind, target = parse_source(spec)
    staging = Path(tempfile.mkdtemp(prefix="flash-extension-"))
    checkout = staging / "extension"

    try:
        if kind == "path" and is_bundle(target):
            # The branch named, since a bundle made from one branch
            # carries no HEAD for a plain clone to check out.
            branch = bundle_branch(target)
            result = _git([
                "clone", "--quiet", "--branch", branch, target,
                str(checkout),
            ])
            if result.returncode:
                why = _last_line(result)
                raise ExtensionError(
                    f"Could not open {Path(target).name}"
                    + (f": {why}" if why else ".")
                )
            _remove_tree(checkout / ".git")
            return checkout

        if kind == "path":
            if not Path(target).is_dir():
                raise ExtensionError(f"{target} is not a folder")
            shutil.copytree(
                target, checkout, ignore=shutil.ignore_patterns(".git")
            )
            return checkout

        where, branch = split_branch(target)
        url = f"https://github.com/{where}.git" if kind == "github" \
            else where
        shown = f"github.com/{where}" if kind == "github" else where
        if is_commit(branch):
            return _fetch_commit(url, branch, shown, checkout,
                                 where if kind == "github" else "")
        result = _git([
            "clone", "--depth", "1", "--quiet",
            *(["--branch", branch] if branch else []),
            "--", url, str(checkout),
        ])
        if result.returncode and kind == "github" and _over_https(
                result, where, branch, checkout):
            return checkout
        if result.returncode:
            why = _last_line(result)
            raise ExtensionError(
                f"Could not download {shown}"
                + (f"'s {branch} branch" if branch else "")
                + (f": {why}" if why else ".")
            )

        _remove_tree(checkout / ".git")
        return checkout
    except BaseException:
        _remove_tree(staging)
        raise


def _over_https(result: subprocess.CompletedProcess, repo: str, ref: str,
                checkout: Path) -> bool:
    """When git could not look GitHub up at all (as when Flash.app starts
    it), the same files from GitHub over Flash's own connection, in
    CHECKOUT. True when they came; RESULT gets why they did not."""

    from . import githubget

    said = result.stderr or result.stdout or ""
    if not githubget.git_lookup_failed(said):
        return False
    _remove_tree(checkout)
    try:
        githubget.download(repo, ref, checkout)
        return True
    except githubget.DownloadError as exc:
        _remove_tree(checkout)
        from . import netenv

        note = f"\nFlash's own download failed too: {exc}. {netenv.report()}"
        if result.stderr:
            result.stderr += note
        else:
            result.stdout = (result.stdout or "") + note
        return False


def _fetch_commit(url: str, commit: str, shown: str, checkout: Path,
                  repo: str = "") -> Path:
    """The one commit COMMIT of the repository at URL, put in CHECKOUT.
    REPO is its owner/name when it is on GitHub."""

    checkout.mkdir(parents=True)
    steps = (["init", "--quiet", str(checkout)],
             ["-C", str(checkout), "fetch", "--quiet", "--depth", "1", "--",
              url, commit],
             ["-C", str(checkout), "-c", "advice.detachedHead=false",
              "checkout", "--quiet", "FETCH_HEAD"])
    for args in steps:
        result = _git(args)
        if result.returncode and repo and _over_https(
                result, repo, commit, checkout):
            return checkout
        if result.returncode:
            why = _last_line(result)
            raise ExtensionError(
                f"Could not download commit {commit[:7]} of {shown}"
                + (f": {why}" if why else "."))
    _remove_tree(checkout / ".git")
    return checkout


# Whether extensions keep themselves up to date: on unless switched off.
UPDATES_SETTING = "EXTENSION_UPDATES"


def updates_on() -> bool:
    """Whether extensions update themselves (from where each came from)."""

    from .notify import _saved

    return _saved(UPDATES_SETTING).strip().lower() not in (
        "0", "off", "false", "no")


def asks(extension: Extension) -> set[str]:
    """What EXTENSION asks to do beyond being read: the programs it runs
    and what it reaches. An update asking for nothing more than this
    goes in by itself; one asking for more waits for the user."""

    wants = {f"command:{c.name}" for c in extension.commands}
    wants |= {f"tool:{t.name}" for t in extension.tools}
    wants |= {f"service:{s.name}" for s in extension.services}
    wants |= {f"provider:{p.name}" for p in extension.providers}
    wants |= {f"speech:{s.name}" for s in extension.speech}
    wants |= {f"tunnel:{t.name}" for t in extension.tunnels}
    wants |= {f"video call:{v.name}" for v in extension.video_calls}
    for flag, on in (("events", extension.events), ("voice", extension.voice),
                     ("briefing", extension.briefing),
                     ("inbox", extension.inbox),
                     ("system one", extension.system_one),
                     ("network", extension.network)):
        if on:
            wants.add(flag)
    wants |= {f"setting-choices:{s.id}" for s in extension.settings
              if s.choices_run}
    return wants


def tree_digest(folder: Path) -> str:
    """One hash of everything in FOLDER an extension is made of (not its
    git history, nor the note of where it came from): the same for the
    same version, whoever fetched it."""

    digest = hashlib.sha256()
    for path in sorted(p for p in Path(folder).rglob("*") if p.is_file()):
        rel = path.relative_to(folder)
        if rel.parts[0] in (".git", SOURCE_FILE) or "__pycache__" in rel.parts:
            continue
        digest.update(str(rel.as_posix()).encode())
        digest.update(b"\0")
        with contextlib.suppress(OSError):
            digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


def update_source(name: str) -> str:
    """Where the extension NAME was installed from, to pull it again."""

    extension = find(name)
    if extension is None:
        raise ExtensionError(f"No extension called {name!r} is installed.")
    if not extension.source:
        raise ExtensionError(
            f"{extension.name} does not say where it came from, so it "
            "cannot be pulled again. Install it again from its source.")
    pull_folder(extension.source)
    from . import store

    # A community extension locked to the commit XN Software approved
    # moves to the commit approved now, and only then.
    return store.current_source(extension.source)


# The newer version out for an extension, by its name: found by the
# background look at each one's source, and shown with a dot until it
# is in. Only these are updated by themselves.
_newer: dict[str, str] = {}
_newer_lock = threading.Lock()


def version_key(text: str) -> Optional[tuple[int, ...]]:
    """The numbers of a version, to compare: "1.10.2" is (1, 10, 2).
    Words after a - or + (1.2.0-beta) don't count. None for one with
    no numbers."""

    core = (text or "").strip().lstrip("vV").split("+", 1)[0]
    core = core.split("-", 1)[0]
    parts = re.findall(r"\d+", core)
    return tuple(int(p) for p in parts) if parts else None


def is_newer(found: str, have: str) -> bool:
    """Whether version FOUND comes after HAVE. Two versions that aren't
    numbers are newer only by being different."""

    found, have = (found or "").strip(), (have or "").strip()
    if not found or found == have:
        return False
    a, b = version_key(found), version_key(have)
    if a is None or b is None:
        return True
    width = max(len(a), len(b))
    return a + (0,) * (width - len(a)) > b + (0,) * (width - len(b))


def newer() -> dict[str, str]:
    """{name: version} of each extension with a newer version out than
    the one in place now. One updated since the last look, however it
    was updated, is left out."""

    with _newer_lock:
        found = dict(_newer)
    if not found:
        return {}
    have = {e.name: e.version for e in installed()}
    return {name: version for name, version in found.items()
            if name in have and is_newer(version, have[name])}


def set_newer(found: dict[str, str]) -> bool:
    """Keep FOUND as what has a newer version out. Whether it changed."""

    with _newer_lock:
        changed = found != _newer
        _newer.clear()
        _newer.update(found)
    return changed


def forget_newer(name: str) -> None:
    """NAME is up to date now: no dot."""

    with _newer_lock:
        _newer.pop(name, None)


def pull_folder(spec: str) -> bool:
    """A folder SPEC names that is a git checkout, brought up to date
    from its own remote first, so pulling an extension again from a
    clone gets what was pushed since, not only what the clone had.
    Only fast-forwards, and never with changes of the user's in it:
    otherwise the folder is used as it is. Whether it pulled."""

    try:
        kind, target = parse_source(spec)
    except ExtensionError:
        return False
    folder = Path(target)
    if kind != "path" or is_bundle(target) or not (folder / ".git").exists():
        return False
    try:
        changed = _git(["-C", str(folder), "status", "--porcelain",
                        "--untracked-files=no"])
        if changed.returncode or changed.stdout.strip():
            return False
        return _git(["-C", str(folder), "pull", "--ff-only",
                     "--quiet"]).returncode == 0
    except (ExtensionError, OSError, subprocess.SubprocessError):
        return False


def discard(checkout: Path) -> None:
    """Remove what fetch() made."""

    _remove_tree(checkout.parent)


def clashes(
    extension: Extension,
    reserved_commands: frozenset,
    reserved_tools: frozenset,
) -> list[str]:
    """Every name EXTENSION wants that something else already has.

    Its own earlier version does not count: installing over it is how
    an extension is updated.
    """

    found = []
    others = [e for e in installed() if e.name != extension.name]

    for command in extension.commands:
        owner = next(
            (e.name for e in others
             if any(c.name == command.name for c in e.commands)),
            None,
        )
        if f"/{command.name}" in reserved_commands:
            found.append(f"/{command.name} is a built-in command")
        elif owner:
            found.append(f"/{command.name} belongs to {owner}")

    for tool in extension.tools:
        owner = next(
            (e.name for e in others
             if any(t.name == tool.name for t in e.tools)),
            None,
        )
        if tool.name in reserved_tools:
            found.append(f"{tool.name} is a built-in tool")
        elif owner:
            found.append(f"tool {tool.name} belongs to {owner}")

    for block in (extension.ui.blocks if extension.ui else []):
        owner = next(
            (e.name for e in others if e.ui is not None
             and any(b.lang == block.lang for b in e.ui.blocks)),
            None,
        )
        if owner:
            found.append(f"```{block.lang} blocks are drawn by {owner}")

    for provider in extension.providers:
        owner = next(
            (e.name for e in others
             if any(p.name == provider.name for p in e.providers)),
            None,
        )
        if owner:
            found.append(f"provider @{provider.name} belongs to {owner}")

    for provider in extension.mail:
        owner = next(
            (e.name for e in others
             if any(m.name == provider.name for m in e.mail)),
            None,
        )
        if owner:
            found.append(f"mail provider {provider.name} belongs to {owner}")
        for domain in provider.domains:
            owner = next(
                (e.name for e in others
                 if any(domain in m.domains for m in e.mail)),
                None,
            )
            if owner:
                found.append(f"{domain} addresses belong to {owner}")

    from .tunnel import BUILT_IN  # deferred: tunnel reads this module

    for service in extension.tunnels:
        owner = next(
            (e.name for e in others
             if any(t.name == service.name for t in e.tunnels)),
            None,
        )
        if service.name in BUILT_IN:
            found.append(f"tunnel {service.name} is a built-in service")
        elif owner:
            found.append(f"tunnel {service.name} belongs to {owner}")

    return found


def install(checkout: Path, spec: str) -> Extension:
    """Move a fetched extension into place, over any older copy."""

    extension = load(checkout)
    (checkout / SOURCE_FILE).write_text(
        canonical(spec) + "\n", encoding="utf-8"
    )

    root = extensions_dir()
    root.mkdir(parents=True, exist_ok=True)
    target = root / extension.name

    # Copied in beside the old one and swapped: the old one moves aside,
    # the new one takes its place, and only then is the old one emptied.
    # Anything that goes wrong on the way puts the old one back, so an
    # update never leaves less than there was.
    incoming = root / f".{extension.name}.incoming"
    previous = root / f".{extension.name}.previous"
    _remove_tree(incoming)
    shutil.copytree(checkout, incoming)

    if previous.exists():
        empty_folder(previous)
        with contextlib.suppress(OSError):
            previous.rmdir()
    moved = False
    if target.exists():
        try:
            target.rename(previous)
            moved = True
        except OSError:
            # Held open (Windows), so it stays where it is: the new
            # copy goes into it instead, file by file.
            shutil.copytree(incoming, target, dirs_exist_ok=True)
            _remove_tree(incoming)
    if not target.exists():
        try:
            incoming.rename(target)
        except OSError as exc:
            if moved:
                previous.rename(target)
            _remove_tree(incoming)
            raise ExtensionError(
                f"Could not put the new copy in place: {exc}. The one "
                "you had is kept.") from None
    if moved:
        empty_folder(previous)
        with contextlib.suppress(OSError):
            previous.rmdir()

    reload()
    extension = load(target)
    # Whatever put it in (the page, the terminal, Flash itself), a copy
    # at least as new as the one found out there is no longer behind.
    with _newer_lock:
        if not is_newer(_newer.get(extension.name, ""), extension.version):
            _newer.pop(extension.name, None)
    return extension


def empty_folder(folder: Path) -> list[str]:
    """Delete everything inside FOLDER, from the deepest up: each file,
    then each folder once it is empty. A read-only one, as git leaves
    its objects on Windows, is made writable first. A link is removed,
    never followed. What could not be removed, relative to FOLDER."""

    left: list[str] = []

    def gone(path: Path, remove: Callable[[Path], None]) -> None:
        try:
            remove(path)
        except PermissionError:
            try:
                os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
                remove(path)
            except OSError:
                left.append(str(path.relative_to(folder)))
        except FileNotFoundError:
            pass
        except OSError:
            left.append(str(path.relative_to(folder)))

    for top, dirs, files in os.walk(folder, topdown=False):
        here = Path(top)
        for name in files:
            gone(here / name, Path.unlink)
        for name in dirs:
            path = here / name
            gone(path, Path.unlink if path.is_symlink() else Path.rmdir)
    return left


def remove(name: str) -> bool:
    """Delete an installed extension: everything in its folder, then the
    folder if it can go. False if there was none; ExtensionError if some
    of it could not be removed."""

    name = name.strip().lower()

    # The name becomes a path, so it has to be one of ours.
    if not NAME_RE.match(name):
        return False

    target = extensions_dir() / name

    if not target.is_dir():
        return False

    left = empty_folder(target)
    if left:
        reload()
        raise ExtensionError(
            f"Could not remove {len(left)} of {name}'s files, such as "
            f"{left[0]}. Close what has them open and remove it again."
        )
    # The folder itself too, if it can go: on Windows something may still
    # hold it open, and then it stays, empty, and is passed over.
    with contextlib.suppress(OSError):
        target.rmdir()
    # Its settings go with it; an update, which installs over it, keeps
    # them.
    try:
        _settings_path(name).unlink()
    except OSError:
        pass
    reload()
    return True
