"""Every page of the web Settings panel, described once.

The page draws its Settings from Flash's own store through its commands
(`web.command`); this module names the same settings, in the same pages
and sections, with how to read each one and how to change it through
those same commands. `/settings` in the terminal draws from it
(settings_view), so a setting has one home and one way to change it,
whichever side changes it.

The look, the model picker's layout and the like, once kept in each
browser, are kept by Flash now (page_prefs) and change here too. What
only a browser can do (its notification permission, recording from its
microphone) is listed, marked as done in the page, so nothing in the
page is missing here without a word.

Where the commands run: in the web server this terminal started, if it
did; else in the web server running on this computer, over its own API,
so the page sees the change at once; else in a quiet session of Flash's
own, which writes the same files the page reads.
"""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

# What each kind of setting is: a switch is on or off; a choice is one of
# its choices; a number is within LOW and HIGH; text and secret are typed
# (a secret is never shown); an action is a button; a form asks for its
# fields, then runs; info only shows; browser is done in the page.
KINDS = ("switch", "choice", "number", "text", "secret", "action", "form",
         "info", "browser")

ON_WORDS = ("on", "yes", "true", "1", "y")
OFF_WORDS = ("off", "no", "false", "0", "n")


class SettingError(ValueError):
    """A setting that can't be read or changed as asked."""


# --------------------------------------------------------------- transports


class _Here:
    """Commands run in this process, on a Session: the web server's, if
    this terminal started one, else a quiet one made for Settings."""

    def __init__(self, session: Any, served: bool) -> None:
        self.session = session
        # Whether the page's own server is here: some settings (the
        # network, the tunnel, signed-in browsers) live only in one.
        self.served = served

    def run(self, body: dict) -> dict:
        from . import web

        return web.command(self.session, body) or {}

    def status(self) -> dict:
        return self.session.state(lite=True)["status"]


class _Remote:
    """Commands sent to the web server running on this computer, as the
    page sends them, so the page and every other browser see the change."""

    served = True

    def __init__(self, url: str) -> None:
        from urllib.parse import parse_qs, urlparse

        where = urlparse(url)
        self.base = f"{where.scheme}://{where.netloc}"
        self.token = (parse_qs(where.query).get("token") or [""])[0]

    def _ask(self, path: str, body: Optional[dict] = None) -> dict:
        import urllib.error
        import urllib.request

        headers = {"X-Flash-Token": self.token}
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body).encode()
        ask = urllib.request.Request(self.base + path, data, headers)
        try:
            with urllib.request.urlopen(  # nosec B310 -- this computer's own Flash
                    ask, timeout=60) as answer:
                said = json.loads(answer.read() or b"{}")
        except urllib.error.HTTPError as exc:
            try:
                said = json.loads(exc.read() or b"{}")
            except ValueError:
                said = {}
            raise SettingError(str(said.get("error") or exc.reason)) \
                from None
        except (OSError, ValueError) as exc:
            raise SettingError(
                f"Flash's web page didn't answer ({exc}).") from None
        if isinstance(said, dict) and said.get("error"):
            raise SettingError(str(said["error"]))
        return said if isinstance(said, dict) else {}

    def run(self, body: dict) -> dict:
        said = self._ask("/api/command", body)
        # The server wrote the store; this process reads it again so the
        # terminal goes by the same values.
        from . import ai

        ai.refresh_config()
        return said

    def status(self) -> dict:
        return self._ask("/api/state?lite=1").get("status") or {}


def _transport():
    from . import web

    server = web.running_background()
    if server is not None:
        return _Here(server.session, True)
    url = web.running_url()
    if url:
        return _Remote(url)
    return _Here(web.Session(watch=False), False)


class Panel:
    """Reads and changes settings through Flash's commands, keeping what
    it read until something changes."""

    def __init__(self, transport: Any = None) -> None:
        self._transport = transport
        self._lock = threading.RLock()
        self._info: Optional[dict] = None
        self._reads: dict[str, dict] = {}

    @property
    def transport(self):
        with self._lock:
            if self._transport is None:
                self._transport = _transport()
            return self._transport

    @property
    def served(self) -> bool:
        """Whether Flash's web server is the one being changed."""

        return bool(getattr(self.transport, "served", False))

    @property
    def where(self) -> str:
        if isinstance(self.transport, _Remote):
            return "the Flash web page running on this computer"
        return "Flash's web server" if self.served else "Flash's settings"

    @property
    def info(self) -> dict:
        with self._lock:
            if self._info is None:
                try:
                    self._info = self.transport.status() or {}
                except ValueError as exc:
                    raise SettingError(str(exc)) from None
            return self._info

    def read(self, name: str, arg: str = "", **extra: Any) -> dict:
        """A command that only reads, kept until the next change."""

        key = json.dumps([name, arg, extra], sort_keys=True, default=str)
        with self._lock:
            if key not in self._reads:
                self._reads[key] = self._call(name, arg, extra)
            return self._reads[key]

    def run(self, name: str, arg: str = "", **extra: Any) -> dict:
        """A command that changes something; what was read is read again."""

        try:
            return self._call(name, arg, extra)
        finally:
            self.forget()

    def forget(self) -> None:
        with self._lock:
            self._info = None
            self._reads.clear()

    def _call(self, name: str, arg: str, extra: dict) -> dict:
        try:
            return self.transport.run({"name": name, "arg": arg, **extra})
        except SettingError:
            raise
        except ValueError as exc:
            raise SettingError(str(exc)) from None


# -------------------------------------------------------------- description


Value = Any
Reader = Callable[[Panel], Value]
Writer = Callable[[Panel, Value], Any]
Choices = Callable[[Panel], list[tuple[str, str]]]


def _always(_: Panel) -> bool:
    return True


@dataclass
class Field:
    """One box of a form."""

    name: str
    label: str
    secret: bool = False
    required: bool = True


@dataclass
class Setting:
    id: str
    label: str
    about: str = ""
    kind: str = "switch"
    read: Optional[Reader] = None
    write: Optional[Writer] = None
    choices: Any = ()
    low: float = 0
    high: float = 0
    step: float = 1
    # Shown only when this says so (a setting that follows another).
    shown: Callable[[Panel], bool] = _always
    # Asked before it is changed: a yes or no.
    confirm: str = ""
    fields: tuple[Field, ...] = ()
    # Several lines of text, edited in the terminal's editor.
    lines: bool = False
    # Shown greyed with this note when it can't be changed from here now.
    locked: Callable[[Panel], str] = lambda _: ""

    def value(self, panel: Panel) -> Value:
        if self.read is None:
            return None
        return self.read(panel)

    def options(self, panel: Panel) -> list[tuple[str, str]]:
        found = self.choices(panel) if callable(self.choices) \
            else list(self.choices)
        return [(str(v), str(label)) for v, label in found]

    def shows(self, panel: Panel) -> str:
        """The value as a few words."""

        if self.kind in ("action", "form"):
            return ""
        if self.kind == "browser":
            return "done in the page"
        value = self.value(panel)
        if self.kind == "switch":
            return "on" if value else "off"
        if self.kind == "secret":
            return "set" if value else "not set"
        if self.kind == "choice":
            for v, label in self.options(panel):
                if v == str(value):
                    return label
            return str(value or "none")
        if self.kind == "number":
            return _number_words(value)
        text = str(value if value is not None else "")
        return " ".join(text.split()) or "(empty)"

    def change(self, panel: Panel, value: Value) -> Any:
        """Set it to VALUE, already the right type (see parse)."""

        note = self.locked(panel)
        if note:
            raise SettingError(note)
        if self.write is None:
            raise SettingError(f"{self.label} can't be changed from here.")
        return self.write(panel, value)

    def parse(self, panel: Panel, words: str) -> Value:
        """WORDS typed for this setting as the value it takes."""

        words = words.strip()
        if self.kind == "switch":
            lowered = words.lower()
            if lowered in ON_WORDS:
                return True
            if lowered in OFF_WORDS:
                return False
            if lowered in ("", "toggle", "flip"):
                return not self.value(panel)
            raise SettingError(f"{self.label} is on or off.")
        if self.kind == "choice":
            options = self.options(panel)
            lowered = words.lower()
            for v, label in options:
                if lowered in (v.lower(), label.lower()):
                    return v
            for v, label in options:
                if label.lower().startswith(lowered) and lowered:
                    return v
            said = ", ".join(v for v, _ in options) or "nothing yet"
            raise SettingError(f"{self.label} is one of: {said}.")
        if self.kind == "number":
            try:
                number = float(words)
            except ValueError:
                raise SettingError(f"{self.label} takes a number.") from None
            if self.high > self.low and not self.low <= number <= self.high:
                raise SettingError(
                    f"{self.label} is from {_number_words(self.low)} to "
                    f"{_number_words(self.high)}.")
            return int(number) if float(self.step).is_integer() \
                and number.is_integer() else number
        if self.kind in ("info", "browser"):
            raise SettingError(f"{self.label} can't be changed from here.")
        return words


@dataclass
class Section:
    title: str
    settings: list[Setting] = field(default_factory=list)
    about: str = ""
    # Rows that come and go with what's there (accounts, connectors...).
    rows: Optional[Callable[[Panel], list[Setting]]] = None
    shown: Callable[[Panel], bool] = _always

    def all(self, panel: Panel) -> list[Setting]:
        found = list(self.settings)
        if self.rows is not None:
            try:
                found += self.rows(panel)
            except SettingError as exc:
                found.append(_note(f"{_slug(self.title)}.problem",
                                   "Couldn't read these", str(exc)))
        return [s for s in found if _safe_shown(s, panel)]


@dataclass
class Page:
    id: str
    title: str
    sections: list[Section]


def _safe_shown(setting: Setting, panel: Panel) -> bool:
    try:
        return bool(setting.shown(panel))
    except SettingError:
        return True


def _number_words(value: Any) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value or "")
    return str(int(number)) if number.is_integer() else f"{number:g}"


def _slug(words: str) -> str:
    return "-".join("".join(c if c.isalnum() else " " for c in
                            words.lower()).split())


def _note(id: str, label: str, about: str = "") -> Setting:
    return Setting(id, label, about, kind="info", read=lambda _: about)


def _browser(id: str, label: str, about: str) -> Setting:
    return Setting(id, label, about, kind="browser")


# What the page once kept in each browser, now kept by Flash for every
# page and the terminal (flash/page_prefs.py).
def _prefs(panel: Panel) -> dict[str, str]:
    return panel.info.get("page_prefs") or {}


def _pref_read(key: str, default: str) -> Reader:
    def read(panel: Panel) -> Any:
        found = _prefs(panel).get(key)
        return default if found is None else found
    return read


def _pref_write(key: str) -> Callable[[Panel, Any], Any]:
    return lambda p, v: p.run("page-prefs", "set", key=key, value=str(v))


def _pref(id: str, label: str, about: str, key: str, default: str,
          choices: Any) -> Setting:
    return Setting(id, label, about, kind="choice", choices=choices,
                   read=_pref_read(key, default), write=_pref_write(key))


def _pref_switch(id: str, label: str, about: str, key: str, on: str,
                 off: str, default: bool = False) -> Setting:
    return Setting(
        id, label, about,
        read=lambda p: _prefs(p).get(key, on if default else off) == on,
        write=lambda p, v: p.run("page-prefs", "set", key=key,
                                 value=on if v else off))


def _look(panel: Panel) -> dict[str, Any]:
    from . import page_prefs

    try:
        given = json.loads(_prefs(panel).get("look") or "{}")
    except ValueError:
        given = {}
    return {**page_prefs.LOOK_DEFAULT,
            **(given if isinstance(given, dict) else {})}


def _set_look(panel: Panel, **change: Any) -> Any:
    return panel.run("page-prefs", "set", key="look",
                     value=json.dumps({**_look(panel), **change}))


