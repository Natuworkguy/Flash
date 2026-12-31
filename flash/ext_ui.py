"""What an extension changes of the web page and the terminal: its
manifest's "ui".

    "ui": {
      "web": "web",
      "css": "style.css",
      "script": "main.js",
      "panels": [{"id": "board", "label": "Board", "icon": "cube",
                  "file": "board.html"}],
      "buttons": [{"id": "tldr", "label": "TL;DR", "icon": "bolt",
                   "where": ["message", "composer"], "key": "c-t",
                   "prompt": "Sum this up in a line: $TEXT"}],
      "status": {"run": ["./status.sh"], "every": 30},
      "greeting": "What's the weather doing?",
      "suggestions": ["Forecast for Paris", "Will it rain today?"],
      "placeholder": "Ask about the weather",
      "banner": "banner.txt",
      "widgets": [{"id": "today", "label": "Today", "file": "today.html",
                   "height": 160}],
      "docks": [{"id": "notes", "label": "Notes", "icon": "book",
                 "file": "notes.html", "width": 360}],
      "blocks": [{"lang": "weather", "file": "weather-card.html",
                  "about": "a forecast card: JSON {city, days: [...]}"}],
      "dropdowns": [{"setting": "effort", "label": "Effort",
                     "icon": "gauge", "style": "slider",
                     "when_model": "@weather/"}]
    }

Widgets are cards on a new chat's empty page; docks are pages that sit
beside the chat, opened from a button by its title; blocks draw a
```lang fence in a reply with the extension's own page, and are offered
to the model in the system prompt by what "about" says. Dropdowns sit in
the message box, each one of the extension's own select settings, picked
from a list or along a slider, and shown only while a chat uses the
models named by "when_model".

"web" is the folder the page is served from (/ext/<name>/...): the
stylesheet, the script and the panels are files in it. Everything is
checked when the extension is read, so a mistake is refused at install
rather than breaking the page later.
"""

from __future__ import annotations

import json
import re
import subprocess  # nosec B404  (the extension's own programs)
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from .extensions import (
    ExtensionError,
    _argv,
    _inside,
    _text,
    _timeout,
)

ID_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
# Where a button can go. "terminal" is a key in the terminal's box;
# "palette" a row in the command palette; "selection" a chip over text
# selected in a reply; "input" an icon beside the send button; "model"
# an icon in the bar of a 3D model being looked at, its program given
# the model's file.
PLACES = ("sidebar", "composer", "message", "header", "terminal",
          "palette", "selection", "input", "model", "image")
# A web keyboard shortcut: modifiers, then one key.
SHORTCUT_RE = re.compile(
    r"^(?:(?:ctrl|alt|shift|meta|mod)\+){1,3}(?:[a-z0-9]|f[1-9]|f1[0-2])$")
# Shortcuts the page keeps for itself.
TAKEN_SHORTCUTS = {
    "alt+n", "alt+m", "alt+h", "alt+p", "alt+,", "alt+b", "alt+f",
    "alt+v", "alt+r", "alt+e", "alt+z", "alt+c", "alt+shift+c", "ctrl+o",
    "alt+l", "alt+shift+d", "ctrl+b", "alt+t", "ctrl+k", "mod+k",
}
LANG_RE = re.compile(r"^[a-z][a-z0-9-]{1,31}$")
# Fences the page draws itself, and the languages people write code in:
# a block may not take one.
RESERVED_LANGS = {
    "ui", "serif", "mermaid", "json", "js", "javascript", "ts",
    "typescript", "python", "py", "bash", "sh", "shell", "html", "css",
    "text", "txt", "markdown", "md", "diff", "sql", "yaml", "yml",
    "toml", "go", "rust", "c", "cpp", "java", "swift", "kotlin", "ruby",
    "php", "xml", "csv",
}
MOST_WIDGETS = 4
MOST_DOCKS = 3
MOST_BLOCKS = 8
ABOUT_CHARS = 200
MOST_DROPDOWNS = 4
# How a dropdown shows its choices: a list, or stops along a slider.
DROPDOWN_STYLES = ("list", "slider")
SLIDER_STOPS = (2, 8)
CHOICE_CHARS = 24
CHOICE_ABOUT_CHARS = 90
# Keys a button may take in the terminal: Ctrl or Alt with a letter.
KEY_RE = re.compile(r"^(c|m|escape)-[a-z]$")
TAKEN_KEYS = {"c-c", "c-d", "c-z", "c-j", "c-m", "c-i", "c-h", "c-o",
              "c-b", "c-k", "c-r", "c-t", "c-l"}
