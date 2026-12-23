"""Shared terminal theme for Flash CLI.

Centralizes the color palette and the "tool call" line format (a bulleted
header line followed by an indented result) so ai.py and tools.py render
consistently through one Console instance.
"""

import json
import os
import sys
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any, Optional

from prompt_toolkit.formatted_text import StyleAndTextTuples
from rich.cells import cell_len
from rich.console import Console
from rich.control import Control
from rich.live import Live as _RichLive
from rich.markdown import Markdown
from rich.text import Text

from . import progress
from .loaders import BUILTIN as BUILTIN_LOADERS
from .loaders import Loader
from .loaders import chosen as chosen_loader
from .loaders import find as find_loader

ACCENT = "#d97757"
DIM = "grey62"
ERROR = "#e5484d"
WARN = "#d9a63f"
DIFF_ADD = "#3fb950"
DIFF_DEL = "#e5484d"


# The dock: the input box and status bar, kept at the foot of the screen
# while a turn runs (repl_input.Dock). Output reaches the screen above it
# through prompt_toolkit, which draws the dock again underneath, but a
# question read with input(), or a Live redrawing its rows in place,
# needs the terminal to itself: those step the dock aside while they
# run, and it comes back, typing and all, when they are done.
_dock = None


def set_dock(dock) -> None:
    global _dock
    _dock = dock


def dock_active() -> bool:
    return _dock is not None


def current_dock():
    return _dock


@contextmanager
def screen_to_itself() -> Iterator[None]:
    """The terminal without the dock, for as long as this runs."""

    dock = _dock
    if dock is None:
        yield
        return
    dock.pause()
    try:
        yield
    finally:
        dock.resume()


class Live(_RichLive):
    """A Live that steps the dock aside while it runs."""

    _holding = False

    def start(self, refresh: bool = False) -> None:
        if _dock is not None and not self._holding:
            self._holding = True
            _dock.pause()
        super().start(refresh)

    def stop(self) -> None:
        try:
            super().stop()
        finally:
            if self._holding:
                self._holding = False
                if _dock is not None:
                    _dock.resume()


class _HeldStatus:
    """console.status(), with the dock stepped aside while it shows."""

    def __init__(self, status) -> None:
        self._status = status
        self._held = None

    def __enter__(self):
        self._held = screen_to_itself()
        self._held.__enter__()
        self._status.__enter__()
        return self

    def __exit__(self, *exc) -> None:
        try:
            self._status.__exit__(*exc)
        finally:
            self._held.__exit__(*exc)

    def __getattr__(self, name):
        return getattr(self._status, name)