def _look_part(id: str, label: str, about: str, part: str,
               choices: Any) -> Setting:
    return Setting(id, label, about, kind="choice", choices=choices,
                   read=lambda p: _look(p).get(part),
                   write=lambda p, v: _set_look(p, **{part: v}))


PALETTES = [("flash", "Flash"), ("ocean", "Ocean"), ("forest", "Forest"),
            ("grape", "Grape"), ("rose", "Rose"), ("sunset", "Sunset"),
            ("sunrise", "Sunrise"), ("midnight", "Midnight"),
            ("graphite", "Graphite"), ("contrast", "High contrast")]


def _palettes(panel: Panel) -> list[tuple[str, str]]:
    return PALETTES + [(str(t.get("id")), str(t.get("name") or t.get("id")))
                       for t in panel.info.get("themes") or []]


def _follow_scene(panel: Panel, on: bool) -> Any:
    look = _look(panel)
    if on:
        return _set_look(panel, syncScene=True,
                         beforeScene=look.get("palette") or "flash")
    return _set_look(panel, syncScene=False, beforeScene="",
                     palette=look.get("beforeScene") or look.get("palette")
                     or "flash")


def _model_accounts(panel: Panel) -> list[Setting]:
    """A choice for each service with more than one account."""

    rows = []
    for one in panel.read("model-account").get("groups") or []:
        group = str(one.get("group"))
        found = [(str(a["provider"]), str(a["label"]))
                 for a in one.get("accounts") or []]
        if not one.get("here"):
            found.append((str(one.get("default")),
                          f"{one.get('label')} (not connected)"))
        rows.append(Setting(
            f"general.model-account.{_slug(group)}", f"@{group}",
            "Used by every chat, spark and preset that doesn't name "
            "another account.", kind="choice",
            choices=[("", "No default"), *found],
            read=lambda p, g=group: next(
                (str(s.get("default") or "") for s in p.read(
                    "model-account").get("groups") or []
                 if s.get("group") == g), ""),
            write=lambda p, v, g=group: p.run("model-account", g,
                                              account=v)))
    return rows


def _hidden_read(panel: Panel) -> str:
    try:
        found = json.loads(_prefs(panel).get("hidden-models") or "[]")
    except ValueError:
        found = []
    return ", ".join(str(m) for m in found if isinstance(m, str))


def _hidden_write(panel: Panel, value: Any) -> Any:
    names = [n.strip() for n in str(value).replace("\n", ",").split(",")]
    return panel.run("page-prefs", "set", key="hidden-models",
                     value=json.dumps([n for n in names if n]))


def _onoff(on: Any) -> str:
    return "on" if on else "off"


def _key(key: str, default: Any = None) -> Reader:
    def read(panel: Panel) -> Any:
        found = panel.info.get(key)
        return default if found is None else found
    return read


def _switch(id: str, label: str, about: str, key: str, command: str,
            default: bool = False, **more: Any) -> Setting:
    """A switch read from the page's status and set with on or off."""

    return Setting(
        id, label, about, read=_key(key, default),
        write=lambda p, on: p.run(command, _onoff(on)), **more)


def _read_switch(id: str, label: str, about: str, command: str,
                 key: str = "on", **more: Any) -> Setting:
    """A switch whose command, with nothing given, says how it stands."""

    return Setting(
        id, label, about,
        read=lambda p: bool(p.read(command).get(key)),
        write=lambda p, on: p.run(command, _onoff(on)), **more)


def _server_only(panel: Panel) -> str:
    if panel.served:
        return ""
    return "Only while Flash's web page is running (flash --web)."


def _words(items: Iterable[Any]) -> str:
    return ", ".join(str(i) for i in items if str(i).strip())


def _listed(words: str) -> list[str]:
    return [w.strip() for w in str(words or "").replace("\n", ",")
            .split(",") if w.strip()]


# ------------------------------------------------------------------ General


def _loaders(panel: Panel) -> list[tuple[str, str]]:
    return [(str(x.get("id")), str(x.get("name") or x.get("id")))
            for x in panel.info.get("loaders") or []]


def _music_outs(panel: Panel) -> list[tuple[str, str]]:
    found = panel.read("music-outputs").get("outputs") or []
    return [(str(o.get("id") or ""), str(o.get("label") or o.get("id")))
            for o in found]


def _jingles(panel: Panel) -> list[tuple[str, str]]:
    found = panel.read("jingles").get("jingles") or []
    out = []
    for j in found:
        title = str(j.get("title") or j.get("id"))
        if j.get("from") not in (None, "flash", "own"):
            title += f" (from @{j['from']})"
        out.append((str(j.get("id") or ""), title))
    return out


def _add_jingle(panel: Panel, form: dict) -> Any:
    import base64

    path = Path(os.path.expanduser(str(form.get("path") or "").strip()))
    if not path.is_file():
        raise SettingError(f"There's no file at {path}.")
    return panel.run("jingle-add", file=path.name,
                     data=base64.b64encode(path.read_bytes()).decode())


def _music_services(panel: Panel) -> list[tuple[str, str]]:
    from .music import NAMES

    return [("", "Automatic")] + list(NAMES.items())


def _scenes(panel: Panel) -> list[tuple[str, str]]:
    found = panel.read("backgrounds").get("scenes") or []
    return [("off", "None")] + [(str(s.get("name")),
                                 str(s.get("title") or s.get("name")))
                                for s in found]


def _computer_kinds(panel: Panel) -> list[Setting]:
    rows = []
    for kind in panel.info.get("computer_kinds") or []:
        name = str(kind.get("name"))
        rows.append(Setting(
            f"general.computer.{name}", str(kind.get("title") or name),
            str(kind.get("what") or ""),
            read=lambda p, n=name: n not in set(
                p.info.get("computer_off") or []),
            write=lambda p, on, n=name: p.run("computer-setting",
                                              f"{_onoff(on)} {n}"),
            shown=lambda p: bool(p.info.get("computer"))))
    return rows


def _tool_removals(name: str, title: str, tool: dict) -> list[Setting]:
    """Taking a tool away: with what it keeps left here, where it can be,
    and with that deleted too. Each asks first."""

    data = str(tool.get("data") or "data")
    rows = []
    if tool.get("keeps", True):
        rows.append(Setting(
            f"general.tools.{name}.remove", f"Remove {title}",
            f"Its {data} stay.", kind="action",
            write=lambda p, _v: p.run("install-tool", f"{name} remove",
                                      sure=True),
            confirm=f"Remove {title} from this computer? Its {data} stay."))
    rows.append(Setting(
        f"general.tools.{name}.remove-all", f"Remove {title} and its {data}",
        kind="action",
        write=lambda p, _v: p.run("install-tool", f"{name} remove",
                                  sure=True, data=True),
        confirm=f"Remove {title} and delete its {data}, for good?"))
    return rows


def _tools(panel: Panel) -> list[Setting]:
    rows = []
    for tool in panel.read("tools").get("tools") or []:
        name = str(tool.get("tool"))
        title = str(tool.get("name") or name)
        state = (f"{title} {tool.get('version') or ''}".strip()
                 if tool.get("installed") else f"{title} isn't installed.")
        rows.append(_note(f"general.tools.{name}", title, state))
        for action in tool.get("can") or []:
            if action == "remove":
                rows += _tool_removals(name, title, tool)
                continue
            if action == "install" and tool.get("installed"):
                continue
            if action == "upgrade" and not tool.get("installed"):
                continue
            rows.append(Setting(
                f"general.tools.{name}.{action}",
                f"{action.capitalize()} {title}",
                kind="action",
                write=lambda p, _v, n=name, a=action: p.run(
                    "install-tool", f"{n} {a}"),
                confirm=f"{action.capitalize()} {title} on this computer?"))
    return rows


def _apple_apps(panel: Panel) -> list[Setting]:
    here = panel.read("apple-apps")
    rows = [Setting(
        "general.apple-prefix", "Bundle IDs start with",
        "The start of a new app's bundle ID, like com.yourname. The app's "
        "own name goes after it.", kind="text",
        read=lambda p: p.read("apple-apps").get("prefix") or "",
        write=lambda p, v: p.run("apple-apps", "prefix",
                                 value=str(v).strip()))]
    if len(here.get("teams") or []) > 1:
        rows.append(Setting(
            "general.apple-team", "Signed by",
            "The account that puts apps on your own iPhone.", kind="choice",
            choices=[(t["id"], t["name"] or t["id"])
                     for t in here["teams"]],
            read=lambda p: p.read("apple-apps").get("team") or "",
            write=lambda p, v: p.run("apple-apps", "team", value=v)))
    return rows


def _sign_in(panel: Panel) -> list[Setting]:
    rows = []
    for source in panel.read("sign-in-sources").get("sources") or []:
        key = str(source.get("key"))
        rows.append(Setting(
            f"general.sign-in.{key}", str(source.get("name") or key),
            str(source.get("note") or ""),
            read=lambda p, k=key: any(
                s.get("key") == k and s.get("on")
                for s in p.read("sign-in-sources").get("sources") or []),
            write=lambda p, on, k=key: p.run("sign-in-set", source=k,
                                             on=bool(on))))
    return rows


def _spark_models(panel: Panel) -> list[tuple[str, str]]:
    said = panel.read("model")
    names = list(said.get("models") or [])
    chosen = str(said.get("spark_default") or "")
    if chosen and chosen not in names:
        names.insert(0, chosen)
    return [("flash", "Flash's model")] + [(n, n) for n in names]


def _notify_read(panel: Panel) -> str:
    said = panel.read("notify-limit")
    if not said.get("count"):
        return "off"
    return f"{said.get('count')}/{said.get('minutes')}"


def _voice(panel: Panel) -> dict:
    return panel.read("voice-models")


def _voice_choices(kind: str) -> Choices:
    def choices(panel: Panel) -> list[tuple[str, str]]:
        found = []
        for model in _voice(panel).get(kind) or []:
            label = str(model.get("label") or model.get("name"))
            if not model.get("installed") and not model.get("system"):
                label += " (downloads)"
            found.append((str(model.get("name")), label))
        return found
    return choices


def _voice_current(kind: str) -> Reader:
    def read(panel: Panel) -> str:
        for model in _voice(panel).get(kind) or []:
            if model.get("current"):
                return str(model.get("name"))
        return ""
    return read


def _voice_removals(panel: Panel) -> list[Setting]:
    rows = []
    for kind, title in (("listening", "listening"), ("speaking", "voice")):
        for model in _voice(panel).get(kind) or []:
            if not model.get("installed") or model.get("current") \
                    or model.get("system") or model.get("extension"):
                continue
            name = str(model.get("name"))
            rows.append(Setting(
                f"general.voice-models.remove.{kind}.{name}",
                f"Remove {name}", f"A downloaded {title} model.",
                kind="action",
                write=lambda p, _v, n=name, k=kind: p.run(
                    "voice-model-remove", n, kind=k),
                confirm=f"Remove {name} from this computer?"))
    return rows


def _streaming_choices(panel: Panel) -> list[tuple[str, str]]:
    found = []
    for model in _voice(panel).get("streaming") or []:
        label = str(model.get("label") or model.get("name"))
        if not model.get("installed"):
            label += " (downloads)"
        found.append((str(model.get("name")), label))
    return found


def _named_choices(key: str) -> Choices:
    def choices(panel: Panel) -> list[tuple[str, str]]:
        return [(str(x.get("name")), str(x.get("label") or x.get("name")))
                for x in _voice(panel).get(key) or []]
    return choices


def _named_current(key: str) -> Reader:
    def read(panel: Panel) -> str:
        for x in _voice(panel).get(key) or []:
            if x.get("current"):
                return str(x.get("name"))
        return ""
    return read