TEXT = "$TEXT"
LABEL_CHARS = 40
GREETING_CHARS = 120
SUGGESTION_CHARS = 80
MOST_SUGGESTIONS = 8
MOST_BUTTONS = 12
MOST_PANELS = 6
BANNER_CHARS = 2000
BANNER_LINES = 20
STATUS_CHARS = 80
STATUS_EVERY = 30
MIN_STATUS_EVERY = 5
STATUS_TIMEOUT = 10
BUTTON_TIMEOUT = 30
WEB_FILES = (".css", ".js", ".html", ".svg", ".png", ".jpg", ".jpeg",
             ".gif", ".webp", ".woff2", ".woff", ".json")


@dataclass
class Button:
    id: str
    label: str
    where: tuple[str, ...]
    icon: str = ""
    key: str = ""
    prompt: str = ""
    command: str = ""
    run: list[str] = field(default_factory=list)
    timeout: int = BUTTON_TIMEOUT
    # On the web: a keyboard shortcut that presses it, as "alt+shift+w".
    shortcut: str = ""

    def summary(self) -> dict:
        return {"id": self.id, "label": self.label, "icon": self.icon,
                "where": list(self.where), "key": self.key,
                "shortcut": self.shortcut,
                "does": "prompt" if self.prompt else
                "command" if self.command else "run",
                "command": self.command}


@dataclass
class Panel:
    id: str
    label: str
    file: str
    icon: str = ""
    # Whether the page shows its X: a panel that is a place of its own,
    # left from the sidebar like any page, can go without.
    close: bool = True
    # Whether it starts in the sidebar: false starts it hidden there
    # (Customize sidebar puts it back), for a panel opened from another.
    sidebar: bool = True


@dataclass
class Widget:
    """A card on a new chat's empty page: a page of the extension's."""

    id: str
    label: str
    file: str
    height: int = 160


@dataclass
class Dock:
    """A page that sits beside the chat, opened and shut from a button
    by the chat's title, and kept open from chat to chat."""

    id: str
    label: str
    file: str
    icon: str = ""
    width: int = 360


@dataclass
class Block:
    """A ```LANG fence in a reply, drawn by the extension's page FILE,
    which is handed the fence's text."""

    lang: str
    file: str
    about: str = ""
    height: int = 240


@dataclass
class Dropdown:
    """A dropdown in the message box: one of the extension's own select
    settings, so whatever is picked is kept as that setting and handed
    to its programs as FLASH_SETTING_<ID>."""

    setting: str
    label: str
    options: list[str]
    icon: str = ""
    style: str = "list"
    # Shown only while a chat uses a model whose name starts with this
    # ("@claude/"): empty, always.
    when_model: str = ""
    # A shorter name for a choice, and a line on what it does.
    labels: dict[str, str] = field(default_factory=dict)
    about: dict[str, str] = field(default_factory=dict)
    # On a slider, choices that are not a stop along it but a chip above
    # it: a model's own default, say.
    apart: list[str] = field(default_factory=list)
    help: str = ""

    def summary(self, value: Any = None) -> dict:
        return {"id": self.setting, "label": self.label, "icon": self.icon,
                "style": self.style, "when_model": self.when_model,
                "help": self.help,
                "options": [{"value": o, "label": self.labels.get(o, o),
                             "about": self.about.get(o, ""),
                             **({"apart": True} if o in self.apart else {})}
                            for o in self.options],
                "value": value if value in self.options else
                (self.options[0] if self.options else "")}


@dataclass
class Status:
    run: list[str]
    every: int = STATUS_EVERY
    timeout: int = STATUS_TIMEOUT
    # Shown only while a model whose name starts with this is in use
    # ("@claude/"): empty, always.
    when_model: str = ""


