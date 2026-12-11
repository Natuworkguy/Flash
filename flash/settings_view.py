"""`/settings`: the web page's Settings panel, in the terminal.

Bare `/settings` opens every page of Settings full screen: the pages
across the top, each page's sections down it, and every setting with
how it stands. Arrows move, Enter changes the setting under the cursor,
`/` searches every page at once, as the page's search box does.

It is drawn from settings_panel, the one description of Settings, and
changes them through the page's own commands, so a change here is the
same change, in the same place, as the page's. Without a terminal to
draw on, `/settings` prints the pages instead; `/settings get` and
`/settings set` read and change one setting by its id or name.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Any, Optional

from rich.text import Text

from . import settings_panel as sp
from .theme import ACCENT, BULLET, CURSOR, DIM, DIM_HEX, ERROR, console

HELP = (
    "/settings opens Settings. /settings PAGE opens a page "
    f"({', '.join(p.id for p in sp.PAGES)}); /settings WORDS searches. "
    "/settings get ID and /settings set ID VALUE read and change one "
    "setting; /settings list [PAGE] shows them with their ids."
)

VALUE_WIDTH = 34
OK = "#46a758"


# --------------------------------------------------------------- the panel


@dataclass
class Row:
    """A line of a page: a section's title, or one of its settings."""

    section: sp.Section
    setting: Optional[sp.Setting] = None
    page: Optional[sp.Page] = None
    shows: str = ""
    locked: str = ""


@dataclass
class View:
    """Where the panel is: the page, the row under the cursor, a search,
    and what's being typed or picked."""

    panel: sp.Panel
    page: int = 0
    cursor: int = 0
    top: int = 0
    query: str = ""
    searching: bool = False
    rows: list[Row] = field(default_factory=list)
    loading: bool = True
    busy: str = ""
    said: str = ""
    said_style: str = ""
    # Picking one of a choice's options: (row, options, index).
    picking: Optional[tuple[Row, list, int]] = None
    # A yes or no wanted before a change: (question, what to do on yes).
    asking: Optional[tuple[str, Any]] = None
    # Typing a value: (row, the form's fields left, what's typed so far).
    typing: Optional[tuple[Row, list, dict]] = None
    generation: int = 0

    def settings(self) -> list[int]:
        return [i for i, r in enumerate(self.rows) if r.setting is not None]


def load(view: View) -> list[Row]:
    """The rows to show now: the page's, or every page's that match."""

    panel = view.panel
    rows: list[Row] = []
    if view.query.strip():
        for page, section, setting in sp.everything(panel):
            if sp.matches(setting, section, view.query):
                rows.append(_row(panel, section, setting, page))
        return rows
    page = sp.PAGES[view.page]
    for section in page.sections:
        try:
            if not section.shown(panel):
                continue
        except sp.SettingError:
            pass
        settings = section.all(panel)
        if not settings:
            continue
        rows.append(Row(section, page=page))
        rows += [_row(panel, section, s, page) for s in settings]
    return rows


def _row(panel: sp.Panel, section: sp.Section, setting: sp.Setting,
         page: sp.Page) -> Row:
    try:
        shows = setting.shows(panel)
    except sp.SettingError as exc:
        shows = f"couldn't read: {exc}"
    try:
        locked = setting.locked(panel)
    except sp.SettingError:
        locked = ""
    return Row(section, setting, page, shows, locked)


def _fit(text: str, width: int) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= width else text[:max(0, width - 1)] + "…"


Line = list[tuple[str, str]]


def render_head(view: View) -> list[Line]:
    """The title, the pages and the search: what stays at the top."""

    accent, dim = f"fg:{ACCENT}", f"fg:{DIM_HEX}"
    lines: list[Line] = []
    lines.append([(accent, f"{BULLET} "), ("bold", "Settings"),
                  (dim, f"   changes go to {view.panel.where}"
                   if view.panel._transport is not None else "")])
    lines.append([])

    tabs: list[tuple[str, str]] = [("", " ")]
    for number, page in enumerate(sp.PAGES, start=1):
        here = number - 1 == view.page and not view.query.strip()
        tabs.append((f"{accent} bold underline" if here else dim,
                     f"{number} {page.title}"))
        tabs.append(("", "   "))
    lines.append(tabs)
    if view.searching or view.query:
        lines.append([])
        lines.append([(accent, " / "), ("", view.query),
                      (accent if view.searching else dim,
                       "▏" if view.searching else "")])
    lines.append([])
    return lines