def _devices(key: str) -> Choices:
    def choices(panel: Panel) -> list[tuple[str, str]]:
        found = [str(d) for d in panel.read("call-monitor").get(key) or []]
        return [("", "The default")] + [(d, d) for d in found]
    return choices


def _tunnels(panel: Panel) -> list[tuple[str, str]]:
    said = panel.read("tunnel")
    return [("off", "Off")] + [
        (str(s.get("name")), str(s.get("title") or s.get("name")))
        for s in said.get("services") or []]


def _tunnel_now(panel: Panel) -> str:
    state = panel.read("tunnel").get("tunnel") or {}
    if state.get("state") in ("", "off", None):
        return "off"
    return str(state.get("service") or "off")


def _update(panel: Panel) -> dict:
    return panel.info.get("update") or {}


def _update_words(panel: Panel) -> str:
    said = _update(panel)
    words = f"This is {said.get('current') or 'unknown'}"
    if said.get("picked"):
        words += f", following {said['picked']}"
    elif said.get("dev_builds"):
        words += f", following dev ({said.get('installed_branch') or 'dev'})"
    if said.get("available"):
        words += f". {said.get('label') or said.get('latest')} is ready"
    elif said.get("checked"):
        words += ", the newest"
    if said.get("message"):
        words += f". {said['message']}"
    return words + "."


def _branches(panel: Panel) -> list[tuple[str, str]]:
    """The branches Flash's repository has now, as the page's picker
    asks for them when Settings opens."""

    said = panel.read("update-branches").get("branches") \
        or _update(panel).get("branches") or ["main", "dev"]
    return [(str(b), "main (releases)" if b == "main" else str(b))
            for b in said]


def _health(panel: Panel) -> list[Setting]:
    rows = []
    for check in panel.read("doctor").get("checks") or []:
        name = str(check.get("name"))
        state = str(check.get("state") or "")
        said = str(check.get("said") or "")
        if check.get("fix"):
            said += f" {check['fix']}"
        rows.append(_note(f"general.health.{_slug(name)}",
                          f"{name} ({state})" if state else name, said))
        if check.get("fixable"):
            rows.append(Setting(
                f"general.health.{_slug(name)}.fix", f"Fix {name}",
                kind="action",
                write=lambda p, _v, n=name: p.run("doctor-fix", n),
                confirm=f"Let Flash fix {name}?"))
    return rows


def _modes(panel: Panel) -> list[tuple[str, str]]:
    found = [("ask", "Ask first"), ("careful", "Careful"),
             ("auto", "Auto")]
    if panel.info.get("ultra_allowed"):
        found.append(("ultra", "UltraAuto"))
    return found