@dataclass
class UI:
    web: Optional[Path] = None
    css: str = ""
    script: str = ""
    panels: list[Panel] = field(default_factory=list)
    buttons: list[Button] = field(default_factory=list)
    status: Optional[Status] = None
    greeting: str = ""
    suggestions: list[str] = field(default_factory=list)
    placeholder: str = ""
    banner: str = ""
    widgets: list[Widget] = field(default_factory=list)
    docks: list[Dock] = field(default_factory=list)
    blocks: list[Block] = field(default_factory=list)
    dropdowns: list[Dropdown] = field(default_factory=list)

    def contents(self) -> list[str]:
        """What it changes, for the install preview."""

        lines = []
        if self.script:
            lines.append(f"runs its own script in the web page: {self.script}")
        if self.css:
            lines.append(f"restyles the web page: {self.css}")
        if self.panels:
            lines.append("panels: " + ", ".join(p.label for p in self.panels))
        if self.docks:
            lines.append("pages beside the chat: "
                         + ", ".join(d.label for d in self.docks))
        if self.widgets:
            lines.append("cards on a new chat: "
                         + ", ".join(w.label for w in self.widgets))
        if self.blocks:
            lines.append("blocks it draws in replies: "
                         + ", ".join(f"```{b.lang}" for b in self.blocks))
        if self.dropdowns:
            lines.append("dropdowns in the message box: "
                         + ", ".join(d.label for d in self.dropdowns))
        if self.buttons:
            lines.append("buttons: " + ", ".join(
                f"{b.label} ({', '.join(b.where)})" for b in self.buttons))
        if self.status is not None:
            lines.append("a status line, every "
                         f"{self.status.every} seconds")
        if self.greeting or self.suggestions:
            lines.append("a new chat's greeting and suggestions")
        if self.placeholder or self.banner:
            lines.append("the terminal's banner and box text")
        return lines

    def summary(self, name: str,
                values: Optional[dict[str, Any]] = None) -> dict:
        """What the page draws. VALUES: the extension's settings as they
        are, for what its dropdowns show picked."""

        base = f"/ext/{name}/"
        return {
            "name": name,
            "css": base + self.css if self.css else "",
            "script": base + self.script if self.script else "",
            # Each at an address of its own, /x/<extension>/<panel>, to
            # link to, reload, and come back to.
            "panels": [{"id": p.id, "label": p.label, "icon": p.icon,
                        "url": base + p.file, "close": p.close,
                        "sidebar": p.sidebar,
                        "route": f"/x/{name}/{p.id}"} for p in self.panels],
            "buttons": [b.summary() for b in self.buttons
                        if set(b.where) - {"terminal"}],
            "widgets": [{"id": w.id, "label": w.label, "height": w.height,
                         "url": base + w.file} for w in self.widgets],
            "docks": [{"id": d.id, "label": d.label, "icon": d.icon,
                       "width": d.width, "url": base + d.file}
                      for d in self.docks],
            "blocks": [{"lang": b.lang, "height": b.height,
                        "url": base + b.file} for b in self.blocks],
            "dropdowns": [d.summary((values or {}).get(d.setting))
                          for d in self.dropdowns],
            "greeting": self.greeting,
            "suggestions": list(self.suggestions),
            "placeholder": self.placeholder,
            "status": self.status is not None,
        }


def _label(value: Any, where: str, most: int = LABEL_CHARS) -> str:
    text = " ".join(_text(value, where, required=True).split())
    if len(text) > most:
        raise ExtensionError(f"{where} is longer than {most} characters")
    return text


def _flag(value: Any, where: str) -> bool:
    if not isinstance(value, bool):
        raise ExtensionError(f"{where} has to be true or false")
    return value


def _id(value: Any, where: str) -> str:
    found = _text(value, where, required=True)
    if not ID_RE.match(found):
        raise ExtensionError(
            f"{where}: {found!r} is not an id (lowercase letters, digits, "
            "- and _)")
    return found


def _size(value: Any, where: str, low: int, high: int,
          default: int) -> int:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int) or \
            not low <= value <= high:
        raise ExtensionError(f"{where} has to be {low} to {high} pixels")
    return value


def _web_file(web: Optional[Path], value: Any, where: str,
              kinds: tuple[str, ...]) -> str:
    if web is None:
        raise ExtensionError(f'{where} needs "web", the folder it is in')
    name = _text(value, where, required=True)
    path = _inside(web, name, where)
    if path.suffix.lower() not in kinds:
        raise ExtensionError(f"{where}: {name} is not a {'/'.join(kinds)}")
    if not path.is_file():
        raise ExtensionError(f"{where}: there is no {name} in the web folder")
    return path.relative_to(web.resolve()).as_posix()