def render_rows(view: View, columns: int) -> tuple[list[Line], int]:
    """The page's sections and settings, and which line the cursor is
    on, for scrolling."""

    accent, dim = f"fg:{ACCENT}", f"fg:{DIM_HEX}"
    lines: list[Line] = []
    at = 0
    if view.loading:
        return [[(dim, "  Loading…")]], 0
    if not view.rows:
        return [[(dim, "  Nothing in Settings matches that."
                  if view.query else "  Nothing here.")]], 0

    label_width = max(20, min(44, columns - VALUE_WIDTH - 10))
    selected = view.cursor
    for index, row in enumerate(view.rows):
        if row.setting is None:
            if lines and lines[-1]:
                lines.append([])
            lines.append([("bold", f" {row.section.title}")])
            continue
        setting = row.setting
        here = index == selected
        label = setting.label
        if view.query and row.page is not None:
            label = f"{label}  ({row.page.title}, {row.section.title})"
        mark = (accent, f"  {CURSOR} ") if here else ("", "    ")
        style = f"{accent} bold" if here else ("" if not row.locked
                                               else dim)
        shown = row.shows
        value_style = dim
        if setting.kind == "switch":
            value_style = f"fg:{OK}" if shown == "on" else dim
        elif setting.kind in ("action", "form"):
            shown = "↵" if here else ""
        elif setting.kind == "browser":
            value_style = f"{dim} italic"
        if shown.startswith("couldn't read"):
            value_style = f"fg:{ERROR}"
        if here:
            at = len(lines)
        lines.append([mark, (style, _fit(label, label_width)
                             .ljust(label_width)), ("", "  "),
                      (value_style, _fit(shown, VALUE_WIDTH))])
        if view.picking and view.picking[0] is row:
            _, options, at = view.picking
            lines.append([])
            for number, (value, words) in enumerate(options):
                on = number == at
                now = value == str(setting.value(view.panel)) \
                    if setting.read else False
                lines.append([
                    ("", "        "),
                    (accent, f"{CURSOR} ") if on else ("", "  "),
                    (f"{accent} bold" if on else "", _fit(words, 60)),
                    (dim, "  (now)" if now else ""),
                ])
            lines.append([])
    return lines, at


def footer(view: View, columns: int) -> list[list[tuple[str, str]]]:
    """What the selected setting is, what was just said, and the keys."""

    accent, dim = f"fg:{ACCENT}", f"fg:{DIM_HEX}"
    out: list[list[tuple[str, str]]] = [[(dim, "─" * max(10, columns - 2))]]
    row = current(view)
    if row is not None and row.setting is not None:
        about = row.setting.about or ""
        if row.locked:
            about = (about + " " + row.locked).strip()
        out.append([("bold", f" {row.setting.label}")])
        out.append([(dim, " " + _fit(about, columns - 3))]
                   if about else [])
        if row.setting.kind in ("text",) and len(row.shows) > VALUE_WIDTH:
            out.append([("", " " + _fit(row.shows, columns - 3))])
    out.append([])
    if view.busy:
        out.append([(accent, f" {view.busy}")])
    elif view.asking:
        out.append([(accent, f" {view.asking[0]} "), ("bold", "y"),
                    (dim, " or "), ("bold", "n")])
    elif view.said:
        words = " " + _fit(view.said, columns - 3)
        out.append([(view.said_style or dim, words)])
    else:
        out.append([])
    out.append([])
    if view.typing:
        keys = "enter saves   esc cancels"
        if view.typing[0].setting is not None and view.typing[0].setting \
                .lines:
            keys = "ctrl-s saves   esc cancels   enter is a new line"
    elif view.picking:
        keys = "↑↓ pick   enter chooses   esc goes back"
    elif view.searching:
        keys = "type to search every page   ↓ or enter goes to results   " \
            "esc clears"
    else:
        keys = ("↑↓ move   ←→ pages   enter changes   +- numbers   "
                "/ search   r reloads   q closes")
    out.append([(dim, " " + keys)])
    return out


def current(view: View) -> Optional[Row]:
    if 0 <= view.cursor < len(view.rows):
        return view.rows[view.cursor]
    return None