class ScreenConsole(Console):
    """The console, keeping a copy of what it has left on screen.

    A terminal that changes shape rewraps what it shows at the width it
    was printed for, the prompt's frame included, and nothing can put
    that right in place. So after a resize the screen is wiped and
    everything since it was last cleared is printed again, at the width
    the terminal is now. This is where that copy comes from.

    Only what stays counts: a Live's frames are drawn through render
    hooks and wiped again, and the newline it writes on the way out
    goes with them when it was transient.
    """

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.transcript: list = []
        self._not_keeping = 0

    @contextmanager
    def unkept(self) -> Iterator[None]:
        """Output in here is not kept, whatever path it takes."""

        self._not_keeping += 1
        try:
            yield
        finally:
            self._not_keeping -= 1

    def status(self, *args, **kwargs):
        return _HeldStatus(super().status(*args, **kwargs))

    # Whether a question has stepped the dock aside, for typed() to
    # bring it back once the answer is in.
    asking = False

    def print(self, *objects, **kwargs) -> None:
        # Printed with no line end, under the dock, it is a question:
        # the answer goes on the same line, typed into the terminal, so
        # the dock steps aside first.
        if (_dock is not None and kwargs.get("end") == ""
                and not self.asking):
            self.asking = True
            _dock.pause()
        if not (objects and all(isinstance(o, Control) for o in objects)):
            self.keep(("print", objects, kwargs))
        super().print(*objects, **kwargs)

    def line(self, count: int = 1) -> None:
        # Only Live calls this, to step past its frame, and a transient
        # one wipes the step along with the frame.
        with self.unkept():
            super().line(count)

    def begin_capture(self) -> None:
        self._not_keeping += 1
        super().begin_capture()

    def end_capture(self) -> str:
        self._not_keeping -= 1
        return super().end_capture()

    def keep(self, item) -> None:
        """Note down something that reached the screen.

        A string is raw text, as a subprocess or the terminal's own echo
        of typed input left it. A callable is run again, see draw().
        Anything else is a renderable, or a ("print", objects, kwargs)
        call to make again.
        """

        if not self._not_keeping:
            self.transcript.append(item)

    def draw(self, paint: Callable[[], None]) -> None:
        """Run `paint` now, and again in place of what it printed on a redraw.

        For output measured against the terminal, which kept as printed
        would come back at the width it was printed for: `paint` gets
        to measure again.
        """

        self.keep(paint)
        with self.unkept():
            paint()

    def echo(self, text: str) -> None:
        """Write raw text, keeping it."""

        self.keep(text)
        with self.unkept():
            self.file.write(text)
            self.file.flush()

    def forget(self) -> None:
        """The screen was cleared, so there is nothing on it to redraw."""

        self.transcript = []

    def rendered(self) -> str:
        """Everything kept, as it prints at the terminal's current size."""

        parts = []

        for item in self.transcript:
            if isinstance(item, str):
                parts.append(item)
                continue

            with self.capture() as capture:
                if isinstance(item, tuple) and item[:1] == ("print",):
                    super().print(*item[1], **item[2])
                elif callable(item):
                    item()
                else:
                    super().print(item)

            parts.append(capture.get())

        return "".join(parts)

    def replay(self) -> None:
        """Print everything kept again, at the terminal's current size.

        In one write, so the terminal takes it in as one change rather
        than scrolling through the conversation a print at a time.
        """

        self.file.write(self.rendered())
        self.file.flush()


console = ScreenConsole()


def loader_frame(elapsed: float, loader: "Optional[Loader]" = None) -> str:
    """The loader's frame ELAPSED seconds in: LOADER's, or the one the
    LOADER setting picks, in its own glyphs where the terminal can show
    them and in ASCII where it cannot."""

    if loader is None:
        loader = find_loader(chosen_loader()) or BUILTIN_LOADERS[0]
    return loader.frame(elapsed, can_encode("".join(loader.frames)))


def can_encode(text: str) -> bool:
    encoding = getattr(sys.stdout, "encoding", None) or "utf-8"
    try:
        text.encode(encoding)
        return True
    except (UnicodeEncodeError, LookupError):
        return False


# Some Windows terminals (older cmd.exe/PowerShell hosts, mintty/git-bash)
# report a non-UTF8 stdout encoding and raise UnicodeEncodeError on these
# glyphs instead of substituting a fallback, crashing the whole process.
# Fall back to plain ASCII there rather than risk that.
_UNICODE_OK = can_encode("✻⏺⎿❯…●━─")

SPARKLE = "✻" if _UNICODE_OK else "*"      # ✻
BULLET = "⏺" if _UNICODE_OK else "*"        # ⏺
BRANCH = "⎿" if _UNICODE_OK else "L"        # ⎿
CHEVRON = "❯" if _UNICODE_OK else ">"       # ❯
ELLIPSIS = "…" if _UNICODE_OK else "..."    # …
CURSOR = "●" if _UNICODE_OK else "."        # ●
BAR_FULL = "━" if _UNICODE_OK else "#"      # ━
BAR_EMPTY = "─" if _UNICODE_OK else "-"     # ─

# Its own check: a console can carry every glyph above and still
# choke on this one.
MIDDOT = "·" if can_encode("·") else "-"   # ·

# Plan checkboxes, kept on their own encoding check: a terminal can carry
# the glyphs above and still choke on these.
_BOXES_OK = can_encode("☒☐")
CHECK_DONE = "☒" if _BOXES_OK else "[x]"    # ☒
CHECK_TODO = "☐" if _BOXES_OK else "[ ]"    # ☐

_MARKS_OK = can_encode("✓✗⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏")
TICK = "✓" if _MARKS_OK else "+"
CROSS = "✗" if _MARKS_OK else "x"
SPINNER_FRAMES = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏" if _MARKS_OK else "|/-\\"