def _button(entry: Any, root: Path, index: int,
            commands: set[str]) -> Button:
    where = f'"ui" buttons[{index}]'
    if not isinstance(entry, dict):
        raise ExtensionError(f"{where} has to be an object")
    places = entry.get("where", ["composer"])
    if isinstance(places, str):
        places = [places]
    if not isinstance(places, list) or not places or not all(
            p in PLACES for p in places):
        raise ExtensionError(
            f'{where}: "where" has to list some of {", ".join(PLACES)}')
    key = _text(entry.get("key"), f"{where} key").lower()
    if key and (not KEY_RE.match(key) or key in TAKEN_KEYS):
        raise ExtensionError(
            f"{where}: key {key!r} has to be c- or m- with a letter, and "
            "not one Flash uses")
    if "terminal" in places and not key:
        raise ExtensionError(f'{where}: a "terminal" button needs a "key"')
    shortcut = _text(entry.get("shortcut"), f"{where} shortcut").lower()
    shortcut = shortcut.replace(" ", "").replace("cmd", "meta")
    if shortcut and (not SHORTCUT_RE.match(shortcut)
                     or shortcut in TAKEN_SHORTCUTS):
        raise ExtensionError(
            f"{where}: shortcut {shortcut!r} has to be modifiers and a key, "
            'such as "alt+shift+w", and not one Flash uses')
    does = [k for k in ("prompt", "command", "run") if entry.get(k)]
    if len(does) != 1:
        raise ExtensionError(
            f'{where} needs one of "prompt", "command" or "run"')
    command = _text(entry.get("command"), f"{where} command").lstrip("/")
    if command and command not in commands:
        raise ExtensionError(f"{where}: there is no command /{command}")
    return Button(
        id=_id(entry.get("id"), f"{where} id"),
        label=_label(entry.get("label"), f"{where} label"),
        where=tuple(dict.fromkeys(places)),
        icon=_text(entry.get("icon"), f"{where} icon")[:24],
        key=key,
        prompt=_text(entry.get("prompt"), f"{where} prompt")[:4000],
        command=command,
        run=_argv(entry["run"], root, where) if entry.get("run") else [],
        timeout=_timeout(entry.get("timeout"), where)
        if entry.get("timeout") is not None else BUTTON_TIMEOUT,
        shortcut=shortcut,
    )


def _widgets(entry: Any, web: Optional[Path]) -> list[Widget]:
    if not isinstance(entry, list) or len(entry) > MOST_WIDGETS:
        raise ExtensionError(
            f'"ui" widgets has to be a list of up to {MOST_WIDGETS}')
    found = []
    for index, item in enumerate(entry):
        where = f'"ui" widgets[{index}]'
        if not isinstance(item, dict):
            raise ExtensionError(f"{where} has to be an object")
        found.append(Widget(
            id=_id(item.get("id"), f"{where} id"),
            label=_label(item.get("label"), f"{where} label"),
            file=_web_file(web, item.get("file"), f"{where} file",
                           (".html",)),
            height=_size(item.get("height"), f"{where} height", 60, 480,
                         160),
        ))
    return found


def _docks(entry: Any, web: Optional[Path]) -> list[Dock]:
    if not isinstance(entry, list) or len(entry) > MOST_DOCKS:
        raise ExtensionError(
            f'"ui" docks has to be a list of up to {MOST_DOCKS}')
    found = []
    for index, item in enumerate(entry):
        where = f'"ui" docks[{index}]'
        if not isinstance(item, dict):
            raise ExtensionError(f"{where} has to be an object")
        found.append(Dock(
            id=_id(item.get("id"), f"{where} id"),
            label=_label(item.get("label"), f"{where} label"),
            file=_web_file(web, item.get("file"), f"{where} file",
                           (".html",)),
            icon=_text(item.get("icon"), f"{where} icon")[:24],
            width=_size(item.get("width"), f"{where} width", 260, 720,
                        360),
        ))
    return found


def _blocks(entry: Any, web: Optional[Path]) -> list[Block]:
    if not isinstance(entry, list) or len(entry) > MOST_BLOCKS:
        raise ExtensionError(
            f'"ui" blocks has to be a list of up to {MOST_BLOCKS}')
    found = []
    for index, item in enumerate(entry):
        where = f'"ui" blocks[{index}]'
        if not isinstance(item, dict):
            raise ExtensionError(f"{where} has to be an object")
        lang = _text(item.get("lang"), f"{where} lang",
                     required=True).lower()
        if not LANG_RE.match(lang) or lang in RESERVED_LANGS:
            raise ExtensionError(
                f"{where}: {lang!r} can't be a block's language: it has to "
                "be lowercase letters, digits and -, and not one the page "
                "draws itself or people write code in")
        about = " ".join(_text(item.get("about"), f"{where} about").split())
        if len(about) > ABOUT_CHARS:
            raise ExtensionError(
                f"{where} about is longer than {ABOUT_CHARS} characters")
        found.append(Block(
            lang=lang,
            file=_web_file(web, item.get("file"), f"{where} file",
                           (".html",)),
            about=about,
            height=_size(item.get("height"), f"{where} height", 60, 900,
                         240),
        ))
    return found


def _choices(value: Any, options: list[str], where: str,
             most: int) -> dict[str, str]:
    """A dropdown's "labels" or "about": a few words for some of its
    choices, by the choice."""

    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ExtensionError(f"{where} has to be an object, by choice")
    found = {}
    for key, text in value.items():
        if key not in options:
            raise ExtensionError(
                f"{where}: {key!r} is not one of the setting's options")
        found[key] = _label(text, f"{where}[{key!r}]", most)
    return found