GENERAL = Page("general", "General", [
    Section("Appearance", [
        _pref("general.theme", "Theme", "Light, dark or the system's.",
              "theme", "system",
              [("system", "System"), ("light", "Light"), ("dark", "Dark")]),
        _look_part("general.palette", "Palette", "The page's colors.",
                   "palette", _palettes),
        Setting("general.accent", "Accent color",
                "A color like #4f8ef7, or empty for the palette's own.",
                kind="text", read=lambda p: _look(p).get("accent") or "",
                write=lambda p, v: _set_look(p, accent=str(v).strip())),
        _look_part("general.font", "Text", "The font chats are written in.",
                   "font", [("sans", "Default"), ("rounded", "Rounded"),
                            ("serif", "Serif"), ("mono", "Mono"),
                            ("system", "System")]),
        _look_part("general.size", "Text size", "", "size",
                   [("s", "Small"), ("m", "Default"), ("l", "Large"),
                    ("xl", "Larger")]),
        _look_part("general.width", "Chat width", "", "width",
                   [("narrow", "Narrow"), ("default", "Default"),
                    ("wide", "Wide"), ("full", "Full")]),
        _look_part("general.density", "Spacing", "Room between blocks.",
                   "density", [("compact", "Compact"),
                               ("default", "Default"), ("roomy", "Roomy")]),
        _look_part("general.corners", "Corners", "", "corners",
                   [("square", "Square"), ("default", "Default"),
                    ("round", "Round")]),
        Setting("general.loader", "Loading animation",
                "What spins while Flash works, here and in the page.",
                kind="choice", choices=_loaders, read=_key("loader", ""),
                write=lambda p, v: p.run("loader", v)),
        _switch("general.loader-morph", "Morph between loaders",
                "Each wait starts on a different loader, melting from one "
                "to the next.", "loader_morph", "loader-morph"),
        _switch("general.loader-tasks", "Dynamic loaders",
                "The loader shows what kind of work is going on.",
                "loader_tasks", "loader-tasks"),
        _switch("general.loader-seasonal", "Seasonal loaders",
                "Morph turns into the ones in season too: snow in winter, "
                "hearts in February.", "loader_seasonal", "loader-seasonal"),
    ]),
    Section("Background", [
        Setting("general.background", "Background",
                "The scene behind a new chat.", kind="choice",
                choices=_scenes,
                read=lambda p: p.info.get("background") or "off",
                write=lambda p, v: p.run("background", v)),
        Setting("general.background-colors", "Colors follow the "
                "background", "The palette changes with the scene.",
                read=lambda p: bool(_look(p).get("syncScene")),
                write=_follow_scene),
    ]),
    Section("Custom instructions", [
        Setting("general.instructions", "Custom instructions",
                "What Flash keeps in mind in every chat.", kind="text",
                lines=True,
                read=lambda p: p.read("instructions").get("text") or "",
                write=lambda p, v: p.run("instructions", text=v)),
    ]),
    Section("Thinking", [
        _switch("general.think-auto", "Think when it helps",
                "Models that can think do so when a question needs it.",
                "think_auto", "think-auto", default=True),
    ]),
    Section("Permissions", [
        Setting("general.mode", "Mode",
                "Ask first waits for your yes. Careful asks for anything "
                "that changes things. Auto runs commands (System One still "
                "reviews them if it's on). UltraAuto asks for nothing.",
                kind="choice", choices=_modes, read=_key("mode", "ask"),
                write=lambda p, v: p.run("auto", v)),
        _switch("general.ultra", "Offer UltraAuto",
                "Adds UltraAuto to the modes: nothing asks, not even email "
                "or deleting files.", "ultra_allowed", "ultra-setting",
                confirm="UltraAuto lets Flash do anything without asking. "
                        "Offer it?"),
        _switch("general.deny-unattended", "Deny requests when nobody is "
                "there", "A permission request that comes while nobody is "
                "watching is turned down rather than waiting.",
                "deny_unattended", "deny-unattended"),
    ]),
    Section("Flash shortcut", [
        Setting("general.shortcut", "Open Flash",
                "Where the Flash shortcut opens the page.", kind="choice",
                choices=[("app", "In its own window"),
                         ("browser", "In the browser")],
                read=lambda p: "app" if p.read("shortcut-window")
                .get("window") else "browser",
                write=lambda p, v: p.run("shortcut-window", v)),
        Setting("general.web-opens", "flash --web opens",
                "What starting the web page from the terminal opens.",
                kind="choice",
                choices=[("app", "Flash's own app"),
                         ("browser", "A tab in the browser")],
                read=lambda p: p.read("web-opens").get("opens") or "browser",
                write=lambda p, v: p.run("web-opens", v)),
    ]),
    Section("Conversation", [
        _switch("general.compact", "Summarize old messages",
                "A long chat's older messages are summed up to make room.",
                "compact", "compact-setting"),
        Setting("general.compact-amount", "How much to summarize",
                kind="choice",
                choices=[("0", "Just enough"), ("25", "A quarter"),
                         ("50", "Half"), ("75", "Most")],
                read=lambda p: str(p.info.get("compact_amount") or 0),
                write=lambda p, v: p.run("compact-setting", f"amount {v}"),
                shown=lambda p: bool(p.info.get("compact"))),
        _switch("general.titles", "Let the model title chats",
                "The model names each chat from its first messages.",
                "model_titles", "titles-setting"),
        Setting("general.visuals", "Rich answers",
                "How often answers come with charts, tables and pictures.",
                kind="choice", choices=[("more", "More"), ("less", "Less")],
                read=_key("visuals", "more"),
                write=lambda p, v: p.run("visuals-setting", v)),
    ]),
    Section("System One", [
        Setting("general.system-one", "Review autonomous commands",
                "A small model checks each command Auto runs and stops "
                "the risky ones.",
                read=lambda p: bool(p.read("system-one").get("on")),
                write=lambda p, on: p.run("system-one", _onoff(on))),
        Setting("general.system-one.problem", "System One",
                kind="info",
                read=lambda p: p.read("system-one").get("problem") or "",
                shown=lambda p: bool(p.read("system-one").get("problem"))),
    ]),
    Section("Your computer", [
        _switch("general.computer", "Let Flash act on this computer",
                "Music, volume, apps, links and the rest below.",
                "computer", "computer-setting"),
    ], rows=_computer_kinds),
    Section("Sandbox", [
        _switch("general.sandbox", "Run commands in a sandbox",
                "Commands can't reach past the project's folder.",
                "sandbox", "sandbox-setting"),
        _switch("general.sandbox-auto", "Let sandboxed commands run "
                "without asking", "In Ask first, a command in the sandbox "
                "runs straight away. Commands outside it still ask.",
                "sandbox_auto_allow", "sandbox-auto-setting"),
        Setting("general.sandbox-kind", "Sandbox kind", kind="choice",
                choices=[("system", "This computer's own"),
                         ("docker", "Docker")],
                read=_key("sandbox_backend", "system"),
                write=lambda p, v: p.run("sandbox-backend", v)),
        Setting("general.sandbox-image", "Docker image", kind="text",
                read=_key("sandbox_image", ""),
                write=lambda p, v: p.run("sandbox-image", v),
                shown=lambda p: p.info.get("sandbox_backend") == "docker"),
        Setting("general.sandbox-missing", "Sandbox", kind="info",
                read=_key("sandbox_missing", ""),
                shown=lambda p: bool(p.info.get("sandbox_missing"))),
    ]),
    Section("Tools on this computer", rows=_tools),
    Section("Apple apps", rows=_apple_apps,
            shown=lambda p: bool(p.read("apple-apps").get("mac"))),
    Section("Stay awake", [
        _switch("general.keep-awake", "Keep this computer awake",
                "While Flash works, the computer doesn't sleep.",
                "keep_awake", "keep-awake-setting"),
    ], shown=lambda p: bool(p.info.get("keep_awake_supported"))),
    Section("Computer Use (Beta)", [
        _switch("general.computer-use", "Computer Use",
                "Flash can see the screen and use the mouse and keyboard.",
                "computer_use", "computer-use-setting",
                locked=lambda p: "" if p.info.get("computer") else
                "Turn on Let Flash act on this computer first."),
        _switch("general.computer-use-mouse", "Stop when you move the "
                "mouse", "Moving the mouse takes control back.",
                "computer_use_mouse", "computer-use-mouse", default=True),
        _switch("general.computer-use-locked", "Keep working when locked",
                "While Flash has it, the screen doesn't lock by itself.",
                "computer_use_locked", "computer-use-locked"),
        _switch("general.computer-use-human", "Move like a person",
                "The pointer glides and typing has a rhythm.",
                "computer_use_human", "computer-use-human"),
        Setting("general.computer-use-only", "Only these apps",
                "Names, comma separated. Empty means any app.",
                kind="text",
                read=lambda p: _words(p.read("computer-use-apps")
                                      .get("only") or []),
                write=lambda p, v: p.run("computer-use-apps-set",
                                         only=_listed(v))),
        Setting("general.computer-use-never", "Never these apps",
                "Names, comma separated.", kind="text",
                read=lambda p: _words(p.read("computer-use-apps")
                                      .get("never") or []),
                write=lambda p, v: p.run("computer-use-apps-set",
                                         never=_listed(v))),
    ]),
    Section("Sign-in sources", rows=_sign_in,
            about="Where Flash may find a password when a site asks."),
    Section("Briefing", [
        _read_switch("general.briefing", "Show the briefing",
                     "A morning briefing at the top of a new chat.",
                     "briefing-enabled"),
    ]),
    Section("Notifications", [
        Setting("general.notify-limit", "How many notifications",
                "COUNT/MINUTES, like 4/15, or off.", kind="text",
                read=_notify_read,
                write=lambda p, v: p.run("notify-limit", str(v).strip())),
        _browser("general.notify-browser", "Notifications in this browser",
                 "Whether a browser shows them is its own permission, so "
                 "it's allowed in the page."),
        Setting("general.checkin-interests", "What to tell you about",
                "What check-ins bring up.", kind="text",
                read=lambda p: p.read("checkins").get("interests") or "",
                write=lambda p, v: p.run("checkins", interests=v)),
        Setting("general.quiet-hours", "Quiet hours",
                "When check-ins wait, like 22-7.", kind="text",
                read=lambda p: p.read("checkins").get("quiet") or "",
                write=lambda p, v: p.run("checkins", quiet=v)),
    ]),
    Section("Sparks", [
        Setting("general.sparks-always", "Keep working when Flash is "
                "closed", "Sparks go on with their shifts after Flash quits.",
                read=lambda p: bool((p.read("sparks-always")
                                     .get("always") or {}).get("installed")),
                write=lambda p, on: p.run("sparks-always", _onoff(on))),
        _switch("general.spark-events", "Start sparks when something comes "
                "in", "A new email can start a spark's shift.",
                "spark_events", "events-setting"),
        _switch("general.spark-retry", "Try again every shift",
                "A shift that failed is tried again next time.",
                "spark_retry", "retry-shifts-setting", default=True),
        Setting("general.spark-rounds-limit", "Limit tool rounds",
                "A spark's shift stops after so many tool calls.",
                read=lambda p: not p.read("spark-rounds").get("unlimited"),
                write=lambda p, on: p.run(
                    "spark-rounds", "limited" if on else "unlimited")),
        Setting("general.spark-rounds", "Tool rounds per shift",
                kind="number", low=1, high=100,
                read=lambda p: p.read("spark-rounds").get("rounds"),
                write=lambda p, v: p.run("spark-rounds", str(int(v))),
                shown=lambda p: not p.read("spark-rounds").get("unlimited")),
        Setting("general.spark-model", "Default model for new sparks",
                kind="choice", choices=_spark_models,
                read=lambda p: p.read("model").get("spark_default")
                or "flash",
                write=lambda p, v: p.run("spark-default-model", v)),
        Setting("general.quick-react", "Double-tap to react",
                "The emoji a double tap puts on a team chat message.",
                kind="text",
                read=lambda p: p.read("quick-react-setting").get("emoji")
                or "",
                write=lambda p, v: p.run("quick-react-setting", v)),
        _switch("general.team-brief", "Team morning brief",
                "Teams post what they plan for the day each morning.",
                "team_brief", "brief-teams-setting", default=True),
    ]),
    Section("Voice", [
        _pref_switch("general.wake-page", "Listen for the wake word in "
                     "the page", "While a page is open, it listens on its "
                     "browser's microphone.", "wake", "on", ""),
        _read_switch("general.wake-always", "Listen even with no page open",
                     "Flash listens for the wake word on this computer's "
                     "own microphone.", "wake-always"),
        _read_switch("general.wake-service", "Listen when Flash is closed",
                     "Keeps listening after Flash quits.", "wake-service"),
        Setting("general.wake-sensitivity", "Wake word sensitivity",
                "Higher hears it more easily, and mishears more.",
                kind="number", low=0, high=100, step=5,
                read=lambda p: p.read("wake-sensitivity").get("sensitivity"),
                write=lambda p, v: p.run("wake-sensitivity", str(int(v)))),
        Setting("general.wake-word", "Wake word", kind="text",
                read=lambda p: p.read("wake-word").get("word") or "",
                write=lambda p, v: p.run("wake-word", v)),
        _browser("general.wake-teach", "Your voice",
                 "Teaching Flash how you say the wake word uses the "
                 "page's microphone, so it's done in the page."),
        Setting("general.interrupt-voice", "Interrupting Flash",
                "In voice mode, what stops Flash mid-sentence.",
                kind="choice",
                choices=[("word", "The word interrupt"),
                         ("anything", "Anything you say")],
                read=_key("voice_interrupt", "anything"),
                write=lambda p, v: p.run("interrupt-setting", "voice",
                                         how=v)),
        Setting("general.interrupt-calls", "Interrupting on spark calls",
                kind="choice",
                choices=[("word", "The wake word"),
                         ("anything", "Anything you say")],
                read=_key("call_interrupt", "word"),
                write=lambda p, v: p.run("interrupt-setting", "calls",
                                         how=v)),
        _switch("general.spark-calls", "Let sparks call me",
                "A spark can ring you when it needs you.", "spark_calls",
                "incoming-calls-setting", default=True),
        Setting("general.remove-dashes", "Remove em dashes",
                "Answers come without long dashes.",
                read=lambda p: bool(p.read("remove-dashes").get("dashes")),
                write=lambda p, on: p.run("remove-dashes", _onoff(on))),
        Setting("general.remove-emojis", "Remove emojis",
                read=lambda p: bool(p.read("remove-dashes").get("emojis")),
                write=lambda p, on: p.run("remove-emojis", _onoff(on))),
        _pref("general.voice-look", "Voice mode look",
              "The orb, or a companion with a face.", "voice-look", "orb",
              [("orb", "Orb"), ("companion", "Companion")]),
        _switch("general.voice-along", "Talk to Flash while it works",
                "In voice mode, what you say while it works on something "
                "joins the work, or is answered at once. Off, it listens "
                "again once it is answering you.", "voice_along",
                "voice-along"),
        Setting("general.voice-quick", "Quick answers in voice mode",
                "Flash answers right away instead of thinking first, and "
                "asks for its bigger tools only when it needs them.",
                read=lambda p: bool(p.read("voice-times").get("quick")),
                write=lambda p, on: p.run("voice-quick", _onoff(on))),
        _pref_switch("general.voice-sounds", "Voice mode sounds",
                     "A soft note when Flash starts listening, has heard "
                     "you, or takes in what you say.",
                     "voice-sounds", "on", "off", default=True),
        Setting("general.quick-write", "Write in any app by voice",
                "Hold a key and talk: what you say is typed where the "
                "cursor is, in any app.",
                read=lambda p: bool(p.read("quick-write").get("on")),
                write=lambda p, on: p.run("quick-write", _onoff(on))),
        Setting("general.quick-write-tidy", "Tidy what I dictate",
                "Leaves out the ums and what you took back.",
                read=lambda p: bool(p.read("quick-write").get("tidy")),
                write=lambda p, on: p.run(
                    "quick-write", "tidy-on" if on else "tidy-off")),
        _pref("general.chess-pieces", "Chess pieces",
              "How the pieces look when you play chess.", "chess-style",
              "carved", [("carved", "Carved"), ("metal", "Gold and silver"),
                         ("classic", "Classic")]),
        _browser("general.voice-print", "Who's talking",
                 "Recording your voice print uses the page's microphone, "
                 "so it's done in the page."),
        Setting("general.voice-print-for", "What knowing your voice does",
                "Who gets what, or only hearing Hey Flash better: your "
                "Hey Flash more readily, and none from voices it doesn't "
                "know.",
                kind="choice",
                choices=[("answers", "Guests get a guest's answers"),
                         ("wake", "Only Hey Flash")],
                read=lambda p: p.read("voice-print-for").get("for"),
                write=lambda p, v: p.run("voice-print-for", v)),
    ]),
    Section("Timers and alarms", [
        _pref("general.timer-jingle", "Jingle",
              "What plays when a timer or alarm goes off, on this computer "
              "and on your watch, which taps your wrist as it plays. "
              "Extensions can add their own.",
              "timer-jingle", "", _jingles),
        Setting("general.jingle-play", "Play the jingle", kind="action",
                write=lambda p, _v: p.run("jingle-play")),
        Setting("general.jingle-add", "Add a sound of your own",
                "A .wav, .mp3, .m4a, .aiff or .caf file on this computer.",
                kind="form", fields=(Field("path", "File"),),
                write=_add_jingle),
    ]),
    Section("Calls", [
        _read_switch("general.call-monitor", "Hear calls on this computer",
                     "Flash listens in on calls to take notes.",
                     "call-monitor"),
        Setting("general.call-device", "Hear calls on", kind="choice",
                choices=_devices("devices"),
                read=lambda p: p.read("call-monitor").get("device") or "",
                write=lambda p, v: p.run("call-monitor-device", v)),
        Setting("general.call-mic", "My mic", kind="choice",
                choices=_devices("mics"),
                read=lambda p: p.read("call-monitor").get("mic") or "",
                write=lambda p, v: p.run("call-user-mic", v)),
        Setting("general.call-silence", "Wait for silence",
                "Seconds of quiet before Flash takes its turn.",
                kind="number", low=0.3, high=3.0, step=0.1,
                read=lambda p: p.read("call-monitor").get("silence"),
                write=lambda p, v: p.run("call-silence", f"{float(v):g}")),
        Setting("general.call-greeting", "Call greeting",
                "How Flash opens a call.", kind="choice",
                choices=[("default", "Flash's own"),
                         ("own", "The model's own words"),
                         ("custom", "My words")],
                read=lambda p: p.read("call-greeting")
                .get("greeting_mode") or "default",
                write=lambda p, v: p.run(
                    "call-greeting", "custom:" + str(
                        p.read("call-greeting").get("greeting") or "")
                    if v == "custom" else v)),
        Setting("general.call-greeting-words", "Greeting words",
                kind="text",
                read=lambda p: p.read("call-greeting").get("greeting") or "",
                write=lambda p, v: p.run("call-greeting", f"custom:{v}"),
                shown=lambda p: p.read("call-greeting")
                .get("greeting_mode") == "custom"),
    ]),
    Section("Voice models", [
        Setting("general.voice-listening", "Listening model",
                "What hears you. One not here yet downloads.",
                kind="choice", choices=_voice_choices("listening"),
                read=_voice_current("listening"),
                write=lambda p, v: p.run("voice-model", v,
                                         kind="listening")),
        Setting("general.voice-streaming", "Live words",
                "What shows your words as you talk. What the listening "
                "model hears takes their place once you stop.",
                kind="choice", choices=_streaming_choices,
                read=_named_current("streaming"),
                write=lambda p, v: p.run("voice-streaming", v)),
        Setting("general.voice-speaking", "Voice",
                "What Flash speaks with. One not here yet downloads.",
                kind="choice", choices=_voice_choices("speaking"),
                read=_voice_current("speaking"),
                write=lambda p, v: p.run("voice-model", v,
                                         kind="speaking")),
        Setting("general.voice-style", "Speaking style", kind="choice",
                choices=_named_choices("styles"),
                read=_named_current("styles"),
                write=lambda p, v: p.run("voice-style", v)),
        Setting("general.voice-disfluency", "Ums and second thoughts",
                kind="choice", choices=_named_choices("disfluency"),
                read=_named_current("disfluency"),
                write=lambda p, v: p.run("voice-disfluency", v)),
        Setting("general.voice-downloading", "Downloading", kind="info",
                read=lambda p: str((_voice(p).get("downloading") or {})
                                   .get("name") or "") if isinstance(
                    _voice(p).get("downloading"), dict)
                else str(_voice(p).get("downloading") or ""),
                shown=lambda p: bool(_voice(p).get("downloading"))),
        Setting("general.voice-cancel", "Cancel the download",
                kind="action", write=lambda p, _v: p.run("voice-cancel"),
                shown=lambda p: bool(_voice(p).get("downloading"))),
        Setting("general.voice-missing", "Voice mode", kind="info",
                read=lambda p: _voice(p).get("install") or "",
                shown=lambda p: bool(_voice(p).get("missing"))),
    ], rows=_voice_removals),
    Section("Network", [
        Setting("general.lan", "Reach Flash from your network",
                "Phones and other computers on this network can open the "
                "page.", read=_key("lan", False),
                write=lambda p, on: p.run("lan", _onoff(on)),
                locked=_server_only),
        Setting("general.tunnel", "Reach Flash from anywhere",
                "A public address, through a tunnel service.",
                kind="choice", choices=_tunnels, read=_tunnel_now,
                write=lambda p, v: p.run("tunnel", v),
                locked=_server_only,
                confirm="Anyone with the link can reach this Flash. Go on?"),
        Setting("general.public-address", "Your own public address",
                "A tunnel or forwarded port you run yourself. Flash "
                "answers to it, and a paired watch learns it.",
                kind="text",
                read=lambda p: ", ".join(p.read("tunnel").get("own") or []),
                write=lambda p, v: p.run("public-address",
                                         str(v).strip() or "off"),
                locked=_server_only),
    ]),
    Section("Default account", rows=_model_accounts),
    Section("Model picker", [
        _pref_switch("general.model-tree", "Extensions' models as a tree",
                     "Each extension's models under its own name.",
                     "model-tree", "1", "0"),
        _pref_switch("general.tree-bare", "Shorter names in the tree",
                     "Models under an extension without its name in front.",
                     "tree-bare", "1", "0", default=True),
        Setting("general.hidden-models", "Hidden models",
                "Left out of the picker; names separated by commas.",
                kind="text", read=_hidden_read, write=_hidden_write),
    ]),
    Section("Updates", [
        Setting("general.update-state", "Flash", kind="info",
                read=_update_words),
        Setting("general.update-check", "Check for updates", kind="action",
                write=lambda p, _v: p.run("update-check")),
        Setting("general.update", "Update now", kind="action",
                write=lambda p, _v: p.run("update"),
                shown=lambda p: bool(_update(p).get("available")),
                confirm="Update Flash now?"),
        Setting("general.update-auto", "Automatic updates",
                "Download in the background and install only when idle.",
                read=lambda p: bool(_update(p).get("automatic")),
                write=lambda p, on: p.run("update-auto", _onoff(on)),
                locked=lambda p: str(_update(p).get("auto_reason") or "")
                if not _update(p).get("automatic") else ""),
        Setting("general.update-dev", "Dev builds",
                "Follow the dev branch instead of releases.",
                read=lambda p: bool(_update(p).get("dev_builds")),
                write=lambda p, on: p.run("update-dev", _onoff(on))),
        Setting("general.update-branch", "Branch",
                "Follow any branch of Flash's repository: the ones it "
                "has right now.",
                kind="choice", choices=_branches,
                read=lambda p: str(_update(p).get("branch")
                                   or _update(p).get("channel") or "main"),
                write=lambda p, v: p.run("update-branch", str(v))),
    ]),
    Section("Health check", rows=_health),
    Section("Flash's server", [
        Setting("general.restart", "Restart Flash", kind="action",
                write=lambda p, _v: p.run("server-restart"),
                locked=_server_only, confirm="Restart Flash's web server?"),
        Setting("general.stop", "Stop Flash", kind="action",
                write=lambda p, _v: p.run("server-stop", force=True),
                locked=_server_only, confirm="Stop Flash's web server?"),
    ]),
])