# Raw ANSI escapes for text fed straight into input()/print(), where rich
# markup can't reach (e.g. the interactive prompt string).
_ACCENT_RGB = (217, 119, 87)
ACCENT_ANSI = f"\033[38;2;{_ACCENT_RGB[0]};{_ACCENT_RGB[1]};{_ACCENT_RGB[2]}m"
DIM_ANSI = "\033[38;5;244m"
# DIM as a hex literal (see _REST_RGB), for prompt_toolkit style
# strings, which take neither rich's style names nor raw escapes.
DIM_HEX = "#949494"
RESET_ANSI = "\033[0m"


def ansi(colour: str) -> str:
    """A truecolour escape for a "#rrggbb" string.

    For text fed straight into a prompt string, where rich's styles
    and prompt_toolkit's style classes both fall outside.
    """

    value = colour.lstrip("#")
    red, green, blue = (int(value[at:at + 2], 16) for at in (0, 2, 4))

    return f"\033[38;2;{red};{green};{blue}m"


# What a sink answers: whether it took the output, for most kinds; for
# a question ("debate-poll"), its answer.
ToolSink = Callable[[str, str, str], Any]

_capture = threading.local()


@contextmanager
def capture_tool_output(sink: ToolSink) -> Iterator[None]:
    """Send this thread's tool_line/tool_result/tool_diff output to SINK.

    SINK gets (kind, text, style) with kind "line", "result" or "diff".
    A sub-agent's tools run on a background thread; printing there would
    land in the middle of whatever the main loop is drawing.
    """

    # Nested, as a spark asked something mid-shift is, the outer one
    # gets its sink back when the inner one is done.
    before = getattr(_capture, "sink", None)
    _capture.sink = sink
    try:
        yield
    finally:
        _capture.sink = before


def _sink() -> Optional[ToolSink]:
    return getattr(_capture, "sink", None)


Answerer = Callable[[str], str]


@contextmanager
def answer_from(answerer: Answerer) -> Iterator[None]:
    """Send this thread's y/n questions to ANSWERER instead of stdin.

    ANSWERER gets the question and returns the answer typed, lowered.
    The web UI runs a turn on a thread of its own and asks the browser;
    reading the terminal from there would hang on a keypress nobody is
    going to make.
    """

    before = getattr(_capture, "answerer", None)
    _capture.answerer = answerer
    try:
        yield
    finally:
        _capture.answerer = before


def someone_to_ask() -> bool:
    """Whether a yes-or-no question on this thread reaches the user: the
    web page asking for this turn, or the terminal itself. A sub-agent's
    or a spark's thread, whose output goes to a log, has nobody there."""

    return getattr(_capture, "answerer", None) is not None or (
        _sink() is None)


UNATTENDED_WHY = ("Nobody was there to say yes, and the user's setting "
                  "denies permission requests in work that runs on its "
                  "own. Carry on without it, or say what it needs.")


def deny_unattended() -> bool:
    """Whether a permission request with nobody there to answer (a spark's
    shift, a sub-agent, anything running on its own) is denied at once
    rather than waiting for the user: their switch in Settings."""

    from . import sparks  # deferred: it imports this module

    return sparks._saved_on(  # pylint: disable=W0212
        "DENY_UNATTENDED_ASKS",
        (os.environ.get("DENY_UNATTENDED_ASKS") or "0").strip()
        not in ("", "0", "off", "false", "no"))


def remote_answer(question: str) -> Optional[str]:
    """The answer from this thread's answerer, or None to ask here.
    Asked from the terminal and the web alike, it is where a turn is
    known to be waiting on the user."""

    progress.ask(question)
    answerer = getattr(_capture, "answerer", None)

    if answerer is None:
        if _sink() is not None and deny_unattended():
            # Nobody is here to answer (a spark's shift, a sub-agent, a
            # job on its own), and the user said to deny such asks
            # rather than wait: a no, at once.
            _capture.why = UNATTENDED_WHY
            return "n"
        return None

    said, _, why = (answerer(question) or "").strip().partition("\n")
    _capture.why = why.strip()
    return said.strip().lower()


def set_denial_why(why: str) -> None:
    _capture.why = why


def offer_draft(draft: Optional[dict]) -> None:
    """The message the next question on this thread asks to send, for an
    answerer that can show it to be changed first (see drafts.py). None
    takes it back, once the question is answered."""

    _capture.offered = dict(draft) if draft else None