def _dropdowns(entry: Any, settings: list) -> list[Dropdown]:
    if not isinstance(entry, list) or len(entry) > MOST_DROPDOWNS:
        raise ExtensionError(
            f'"ui" dropdowns has to be a list of up to {MOST_DROPDOWNS}')
    found = []
    for index, item in enumerate(entry):
        where = f'"ui" dropdowns[{index}]'
        if not isinstance(item, dict):
            raise ExtensionError(f"{where} has to be an object")
        key = _text(item.get("setting"), f"{where} setting", required=True)
        setting = next((s for s in settings if s.id == key), None)
        if setting is None or setting.type != "select":
            raise ExtensionError(
                f'{where}: "setting" has to be one of the extension\'s own '
                f'"select" settings, and {key!r} is not')
        options = list(setting.options)
        style = _text(item.get("style"), f"{where} style") or "list"
        if style not in DROPDOWN_STYLES:
            raise ExtensionError(
                f'{where}: "style" is {" or ".join(DROPDOWN_STYLES)}')
        apart = item.get("apart", [])
        if isinstance(apart, str):
            apart = [apart]
        if not isinstance(apart, list) or any(a not in options for a in apart):
            raise ExtensionError(
                f'{where}: "apart" has to list some of the setting\'s '
                "options")
        if apart and style != "slider":
            raise ExtensionError(f'{where}: only a slider keeps choices '
                                 '"apart"')
        apart = list(dict.fromkeys(apart))
        low, high = SLIDER_STOPS
        stops = len(options) - len(apart)
        if style == "slider" and not low <= stops <= high:
            raise ExtensionError(
                f"{where}: a slider has {low} to {high} stops, and "
                f"{key!r} leaves {stops}")
        when_model = item.get("when_model", "")
        if not isinstance(when_model, str) or len(when_model) > 80:
            raise ExtensionError(
                f'{where}: "when_model" has to be the start of a model '
                'name, like "@claude/"')
        found.append(Dropdown(
            setting=key,
            label=_label(item.get("label") or setting.label,
                         f"{where} label"),
            options=options,
            icon=_text(item.get("icon"), f"{where} icon")[:24],
            style=style,
            when_model=when_model.strip(),
            labels=_choices(item.get("labels"), options, f"{where} labels",
                            CHOICE_CHARS),
            about=_choices(item.get("about"), options, f"{where} about",
                           CHOICE_ABOUT_CHARS),
            apart=apart,
            help=setting.help,
        ))
    return found


