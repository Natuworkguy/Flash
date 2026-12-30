"""Keeping at it: a turn that hits a wall tries another way, and never
says it got past one it did not.

Two habits get in the way of a long task. A model that runs a step and
sees it fail often runs the very same step again, and again, as if the
third time will differ. And one whose last step failed will still, now
and then, end with "Done, it works now". This watches a turn's tool
calls for both:

- the same call failing the same way twice in a row, or the same tool
  failing with the same error three times however it was called: the
  model is told, once for each, to stop repeating it, find out why and
  try another way;
- an answer that says the work is done while the last command or file
  change of a kind failed and nothing after it of that kind worked:
  sent back once, to fix it or say plainly what did not work. The same
  for an app that was built, or changed, and never opened since.

It goes by what the tools said: "Error: ..." and "(exit N)" are
failures. A step the user said no to is not a wall to get round, so it
is left alone. Off with KEEP_AT_IT=0.
"""

from __future__ import annotations

import json
import os
import re
from typing import Any

# The same error from one tool, however it was called, this many times.
SAME_ERROR_TIMES = 3
# The steps whose failure a "done" is held up against: running things,
# changing files and checking them, the work itself. A message refused
# or a page that would not load is not the job left undone.
WORK_TOOLS = ("shell", "write", "edit", "multi_edit", "verify",
              "xcode build", "xcode test", "xcode check", "xcode use")
# The xcode tool does many things: a picture taken after a failed build
# does not mend the build. Each kind of its work stands by itself.
_XCODE_WORK = {"build": "xcode build", "run": "xcode build",
               "test": "xcode test", "check": "xcode check",
               "use": "xcode use"}
# What shows an app at work, not only that it compiles.
_XCODE_OPENS = ("run", "use", "check")

REPEAT_NUDGE = (
    "{name} just failed the same way twice: {said}\n"
    "Don't run it again unchanged. Work out why it fails (read the error, "
    "look at what it depends on), then try another way: other arguments, "
    "another tool, another approach. If no way works, stop and say "
    "plainly what failed and what you tried."
)

SAME_ERROR_NUDGE = (
    "{name} has failed {times} times with the same error: {said}\n"
    "Changing the details has not helped. Step back: find the cause "
    "before the next try, or take another route to the goal."
)

DONE_NUDGE = (
    "You are about to say the work is done, but your last {name} step "
    "failed: {said}\nand nothing after it of that kind worked. Either fix "
    "it and check that it works, or say plainly that it did not work, "
    "what you tried, and what is left. Never say something worked that "
    "you did not see work."
)

NOT_OPENED_NUDGE = (
    "You are about to say the app is done, but it was {what} and has not "
    "been opened since. Open it in the simulator and use it (xcode, use or "
    "check), look at the picture, then answer. If it can't be run here, say "
    "plainly that it was not tried."
)

NOT_PLAYED_NUDGE = (
    "The user asked you to play music, and you turned it down without "
    "trying. play_music plays it for them, from their own music apps and "
    "accounts: you copy and hand out nothing, so copyright is no reason to "
    "refuse and no file is needed from them. Call play_music now with the "
    "song and artist they most likely meant (what they said out loud may be "
    "misheard), then say in a few words what is playing. If it really can't "
    "be played, say what the tool said."
)

# Words that say the work went well.
_DONE = re.compile(
    r"\b(?:done|fixed|works?(?: now)?|working(?: now)?|succeeded|"
    r"successful(?:ly)?|all set|passes|passing|resolved|complete[d]?|"
    r"finished)\b",
    re.IGNORECASE,
)
# Words that already own up to a failure.
_OWNED = re.compile(
    r"\b(?:fail(?:s|ed|ing|ure)?|error|could(?:n't| not)|can(?:'t|not)|"
    r"did(?:n't| not)|unable|broken|still|not yet|blocked)\b",
    re.IGNORECASE,
)


# Being asked for a song, and turning it down.
_PLAY = re.compile(
    r"\b(?:play|put on|listen to|queue(?: up)?)\b", re.IGNORECASE)
_WONT_PLAY = re.compile(
    r"copyright|(?:can(?:'|\u2019)?t|cannot|not able to|unable to)"
    r"(?: \w+){0,3} (?:play|stream)|upload (?:the|a|your) (?:track|song|"
    r"file|music)|your own copy", re.IGNORECASE)


def _asked(messages: list) -> str:
    """What the user last said in MESSAGES."""

    for message in reversed(messages or []):
        if message.get("role") == "user":
            return str(message.get("content") or "")
    return ""