def offer_rule(proposal: Optional[dict]) -> None:
    """The standing rule (see rules.py) an Always allow beside the next
    question on this thread would keep. None takes it back."""

    _capture.rule = dict(proposal) if proposal else None


def offered_rule() -> Optional[dict]:
    """The rule offered beside the question being asked now, if any."""

    rule = getattr(_capture, "rule", None)
    return dict(rule) if rule else None


def offered_draft() -> Optional[dict]:
    """The draft offered beside the question being asked now, if any."""

    offered = getattr(_capture, "offered", None)
    return dict(offered) if offered else None


def set_edited_draft(draft: Optional[dict]) -> None:
    """The draft as the user changed it before they said yes."""

    _capture.edited = dict(draft) if draft else None


def edited_draft() -> Optional[dict]:
    """The draft as the user sent it, when they changed it: once, then it
    is gone."""

    edited = getattr(_capture, "edited", None)
    _capture.edited = None
    return edited


def denial_why() -> str:
    """Why the user said no to the last question on this thread, if they
    said: once, then it is gone."""

    why = getattr(_capture, "why", "") or ""
    _capture.why = ""
    return why


# Past this many lines a tool's output is cut down on screen, since a
# test run or a directory listing would otherwise push the reply that
# follows off the top. The model always gets the whole of it.
COLLAPSE_AFTER = 12
COLLAPSED_LINES = 5

EXPAND_HINT = "ctrl+o to expand"

# The outputs that were cut this turn, as (tool line, whole output),
# for Ctrl+O to print in full.
_collapsed: list[tuple[str, str]] = []
_last_label = ""


def collapsed() -> list[tuple[str, str]]:
    return list(_collapsed)


def clear_collapsed() -> None:
    """Forget the cut outputs, once a new turn starts making its own."""

    _collapsed.clear()
    forget_expanded()


def tool_line(label: str) -> None:
    """Print a tool-invocation header, e.g. '⏺ Bash(ls -la)'."""

    global _last_label

    sink = _sink()
    if sink:
        sink("line", label, "")
        return

    _last_label = label

    line = Text()
    line.append(f"{BULLET} ", style=ACCENT)
    line.append(label)
    console.print(line)


def capturing() -> bool:
    """Whether this thread's output goes somewhere other than the
    terminal: a sub-agent's log, or the web UI."""

    return _sink() is not None


def tool_file(path: str) -> bool:
    """Hand a file the agent is showing the user to whoever is drawing.

    True when something took it: the web UI, which shows the file
    itself. False in the terminal, where the tool shows it its own way.
    """

    sink = _sink()
    if sink is None:
        return False
    sink("file", path, "")
    return True


def drawn_elsewhere() -> bool:
    """Whether this thread's tool output goes to a page, not here."""

    return _sink() is not None


def tool_audio(path: str, play: bool = False) -> bool:
    """Hand a sound file to whoever is drawing, to play in the chat:
    PLAY starts it as it arrives, as a reading asked for does. False in
    the terminal, which plays it its own way."""

    sink = _sink()
    if sink is None:
        return False
    sink("audio", json.dumps({"path": path, "play": bool(play)}), "")
    return True


def tool_browser(
    path: str, *, run: str, url: str, title: str = "", note: str = "",
    device: str = "",
) -> bool:
    """Hand whoever is drawing a picture of the agent's browser as it
    stands: one frame of RUN, a page opened and acted on in turn, taken
    after NOTE, the action that got it there. DEVICE: the picture is an
    app on that phone or simulator, not a page.

    True when something took it: the web UI, which shows the browser
    live beside the chat. False in the terminal, which has no picture.
    """

    sink = _sink()
    if sink is None:
        return False
    sink("browser", json.dumps({
        "path": path, "run": run, "url": url, "title": title, "note": note,
        **({"device": device} if device else {}),
    }), "")
    return True


def tool_stepper() -> Callable[[str], None]:
    """A way to say what the tool running now is doing, for a long one
    whose work is on other threads: each word of it shows on the tool's
    own row in the web UI, in place of the one before, and is not kept.
    In the terminal it says nothing."""

    sink = _sink()
    if sink is None:
        return lambda text: None
    return lambda text: sink("step", str(text)[:160], "")


def tool_step(text: str) -> None:
    """What the tool running now is doing, in a few words."""

    tool_stepper()(text)