def move(view: View, step: int) -> None:
    spots = view.settings()
    if not spots:
        return
    if view.cursor not in spots:
        view.cursor = spots[0] if step >= 0 else spots[-1]
        return
    at = spots.index(view.cursor)
    view.cursor = spots[max(0, min(len(spots) - 1, at + step))]


def run(panel: Optional[sp.Panel] = None, page: str = "",
        query: str = "") -> None:
    """Open the panel full screen until it is closed."""

    from prompt_toolkit.application import Application
    from prompt_toolkit.application.current import get_app
    from prompt_toolkit.buffer import Buffer
    from prompt_toolkit.filters import Condition
    from prompt_toolkit.key_binding import KeyBindings
    from prompt_toolkit.layout import (
        ConditionalContainer,
        HSplit,
        Layout,
        Window,
    )
    from prompt_toolkit.layout.controls import (
        BufferControl,
        FormattedTextControl,
    )
    from prompt_toolkit.layout.processors import (
        BeforeInput,
        ConditionalProcessor,
        PasswordProcessor,
    )

    from .theme import screen_to_itself

    view = View(panel or sp.Panel(), query=query)
    found = sp.page(page) if page else None
    if found is not None:
        view.page = sp.PAGES.index(found)
    secret = [False]
    box = Buffer(multiline=Condition(
        lambda: bool(view.typing and view.typing[0].setting is not None
                     and view.typing[0].setting.lines
                     and not view.typing[1])))

    def refresh(keep: bool = True) -> None:
        """Read the page again, in the background."""

        view.generation += 1
        number = view.generation
        wanted = current(view)
        wanted_id = wanted.setting.id if wanted and wanted.setting else ""
        view.loading = not keep or not view.rows

        def work() -> None:
            try:
                rows = load(view)
            except sp.SettingError as exc:
                rows = []
                tell(str(exc), f"fg:{ERROR}")
            if number != view.generation:
                return
            view.rows = rows
            view.loading = False
            spots = view.settings()
            view.cursor = next(
                (i for i in spots if rows[i].setting.id == wanted_id),
                view.cursor if view.cursor in spots else
                (spots[0] if spots else 0))
            invalidate()

        threading.Thread(target=work, daemon=True).start()
        invalidate()

    def invalidate() -> None:
        try:
            get_app().invalidate()
        except Exception:  # noqa: BLE001, S110 -- not running yet
            pass

    def tell(words: str, style: str = "") -> None:
        view.said, view.said_style = words, style

    def change(row: Row, value: Any) -> None:
        """Make the change in the background, then read the page again."""

        setting = row.setting
        view.busy = f"Changing {setting.label}…"
        invalidate()

        def work() -> None:
            try:
                said = setting.change(view.panel, value)
            except (sp.SettingError, ValueError) as exc:
                tell(str(exc), f"fg:{ERROR}")
            except Exception as exc:  # noqa: BLE001 -- shown, not raised
                tell(f"{setting.label} didn't change: {exc}", f"fg:{ERROR}")
            else:
                tell(outcome(setting, said), f"fg:{OK}")
            view.busy = ""
            refresh()

        threading.Thread(target=work, daemon=True).start()

    def maybe(row: Row, value: Any) -> None:
        question = row.setting.confirm
        if question and not (row.setting.kind == "switch" and not value):
            view.asking = (question, lambda: change(row, value))
        else:
            change(row, value)

    def start_typing(row: Row) -> None:
        setting = row.setting
        if setting.kind == "form":
            fields = list(setting.fields)
        else:
            fields = []
        view.typing = (row, fields, {})
        start_field()

    def start_field() -> None:
        row, fields, _ = view.typing
        setting = row.setting
        if fields:
            secret[0] = fields[0].secret
            box.reset()
        else:
            secret[0] = setting.kind == "secret"
            text = "" if setting.kind == "secret" else str(
                setting.value(view.panel) or "")
            box.reset()
            box.insert_text(text)
        get_app().layout.focus(edit)

    def field_label() -> str:
        if not view.typing:
            return ""
        row, fields, _ = view.typing
        name = fields[0].label if fields else row.setting.label
        return f" {name}: "

    def submit() -> None:
        row, fields, filled = view.typing
        typed = box.text
        if fields:
            here = fields.pop(0)
            if here.required and not typed.strip():
                tell(f"{here.label} is needed.", f"fg:{ERROR}")
                fields.insert(0, here)
                return
            filled[here.name] = typed.strip() if not here.secret else typed
            if fields:
                start_field()
                return
            value: Any = filled
        else:
            try:
                value = row.setting.parse(view.panel, typed) \
                    if row.setting.kind == "number" else typed
            except sp.SettingError as exc:
                tell(str(exc), f"fg:{ERROR}")
                return
        stop_typing()
        maybe(row, value)

    def stop_typing() -> None:
        view.typing = None
        box.reset()
        get_app().layout.focus(main)

    def activate(row: Row) -> None:
        setting = row.setting
        if setting is None:
            return
        if row.locked:
            tell(row.locked, f"fg:{ERROR}")
            return
        kind = setting.kind
        if kind == "browser":
            tell("The page keeps this in each browser: set it in the page.")
        elif kind == "info":
            tell(row.shows)
        elif kind == "switch":
            maybe(row, not setting.value(view.panel))
        elif kind == "choice":
            options = setting.options(view.panel)
            if not options:
                tell("There's nothing to pick yet.")
                return
            now = str(setting.value(view.panel))
            at = next((i for i, (v, _) in enumerate(options) if v == now), 0)
            view.picking = (row, options, at)
        elif kind == "action":
            if setting.confirm:
                view.asking = (setting.confirm, lambda: change(row, None))
            else:
                change(row, None)
        elif kind in ("text", "secret", "number", "form"):
            start_typing(row)

    def nudge(sign: int) -> None:
        row = current(view)
        if row is None or row.setting is None \
                or row.setting.kind != "number" or row.locked:
            return
        setting = row.setting
        try:
            now = float(setting.value(view.panel) or 0)
        except (TypeError, ValueError):
            now = setting.low
        value = round(now + sign * setting.step, 4)
        if setting.high > setting.low:
            value = max(setting.low, min(setting.high, value))
        if float(setting.step).is_integer():
            value = int(value)
        change(row, value)

    browsing = Condition(lambda: not view.typing and not view.picking
                         and not view.asking and not view.searching)
    keys = KeyBindings()

    @keys.add("up", filter=browsing)
    @keys.add("k", filter=browsing)
    def _up(_e) -> None:
        move(view, -1)

    @keys.add("down", filter=browsing)
    @keys.add("j", filter=browsing)
    def _down(_e) -> None:
        move(view, 1)

    @keys.add("pageup", filter=browsing)
    def _page_up(_e) -> None:
        move(view, -10)

    @keys.add("pagedown", filter=browsing)
    def _page_down(_e) -> None:
        move(view, 10)

    def to_page(number: int) -> None:
        view.query = ""
        view.page = number % len(sp.PAGES)
        view.cursor = view.top = 0
        view.rows = []
        tell("")
        refresh(keep=False)

    @keys.add("right", filter=browsing)
    @keys.add("tab", filter=browsing)
    @keys.add("l", filter=browsing)
    def _next(_e) -> None:
        to_page(view.page + 1)

    @keys.add("left", filter=browsing)
    @keys.add("s-tab", filter=browsing)
    @keys.add("h", filter=browsing)
    def _back(_e) -> None:
        to_page(view.page - 1)

    for number in range(1, len(sp.PAGES) + 1):
        @keys.add(str(number), filter=browsing)
        def _jump(_e, n=number) -> None:
            to_page(n - 1)

    @keys.add("enter", filter=browsing)
    @keys.add(" ", filter=browsing)
    def _enter(_e) -> None:
        row = current(view)
        if row is not None:
            tell("")
            activate(row)

    @keys.add("+", filter=browsing)
    @keys.add("=", filter=browsing)
    def _more(_e) -> None:
        nudge(1)

    @keys.add("-", filter=browsing)
    def _less(_e) -> None:
        nudge(-1)

    @keys.add("r", filter=browsing)
    def _reload(_e) -> None:
        view.panel.forget()
        tell("")
        refresh()

    @keys.add("/", filter=browsing)
    def _search(_e) -> None:
        view.searching = True
        tell("")

    @keys.add("q", filter=browsing)
    @keys.add("escape", filter=browsing)
    @keys.add("c-c")
    @keys.add("c-d", filter=browsing)
    def _quit(event) -> None:
        event.app.exit()

    searching = Condition(lambda: view.searching)

    @keys.add("<any>", filter=searching)
    def _search_type(event) -> None:
        if len(event.data) == 1 and event.data.isprintable():
            view.query += event.data
            view.cursor = 0
            refresh(keep=False)

    @keys.add("backspace", filter=searching)
    def _search_erase(_e) -> None:
        view.query = view.query[:-1]
        view.cursor = 0
        refresh(keep=False)

    @keys.add("enter", filter=searching)
    @keys.add("down", filter=searching)
    def _search_done(_e) -> None:
        view.searching = False
        spots = view.settings()
        if spots:
            view.cursor = spots[0]

    @keys.add("escape", filter=searching)
    def _search_clear(_e) -> None:
        view.searching = False
        view.query = ""
        view.cursor = 0
        refresh(keep=False)

    picking = Condition(lambda: bool(view.picking))

    @keys.add("up", filter=picking)
    def _pick_up(_e) -> None:
        row, options, at = view.picking
        view.picking = (row, options, (at - 1) % len(options))

    @keys.add("down", filter=picking)
    def _pick_down(_e) -> None:
        row, options, at = view.picking
        view.picking = (row, options, (at + 1) % len(options))

    @keys.add("enter", filter=picking)
    @keys.add(" ", filter=picking)
    def _pick(_e) -> None:
        row, options, at = view.picking
        view.picking = None
        maybe(row, options[at][0])

    @keys.add("escape", filter=picking)
    @keys.add("q", filter=picking)
    def _pick_back(_e) -> None:
        view.picking = None

    asking = Condition(lambda: bool(view.asking))

    @keys.add("y", filter=asking)
    @keys.add("Y", filter=asking)
    def _yes(_e) -> None:
        _, then = view.asking
        view.asking = None
        then()

    @keys.add("<any>", filter=asking)
    def _no(_e) -> None:
        view.asking = None
        tell("Left as it was.")

    typing = Condition(lambda: bool(view.typing))

    @keys.add("escape", filter=typing, eager=True)
    def _type_cancel(_e) -> None:
        stop_typing()
        tell("Left as it was.")

    @keys.add("c-s", filter=typing)
    @keys.add("escape", "enter", filter=typing)
    def _type_save(_e) -> None:
        submit()

    @keys.add("enter", filter=typing & ~Condition(
        lambda: box.multiline()))
    def _type_enter(_e) -> None:
        submit()

    def body() -> list:
        columns, height = _size()
        head = render_head(view)
        rows, at = render_rows(view, columns)
        below = footer(view, columns)
        # The rows scroll under the head so the cursor stays in sight,
        # with a line of room above and below it.
        space = max(3, height - len(head) - len(below)
                    - (3 if view.typing else 0))
        if at < view.top + 1:
            view.top = max(0, at - 1)
        elif at > view.top + space - 2:
            view.top = at - space + 2
        view.top = max(0, min(view.top, max(0, len(rows) - space)))
        shown = rows[view.top:view.top + space]
        shown += [[] for _ in range(space - len(shown))]
        out: list[tuple[str, str]] = []
        for line in head + shown + below:
            out += line
            out.append(("", "\n"))
        return out[:-1]

    def _size() -> tuple[int, int]:
        try:
            size = get_app().output.get_size()
            return size.columns, size.rows
        except Exception:  # noqa: BLE001 -- before the app runs
            return 100, 40

    main = Window(FormattedTextControl(body, focusable=True),
                  always_hide_cursor=True, wrap_lines=False)
    masked = ConditionalProcessor(PasswordProcessor(),
                                  Condition(lambda: bool(secret[0])))
    label = BeforeInput(lambda: field_label(), style=f"fg:{ACCENT} bold")
    edit = Window(BufferControl(box, input_processors=[label, masked]),
                  height=lambda: 6 if box.multiline() else 1,
                  wrap_lines=True)
    layout = Layout(HSplit([
        main,
        ConditionalContainer(Window(height=1), filter=typing),
        ConditionalContainer(edit, filter=typing),
    ]), focused_element=main)
    app: Application = Application(layout=layout, key_bindings=keys,
                                   full_screen=True, erase_when_done=True,
                                   mouse_support=False)
    refresh(keep=False)
    with screen_to_itself():
        app.run()