def enabled() -> bool:
    """KEEP_AT_IT, on unless set to 0, off or no."""

    return str(os.environ.get("KEEP_AT_IT", "1")).strip().lower() not in (
        "0", "off", "no", "false")


def failed(output: Any) -> bool:
    """Whether a tool's OUTPUT says it failed."""

    text = str(output or "").lstrip()
    return text.startswith("Error") or bool(re.match(r"\(exit [1-9]", text))


def first_line(output: Any) -> str:
    """What a failure said, in one short line."""

    text = str(output or "").strip()
    if text.startswith("(exit") and "\n" in text:
        # The exit code alone says little: the last line says why.
        lines = [line for line in text.splitlines() if line.strip()]
        text = f"{lines[0]} {lines[-1]}" if len(lines) > 1 else lines[0]
    line = text.splitlines()[0] if text else ""
    return line[:240]


def _key(name: str, args: Any) -> str:
    try:
        shown = json.dumps(args, sort_keys=True, ensure_ascii=False)
    except (TypeError, ValueError):
        shown = str(args)
    return f"{name}:{shown}"


class Watch:
    """One turn's calls, watched for a wall hit again and again."""

    def __init__(self) -> None:
        self.on = enabled()
        # play_music was tried, or asked for once already.
        self._played = False
        self._last_key = ""
        self._last_failed = False
        self._errors: dict = {}
        self._told: set = set()
        # Per tool: what its last call said, if it failed.
        self._standing: dict = {}
        self._done_checked = False
        # An app made, built or changed since it was last opened.
        self._unopened = ""
        self._apps = False

    def _app_work(self, name: str, args: Any, bad: bool) -> str:
        """Note what a call means for an app being made; the name its
        failure stands under."""

        given = args if isinstance(args, dict) else {}
        if name == "xcode":
            action = str(given.get("action") or "").strip().lower()
            self._apps = self._apps or action in ("new", *_XCODE_WORK)
            if not bad:
                if action in _XCODE_OPENS:
                    self._unopened = ""
                elif action in ("new", "build"):
                    self._unopened = "built" if action == "build" else "made"
            return _XCODE_WORK.get(action, "xcode")
        if name in ("write", "edit", "multi_edit") and self._apps and \
                not bad and str(given.get("path", "")).endswith(".swift"):
            self._unopened = "changed"
        return name

    def saw(self, name: str, args: Any, output: Any) -> str:
        """Note one call; a nudge for the model, or ""."""

        if not self.on or name == "reason":
            return ""
        self._played = self._played or name == "play_music"
        key = _key(name, args)
        bad = failed(output)
        said = first_line(output) if bad else ""
        stands = self._app_work(name, args, bad)
        self._standing.pop(stands, None)
        self._standing[stands] = said
        if stands == "xcode check" and not bad:
            # Every way of using it works now, its tests among them.
            for older in ("xcode build", "xcode use"):
                self._standing.pop(older, None)
        nudge = ""
        if bad:
            error = f"{name}:{said}"
            if key == self._last_key and self._last_failed \
                    and key not in self._told:
                # One word on one wall: the same error is not raised
                # again as its own.
                self._told.update((key, error))
                nudge = REPEAT_NUDGE.format(name=name, said=said)
            self._errors[error] = self._errors.get(error, 0) + 1
            if not nudge and self._errors[error] >= SAME_ERROR_TIMES \
                    and error not in self._told:
                self._told.add(error)
                nudge = SAME_ERROR_NUDGE.format(
                    name=name, times=self._errors[error], said=said)
        self._last_key, self._last_failed = key, bad
        return nudge

    def music_nudge(self, answer: str, messages: list) -> str:
        """Once a turn: a song asked for and turned down without trying to
        play it, sent back, else ""."""

        if not self.on or self._played or not _WONT_PLAY.search(
                answer or "") or not _PLAY.search(_asked(messages)):
            return ""
        self._played = True
        return NOT_PLAYED_NUDGE

    def done_nudge(self, answer: str) -> str:
        """Once a turn: the answer sent back when it says done over a
        step that still fails, else ""."""

        if not self.on or self._done_checked:
            return ""
        standing = [(n, s) for n, s in self._standing.items()
                    if s and n in WORK_TOOLS]
        if not (standing or self._unopened) \
                or not _DONE.search(answer or "") \
                or _OWNED.search(answer or ""):
            return ""
        self._done_checked = True
        if not standing:
            return NOT_OPENED_NUDGE.format(what=self._unopened)
        name, said = standing[-1]
        return DONE_NUDGE.format(name=name, said=said)