# -------------------------------------------------------------------- Usage


def _usage_words(panel: Panel) -> list[Setting]:
    said = panel.read("usage")
    facts = [("chats", "Chats"), ("messages", "Messages"),
             ("turns", "Turns"), ("tokens", "Tokens"), ("tools", "Tool calls"),
             ("active_days", "Days used"), ("streak", "Streak"),
             ("longest_streak", "Longest streak"), ("memories", "Memories"),
             ("skills", "Skills"), ("projects", "Projects")]
    rows = [_note(f"usage.{key}", label, f"{said.get(key, 0):,}"
                  if isinstance(said.get(key), int) else str(said.get(key)))
            for key, label in facts if key in said]
    for model in (said.get("models") or [])[:8]:
        if isinstance(model, dict):
            name = str(model.get("name") or model.get("model") or "")
            count = model.get("turns") or model.get("count") or ""
            rows.append(_note(f"usage.model.{_slug(name)}", name,
                              f"{count} turns" if count else ""))
    return rows


def _presets(panel: Panel) -> list[Setting]:
    rows = []
    for name, value in (panel.read("routing").get("presets") or {}).items():
        model = value.get("model", "") if isinstance(value, dict) else value
        rows.append(_note(f"usage.preset.{_slug(name)}", name, str(model)))
        rows.append(Setting(
            f"usage.preset.{_slug(name)}.remove", f"Remove {name}",
            kind="action",
            write=lambda p, _v, n=name: p.run("routing", "remove-preset",
                                              preset=n),
            confirm=f"Remove the preset {name}?"))
    return rows


def _save_preset(panel: Panel, form: dict) -> Any:
    falls = _listed(form.get("fallbacks", ""))
    value = {"model": form.get("model", "").strip(), "fallbacks": falls}
    if form.get("system", "").strip():
        value["system"] = form["system"].strip()
    return panel.run("routing", "save-preset",
                     preset=form.get("name", "").strip(), value=value)


USAGE = Page("usage", "Usage", [
    Section("How much you've used Flash", rows=_usage_words),
    Section("Counting", [
        _read_switch("usage.keep-deleted", "Count deleted chats",
                     "Usage keeps what deleted chats used.",
                     "keep-deleted-usage", key="keep"),
    ]),
    Section("Routing", [
        Setting("usage.routing-health", "Skip models that keep failing",
                read=lambda p: bool(p.read("routing").get("health_on")),
                write=lambda p, on: p.run("routing", "set", health=bool(on))),
        Setting("usage.routing-cache", "Reuse answers to the same question",
                read=lambda p: bool(p.read("routing").get("cache")),
                write=lambda p, on: p.run("routing", "set", cache=bool(on))),
        Setting("usage.routing-trace", "Trace", "Where routing writes what "
                "it did, if anywhere.", kind="text",
                read=lambda p: p.read("routing").get("trace") or "",
                write=lambda p, v: p.run("routing", "set", trace=v)),
        Setting("usage.routing-clear-activity", "Clear recent activity",
                kind="action",
                write=lambda p, _v: p.run("routing", "clear-activity")),
        Setting("usage.routing-clear-cache", "Clear the answer cache",
                kind="action",
                write=lambda p, _v: p.run("routing", "clear-cache")),
        Setting("usage.routing-forget-health", "Forget which models failed",
                kind="action",
                write=lambda p, _v: p.run("routing", "forget-health")),
    ]),
    Section("Presets", [
        Setting("usage.preset-add", "Add a preset",
                "A name to pick, a model and the ones to fall back on.",
                kind="form", write=_save_preset,
                fields=(Field("name", "Name"), Field("model", "Model"),
                        Field("fallbacks", "Fall back on (comma separated)",
                              required=False),
                        Field("system", "System prompt (blank: Flash's "
                                        "default)",
                              required=False))),
    ], rows=_presets),
])


# ------------------------------------------------------------------- Memory


def _memories(panel: Panel) -> list[Setting]:
    rows = []
    for number, entry in enumerate(panel.read("memory").get("entries")
                                   or [], start=1):
        text = entry.get("text") if isinstance(entry, dict) else entry
        project = entry.get("project") if isinstance(entry, dict) else ""
        label = f"Fact {number}" + (f" ({project})" if project else "")
        rows.append(Setting(
            f"memory.fact.{number}", label, kind="text",
            read=lambda p, t=text: str(t or ""),
            write=lambda p, v, n=number: p.run("memory-edit", str(n),
                                               text=v)))
        rows.append(Setting(
            f"memory.fact.{number}.forget", f"Forget fact {number}",
            kind="action",
            write=lambda p, _v, n=number: p.run("memory-forget", str(n)),
            confirm=f"Forget fact {number}?"))
    return rows


def _agents_found(panel: Panel) -> list[Setting]:
    """A row for each other agent's folder found on this computer, to
    bring over what it keeps (bringover.py)."""

    found = panel.read("bringover-scan")
    labels = found.get("labels") or {}
    rows = []
    for agent in found.get("agents") or []:
        counts = agent.get("counts") or {}
        about = ", ".join(f"{n} {str(labels.get(k, k)).lower()}"
                          for k, n in counts.items() if n)
        name = str(agent.get("name") or "")
        rows.append(Setting(
            f"memory.bring-over.{_slug(name)}", f"Bring over {name}",
            f"{agent.get('path')}: {about}.", kind="action",
            write=lambda p, _v, a=str(agent.get("path")): p.run(
                "bringover", path=a),
            confirm=f"Bring over what {name} keeps? Rules for commands "
                    "stay out unless you pick them on the web page."))
    return rows


def _recall_sources(panel: Panel) -> list[Setting]:
    rows = []
    for source in panel.read("recall-status").get("sources") or []:
        key = str(source.get("id"))
        about = str(source.get("why") or "")
        if source.get("available") and not about:
            about = f"{source.get('count') or 0} read, updated " \
                f"{source.get('ago') or 'never'}."
        rows.append(Setting(
            f"memory.recall.{key}", str(source.get("name") or key), about,
            read=lambda p, k=key: any(
                s.get("id") == k and s.get("on")
                for s in p.read("recall-status").get("sources") or []),
            write=lambda p, on, k=key: p.run("recall-setting", source=k,
                                             on=bool(on)),
            locked=lambda p, s=source: "" if s.get("available")
            else str(s.get("why") or "Not on this computer.")))
    return rows