def parse(entry: Any, root: Path, commands: set[str],
          settings: Optional[list] = None) -> UI:
    """The "ui" of the extension at ROOT, whose commands are COMMANDS and
    settings SETTINGS."""

    if not isinstance(entry, dict):
        raise ExtensionError('"ui" has to be an object')
    ui = UI()
    if entry.get("web") is not None:
        folder = _text(entry["web"], '"ui" web', required=True)
        ui.web = _inside(root, folder, '"ui" web')
        if not ui.web.is_dir():
            raise ExtensionError(f'"ui" web: {folder} is not a folder')
    if entry.get("css") is not None:
        ui.css = _web_file(ui.web, entry["css"], '"ui" css', (".css",))
    if entry.get("script") is not None:
        ui.script = _web_file(ui.web, entry["script"], '"ui" script',
                              (".js",))
    panels = entry.get("panels", [])
    if not isinstance(panels, list) or len(panels) > MOST_PANELS:
        raise ExtensionError(
            f'"ui" panels has to be a list of up to {MOST_PANELS}')
    for index, panel in enumerate(panels):
        where = f'"ui" panels[{index}]'
        if not isinstance(panel, dict):
            raise ExtensionError(f"{where} has to be an object")
        ui.panels.append(Panel(
            id=_id(panel.get("id"), f"{where} id"),
            label=_label(panel.get("label"), f"{where} label"),
            file=_web_file(ui.web, panel.get("file"), f"{where} file",
                           (".html",)),
            icon=_text(panel.get("icon"), f"{where} icon")[:24],
            close=_flag(panel.get("close", True), f"{where} close"),
            sidebar=_flag(panel.get("sidebar", True), f"{where} sidebar"),
        ))
    buttons = entry.get("buttons", [])
    if not isinstance(buttons, list) or len(buttons) > MOST_BUTTONS:
        raise ExtensionError(
            f'"ui" buttons has to be a list of up to {MOST_BUTTONS}')
    ui.buttons = [_button(b, root, i, commands)
                  for i, b in enumerate(buttons)]
    ui.widgets = _widgets(entry.get("widgets", []), ui.web)
    ui.docks = _docks(entry.get("docks", []), ui.web)
    ui.blocks = _blocks(entry.get("blocks", []), ui.web)
    ui.dropdowns = _dropdowns(entry.get("dropdowns", []), settings or [])
    for what, names in (("panel", [p.id for p in ui.panels]),
                        ("button", [b.id for b in ui.buttons]),
                        ("key", [b.key for b in ui.buttons if b.key]),
                        ("shortcut", [b.shortcut for b in ui.buttons
                                      if b.shortcut]),
                        ("widget", [w.id for w in ui.widgets]),
                        ("dock", [d.id for d in ui.docks]),
                        ("block", [b.lang for b in ui.blocks]),
                        ("dropdown", [d.setting for d in ui.dropdowns])):
        if len(names) != len(set(names)):
            raise ExtensionError(f'"ui": a {what} is declared twice')
    if entry.get("status") is not None:
        status = entry["status"]
        if not isinstance(status, dict):
            raise ExtensionError('"ui" status has to be an object')
        every = status.get("every", STATUS_EVERY)
        if isinstance(every, bool) or not isinstance(every, int) or \
                not MIN_STATUS_EVERY <= every <= 3600:
            raise ExtensionError(
                f'"ui" status: "every" has to be {MIN_STATUS_EVERY} to '
                "3600 seconds")
        when_model = status.get("when_model", "")
        if not isinstance(when_model, str) or len(when_model) > 80:
            raise ExtensionError(
                '"ui" status: "when_model" has to be the start of a model '
                'name, like "@claude/"')
        ui.status = Status(
            run=_argv(status.get("run"), root, '"ui" status'), every=every,
            when_model=when_model.strip(),
            timeout=min(_timeout(status.get("timeout"), '"ui" status'),
                        STATUS_TIMEOUT) if status.get("timeout") is not None
            else STATUS_TIMEOUT,
        )
    if entry.get("greeting") is not None:
        ui.greeting = _label(entry["greeting"], '"ui" greeting',
                             GREETING_CHARS)
    suggestions = entry.get("suggestions", [])
    if not isinstance(suggestions, list) or \
            len(suggestions) > MOST_SUGGESTIONS:
        raise ExtensionError(
            f'"ui" suggestions has to be a list of up to {MOST_SUGGESTIONS}')
    ui.suggestions = [_label(s, f'"ui" suggestions[{i}]', SUGGESTION_CHARS)
                      for i, s in enumerate(suggestions)]
    if entry.get("placeholder") is not None:
        ui.placeholder = _label(entry["placeholder"], '"ui" placeholder',
                                GREETING_CHARS)
    if entry.get("banner") is not None:
        from .extensions import _file_text

        banner = _file_text(root, entry["banner"], '"ui" banner')
        lines = banner.splitlines()
        if len(banner) > BANNER_CHARS or len(lines) > BANNER_LINES:
            raise ExtensionError(
                f'"ui" banner: at most {BANNER_LINES} lines and '
                f"{BANNER_CHARS} characters")
        ui.banner = banner
    if not (ui.css or ui.script or ui.panels or ui.buttons or ui.status
            or ui.greeting or ui.suggestions or ui.placeholder
            or ui.banner or ui.widgets or ui.docks or ui.blocks
            or ui.dropdowns):
        raise ExtensionError('"ui" changes nothing')
    return ui


# --- What the installed extensions change --------------------------------


def with_ui() -> list:
    from . import extensions

    return [e for e in extensions.installed() if e.ui is not None]


def web_file(name: str, path: str) -> Optional[tuple[bytes, str]]:
    """A file from extension NAME's web folder, and its type; None for
    anything else: no climbing out, and only the kinds a page uses."""

    from . import extensions

    ext = extensions.find(name)
    if ext is None or ext.ui is None or ext.ui.web is None:
        return None
    try:
        found = _inside(ext.ui.web, path, "web")
    except ExtensionError:
        return None
    suffix = found.suffix.lower()
    if suffix not in WEB_FILES or not found.is_file():
        return None
    kinds = {".css": "text/css", ".js": "text/javascript",
             ".html": "text/html", ".svg": "image/svg+xml",
             ".png": "image/png", ".jpg": "image/jpeg",
             ".jpeg": "image/jpeg", ".gif": "image/gif",
             ".webp": "image/webp", ".woff2": "font/woff2",
             ".woff": "font/woff", ".json": "application/json"}
    kind = kinds[suffix]
    if kind.startswith("text/") or kind == "application/json":
        kind += "; charset=utf-8"
    return found.read_bytes(), kind


def greeting() -> str:
    """The newest extension's greeting, for a new chat, or ""."""

    return next((e.ui.greeting for e in reversed(with_ui())
                 if e.ui.greeting), "")