def outcome(setting: sp.Setting, said: Any) -> str:
    """What to say once SETTING changed, from what the command said."""

    if isinstance(said, dict):
        for key in ("url", "link"):
            if isinstance(said.get(key), str) and said[key].startswith(
                    "http"):
                return f"Open this to finish: {said[key]}"
        for key in ("said", "message", "how"):
            if isinstance(said.get(key), str) and said[key].strip():
                return said[key].strip()
    if setting.kind == "action":
        return f"{setting.label}: done."
    if setting.kind == "form":
        return f"{setting.label}: saved."
    return f"{setting.label} changed."


# ------------------------------------------------------------ without one


def print_pages(panel: sp.Panel, page: str = "", query: str = "",
                ids: bool = False) -> None:
    """Settings as text: one page, every page, or what a search finds."""

    pages = [sp.page(page)] if page and sp.page(page) else sp.PAGES
    console.print(Text(f"Settings, from {panel.where}", style="bold"))
    for each in pages:
        printed_page = False
        for section in each.sections:
            try:
                if not section.shown(panel):
                    continue
            except sp.SettingError:
                pass
            settings = [s for s in section.all(panel)
                        if not query or sp.matches(s, section, query)]
            if not settings:
                continue
            if not printed_page:
                console.print()
                console.print(Text(each.title, style=f"bold {ACCENT}"))
                printed_page = True
            console.print()
            console.print(Text(f"  {section.title}", style="bold"))
            for setting in settings:
                try:
                    shows = setting.shows(panel)
                except sp.SettingError as exc:
                    shows = f"couldn't read: {exc}"
                line = Text(f"    {setting.label}")
                if shows:
                    line.append(f"  {_fit(shows, 60)}", style=DIM)
                if ids:
                    line.append(f"  [{setting.id}]", style=DIM)
                console.print(line)