MEMORY = Page("memory", "Memory", [
    Section("About you", [
        Setting("memory.profile", "What Flash knows about you",
                kind="text", lines=True,
                read=lambda p: p.read("profile").get("text") or "",
                write=lambda p, v: p.run("profile-save", text=v)),
        Setting("memory.profile-auto", "Keep it up to date",
                "Flash adds what it learns about you.",
                read=lambda p: bool(p.read("profile").get("on")),
                write=lambda p, on: p.run("profile-auto", on=bool(on))),
    ]),
    Section("Dreams", [
        Setting("memory.dreams", "Dream",
                "Overnight, Flash looks back over the day for lessons.",
                read=lambda p: bool(p.read("dreams").get("on")),
                write=lambda p, on: p.run("dreams-on", on=bool(on))),
        Setting("memory.dreams-at", "Dream at", "A time, like 03:00.",
                kind="text",
                read=lambda p: p.read("dreams").get("at") or "",
                write=lambda p, v: p.run("dreams-at", at=v)),
        Setting("memory.lessons", "Lessons", "One per line.", kind="text",
                lines=True,
                read=lambda p: "\n".join(str(x) for x in p.read("dreams")
                                         .get("lessons") or []),
                write=lambda p, v: p.run("dreams-save", lessons=v)),
        Setting("memory.dream-now", "Dream now", kind="action",
                write=lambda p, _v: p.run("dreams-now"),
                shown=lambda p: bool(p.read("dreams").get("on"))),
        Setting("memory.dreams-forget", "Forget every lesson",
                kind="action", write=lambda p, _v: p.run("dreams-forget"),
                confirm="Forget every lesson Flash learned?"),
    ]),
    Section("Memories", [
        Setting("memory.add", "Add a fact", "Something Flash should "
                "remember.", kind="form",
                fields=(Field("text", "Fact"),),
                write=lambda p, f: p.run("memory-add", text=f["text"],
                                         project="")),
        Setting("memory.import", "Import memories",
                "Paste what another assistant remembers about you.",
                kind="form", fields=(Field("text", "Memories"),),
                write=lambda p, f: p.run("memory-import", text=f["text"])),
    ], rows=_memories),
    Section("From another agent", [
        Setting("memory.bring-over", "Bring over a file or folder",
                "Chats, projects and their files, instructions, skills, "
                "saved prompts, tasks and tool servers: from an app's data "
                "export (.zip or its folder), an agent's folder or a saved "
                "session on this computer.",
                kind="form", fields=(Field("path", "File or folder"),),
                write=lambda p, f: p.run("bringover", path=f["path"])),
    ], rows=_agents_found),
    Section("Recall", [
        Setting("memory.recall", "Recall",
                "Flash can look back through your messages, mail and more.",
                read=lambda p: bool(p.read("recall-status").get("on")),
                write=lambda p, on: p.run("recall-setting", on=bool(on))),
        Setting("memory.recall-context", "Past iMessages as context",
                "When you mention someone you text, or ask what was said, "
                "Flash reads a few past iMessages with your message.",
                read=lambda p: bool(p.read("recall-status").get("context")),
                write=lambda p, on: p.run("recall-context", on=bool(on)),
                locked=lambda p: "" if p.read("recall-status").get(
                    "context_ready") else str(p.read("recall-status").get(
                        "context_why") or "Not on this computer.")),
        Setting("memory.recall-update", "Read what's new", kind="action",
                write=lambda p, _v: p.run("recall-update")),
        Setting("memory.recall-clear", "Clear recall", kind="action",
                write=lambda p, _v: p.run("recall-clear"),
                confirm="Clear everything recall has read?"),
    ], rows=_recall_sources),
])


# -------------------------------------------------------------------- Email


def _email(panel: Panel) -> dict:
    return panel.read("email").get("email") or {}


def _accounts(panel: Panel) -> list[Setting]:
    rows = []
    default = _email(panel).get("default") or ""
    for account in _email(panel).get("accounts") or []:
        address = str(account.get("address"))
        slug = _slug(address)
        about = str(account.get("provider_label") or account.get("imap")
                    or "")
        if address == default:
            about = (about + ", the default").strip(", ")
        rows.append(_note(f"email.account.{slug}", address, about))
        rows.append(Setting(
            f"email.account.{slug}.default", f"Make {address} the default",
            kind="action", shown=lambda p, a=address: a != (
                _email(p).get("default") or ""),
            write=lambda p, _v, a=address: p.run("email-default",
                                                 address=a)))
        rows.append(Setting(
            f"email.account.{slug}.test", f"Test {address}", kind="action",
            write=lambda p, _v, a=address: p.run("email-test", address=a)))
        rows.append(Setting(
            f"email.account.{slug}.forget", f"Disconnect {address}",
            kind="action",
            write=lambda p, _v, a=address: p.run("email-forget", address=a),
            confirm=f"Disconnect {address} from Flash?"))
    return rows


def _progress(panel: Panel) -> dict:
    return panel.read("progress-email").get("progress_email") or {}


def _set_progress(**changed: Any) -> Writer:
    def write(panel: Panel, value: Any) -> Any:
        now = _progress(panel)
        body = {"on": now.get("on"), "to": now.get("to") or "",
                "account": now.get("account") or "",
                "kinds": list(now.get("kinds") or [])}
        for key, how in changed.items():
            body[key] = how(value)
        return panel.run("progress-email", **body)
    return write


def _mail_apps(panel: Panel) -> list[tuple[str, str]]:
    return [("", "The default")] + [
        (str(a.get("id")), str(a.get("name") or a.get("id")))
        for a in _email(panel).get("apps") or []]


def _set_open(key: str) -> Writer:
    def write(panel: Panel, value: Any) -> Any:
        now = dict(_email(panel).get("open") or {})
        now[key] = value
        return panel.run("email-open", mode=now.get("mode") or "all",
                         app=now.get("app") or "",
                         accounts=now.get("accounts") or {})
    return write


EMAIL = Page("email", "Email", [
    Section("Accounts", [
        Setting("email.add", "Add an account",
                "Its address and an app password. Leave the servers empty "
                "to have Flash find them.", kind="form",
                fields=(Field("address", "Address"),
                        Field("password", "Password", secret=True),
                        Field("imap", "IMAP server", required=False),
                        Field("smtp", "SMTP server", required=False)),
                write=lambda p, f: p.run("email-save", **f)),
    ], rows=_accounts),
    Section("Opening mail", [
        Setting("email.open-mode", "Open mail",
                "Proton Mail always opens on the web.", kind="choice",
                choices=[("all", "In one mail app"),
                         ("pick", "Each account in its own app"),
                         ("web", "On the web")],
                read=lambda p: (_email(p).get("open") or {}).get("mode")
                or "all", write=_set_open("mode")),
        Setting("email.open-app", "Mail app", kind="choice",
                choices=_mail_apps,
                read=lambda p: (_email(p).get("open") or {}).get("app")
                or "", write=_set_open("app")),
    ]),
    Section("Briefing", [
        _read_switch("email.briefing-trash", "Trash mail you dismiss in "
                     "the briefing", "Dismissed mail goes to the trash too.",
                     "briefing-trash-email"),
    ]),
    Section("Progress by email", [
        Setting("email.progress", "Email me how work is going",
                read=lambda p: bool(_progress(p).get("on")),
                write=_set_progress(on=bool)),
        Setting("email.progress-to", "Send it to", kind="text",
                read=lambda p: _progress(p).get("to") or "",
                write=_set_progress(to=str)),
        Setting("email.progress-account", "Send it from", kind="choice",
                choices=lambda p: [("", "The default account")] + [
                    (str(a), str(a)) for a in _progress(p).get("accounts")
                    or []],
                read=lambda p: _progress(p).get("account") or "",
                write=_set_progress(account=str)),
        Setting("email.progress-kinds", "When",
                "Any of start, plan, ask, end, comma separated.",
                kind="text",
                read=lambda p: _words(_progress(p).get("kinds") or []),
                write=_set_progress(kinds=_listed)),
        Setting("email.progress-test", "Send a test", kind="action",
                write=lambda p, _v: p.run("progress-email", test=True)),
    ]),
])


# --------------------------------------------------------------- Connectors


def _connectors(panel: Panel) -> list[Setting]:
    rows = []
    for server in panel.read("connectors").get("connectors") or []:
        name = str(server.get("name"))
        slug = _slug(name)
        about = str(server.get("why") or server.get("said")
                    or server.get("target") or "")
        rows.append(Setting(
            f"connectors.{slug}", str(server.get("title") or name), about,
            read=lambda p, n=name: any(
                c.get("name") == n and c.get("on")
                for c in p.read("connectors").get("connectors") or []),
            write=lambda p, on, n=name: p.run("connector-switch", n,
                                              on=bool(on))))
        rows.append(Setting(
            f"connectors.{slug}.remove", f"Remove {name}", kind="action",
            write=lambda p, _v, n=name: p.run("connector-remove", n),
            confirm=f"Remove the connector {name}?"))
    return rows


def _printer_choices(panel: Panel) -> list[tuple[str, str]]:
    known = panel.read("printers")
    system = str(known.get("system_default") or "")
    out = [("", f"The computer's own ({system})" if system
            else "The computer's own")]
    for p in (known.get("printers") or []) + (known.get("found") or []):
        out.append((str(p["name"]), str(p["name"]).replace("_", " ")))
    return out


def _printer_rows(panel: Panel) -> list[Setting]:
    known = panel.read("printers")
    rows = []
    if known.get("error"):
        rows.append(Setting("connectors.printers-note", "Printing",
                            kind="info", read=lambda _p, e=known["error"]: e))
    where = {"usb": "Plugged in", "network": "On the network",
             "other": "Set up"}
    for p in known.get("printers") or []:
        name = str(p["name"])
        said = (f"{where.get(p.get('where'), 'Set up')}, "
                f"{p.get('state', 'ready')}"
                + (". Flash prints here." if p.get("default") else "."))
        rows.append(Setting(f"connectors.printer-{_slug(name)}",
                            name.replace("_", " "), kind="info",
                            read=lambda _p, s=said: s))
        rows.append(Setting(
            f"connectors.printer-{_slug(name)}.remove",
            f"Remove {name.replace('_', ' ')}", kind="action",
            write=lambda p_, _v, n=name: p_.run("printer-remove", n),
            confirm=f"Remove the printer {name} from this computer?"))
    for p in known.get("found") or []:
        name = str(p["name"])
        rows.append(Setting(f"connectors.printer-found-{_slug(name)}",
                            name.replace("_", " "), kind="info",
                            read=lambda _p: "Found on the network. Flash "
                            "can print to it as it is."))
    return rows


def _music_rows(panel: Panel) -> list[Setting]:
    rows = []
    for service in panel.read("music-services").get("services") or []:
        said = f"{service.get('state') or ''}. {service.get('said') or ''}"
        rows.append(Setting(f"connectors.music-about-{service['id']}",
                            str(service.get("name") or service["id"]),
                            kind="info", read=lambda _p, s=said: s))
    return rows


def _feeds(panel: Panel) -> list[Setting]:
    rows = []
    for name, url in (panel.read("calendar").get("feeds") or {}).items():
        rows.append(_note(f"connectors.calendar.{_slug(name)}", name,
                          str(url)))
        rows.append(Setting(
            f"connectors.calendar.{_slug(name)}.remove", f"Remove {name}",
            kind="action",
            write=lambda p, _v, n=name: p.run("calendar-feed", n,
                                              remove=True),
            confirm=f"Remove the calendar {name}?"))
    return rows


def _home_sign_in(panel: Panel, form: dict) -> dict:
    """Home Assistant signed in to, and a token for Flash made: its own
    address, or the one found. A two-step code goes in with the rest."""

    url = str(form.get("url") or "").strip()
    if not url:
        found = panel.run("home-setup", "find").get("found") or []
        if not found:
            raise SettingError("No Home Assistant answers here. Give its "
                               "address.")
        url = found[0]["url"]
    said = panel.run("home-setup", "signin", url=url,
                     username=form.get("username", ""),
                     password=form.get("password", ""))
    if said.get("needs") == "code":
        if not str(form.get("code") or "").strip():
            raise SettingError("Home Assistant asks for your two-step code: "
                               "put it in Code and sign in again.")
        said = panel.run("home-setup", "signin", url=url,
                         flow=said.get("flow", ""), code=form.get("code"))
    return said


def _home_owner(panel: Panel, form: dict) -> dict:
    """A new Home Assistant's owner account made, and Flash connected."""

    url = str(form.get("url") or "").strip()
    if not url:
        found = [f for f in panel.run("home-setup", "find").get("found")
                 or [] if f.get("new")]
        if not found:
            raise SettingError("No new Home Assistant answers here. Give "
                               "its address.")
        url = found[0]["url"]
    return panel.run("home-setup", "owner", url=url,
                     fullname=form.get("fullname", ""),
                     username=form.get("username", ""),
                     password=form.get("password", ""))


def _speakers(panel: Panel) -> list[tuple[str, str]]:
    return [("", "None")] + [(str(n), str(n)) for n in
                             panel.read("speakers").get("names") or []]