def tool_document(path: str, comments: list[dict]) -> bool:
    """Hand a document to whoever is drawing, with the agent's comments
    on it: each a quote from the document and a note about it.

    True when something took it, as with `tool_file`.
    """

    sink = _sink()
    if sink is None:
        return False
    sink("document", json.dumps({"path": path, "comments": comments}), "")
    return True


def tool_debate(event: dict) -> bool:
    """Hand a debate the agent started (the debate tool) to whoever is
    drawing it, a piece at a time: True when something took it, as the
    web UI does; the terminal shows the summary once it is in."""

    sink = _sink()
    if sink is None:
        return False
    sink("debate", json.dumps(event), "")
    return True


def tool_call(event: dict) -> bool:
    """Hand one turn of a phone call Flash is on (or its start or end) to
    whoever is drawing it, as it happens: True when something took it, as
    the web UI does; the terminal prints the turn instead."""

    sink = _sink()
    if sink is None:
        return False
    return bool(sink("call", json.dumps(event), ""))


def tool_music(event: dict) -> Optional[str]:
    """Hand music to the page's player (play_music): what it did, in
    words, or None where there is no page to play it (the terminal)."""

    sink = _sink()
    said = sink("music", json.dumps(event), "") if sink else None
    return said if isinstance(said, str) else None


def tool_music_video(event: dict) -> bool:
    """Hand the live music video to the page (music_video): False where
    there is no page to film it on (the terminal)."""

    sink = _sink()
    return bool(sink("music-video", json.dumps(event), "")) if sink else False


def tool_course(subject: str) -> bool:
    """Show SUBJECT's course on the page, in the chat this turn is in
    (tutor): False where there is no page (the terminal)."""

    sink = _sink()
    return bool(sink("course", json.dumps({"subject": subject}), "")) \
        if sink else False


def tool_chess(lesson: dict) -> bool:
    """Show a chess LESSON (chess.build_lesson) on the page, as a board
    the user steps through: False where there is no page (the
    terminal)."""

    sink = _sink()
    return bool(sink("chess", json.dumps(lesson), "")) if sink else False


def tool_canvas(state: dict) -> bool:
    """Show the agent's canvas, as it is now (STATE: id, title, format,
    content), in the panel beside the chat, live: False where there is
    no page (the terminal)."""

    sink = _sink()
    return bool(sink("canvas", json.dumps(state), "")) if sink else False


def tool_canvas_op(asked: dict) -> Any:
    """Patch, run code in, read or look at a live canvas (ASKED: id, op,
    and what the op needs), through the page showing it: the page's
    answer as a dict, or None where there is no page (the terminal)."""

    sink = _sink()
    return sink("canvas-op", json.dumps(asked), "") if sink else None


def tool_chess_move(game: str, move: str) -> Optional[dict]:
    """Flash's MOVE in the chess GAME on the page (play_chess): the game
    after it, {"error": ...} when the page refused it, or None where
    there is no page (the terminal)."""

    sink = _sink()
    said = sink("chess-move", json.dumps({"id": game, "move": move}), "") \
        if sink else None
    return said if isinstance(said, dict) else None


def tool_project(event: dict) -> Optional[dict]:
    """Make the chat this turn is in a project (make_project): what the
    page made of it, or None where there is no chat to move (the
    terminal)."""

    sink = _sink()
    said = sink("project", json.dumps(event), "") if sink else None
    return said if isinstance(said, dict) else None


def tool_chat_projects(action: str, project: str) -> Optional[dict]:
    """Move the chat this turn is in into or out of a project
    (chat_project): its projects after, {"error": ...}, or None where
    there is no chat (the terminal)."""

    sink = _sink()
    said = sink("chat-projects", json.dumps(
        {"action": action, "project": project}), "") if sink else None
    return said if isinstance(said, dict) else None


def tool_debate_poll(debate_id: str, take: bool = False) -> dict:
    """Whether the user has stopped debate DEBATE_ID (or the turn), and,
    with TAKE, what they have said to steer it since last asked."""

    sink = _sink()
    said = sink("debate-poll", json.dumps({"id": debate_id, "take": take}),
                "") if sink else None
    return said if isinstance(said, dict) else {}