def command(words: str, panel: Optional[sp.Panel] = None,
            can_draw: Optional[bool] = None) -> None:
    """`/settings ...` as typed: WORDS is what follows the command."""

    from .theme import error as show_error

    panel = panel or sp.Panel()
    words = words.strip()
    first, _, rest = words.partition(" ")
    lowered = first.lower()
    if can_draw is None:
        from .models import can_pick

        can_draw = can_pick()
    try:
        if lowered in ("help", "?"):
            console.print(Text(HELP, style=DIM))
        elif lowered == "get":
            if not rest.strip():
                raise sp.SettingError("Say which setting: /settings get ID.")
            setting = _named(panel, rest)
            console.print(_line(panel, setting))
        elif lowered == "set":
            name, value = _split_set(panel, rest)
            setting = _named(panel, name)
            if setting.kind in ("action", "form", "info", "browser"):
                raise sp.SettingError(
                    f"{setting.label} isn't set with words: open /settings.")
            said = setting.change(panel, setting.parse(panel, value))
            panel.forget()
            console.print(_line(panel, setting))
            note = outcome(setting, said)
            if not note.endswith(" changed."):
                console.print(Text(note, style=DIM))
        elif lowered in ("list", "ls"):
            print_pages(panel, page=rest.strip(), ids=True)
        elif not can_draw:
            found = sp.page(words) if words else None
            print_pages(panel, page=found.id if found else "",
                        query="" if found else words, ids=True)
        else:
            found = sp.page(words) if words else None
            run(panel, page=found.id if found else "",
                query="" if found or not words else words)
    except sp.SettingError as exc:
        show_error(str(exc))


def _named(panel: sp.Panel, words: str) -> sp.Setting:
    setting = sp.find(panel, words)
    if setting is None:
        raise sp.SettingError(
            f"No setting is called {words.strip()!r}. /settings list shows "
            "them with their ids.")
    return setting


def _split_set(panel: sp.Panel, words: str) -> tuple[str, str]:
    """`set ID VALUE`: the id is one word; a name may be several, so the
    longest start of WORDS that names a setting is the name."""

    words = words.strip()
    if not words:
        raise sp.SettingError("Say which setting and what to: /settings set "
                              "ID VALUE.")
    parts = words.split()
    for cut in range(len(parts) - 1, 0, -1):
        name = " ".join(parts[:cut])
        if sp.find(panel, name) is not None:
            return name, " ".join(parts[cut:])
    if sp.find(panel, words) is not None:
        return words, ""
    return parts[0], " ".join(parts[1:])


def _line(panel: sp.Panel, setting: sp.Setting) -> Text:
    line = Text(f"{setting.label}: ", style="bold")
    line.append(setting.shows(panel) or "(nothing)", style=ACCENT)
    line.append(f"  [{setting.id}]", style=DIM)
    return line