CONNECTORS = Page("connectors", "Connectors", [
    Section("Connectors", [
        Setting("connectors.add", "Add a connector",
                "A name, and the command or address that starts it.",
                kind="form",
                fields=(Field("name", "Name"),
                        Field("target", "Command or address"),
                        Field("start", "Start in folder", required=False)),
                write=lambda p, f: p.run("connector-add", f["name"],
                                         target=f["target"],
                                         start=f.get("start", ""), env={})),
        Setting("connectors.import", "Import connectors",
                "Paste a config's JSON.", kind="form",
                fields=(Field("json", "JSON"),),
                write=lambda p, f: p.run("connector-import", json=f["json"])),
        Setting("connectors.reload", "Restart every connector",
                kind="action", write=lambda p, _v: p.run("connector-reload")),
    ], rows=_connectors),
    Section("Printers", [
        Setting("connectors.printer", "Print to",
                "Where Flash prints notes, the whiteboard's paper and files "
                "when you don't name a printer.", kind="choice",
                choices=_printer_choices,
                read=lambda p: (lambda k: "" if k.get("default") ==
                                k.get("system_default") else
                                k.get("default") or "")(p.read("printers")),
                write=lambda p, v: p.run("printer-default", v)),
        Setting("connectors.printer-add", "Add a network printer",
                "Its address: a host name, an IP, or ipp://. Most printers "
                "made since 2015 work with no driver.", kind="form",
                fields=(Field("address", "Address"),
                        Field("name", "Name", required=False)),
                write=lambda p, f: p.run("printer-add",
                                         address=f["address"],
                                         printer=f.get("name", ""))),
    ], rows=_printer_rows),
    Section("Calendar", [
        Setting("connectors.calendar-add", "Add a calendar feed",
                "A name and its address (an .ics link).", kind="form",
                fields=(Field("name", "Name"), Field("url", "Address")),
                write=lambda p, f: p.run("calendar-feed", f["name"],
                                         url=f["url"])),
        Setting("connectors.calendar-apple", "This Mac's calendars",
                read=lambda p: bool(p.read("calendar").get("apple")),
                write=lambda p, on: p.run("calendar-apple", _onoff(on)),
                shown=lambda p: bool(p.read("calendar")
                                     .get("apple_available"))),
        Setting("connectors.calendar-google", "Google Calendar",
                "Signed in.", kind="action",
                write=lambda p, _v: p.run("calendar-google", "off"),
                shown=lambda p: bool(p.read("calendar").get("google")),
                confirm="Sign out of Google Calendar?"),
        Setting("connectors.calendar-google-in", "Sign in to Google "
                "Calendar", "Your OAuth client's id and secret. Flash gives "
                "you a link to open.", kind="form",
                fields=(Field("client_id", "Client id"),
                        Field("client_secret", "Client secret",
                              secret=True)),
                write=lambda p, f: p.run("calendar-google", **f),
                shown=lambda p: not p.read("calendar").get("google")
                and not p.read("calendar").get("google_waiting"),
                locked=_server_only),
        Setting("connectors.calendar-google-cancel", "Cancel the Google "
                "Calendar sign-in", "Flash is waiting for you to finish it "
                "in the browser.", kind="action",
                write=lambda p, _v: p.run("calendar-google", "cancel"),
                shown=lambda p: bool(p.read("calendar")
                                     .get("google_waiting"))
                and not p.read("calendar").get("google")),
    ], rows=_feeds),
    Section("Smart home", [
        Setting("connectors.smarthome", "Home Assistant", kind="info",
                read=lambda p: p.read("smarthome").get("url") or
                "Not connected."),
        Setting("connectors.smarthome-install", "Install one here",
                "Home Assistant on this computer, in Docker, which has to "
                "be here first (General, Tools on this computer). Then "
                "make its account below.", kind="action",
                write=lambda p, _v: p.run("home-setup", "install"),
                shown=lambda p: not p.read("smarthome").get("connected"),
                confirm="Install Home Assistant on this computer? The first "
                        "download is about 1.5 GB."),
        Setting("connectors.smarthome-signin", "Sign in", "With your "
                "Home Assistant account: Flash makes a token for itself "
                "and keeps no password. Leave the address empty to use "
                "the one found here.", kind="form",
                fields=(Field("url", "Address", required=False),
                        Field("username", "Username"),
                        Field("password", "Password", secret=True),
                        Field("code", "Code", required=False)),
                write=_home_sign_in,
                shown=lambda p: not p.read("smarthome").get("connected")),
        Setting("connectors.smarthome-owner", "Make its account", "For a "
                "new Home Assistant: its owner account, the one you sign "
                "in to it with.", kind="form",
                fields=(Field("url", "Address", required=False),
                        Field("fullname", "Your name"),
                        Field("username", "Username"),
                        Field("password", "Password", secret=True)),
                write=_home_owner,
                shown=lambda p: not p.read("smarthome").get("connected")),
        Setting("connectors.smarthome-connect", "Connect with a token",
                "Its address and a long-lived token.", kind="form",
                fields=(Field("url", "Address"),
                        Field("token", "Token", secret=True)),
                write=lambda p, f: p.run("smarthome-connect", **f)),
        Setting("connectors.smarthome-off", "Disconnect", kind="action",
                write=lambda p, _v: p.run("smarthome-off"),
                shown=lambda p: bool(p.read("smarthome").get("connected")),
                confirm="Disconnect Home Assistant?"),
        Setting("connectors.speaker", "Default speaker", kind="choice",
                choices=_speakers,
                read=lambda p: p.read("speakers").get("default") or "",
                write=lambda p, v: p.run("speaker-default", v),
                shown=lambda p: bool(p.read("smarthome").get("connected"))),
        Setting("connectors.home-alerts", "Home alerts", kind="choice",
                choices=[("on", "Everything"), ("safety", "Safety only"),
                         ("off", "Off")],
                read=lambda p: p.read("home-alerts").get("level") or "on",
                write=lambda p, v: p.run("home-alerts", v)),
        Setting("connectors.home-alerts-speak", "Say alerts out loud",
                read=lambda p: bool(p.read("home-alerts").get("speak")),
                write=lambda p, on: p.run("home-alerts", speak=bool(on))),
        Setting("connectors.home-alerts-quiet", "Alert quiet hours",
                "Two hours, like 22-7.", kind="text",
                read=lambda p: p.read("home-alerts").get("quiet") or "",
                write=lambda p, v: p.run("home-alerts", quiet=v)),
    ]),
    Section("Music", [
        Setting("connectors.music", "Flash's player", kind="info",
                read=lambda p: p.read("music-outputs").get("ready") or
                "Ready. Plays on Flash Bot, this computer and AirPlay."),
        Setting("connectors.player-shows", "Show the player",
                "The song and its controls, on Flash's page and in paired "
                "apps. Off, music still plays, and stops when you ask. "
                "Flash watches other apps' songs only while every song "
                "shows.", kind="choice",
                choices=[("all", "Every song that plays"),
                         ("own", "Only what Flash plays"), ("off", "Off")],
                read=lambda p: p.read("player-shows").get("shows") or "all",
                write=lambda p, v: p.run("player-shows", str(v))),
        _pref("connectors.music-service", "Music service",
              "Where songs come from when you don't say: Automatic is "
              "Apple Music on a Mac and YouTube Music elsewhere.",
              "music-service", "", _music_services),
        _pref("connectors.music-out", "Play music on",
              "Where music plays when you don't say. Said to Flash Bot, it "
              "plays on Flash Bot.", "music-out", "", _music_outs),
        _pref("connectors.music-after", "When a song ends",
              "Flash's own player plays the next song in its mix, the same "
              "one again, or stops.", "music-after", "",
              [("", "Play the next song"), ("loop", "Play it again"),
               ("stop", "Stop")]),
    ], rows=_music_rows),
])


# ----------------------------------------------------------------- Security


def _browsers(panel: Panel) -> list[Setting]:
    if not panel.served:
        return []
    rows = []
    for device in panel.read("browsers").get("browsers") or []:
        key = str(device.get("id"))
        name = str(device.get("name") or device.get("agent") or key)
        if device.get("this") or device.get("current"):
            name += " (this one)"
        rows.append(Setting(
            f"security.browser.{_slug(key)}", name,
            str(device.get("address") or device.get("seen") or ""),
            kind="text", read=lambda p, n=name: n,
            write=lambda p, v, k=key: p.run("device-rename", k, to=v)))
        rows.append(Setting(
            f"security.browser.{_slug(key)}.out", f"Sign out {name}",
            kind="action",
            write=lambda p, _v, k=key: p.run("sign-out", k),
            confirm=f"Sign {name} out of Flash?"))
    return rows


def _secrets(panel: Panel) -> list[Setting]:
    rows = []
    for name in panel.read("secrets").get("secrets") or []:
        rows.append(Setting(
            f"security.secret.{_slug(name)}", str(name), kind="secret",
            read=lambda p: True,
            write=lambda p, v, n=name: p.run("secret-set", n, value=v)))
        rows.append(Setting(
            f"security.secret.{_slug(name)}.delete", f"Delete {name}",
            kind="action",
            write=lambda p, _v, n=name: p.run("secret-delete", n),
            confirm=f"Delete the secret {name}?"))
    return rows


def _rules(panel: Panel) -> list[Setting]:
    rows = []
    for rule in panel.read("rules").get("rules") or []:
        key = str(rule.get("id"))
        words = str(rule.get("words") or f"{rule.get('verdict')} "
                    f"{rule.get('kind')} {rule.get('match')}")
        rows.append(_note(f"security.rule.{_slug(key)}", words))
        rows.append(Setting(
            f"security.rule.{_slug(key)}.remove", f"Remove: {words}",
            kind="action",
            write=lambda p, _v, k=key: p.run("rules", "remove", id=k)))
    return rows


def _add_rule(panel: Panel, form: dict) -> Any:
    kind = form.get("kind", "").strip().lower()
    verdict = form.get("verdict", "").strip().lower()
    if kind not in ("command", "files"):
        raise SettingError("A rule is for a command or files.")
    if verdict not in ("allow", "ask", "never"):
        raise SettingError("A rule says allow, ask or never.")
    return panel.run("rules", "add", kind=kind, match=form.get("match", ""),
                     verdict=verdict)


SECURITY = Page("security", "Security", [
    Section("Signed-in browsers", [
        Setting("security.remember", "Remember signed-in browsers",
                "Browsers stay signed in when Flash restarts.",
                read=lambda p: bool(p.read("browsers").get("remember")),
                write=lambda p, on: p.run("remember-browsers", _onoff(on))),
        Setting("security.sign-out-others", "Sign out every other browser",
                kind="action", write=lambda p, _v: p.run("sign-out-others"),
                locked=_server_only,
                confirm="Sign out every browser but this one?"),
    ], rows=_browsers),
    Section("Secrets", [
        Setting("security.secret-add", "Add a secret",
                "A name and its value. Flash never shows it again.",
                kind="form",
                fields=(Field("name", "Name"),
                        Field("value", "Value", secret=True)),
                write=lambda p, f: p.run("secret-set", f["name"],
                                         value=f["value"])),
    ], rows=_secrets),
    Section("Rules", [
        Setting("security.rule-add", "Add a rule",
                "What Flash may do without asking, or never.", kind="form",
                fields=(Field("kind", "For (command or files)"),
                        Field("match", "Matching"),
                        Field("verdict", "Verdict (allow, ask or never)")),
                write=_add_rule),
    ], rows=_rules),
])


# ---------------------------------------------------------------- Developer


def _dev_rows(panel: Panel) -> list[Setting]:
    said = panel.read("dev-info")
    rows = []
    for key, label in (("version", "Version"), ("python", "Python"),
                       ("platform", "Platform"), ("flash_dir", "Flash's "
                       "folder"), ("env_file", "Settings file"),
                       ("ollama_host", "Ollama"), ("llamacpp", "llama.cpp")):
        if said.get(key) not in (None, ""):
            rows.append(_note(f"developer.{key}", label, str(said[key])))
    return rows