def tool_plan(steps: list[dict]) -> bool:
    """Hand the plan's checklist to whoever is drawing, as its steps.

    True when something took it. The web UI draws the boxes itself, and
    a sub-agent keeps no checklist on screen, so neither wants the
    terminal's lines. False in the terminal, where the plan prints.
    """

    sink = _sink()
    if sink is None:
        return False
    sink("plan", json.dumps(steps), "")
    return True


def tool_notify(title: str, message: str) -> bool:
    """Hand a notification for the user to whoever is drawing.

    True when it was shown there: the web UI, which pops it up in the
    page and, with the tab out of sight, as the browser's own. False
    when nothing took it, and the desktop is the place for it.
    """

    sink = _sink()
    if sink is None:
        return False
    return bool(sink("notify", json.dumps({
        "title": title, "message": message,
    }), ""))


def tool_say(text: str) -> None:
    """Show the user a line in the chat now, in the middle of a turn, not
    folded into a tool's output: a link they need before the reply comes,
    say. Markdown, so a link can be clicked."""

    sink = _sink()
    if sink:
        sink("say", text, "")
        return
    line = Text()
    line.append(f"{BULLET} ", style=ACCENT)
    line.append(text)
    console.print(line)


def _scrub(text: str) -> str:
    """TEXT with any secret's value hidden behind its name (vault.py)."""

    try:
        from .vault import scrub

        return scrub(text)
    except Exception:  # noqa: BLE001  (no vault, nothing to hide)
        return text


def tool_result(text: str, *, style: str = DIM) -> None:
    """Print an indented result block under the most recent tool_line()."""

    # A secret's value never reaches the screen or a saved chat.
    if text:
        text = _scrub(text)
    sink = _sink()
    if sink:
        sink("result", text or "", style)
        return

    lines = (text or "").splitlines() or [""]

    if len(lines) > COLLAPSE_AFTER:
        _collapsed.append((_last_label, text))
        hidden = len(lines) - COLLAPSED_LINES

        # A failure says what went wrong at the end, a traceback's last
        # line or a test run's summary, so that is the end kept.
        if style == ERROR:
            lines = [
                f"{ELLIPSIS} {hidden} lines above ({EXPAND_HINT})",
                *lines[-COLLAPSED_LINES:],
            ]
        else:
            lines = [
                *lines[:COLLAPSED_LINES],
                f"{ELLIPSIS} +{hidden} lines ({EXPAND_HINT})",
            ]

    first = Text(f"  {BRANCH}  ", style=style)
    first.append(lines[0], style=style)
    console.print(first)

    for line in lines[1:]:
        console.print(Text(f"     {line}", style=style))


# Rows the last Ctrl+O printed, while nothing has been printed since: a
# second Ctrl+O takes them off the screen again. 0 when there is nothing
# to take back.
_expanded_rows = 0


def forget_expanded() -> None:
    """Something else was printed (a message, a turn): Ctrl+O's block is
    no longer the last thing on screen, so it is no longer taken back."""

    global _expanded_rows
    _expanded_rows = 0