def suggestions() -> list[str]:
    found: list[str] = []
    for ext in with_ui():
        found += ext.ui.suggestions
    return found


def placeholder() -> str:
    return next((e.ui.placeholder for e in reversed(with_ui())
                 if e.ui.placeholder), "")


def banners() -> list[tuple[str, str]]:
    return [(e.name, e.ui.banner) for e in with_ui() if e.ui.banner]


def block_prompt() -> str:
    """The blocks the installed extensions draw, for the system prompt:
    a ```lang fence of one shows in the reply as the extension's own
    card. "" with none."""

    lines = [f"- ```{b.lang} (from {e.name}): {b.about or 'its own card'}"
             for e in with_ui() for b in e.ui.blocks]
    if not lines:
        return ""
    return ("=== Blocks extensions draw ===\n"
            "In a reply, a fenced block in one of these languages shows as "
            "that extension's card instead of code. Use one when it shows "
            "the answer better than words:\n" + "\n".join(lines))


def dropdowns(model: Optional[str] = None) -> list[tuple[Any, Dropdown]]:
    """Every extension's dropdowns, with the extension; given MODEL, only
    those meant for it."""

    return [(e, d) for e in with_ui() for d in e.ui.dropdowns
            if model is None or model_matches(d.when_model, model)]


def dropdown_words(model: str) -> list[str]:
    """The dropdowns meant for MODEL as the terminal's status line says
    them: "Effort: High"."""

    from . import extensions

    words = []
    for ext, drop in dropdowns(model):
        value = extensions.settings_values(ext).get(drop.setting)
        if value in drop.options:
            words.append(f"{drop.label}: {drop.labels.get(value, value)}")
    return words


def blocks_taken() -> dict[str, str]:
    """Each block's language, and the extension that draws it."""

    return {b.lang: e.name for e in with_ui() for b in e.ui.blocks}


def terminal_buttons() -> list[tuple[Any, Button]]:
    return [(e, b) for e in with_ui() for b in e.ui.buttons
            if "terminal" in b.where and b.key]


def find_button(name: str, button_id: str) -> Optional[tuple[Any, Button]]:
    from . import extensions

    ext = extensions.find(name)
    if ext is None or ext.ui is None:
        return None
    found = next((b for b in ext.ui.buttons if b.id == button_id), None)
    return (ext, found) if found else None


def expand(button: Button, text: str) -> str:
    """A prompt button's message, with TEXT where it says $TEXT (or after
    it, when it does not say)."""

    if TEXT in button.prompt:
        return button.prompt.replace(TEXT, text).strip()
    return f"{button.prompt}\n\n{text}".strip() if text else button.prompt


def press(ext: Any, button: Button, text: str = "", chat: str = "",
          file: str = "", choice: str = "") -> dict:
    """Run a "run" button's program, with {button, text, chat} as JSON on
    stdin, and "file", the path of the model it was pressed on, from a
    3D model's bar. What it prints is what it says: plain text to show,
    or JSON with "say" (to show), "insert" (into the box) or "send" (as
    a message), or "choose" to ask the user to pick one first:
    {"title", "text", "label", "button", "options": [{"value", "label"}]}.
    The program then runs again with the value picked as "choice"."""

    given = {"button": button.id, "text": text, "chat": chat}
    if file:
        given["file"] = file
    if choice:
        given["choice"] = choice

    from . import extensions

    try:
        done = subprocess.run(  # nosec B603  (its own program, no shell)
            extensions.argv(ext, button.run),
            input=json.dumps(given),
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=button.timeout,
            cwd=ext.path, env=extensions.environment(ext, chat), check=False,
        )
    except subprocess.TimeoutExpired:
        return {"say": f"{button.label} took longer than "
                       f"{button.timeout} seconds."}
    except OSError as exc:
        return {"say": f"{button.label} could not run: {exc}"}
    out = done.stdout.strip()
    if done.returncode != 0 and not out:
        out = done.stderr.strip()[-500:] or f"{button.label} failed."
    try:
        said = json.loads(out)
    except ValueError:
        said = None
    if isinstance(said, dict) and isinstance(said.get("choose"), dict):
        ask = said["choose"]
        options = [
            {"value": str(o.get("value", "")),
             "label": str(o.get("label") or o.get("value", ""))}
            for o in ask.get("options") or [] if isinstance(o, dict)
        ]
        if options:
            return {"choose": {
                **{k: str(ask[k]) for k in ("title", "text", "label",
                                            "button") if ask.get(k)},
                "options": options,
            }}
    if isinstance(said, dict) and any(
            k in said for k in ("say", "insert", "send", "dock", "open")):
        out = {k: str(said[k]) for k in ("say", "insert", "send")
               if said.get(k)}
        # one of its own docks to open beside the chat, with a query for
        # its page; or a web address to open in a new tab
        docks = {d.id for d in getattr(ext.ui, "docks", []) or []}
        if str(said.get("dock") or "") in docks:
            out["dock"] = f"{ext.name}/{said['dock']}"
            if said.get("query"):
                out["query"] = str(said["query"])[:2000]
        link = str(said.get("open") or "")
        if re.match(r"^https?://", link):
            out["open"] = link[:2000]
        return out
    return {"say": out[:8000]} if out else {}