DEVELOPER = Page("developer", "Developer", [
    Section("This Flash", [
        Setting("developer.llamacpp-forget", "Forget llama.cpp",
                kind="action", write=lambda p, _v: p.run("llamacpp-forget"),
                shown=lambda p: bool(p.read("dev-info").get("llamacpp")),
                confirm="Forget the llama.cpp server?"),
        _pref_switch("developer.mode", "Developer mode",
                     "Shows this tab in the page, and onboarding tools.",
                     "developer", "1", ""),
    ], rows=_dev_rows),
])


# --------------------------------------------------------------- Extensions


LEVELS = (("off", "Off"), ("confirm", "Confirm"), ("ask", "Ask"),
          ("always", "Always ask"))


def _extension_rows(panel: Panel) -> list[Setting]:
    rows = []
    for ext in panel.read("extensions").get("extensions") or []:
        name = str(ext.get("name"))
        values = ext.get("values") or {}
        rows.append(_note(f"extensions.{_slug(name)}",
                          f"{name} {ext.get('version') or ''}".strip(),
                          str(ext.get("description") or "")))
        for item in ext.get("settings") or []:
            if item.get("hidden"):
                continue
            rows.append(_extension_setting(name, item, values))
            if item.get("type") == "button":
                rows.append(_extension_stop(name, item))
        for tool in ext.get("tool_permissions") or []:
            tool_name = str(tool.get("name"))
            own = str(tool.get("own") or "")
            rows.append(Setting(
                f"extensions.{_slug(name)}.tool.{_slug(tool_name)}",
                f"{tool_name}", str(tool.get("description") or ""),
                kind="choice",
                choices=lambda p, o=own: [(v, label + (
                    " (its own)" if v == o else "")) for v, label in LEVELS],
                read=lambda p, t=tool: str(t.get("now") or t.get("own")
                                           or ""),
                write=lambda p, v, n=name, t=tool_name, o=own: p.run(
                    "tool-permission", n, tool=t,
                    level="" if v == o else v)))
        rows.append(Setting(
            f"extensions.{_slug(name)}.remove", f"Remove {name}",
            kind="action",
            write=lambda p, _v, n=name: p.run("extension-remove", n),
            confirm=f"Remove the extension {name}?"))
    return rows


def _pressed(panel: Panel, name: str, key: str) -> bool:
    """Whether the extension NAME's button KEY is still running."""

    return bool(panel.read("extension-press-status", name,
                           id=key).get("running"))


def _extension_stop(name: str, item: dict) -> Setting:
    """In a button's place while it runs: a sign-in waited on in the
    browser, say, given up."""

    key = str(item.get("id"))
    said = str(item.get("button") or item.get("label") or key)
    return Setting(f"extensions.{_slug(name)}.{_slug(key)}.cancel",
                   f"Cancel {said}", "It is still running.", kind="action",
                   write=lambda p, _v: p.run("extension-press-stop", name,
                                             id=key),
                   shown=lambda p: _pressed(p, name, key))


def _extension_setting(name: str, item: dict, values: dict) -> Setting:
    key = str(item.get("id"))
    kind = str(item.get("type") or "text")
    current = values.get(key, item.get("default"))
    id = f"extensions.{_slug(name)}.{_slug(key)}"
    label = str(item.get("label") or key)
    about = str(item.get("help") or "")

    def write(p: Panel, v: Any) -> Any:
        return p.run("extension-setting", name, id=key, value=v)

    if kind == "button":
        said = str(item.get("button") or label)
        return Setting(id, said, about, kind="action",
                       write=lambda p, _v: p.run("extension-press", name,
                                                 id=key),
                       shown=lambda p: not _pressed(p, name, key))
    if kind == "switch":
        return Setting(id, label, about, read=lambda p: bool(current),
                       write=write)
    if kind == "select":
        return Setting(id, label, about, kind="choice",
                       choices=[(str(o), str(o)) for o in
                                item.get("options") or []],
                       read=lambda p: str(current or ""), write=write)
    if kind == "number":
        return Setting(id, label, about, kind="number",
                       low=float(item.get("min") or 0),
                       high=float(item.get("max") or 0),
                       read=lambda p: current, write=write)
    return Setting(id, label, about,
                   kind="secret" if item.get("secret") else "text",
                   read=lambda p: bool(current) if item.get("secret")
                   else str(current or ""), write=write)


def _catalog_rows(panel: Panel) -> list[Setting]:
    rows = []
    for catalog in panel.read("store").get("catalogs") or []:
        count = len(catalog.get("extensions") or [])
        words = (f"{count} extension{'' if count == 1 else 's'}"
                 if catalog.get("ok")
                 else f"Couldn't read it: {catalog.get('problem') or ''}")
        if catalog.get("official"):
            rows.append(_note("extensions.catalog.official",
                              "Approved (XN Software's list)", words))
            continue
        address = str(catalog.get("id") or "")
        rows.append(_note(f"extensions.catalog.{_slug(address)}",
                          str(catalog.get("name") or address),
                          f"{words}. {address}"))
        rows.append(Setting(
            f"extensions.catalog.{_slug(address)}.remove",
            f"Remove {catalog.get('name') or address}", kind="action",
            write=lambda p, _v, a=address: p.run("store-catalog-remove", a),
            confirm=f"Stop showing the catalog at {address}?"))
    return rows


EXTENSIONS = Page("extensions", "Extensions", [
    Section("Extensions", [
        _switch("extensions.updates", "Update extensions by themselves",
                "Extensions from a link update when there's a new version.",
                "extension_updates", "extension-updates-setting"),
    ], rows=_extension_rows),
    Section("Store catalogs", [
        Setting("extensions.catalog.add", "Add a catalog",
                "An https address of a catalog file, or github@owner/repo "
                "with flash-catalog.json at its top. Shown beside Flash's "
                "own in the store.", kind="text",
                read=lambda p: "",
                write=lambda p, v: p.run("store-catalog-add", str(v))),
    ], rows=_catalog_rows),
])


PAGES: list[Page] = [GENERAL, USAGE, MEMORY, EMAIL, CONNECTORS, SECURITY,
                     DEVELOPER, EXTENSIONS]


# ------------------------------------------------------------------ helpers


def page(name: str) -> Optional[Page]:
    lowered = name.strip().lower()
    for found in PAGES:
        if lowered in (found.id, found.title.lower()):
            return found
    return None


def everything(panel: Panel) -> list[tuple[Page, Section, Setting]]:
    found = []
    for each in PAGES:
        for section in each.sections:
            if not _safe_shown_section(section, panel):
                continue
            for setting in section.all(panel):
                found.append((each, section, setting))
    return found


def _safe_shown_section(section: Section, panel: Panel) -> bool:
    try:
        return bool(section.shown(panel))
    except SettingError:
        return True


def find(panel: Panel, words: str) -> Optional[Setting]:
    """The setting with this id, or else the one whose name it is."""

    wanted = words.strip().lower()
    rows = everything(panel)
    for _, _, setting in rows:
        if setting.id == wanted:
            return setting
    for _, _, setting in rows:
        if setting.label.lower() == wanted:
            return setting
    for _, _, setting in rows:
        if setting.id.endswith("." + wanted):
            return setting
    return None


def matches(setting: Setting, section: Section, query: str) -> bool:
    """Whether a search for QUERY finds this setting, as the page's
    search does: every word somewhere in its name, words or section."""

    hay = " ".join((setting.label, setting.about, section.title,
                    setting.id)).lower()
    return all(word in hay for word in query.lower().split())


def commands() -> set[str]:
    """Every word in this module that could name one of the page's
    commands, for keeping the two in step (tests/test_settings_panel.py
    keeps those that are commands)."""

    import inspect
    import re

    source = inspect.getsource(inspect.getmodule(commands))
    return set(re.findall(r'"([a-z][a-z0-9]*(?:-[a-z0-9]+)*)"', source))


# ------------------------------------------------------------ for a phone


def _plain(value: Any) -> Any:
    """VALUE as JSON can carry it."""

    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _plain(v) for k, v in value.items()}
    return str(value)


def describe(panel: Panel, setting: Setting) -> dict:
    """One setting as a phone draws it: what it is, its value and how it
    changes. A secret's value is only whether it is set."""

    shown: dict[str, Any] = {
        "id": setting.id, "label": setting.label, "about": setting.about,
        "kind": setting.kind, "confirm": setting.confirm,
        "lines": setting.lines, "low": setting.low, "high": setting.high,
        "step": setting.step,
        "fields": [{"name": f.name, "label": f.label, "secret": f.secret,
                    "required": f.required} for f in setting.fields],
    }
    try:
        shown["locked"] = setting.locked(panel) or ""
        if setting.kind not in ("action", "form", "browser"):
            value = setting.value(panel)
            shown["value"] = bool(value) if setting.kind == "secret" \
                else _plain(value)
        shown["shows"] = setting.shows(panel)
        if setting.kind == "choice":
            shown["options"] = [[v, label]
                                for v, label in setting.options(panel)]
    except (SettingError, ValueError) as exc:
        shown.update(kind="info", value=str(exc), shows=str(exc),
                     problem=str(exc))
    return shown


def describe_page(panel: Panel, found: Page) -> dict:
    sections = []
    for section in found.sections:
        if not _safe_shown_section(section, panel):
            continue
        rows = [describe(panel, s) for s in section.all(panel)]
        if rows:
            sections.append({"title": section.title, "about": section.about,
                             "settings": rows})
    return {"id": found.id, "title": found.title, "sections": sections}


def contents() -> list[dict]:
    """The pages there are, for a phone's list of them."""

    return [{"id": p.id, "title": p.title} for p in PAGES]


def apply(panel: Panel, page_id: str, setting_id: str, value: Any) -> dict:
    """Changes one setting from a phone: VALUE as JSON brought it (a
    switch's true or false, a choice's value, a number, words, a form's
    fields). What happened in a few words ("said"), and an address to
    open to finish ("open"), as a sign-in gives."""

    found = page(page_id)
    rows = [s for section in (found.sections if found else [])
            if _safe_shown_section(section, panel)
            for s in section.all(panel)] if found else \
        [s for _, _, s in everything(panel)]
    setting = next((s for s in rows if s.id == setting_id), None)
    if setting is None:
        raise SettingError("That setting isn't there any more.")
    if setting.kind in ("info", "browser"):
        raise SettingError(f"{setting.label} can't be changed from here.")
    if setting.kind == "action":
        said = setting.change(panel, None)
    elif setting.kind == "form":
        given = value if isinstance(value, dict) else {}
        form = {f.name: str(given.get(f.name) or "") for f in setting.fields}
        missing = [f.label for f in setting.fields
                   if f.required and not form[f.name].strip()]
        if missing:
            raise SettingError(f"Fill in {', '.join(missing)}.")
        said = setting.change(panel, form)
    elif setting.kind == "switch":
        said = setting.change(panel, bool(value) if isinstance(value, bool)
                              else setting.parse(panel, str(value)))
    elif setting.kind == "secret":
        said = setting.change(panel, str(value or ""))
    else:
        said = setting.change(panel, setting.parse(panel, str(
            value if value is not None else "")))
    panel.forget()
    if isinstance(said, dict):
        for key in ("url", "link"):
            if isinstance(said.get(key), str) and said[key].startswith(
                    "http"):
                return {"said": "Open this to finish.", "open": said[key]}
        for key in ("said", "message", "how"):
            if isinstance(said.get(key), str) and said[key].strip():
                return {"said": said[key].strip()}
    if setting.kind == "action":
        return {"said": f"{setting.label}: done."}
    if setting.kind == "form":
        return {"said": f"{setting.label}: saved."}
    return {"said": f"{setting.label} changed."}