def _rows(text: str) -> int:
    width = max(20, console.width or 80)
    return max(1, -(-cell_len(text) // width))


def expand_collapsed() -> None:
    """Ctrl+O: print, whole, every tool output this turn cut short; pressed
    again, take that back off the screen, leaving them cut short."""

    global _expanded_rows
    if _expanded_rows:
        rows, _expanded_rows = _expanded_rows, 0
        height = getattr(console, "height", 0) or 0
        if console.is_terminal and rows < max(1, height - 2):
            # Up to where the block began, and clear from there down.
            console.file.write(f"\x1b[{rows}F\x1b[J")
            console.file.flush()
        else:
            dim("Cut short again (the full output has scrolled out of reach).")
        return
    if not _collapsed:
        dim("No tool output was cut short this turn.")
        return

    rows = 0
    for label, text in _collapsed:
        head = Text()
        head.append(f"{BULLET} ", style=ACCENT)
        head.append(label or "Tool output")
        console.print(head)
        rows += _rows(head.plain)

        for index, line in enumerate(text.splitlines()):
            lead = f"  {BRANCH}  " if index == 0 else "     "
            console.print(Text(lead + line, style=DIM))
            rows += _rows(lead + line)
    hint = Text("  Ctrl+O again to cut it short.", style=DIM)
    console.print(hint)
    _expanded_rows = rows + 1


def tool_diff(diff_lines: list[str], *, more: int = 0) -> None:
    """Print a colored unified diff, indented under a tool_result() line.

    `more` is the number of diff lines omitted from the tail, shown as a
    trailing note so a large rewrite does not flood the terminal.
    """

    sink = _sink()
    if sink:
        sink("diff", "\n".join(diff_lines), DIM)
        return

    for line in diff_lines:
        if line.startswith("+"):
            style = DIFF_ADD
        elif line.startswith("-"):
            style = DIFF_DEL
        elif line.startswith("@@"):
            style = ACCENT
        else:
            style = DIM
        console.print(Text(f"     {line}", style=style))

    if more > 0:
        console.print(
            Text(f"     ... {more} more diff line{plural(more)}", style=DIM)
        )


def typed() -> str:
    """input(), lowered and stripped, keeping the line the terminal echoed.

    The terminal draws what is typed at input(), not the console, so
    without this a redraw would bring back the question and not the
    answer.
    """

    try:
        with screen_to_itself():
            answer = input()
    finally:
        if console.asking:
            console.asking = False
            if _dock is not None:
                _dock.resume()
    console.keep(answer + "\n")
    return answer.strip().lower()


def mouse_on() -> bool:
    """Whether to take clicks: where the terminal is a real one that
    reports them (nearly all do: VS Code's, iTerm, Terminal, Windows
    Terminal), unless MOUSE=0 says not."""

    import os

    said = os.environ.get("MOUSE", "1").strip().lower()
    if said in ("0", "off", "no", "false"):
        return False
    if os.environ.get("TERM", "") == "dumb":
        return False
    return sys.stdin.isatty() and console.is_terminal


def yes_no(edit: bool = False, always: bool = False) -> str:
    """The answer to a yes-or-no question just printed: "y" or "n". Two
    buttons under it take a click, and y, n, Enter, the arrows and Esc
    work too. Without a terminal to draw them on, a typed line, as
    typed() reads it. With EDIT, a third button, and e, answer "e": the
    user wants to change what is asked about first. With ALWAYS, one
    more, and a, answer "a": yes, and keep the rule offered."""

    if not mouse_on():
        said = typed()
        if (said == "e" and not edit) or (said == "a" and not always):
            return "n"
        return said

    from prompt_toolkit.application import Application
    from prompt_toolkit.key_binding import KeyBindings
    from prompt_toolkit.layout import Layout, Window
    from prompt_toolkit.layout.controls import FormattedTextControl
    from prompt_toolkit.mouse_events import MouseEventType

    choices = [("y", " Yes "), ("n", " No ")]
    if edit:
        choices.append(("e", " Edit "))
    if always:
        choices.append(("a", " Always "))
    picked = {"at": 0}

    def choose(answer: str):
        def handler(event) -> None:
            if event.event_type == MouseEventType.MOUSE_UP:
                app.exit(result=answer)
            elif event.event_type == MouseEventType.MOUSE_MOVE:
                picked["at"] = [a for a, _ in choices].index(answer)
        return handler

    def render() -> StyleAndTextTuples:
        out: StyleAndTextTuples = [("", "     ")]
        for n, (answer, label) in enumerate(choices):
            on = picked["at"] == n
            style = (f"bg:{ACCENT} #ffffff bold" if on and answer == "y"
                     else "reverse bold" if on else f"{DIM_HEX}")
            out.append((style, f"[{label}]", choose(answer)))
            out.append(("", "  "))
        keys_said = " / ".join(answer for answer, _ in choices)
        out.append((DIM_HEX, f"  {keys_said}, or click"))
        return out

    keys = KeyBindings()

    @keys.add("y")
    def _yes(event) -> None:
        event.app.exit(result="y")

    @keys.add("n")
    @keys.add("escape")
    @keys.add("c-c")
    def _no(event) -> None:
        event.app.exit(result="n")

    if edit:
        @keys.add("e")
        def _edit(event) -> None:
            event.app.exit(result="e")

    if always:
        @keys.add("a")
        def _always(event) -> None:
            event.app.exit(result="a")

    @keys.add("right")
    @keys.add("tab")
    def _move(event) -> None:
        picked["at"] = (picked["at"] + 1) % len(choices)

    @keys.add("left")
    def _back(event) -> None:
        picked["at"] = (picked["at"] - 1) % len(choices)

    @keys.add("enter")
    def _enter(event) -> None:
        event.app.exit(result=choices[picked["at"]][0])

    @keys.add("c-d")
    def _eof(event) -> None:
        event.app.exit(exception=EOFError)

    app: Application = Application(
        layout=Layout(Window(FormattedTextControl(render), height=1,
                             always_hide_cursor=True)),
        key_bindings=keys, mouse_support=True, erase_when_done=True,
    )
    try:
        console.file.write("\n")
        console.file.flush()
        with screen_to_itself():
            answer = app.run()
    finally:
        if console.asking:
            console.asking = False
            if _dock is not None:
                _dock.resume()
    said = {"y": "yes", "n": "no", "e": "edit", "a": "always"}[answer]
    # Under the question, where the buttons were: what was picked.
    console.print(Text(f"     {said}", style=f"bold {ACCENT}"
                       if answer in ("y", "a") else DIM))
    return answer


# Set by -y on the command line: every confirm() is a yes, said as one.
ASSUME_YES = False


def assume_yes(on: bool = True) -> None:
    global ASSUME_YES
    ASSUME_YES = bool(on)


def confirm(question: str) -> bool:
    """Ask QUESTION on one y/n line. True only for a plain yes, or
    always under -y."""

    ask = Text(f"  {question} ", style=DIM)
    ask.append("y", style=f"bold {ACCENT}")
    ask.append("/n ", style=DIM)

    console.print(ask, end="")
    if ASSUME_YES:
        console.print("y (-y)", style=DIM)
        return True

    try:
        answer = yes_no()
    except EOFError:
        console.print()
        return False

    console.print()
    return answer == "y"


def plural(count: int, suffix: str = "s") -> str:
    """'' for one, `suffix` otherwise -- for '1 line' / '2 lines'."""

    return "" if count == 1 else suffix


def dim(text: str) -> None:
    console.print(Text(text, style=DIM))


def error(text: str) -> None:
    # Said on the first screen, not lost with the startup face's.
    from . import startup

    startup.stop()
    console.print(Markdown(text, style=ERROR))


def warn(text: str) -> None:
    console.print(Text(text, style=WARN))


_GLIMMER_BASE_RGB = (120, 120, 120)


def glimmer(text: str, offset: float, spread: float = 2.5) -> str:
    """Rich markup for `text` with a coral highlight sweeping across it."""

    parts = []
    for i, ch in enumerate(text):
        if ch.isspace():
            parts.append(ch)
            continue

        t = max(0.0, 1.0 - (abs(i - offset) / spread) ** 2)
        rgb = (
            round(base + (accent - base) * t)
            for base, accent in zip(_GLIMMER_BASE_RGB, _ACCENT_RGB)
        )
        parts.append(f"[#{''.join(f'{c:02x}' for c in rgb)}]{ch}[/]")

    return "".join(parts)


_REST_RGB = (148, 148, 148)  # ~ grey62, matches DIM


def ptk_sweep_reveal(
    text: str,
    edge: float,
    *,
    revealing: bool,
    band: float = 1.6,
) -> StyleAndTextTuples:
    """prompt_toolkit style fragments for `text`, where a moving `edge`
    sweeps letters into or out of existence with a coral glow riding the
    boundary between them.

    `revealing=True` materializes characters left of `edge`, leaving
    everything to its right blank (not yet appeared). `revealing=False`
    erases characters left of `edge`, leaving everything to its right
    intact (not yet erased). Sweep `edge` from `-band` to
    `len(text) + band` for a full pass in either mode.
    """

    fragments: StyleAndTextTuples = []
    for i, ch in enumerate(text):
        d = (edge - i) if revealing else (i - edge)
        shown = max(0.0, min(1.0, (d + band) / (2 * band)))
        if shown <= 0.0:
            fragments.append(("", " "))
            continue

        glow = max(0.0, 1.0 - (d / band) ** 2) if abs(d) < band else 0.0
        rgb = tuple(
            round(base + (accent - base) * glow)
            for base, accent in zip(_REST_RGB, _ACCENT_RGB)
        )
        fragments.append((f"fg:#{''.join(f'{c:02x}' for c in rgb)}", ch))

    return fragments