def pressed(name: str, button_id: str, text: str = "",
            chat: str = "", file: str = "", choice: str = "") -> dict:
    """What a button does, for whoever pressed it: {"send": message} to
    send, {"insert": text} for the box, {"say": text} to show, or
    {"choose": ...} for a pick first. FILE: the model's path, pressed in
    a 3D model's bar; a prompt or a command gets it as its text. CHOICE:
    what the user picked, for a "run" button that asked."""

    import shlex

    from . import extensions

    found = find_button(name, button_id)
    if found is None:
        return {"say": "That button is gone."}
    ext, button = found
    if button.run:
        return press(ext, button, text, chat, file, choice)
    text = text or file
    if button.prompt:
        return {"send": expand(button, text)}
    command = next((c for c in ext.commands if c.name == button.command),
                   None)
    if command is None:
        return {"say": f"/{button.command} is gone."}
    if command.prompt is not None:
        return {"send": extensions.expand_prompt(command, text)}
    try:
        words = shlex.split(text) if text else []
    except ValueError:
        words = text.split()
    try:
        done = subprocess.run(  # nosec B603  (its own program, no shell)
            extensions.argv(ext, command.run or []) + words,
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=command.timeout,
            cwd=ext.path, env=extensions.environment(ext), check=False,
        )
    except subprocess.TimeoutExpired:
        return {"say": f"/{command.name} took longer than "
                       f"{command.timeout} seconds."}
    except OSError as exc:
        return {"say": f"/{command.name} could not run: {exc}"}
    out = (done.stdout.strip() or done.stderr.strip())[-8000:]
    return {"say": out or f"/{command.name} said nothing."}


# --- Status lines ---------------------------------------------------------

_status: dict[str, tuple[float, str]] = {}
_status_lock = threading.Lock()
_running: set[str] = set()


def _refresh(ext: Any) -> None:
    from . import extensions

    try:
        done = subprocess.run(  # nosec B603  (its own program, no shell)
            extensions.argv(ext, ext.ui.status.run), capture_output=True,
            text=True, encoding="utf-8", errors="replace",
            timeout=ext.ui.status.timeout, cwd=ext.path,
            env=extensions.environment(ext), check=False,
        )
        line = next((ln.strip() for ln in done.stdout.splitlines()
                     if ln.strip()), "")
    except (OSError, subprocess.TimeoutExpired):
        line = ""
    with _status_lock:
        _status[ext.name] = (time.time(), line[:STATUS_CHARS])
        _running.discard(ext.name)


def status_model(name: str) -> str:
    """The start of the model names extension NAME's status line is for,
    or "" when it is for every model."""

    for ext in with_ui():
        if ext.name == name and ext.ui.status is not None:
            return ext.ui.status.when_model
    return ""


def model_matches(when_model: str, model: str) -> bool:
    from . import modelaccounts  # deferred: it reads the extensions

    return not when_model or modelaccounts.plain(model).lower().startswith(
        when_model.lower())


def status_lines(wait: bool = False,
                 model: Optional[str] = None) -> list[tuple[str, str]]:
    """Each extension's status line, as last read: one older than its
    "every" is read again on a thread of its own (or here, with WAIT),
    so nothing that asks waits on a slow program. Given MODEL, a line
    meant only for other models is left out, and not read again."""

    now = time.time()
    found = []
    for ext in with_ui():
        if ext.ui.status is None:
            continue
        if model is not None and not model_matches(
                ext.ui.status.when_model, model):
            continue
        with _status_lock:
            at, line = _status.get(ext.name, (0.0, ""))
            due = now - at >= ext.ui.status.every and \
                ext.name not in _running
            if due:
                _running.add(ext.name)
        if due:
            if wait:
                _refresh(ext)
                line = _status[ext.name][1]
            else:
                threading.Thread(target=_refresh, args=(ext,),
                                 daemon=True).start()
        if line:
            found.append((ext.name, line))
    return found


def forget_status() -> None:
    with _status_lock:
        _status.clear()
        _running.clear()
