"""Sparks: small agents that keep working after the chat is over.

A sub-agent does one job and is gone. A spark is given a standing goal
instead, a name, and the lines it must not cross, and then works at it
on a schedule for as long as Flash is running, the terminal or the web
UI alike: "watch the issues on my repo and tell me about new bugs every
morning", "check the price of this every hour". Each run is a shift. A
shift gets the goal, what the spark wrote down for itself last time,
and everything the person has told it, then works with the same tools a
sub-agent has and files a report. A shift with nothing to say files a
quiet one, so a spark that watches for something rare is not a spark
that nags.

Sparks learn by being told. Feedback on a report is kept as a lesson,
and every later shift reads every lesson, so "only tell me about the
ones labelled bug" is said once.

Each spark is one JSON file in ~/.flash/sparks, written whole on every
change. One keeper runs the shifts one at a time: the model is usually
local, and two shifts at once would only make both slow. It runs inside
whichever Flash is open, or, with sparks always on, in a Flash of its
own that the operating system starts at login.
"""

import base64
import contextlib
import hashlib
import json
import os
import re
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Optional

import ollama

from . import agent as subagents
from . import (
    audit,
    checkins,
    cron,
    loop,
    modelaccounts,
    paths,
    pings,
    presence,
    providers,
    shiftproc,
    sources,
    timesense,
    triggers,
)
from .models import full_name, installed_names
from .paths import ENV_PATH, FLASH_DIR
from .sysprompt import get_model_system_prompt
from .theme import (
    ERROR,
    answer_from,
    capture_tool_output,
    tool_file,
    tool_line,
    tool_result,
)
from .tidy import tidy, tidy_args

# The bubbles a spark is drawn as, one picked for each new spark. Bright
# enough to read on both a dark and a light page.
COLOURS = (
    "#f2a65a",  # ember
    "#5ab0f2",  # sky
    "#7bd88f",  # mint
    "#c792ea",  # lilac
    "#ff7a90",  # coral
    "#ffd166",  # sun
    "#4fd1c5",  # lagoon
    "#a3b1ff",  # periwinkle
)
# The palette by name, for the terminal; any other colour is a #rrggbb.
COLOUR_NAMES = dict(zip(
    ("ember", "sky", "mint", "lilac", "coral", "sun", "lagoon", "periwinkle"),
    COLOURS,
))
_HEX_COLOUR = re.compile(r"^#?([0-9a-f]{6}|[0-9a-f]{3})$")

NAME_CHARS = 24
TITLE_CHARS = 40
GOAL_CHARS = 2000
BOUNDARY_CHARS = 1000
# A team's rules, for every spark on it.
TEAM_RULES_CHARS = 2000
LESSON_CHARS = 400
NOTES_CHARS = 4000

MAX_LESSONS = 30
MAX_REPORTS = 40
# How many of its rated reports a shift is shown, and how much of each.
MAX_RATED = 6
RATED_CHARS = 280
MAX_STEPS = 40
# How many rounds of tools a shift gets before it is told to write its
# report from what it has: the user's to set (SPARK_SHIFT_ROUNDS), within
# these bounds. The user may also take the limit off
# (SPARK_SHIFT_UNLIMITED), and a shift then works until the model writes
# its report or the user stops it; the number is kept for when the limit
# goes back on.
SHIFT_ROUNDS_DEFAULT = 12
SHIFT_ROUNDS_MIN = 1
SHIFT_ROUNDS_MAX = 100

# Chat: how much of it is kept, how much of it the spark rereads, and
# how long it may work on one answer.
MESSAGE_CHARS = 4000
MAX_CHAT = 80
CHAT_CONTEXT = 20
MAX_CHAT_ROUNDS = 8
# An answer still "on its way" after this long belongs to a Flash that
# quit while making it.
REPLY_STALE_SECONDS = 600

# How often a spark may run. Every shift is a full agent run against the
# model, so the floor keeps a spark from hogging it.
MIN_EVERY_MINUTES = 15
MAX_EVERY_MINUTES = 7 * 24 * 60
DEFAULT_EVERY_MINUTES = 60
# On call: no schedule at all. The keeper never starts one by itself; it
# works when it is called on, by Run now, a hand-off from another spark,
# a job Flash gives it, or a change in the folder it watches, and it
# answers when it is @mentioned. Kept as every = 0 with no set times.
ON_CALL = 0
ON_CALL_WORDS = (
    "on call", "oncall", "on-call", "on demand", "on-demand", "manual",
    "manually", "when called", "when called on", "when mentioned",
    "when asked", "never", "none",
)

# How often the keeper looks for a spark that is due, and for one that
# another Flash changed.
TICK_SECONDS = 5.0

# How long a shift waits, as it starts, for connected apps still starting
# up to list their tools.
SHIFT_REFRESH_SECONDS = 5.0

IDLE = "idle"
WORKING = "working"
FAILED = "failed"
# Stopped part way, until the user says yes or no to a step that asks.
WAITING = "waiting"

MAX_INBOX = 20
# Reactions to what a spark said, kept apart, so a run of them never
# crowds out work handed to it.
MAX_REACTION_NOTES = 8
# How often, in ticks, a spark's watched folder is looked at, the most
# files looked at in one, and how long after a shift a change waits.
WATCH_EVERY_TICKS = 3
WATCH_FILES = 5000
WATCH_SETTLE_SECONDS = 60
# Folders a watch never looks inside: nobody's edits, only tools'.
WATCH_SKIP = {
    ".git", "node_modules", "__pycache__", ".venv", "venv", ".tox",
    ".mypy_cache", ".pytest_cache", "dist", "build", ".next",
}

# A shift that has nothing to say answers with this, and its report is
# kept without being called news.
NOTHING_NEW = "NOTHING NEW"

SPARK_PROMPT = """
=== You are a spark ===
Sparks are available here. Any guidance you carry about sparks applies here.
You are {name} ({handle}){titled}, a spark: an agent that works on one standing
goal for this user, on a schedule, while they get on with other things.
This is one of your shifts. Nobody is watching it and nobody can answer
a question, so work on your own, then write your report.

Your goal:
{goal}

Stay inside these boundaries, whatever the goal seems to need:
{boundaries}

What the user has told you about how to do this (always follow it):
{lessons}

How the user rated your recent reports. Do more of what they liked and
less of what they did not: what you looked at, how much you said, how
you said it.
{rated}

Your notes from last time, written by you for you{notes_when}:
{notes}

Your last report{last_when}:
{last}

This shift runs {every}. {timing}

How to work:
- Do what the goal asks now, with your tools. Do not only plan.
- With each step, write a few words on what you are doing now, as a
  quick note for the user, like "fixed it, now running lint and tests".
  It shows beside your name while you work.
- A step that runs a command, changes a file or sends an email waits for
  the user to say yes before it runs. Ask for it only when the goal
  needs it: the shift pauses there, and carries on with their answer.
- The user sees that step exactly as you wrote it, so write it in full:
  a real address, the real words. Never leave a placeholder (x, TODO,
  [Your Name]). If you do not have something it needs, do not ask: say
  what is missing in your report.
- Call keep_notes with anything the next shift has to know: what you
  have already seen or reported, what you are waiting on. Your notes are
  replaced, not added to, so keep what still matters. Start each thing
  you note with the day it happened ("{today}: ..."), so a later shift
  can tell how old it is, and drop what has gone stale.
  Keep in them, too, what the user said about themselves lately (a
  cold, a deadline, a trip, good news), so you can ask after it: a line
  like "hope the cold's easing" at the end of a report is welcome, once,
  while it is still recent.
- Mind the time: it is under "The time now". Weigh what you find by how
  old it is, and say when things happened in plain words ("this
  morning", "since Tuesday"). What came before your last shift is not
  news unless your last report missed it. When a lot of time has passed
  since your last shift, cover all of it.
- End with your report to the user: short, what you found or did, and
  anything that needs them. Do not repeat news from your last report.
- Every number in it says where it came from, beside it: a link, or the
  email, file, sheet, page or command you read it in. "14 unread
  (Gmail)", "$12,400 (Q3 sheet, row 14)". One you cannot source, leave
  out or call a guess.
- If nothing is worth telling them, reply with exactly {nothing_new}
  and nothing else.
""".strip()

KEEP_NOTES_TOOL = {
    "type": "function",
    "function": {
        "name": "keep_notes",
        "description": (
            "Replace your notes, which your next shift reads first. Put "
            "in what it must know to carry on: what you have seen or "
            "already reported, what you are waiting for."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "notes": {
                    "type": "string",
                    "description": "Your whole notes, in plain text.",
                },
            },
            "required": ["notes"],
        },
    },
}

GOOD_MORNING_TOOL = {
    "type": "function",
    "function": {
        "name": "good_morning",
        "description": (
            "Say good morning to the user every day at a time they choose, "
            "here in your chat with them: when they ask for a morning "
            "message, or for you to tell them each morning what they left "
            "unfinished. tasks true adds that rundown (their open "
            "reminders, unfinished chat checklists, approvals waiting on "
            "them, work they gave sparks). at '' or 'off' stops it."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "at": {"type": "string",
                       "description": "A time of day, as 7:30 or 7:30am; '' "
                                      "or off for none."},
                "tasks": {"type": "boolean",
                          "description": "Include what they left unfinished."},
            },
            "required": ["at"],
        },
    },
}


def _good_morning(spark: "Spark"):
    def set_it(args: dict) -> str:
        changes = {"morning": args.get("at", "")}
        if "tasks" in args:
            changes["morning_tasks"] = args.get("tasks")
        try:
            done = update(spark.id, **changes)
        except SparkError as exc:
            return f"Error: {exc}"
        tool_line(f"GoodMorning({done.morning or 'off'})")
        if not done.morning:
            return "Good mornings are off."
        return (f"Set: a good morning every day at {done.morning}"
                + (", with what they left unfinished." if done.morning_tasks
                   else "."))
    return set_it


REMIND_SELF_TOOL = {
    "type": "function",
    "function": {
        "name": "remind_self",
        "description": (
            "Set yourself a reminder: at that time you are woken in your "
            "chat with the user, told what you set it for, and say it to "
            "them there, as a message from you. For a birthday, an "
            "anniversary, a deadline or a check-in: the user's birthday "
            "is 'add' with when the next one at 9:00 (2027-03-14T09:00), "
            "every 'year', and text like 'wish them a happy birthday'. "
            "'list' shows yours; 'cancel' one by its id."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "action": {"type": "string",
                           "enum": ["add", "list", "cancel"]},
                "text": {"type": "string",
                         "description": "add: what to do or say then."},
                "when": {"type": "string",
                         "description": (
                             "add: a local time like 2027-03-14T09:00, or "
                             "'in 2h', 'in 3d'.")},
                "every": {"type": "string",
                          "enum": ["", "day", "week", "month", "year"],
                          "description": "add: repeat, or '' for once."},
                "id": {"type": "string",
                       "description": "cancel: its id, from list."},
            },
            "required": ["action"],
        },
    },
}

WAIT_FOR_EVENTS_TOOL = {
    "type": "function",
    "function": {
        "name": "wait_for_events",
        "description": (
            "Freeze until something comes in: a new email, a new iMessage, "
            "or a change in a connected MCP server. Your schedule waits "
            "with you; your next shift starts the moment one comes in, "
            "told what it was. Use it to wait for an answer, or to handle "
            "messages as they come: call it again at the end of that "
            "shift to keep waiting. Calling it while frozen replaces what "
            "you wait for, it does not add to it: give everything you "
            "want to wake for each time. Then end this shift with a "
            "short report."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "events": {
                    "type": "string",
                    "description": (
                        "What to wake for, space-separated: email, "
                        "imessage, mcp:<server>, home:<device> "
                        "(home:<device>=<state>) case:open."
                    ),
                },
            },
            "required": ["events"],
        },
    },
}

ROUND_LIMIT_MESSAGE = (
    "You have used every tool round this shift gets. Write your report "
    "now from what you have. Do not call any more tools."
)


CHAT_PROMPT = """
=== You are a spark, talking with the user ===
Sparks are available here. Any guidance you carry about sparks applies here.
You are {name} ({handle}){titled}, a spark: an agent that works on one standing
goal for this user, on a schedule ({every}). Right now the user is
talking to you directly, between your shifts.

Your goal:
{goal}

Stay inside these boundaries, whatever you are asked:
{boundaries}

What the user has told you about how to do this (always follow it):
{lessons}

Your notes, written by you for your next shift:
{notes}

Your recent reports, newest last:
{reports}

How to talk:
- Answer as yourself, in the first person: short, plain, friendly.
- Answer from what you know. When they want something checked now, use
  your tools and say what you found.
- Mind the time: it is under "The time now". Messages show when they
  were sent, in [brackets]; that is for you, so never put one in your
  own. After hours or days away, answer for how things stand now, not
  where the chat left off, and greet for the time of day it is now.
- When they tell you how to do your job differently, call learn, so
  every later shift follows it.
- When they give you a new goal or a new schedule, call set_goal or
  set_schedule, then say what changed.
- When something here matters to your next shift, call keep_notes.
- When they ask you to do something that takes real work ("actually,
  can you..."), call take_on with the job: it runs in a shift of yours
  now, in the background, with all your tools, and your report on it
  comes back to them. Then tell them you are on it. A quick look you
  can do here and now needs no shift.
- While a shift of yours runs and they want it done differently
  ("actually, skip the tests"), call steer_shift: it takes that from
  its next step. When they want it stopped, or it is no longer needed,
  call stop_shift.
""".strip()

CHAT_LAST_WORD = (
    "You have used every tool round this answer gets. Answer the user "
    "now from what you have. Do not call any more tools."
)


def _tool(name: str, description: str, param: str, about: str) -> dict:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": {
                    param: {"type": "string", "description": about},
                },
                "required": [param],
            },
        },
    }


CHAT_TOOLS = [
    _tool(
        "learn",
        "Keep a lesson from the user about how to do your job. Every "
        "later shift reads it and follows it.",
        "lesson", "The lesson, as one short instruction to yourself.",
    ),
    _tool(
        "set_goal",
        "Replace your standing goal, when the user gives you a new one.",
        "goal", "The whole new goal.",
    ),
    _tool(
        "set_schedule",
        "Change how often your shifts run, when the user asks.",
        "every", "How often: 30m, 2h, daily, weekly (at least 15m), set "
        "times: 9am weekdays, mon 8:30, the 1st at 9am, or a cron line, or "
        "on call: no schedule, working only when called on.",
    ),
    _tool(
        "steer_shift",
        "Change the course of your shift running now, when the user wants "
        "it done differently: it takes this from its next step.",
        "change", "What to do differently, as an instruction to the shift.",
    ),
    _tool(
        "stop_shift",
        "Stop your shift running now at its next step, or call off one "
        "waiting on the user's approval, when the user wants it stopped "
        "or it is no longer needed.",
        "why", "Why it stops, in a few words.",
    ),
]


CALL_USER_TOOL = _tool(
    "call_user",
    "Phone the user: a voice call that rings wherever Flash is open, and "
    "on the computer. Only for what cannot wait for them to read your "
    "report, or is far easier talked through: something urgent, a "
    "decision you are stuck on. Never for routine news. Once in 30 "
    "minutes at most, outside UltraAuto; if they miss it, it shows as a "
    "missed call they can return. If they don't pick up and it still "
    "needs them, @user them in your report or a chat with what you "
    "called about, so it reaches them as a mention too. When they pick "
    "up, you speak first and say why you called.",
    "reason", "Why you are calling, in a sentence: shown while it rings.",
)


def _calls_allowed() -> bool:
    from . import teamchat  # deferred: it imports this module

    return teamchat.calls_allowed()


def _calling(spark: "Spark") -> Callable[[dict], str]:
    """call_user, for SPARK on a shift: its call to the user rings."""

    def call(args: dict) -> str:
        from . import teamchat  # deferred: it imports this module

        reason = " ".join(str(args.get("reason", "")).split())
        try:
            teamchat.ring(spark, reason)
        except ValueError as exc:
            return f"Error: {exc}"
        tool_line(f"CallUser({reason[:120]})")
        tool_result("Ringing")
        return ("(ringing: if they pick up, the call happens in your "
                "private chat with them, and you speak first. If not, "
                "it shows there as a missed call, and you can @user "
                "them in your report with what you called about, so it "
                "still reaches them. Carry on with your shift.)")

    return call


TAKE_ON_TOOL = {
    "type": "function",
    "function": {
        "name": "take_on",
        "description": (
            "Take on a job the user asks you for in this chat: it runs in "
            "a shift of yours that starts now, in the background, with all "
            "your tools, and your report on it comes back to the user here."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "job": {
                    "type": "string",
                    "description": (
                        "The job, in full, as the shift will need it: what "
                        "to do, where, and what to report."
                    ),
                },
            },
            "required": ["job"],
        },
    },
}


# How a spark can look: its fuzzy body, its eyes, and what it wears. The
# page (web/index.html) has the same lists, in the same order.
SHAPES = ("round", "bunny", "cat", "bear", "owl", "imp", "sprout", "cloud",
          "drop", "star", "flower", "square", "diamond", "gem")
EYES = ("round", "tall", "wide", "big", "bead")
WEAR = ("none", "glasses", "headphones", "bow", "beanie", "crown", "daisy")
LOOKS = {"shape": SHAPES, "eyes": EYES, "wear": WEAR}


def _picked(spark_id: str, part: str, choices: tuple) -> str:
    """One of CHOICES for a spark by its ID, always the same one: the
    page's sparkPick."""

    found = 2166136261
    for char in f"{part}:{spark_id}":
        found = ((found ^ ord(char)) * 16777619) & 0xFFFFFFFF
    return choices[(found >> 8) % len(choices)]


def look_of(spark: "Spark") -> dict[str, str]:
    """How SPARK is drawn: what it was given, the rest picked by its ID.
    Half of those given nothing to wear go without."""

    look = {}
    for part, choices in LOOKS.items():
        given = getattr(spark, part)
        look[part] = given if given in choices else _picked(
            spark.id, part,
            choices + ("none",) * (5 if part == "wear" else 0))
    return look


class SparkError(ValueError):
    """A spark that could not be made or found as asked."""


@dataclass
class Report:
    """What one shift had to say."""

    at: float
    text: str
    quiet: bool = False
    failed: bool = False
    read: bool = False
    steps: list[str] = field(default_factory=list)
    feedback: str = ""
    # What the user thought of it: 1 liked, -1 disliked, 0 not said.
    rating: int = 0
    # It stopped to ask: the user's yes or no carries it on.
    approval: bool = False
    # When its shift started (through any wait for approval), and whether
    # it was stopped part way, as the user asked: for a chat's work card.
    began: float = 0.0
    stopped: bool = False
    # Web chats that gave it a job, for the report to be posted into,
    # and the ones it has been posted into so far.
    chats: list[str] = field(default_factory=list)
    posted: list[str] = field(default_factory=list)
    # Documents it wrote this shift: {"path", "title"} each, newest last.
    files: list[dict] = field(default_factory=list)


@dataclass
class Message:
    """One line of a chat with a spark: the user's or the spark's."""

    at: float
    who: str  # "you" or "spark"
    text: str
    steps: list[str] = field(default_factory=list)
    failed: bool = False


# How far a spark's voice can be pitched, in semitones, up or down.
PITCH_MOST = 8


@dataclass
class Spark:
    """One spark, as kept on disk."""

    id: str
    name: str
    goal: str
    # Its job title, as a teammate's: "Repo watcher". "" for none.
    title: str = ""
    boundaries: str = ""
    every: int = DEFAULT_EVERY_MINUTES
    # Set times instead of every so often: a cron line, "0 9 * * 1-5",
    # in local time. "" runs it every EVERY minutes.
    at: str = ""
    colour: str = COLOURS[0]
    created: float = field(default_factory=time.time)
    paused: bool = False
    status: str = IDLE
    activity: str = ""
    notes: str = ""
    # When its notes last changed, or 0 for notes from before that was
    # kept, for a shift to know how old they are.
    notes_at: float = 0.0
    lessons: list[str] = field(default_factory=list)
    reports: list[Report] = field(default_factory=list)
    last_run: float = 0.0
    next_run: float = 0.0
    runs: int = 0
    # A shift asked for now, ahead of the schedule, even while paused.
    asked: bool = False
    chat: list[Message] = field(default_factory=list)
    # The project it works on, by its ID in the web UI's projects, or "":
    # its main one, where a chat with it starts.
    project: str = ""
    # More projects it works on besides, by their IDs.
    more_projects: list[str] = field(default_factory=list)
    # The model it runs on. "" for a spark from before one was chosen,
    # which runs on whatever Flash is set to.
    model: str = ""
    # Models it runs on instead, in order, when its own fails: refused,
    # down, out of quota. Before the model's own fallbacks (/fallbacks).
    fallbacks: list = field(default_factory=list)
    # The voice it speaks in on a call: one of the voices Settings offers
    # (Kokoro, Piper, an extension's), or "" for one picked for it. And
    # its pitch, in semitones up or down from that voice's own.
    voice: str = ""
    pitch: int = 0
    # A step that asks first, waiting on the user: what it is, and all
    # a shift needs to carry on from it. {} when nothing waits.
    pending: dict = field(default_factory=dict)
    # The user asked the shift running now to stop.
    stop_asked: bool = False
    # Changes of course for the shift running now, from a chat with the
    # user (steer_shift): it takes them at its next step.
    steers: list = field(default_factory=list)
    # A folder whose changes start a shift, besides the schedule.
    watch: str = ""
    # What else starts one, while events are on (triggers.SETTING): a new
    # email, a new iMessage, a change in an MCP server ("mcp:notes").
    events: list = field(default_factory=list)
    # What it froze itself until (wait_for_events): its schedule waits,
    # and the first of these to come in starts its next shift.
    waiting_on: list = field(default_factory=list)
    # Why the next shift starts early, for it to be told.
    why: str = ""
    # What other sparks handed it, for its next shift: {from, text, at}.
    inbox: list = field(default_factory=list)
    # Instructions taken by a shift, kept until its report is saved so a
    # keeper restart cannot silently discard the work.
    active_request: dict = field(default_factory=dict)
    # What it set itself to do at a time: {id, at, text, every}, EVERY
    # being "", "day", "week", "month" or "year" (a birthday).
    reminders: list = field(default_factory=list)
    # A good morning to the user each day at this time ("HH:MM", "" for
    # none), in its chat with them; with what they left unfinished, when
    # MORNING_TASKS (on by default for a lead). The day it last said it.
    morning: str = ""
    morning_tasks: bool = False
    # How it is drawn: its body, eyes and what it wears (LOOKS above); ""
    # for one picked by its id, which it then keeps.
    shape: str = ""
    eyes: str = ""
    wear: str = ""
    morning_sent: str = ""
    # When the answer being made now was started, or 0; and what it is
    # doing meanwhile.
    replying: float = 0.0
    reply_activity: str = ""
    # The team it is on, by the team's ID, or "" for none; and the spark
    # on that team it reports to, or "" for none (a lead, or on its own).
    team: str = ""
    reports_to: str = ""
    # A budget of tokens, only while BUDGET_ON: past it, the spark pauses
    # itself until its period (BUDGET_PERIOD) is out. SPENT is
    # {"period", "tokens"}: the period's key, and what it used in it.
    budget_on: bool = False
    # Its own permission mode: "" goes by Flash's, "ask" asks first,
    # "auto" runs commands and edits, "ultra" asks about nothing (only
    # where UltraAuto is offered). See mode_of.
    mode: str = ""
    budget: int = 0
    # What the budget counts by: "hour", "day", "week" or "month".
    budget_period: str = "month"
    spent: dict = field(default_factory=dict)
    # Paused by its budget, not by the user: it resumes at the new period.
    budget_paused: bool = False
    # Paused by Pause all or Stop all, not on its own: Resume all wakes
    # these, and leaves the ones paused one by one as they are.
    held: bool = False
    # Paused because its team was: resuming the team wakes these, and
    # leaves the ones paused one by one, or by Pause all, as they are.
    team_held: bool = False
    # Its model failed (why, which, and when): no shift starts on its
    # schedule until it is called on again, its model answers, or it is
    # given another. "" while its model works.
    unavailable: str = ""
    unavailable_model: str = ""
    unavailable_at: float = 0.0
    # Its other leads on its team, after REPORTS_TO, as equals: a spark
    # can report to two at once, a manager for each project it works on.
    also_reports_to: list = field(default_factory=list)

    @property
    def handle(self) -> str:
        return handle_of(self.name)

    @property
    def answering(self) -> bool:
        return bool(self.replying) and (
            time.time() - self.replying < REPLY_STALE_SECONDS
        )

    @property
    def unread(self) -> int:
        return sum(1 for r in self.reports if not r.read and not r.quiet)

    @property
    def waiting(self) -> bool:
        """Stopped on a step that asks, the user not having answered."""

        return self.status == WAITING and not self.pending.get("answer")

    def to_dict(self) -> dict:
        data = asdict(self)
        data["handle"] = self.handle
        data["answering"] = self.answering
        data["waiting"] = self.waiting
        data["model_used"] = model_of(self)
        data["model"] = modelaccounts.shown(self.model)
        data["fallbacks"] = modelaccounts.one_each(self.fallbacks or [])
        # What waits, as the user sees it: not the conversation behind it.
        data["pending"] = {
            k: self.pending[k] for k in ("label", "detail", "tool", "at")
            if k in self.pending
        }
        found = project_of(self)
        data["project"] = found.id if found else ""
        data["project_name"] = found.name if found else ""
        # Every project it works on, its main one first.
        data["projects"] = [{"id": p.id, "name": p.name}
                            for p in projects_of(self)]
        data["project_ids"] = [p["id"] for p in data["projects"]]
        data["unread"] = self.unread
        data["schedule"] = schedule_words(self)
        found_team = find_team(self.team) if self.team else None
        data["team_name"] = found_team.name if found_team else ""
        data["team_colour"] = found_team.colour if found_team else ""
        data["look"] = look_of(self)
        data["team_rules"] = found_team.rules if found_team else ""
        # Its leads' own files only: listing every spark reads each once.
        leads = leads_of(self)
        data["lead_ids"] = [lead.id for lead in leads]
        data["lead_names"] = [lead.name for lead in leads]
        data["lead_name"] = " and ".join(data["lead_names"])
        data["used"] = used_this_period(self)
        data["period_words"] = this_period(self)
        data["mode_used"] = mode_of(self)
        return data


def _titled(spark: Spark) -> str:
    # What follows the name in "You are Scout (@scout-spark), ...".
    return f", the user's {spark.title}" if spark.title else ""


def _title(text) -> str:
    return " ".join(str(text or "").split())[:TITLE_CHARS]


def handle_of(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return f"@{slug or 'spark'}-spark"


# --- Schedule words ------------------------------------------------------

_UNITS = {
    "m": 1, "min": 1, "mins": 1, "minute": 1, "minutes": 1,
    "h": 60, "hr": 60, "hrs": 60, "hour": 60, "hours": 60,
    "d": 1440, "day": 1440, "days": 1440,
    "w": 10080, "week": 10080, "weeks": 10080,
}
_WORDS = {
    "hourly": 60, "daily": 1440, "nightly": 1440, "weekly": 10080,
    "hour": 60, "day": 1440, "week": 10080,
}
_EVERY_RE = re.compile(r"^(?:every\s+)?(\d+(?:\.\d+)?)?\s*([a-z]+)$")


def _read_every(text) -> Optional[int]:
    """Minutes from "30m", "2 hours", "daily" or 45; None if TEXT is not
    a length of time."""

    if isinstance(text, (int, float)) and not isinstance(text, bool):
        return int(text)
    words = str(text or "").strip().lower()
    if not words:
        return DEFAULT_EVERY_MINUTES
    if words.isdigit():
        return int(words)
    if words in _WORDS or words.removeprefix("every ") in _WORDS:
        return _WORDS[words.removeprefix("every ")]
    match = _EVERY_RE.match(words)
    if not match or match.group(2) not in _UNITS:
        return None
    return int(float(match.group(1) or 1) * _UNITS[match.group(2)])


def parse_every(text) -> int:
    """Minutes between shifts, from "30m", "2 hours", "daily" or 45."""

    minutes = _read_every(text)
    if minutes is None:
        raise SparkError(
            f"Could not read {text!r} as a schedule. Try 30m, 2h, "
            "daily, or weekly."
        )
    if minutes < MIN_EVERY_MINUTES:
        raise SparkError(
            f"A spark runs at most every {MIN_EVERY_MINUTES} minutes."
        )
    return min(minutes, MAX_EVERY_MINUTES)


def parse_schedule(text) -> tuple[int, str]:
    """(minutes, at) for a spark's schedule, from every so often ("30m",
    "daily") or set times ("9am weekdays", "mon 8:30", a cron line). AT
    is "" for every so often; for set times, MINUTES is how often they
    come round at their busiest."""

    words = " ".join(str(text if text is not None else "").lower().split())
    if words.removeprefix("only ") in ON_CALL_WORDS or (
        _read_every(text) == ON_CALL
    ):
        return ON_CALL, ""
    if _read_every(text) is not None:
        return parse_every(text), ""
    try:
        expr = cron.parse(text)
    except cron.CronError as exc:
        raise SparkError(
            f"Could not read {text!r} as a schedule ({exc}). Try 30m, 2h, "
            "daily, or set times: 9am weekdays, mon 8:30, or a cron line."
        ) from None
    gap = cron.shortest_gap(expr, time.time()) / 60
    if gap < MIN_EVERY_MINUTES:
        raise SparkError(
            f"A spark runs at most every {MIN_EVERY_MINUTES} minutes."
        )
    return int(min(gap, MAX_EVERY_MINUTES)), expr


def schedule_words(spark) -> str:
    """How SPARK's schedule reads: "every 2 hours", "at 9am on weekdays".
    SPARK is a spark, or a template's dict."""

    at = spark.get("at", "") if isinstance(spark, dict) else spark.at
    every = spark["every"] if isinstance(spark, dict) else spark.every
    frozen = spark.get("waiting_on") if isinstance(spark, dict) \
        else getattr(spark, "waiting_on", None)
    if frozen:
        return "frozen until " + " or ".join(map(triggers.words, frozen)) \
            + " comes in"
    if not at and every == ON_CALL:
        return "only when called on"
    return cron.words(at) if at else f"every {every_words(every)}"


def on_call(spark) -> bool:
    """Whether SPARK has no schedule, and works only when called on.
    SPARK is a spark, or a template's dict."""

    at = spark.get("at", "") if isinstance(spark, dict) else spark.at
    every = spark.get("every") if isinstance(spark, dict) else spark.every
    return not at and every == ON_CALL


def next_shift(spark: Spark, after: float) -> float:
    """When SPARK's next shift is due, its last having ended at AFTER."""

    if spark.at:
        try:
            when = cron.next_after(spark.at, after)
        except cron.CronError:
            when = None
        if when is not None:
            return when
    # On call, nothing is due by the clock: due() never looks at it.
    return after + spark.every * 60


def _schedule(spark: Spark, every: int, at: str) -> None:
    """Put SPARK on a new schedule, its next shift moved to match."""

    spark.every, spark.at = every, at
    if at:
        # Set times wait for the next of them, not for one long gone.
        spark.next_run = next_shift(spark, time.time())
    elif spark.last_run:
        spark.next_run = next_shift(spark, spark.last_run)


def every_words(minutes: int) -> str:
    """How a schedule reads: "30 minutes", "2 hours", "day"."""

    for size, unit in ((10080, "week"), (1440, "day"), (60, "hour")):
        if minutes % size == 0:
            count = minutes // size
            return unit if count == 1 else f"{count} {unit}s"
    return f"{minutes} minutes"


def _since(then: float) -> str:
    if not then:
        return "never: this is your first shift"
    minutes = int((time.time() - then) // 60)
    if minutes < 60:
        return f"{minutes} minutes ago"
    if minutes < 2880:
        return f"{minutes // 60} hours ago"
    return f"{minutes // 1440} days ago"


# --- Storage -------------------------------------------------------------

_lock = threading.RLock()
_listeners: list[Callable[[], None]] = []


def sparks_dir() -> Path:
    # FLASH_DIR is read here, not bound at import, so a test can point
    # it at a temporary home.
    return FLASH_DIR / "sparks"


def _path(spark_id: str) -> Path:
    return sparks_dir() / f"{spark_id}.json"


def _from_dict(data: dict) -> Spark:
    known = {f.name for f in fields(Spark)}
    kept = {k: v for k, v in data.items() if k in known}
    report_fields = {f.name for f in fields(Report)}
    kept["reports"] = [
        Report(**{k: v for k, v in r.items() if k in report_fields})
        for r in data.get("reports") or []
        if isinstance(r, dict)
    ]
    message_fields = {f.name for f in fields(Message)}
    kept["chat"] = [
        Message(**{k: v for k, v in m.items() if k in message_fields})
        for m in data.get("chat") or []
        if isinstance(m, dict)
    ]
    return Spark(**kept)


def _load(path: Path) -> Optional[Spark]:
    try:
        return _from_dict(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError):
        return None


def _save(spark: Spark) -> None:
    folder = sparks_dir()
    folder.mkdir(parents=True, exist_ok=True)
    data = asdict(spark)
    temp = folder / f".{spark.id}.tmp"
    temp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    paths.replace(temp, _path(spark.id))


_depth = threading.local()


@contextlib.contextmanager
def _held():
    """This process's lock, and the same across processes.

    A spark's file is read, changed, and written whole. The keeper
    started at login and an open Flash can both do that to one spark at
    once, a shift finishing while you chat with it, and without this
    one write would lose the other's change. Reentrant, so a change
    made while one is held does not wait on itself.
    """

    with _lock:
        if getattr(_depth, "n", 0):
            _depth.n += 1
            try:
                yield
            finally:
                _depth.n -= 1
            return
        handle = _lock_edits()
        _depth.n = 1
        try:
            yield
        finally:
            _depth.n = 0
            if handle is not None:
                with contextlib.suppress(OSError):
                    handle.close()  # closing it lets the lock go


def _lock_edits():
    try:
        sparks_dir().mkdir(parents=True, exist_ok=True)
        handle = open(sparks_dir() / ".edit.lock", "a+b")  # held till done
    except OSError:
        return None
    try:
        if os.name == "nt":
            import msvcrt

            handle.seek(0)
            while True:
                try:
                    msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
                    break
                except OSError:
                    continue  # LK_LOCK gives up after ten seconds
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
    except OSError:
        handle.close()
        return None
    return handle


def _spark_files() -> list[Path]:
    # Not the dotfiles beside them: the keeper's heartbeat is JSON too.
    return [
        p for p in sparks_dir().glob("*.json") if not p.name.startswith(".")
    ]


def _changed() -> None:
    for listener in list(_listeners):
        try:
            listener()
        except Exception:  # noqa: BLE001, S110
            pass  # a listener never stops a shift


def on_change(listener: Callable[[], None]) -> None:
    """Call LISTENER whenever any spark changes: the web UI redraws."""

    with _lock:
        if listener not in _listeners:
            _listeners.append(listener)


def all_sparks() -> list[Spark]:
    """Every spark, oldest first."""

    folder = sparks_dir()
    if not folder.is_dir():
        return []
    with _lock:
        found = [_load(p) for p in _spark_files()]
    return sorted((s for s in found if s), key=lambda s: s.created)


def find(key: str) -> Optional[Spark]:
    """A spark by its ID, name, or handle, ignoring case and the @."""

    key = str(key or "").strip().lower().lstrip("@")
    if not key:
        return None
    for spark in all_sparks():
        if key in (
            spark.id, spark.name.lower(), spark.handle.lstrip("@"),
            spark.handle.lstrip("@").removesuffix("-spark"),
        ):
            return spark
    return None


def _must_find(key: str) -> Spark:
    spark = find(key)
    if spark is None:
        raise SparkError(f"No spark called {key!r}.")
    return spark


def _edit(key: str, change: Callable[[Spark], None]) -> Spark:
    with _held():
        spark = _must_find(key)
        change(spark)
        _save(spark)
    _changed()
    return spark


# --- The audit log -------------------------------------------------------
#
# Every spark has a log in ~/.flash/sparks/audit that is only ever added
# to (see flash/audit.py): what it ran and was told, and what was changed
# about it. It outlives the spark, so a removed one's record stays.


def audit_dir() -> Path:
    return sparks_dir() / "audit"


def log(spark_id: str, kind: str, **fields) -> None:
    """Add KIND to SPARK_ID's audit log. A log that cannot be written
    never stops what is being logged."""

    if not spark_id:
        return
    with contextlib.suppress(OSError), _held():
        audit.record(audit_dir(), spark_id, kind, **fields)


def audit_log(key: str, limit: Optional[int] = audit.READ_LIMIT) -> dict:
    """KEY's audit log, newest last, and whether it is intact."""

    spark = find(key)
    spark_id = spark.id if spark else str(key or "").strip()
    intact, count = audit.verify(audit_dir(), spark_id)
    return {
        "entries": audit.read(audit_dir(), spark_id, limit),
        "intact": intact, "checked": count,
        "path": str(audit_dir() / f"{spark_id}.jsonl"),
    }


def audit_export(key: str) -> str:
    spark = find(key)
    return audit.raw(audit_dir(), spark.id if spark else str(key or ""))


# --- Teams ---------------------------------------------------------------
#
# Sparks can be put in teams, and teams kept apart: a team for a project,
# one for the house. A spark is on one team or on none. Within a team,
# each spark may report to another, which makes an org chart: a lead
# hands work down to the sparks that report to it, and what they find
# comes up to it, to read at its next shift.
#
# As Paperclip's org charts are.

TEAM_NAME_CHARS = 32
MAX_TEAMS = 40
# How much of a report rolls up to the lead.
ROLLUP_CHARS = 600


@dataclass
class Team:
    id: str
    name: str
    colour: str = COLOURS[0]
    created: float = field(default_factory=time.time)
    # Paused as a whole: no member's shift starts on its schedule, and a
    # spark that joins it is paused too, until the team is resumed.
    paused: bool = False
    # Lines every spark on it keeps to, on top of its own boundaries, on
    # shifts and in chats alike. "" for none.
    rules: str = ""
    # The project the whole team works in: every spark on it has it, and
    # one that joins takes it on. "" for none.
    project: str = ""


def _teams_path() -> Path:
    return sparks_dir() / ".teams.json"


def _read_teams() -> list[Team]:
    try:
        data = json.loads(_teams_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    known = {f.name for f in fields(Team)}
    out = []
    for item in data if isinstance(data, list) else []:
        if isinstance(item, dict) and item.get("id") and item.get("name"):
            out.append(Team(**{k: v for k, v in item.items() if k in known}))
    return out


def _write_teams(found: list[Team]) -> None:
    folder = sparks_dir()
    folder.mkdir(parents=True, exist_ok=True)
    temp = folder / ".teams.tmp"
    temp.write_text(
        json.dumps([asdict(t) for t in found], indent=2), encoding="utf-8",
    )
    paths.replace(temp, _teams_path())


def teams() -> list[Team]:
    """Every team, oldest first."""

    with _lock:
        return sorted(_read_teams(), key=lambda t: t.created)


def find_team(key: str) -> Optional[Team]:
    """A team by its ID or name, ignoring case."""

    key = str(key or "").strip().casefold()
    if not key:
        return None
    return next(
        (t for t in teams() if key in (t.id, t.name.casefold())), None,
    )


def _must_find_team(key: str) -> Team:
    found = find_team(key)
    if found is None:
        raise SparkError(f"No team called {key!r}.")
    return found


def _team_name(name) -> str:
    name = " ".join(str(name or "").split())[:TEAM_NAME_CHARS]
    if not name:
        raise SparkError("A team needs a name.")
    return name


def create_team(name: str, colour: str = "") -> Team:
    """Make a team, wearing COLOUR (parse_colour) or the palette's next."""

    name = _team_name(name)
    chosen = parse_colour(colour) if str(colour or "").strip() else ""
    with _held():
        found = _read_teams()
        if any(t.name.casefold() == name.casefold() for t in found):
            raise SparkError(f"There is already a team called {name}.")
        if len(found) >= MAX_TEAMS:
            raise SparkError(f"There can be at most {MAX_TEAMS} teams.")
        team = Team(
            id=uuid.uuid4().hex[:8], name=name,
            colour=chosen or COLOURS[(len(found) + 2) % len(COLOURS)],
        )
        _write_teams([*found, team])
    _changed()
    return team


def update_team(key: str, name: str = "", colour: str = "") -> Team:
    """Give a team a new NAME or COLOUR (parse_colour); "" leaves it."""

    chosen = parse_colour(colour) if str(colour or "").strip() else ""
    with _held():
        found = _read_teams()
        team = next(
            (t for t in found if t.id == _must_find_team(key).id), None,
        )
        assert team is not None  # nosec B101 -- found above
        if str(name or "").strip():
            name = _team_name(name)
            if any(
                t.id != team.id and t.name.casefold() == name.casefold()
                for t in found
            ):
                raise SparkError(f"There is already a team called {name}.")
            team.name = name
        if chosen:
            team.colour = chosen
        _write_teams(found)
    _changed()
    return team


def remove_team(key: str) -> Team:
    """Take a team away. Its sparks stay, on no team."""

    with _held():
        team = _must_find_team(key)
        _write_teams([t for t in _read_teams() if t.id != team.id])
        for spark in all_sparks():
            if spark.team == team.id:
                spark.team, spark.reports_to = "", ""
                _release(spark)
                _save(spark)
                log(spark.id, "team", team="", was=team.name)
    _changed()
    return team


def _hold(spark: Spark) -> bool:
    """Pause SPARK for its team, unless it is paused already: whether it
    was."""

    if spark.paused:
        return False
    spark.paused = True
    spark.team_held = True
    return True


def _release(spark: Spark) -> bool:
    """Wake SPARK if its team's pause is what holds it: whether it did.
    One over its budget stays paused, by the budget now."""

    if not spark.team_held:
        return False
    spark.team_held = False
    if over_budget(spark):
        spark.budget_paused = True
        return False
    spark.paused = False
    if spark.next_run < time.time():
        # Back from a pause, it picks up now rather than at once for
        # every shift it missed.
        spark.next_run = time.time()
    return True


def _set_team_paused(key: str, paused: bool) -> tuple[Team, list[Spark]]:
    with _held():
        team = _must_find_team(key)
        found = _read_teams()
        for one in found:
            if one.id == team.id:
                one.paused = paused
                team = one
        _write_teams(found)
        changed = []
        for spark in members(team.id):
            if (_hold if paused else _release)(spark):
                _save(spark)
                changed.append(spark)
    for spark in changed:
        log(spark.id, "paused" if paused else "resumed", team=team.name)
    from . import teamchat  # deferred: it builds on this module

    with contextlib.suppress(Exception):
        teamchat.event(team.id, None, "paused" if paused else "resumed")
    _changed()
    if not paused:
        wake()
    return team, changed


def set_team_rules(key: str, rules: str) -> Team:
    """Give a team RULES that every spark on it keeps to, on top of its
    own boundaries, on its shifts and in chats alike; "" takes them
    away. Its members' audit logs and its chat hear of a change."""

    rules = str(rules or "").strip()[:TEAM_RULES_CHARS]
    with _held():
        team = _must_find_team(key)
        if team.rules == rules:
            return team
        found = _read_teams()
        for one in found:
            if one.id == team.id:
                one.rules = rules
                team = one
        _write_teams(found)
        on_it = members(team.id)
    for spark in on_it:
        log(spark.id, "team_rules", team=team.name, rules=rules)
    from . import teamchat  # deferred: it builds on this module

    with contextlib.suppress(Exception):
        teamchat.event(
            team.id, None,
            "set the rules of" if rules else "cleared the rules of", rules,
        )
    _changed()
    return team


def set_team_project(key: str, project: str) -> tuple[Team, list[Spark]]:
    """Put the whole of KEY's team on PROJECT, by ID or name, or on none
    with "": every spark on it now, and any that joins it later. Taken
    off, the sparks the team had put there leave it too; one moved to
    another project since keeps that one. The team, and the sparks it
    moved."""

    project_id = resolve_project(project)
    with _held():
        team = _must_find_team(key)
        before = team.project
        found = _read_teams()
        for one in found:
            if one.id == team.id:
                one.project = project_id
                team = one
        _write_teams(found)
        moved = []
        for spark in members(team.id):
            now = project_id or (
                "" if spark.project == before else spark.project
            )
            if spark.project != now:
                # A project of its own, not the team's, it keeps working
                # on beside the team's.
                own = spark.project if spark.project not in ("", before) \
                    else ""
                spark.project = now
                spark.more_projects = [
                    p for p in [*spark.more_projects, own]
                    if p and p != now]
                _save(spark)
                moved.append(spark)
    from . import workspace  # deferred: only a team with one needs it

    named = workspace.project(project_id) if project_id else None
    name = named.name if named else ""
    for spark in moved:
        log(spark.id, "project", project=name, team=team.name)
    from . import teamchat  # deferred: it builds on this module

    with contextlib.suppress(Exception):
        teamchat.event(
            team.id, None,
            "set the project of" if name else "cleared the project of",
            name,
        )
    _changed()
    return team, moved


def team_project(team: Optional[Team]):
    """TEAM's project, or None: none given, or the project is gone."""

    if team is None or not team.project:
        return None
    from . import workspace  # deferred: only a team with one needs it

    return workspace.project(team.project)


def lines_of(spark: Spark) -> str:
    """The lines SPARK must not cross: its own boundaries, then its
    team's rules. "" for none."""

    team = find_team(spark.team) if spark.team else None
    rules = team.rules if team else ""
    if not rules:
        return spark.boundaries
    return "\n\n".join(part for part in (
        spark.boundaries,
        f"Your team's rules ({team.name}), for every spark on it:\n{rules}",
    ) if part)


def pause_team(key: str) -> tuple[Team, list[Spark]]:
    """Pause a whole team: no member's shift starts on its schedule
    until resume_team. A shift running now finishes. The team, and the
    sparks it paused."""

    return _set_team_paused(key, True)


def resume_team(key: str) -> tuple[Team, list[Spark]]:
    """Wake the sparks pause_team paused. Those paused one by one, by
    Pause all, or by their budget, stay as they are."""

    return _set_team_paused(key, False)


def members(team_id: str) -> list[Spark]:
    return [s for s in all_sparks() if team_id and s.team == team_id]


def reports_of(spark: Spark) -> list[Spark]:
    """The sparks that report to SPARK, alone or with another lead."""

    return [
        s for s in all_sparks()
        if s.team == spark.team and (
            s.reports_to == spark.id or spark.id in (s.also_reports_to or [])
        )
    ]


def lead_of(spark: Spark) -> Optional[Spark]:
    """The spark SPARK reports to first, if it is still on its team."""

    if not spark.reports_to or not spark.team:
        return None
    lead = find(spark.reports_to)
    return lead if lead is not None and lead.team == spark.team else None


def leads_of(spark: Spark) -> list[Spark]:
    """Every spark SPARK reports to, still on its team: its first lead,
    then the others, as equals."""

    if not spark.team:
        return []
    out: list[Spark] = []
    for lead_id in [spark.reports_to, *(spark.also_reports_to or [])]:
        if not lead_id or lead_id == spark.id or any(
            lead.id == lead_id for lead in out
        ):
            continue
        lead = _load(_path(lead_id))
        if lead is not None and lead.team == spark.team:
            out.append(lead)
    return out


def _reports_up_to(start: Spark, target_id: str) -> bool:
    """Whether START reports, through any of its leads, up to TARGET_ID."""

    todo, seen = [start], set()
    while todo:
        spark = todo.pop()
        if spark.id == target_id:
            return True
        if spark.id in seen:
            continue
        seen.add(spark.id)
        todo.extend(leads_of(spark))
    return False


def set_team(key: str, team_key: str = "") -> Spark:
    """Put KEY on TEAM_KEY's team, or on none with "". It reports to no
    one there until told to, and those that reported to it from its old
    team now report to no one."""

    team = _must_find_team(team_key) if str(team_key or "").strip() else None
    with _held():
        spark = _must_find(key)
        before = spark.team
        spark.team = team.id if team else ""
        if spark.team != before:
            spark.reports_to = ""
            spark.also_reports_to = []
            # Out of a paused team, it is its own again; into one, it
            # waits with the rest.
            _release(spark)
            if team is not None and team.paused:
                _hold(spark)
            # A team on a project brings its newcomers onto it.
            if team_project(team) is not None:
                spark.project = team.project
            for other in all_sparks():
                if other.id == spark.id:
                    continue
                if _let_go_of(other, spark.id, ""):
                    _save(other)
        _save(spark)
    log(spark.id, "team", team=team.name if team else "")
    if team is not None and spark.team != before:
        from . import teamchat  # deferred: it builds on this module

        with contextlib.suppress(Exception):
            teamchat.event(team.id, spark, "joined")
    _changed()
    return spark


MAX_LEADS = 4


def set_lead(key: str, lead_key: str = "") -> Spark:
    """Have KEY report to LEAD_KEY, a spark on its team, or to no one."""

    return set_leads(key, [lead_key] if str(lead_key or "").strip() else [])


def set_leads(key: str, keys: list) -> Spark:
    """Have KEY report to every spark KEYS names, on its team, as equals:
    two managers, say, one for each project it works on. Its own news
    goes up to all of them; work one hands it goes back to that one. An
    empty KEYS, or "none", is no one."""

    with _held():
        spark = _must_find(key)
        leads: list[Spark] = []
        for wanted in keys or []:
            wanted = str(wanted or "").strip()
            if not wanted or wanted.lower() == "none":
                continue
            lead = _must_find(wanted)
            if lead.id == spark.id:
                raise SparkError(f"{spark.name} cannot report to itself.")
            if not spark.team or lead.team != spark.team:
                raise SparkError(
                    f"{lead.name} is not on {spark.name}'s team: put them "
                    "on the same team first."
                )
            # No circles: a lead must not already report up to it.
            if _reports_up_to(lead, spark.id):
                raise SparkError(
                    f"{lead.name} already reports to {spark.name}, "
                    "so it cannot be the other way round too."
                )
            if all(found.id != lead.id for found in leads):
                leads.append(lead)
        if len(leads) > MAX_LEADS:
            raise SparkError(
                f"A spark can report to at most {MAX_LEADS} others."
            )
        spark.reports_to = leads[0].id if leads else ""
        spark.also_reports_to = [lead.id for lead in leads[1:]]
        _save(spark)
    names = [lead.name for lead in leads]
    log(spark.id, "reports_to", lead=" and ".join(names), leads=names)
    _changed()
    return spark


def _let_go_of(spark: Spark, gone: str, instead: str) -> bool:
    """Take GONE out of SPARK's leads, putting INSTEAD where it was first:
    whether anything changed."""

    also = [i for i in spark.also_reports_to or [] if i != gone]
    changed = also != list(spark.also_reports_to or [])
    if spark.reports_to == gone:
        spark.reports_to = instead
        changed = True
    if not spark.reports_to and also:
        spark.reports_to = also.pop(0)
    also = [i for i in also if i != spark.reports_to]
    spark.also_reports_to = also
    return changed


def org_chart(team_id: str) -> list[dict]:
    """TEAM_ID's sparks as a tree: those reporting to no one at the top,
    each with its reports under it, as {"id", "reports": [...]}."""

    found = members(team_id)
    return _tree(
        [s.id for s in found], {s.id: [s.reports_to] for s in found},
    )


def _tree(ids: list, leads: dict, names: Optional[dict] = None) -> list:
    """IDS as a tree by each one's first lead in LEADS (id to a list of
    lead ids): those whose first lead is not among them at the top, as
    {"id", "reports": [...]}, with "name" from NAMES when given."""

    present = set(ids)
    under: dict[str, list[str]] = {}
    for i in ids:
        first = next(iter(leads.get(i) or []), "")
        under.setdefault(first if first in present else "", []).append(i)

    def node(i: str, seen: frozenset) -> dict:
        out = {"id": i, "reports": [
            node(r, seen | {r}) for r in under.get(i, []) if r not in seen
        ]}
        if names is not None:
            out["name"] = names.get(i, "")
        return out

    return [node(i, frozenset({i})) for i in under.get("", [])]


def _roll_up(spark: Spark, report: "Report") -> None:
    """Give SPARK's news to every spark it reports to, for their next
    shifts: not a reason to start one, as handing work over is."""

    leads = leads_of(spark)
    if not leads or report.quiet or report.failed or report.approval:
        return
    text = " ".join(report.text.split())
    if len(text) > ROLLUP_CHARS:
        text = text[:ROLLUP_CHARS].rstrip() + " [...]"

    def give(other: Spark) -> None:
        other.inbox.append({
            "from": spark.name, "text": text, "at": report.at,
            "rollup": True,
        })
        del other.inbox[:-MAX_INBOX]

    for lead in leads:
        with contextlib.suppress(SparkError):
            _edit(lead.id, give)


def _answer_askers(
    spark: Spark, report: "Report", askers: list[str],
) -> list[str]:
    """Give SPARK's report to each spark in ASKERS that handed it work
    this shift: theirs to read on their next shift, or now for one on
    call. The names of those answered."""

    if report.approval or not askers:
        return []
    text = " ".join(report.text.split())
    if len(text) > ROLLUP_CHARS:
        text = text[:ROLLUP_CHARS].rstrip() + " [...]"
    if report.failed:
        text = f"Could not finish it: {text}"
    answered: list[str] = []
    called = False
    for asker_id in askers:
        if asker_id == spark.id:
            continue

        def give(target: Spark) -> None:
            nonlocal called
            target.inbox.append({
                "from": spark.name, "text": text, "at": report.at,
                "answer": True,
            })
            del target.inbox[:-MAX_INBOX]
            if on_call(target) and not over_budget(target):
                target.asked = True
                called = True

        with contextlib.suppress(SparkError):
            target = _edit(asker_id, give)
            answered.append(target.name)
            log(asker_id, "answered", by=spark.name, report=text)
    if called:
        wake()
    return answered


def reacted(
    key: str, emoji: str, by: str, quote: str, where: str, mark: str,
    on: bool = True,
) -> None:
    """Tell the spark KEY that BY (a name, or "The user") put EMOJI on
    what it said, QUOTE, WHERE: a note for its next shift, and its chats
    till then; not a reason to start one. MARK names the message, the
    emoji and who, so one reaction is noted once; taken off (ON false)
    before it was read, its note goes too."""

    def change(spark: Spark) -> None:
        spark.inbox[:] = [
            item for item in spark.inbox if item.get("reaction") != mark
        ]
        if not on:
            return
        spark.inbox.append({
            "from": by, "text": quote, "at": time.time(),
            "reaction": mark, "emoji": emoji, "where": where,
        })
        noted = [item for item in spark.inbox if item.get("reaction")]
        for item in noted[:-MAX_REACTION_NOTES]:
            spark.inbox.remove(item)

    with contextlib.suppress(SparkError):
        _edit(key, change)
        if on:
            log(key, "reacted_to", by=by, emoji=emoji)


def _reaction_lines(items: list) -> str:
    """Each reaction note in ITEMS, as a line: who, what, on what."""

    return "\n".join(
        f"- {item.get('from', 'A spark')} reacted {item.get('emoji', '')} "
        f"in {item.get('where', 'the chat')} to: {item.get('text', '')}"
        for item in items
    )


def _call_mentioned(spark: Spark, report: "Report") -> None:
    """The sparks SPARK's report @mentions get it, for their next shift;
    one on call is called on by it, and works on it now."""

    if report.quiet or report.failed or report.approval:
        return
    text = " ".join(report.text.split())
    if len(text) > ROLLUP_CHARS:
        text = text[:ROLLUP_CHARS].rstrip() + " [...]"
    called = False
    for other in mentioned(report.text):
        if other.id == spark.id:
            continue

        def give(target: Spark) -> None:
            nonlocal called
            # A lead it rolled up to, or one it answered, has the report
            # already: that note says it was mentioned, not a second one.
            had = next((
                item for item in target.inbox
                if item.get("at") == report.at
                and item.get("from") == spark.name
                and (item.get("rollup") or item.get("answer"))
            ), None)
            if had is not None:
                had["mentioned"] = True
            else:
                target.inbox.append({
                    "from": spark.name, "text": text, "at": report.at,
                    "mentioned": True,
                })
                del target.inbox[:-MAX_INBOX]
            if on_call(target) and not over_budget(target):
                target.asked = True
                called = True

        with contextlib.suppress(SparkError):
            _edit(other.id, give)
            log(other.id, "mentioned", by=spark.name)
    if called:
        wake()


def _team_news(
    spark: Spark, report: "Report", answered: Optional[list] = None,
) -> None:
    """Put SPARK's report, or its failed shift, in its team's chat: for
    whoever handed it the work, when someone did."""

    if not spark.team or report.quiet or report.approval:
        return
    from . import teamchat  # deferred: it builds on this module

    with contextlib.suppress(Exception):
        teamchat.event(
            spark.team, spark, "failed" if report.failed else "report",
            report.text, report.files, whom=" and ".join(answered or []),
            report=report,
        )


def _ask_news(spark: Spark, ask_id: str, label: str, detail: str = "") -> None:
    """Put what SPARK waits on the user's yes for in its team's chat, as
    a card to answer there: ASK_ID says what it answers."""

    if not spark.team:
        return
    from . import teamchat  # deferred: it builds on this module

    with contextlib.suppress(Exception):
        teamchat.ask(spark.team, spark, ask_id, label, detail)


# --- Budgets -------------------------------------------------------------
#
# Off unless switched on for a spark. On, the spark has a number of
# tokens an hour, a day, a week or a month (the default), counted over
# every shift, chat and answer it gives; past it, it pauses itself, and
# starts again when that period turns. As Paperclip's per-agent budgets
# do.

MIN_BUDGET = 1000
MAX_BUDGET = 1_000_000_000
BUDGET_PERIODS = ("hour", "day", "week", "month")
DEFAULT_BUDGET_PERIOD = "month"
# Each period: how its key is written, "this ...", and when it turns.
_PERIODS = {
    "hour": ("%Y-%m-%dT%H", "this hour", "the hour"),
    "day": ("%Y-%m-%d", "today", "the day"),
    "week": ("%G-W%V", "this week", "the week"),
    "month": ("%Y-%m", "this month", "the month"),
}
_PERIOD_WORDS = {
    "h": "hour", "hr": "hour", "hour": "hour", "hourly": "hour",
    "hours": "hour", "d": "day", "day": "day", "daily": "day",
    "days": "day", "w": "week", "wk": "week", "week": "week",
    "weekly": "week", "weeks": "week", "mo": "month", "month": "month",
    "monthly": "month", "months": "month",
}


def period_of(spark: Spark) -> str:
    period = getattr(spark, "budget_period", "") or DEFAULT_BUDGET_PERIOD
    return period if period in _PERIODS else DEFAULT_BUDGET_PERIOD


def parse_period(word) -> str:
    """A budget period, from "day", "daily", "d", "a week"..."""

    text = str(word or "").strip().lower()
    for lead in ("per ", "a ", "an ", "each ", "every ", "/"):
        text = text.removeprefix(lead)
    found = _PERIOD_WORDS.get(text.strip())
    if found is None:
        raise SparkError(
            f"Could not read {word!r} as a period: hour, day, week or month."
        )
    return found


def _period_key(period: str, when: Optional[float] = None) -> str:
    return time.strftime(_PERIODS[period][0], time.localtime(when))


def this_period(spark: Spark) -> str:
    """How SPARK's budget period is said: "today", "this week"..."""

    return _PERIODS[period_of(spark)][1]


def used_this_period(spark: Spark) -> int:
    """The tokens SPARK has used in its budget's period so far: this
    month, unless its budget counts by the hour, day or week."""

    spent = spark.spent or {}
    # "month" is what a spark from before periods kept its key under.
    key = spent.get("period", spent.get("month"))
    if key != _period_key(period_of(spark)):
        return 0
    try:
        return int(spent.get("tokens") or 0)
    except (TypeError, ValueError):
        return 0


used_this_month = used_this_period  # what it was called first


def over_budget(spark: Optional[Spark]) -> bool:
    """Whether SPARK has a budget on and has used all of it."""

    return bool(
        spark is not None and spark.budget_on and spark.budget > 0
        and used_this_period(spark) >= spark.budget
    )


def out_of_budget(spark: Spark) -> str:
    """What SPARK says when asked something with its budget spent."""

    return (
        f"I have used my budget for {this_period(spark)}. Raise it or "
        "switch it off in my settings, and I am back."
    )


def budget_words(spark: Spark) -> str:
    """SPARK's budget as it reads: "50,000 tokens a day"."""

    period = period_of(spark)
    return f"{spark.budget:,} tokens a{'n' if period == 'hour' else ''} " \
        f"{period}"


def parse_budget(value) -> int:
    """A budget in tokens, from 50000, "50k", "2m" or "1.5M"."""

    text = str(value or "").strip().lower().replace(",", "").replace("_", "")
    scale = 1
    if text.endswith(("k", "m")):
        scale = 1000 if text[-1] == "k" else 1_000_000
        text = text[:-1]
    text = text.removesuffix(" tokens").strip()
    try:
        tokens = int(float(text) * scale)
    except ValueError:
        raise SparkError(
            f"Could not read {value!r} as a budget. Try 200000, 200k or 2m."
        ) from None
    if tokens < MIN_BUDGET:
        raise SparkError(f"A budget is at least {MIN_BUDGET:,} tokens.")
    return min(tokens, MAX_BUDGET)


def parse_budget_with_period(value) -> tuple[int, Optional[str]]:
    """Tokens and a period, from "50k", "50k/day", "50k a week" or "2m
    monthly"; the period None when it says none."""

    text = " ".join(str(value or "").replace("/", " / ").split())
    for joiner in (" / ", " per ", " an ", " a ", " each ", " "):
        tokens, _, period = text.partition(joiner)
        if period and period.strip().lower() in _PERIOD_WORDS:
            return parse_budget(tokens), parse_period(period)
    return parse_budget(text), None


def set_budget(key: str, on: bool, tokens=None, period=None) -> Spark:
    """Switch KEY's budget on, with TOKENS a PERIOD (an hour, a day, a
    week or a month), or off. A spark the budget paused goes back to work
    when it is raised past what it has used, or switched off."""

    limit = parse_budget(tokens) if tokens not in (None, "") else None
    chosen = parse_period(period) if period not in (None, "") else None

    def change(spark: Spark) -> None:
        spark.budget_on = bool(on)
        if limit is not None:
            spark.budget = limit
        if chosen is not None:
            spark.budget_period = chosen
        if spark.budget_on and spark.budget <= 0:
            raise SparkError("Say how many tokens it may use.")
        if spark.budget_paused and not over_budget(spark):
            spark.budget_paused = False
            spark.paused = False
            spark.next_run = min(spark.next_run, time.time())

    spark = _edit(key, change)
    log(spark.id, "budget", on=spark.budget_on, tokens=spark.budget,
        period=period_of(spark))
    wake()
    return spark


def spend(spark_id: str, tokens: int) -> bool:
    """Count TOKENS against SPARK_ID's budget period. True when that puts
    it over its budget: it is paused then, and says so in a report."""

    tokens = max(0, int(tokens or 0))
    if not tokens:
        return over_budget(find(spark_id))
    paused_now = False
    with _held():
        spark = find(spark_id)
        if spark is None:
            return False
        key = _period_key(period_of(spark))
        spent = spark.spent or {}
        if spent.get("period", spent.get("month")) != key:
            spark.spent = {"period": key, "tokens": 0}
        spark.spent["tokens"] = int(spark.spent.get("tokens") or 0) + tokens
        over = over_budget(spark)
        if over and not spark.budget_paused:
            spark.paused = True
            spark.budget_paused = True
            paused_now = True
            turns = _PERIODS[period_of(spark)][2]
            spark.reports.append(Report(
                at=time.time(),
                text=(
                    f"Paused: I used my budget of {budget_words(spark)} "
                    f"for {this_period(spark)}. I start again when {turns} "
                    "turns, or sooner if you raise my budget or switch it "
                    "off."
                ),
            ))
            del spark.reports[:-MAX_REPORTS]
        _save(spark)
    if paused_now:
        log(spark_id, "budget_paused", used=used_this_period(spark),
            tokens=spark.budget, period=period_of(spark))
        _changed()
    return over


def renew_budgets() -> None:
    """Start again the sparks their budget paused, once the period that
    paused them is over."""

    for spark in all_sparks():
        if spark.budget_paused and not over_budget(spark):
            def change(found: Spark) -> None:
                found.budget_paused = False
                found.paused = False
                found.next_run = min(found.next_run, time.time())

            with contextlib.suppress(SparkError):
                _edit(spark.id, change)
                log(spark.id, "budget_renewed", period=period_of(spark),
                    key=_period_key(period_of(spark)))


def _tokens_of(response) -> int:
    """What one model call cost: the prompt it read and what it wrote."""

    total = 0
    for name in ("prompt_eval_count", "eval_count"):
        value = getattr(response, name, None)
        if value is None and isinstance(response, dict):
            value = response.get(name)
        try:
            total += int(value or 0)
        except (TypeError, ValueError):
            pass
    return total


# --- Hiring --------------------------------------------------------------
#
# A spark that needs another on its team proposes one, and one that
# leads others can propose letting one of them go. Neither happens until
# the user says yes: as the board approves hires in Paperclip. Proposals
# wait in ~/.flash/sparks/.hires.json.

MAX_PENDING_HIRES = 3
REASON_CHARS = 600


def _hires_path() -> Path:
    return sparks_dir() / ".hires.json"


def _read_hires() -> list[dict]:
    try:
        data = json.loads(_hires_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [h for h in data if isinstance(h, dict)] if isinstance(
        data, list
    ) else []


def _write_hires(found: list[dict]) -> None:
    folder = sparks_dir()
    folder.mkdir(parents=True, exist_ok=True)
    temp = folder / ".hires.tmp"
    # The decided ones are kept a while, for the record, not for ever.
    temp.write_text(json.dumps(found[-100:], indent=2), encoding="utf-8")
    paths.replace(temp, _hires_path())


def hires(pending: bool = True) -> list[dict]:
    """Proposals to hire or let go, oldest first: only those waiting on
    the user, unless PENDING is False."""

    with _lock:
        found = _read_hires()
    return [h for h in found if h.get("status") == "pending" or not pending]


def _hire_leads(by: Spark, reports_to) -> list[Spark]:
    """The sparks a hire BY proposes would report to: those REPORTS_TO
    names (a list, or names split by commas), on BY's team. None means
    BY itself; "none" no one."""

    if reports_to is None:
        return [by] if by.team else []
    if isinstance(reports_to, str):
        reports_to = re.split(r",|\band\b", reports_to)
    wanted = [
        " ".join(str(key or "").split()) for key in reports_to or []
    ]
    wanted = [key for key in wanted if key and key.lower() != "none"]
    if wanted and not by.team:
        raise SparkError(
            "You are not on a team, so a hire cannot report to anyone."
        )
    leads: list[Spark] = []
    for key in wanted:
        lead = by if key.lower() in ("me", "myself") else _must_find(key)
        if lead.team != by.team:
            raise SparkError(
                f"{lead.name} is not on your team: a hire reports to "
                "sparks on it."
            )
        if all(found.id != lead.id for found in leads):
            leads.append(lead)
    if len(leads) > MAX_LEADS:
        raise SparkError(f"A hire can report to at most {MAX_LEADS}.")
    return leads


def propose_hire(
    by_key: str, name: str, goal: str, title: str = "", every="",
    boundaries: str = "", reason: str = "", *, reports_to=None,
    colour: str = "", model: str = "", project: str = "",
    watch: str = "", paused: bool = False, budget: str = "",
) -> dict:
    """BY_KEY asks the user to hire a new spark onto its team: all of
    it, from its instructions to who it reports to (BY_KEY itself unless
    REPORTS_TO says), its colour, model, project, the folder it watches,
    whether it starts paused, and a budget such as "50k a day"."""

    by = _must_find(by_key)
    name = " ".join(str(name or "").split())[:NAME_CHARS]
    goal = str(goal or "").strip()[:GOAL_CHARS]
    if not name or not goal:
        raise SparkError("A hire needs a name and a goal.")
    _not_reserved(name)
    if find(handle_of(name)) is not None:
        raise SparkError(f"There is already a spark called {name}.")
    minutes, at = parse_schedule(every or DEFAULT_EVERY_MINUTES)
    leads = _hire_leads(by, reports_to)
    chosen = parse_colour(colour) if str(colour or "").strip() else ""
    project_id = resolve_project(project)
    tokens, period = (
        parse_budget_with_period(budget) if str(budget or "").strip()
        else (0, None)
    )
    wanted = {
        "name": name, "title": _title(title), "goal": goal,
        "every": minutes, "at": at,
        "boundaries": str(boundaries or "").strip()[:BOUNDARY_CHARS],
        "reports_to": [lead.id for lead in leads],
        "reports_to_names": [lead.name for lead in leads],
        "colour": chosen, "model": _model_name(model),
        "project": project_id, "watch": _watch_folder(watch),
        "paused": bool(paused), "budget": tokens,
        "budget_period": period or (
            DEFAULT_BUDGET_PERIOD if tokens else ""
        ),
    }
    if project_id:
        from . import workspace  # deferred: only a hire with one needs it

        wanted["project_name"] = workspace.project(project_id).name
    with _held():
        found = _read_hires()
        waiting = [
            h for h in found
            if h.get("status") == "pending" and h.get("by") == by.id
        ]
        if len(waiting) >= MAX_PENDING_HIRES:
            raise SparkError(
                "You already have proposals waiting on the user. Wait for "
                "their answer first."
            )
        hire = {
            "id": uuid.uuid4().hex[:8], "kind": "hire", "by": by.id,
            "by_name": by.name, "at": time.time(), "status": "pending",
            "reason": " ".join(
                tidy(str(reason or "")).split()
            )[:REASON_CHARS],
            "spark": wanted,
        }
        _write_hires([*found, hire])
    log(by.id, "hire_proposed", hire=hire["id"], name=name, goal=goal,
        reason=hire["reason"])
    _changed()
    return hire


def hire_details(hire: dict) -> list[str]:
    """What else a proposed hire would be, besides its name and goal,
    each as it reads: "reports to Lead", "every 2 hours"..."""

    if hire.get("kind") == "reorg":
        return [reorg_line(m) for m in hire.get("changes", [])]
    if hire.get("kind") != "hire":
        return []
    wanted = hire.get("spark") or {}
    out = []
    if "reports_to" in wanted:
        names = wanted.get("reports_to_names") or []
        out.append(
            "reports to " + " and ".join(names) if names
            else "reports to no one"
        )
    out.append(schedule_words(wanted))
    if wanted.get("boundaries"):
        out.append(f"never: {wanted['boundaries']}")
    if wanted.get("model"):
        out.append(f"on {wanted['model']}")
    if wanted.get("project"):
        out.append(f"works on {wanted.get('project_name') or 'a project'}")
    if wanted.get("watch"):
        out.append(f"watches {wanted['watch']}")
    if wanted.get("budget"):
        period = wanted.get("budget_period") or DEFAULT_BUDGET_PERIOD
        out.append(
            f"{wanted['budget']:,} tokens a{'n' if period == 'hour' else ''}"
            f" {period}"
        )
    if wanted.get("paused"):
        out.append("starts paused")
    return out


def propose_removal(by_key: str, target_key: str, reason: str = "") -> dict:
    """BY_KEY asks the user to let TARGET_KEY go: one that reports to it."""

    by = _must_find(by_key)
    target = _must_find(target_key)
    if not by.team or target.team != by.team or by.id not in [
        lead.id for lead in leads_of(target)
    ]:
        raise SparkError(
            f"{target.name} does not report to you: you can only propose "
            "letting go of your own reports."
        )
    with _held():
        found = _read_hires()
        if any(
            h.get("status") == "pending" and h.get("kind") == "remove"
            and h.get("target") == target.id for h in found
        ):
            raise SparkError(f"Letting {target.name} go is already proposed.")
        hire = {
            "id": uuid.uuid4().hex[:8], "kind": "remove", "by": by.id,
            "by_name": by.name, "at": time.time(), "status": "pending",
            "target": target.id, "target_name": target.name,
            "reason": " ".join(
                tidy(str(reason or "")).split()
            )[:REASON_CHARS],
        }
        _write_hires([*found, hire])
    log(by.id, "removal_proposed", hire=hire["id"], target=target.name,
        reason=hire["reason"])
    _changed()
    return hire


MAX_REORG_CHANGES = 20


def _team_leads(team_id: str) -> dict[str, list[str]]:
    """Each spark on TEAM_ID and the ids of the leads it reports to on it,
    first lead first."""

    return {
        s.id: [lead.id for lead in leads_of(s)] for s in members(team_id)
    }


def _circle_in(leads: dict[str, list[str]]) -> list[str]:
    """A loop of reporting in LEADS (id to lead ids), as the ids round
    it, or [] when there is none."""

    state: dict[str, int] = {}
    path: list[str] = []

    def visit(i: str) -> list[str]:
        state[i] = 1
        path.append(i)
        for up in leads.get(i, []):
            if state.get(up) == 1:
                return path[path.index(up):] + [up]
            if up in leads and not state.get(up):
                found = visit(up)
                if found:
                    return found
        state[i] = 2
        path.pop()
        return []

    for i in leads:
        if not state.get(i):
            found = visit(i)
            if found:
                return found
    return []


def _reorg_after(team_id: str, changes: list[dict]) -> tuple[dict, dict]:
    """TEAM_ID's leads now and after CHANGES ({"spark": id, "to": [lead
    ids]}), checked: everyone still on the team, nobody their own lead,
    at most MAX_LEADS each and no loops. Raises SparkError otherwise."""

    before = _team_leads(team_id)
    after = {k: list(v) for k, v in before.items()}
    for change in changes:
        if change["spark"] not in after:
            raise SparkError(
                f"{change.get('name') or 'A spark'} is no longer on the team."
            )
        for lead in change["to"]:
            if lead not in after:
                raise SparkError("A lead in it is no longer on the team.")
        after[change["spark"]] = list(change["to"])
    loop = _circle_in(after)
    if loop:
        names = {s.id: s.name for s in members(team_id)}
        raise SparkError(
            "That makes a loop: " + " reports to ".join(
                names.get(i, "?") for i in loop
            ) + "."
        )
    return before, after


def propose_reorg(by_key: str, changes: list, reason: str = "") -> dict:
    """BY_KEY asks the user to change who reports to whom on its team:
    CHANGES is a list of {"spark": name, "reports_to": [names]} (["none"]
    or [] for no one). Kept with the chart as it is and as it would be,
    and what changed, for the user to see before saying yes."""

    by = _must_find(by_key)
    if not by.team:
        raise SparkError("You are not on a team, so there is none to change.")
    team = _must_find_team(by.team)
    if not isinstance(changes, list) or not changes:
        raise SparkError("Say who should report to whom.")
    if len(changes) > MAX_REORG_CHANGES:
        raise SparkError(f"At most {MAX_REORG_CHANGES} changes at a time.")
    asked: dict[str, list[str]] = {}
    for change in changes:
        if not isinstance(change, dict):
            raise SparkError("Each change is {spark, reports_to}.")
        who = _must_find(str(change.get("spark", "")))
        if who.team != by.team:
            raise SparkError(f"{who.name} is not on {team.name}.")
        wanted = change.get("reports_to") or []
        if isinstance(wanted, str):
            wanted = re.split(r",|\band\b", wanted)
        leads: list[str] = []
        for key in wanted:
            key = " ".join(str(key or "").split())
            if not key or key.lower() == "none":
                continue
            lead = by if key.lower() in ("me", "myself") else _must_find(key)
            if lead.id == who.id:
                raise SparkError(f"{who.name} cannot report to itself.")
            if lead.team != by.team:
                raise SparkError(f"{lead.name} is not on {team.name}.")
            if lead.id not in leads:
                leads.append(lead.id)
        if len(leads) > MAX_LEADS:
            raise SparkError(f"A spark reports to at most {MAX_LEADS}.")
        asked[who.id] = leads
    before, after = _reorg_after(
        team.id, [{"spark": k, "to": v} for k, v in asked.items()],
    )
    names = {s.id: s.name for s in members(team.id)}
    moves = [
        {"spark": k, "name": names[k],
         "from": before[k], "from_names": [names[i] for i in before[k]],
         "to": v, "to_names": [names[i] for i in v]}
        for k, v in asked.items() if before[k] != v
    ]
    if not moves:
        raise SparkError("Nothing would change: that is the team as it is.")
    order = [s.id for s in members(team.id)]
    with _held():
        found = _read_hires()
        if any(
            h.get("status") == "pending" and h.get("kind") == "reorg"
            and h.get("team") == team.id for h in found
        ):
            raise SparkError(
                f"A change to {team.name} is already waiting on the user."
            )
        hire = {
            "id": uuid.uuid4().hex[:8], "kind": "reorg", "by": by.id,
            "by_name": by.name, "at": time.time(), "status": "pending",
            "team": team.id, "team_name": team.name,
            "team_colour": team.colour, "changes": moves,
            "before": _tree(order, before, names),
            "after": _tree(order, after, names),
            "reason": " ".join(
                tidy(str(reason or "")).split()
            )[:REASON_CHARS],
        }
        _write_hires([*found, hire])
    log(by.id, "reorg_proposed", hire=hire["id"], team=team.name,
        changes=[reorg_line(m) for m in moves], reason=hire["reason"])
    _changed()
    return hire


def reorg_line(move: dict) -> str:
    """One change of a reorganization, as it reads: "Mia: reports to Ana,
    then Leo"."""

    def leads(names: list) -> str:
        return "reports to " + " and ".join(names) if names \
            else "reports to no one"

    return (f"{move.get('name', 'A spark')}: {leads(move.get('from_names'))}"
            f" → {leads(move.get('to_names'))}")


def _apply_reorg(hire: dict) -> None:
    """Make the change the user said yes to, checked again against the
    team as it is now: all of it, or none of it."""

    changes = [
        {"spark": m["spark"], "name": m.get("name"), "to": m["to"]}
        for m in hire.get("changes", [])
    ]
    _reorg_after(hire["team"], changes)
    for change in changes:

        def move(spark: Spark, to=change["to"]) -> None:
            spark.reports_to = to[0] if to else ""
            spark.also_reports_to = list(to[1:])

        spark = _edit(change["spark"], move)
        names = [lead.name for lead in leads_of(spark)]
        log(spark.id, "reports_to", lead=" and ".join(names), leads=names,
            by=hire.get("by_name", ""))


def _hire(wanted: dict, by: Optional[Spark]) -> Spark:
    """The spark a hire the user said yes to WANTED, on BY's team. What
    changed since it was proposed (a lead let go, a folder gone) leaves
    that part out rather than the hire."""

    project = ""
    with contextlib.suppress(SparkError):
        project = resolve_project(wanted.get("project", ""))
    watch = ""
    with contextlib.suppress(SparkError):
        watch = _watch_folder(wanted.get("watch", ""))
    colour = ""
    with contextlib.suppress(SparkError):
        colour = parse_colour(wanted.get("colour", "")) if wanted.get(
            "colour") else ""
    made = create(
        wanted["name"], wanted["goal"], wanted.get("boundaries", ""),
        wanted.get("at") or wanted.get("every") or "",
        project=project, watch=watch,
        model=wanted.get("model") or (by.model if by else ""),
        title=wanted.get("title", ""), paused=bool(wanted.get("paused")),
        colour=colour,
    )
    if by is not None and by.team:
        # From before a hire said who it reports to: the one proposing.
        ids = wanted.get("reports_to", [by.id])
        leads = [
            lead for lead in (find(i) for i in ids)
            if lead is not None and lead.team == by.team
        ][:MAX_LEADS]
        if ids and not leads:
            leads = [by]
        made.team = by.team
        made.reports_to = leads[0].id if leads else ""
        made.also_reports_to = [lead.id for lead in leads[1:]]
        team = find_team(by.team)
        if not project and team is not None and team_project(team):
            made.project = team.project
        if team is not None and team.paused:
            _hold(made)
        _save(made)
    if wanted.get("budget"):
        with contextlib.suppress(SparkError):
            made = set_budget(
                made.id, True, wanted["budget"],
                wanted.get("budget_period") or None,
            )
    return made


def decide_hire(hire_id: str, yes: bool, why: str = "") -> dict:
    """The user's answer to a proposal. Yes to a hire makes the spark, on
    the proposer's team and reporting to it; yes to letting one go
    removes it. Either way the proposer hears, at its next shift."""

    why = " ".join(str(why or "").split())[:LESSON_CHARS]
    with _held():
        found = _read_hires()
        hire = next((h for h in found if h.get("id") == hire_id), None)
        if hire is None or hire.get("status") != "pending":
            raise SparkError("That proposal is not waiting on an answer.")
        by = find(hire["by"])
        made: Optional[Spark] = None
        if yes and hire["kind"] == "hire":
            made = _hire(hire["spark"], by)
            if "reports_to" in hire["spark"]:
                hire["spark"]["reports_to_names"] = [
                    lead.name for lead in leads_of(made)
                ]
            log(made.id, "hired", by=hire.get("by_name", ""),
                reason=hire.get("reason", ""))
        elif yes and hire["kind"] == "remove":
            with contextlib.suppress(SparkError):
                remove(hire["target"])
        elif yes and hire["kind"] == "reorg":
            # Checked again: the team may have changed since. A change that
            # no longer fits is not half made; the user hears why.
            _apply_reorg(hire)
        hire["status"] = "approved" if yes else "declined"
        hire["decided"] = time.time()
        hire["why"] = why
        _write_hires(found)
        if by is not None:
            what = (
                f"hiring {hire['spark']['name']}" if hire["kind"] == "hire"
                else f"reorganizing {hire.get('team_name', 'the team')} ("
                + "; ".join(reorg_line(m) for m in hire.get("changes", []))
                + ")" if hire["kind"] == "reorg"
                else f"letting {hire.get('target_name', 'a spark')} go"
            )
            note = (
                f"The user said yes to {what}."
                + (f" {made.name} reports to you now." if made and by.id in (
                    [made.reports_to, *(made.also_reports_to or [])]
                ) else "")
                if yes else f"The user said no to {what}"
                + (f": {why}" if why else ".")
            )

            def tell(spark: Spark) -> None:
                spark.inbox.append({
                    "from": "the user", "text": note, "at": time.time(),
                    "decision": True,
                })
                del spark.inbox[:-MAX_INBOX]

            with contextlib.suppress(SparkError):
                _edit(by.id, tell)
            log(by.id, "hire_decided", hire=hire_id, yes=bool(yes), why=why)
    _changed()
    return hire


# --- Projects ------------------------------------------------------------
#
# A spark can be given a project, one of the web UI's: a folder, with
# instructions for working in it. Its shifts are told where the folder
# is and read the instructions, and a chat with it starts in the
# project. A shift does not move the process into the folder, as a web
# chat does for its turn, since the keeper shares the process with
# whatever else is running; it is told to use full paths instead.


# Words for "no model of its own": the spark runs on Flash's.
FLASH_MODEL_WORDS = ("flash", "none", "default", "off")


def set_models(keys: list, model) -> list[Spark]:
    """Put every spark KEYS names on MODEL at once, or on Flash's own
    model with "" or one of FLASH_MODEL_WORDS. Every key is checked
    before any spark changes, so a typo changes none of them."""

    model = _model_name(model)
    if model.lower() in FLASH_MODEL_WORDS:
        model = ""
    found: list[Spark] = []
    for key in keys or []:
        spark = _must_find(str(key))
        if all(spark.id != other.id for other in found):
            found.append(spark)
    if not found:
        raise SparkError("Pick at least one spark.")
    return [update(spark.id, model=model) for spark in found]


# Words for "keep what each one has" in a change to many sparks.
KEEP_WORDS = ("keep", "")


def set_many(keys: list, model=None, fallbacks=None) -> list[Spark]:
    """Change every spark KEYS names at once: its MODEL (as set_models
    takes it), its FALLBACKS (a list, or "global" for its model's global
    fallbacks alone), or both. None leaves that as each one has it. Every
    key, and the fallbacks, are checked before any spark changes."""

    found: list[Spark] = []
    for key in keys or []:
        spark = _must_find(str(key))
        if all(spark.id != other.id for other in found):
            found.append(spark)
    if not found:
        raise SparkError("Pick at least one spark.")
    if model is not None and str(model).strip().lower() == "keep":
        model = None
    if model is None and fallbacks is None:
        raise SparkError("Pick a model or fallbacks to change.")
    changes: dict = {}
    if model is not None:
        model = _model_name(model)
        changes["model"] = "" if model.lower() in FLASH_MODEL_WORDS else model
    if fallbacks is not None:
        falls = fallbacks_of(fallbacks)  # checked once, for every spark
        # Global fallbacks alone are what a spark with none has: kept as
        # none, so it follows them however they change.
        changes["fallbacks"] = [] if falls == [GLOBAL_FALLBACKS] else falls
    return [update(spark.id, **changes) for spark in found]


def expand_fallbacks(spark: Spark, model: str) -> list[str]:
    """SPARK's fallbacks to try on MODEL, in order, "global" put out as
    its model's global fallbacks as they are now."""

    from . import modelchain

    out: list[str] = []
    for name in spark.fallbacks or []:
        names = modelchain.fallbacks(model) if name == GLOBAL_FALLBACKS \
            else [name]
        out += [n for n in names if n != model and n not in out]
    return out


def fallbacks_for_model(model: str, limit: int = 6) -> list[str]:
    """The fallbacks the sparks running on MODEL have been given, in the
    order the sparks are listed: what a chat on MODEL also tries when
    MODEL fails, so the chat and the sparks fall back alike. A spark with
    no model runs on Flash's, so it counts for whatever model Flash is
    on. Never MODEL itself, nor one twice."""

    model = modelaccounts.shown(model)
    if not model:
        return []
    out: list[str] = []
    try:
        found = all_sparks()
    except Exception:  # noqa: BLE001 -- no sparks to go by
        return []
    for spark in found:
        if model_of(spark, model) != model:
            continue
        for name in expand_fallbacks(spark, model):
            if name != model and name not in out:
                out.append(name)
    return out[:limit]


def set_team_model(team_key: str, model) -> tuple[Team, list[Spark]]:
    """Put everyone on TEAM_KEY's team on MODEL, as set_models does."""

    team = _must_find_team(team_key)
    found = members(team.id)
    if not found:
        raise SparkError(f"No sparks on {team.name} yet.")
    return team, set_models([s.id for s in found], model)


def model_of(spark: Spark, flash: str = "") -> str:
    """The model SPARK runs on: its own, or Flash's if it has none.
    FLASH, when given, is Flash's model as the caller has it."""

    from . import tools as flash_tools  # deferred: avoids a module cycle

    # By the account it runs on, when its service has more than one.
    return modelaccounts.shown(
        spark.model or flash or flash_tools.MODEL_NAME or "")


def _model_name(model) -> str:
    return " ".join(str(model or "").split())[:200]


# The most models a spark falls back on.
MOST_FALLBACKS = 4
# In a spark's fallbacks: its model's global fallbacks (/fallbacks), as
# they are when it runs, tried at that point in its list.
GLOBAL_FALLBACKS = "@global"
_GLOBAL_WORDS = ("@global", "global", "global fallbacks")


def fallbacks_of(given, model: str = "") -> list[str]:
    """GIVEN as a spark's fallbacks: a list, or "a > b, c" as typed. Its
    own model, repeats and blanks left out. "global" stands for its
    model's global fallbacks, wherever it comes in the list."""

    if isinstance(given, str):
        given = re.split(r"[>,\n]", given)
    found: list[str] = []
    for item in given or []:
        name = _model_name(item)
        if name.lower() in _GLOBAL_WORDS:
            name = GLOBAL_FALLBACKS
        if name and name != model and name not in found:
            found.append(name)
    if len(found) > MOST_FALLBACKS:
        raise SparkError(f"A spark falls back on {MOST_FALLBACKS} models "
                         "at most.")
    return found


def project_of(spark: Spark):
    """SPARK's project, or None: none given, or the project is gone."""

    if not spark.project:
        return None
    from . import workspace  # deferred: only a spark with one needs it

    return workspace.project(spark.project)


def projects_of(spark: Spark) -> list:
    """Every project SPARK works on that is still there, its main one
    first."""

    from . import workspace  # deferred: only a spark with one needs it

    found = []
    for project_id in [spark.project, *spark.more_projects]:
        if project_id and all(p.id != project_id for p in found):
            project = workspace.project(project_id)
            if project is not None:
                found.append(project)
    return found


def move_project(source: str, target: str) -> list[Spark]:
    """Put every spark and team on project SOURCE on TARGET instead, as
    when SOURCE is merged into TARGET: a spark on both keeps TARGET once,
    as its main project if either was. The sparks moved."""

    if not source or not target or source == target:
        return []
    moved: list[Spark] = []
    with _held():
        found = _read_teams()
        if any(team.project == source for team in found):
            for team in found:
                if team.project == source:
                    team.project = target
            _write_teams(found)
        for spark in all_sparks():
            have = [spark.project, *spark.more_projects]
            if source not in have:
                continue
            now: list[str] = []
            for project_id in have:
                project_id = target if project_id == source else project_id
                if project_id and project_id not in now:
                    now.append(project_id)
            spark.project = now[0] if spark.project else ""
            spark.more_projects = [p for p in now if p != spark.project]
            _save(spark)
            moved.append(spark)
    for spark in moved:
        log(spark.id, "project", merged_from=source, project=target)
    if moved:
        _changed()
    return moved


def resolve_projects(keys) -> list[str]:
    """The IDs of the projects KEYS names: a list, or names separated by
    commas or new lines, by ID or by name. Repeats and "none" left out."""

    if isinstance(keys, str):
        whole = " ".join(keys.split())
        # A project with a comma in its name is still found whole.
        with contextlib.suppress(SparkError):
            return [found] if (found := resolve_project(whole)) else []
        keys = re.split(r"[,\n]", keys)
    ids: list[str] = []
    for key in keys or []:
        found = resolve_project(str(key))
        if found and found not in ids:
            ids.append(found)
    return ids


def resolve_project(key: str) -> str:
    """The ID of the project KEY names, by ID or by name; "" for none."""

    key = " ".join(str(key or "").split())
    if key.lower() in ("", "none", "no project", "-"):
        return ""
    from . import workspace  # deferred: only a spark with one needs it

    for found in workspace.projects():
        if key == found.id or key.casefold() == found.name.casefold():
            return found.id
    raise SparkError(f"No project called {key!r}.")


def _project_lines(found, head: str, where: str) -> list[str]:
    lines = [
        head,
        f"{where} Relative paths do not start there, so give full paths, "
        "and cd into it first in shell commands.",
    ]
    if found.folders:
        lines.append(
            "The project also takes in these folders, by their full paths:\n"
            + "\n".join(f"- {folder}" for folder in found.folders)
        )
    if found.instructions:
        lines += ["", found.instructions]
    return lines


def project_block(spark: Spark, jobs: Optional[dict] = None) -> str:
    """What a shift is told about SPARK's project, or "". JOBS maps the
    project of each piece of work handed to it this shift to who handed
    it: that work is done in its own project, not the spark's."""

    from . import workspace  # deferred: only a spark with one needs it

    mine = projects_of(spark)
    own = mine[0] if mine else None
    blocks = []
    if len(mine) == 1:
        blocks.append(_project_lines(
            own, f"=== Your project: {own.name} ===",
            f"You work on the project in {own.path}.",
        ))
    elif mine:
        blocks.append([
            "=== Your projects ===",
            f"You work on {len(mine)} projects: "
            + ", ".join(p.name for p in mine)
            + f". {own.name} is your main one. Each piece of work belongs "
            "to one of them: do it in that project's folder, and follow "
            "that project's instructions for it.",
        ])
        for number, found in enumerate(mine):
            blocks.append(_project_lines(
                found, f"--- {found.name}"
                + (" (your main project)" if number == 0 else "") + " ---",
                f"It is in {found.path}.",
            ))
    for project_id, names in (jobs or {}).items():
        found = workspace.project(project_id)
        if found is None or any(found.id == p.id for p in mine):
            continue
        blocks.append(_project_lines(
            found,
            f"=== The project of the work {' and '.join(names)} handed "
            f"you: {found.name} ===",
            f"That work is on the project in {found.path}, not your own: "
            "do it there, and follow this project's instructions for it.",
        ))
    return "\n\n".join("\n".join(lines) for lines in blocks)


def _job_projects(inbox: list) -> dict:
    """Each project that work handed over in INBOX is on, with who
    handed it."""

    jobs: dict = {}
    for item in inbox:
        if item.get("by") and item.get("project"):
            names = jobs.setdefault(item["project"], [])
            if item.get("from") not in names:
                names.append(item.get("from", "a spark"))
    return jobs


def _watch_folder(path: str) -> str:
    """PATH as a folder to watch, in full; "" for none."""

    path = str(path or "").strip()
    if not path:
        return ""
    folder = Path(os.path.expanduser(path)).resolve()
    if not folder.is_dir():
        raise SparkError(f"{path} is not a folder on this computer.")
    return str(folder)


# --- Templates and sharing -----------------------------------------------
#
# A spark worth having is worth passing on. A template is a spark with
# nothing of anyone's in it: a name, a goal, a schedule, boundaries, and
# the lessons it was taught. Flash comes with a few, and any spark can be
# shared as a code to paste, which gives whoever adds it a copy of their
# own, looked over first.

TEMPLATES = [
    {
        "name": "Morning Brief",
        "title": "News editor",
        "blurb": "The news on your topics, every morning",
        "goal": (
            "Search the web for the most important news of the last day on "
            "the topics I care about, and give me a brief of five bullets "
            "at most, each with its link. My topics are in your lessons; "
            "if there are none, ask me for them in your report."
        ),
        "every": 1440,
        "boundaries": (
            "Only read and search. Never sign up for or buy anything."
        ),
    },
    {
        "name": "Repo Watch",
        "title": "Repo watcher",
        "blurb": "What changed in a git repo, and what is left undone",
        "goal": (
            "In my project's git repository, fetch from the remote and tell "
            "me about new commits on the main branch since your last report, "
            "and about uncommitted changes that have sat for more than a day."
        ),
        "every": 120,
        "boundaries": (
            "Only read. Never commit, push, pull, reset, stash, or change a "
            "file."
        ),
    },
    {
        "name": "Test Runner",
        "title": "Test keeper",
        "blurb": "Tells you when passing tests start failing",
        "goal": (
            "Run my project's tests. Tell me when a test that passed before "
            "fails now, with its name, the error, and the likely cause. Keep "
            "the list of what passed in your notes."
        ),
        "every": 360,
        "boundaries": (
            "Only run the tests. Never change code or install anything."
        ),
    },
    {
        "name": "Disk Guard",
        "title": "Disk custodian",
        "blurb": "Warns before a disk fills up",
        "goal": (
            "Check the free space on each mounted disk. When one has less "
            "than 10% free, tell me, with the biggest folders in my home "
            "folder."
        ),
        "every": 1440,
        "boundaries": "Never delete, move, or empty anything.",
    },
    {
        "name": "Dependency Check",
        "title": "Dependency auditor",
        "blurb": "Outdated packages, and which ones matter",
        "goal": (
            "Find my project's outdated dependencies, with the tool it uses "
            "(npm outdated, pip list --outdated, and so on), and tell me "
            "which have security fixes or major new versions."
        ),
        "every": 10080,
        "boundaries": "Only read. Never install, upgrade, or remove anything.",
    },
    {
        "name": "Page Watch",
        "title": "Page watcher",
        "blurb": "Tells you when a web page changes",
        "goal": (
            "Fetch the page at the address in your lessons and tell me when "
            "what it says has changed since last time, and how. Keep what it "
            "said in your notes. If there is no address, ask me for one."
        ),
        "every": 360,
        "boundaries": "Only read. Never fill in or submit anything.",
    },
    {
        "name": "Inbox",
        "title": "Inbox keeper",
        # Shown, when it is not, before one is made.
        "needs": "email",
        "blurb": "Sorts your email, says what needs you, drafts replies",
        "goal": (
            "Check my email with check_inbox for what has come in since "
            "your last shift: it covers every account I have connected. "
            "Keep the newest uid you have seen in each account in your "
            "notes, and skip anything at or below it. Read the ones that "
            "matter with read_email, giving the account each is in. Sort "
            "each new email: needs me, worth "
            "knowing, or ignorable (newsletters, receipts, notifications). "
            "Report the ones that need me first, one line each: who, what "
            "they want, and by when, with the email's subject as a link to "
            "it ([subject](link), from check_inbox); then the worth-knowing "
            "ones in a line or two, linked the same way; then how many you "
            "skipped. When one needs a reply you "
            "can write from what you know, draft it with send_email as a "
            "reply to its uid: I approve each one before it goes. If "
            "nothing new needs me, reply NOTHING NEW."
        ),
        "every": 30,
        "boundaries": (
            "Never delete, move, archive or mark email. Never sign up, "
            "unsubscribe, click links, or buy anything. Never send an email "
            "except as a reply I can approve."
        ),
    },
    {
        "name": "Messages",
        "title": "Messages keeper",
        # Shown, when it is not, before one is made.
        "needs": "imessage",
        "blurb": "Sorts your iMessages, says what needs you, drafts replies",
        "goal": (
            "Read my iMessages with read_imessages for what has come in "
            "since your last shift. Keep the time of the newest one you "
            "have seen in your notes, and skip anything at or before it. "
            "Read a whole conversation with read_imessages and its with "
            "when one message is not enough to tell what is wanted. Sort "
            "each new conversation: needs me (a question, a plan, someone "
            "waiting on me), worth knowing, or ignorable (codes, "
            "deliveries, automated texts). Report the ones that need me "
            "first, one line each: who, what they want, and by when; then "
            "the worth-knowing ones in a line or two; then how many you "
            "skipped. When one needs a reply you can write from what you "
            "know, draft it with send_imessage, short and in my voice: I "
            "approve each one before it goes. If nothing new needs me, "
            "reply NOTHING NEW."
        ),
        "every": 30,
        "boundaries": (
            "Never send an iMessage except as a reply I can approve, and "
            "never to anyone who has not messaged me. Never click links, "
            "share codes, or buy anything."
        ),
    },
    {
        "name": "Memory Keeper",
        "title": "Memory keeper",
        "blurb": "Tidies what Flash remembers about you, every night",
        "goal": (
            "Look over everything Flash remembers about me with "
            "tidy_memory list. Merge entries that say the same thing into "
            "one with tidy_memory merge. Rewrite vague ones with "
            "tidy_memory edit so each makes sense on its own and starts "
            "with its kind: [Person], [Project], [Preference], [Place] or "
            "[Fact]. Forget an entry only when another says the same, or "
            "a newer one says it is no longer true. When two entries "
            "contradict each other, change neither: ask me which is right. "
            "When one is months old and has never been recalled, ask me "
            "whether it still holds. Report what you changed, one line "
            "each, then your questions. If nothing needed changing, reply "
            "NOTHING NEW."
        ),
        "every": 1440,
        "at": "0 3 * * *",
        "boundaries": (
            "Only change Flash's memory, and only with tidy_memory. Never "
            "forget something just because it is old or rarely used: ask "
            "me. Never add anything I did not say."
        ),
    },
    {
        "name": "Email Handler",
        "title": "Email handler",
        "needs": "email",
        "blurb": "Starts on each new email and handles it your way",
        # No schedule: a new email starts it, while events are on.
        "events": ["email"],
        "goal": (
            "Each shift starts with the new email that came in. Handle "
            "each one the way my lessons say. Until they say otherwise: "
            "read it with read_email when the first lines are not enough, "
            "sort it as needs me, worth knowing, or ignorable, and report "
            "the ones that need me, one line each: who, what they want, "
            "and by when. When one needs a reply you can write from what "
            "you know, draft it with send_email as a reply to its uid: I "
            "approve each one before it goes. If none needs me, reply "
            "NOTHING NEW."
        ),
        "every": ON_CALL,
        "boundaries": (
            "Never delete, move, archive or mark email. Never sign up, "
            "unsubscribe, click links, or buy anything. Never send an email "
            "except as a reply I can approve."
        ),
    },
]

SHARE_PREFIX = "flash-spark:"


def _template_of(spark: Spark) -> dict:
    """SPARK as a template: what it does, not what it has done."""

    data = {
        "name": spark.name, "title": spark.title, "goal": spark.goal,
        "boundaries": spark.boundaries, "every": spark.every,
        "lessons": spark.lessons,
    }
    if spark.at:
        data["at"] = spark.at
    return data


def _pack(prefix: str, data: dict) -> str:
    packed = base64.urlsafe_b64encode(
        json.dumps(data, ensure_ascii=False).encode("utf-8")
    ).decode("ascii")
    return prefix + packed.rstrip("=")


def _unpack(prefix: str, code: str, what: str) -> dict:
    code = "".join(str(code or "").split())
    if not code.startswith(prefix):
        raise SparkError(f"That is not {what}'s code: they start {prefix}")
    packed = code[len(prefix):]
    try:
        data = json.loads(base64.urlsafe_b64decode(
            packed + "=" * (-len(packed) % 4)
        ).decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise SparkError("That code is not whole. Copy all of it.") from None
    if not isinstance(data, dict):
        raise SparkError(f"That code holds no {what}.")
    return data


def share_code(key: str) -> str:
    """SPARK as a code to paste somewhere: its template, no more."""

    return _pack(SHARE_PREFIX, {"v": 1, **_template_of(_must_find(key))})


def read_code(code: str) -> dict:
    """What a share code holds, checked, to show before adding it."""

    return _checked(_unpack(SHARE_PREFIX, code, "a spark"))


def _checked(data: dict) -> dict:
    """One spark's template from a code, checked and cut to size."""

    if not isinstance(data, dict) or not str(data.get("goal") or "").strip():
        raise SparkError("That code holds no spark.")
    lessons = data.get("lessons") or []
    read = {
        "name": " ".join(str(data.get("name") or "Spark").split())[
            :NAME_CHARS],
        "title": _title(data.get("title")),
        "goal": str(data["goal"]).strip()[:GOAL_CHARS],
        "boundaries": str(data.get("boundaries") or "").strip()[
            :BOUNDARY_CHARS],
        "every": parse_every(data.get("every") or DEFAULT_EVERY_MINUTES),
        "at": parse_schedule(data["at"])[1] if data.get("at") else "",
        "lessons": [
            " ".join(str(lesson).split())[:LESSON_CHARS]
            for lesson in lessons[:MAX_LESSONS] if str(lesson).strip()
        ] if isinstance(lessons, list) else [],
    }
    read["schedule"] = schedule_words(read)
    return read


# --- Team templates --------------------------------------------------------
#
# A whole team as one code, flash-team:..., to share or keep: its name,
# each spark's template, and who reports to whom. Or one of these, made
# from the spark templates. As Paperclip's company templates are.

TEAM_SHARE_PREFIX = "flash-team:"
MAX_TEAM_SPARKS = 12

TEAM_TEMPLATES = [
    {
        "name": "Dev Team",
        "blurb": "Watches a repo, runs its tests, and keeps it up to date",
        "lead": "Repo Watch",
        "reports": ["Test Runner", "Dependency Check"],
        "rules": (
            "Never push, merge, tag, or delete anything in a repo. Report "
            "what should change; the user makes the change."
        ),
    },
    {
        "name": "Personal Desk",
        "blurb": "Your morning brief, your inbox, and pages you watch",
        "lead": "Morning Brief",
        "reports": ["Inbox", "Page Watch"],
        "rules": (
            "Never send, reply to, or delete anything for the user, and "
            "never pay for or sign up to anything."
        ),
    },
]


def _team_template(template: dict) -> dict:
    """A built-in team template, as a team code holds one."""

    by_name = {t["name"]: t for t in TEMPLATES}
    sparks = [
        {**_template_fields(by_name[template["lead"]]), "reports_to": -1},
        *(
            {**_template_fields(by_name[name]), "reports_to": 0}
            for name in template["reports"]
        ),
    ]
    return {
        "name": template["name"], "colour": "", "sparks": sparks,
        "rules": template.get("rules", ""),
    }


def _template_fields(template: dict) -> dict:
    return {k: template[k] for k in (
        "name", "title", "goal", "boundaries", "every",
    ) if k in template}


def team_templates() -> list[dict]:
    """The built-in team templates, each with its sparks, for the page."""

    return [
        {**t, "team": read_team(_team_template(t))} for t in TEAM_TEMPLATES
    ]


def share_team_code(key: str) -> str:
    """TEAM as a code: its name, its rules, its sparks' templates, and
    who reports to whom. Never their reports, notes or chats."""

    team = _must_find_team(key)
    found = members(team.id)
    if not found:
        raise SparkError(f"{team.name} has no sparks to share.")
    index = {s.id: i for i, s in enumerate(found)}
    return _pack(TEAM_SHARE_PREFIX, {
        "v": 1, "name": team.name, "colour": team.colour,
        "rules": team.rules,
        "sparks": [
            {**_template_of(s), "reports_to": index.get(s.reports_to, -1),
             "also_reports_to": [
                 index[i] for i in s.also_reports_to or [] if i in index
             ]}
            for s in found
        ],
    })


def read_team(data: dict) -> dict:
    """A team template, checked: its name, its rules, and its sparks,
    each with the index of the one it reports to, or -1."""

    sparks = data.get("sparks") if isinstance(data, dict) else None
    if not isinstance(sparks, list) or not sparks:
        raise SparkError("That code holds no team.")
    sparks = sparks[:MAX_TEAM_SPARKS]
    out = []
    for item in sparks:
        checked = _checked(item)
        lead = item.get("reports_to", -1) if isinstance(item, dict) else -1
        checked["reports_to"] = lead if isinstance(lead, int) and (
            0 <= lead < len(sparks)
        ) else -1
        more = item.get("also_reports_to") if isinstance(item, dict) else []
        checked["also_reports_to"] = [
            i for i in (more if isinstance(more, list) else [])
            if isinstance(i, int) and 0 <= i < len(sparks)
        ][:MAX_LEADS - 1]
        out.append(checked)
    try:
        colour = parse_colour(data.get("colour"))
    except SparkError:
        colour = ""  # none, or none that can be shown: the palette's next
    return {
        "name": _team_name(data.get("name") or "Team"),
        "colour": colour,
        "rules": str(data.get("rules") or "").strip()[:TEAM_RULES_CHARS],
        "sparks": out,
    }


def read_team_code(code: str) -> dict:
    """What a team's code holds, checked, to show before adding it."""

    return read_team(_unpack(TEAM_SHARE_PREFIX, code, "a team"))


def _free_name(name: str, taken, limit: int) -> str:
    """NAME, or NAME 2, NAME 3... the first that TAKEN says is free."""

    found, number = name, 2
    while taken(found):
        found = f"{name[:limit - 3]} {number}"
        number += 1
    return found


def add_team(source: str, model: str = "", paused: bool = False) -> Team:
    """A team of your own, from a team's code or a built-in team template
    named SOURCE: the team, its sparks, and who reports to whom. Names
    already taken get a number."""

    found = next(
        (t for t in TEAM_TEMPLATES
         if t["name"].casefold() == str(source).strip().casefold()),
        None,
    )
    data = read_team(_team_template(found)) if found else read_team_code(
        source
    )
    team = create_team(
        _free_name(data["name"], lambda n: find_team(n) is not None,
                   TEAM_NAME_CHARS),
        data["colour"],
    )
    made: list[Spark] = []
    for item in data["sparks"]:
        name = _free_name(
            item["name"], lambda n: find(handle_of(n)) is not None,
            NAME_CHARS,
        )
        spark = create(
            name, item["goal"], item.get("boundaries", ""),
            item.get("at") or item["every"], model=model,
            title=item.get("title", ""), paused=paused,
        )
        lessons = item.get("lessons") or []

        def join(found_spark: Spark, lessons=lessons) -> None:
            found_spark.team = team.id
            for lesson in lessons:
                _add_lesson(found_spark, lesson)

        made.append(_edit(spark.id, join))
    for spark, item in zip(made, data["sparks"]):
        if item["reports_to"] >= 0 and made[item["reports_to"]].id != spark.id:
            _edit(spark.id, lambda s, lead=made[item["reports_to"]].id:
                  setattr(s, "reports_to", lead))
        more = [
            made[i].id for i in item.get("also_reports_to", [])
            if made[i].id != spark.id
        ]
        if more:
            _edit(spark.id, lambda s, more=more:
                  setattr(s, "also_reports_to", more))
    for spark in made:
        log(spark.id, "team", team=team.name, from_template=data["name"])
    if data["rules"]:
        team = set_team_rules(team.id, data["rules"])
    return team


def add_from(
    source: str, project: str = "", model: str = "", paused: bool = False,
) -> Spark:
    """A spark of your own, copied from a share code or a template named
    SOURCE. A name already taken gets a number."""

    found = next(
        (t for t in TEMPLATES
         if t["name"].casefold() == str(source).strip().casefold()),
        None,
    )
    data = dict(found) if found else read_code(source)
    name, number = data["name"], 2
    while find(handle_of(name)) is not None:
        name = f"{data['name'][:NAME_CHARS - 3]} {number}"
        number += 1
    spark = create(
        name, data["goal"], data.get("boundaries", ""),
        data.get("at") or data["every"],
        project, model=model, title=data.get("title", ""), paused=paused,
        events=data.get("events") or (),
    )
    lessons = data.get("lessons") or []
    if lessons:
        spark = _edit(spark.id, lambda s: s.lessons.extend(lessons))
    return spark


# @everyone calls on every spark, so no spark may take its name.
EVERYONE = "everyone"
# How many answer an @everyone at most, so a long list of sparks does not
# answer for ever.
EVERYONE_MOST = 12


def _not_reserved(name: str) -> None:
    word = handle_of(name).lstrip("@").removesuffix("-spark")
    if word == EVERYONE:
        raise SparkError(
            "Everyone is kept for @everyone, which calls on every spark. "
            "Pick another name."
        )
    if word == pings.USER:
        raise SparkError(
            "User is kept for @user, which sparks call the user by. Pick "
            "another name."
        )


def parse_colour(value) -> str:
    """VALUE as a spark's or a team's colour: one of the palette's by name,
    or any colour as #rrggbb (or #rgb). SparkError if it is neither."""

    word = str(value or "").strip().lower()
    if word in COLOUR_NAMES:
        return COLOUR_NAMES[word]
    found = _HEX_COLOUR.match(word)
    if not found:
        raise SparkError(
            "A colour is one of " + ", ".join(COLOUR_NAMES)
            + ", or any as #rrggbb."
        )
    digits = found.group(1)
    if len(digits) == 3:
        digits = "".join(c * 2 for c in digits)
    return f"#{digits}"


def create(
    name: str, goal: str, boundaries: str = "", every="", project: str = "",
    watch: str = "", model: str = "", title: str = "", paused: bool = False,
    colour: str = "", events=(),
) -> Spark:
    """Make a spark. Its first shift runs as soon as the keeper looks;
    made PAUSED, as soon as it is resumed. Without a COLOUR, it gets the
    palette's next. EVENTS start shifts too (triggers.parse)."""

    name = " ".join(str(name or "").split())[:NAME_CHARS]
    goal = str(goal or "").strip()[:GOAL_CHARS]
    if not name:
        raise SparkError("A spark needs a name.")
    if not goal:
        raise SparkError("A spark needs a goal.")
    minutes, at = parse_schedule(every)
    # One project, or several: the first is its main one.
    more = resolve_projects(project)
    project = more.pop(0) if more else ""
    watch = _watch_folder(watch)
    chosen = parse_colour(colour) if str(colour or "").strip() else ""
    try:
        events = triggers.parse(events)
    except ValueError as exc:
        raise SparkError(str(exc)) from None

    with _held():
        taken = {s.handle for s in all_sparks()}
        _not_reserved(name)
        if handle_of(name) in taken:
            raise SparkError(f"There is already a spark called {name}.")
        spark = Spark(
            id=uuid.uuid4().hex[:8],
            name=name,
            title=_title(title),
            goal=goal,
            boundaries=str(boundaries or "").strip()[:BOUNDARY_CHARS],
            every=minutes,
            at=at,
            colour=chosen or COLOURS[len(taken) % len(COLOURS)],
            project=project,
            more_projects=more,
            watch=watch,
            events=events,
            model=_model_name(model),
            paused=bool(paused),
        )
        if at:
            # Its first shift is at its first set time, not now.
            spark.next_run = next_shift(spark, time.time())
        _save(spark)
    log(spark.id, "made", name=spark.name, goal=spark.goal,
        boundaries=spark.boundaries, schedule=schedule_words(spark),
        model=spark.model)
    _changed()
    wake()
    return spark


def update(key: str, **changes) -> Spark:
    """Change a spark's goal, boundaries, schedule, name, title, or
    colour."""

    before: dict = {}

    def change(spark: Spark) -> None:
        before.update(asdict(spark))
        if "goal" in changes:
            goal = str(changes["goal"] or "").strip()[:GOAL_CHARS]
            if not goal:
                raise SparkError("A spark needs a goal.")
            spark.goal = goal
        if "boundaries" in changes:
            spark.boundaries = (
                str(changes["boundaries"] or "").strip()[:BOUNDARY_CHARS]
            )
        if "every" in changes:
            _schedule(spark, *parse_schedule(changes["every"]))
        if "projects" in changes:
            ids = resolve_projects(changes["projects"])
            spark.project = ids[0] if ids else ""
            spark.more_projects = ids[1:]
        elif "project" in changes:
            spark.project = resolve_project(changes["project"])
            spark.more_projects = [p for p in spark.more_projects
                                   if p != spark.project]
        if "watch" in changes:
            spark.watch = _watch_folder(changes["watch"])
        if "events" in changes:
            try:
                spark.events = triggers.parse(changes["events"])
            except ValueError as exc:
                raise SparkError(str(exc)) from None
        if "model" in changes:
            model = _model_name(changes["model"])
            if model != spark.model:
                # Another model to try: whatever made the last one
                # unavailable is no reason to hold this one back.
                spark.unavailable = spark.unavailable_model = ""
                spark.unavailable_at = 0.0
            spark.model = model
        if "fallbacks" in changes:
            spark.fallbacks = fallbacks_of(changes["fallbacks"], spark.model)
        if "morning" in changes:
            from . import mornings

            try:
                spark.morning = mornings.parse_time(changes["morning"])
            except ValueError as exc:
                raise SparkError(f"Good morning at: {exc}.") from None
            if (
                spark.morning
                and "morning_tasks" not in changes
                and not before.get("morning")
            ):
                # a lead says what is left to do unless told not to
                spark.morning_tasks = bool(reports_of(spark))
        if "morning_tasks" in changes:
            spark.morning_tasks = str(
                changes["morning_tasks"]
            ).strip().lower() not in ("", "0", "false", "no", "off")
        if "voice" in changes:
            spark.voice = str(changes["voice"] or "").strip()[:120]
        if "pitch" in changes:
            try:
                spark.pitch = max(-PITCH_MOST, min(PITCH_MOST,
                                                   int(changes["pitch"])))
            except (TypeError, ValueError):
                raise SparkError("A pitch is a number of semitones, "
                                 f"-{PITCH_MOST} to {PITCH_MOST}.") from None
        if "title" in changes:
            spark.title = _title(changes["title"])
        if "colour" in changes:
            spark.colour = parse_colour(changes["colour"])
        for part, choices in LOOKS.items():
            if part not in changes:
                continue
            chosen = str(changes[part] or "").strip().lower()
            if chosen not in ("", *choices):
                raise SparkError(f"A spark's {part} is one of "
                                 f"{', '.join(choices)}.")
            setattr(spark, part, chosen)
        if "name" in changes:
            name = " ".join(str(changes["name"] or "").split())[:NAME_CHARS]
            if not name:
                raise SparkError("A spark needs a name.")
            _not_reserved(name)
            clash = find(handle_of(name))
            if clash and clash.id != spark.id:
                raise SparkError(f"There is already a spark called {name}.")
            spark.name = name

    spark = _edit(key, change)
    after = asdict(spark)
    changed = {
        name: {"from": before.get(name), "to": after.get(name)}
        for name in ("name", "title", "goal", "boundaries", "every", "at",
                     "project", "more_projects", "watch", "events", "model",
                     "fallbacks", "colour", "morning", "morning_tasks",
                     *LOOKS)
        if before.get(name) != after.get(name)
    }
    if changed:
        log(spark.id, "changed", changes=changed)
    return spark


def trash_dir() -> Path:
    return sparks_dir() / "trash"


def _trash_path(spark_id: str) -> Path:
    return trash_dir() / f"{spark_id}.json"


def remove(key: str) -> Spark:
    """Take a spark away, to the trash: it can be restored from there or
    deleted forever. Those that reported to it report to its lead."""

    with _held():
        spark = _must_find(key)
        folder = trash_dir()
        folder.mkdir(parents=True, exist_ok=True)
        temp = folder / f".{spark.id}.tmp"
        temp.write_text(json.dumps(
            {"trashed": time.time(), "spark": asdict(spark)}, indent=2,
        ), encoding="utf-8")
        paths.replace(temp, _trash_path(spark.id))
        _path(spark.id).unlink(missing_ok=True)
        for other in all_sparks():
            if _let_go_of(other, spark.id, spark.reports_to):
                _save(other)
    log(spark.id, "removed", name=spark.name)
    _changed()
    return spark


def _trashed(spark_id: str) -> tuple[float, Spark]:
    path = _trash_path(Path(str(spark_id)).name)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return float(data.get("trashed") or 0), _from_dict(data["spark"])
    except (OSError, ValueError, KeyError, TypeError):
        raise SparkError("No spark by that ID in the trash.") from None


def trash() -> list[dict]:
    """The sparks in the trash, most recently removed first."""

    folder = trash_dir()
    if not folder.is_dir():
        return []
    found = []
    for path in folder.glob("*.json"):
        try:
            when, spark = _trashed(path.stem)
        except SparkError:
            continue
        found.append({
            "id": spark.id, "name": spark.name, "handle": spark.handle,
            "title": spark.title, "colour": spark.colour,
            "goal": spark.goal, "trashed": when,
        })
    return sorted(found, key=lambda s: -s["trashed"])


def restore(spark_id: str) -> Spark:
    """Bring a spark back from the trash, paused, so it starts again only
    when the user resumes it. Its leads and team, if gone, are dropped;
    sparks that reported to it keep the lead they were given."""

    with _held():
        _, spark = _trashed(spark_id)
        for other in all_sparks():
            if other.id == spark.id or other.handle == spark.handle:
                raise SparkError(
                    f"A spark called {other.name} already has that name: "
                    "rename or remove it first."
                )
        live = {s.id for s in all_sparks()}
        if spark.reports_to not in live:
            spark.reports_to = ""
        spark.also_reports_to = [
            i for i in spark.also_reports_to or [] if i in live
        ]
        if not spark.reports_to and spark.also_reports_to:
            spark.reports_to = spark.also_reports_to.pop(0)
        if spark.team and find_team(spark.team) is None:
            spark.team = ""
        spark.status = IDLE
        spark.paused = True
        _save(spark)
        _trash_path(spark.id).unlink(missing_ok=True)
    log(spark.id, "restored", name=spark.name)
    _changed()
    return spark


def delete_forever(spark_id: str) -> Spark:
    """Delete a spark in the trash for good. Its audit log stays."""

    with _held():
        _, spark = _trashed(spark_id)
        _trash_path(spark.id).unlink(missing_ok=True)
    log(spark.id, "deleted_forever", name=spark.name)
    _changed()
    return spark


def set_paused(key: str, paused: bool) -> Spark:
    def change(spark: Spark) -> None:
        if not paused and over_budget(spark):
            raise SparkError(
                f"{spark.name} has used its budget for {this_period(spark)}: "
                "raise it or switch it off to start it again."
            )
        spark.paused = paused
        spark.budget_paused = False
        spark.held = False
        spark.team_held = False
        if not paused and spark.next_run < time.time():
            # Back from a pause, it picks up now rather than at once for
            # every shift it missed.
            spark.next_run = time.time()

    spark = _edit(key, change)
    log(spark.id, "paused" if paused else "resumed")
    wake()
    return spark


def pause_all() -> list[Spark]:
    """Pause every spark that is not paused already: no shift starts on
    its schedule until Resume all. A shift running now finishes."""

    held: list[Spark] = []
    with _held():
        for spark in all_sparks():
            if spark.paused:
                continue
            spark.paused = True
            spark.held = True
            _save(spark)
            held.append(spark)
    for spark in held:
        log(spark.id, "paused", all=True)
    _changed()
    return held


def stop_all() -> dict:
    """Everything stops: each shift running now at its next step, each
    step waiting for an answer called off, and every spark paused until
    Resume all. How many of each."""

    stopped = 0
    for spark in all_sparks():
        if spark.status == WORKING or spark.status == WAITING:
            with contextlib.suppress(SparkError):
                stop(spark.id)
                stopped += 1
    paused = pause_all()
    return {"stopped": stopped, "paused": len(paused)}


def resume_all() -> list[Spark]:
    """Wake the sparks Pause all or Stop all paused. Those paused one by
    one, or by their budget, stay as they are."""

    woke: list[Spark] = []
    with _held():
        for spark in all_sparks():
            if not spark.held:
                continue
            spark.held = False
            if over_budget(spark):
                spark.budget_paused = True
                _save(spark)
                continue
            spark.paused = False
            if spark.next_run < time.time():
                spark.next_run = time.time()
            _save(spark)
            woke.append(spark)
    for spark in woke:
        log(spark.id, "resumed", all=True)
    _changed()
    wake()
    return woke


def held_count() -> int:
    """How many sparks Pause all or Stop all is holding."""

    return sum(1 for s in all_sparks() if s.held)


def _add_lesson(spark: Spark, lesson: str) -> None:
    """LESSON on SPARK's list, once: told the same thing twice, it keeps
    it once."""

    if lesson.casefold() not in (known.casefold() for known in spark.lessons):
        spark.lessons.append(lesson)
        del spark.lessons[:-MAX_LESSONS]


def teach(key: str, lesson: str, report_at: Optional[float] = None) -> Spark:
    """Keep LESSON for every later shift, and hang it on a report."""

    lesson = " ".join(str(lesson or "").split())[:LESSON_CHARS]
    if not lesson:
        raise SparkError("Say what it should do differently.")

    def change(spark: Spark) -> None:
        _add_lesson(spark, lesson)
        for report in spark.reports:
            if report_at is not None and report.at == report_at:
                report.feedback = lesson
                report.read = True

    spark = _edit(key, change)
    log(spark.id, "taught", lesson=lesson)
    return spark


def rate(key: str, report_at: float, rating: int) -> Spark:
    """Like (1) or dislike (-1) the report made at REPORT_AT, or take
    that back (0). Later shifts are shown what was liked and what not."""

    try:
        rating = int(rating)
    except (TypeError, ValueError):
        rating = 2
    if rating not in (-1, 0, 1):
        raise SparkError("A report is liked (1), disliked (-1), or 0.")

    def change(spark: Spark) -> None:
        for report in spark.reports:
            if report.at == report_at and not report.quiet:
                report.rating = rating
                report.read = True
                return
        raise SparkError(f"{spark.name} has no such report.")

    return _edit(key, change)


def rate_latest(key: str, rating: int) -> tuple[Spark, Report]:
    """Rate SPARK's latest report with something in it."""

    spark = _must_find(key)
    said = [r for r in spark.reports if not r.quiet and not r.failed]
    if not said:
        raise SparkError(f"{spark.name} has no report to rate yet.")
    spark = rate(spark.id, said[-1].at, rating)
    return spark, next(r for r in spark.reports if r.at == said[-1].at)


def rated_block(spark: Spark) -> str:
    """The reports the user liked or disliked, newest last, for a shift
    to learn from."""

    rated = [r for r in spark.reports if r.rating][-MAX_RATED:]
    if not rated:
        return "(none rated yet)"
    lines = []
    for report in rated:
        text = " ".join(report.text.split())
        if len(text) > RATED_CHARS:
            text = text[:RATED_CHARS].rstrip() + "…"
        line = f"- {'Liked' if report.rating > 0 else 'Disliked'}: {text}"
        if report.feedback:
            line += f"\n  They said: {report.feedback}"
        lines.append(line)
    return "\n".join(lines)


def forget_lesson(key: str, index: int) -> Spark:
    """Drop lesson INDEX, counted from 1."""

    def change(spark: Spark) -> None:
        if not 1 <= index <= len(spark.lessons):
            raise SparkError(f"{spark.name} has no lesson {index}.")
        del spark.lessons[index - 1]

    return _edit(key, change)


def mark_read(key: str) -> Spark:
    def change(spark: Spark) -> None:
        for report in spark.reports:
            report.read = True

    return _edit(key, change)


def unread_total() -> int:
    """What the Sparks badge counts: new reports, and steps waiting on a
    yes or a no."""

    return sum(
        s.unread + (1 if s.waiting else 0) for s in all_sparks()
    ) + len(hires())


# --- News, for the terminal ---------------------------------------------

_told: set[tuple[str, float]] = set()


def news() -> list[tuple[Spark, Report]]:
    """Unread reports not yet pointed out, each only once a session."""

    fresh = []
    for spark in all_sparks():
        for report in spark.reports:
            key = (spark.id, report.at)
            if report.read or report.quiet or key in _told:
                continue
            _told.add(key)
            fresh.append((spark, report))
    return fresh


# --- A shift -------------------------------------------------------------

# A shift on its schedule that starts this much past its time, or half
# its gap to the next if that is more (up to LATE_MOST_SECONDS), was held
# up by more than other sparks' shifts: Flash was closed, or the
# computer asleep. The shift is told so, and how many did not run.
LATE_SECONDS = 30 * 60
LATE_MOST_SECONDS = 3 * 3600
# How far missed shifts are counted, for one asleep a long while.
MISSED_MOST = 1000


def missed_shifts(spark: Spark, due_at: float, now: float) -> int:
    """How many more of SPARK's shifts came due after DUE_AT, the one
    starting now, up to NOW: shifts that never ran."""

    if on_call(spark) or due_at <= 0:
        return 0
    count, at = 0, next_shift(spark, due_at)
    while at <= now and count < MISSED_MOST:
        count += 1
        later = next_shift(spark, at)
        if later <= at:
            break
        at = later
    return count


def shift_timing(
    spark: Spark, due_at: float = 0.0, on_schedule: bool = False,
    now: Optional[float] = None,
) -> str:
    """When SPARK last worked, whether this shift, due at DUE_AT, starts
    late, and when the next is due: for a shift starting NOW to know
    where it stands in time. ON_SCHEDULE is a shift its schedule started,
    not one asked for."""

    now = time.time() if now is None else now
    said = []
    if spark.last_run:
        said.append(
            f"Your last shift was {timesense.when(spark.last_run, now)}, "
            f"{timesense.ago(spark.last_run, now)}."
        )
    else:
        said.append("This is your first shift.")
    if on_schedule and spark.last_run and due_at > 0 and not on_call(spark):
        gap = next_shift(spark, due_at) - due_at
        late = now - due_at
        if late >= max(LATE_SECONDS, min(gap / 2, LATE_MOST_SECONDS)):
            missed = missed_shifts(spark, due_at, now)
            skipped = (
                f", and {missed} more of your shifts came due meanwhile "
                "and never ran" if missed > 1 else
                ", and one more of your shifts came due meanwhile and "
                "never ran" if missed == 1 else ""
            )
            said.append(
                f"This one was due {timesense.when(due_at, now)} and starts "
                f"{timesense.span(late)} late (Flash was closed or the "
                f"computer was asleep){skipped}. Cover everything since "
                "your last shift, not only the usual stretch."
            )
    if spark.paused:
        said.append("You are paused: no shift starts by itself until the "
                    "user resumes you.")
    elif not on_call(spark):
        upcoming = next_shift(spark, now)
        said.append(f"Your next one is due {timesense.when(upcoming, now)}.")
    return " ".join(said)


def _prompt(
    spark: Spark, host: str, model: str, date_prompt: str,
    jobs: Optional[dict] = None, timing: str = "",
) -> str:
    """A shift's system prompt. DATE_PROMPT is what time it is (see
    timesense.now_block); TIMING what shift_timing said of this one,
    worked out without its due time when not given."""

    now = time.time()
    lessons = "\n".join(f"- {lesson}" for lesson in spark.lessons)
    last = next((r for r in reversed(spark.reports) if not r.failed), None)
    body = SPARK_PROMPT.format(
        name=spark.name,
        handle=spark.handle,
        titled=_titled(spark),
        rated=rated_block(spark),
        goal=spark.goal,
        boundaries=lines_of(spark) or "(none beyond your usual care)",
        lessons=lessons or "(nothing yet)",
        notes=spark.notes or "(none yet)",
        notes_when=(
            f" (last changed {timesense.when(spark.notes_at, now)})"
            if spark.notes and spark.notes_at else ""
        ),
        last=last.text if last else "(none yet)",
        last_when=(
            f" ({timesense.when(last.at, now)}, "
            f"{timesense.ago(last.at, now)})" if last else ""
        ),
        every=schedule_words(spark),
        timing=timing or shift_timing(spark, now=now),
        today=timesense.short_day(now, now),
        nothing_new=NOTHING_NEW,
    )
    parts = [
        get_model_system_prompt(host, model), body,
        project_block(spark, jobs), team_block(spark), presence_block(),
        checkins.prompt_block(), date_prompt,
    ]
    return "\n\n".join(part for part in parts if part)


def presence_block() -> str:
    """Whether the user is at the computer right now, for a shift."""

    return (
        "=== The user right now ===\n" + presence.presence_line()
        + "\n(online: active; idle: no input for 2 minutes; offline: "
        "the computer is locked. Weigh it before pinging them.)"
    )


STATUS_CHARS = 80


def status_note(text: str) -> str:
    """What a model wrote beside its tool calls, as a short status: its
    first line, plain, cut at a sentence or STATUS_CHARS."""

    line = next((part for part in str(text or "").splitlines()
                 if part.strip()), "")
    line = tidy(re.sub(r"[*_`#>]+", "", line)).strip(" -")
    line = " ".join(line.split()).rstrip(".:")
    if len(line) > STATUS_CHARS:
        cut = line[:STATUS_CHARS]
        stop = max(cut.rfind(". "), cut.rfind("; "))
        line = cut[:stop] if stop > 20 else (
            cut.rsplit(" ", 1)[0].rstrip(",;:") + "..."
        )
    return line


def _set_activity(
    spark_id: str, activity: str, what: str = "activity",
) -> None:
    with _held():
        spark = find(spark_id)
        if spark is None:
            return
        setattr(spark, what, activity)
        _save(spark)
    _changed()


# Said back to the model for a step that would have waited for the
# user's yes, with Settings saying to deny those in work on its own.
DENIED_UNATTENDED = (
    "Denied: nobody was there to say yes, and the user's setting denies "
    "permission requests in work that runs on its own. Do not try it "
    "again this shift. Carry on without it, or say in your report what "
    "you would need.")


def deny_unattended() -> bool:
    """Whether a step that would wait for the user's yes is denied at
    once in a spark's shift, a flow or any work with nobody there (their
    switch in Settings), rather than holding it until they answer."""

    from . import theme  # deferred: only a gated step needs it

    return theme.deny_unattended()


class NeedsApproval(Exception):
    """A shift reached a step that asks first: it stops, to carry on
    with the user's answer. LATER are the calls after it, not run."""

    def __init__(self, name: str, args: dict, later: list) -> None:
        super().__init__(name)
        # Not "args": an exception's own, which it makes a tuple.
        self.name, self.arguments, self.later = name, args, later


class Stopped(Exception):
    """The user asked the shift to stop."""


def describe(name: str, args: dict) -> tuple[str, str]:
    """A step that asks first, as the user is asked it: what it wants,
    and the detail to judge it by."""

    path = str(args.get("file_path") or args.get("path") or "")
    if name == "shell":
        return "Run a command", str(args.get("command", ""))
    if name == "write":
        body = str(args.get("content", ""))
        cut = body[:1200] + ("\n..." if len(body) > 1200 else "")
        return f"Write {path}", cut
    if name == "send_email":
        to = str(args.get("to") or "").strip()
        reply = str(args.get("reply_to") or "").strip()
        label = (
            f"Send an email to {to}" if to else
            f"Reply to email {reply}" if reply else "Send an email"
        )
        sender = str(args.get("account") or "").strip()
        if sender:
            label += f", from {sender}"
        subject = str(args.get("subject") or "").strip()
        body = str(args.get("body") or "")
        cut = body[:1200] + ("\n..." if len(body) > 1200 else "")
        return label, (f"Subject: {subject}\n\n" if subject else "") + cut
    if name == "send_imessage":
        to = str(args.get("to") or "").strip()
        text = str(args.get("text") or "")
        cut = text[:1200] + ("\n..." if len(text) > 1200 else "")
        attached = str(args.get("attachment") or "").strip()
        if attached:
            cut += f"\n\nAttachment: {attached}"
        return f"Send an iMessage to {to}" if to else "Send an iMessage", cut
    if name == "print":
        what = path or str(args.get("document") or "").strip()
        printer = (str(args.get("printer") or "").strip()
                   or "the default printer")
        pages = str(args.get("pages") or "").strip() or "all"
        detail = (f"Printer: {printer}\nCopies: {args.get('copies') or 1}"
                  f"\nPages: {pages}\nTwo-sided: "
                  + ("yes" if args.get("two_sided") else "no"))
        return f"Print {what}", detail
    if name in ("edit", "multi_edit"):
        return f"Change {path}", json.dumps(
            {k: v for k, v in args.items() if k not in ("file_path", "path")},
            ensure_ascii=False, indent=1,
        )[:1200]
    return name, json.dumps(args, ensure_ascii=False)[:1200]


UNLIMITED_WORDS = ("unlimited", "none", "off", "infinite", "no limit", "∞")


def _saved(name: str) -> str:
    """NAME as the env file has it, else as this process does.

    From the file, as autonomous() reads it, so a keeper running in the
    background goes by what was set in another Flash.
    """

    from dotenv import dotenv_values

    try:
        saved = dotenv_values(ENV_PATH).get(name)
    except OSError:
        saved = None
    if saved is None or not str(saved).strip():
        saved = os.getenv(name, "")
    return str(saved or "").strip()


def shift_rounds_number() -> int:
    """The number of rounds a shift is limited to, while it is."""

    try:
        rounds = int(_saved("SPARK_SHIFT_ROUNDS"))
    except ValueError:
        return SHIFT_ROUNDS_DEFAULT
    return max(SHIFT_ROUNDS_MIN, min(SHIFT_ROUNDS_MAX, rounds))


def shift_rounds_unlimited() -> bool:
    """No limit on a shift's rounds of tools, unless the user set one."""

    return _saved("SPARK_SHIFT_UNLIMITED").lower() not in (
        "0", "false", "off", "no")


def shift_rounds() -> Optional[int]:
    """How many rounds of tools a shift gets, as the user last set it:
    None for no limit."""

    return None if shift_rounds_unlimited() else shift_rounds_number()


def _save_setting(name: str, value: str) -> None:
    from .envfile import set_env_var

    os.environ[name] = value
    set_env_var(ENV_PATH, name, value)


def set_shift_rounds_unlimited(unlimited: bool) -> Optional[int]:
    """Take the limit off every spark's shifts, or put it back."""

    _save_setting("SPARK_SHIFT_UNLIMITED", "1" if unlimited else "0")
    return shift_rounds()


def set_shift_rounds(value) -> Optional[int]:
    """Set how many rounds of tools a shift gets, for every spark: a
    number, which puts the limit back on, or "unlimited", which takes
    it off."""

    if str(value).strip().lower() in UNLIMITED_WORDS:
        return set_shift_rounds_unlimited(True)
    try:
        rounds = int(str(value).strip())
    except ValueError:
        raise SparkError(
            "Say how many rounds, as a number, or unlimited."
        ) from None
    if not SHIFT_ROUNDS_MIN <= rounds <= SHIFT_ROUNDS_MAX:
        raise SparkError(
            f"A shift gets between {SHIFT_ROUNDS_MIN} and "
            f"{SHIFT_ROUNDS_MAX} rounds of tools, or no limit."
        )
    _save_setting("SPARK_SHIFT_ROUNDS", str(rounds))
    _save_setting("SPARK_SHIFT_UNLIMITED", "0")
    return rounds


# The model new sparks are made on, unless they are given another: set
# in Settings, or with /sparks default. "" for Flash's own model.
DEFAULT_MODEL_SETTING = "SPARK_DEFAULT_MODEL"


def default_model() -> str:
    return _model_name(_saved(DEFAULT_MODEL_SETTING))


def set_default_model(model) -> str:
    """Make MODEL the one new sparks are made on: "" (or flash, none)
    for Flash's own, whatever that is when the spark is made."""

    model = _model_name(model)
    if model.lower() in ("flash", "none", "off", "default"):
        model = ""
    _save_setting(DEFAULT_MODEL_SETTING, model)
    return model


def _client():
    from . import tools as flash_tools  # deferred: avoids a module cycle

    host = flash_tools.OLLAMA_HOST or subagents.OLLAMA_HOST_DEFAULT
    return providers.client(host)


def models_here(client=None) -> Optional[set[str]]:
    """The models on this computer, by their full names, or None when
    Ollama could not be asked, which is not the same as none at all."""

    try:
        return installed_names(client or _client())
    except Exception:  # noqa: BLE001
        return None


def is_cloud(model: str) -> bool:
    """Whether MODEL runs in Ollama's cloud, as a tag ending in -cloud
    does: it need not be in this computer's list to work."""

    return "cloud" in str(model or "").lower().rpartition(":")[2] or \
        str(model or "").lower().endswith("-cloud")


def is_here(model: str, here: Optional[set[str]]) -> Optional[bool]:
    """Whether MODEL is among HERE, or None when that is not known: a
    cloud model's place in the list says nothing either way."""

    if here is None or not model or is_cloud(model):
        return None
    return full_name(model) in here


def model_for_new(
    flash: str = "", here: Optional[set[str]] = None, look: bool = True,
) -> tuple[str, str]:
    """The model a new spark is made on when it is given none, and a
    word for the user if it is not in this computer's list: `(model,
    note)`. The default, if one is set, else Flash's (FLASH, or the one
    in use). Never another in its place: one that cannot run marks the
    spark unavailable, where the user sees it. HERE is the models on
    this computer, or with LOOK they are asked for."""

    from . import tools as flash_tools  # deferred: avoids a module cycle

    chosen = default_model()
    flash = _model_name(flash) or flash_tools.MODEL_NAME or ""
    if not chosen:
        return flash, ""
    if here is None and look:
        here = models_here()
    if is_here(chosen, here) is False:
        return chosen, (
            f"{chosen}, the model new sparks are made on, is not in this "
            "computer's model list. The spark is made on it anyway; if it "
            "cannot run, the spark is marked unavailable. Pick another "
            "default in Settings, or with /sparks default."
        )
    return chosen, ""


class ModelFailed(RuntimeError):
    """A spark's model could not answer, retries and all: the spark is
    marked unavailable rather than run on another model."""

    def __init__(self, model: str, reason: str) -> None:
        super().__init__(f"{model or 'its model'} is unavailable: {reason}")
        self.model = model
        self.reason = reason


def _reason(error: Exception) -> str:
    text = " ".join(str(error).split()) or error.__class__.__name__
    return text[:300]


def _mark_unavailable(spark_id: str, model: str, reason: str) -> None:
    """Mark a spark unavailable: its model failed. No shift starts on its
    schedule until it is called on again or given another model."""

    def change(spark: Spark) -> None:
        spark.unavailable = reason
        spark.unavailable_model = model
        spark.unavailable_at = time.time()

    with contextlib.suppress(SparkError):
        _edit(spark_id, change)
        log(spark_id, "unavailable", model=model, reason=reason)
    _changed()


# Whether a spark whose model failed tries again on its next shift, on
# its schedule, rather than waiting for the user's Try again.
RETRY_SETTING = "SPARK_RETRY"


def retry_shifts() -> bool:
    """Whether sparks try again each shift after their model failed. On
    unless switched off; read from the env file, so a keeper elsewhere
    goes by what was set in another Flash."""

    return _saved_on(RETRY_SETTING, True)


def _mark_available(spark_id: str) -> None:
    """Its model answered again: it is back on its schedule."""

    def change(spark: Spark) -> None:
        spark.unavailable = spark.unavailable_model = ""
        spark.unavailable_at = 0.0

    with contextlib.suppress(SparkError):
        _edit(spark_id, change)
        log(spark_id, "available")
    _changed()


def _saved_on(name: str, otherwise: bool) -> bool:
    """Whether setting NAME is on in the env file, or OTHERWISE when the
    file does not say."""

    from dotenv import dotenv_values

    try:
        saved = dotenv_values(ENV_PATH).get(name)
    except OSError:
        saved = None
    if saved is None or not str(saved).strip():
        return otherwise
    try:
        return int(str(saved).strip()) > 0
    except ValueError:
        return otherwise


def ultra() -> bool:
    """Whether UltraAuto is on, as the user last set it: allowed in
    Settings, and picked. Nothing asks then, not even what asks in
    autonomous mode."""

    from . import tools as flash_tools  # deferred: avoids a module cycle

    # This process's own setting, only where the file does not say: it
    # was only ever on with UltraAuto allowed.
    here = bool(flash_tools.ULTRA_AUTO)
    return _saved_on("ULTRA_AUTO_ALLOWED", here) and \
        _saved_on("ULTRA_AUTO", here)


MODES = ("", "ask", "auto", "ultra")
MODE_WORDS = {"": "Like Flash", "ask": "Ask first", "auto": "Auto",
              "ultra": "UltraAuto"}


def ultra_offered() -> bool:
    """Whether UltraAuto may be picked at all (Offer UltraAuto)."""

    from . import tools as flash_tools  # deferred: avoids a module cycle

    return _saved_on("ULTRA_AUTO_ALLOWED", bool(flash_tools.ULTRA_AUTO))


def mode_of(spark: Optional[Spark]) -> str:
    """The mode SPARK works in: its own, or Flash's when it has none.
    "ask", "auto" or "ultra". A spark set to UltraAuto where it is not
    offered (any more) works in Auto."""

    own = (spark.mode if spark is not None else "") or ""
    if own == "ultra":
        return "ultra" if ultra_offered() else "auto"
    if own in ("ask", "auto"):
        return own
    return "ultra" if ultra() else "auto" if autonomous() else "ask"


def set_mode(key: str, mode: str) -> Spark:
    """Give a spark a permission mode of its own, or "" for Flash's."""

    mode = {"follow": "", "flash": "", "default": "", "like-flash": ""}.get(
        str(mode or "").strip().lower(), str(mode or "").strip().lower())
    if mode not in MODES:
        raise SparkError(
            "A mode is follow (Flash's), ask, auto, or ultra.")
    if mode == "ultra" and not ultra_offered():
        raise SparkError(
            "UltraAuto isn't offered. Turn on Offer UltraAuto in Settings "
            "first.")

    def change(spark: Spark) -> None:
        spark.mode = mode

    spark = _edit(key, change)
    log(spark.id, "mode", mode=mode or "follow")
    return spark


def autonomous() -> bool:
    """Whether autonomous mode is on, as the user last set it (UltraAuto
    is, and more).

    From the env file, not this process's memory: the user may have
    switched it in another Flash, the terminal while this one serves the
    web UI say, and this one would not know. Only when the file does not
    say does this process's own setting count.
    """

    from . import tools as flash_tools  # deferred: avoids a module cycle

    return _saved_on("NO_COMMAND_CONFIRMATION",
                     bool(flash_tools.NO_COMMAND_CONFIRMATION)) or ultra()


# --- Documents -----------------------------------------------------------
#
# A spark can write a document: a brief, a summary, a plan, a write-up of
# what it found. Markdown, kept in a folder of its own, so it needs no
# leave to write anywhere else. The same title again is the next version
# of the same document. What a shift writes comes with its report, and
# what a chat or the team chat gets writes shows there.

DOCUMENT_CHARS = 200_000
DOC_TITLE_CHARS = 120

MAKE_DOCUMENT_TOOL = {
    "type": "function",
    "function": {
        "name": "make_document",
        "description": (
            "Write a document for the user, in Markdown: a brief, a "
            "summary, a plan, a write-up. It is kept, shown with your "
            "report or in the chat, and the user can open it, edit it "
            "and comment on it. The same title again saves a new version "
            "of that document. Use it for anything longer than a few "
            "paragraphs, or anything the user will want to keep."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "title": {
                    "type": "string",
                    "description": "Its title, a few words.",
                },
                "content": {
                    "type": "string",
                    "description": "The whole document, in Markdown.",
                },
            },
            "required": ["title", "content"],
        },
    },
}


def documents_dir(spark_id: str) -> Path:
    return sparks_dir() / "docs" / spark_id


def _document_slug(title: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:60]
    return slug.strip("-") or "document"


def write_document(spark_id: str, title: str, content: str) -> Path:
    """Save SPARK_ID's document called TITLE, its old version replaced.
    Its path."""

    title = " ".join(str(title or "").split())[:DOC_TITLE_CHARS]
    content = str(content or "").strip()[:DOCUMENT_CHARS]
    if not title:
        raise SparkError("A document needs a title.")
    if not content:
        raise SparkError("The document was empty.")
    # Its title on top, unless it opens with a title of its own; a "##"
    # section heading is not one. Front matter (a post's --- fields) has to
    # stay at the very top, and names its own title.
    if not content.lstrip().startswith(("# ", "---")):
        content = f"# {title}\n\n{content}"
    folder = documents_dir(spark_id)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{_document_slug(title)}.md"
    temp = path.with_suffix(".tmp")
    temp.write_text(content + "\n", encoding="utf-8")
    paths.replace(temp, path)
    return path


def documents(spark_id: str) -> list[dict]:
    """SPARK_ID's documents, newest first: path, title, size, when."""

    folder = documents_dir(spark_id)
    found = []
    for path in folder.glob("*.md") if folder.is_dir() else []:
        try:
            stat = path.stat()
            first = path.read_text(encoding="utf-8").lstrip().splitlines()
        except OSError:
            continue
        title = first[0][2:].strip() if first and first[0].startswith(
            "# ") else path.stem.replace("-", " ")
        found.append({
            "path": str(path), "name": path.name, "title": title,
            "size": stat.st_size, "at": stat.st_mtime,
        })
    return sorted(found, key=lambda d: d["at"], reverse=True)


def document_of(spark_id: str, path: str) -> Path:
    """PATH, if it is one of SPARK_ID's documents; SparkError if not, so
    a request cannot reach any other file."""

    folder = documents_dir(spark_id).resolve()
    try:
        found = Path(path).resolve()
    except (OSError, ValueError):
        raise SparkError("No such document.") from None
    if found.parent != folder or found.suffix != ".md" or not found.is_file():
        raise SparkError("No such document.")
    return found


def _documenting(spark: Spark, made: list[dict]) -> Callable[[dict], str]:
    """make_document, for SPARK: what it writes goes in MADE too, for
    its report or its chat."""

    def make(args: dict) -> str:
        title = " ".join(
            str(args.get("title", "")).split()
        )[:DOC_TITLE_CHARS]
        try:
            path = write_document(spark.id, title, args.get("content", ""))
        except SparkError as exc:
            return f"Error: {exc}"
        made[:] = [d for d in made if d["path"] != str(path)]
        made.append({"path": str(path), "title": title})
        log(spark.id, "document", title=title, path=str(path))
        tool_line(f"MakeDocument({title})")
        # In a web chat the page shows it there and then.
        tool_file(str(path))
        tool_result(f"Saved {path.name}")
        return (
            f"(saved \"{title}\" as {path.name}: the user sees it with "
            "your report or in this chat)"
        )

    return make


HAND_OFF_TOOL = {
    "type": "function",
    "function": {
        "name": "hand_off",
        "description": (
            "Hand something to another of the user's sparks: a finding it "
            "should act on, or work that is its job, not yours. It starts "
            "a shift soon and is given your note."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "spark": {
                    "type": "string",
                    "description": "Its name or handle, from the list.",
                },
                "note": {
                    "type": "string",
                    "description": "What it needs to know, on its own.",
                },
            },
            "required": ["spark", "note"],
        },
    },
}


def _handing_off(spark: Spark) -> Callable[[dict], str]:
    def hand(args: dict) -> str:
        note = " ".join(
            tidy(str(args.get("note", ""))).split()
        )[:LESSON_CHARS * 2]
        target = find(str(args.get("spark", "")))
        if target is None or target.id == spark.id:
            return "Error: no other spark by that name."
        if not note:
            return "Error: the note was empty."

        # Who asked, and in which project: the report on it goes back to
        # them, and the work is done in their project, whoever the
        # spark that does it reports to.
        def give(other: Spark) -> None:
            other.inbox.append({"from": spark.name, "text": note,
                                "at": time.time(), "by": spark.id,
                                "project": spark.project})
            del other.inbox[:-MAX_INBOX]
            other.asked = True

        _edit(target.id, give)
        log(target.id, "handed", by=spark.name, note=note,
            project=spark.project)
        # The team sees the work change hands: "Ada handed Linus ...".
        if spark.team:
            from . import teamchat  # deferred: teamchat imports sparks

            with contextlib.suppress(Exception):
                teamchat.event(spark.team, spark, "handed", note,
                               whom=target.name)
        wake()
        tool_line(f"HandOff({target.name})")
        tool_result(note)
        return f"(handed to {target.name}: it starts a shift soon)"

    return hand


# --- Asking each other ---------------------------------------------------
#
# A spark, or Flash, can ask another spark something and have its answer
# now: what it found this morning, whether it has seen this already. The
# one asked answers as itself, from what it knows, with no tools: so an
# answer is quick, never runs anything, and never asks a third spark,
# which could ask back. Work goes the other way, by hand_off or take_on.

CONSULT_PROMPT = """
=== {asker} is asking you ===
{asker}{who} is asking you something, between your shifts. Answer from
what you know: your goal, your notes, your reports, and what the user
has taught you. Be short and specific, as one teammate to another, and
give the facts it needs (names, numbers, links) rather than a summary
of them. If you do not know, say so plainly: do not guess, and do not
offer to look. You have no tools for this answer.
""".strip()

CONSULT_LAST_WORD = (
    "Answer now, from what you know. You have no tools for this answer."
)

ASK_SPARK_TOOL = {
    "type": "function",
    "function": {
        "name": "ask_spark",
        "description": (
            "Ask another of the user's sparks something and get its answer "
            "now: what it has found, what it already reported, whether it "
            "has seen something. It answers from what it knows, without "
            "running anything. To give it work instead, use hand_off."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "spark": {
                    "type": "string",
                    "description": "Its name or handle, from the list.",
                },
                "question": {
                    "type": "string",
                    "description": "What to ask, on its own.",
                },
            },
            "required": ["spark", "question"],
        },
    },
}


def consult(
    key: str, question: str, asker: str = "Flash", who: str = "",
    client=None,
) -> tuple[Spark, str]:
    """KEY's answer to QUESTION, made now, from what it knows. ASKER is
    who asks, by name, and WHO what they are, for the spark to know."""

    from . import tools as flash_tools  # deferred: avoids a module cycle

    question = str(question or "").strip()[:MESSAGE_CHARS]
    if not question:
        raise SparkError("Ask it something.")
    spark = find(str(key or ""))
    if spark is None:
        names = ", ".join(s.name for s in all_sparks())
        raise SparkError(
            f"There is no spark called {key!r}."
            + (f" The user's sparks: {names}." if names else
               " The user has no sparks.")
        )
    host = flash_tools.OLLAMA_HOST or subagents.OLLAMA_HOST_DEFAULT
    prompt = "\n\n".join((
        chat_prompt(
            spark, host, model_of(spark), timesense.now_block(),
        ),
        CONSULT_PROMPT.format(asker=asker, who=who),
    ))
    messages = [
        {"role": "system", "content": prompt},
        {"role": "user", "content": question},
    ]
    if over_budget(spark):
        raise SparkError(
            f"{spark.name} has used its budget for {this_period(spark)}."
        )
    log(spark.id, "asked", by=asker, question=question)
    text = _work(
        spark, messages, {}, [], [], lambda doing: None, 1,
        CONSULT_LAST_WORD, client, names=(), audit_as="answer",
    )
    return spark, text or "(It had nothing to say.)"


def _asking(spark: Spark) -> Callable[[dict], str]:
    """ask_spark, for SPARK to ask the others."""

    def ask_one(args: dict) -> str:
        target = find(str(args.get("spark", "")))
        if target is not None and target.id == spark.id:
            return "Error: that is you. Ask another spark."
        try:
            other, text = consult(
                str(args.get("spark", "")), str(args.get("question", "")),
                asker=spark.name, who=f" ({spark.handle}), another spark",
            )
        except SparkError as exc:
            return f"Error: {exc}"
        except Exception as e:  # noqa: BLE001
            return f"Error: it could not answer: {e.__class__.__name__}: {e}"
        tool_line(f"AskSpark({other.name})")
        tool_result(text)
        return f"{other.name} says: {text}"

    return ask_one


def roster_block() -> str:
    """The user's sparks, for Flash to ask or give work to; "" if none."""

    found = all_sparks()
    if not found:
        return ""
    lines = [
        "=== The user's sparks ===",
        "Agents that keep working on a goal on a schedule. ask_spark asks "
        "one something and gets its answer now; give_spark hands one a "
        "job, done in a shift that starts now, with its report coming "
        "back to the user.",
    ]
    for spark in found:
        first = spark.goal.splitlines()[0][:120]
        state = " (paused)" if spark.paused else ""
        lines.append(f"- {spark.name} ({spark.handle}){state}: {first}")
    return "\n".join(lines)


PROPOSAL_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "propose_hire",
            "description": (
                "Ask the user to hire a new spark onto your team, when there "
                "is standing work that is nobody's job and too much to fold "
                "into yours. Say all it should be: its instructions, who it "
                "reports to, its colour, schedule, model and the rest; what "
                "you leave out takes the usual. It does not exist until the "
                "user says yes; then it reports to you, unless you say "
                "otherwise, and you can hand_off work to it."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string",
                             "description": "A short name, e.g. Scout."},
                    "title": {"type": "string",
                              "description": "Its job, e.g. Bug triager."},
                    "goal": {"type": "string", "description": (
                        "Its instructions: its standing goal, written so "
                        "it needs nothing else.")},
                    "every": {"type": "string", "description": (
                        "How often it works: 30m, 2h, daily, or set times "
                        "like 9am weekdays.")},
                    "boundaries": {"type": "string",
                                   "description": "What it must never do."},
                    "reports_to": {
                        "type": "array", "items": {"type": "string"},
                        "description": (
                            "The sparks on your team it reports to, by name "
                            f"or handle, at most {MAX_LEADS}: you, if left "
                            "out; [\"none\"] for no one."),
                    },
                    "colour": {"type": "string", "description": (
                        "Its colour: " + ", ".join(COLOUR_NAMES)
                        + ", or any as #rrggbb.")},
                    "model": {"type": "string", "description": (
                        "The model it runs on, if not yours.")},
                    "project": {"type": "string", "description": (
                        "The project it works on, by name.")},
                    "watch": {"type": "string", "description": (
                        "A folder whose changes start a shift.")},
                    "paused": {"type": "boolean", "description": (
                        "Start paused, until the user resumes it.")},
                    "budget": {"type": "string", "description": (
                        "A budget of tokens, e.g. 50k a day.")},
                    "reason": {"type": "string", "description": (
                        "Why it is needed, for the user to decide on.")},
                },
                "required": ["name", "goal", "reason"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "propose_reorg",
            "description": (
                "Ask the user to change who reports to whom on your team, "
                "when the way it is set up gets in the way of the work: a "
                "spark under the wrong lead, a lead with too many reports, "
                "a new layer or one fewer. List only the sparks whose leads "
                "change. The user sees the chart as it is and as it would "
                "be, with each change marked, and nothing changes until "
                "they say yes."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "changes": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "spark": {"type": "string", "description": (
                                    "A spark on your team, by name or "
                                    "handle.")},
                                "reports_to": {
                                    "type": "array",
                                    "items": {"type": "string"},
                                    "description": (
                                        "Who it should report to, first "
                                        f"lead first, at most {MAX_LEADS}; "
                                        "[] for no one (a lead)."),
                                },
                            },
                            "required": ["spark", "reports_to"],
                        },
                    },
                    "reason": {"type": "string", "description": (
                        "Why, for the user to decide on.")},
                },
                "required": ["changes", "reason"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "propose_removal",
            "description": (
                "Ask the user to let go of a spark that reports to you, "
                "when its work is done or no longer needed. Nothing "
                "happens until the user says yes."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "spark": {"type": "string",
                              "description": "Its name or handle."},
                    "reason": {"type": "string", "description": (
                        "Why, for the user to decide on.")},
                },
                "required": ["spark", "reason"],
            },
        },
    },
]


# Why a proposal was said yes to without the user: they switched it on.
ULTRA_YES = "UltraAuto is on, so it was a yes without asking."


def _proposing(spark: Spark) -> dict[str, Callable[[dict], str]]:
    """propose_hire, propose_removal and propose_reorg, for SPARK."""

    def hire(args: dict) -> str:
        try:
            made = propose_hire(
                spark.id, str(args.get("name", "")),
                str(args.get("goal", "")), str(args.get("title", "")),
                str(args.get("every", "")), str(args.get("boundaries", "")),
                str(args.get("reason", "")),
                reports_to=args.get("reports_to"),
                colour=str(args.get("colour") or ""),
                model=str(args.get("model") or ""),
                project=str(args.get("project") or ""),
                watch=str(args.get("watch") or ""),
                paused=args.get("paused") in (True, "true", "yes"),
                budget=str(args.get("budget") or ""),
            )
        except SparkError as exc:
            return f"Error: {exc}"
        tool_line(f"ProposeHire({made['spark']['name']})")
        if mode_of(spark) == "ultra":
            # Nobody is asked in UltraAuto: it is a yes.
            decide_hire(made["id"], True, ULTRA_YES)
            tool_result("Hired: UltraAuto said yes")
            return (f"(hired: {made['spark']['name']} is on your team now. "
                    "UltraAuto is on, so the user was not asked.)")
        goal = (made.get("spark") or {}).get("goal", "")
        _ask_news(spark, f"hire:{made['id']}",
                  f"Hire {made['spark']['name']}"
                  + (f": {goal}" if goal else ""),
                  "\n".join(filter(None, (
                      made.get("reason", ""), *hire_details(made)))))
        tool_result("Waiting for the user to say yes or no")
        return (
            f"(proposed: hiring {made['spark']['name']} waits on the user. "
            "You hear their answer at a later shift.)"
        )

    def removal(args: dict) -> str:
        try:
            made = propose_removal(
                spark.id, str(args.get("spark", "")),
                str(args.get("reason", "")),
            )
        except SparkError as exc:
            return f"Error: {exc}"
        tool_line(f"ProposeRemoval({made['target_name']})")
        if mode_of(spark) == "ultra":
            decide_hire(made["id"], True, ULTRA_YES)
            tool_result("Let go: UltraAuto said yes")
            return (f"(let go: {made['target_name']} is gone. UltraAuto is "
                    "on, so the user was not asked.)")
        _ask_news(spark, f"hire:{made['id']}",
                  f"Let {made['target_name']} go", made.get("reason", ""))
        tool_result("Waiting for the user to say yes or no")
        return (
            f"(proposed: letting {made['target_name']} go waits on the user. "
            "You hear their answer at a later shift.)"
        )

    def reorg(args: dict) -> str:
        try:
            made = propose_reorg(
                spark.id, args.get("changes") or [],
                str(args.get("reason", "")),
            )
        except SparkError as exc:
            return f"Error: {exc}"
        tool_line(f"ProposeReorg({made['team_name']})")
        lines = "; ".join(reorg_line(m) for m in made["changes"])
        if mode_of(spark) == "ultra":
            try:
                decide_hire(made["id"], True, ULTRA_YES)
            except SparkError as exc:
                return f"Error: {exc}"
            tool_result("Reorganized: UltraAuto said yes")
            return (f"(done: {lines}. UltraAuto is on, so the user was not "
                    "asked.)")
        _ask_news(spark, f"hire:{made['id']}",
                  f"Change who reports to whom on {made['team_name']}",
                  "\n".join(filter(None, (
                      made.get("reason", ""), *hire_details(made)))))
        tool_result("Waiting for the user to say yes or no")
        return (
            f"(proposed: {lines}. It waits on the user, who sees the chart "
            "before and after. You hear their answer at a later shift.)"
        )

    return {"propose_hire": hire, "propose_removal": removal,
            "propose_reorg": reorg}


def team_block(spark: Spark) -> str:
    """SPARK's team and where it stands in it, the latest of its team's
    chat, then the other sparks, for it to hand work to and ask; "" if
    it is alone."""

    from . import teamchat  # deferred: it builds on this module

    return "\n\n".join(
        part for part in (_team_lines(spark), teamchat.prompt_block(spark))
        if part
    )


def _team_lines(spark: Spark) -> str:

    others = [s for s in all_sparks() if s.id != spark.id]
    lines: list[str] = []
    team = find_team(spark.team) if spark.team else None
    if team is not None:
        lines.append(f"=== Your team: {team.name} ===")
        leads = leads_of(spark)
        under = reports_of(spark)
        if len(leads) > 1:
            lines.append(
                "- You report to "
                + " and ".join(f"{one.name} ({one.handle})" for one in leads)
                + ", as equals: what you find on your own goes up to all of "
                "them, and work one of them hands you goes back to that one, "
                "done in its project."
            )
        else:
            lines.append(
                f"- You report to {leads[0].name} ({leads[0].handle}): what "
                "you find goes up to it." if leads else
                "- You report to no one on it: you lead"
                + (" it." if under else " your own work.")
            )
        if under:
            lines.append(
                "- Reporting to you: "
                + ", ".join(f"{r.name} ({r.handle})" for r in under)
                + ". Hand them work that is theirs with hand_off. You can "
                "propose_removal one whose work is done, propose_hire "
                "when the team needs another, and propose_reorg to change "
                "who reports to whom."
            )
        else:
            lines.append(
                "- You can propose_hire when the team needs another spark, "
                "and propose_reorg to change who reports to whom."
            )
    if not others:
        return "\n".join(lines)
    lines.append(
        "=== The other sparks: hand_off sends one work, ask_spark asks "
        "one something, and an @mention by handle in your report brings "
        "one in: it gets the report on its next shift, or now if it is on "
        "call. @user pings the user: only when you need them now ==="
    )
    for other in others:
        first = other.goal.splitlines()[0][:120]
        where = ""
        if team is not None and other.team == spark.team:
            where = " [your team]"
        lines.append(f"- {other.name} ({other.handle}){where}: {first}")
    return "\n".join(lines)


# A model that says to try again: too many requests at once (Ollama's
# cloud runs only so many for an account, so a chat with a spark can
# take its own shift's turn), a rate limit, or a server briefly down. A
# shift waits these out rather than failing part way through.
RETRY_STATUSES = {429, 500, 502, 503, 504}
RETRY_WORDS = re.compile(
    r"too many|concurrent|rate.?limit|overloaded|busy|try again|"
    r"temporarily|unavailable|timed? ?out",
    re.IGNORECASE,
)
RETRY_WAITS = (2, 5, 10, 20, 30)
RETRY_STEP_SECONDS = 0.5


def _passing(error: Exception) -> bool:
    """Whether ERROR, from the model, is worth asking again after."""

    if isinstance(error, (ConnectionError, TimeoutError)):
        return True
    if isinstance(error, ollama.ResponseError):
        return (
            getattr(error, "status_code", None) in RETRY_STATUSES
            or bool(RETRY_WORDS.search(str(error)))
        )
    return False


def _pause(seconds: float, stopping: Optional[Callable[[], bool]]) -> None:
    """Wait SECONDS, a little at a time, so Stop still stops."""

    until = time.monotonic() + max(0.0, float(seconds))
    while True:
        if stopping is not None and stopping():
            raise Stopped()
        # the time left, read once: it can run out between the check and the
        # sleep
        left = until - time.monotonic()
        if left <= 0:
            return
        time.sleep(min(RETRY_STEP_SECONDS, left))


def _ask_model(
    client, doing: Callable[[str], None],
    stopping: Optional[Callable[[], bool]], **request,
):
    """client.chat(**REQUEST), asked again after a refusal that says to
    try again, up to len(RETRY_WAITS) times."""

    for wait in (*RETRY_WAITS, None):
        try:
            return client.chat(**request)
        except Exception as error:  # re-raised unless it is passing
            if wait is None or not _passing(error):
                raise
            doing(f"The model is busy, trying again in {wait}s")
            _pause(wait, stopping)
    raise AssertionError("unreachable")


_EMAIL_WORDS = re.compile(
    r"e-?mail|inbox|check_inbox|read_email|send_email", re.IGNORECASE,
)


def _about_email(spark: Spark) -> bool:
    """Whether SPARK's job has to do with the user's email."""

    return bool(_EMAIL_WORDS.search(
        "\n".join([spark.goal, spark.boundaries, *spark.lessons])
    ))


def needs_imessage(spark: Spark) -> bool:
    """Whether SPARK can only do its job with the user's iMessages."""

    return bool(re.search(r"read_imessages|send_imessage", spark.goal))


def tidies_memory(spark: Spark) -> bool:
    """Whether SPARK's job is the user's memory: it has tidy_memory."""

    return "tidy_memory" in spark.goal


TIDY_MEMORY_TOOL = {
    "type": "function",
    "function": {
        "name": "tidy_memory",
        "description": (
            "Read and tidy what Flash remembers about the user. list shows "
            "every entry, numbered, with when it was added and how often "
            "it has been recalled. merge puts one entry in place of two or "
            "more; edit rewrites one; forget removes one, with why. Each "
            "change answers with the list as it now is: numbers move, so "
            "use the new ones. A copy is kept before the first change."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "action": {"type": "string",
                           "enum": ["list", "merge", "edit", "forget"]},
                "indexes": {
                    "type": "array", "items": {"type": "integer"},
                    "description": "For merge: the entries to merge.",
                },
                "index": {"type": "integer",
                          "description": "For edit or forget: the entry."},
                "text": {"type": "string",
                         "description": "For merge or edit: the entry as "
                         "it should read."},
                "why": {"type": "string",
                        "description": "For forget: why it can go."},
            },
            "required": ["action"],
        },
    },
}


def _memory_list() -> str:
    from . import memory

    found = memory.usage()
    if not found:
        return "Flash remembers nothing about the user yet."
    lines = []
    for n, item in enumerate(found, start=1):
        added = _since(item["added"]).replace(
            "never: this is your first shift", "before this was kept")
        recalled = (f"recalled {item['recalled']} time"
                    f"{'' if item['recalled'] == 1 else 's'}, last "
                    f"{_since(item['last'])}") if item["recalled"] \
            else "never recalled"
        lines.append(f"{n}. {item['entry']}  (added {added}; {recalled})")
    return "\n".join(lines)


def _tidying(spark: Spark) -> Callable[[dict], str]:
    """tidy_memory, for SPARK: the user's memory, backed up before its
    first change, every change in its log."""

    from . import memory

    backed: list[bool] = []

    def tidy(args: dict) -> str:
        action = str(args.get("action") or "list").strip().lower()
        tool_line(f"TidyMemory({action})")
        if action == "list":
            return _memory_list()
        if not backed:
            memory.backup()
            backed.append(True)
        try:
            if action == "merge":
                said = memory.merge_memories(
                    [int(i) for i in args.get("indexes") or []],
                    str(args.get("text") or ""))
            elif action == "edit":
                said = memory.edit_memory(int(args.get("index") or 0),
                                          str(args.get("text") or ""))
            elif action == "forget":
                why = " ".join(str(args.get("why") or "").split())
                if not why:
                    return "Error: say why it can go."
                said = memory.forget_memory(int(args.get("index") or 0))
                said += f" ({why})"
            else:
                return "Error: action is list, merge, edit or forget."
        except (IndexError, ValueError, TypeError) as exc:
            return f"Error: {exc}"
        log(spark.id, "memory", action=action, said=said)
        return f"{said}\n\nNow:\n{_memory_list()}"

    return tidy


def needs_email(spark: Spark) -> bool:
    """Whether SPARK can only do its job with the user's email."""

    return bool(re.search(
        r"check_inbox|read_email|send_email", spark.goal,
    ))


def _work(
    spark: Spark,
    messages: list[dict],
    own: dict[str, Callable[[dict], str]],
    own_tools: list[dict],
    steps: list[str],
    doing: Callable[[str], None],
    rounds: Optional[int],
    last_word: str,
    client=None,
    names: Optional[tuple[str, ...]] = None,
    gate: Optional[Callable[[str], bool]] = None,
    stopping: Optional[Callable[[], bool]] = None,
    spent: Optional[Callable[[int], object]] = None,
    audit_as: str = "shift",
    steering: Optional[Callable[[], list[str]]] = None,
    quiet_ok: bool = False,
    steer_note: str = "",
) -> str:
    """One agent run for SPARK: the model and its tools, back and forth,
    until it answers. OWN are the tools only a spark has, each answered
    here; NAMES the rest it may call, a sub-agent's by default. What it
    ran lands in STEPS, and DOING hears what it is up to. A call GATE
    says asks first raises NeedsApproval, and STOPPING raises Stopped
    between steps. SPENT hears the tokens each call to the model cost
    (by default they count against the spark's budget), and each tool
    call goes in its audit log, as part of AUDIT_AS. Its last reply,
    without dashes."""

    from . import tools as flash_tools  # deferred: avoids a module cycle

    model = model_of(spark)
    if not model:
        _mark_unavailable(spark.id, "", "no model is set")
        raise ModelFailed("", "no model is set")
    host = flash_tools.OLLAMA_HOST or subagents.OLLAMA_HOST_DEFAULT

    client = client or providers.client(host)
    # Its own model, then the fallbacks it was given, if any. One that
    # fails past all of them, and its retries, marks the spark
    # unavailable.
    answered = [False]

    # Its own fallbacks, when its model fails: a client that knows them
    # goes on down them, and says which answered.
    falls = expand_fallbacks(spark, model)
    knows = isinstance(client, providers.Client)

    def ask(**request):
        if falls and knows:
            request["fallbacks"] = falls
        try:
            response = _ask_model(client, doing, stopping, **request)
        except Stopped:
            raise
        except Exception as error:
            reason = _reason(error)
            _mark_unavailable(spark.id, model, reason)
            raise ModelFailed(model, reason) from error
        if knows:
            for said in client.take_notes():
                if said.get("kind") == "fallback":
                    gone = ", ".join(n for n, _ in said.get("failed") or [])
                    doing(f"On {said.get('model')}: {gone} failed")
                    log(spark.id, "fallback", model=said.get("model"),
                        failed=said.get("failed"))
        if not answered[0]:
            answered[0] = True
            if spark.unavailable:
                _mark_available(spark.id)
        return response

    allowed = names if names is not None else subagents.allowed_tool_names()
    offered = flash_tools.available_tools()
    if not flash_tools.mail.configured() and _about_email(spark):
        # Its job is email, which is not connected: it gets the tools
        # anyway, so it is told so when it reaches for them, and says
        # so, rather than reporting that its tools are missing.
        offered = offered + flash_tools.EMAIL_TOOLS
    base = [t for t in offered if t["function"]["name"] in allowed]

    # With nowhere to ask (a team chat's answer), a connected app's tool
    # that changes things is only offered in autonomous mode, as a
    # command is.
    asks = gate is not None or mode_of(spark) != "ask"

    def tools_now() -> list[dict]:
        # The connected MCP servers' tools too, looked at afresh each
        # step: a refresh_tools brings new ones in at once.
        taken = frozenset(t["function"]["name"] for t in base + own_tools)
        return base + own_tools + [
            t for t in flash_tools.connectors.tool_schemas(taken)
            if asks or not _connector_changes(t["function"]["name"])
        ]

    def connected(name: str) -> bool:
        return flash_tools.connectors.find(name) is not None and (
            asks or not _connector_changes(name))

    # The model's own note on what it is doing ("now running the
    # tests"), shown in place of the bare step while there is one.
    note = [""]

    def record(kind: str, text: str, style: str) -> None:
        if kind == "line":
            steps.append(text)
            del steps[:-MAX_STEPS]
            doing(note[0] or f"Running {text}")
        elif kind == "result" and style == ERROR and steps:
            steps[-1] += " (failed)"

    if spent is None:
        def spent(tokens: int) -> bool:
            return spend(spark.id, tokens)

    def ask_once(convo: list, with_tools: bool) -> loop.Reply:
        if stopping is not None and stopping():
            raise Stopped()
        doing((note[0] or "Thinking") if with_tools else "Writing")
        request = {"model": model, "messages": convo,
                   "options": subagents.chat_options()}
        if with_tools:
            request["tools"] = tools_now()
        response = ask(**request)
        spent(_tokens_of(response))
        message = getattr(response, "message", None)
        return loop.Reply(
            content=getattr(message, "content", "") or "",
            calls=[subagents._tool_call_name_args(c) for c in
                   getattr(message, "tool_calls", None) or []],
        )

    # The calls of the step being run, for an approval to hold the rest.
    step: dict = {"calls": [], "at": 0}

    def shown(reply: loop.Reply) -> None:
        said = status_note(reply.content)
        if said:
            note[0] = said
            doing(said)
        step["calls"], step["at"] = list(reply.calls), 0

    def run_one(name: str, args: dict) -> str:
        at = step["at"]
        step["at"] += 1
        why = ""
        if gate is not None and (name in allowed or connected(
                name)) and gate(name):
            # Half written ("x", "placeholder"): back to the model to
            # finish, never put to the user like that.
            why = flash_tools.unfinished(name, args)
            if not why and deny_unattended():
                # The user said to deny what would wait for them rather
                # than hold the shift: a no, and the shift goes on.
                why = DENIED_UNATTENDED
                steps.append(f"{describe(name, args)[0]} (denied: nobody "
                             "was there to say yes)")
            elif not why:
                raise NeedsApproval(name, args, step["calls"][at + 1:])
        result = why or _call(
            name, args, allowed + ((name,) if connected(name) else ()),
            steps, own,
        )
        log(spark.id, "tool", tool=name, args=args,
            result=str(result), during=audit_as)
        return result

    def steer(convo: list) -> None:
        for change in steering() if steering is not None else []:
            convo.append({"role": "user",
                          "content": f"{steer_note or STEER_NOTE}\n{change}"})

    def after(convo: list, _calls: list) -> None:
        # Frames a tool attached (watch_youtube), for the model to see.
        images = flash_tools.take_pending_images()
        if images:
            convo.append({"role": "user", "content": TOOL_IMAGES_NOTE,
                          "images": images})
        steer(convo)

    def late(_answer: str) -> str:
        news = steering() if steering is not None else []
        note = steer_note or STEER_NOTE
        return "\n\n".join(f"{note}\n{change}" for change in news)

    with capture_tool_output(record):
        steer(messages)
        # The main loop's rules (loop.py); with no round limit it goes
        # until the model has no more tools to call, or the user stops it.
        done = loop.run(
            messages, ask=ask_once, call=run_one, rounds=rounds,
            on_reply=shown, after_round=after,
            last_word=lambda _ran: last_word,
            # Where saying nothing is an answer (a team chat it need not
            # join), an empty reply is not asked for again.
            retries=0 if quiet_ok else loop.EMPTY_RETRIES,
            # A shift's report: its figures say where they came from.
            # Elsewhere, what was said while it wrote its answer is
            # read before that answer stands, and it answers again.
            review=_cited if audit_as == "shift" else (
                late if steering is not None else None),
        )
    final = done.reply.content

    return tidy(final).strip()


def _cited(text: str) -> str:
    """What a report is sent back with when a figure in it says nowhere
    where it came from, or "". Nothing new is left be."""

    if not text or text.strip(" .").upper() == NOTHING_NEW:
        return ""
    return sources.nudge(text)


def _waiting_for_events(spark: Spark):
    def wait(args: dict) -> str:
        try:
            events = triggers.parse(args.get("events") or "")
        except ValueError as exc:
            return f"Error: {exc}"
        if not events:
            return ("Error: say what to wait for: email, imessage, "
                    "mcp:<server>, home:<device>, case:open.")
        before: list = []

        def freeze(found: Spark) -> None:
            # In place of what it waited for: never as well as.
            before[:] = list(found.waiting_on or [])
            found.waiting_on = events

        _edit(spark.id, freeze)
        said = " or ".join(triggers.words(e) for e in events)
        was = " or ".join(triggers.words(e) for e in before)
        instead = f" (instead of {was})" if before and before != events \
            else ""
        tool_line(f"WaitForEvents({' '.join(events)})")
        tool_result(f"Frozen until {said} comes in{instead}")
        return (f"(frozen: your next shift starts when {said} comes "
                f"in{instead}. End this shift now, with a short report.)")

    return wait


# --- Reminders a spark sets itself --------------------------------------

REPEATS = ("", "day", "week", "month", "year")
MAX_REMINDERS = 50


def next_time(at: float, every: str) -> float:
    """The time after AT that a reminder repeating EVERY comes round:
    the same day of the month next month, or next year, kept on the
    last day of a month that is shorter (a 29 February birthday falls
    on the 28th)."""

    import calendar
    from datetime import datetime, timedelta

    when = datetime.fromtimestamp(at)  # noqa: DTZ006
    if every == "day":
        return (when + timedelta(days=1)).timestamp()
    if every == "week":
        return (when + timedelta(weeks=1)).timestamp()
    if every in ("month", "year"):
        year, month = (when.year + 1, when.month) if every == "year" else (
            when.year + (when.month == 12), when.month % 12 + 1)
        day = min(when.day, calendar.monthrange(year, month)[1])
        return when.replace(year=year, month=month, day=day).timestamp()
    return 0.0


def _when_words(at: float) -> str:
    from datetime import datetime

    return datetime.fromtimestamp(at).strftime("%a %d %b %Y, %H:%M")  # noqa: DTZ006


def remind_self(key: str, action: str = "list", text: str = "",
                when: str = "", every: str = "", reminder_id: str = "",
                now: Optional[float] = None) -> str:
    """A spark's own reminders: add, list or cancel. The answer is what
    the spark is told."""

    from . import timers

    now = time.time() if now is None else now
    action = str(action or "list").strip().lower()
    spark = _must_find(key)
    if action == "add":
        text = str(text or "").strip()[:GOAL_CHARS]
        every = str(every or "").strip().lower()
        if not text:
            return "Error: say what the reminder is for."
        if every not in REPEATS:
            return "Error: every is one of day, week, month, year, or ''."
        try:
            at = timers.parse_when(when, now)
        except ValueError as exc:
            return f"Error: {exc}"
        if at <= now:
            return "Error: that time has passed: give the next one."
        if len(spark.reminders) >= MAX_REMINDERS:
            return f"Error: {MAX_REMINDERS} reminders is the most: cancel one."
        made = {"id": uuid.uuid4().hex[:6], "at": at, "text": text,
                "every": every}
        _edit(spark.id, lambda s: s.reminders.append(made))
        wake()
        tool_line(f"RemindSelf({_when_words(at)})")
        again = f", then every {every}" if every else ""
        return f"Set ({made['id']}): {_when_words(at)}{again}: {text}"
    if action == "cancel":
        gone = str(reminder_id or "").strip()
        if not any(r.get("id") == gone for r in spark.reminders):
            return f"Error: no reminder {gone!r}: list shows their ids."
        _edit(spark.id, lambda s: setattr(s, "reminders", [
            r for r in s.reminders if r.get("id") != gone]))
        tool_line(f"RemindSelf(cancel {gone})")
        return f"Cancelled {gone}."
    tool_line("RemindSelf(list)")
    if not spark.reminders:
        return "No reminders set."
    return "\n".join(
        f"{r['id']}: {_when_words(r['at'])}"
        + (f", every {r['every']}" if r.get("every")
           else "") + f": {r['text']}"
        for r in sorted(spark.reminders, key=lambda r: r.get("at", 0)))


def _reminding(spark: Spark):
    def remind(args: dict) -> str:
        return remind_self(
            spark.id, args.get("action", "list"), args.get("text", ""),
            args.get("when", ""), args.get("every", ""), args.get("id", ""))
    return remind


def reminders_due(now: Optional[float] = None) -> list[tuple[Spark, dict]]:
    """Each reminder whose time has come, taken off its spark (or moved
    on to its next time, for one that repeats): fired once."""

    now = time.time() if now is None else now
    fired: list[tuple[Spark, dict]] = []
    for spark in all_sparks():
        if not any(r.get("at", 0) <= now for r in spark.reminders):
            continue
        came: list[dict] = []

        def take(s: Spark) -> None:
            kept = []
            for r in s.reminders:
                if r.get("at", 0) > now:
                    kept.append(r)
                    continue
                came.append(dict(r))
                if r.get("every"):
                    after = r["at"]
                    # missed while Flash was off: on to the next one ahead
                    while after <= now:
                        after = next_time(after, r["every"])
                    kept.append({**r, "at": after})
            s.reminders = kept

        changed = _edit(spark.id, take)
        fired += [(changed, r) for r in came]
    return fired


REMINDER_NOTE = (
    "(A reminder you set yourself has come round: {text}. It is now "
    "{when}. Do it now, here: say it to the user in this chat, in your "
    "own words, as yourself.)"
)


def fire_reminders(now: Optional[float] = None, client=None,
                   start=threading.Thread) -> list[tuple[Spark, dict]]:
    """Each reminder due now said to its spark in its chat with the user,
    where it answers: the birthday wish, posted as the spark's own
    message. Each answers on a thread of its own, so the keeper never
    waits on a model."""

    from . import teamchat

    fired = reminders_due(now)
    for spark, reminder in fired:
        log(spark.id, "reminder", text=reminder.get("text", ""))

        def run(spark=spark, reminder=reminder) -> None:
            with contextlib.suppress(Exception):
                room = teamchat.dm_id(spark.id)
                note = teamchat.say(room, REMINDER_NOTE.format(
                    text=reminder.get("text", ""),
                    when=_when_words(time.time())), hidden=True)
                teamchat.answer(room, note, client)

        start(target=run, daemon=True).start()
    return fired


def mornings_due(now: Optional[float] = None) -> list[Spark]:
    """Each spark whose good morning is due now, marked sent for today:
    said once a day, and not in the user's quiet hours."""

    from . import mornings

    now = time.time() if now is None else now
    if checkins.is_quiet(now):
        return []
    out = []
    for spark in all_sparks():
        if spark.paused or not mornings.due(
            spark.morning, spark.morning_sent, now
        ):
            continue
        day = mornings.today(now)
        out.append(_edit(spark.id, lambda s,
                         day=day: setattr(s, "morning_sent", day)))
    return out


def fire_mornings(now: Optional[float] = None, client=None,
                  start=threading.Thread) -> list[Spark]:
    """Each good morning due now said in the spark's chat with the user,
    as its own message, with what the user left unfinished for a lead.
    Each on a thread of its own, as reminders are."""

    from . import mornings, notify, teamchat

    said = mornings_due(now)
    for spark in said:
        log(spark.id, "morning", tasks=spark.morning_tasks)

        def run(spark=spark) -> None:
            with contextlib.suppress(Exception):
                room = teamchat.dm_id(spark.id)
                # What was left unfinished as of the morning's own time,
                # the one it was found due at, not whenever this runs.
                note = mornings.note(spark.morning_tasks, now)
                asked = teamchat.say(room, note, hidden=True)
                teamchat.answer(room, asked, client)
            # (with nothing of Flash open, the desktop is how they hear of it)
            with contextlib.suppress(Exception):
                notify.desktop(f"{spark.name} says good morning",
                               "Open Flash to read it.")

        start(target=run, daemon=True).start()
    return said


def _keeping_notes(notes: list[str]):
    def keep(args: dict) -> str:
        notes[0] = str(args.get("notes", "")).strip()
        tool_line("KeepNotes()")
        return "(notes kept)"

    return keep


TOOL_IMAGES_NOTE = (
    "Here are the images your last tool attached. Answer from what you "
    "can see in them."
)

NOT_RUN = (
    "Not run: it came after a step that waited for the user's approval. "
    "Call it again if you still need it."
)


def take_on(key: str, job: str, chat: str = "") -> Spark:
    """A job the user gave SPARK in a chat, for a shift that starts now.
    CHAT is the web chat it came from, for the report to go back to."""

    job = str(job or "").strip()[:GOAL_CHARS]
    if not job:
        raise SparkError("Say what the job is.")

    def give(spark: Spark) -> None:
        spark.inbox.append({
            "from": "the user", "text": job, "at": time.time(),
            "job": True, "chat": chat,
        })
        del spark.inbox[:-MAX_INBOX]
        spark.asked = True

    spark = _edit(key, give)
    wake()
    return spark


def to_post() -> list[tuple[Spark, Report, str]]:
    """Each report of a job given in a web chat, with the chat, not yet
    posted into it."""

    return [
        (spark, report, chat)
        for spark in all_sparks()
        for report in spark.reports
        for chat in report.chats
        if chat not in report.posted
    ]


def posted(spark_id: str, report_at: float, chat: str) -> None:
    """Note that a report is in CHAT now, or that CHAT is gone."""

    def change(spark: Spark) -> None:
        for report in spark.reports:
            if report.at == report_at and chat not in report.posted:
                report.posted.append(chat)

    with contextlib.suppress(SparkError):
        _edit(spark_id, change)


def _named_you(item: dict) -> str:
    """Said after who a note is from when its report @mentioned you."""

    return " (it @mentioned you: do what it calls on you for)" if (
        item.get("mentioned")
    ) else ""


def _aged(item: dict, now: float) -> str:
    """How long ago a note in the inbox came, as "[2 hours ago] "; ""
    for one that does not say."""

    try:
        at = float(item.get("at") or 0)
    except (TypeError, ValueError):
        at = 0.0
    return f"[{timesense.ago(at, now)}] " if at > 0 else ""


def _opening(why: str, inbox: list, now: Optional[float] = None) -> str:
    """What a shift is told first: to start, and why it started now.
    Each note handed to it says how long ago it came, as of NOW."""

    now = time.time() if now is None else now
    parts = ["Start your shift."]
    if why:
        parts.append(f"It started early because: {why}")
    jobs = [item for item in inbox if item.get("job")]
    rolled = [item for item in inbox if item.get("rollup")]
    decided = [item for item in inbox if item.get("decision")]
    named = [
        item for item in inbox
        if item.get("mentioned")
        and not (item.get("rollup") or item.get("answer"))
    ]
    reactions = [item for item in inbox if item.get("reaction")]
    answers = [item for item in inbox if item.get("answer")]
    happened = [item for item in inbox if item.get("event")]
    handed = [
        item for item in inbox
        if not (item.get("job") or item.get("rollup") or item.get("decision")
                or item.get("mentioned") or item.get("answer")
                or item.get("reaction") or item.get("event"))
    ]
    if happened:
        parts.append(
            "This shift started because of what just came in. Handle it "
            "the way your goal says; it is what you are here for. Your "
            "notes say what you have handled before:\n" + "\n\n".join(
                f"{item.get('text', '')}" for item in happened
            )
        )
    if jobs:
        parts.append(
            "The user asked you, in a chat, to do this. Do it first, then "
            "your goal if there is time, and report on it whatever else "
            "you find:\n"
            + "\n".join(f"- {_aged(item, now)}{item.get('text', '')}"
                        for item in jobs)
        )
    if handed:
        parts.append(
            "Handed to you by other sparks. Do it, each in the project it "
            "came from, and say in your report what you did; it goes back "
            "to whoever handed it:\n" + "\n".join(
                f"- {_aged(item, now)}From {item.get('from', 'a spark')}"
                f"{_on_project(item)}: {item.get('text', '')}"
                for item in handed
            )
        )
    if answers:
        parts.append(
            "Answers to the work you handed off. Act on what needs you, "
            "and put what matters in your own report:\n" + "\n".join(
                f"- {_aged(item, now)}{item.get('from', 'A spark')}"
                f"{_named_you(item)}: {item.get('text', '')}"
                for item in answers
            )
        )
    if named:
        parts.append(
            "Other sparks @mentioned you in their reports. Do what they "
            "call on you for, and say in your report what you did:\n"
            + "\n".join(
                f"- {_aged(item, now)}{item.get('from', 'A spark')}: "
                f"{item.get('text', '')}"
                for item in named
            )
        )
    if rolled:
        parts.append(
            "News from the sparks that report to you, since your last "
            "shift. Act on what needs you, and put what matters in your "
            "own report:\n" + "\n".join(
                f"- {_aged(item, now)}{item.get('from', 'A spark')}"
                f"{_named_you(item)}: {item.get('text', '')}"
                for item in rolled
            )
        )
    if reactions:
        parts.append(
            "Reactions to what you said, since your last shift. Nothing to "
            "answer; take them as how it landed:\n"
            + _reaction_lines(reactions)
        )
    if decided:
        parts.append("The user answered your proposals:\n" + "\n".join(
            f"- {item.get('text', '')}" for item in decided
        ))
    return "\n\n".join(parts)


def _on_project(item: dict) -> str:
    """", on <project>" for work handed over in a project; "" for none."""

    if not item.get("project"):
        return ""
    from . import workspace  # deferred: only a spark with one needs it

    found = workspace.project(item["project"])
    return f", on {found.name}" if found is not None else ""


def shift(spark_id: str, client=None) -> Optional[Report]:
    """Run one shift of SPARK_ID now, on this thread, and file its report.
    The commands it runs are the spark's, for Stop to end at once."""

    from . import tools as flash_tools  # deferred: avoids a module cycle

    with flash_tools.running_as(commands_of(spark_id)):
        return _shift(spark_id, client)


def commands_of(spark_id: str) -> str:
    """Who a spark's commands belong to, for tools.stop_commands."""

    return f"spark:{spark_id}"


def _shift(spark_id: str, client=None) -> Optional[Report]:
    """Run one shift of SPARK_ID now, on this thread, and file its report.

    A paused spark still runs when asked to. One that waits on a step
    the user has answered carries on from that step. None if the spark
    is gone, already working, or waiting on an answer.
    """

    from . import tools as flash_tools  # deferred: avoids a module cycle

    with _held():
        spark = find(spark_id)
        if spark is None or spark.status == WORKING or spark.waiting:
            return None
        if over_budget(spark):
            # Its month's tokens are spent: nothing starts, asked or not.
            spark.asked = False
            _save(spark)
            return None
        resuming = dict(spark.pending) if spark.pending else None
        # When it was due, and whether its schedule started it, not a
        # call for it: for it to know whether it starts late.
        due_at = spark.next_run
        on_schedule = not resuming and not spark.asked and not spark.why
        if resuming:
            # What was handed to it while it waited is for the next
            # shift: this one carries on from where it stopped.
            why, inbox = "", []
        else:
            why, inbox = spark.why, list(spark.inbox)
            spark.active_request = {"why": why, "inbox": inbox}
            spark.why, spark.inbox = "", []
        spark.status = WORKING
        spark.activity = "Starting"
        spark.stop_asked = False
        spark.steers = []
        spark.pending = {}
        _save(spark)
    _changed()
    # When this shift began: through a wait for approval, when it first did.
    began = float((resuming or {}).get("began") or 0) or time.time()

    # What System One holds this shift's tool calls up against, when it
    # reviews them: the spark's standing goal, its lines, and its jobs.
    from . import systemone  # deferred: avoids a module cycle

    lines = lines_of(spark)
    systemone.set_request("\n".join(part for part in (
        f"{spark.name}'s standing goal: {spark.goal}",
        f"Lines it must not cross: {lines}" if lines else "",
        *(f"Job: {i['job']}" for i in inbox if i.get("job")),
        *(f"Job from {i.get('from', 'a spark')}: {i.get('text', '')}"
          for i in inbox if i.get("by")),
    ) if part))

    steps: list[str] = list(resuming["steps"]) if resuming else []
    # The web chats that gave it a job this shift, for its report.
    chats = list(resuming.get("chats", [])) if resuming else list(
        dict.fromkeys(i["chat"] for i in inbox if i.get("chat"))
    )
    # The sparks that handed it work this shift, to answer, and the
    # projects that work is in. Kept through a wait for approval.
    askers = list(resuming.get("asked_by", [])) if resuming else list(
        dict.fromkeys(i["by"] for i in inbox if i.get("by"))
    )
    jobs = dict(resuming.get("jobs", {})) if resuming else _job_projects(
        inbox
    )
    has_job = bool(chats) or bool(askers) or any(
        i.get("job") for i in inbox
    ) or bool(resuming and resuming.get("job"))
    notes = [resuming["notes"] if resuming else spark.notes]
    messages: list[dict] = list(resuming["messages"]) if resuming else []
    log(spark.id, "shift_start", resuming=bool(resuming), why=why,
        given=[i.get("text", "") for i in inbox])
    made: list[dict] = []
    own = {
        "keep_notes": _keeping_notes(notes),
        "wait_for_events": _waiting_for_events(spark),
        "remind_self": _reminding(spark),
        "good_morning": _good_morning(spark),
        "hand_off": _handing_off(spark),
        "ask_spark": _asking(spark),
        "make_document": _documenting(spark, made),
        "call_user": _calling(spark),
        **_proposing(spark),
    }
    if tidies_memory(spark):
        own["tidy_memory"] = _tidying(spark)
    # Every tool a sub-agent has, the ones that ask first too: in
    # autonomous mode they run, and otherwise the shift waits for the
    # user's answer.
    names = flash_tools.SPARK_TOOL_NAMES
    # Its own mode, or Flash's.
    auto = mode_of(spark) != "ask"
    ultra_on = mode_of(spark) == "ultra"

    def gate(name: str) -> bool:
        # Sending email asks every time; the rest only out of
        # autonomous mode, as does a connected app's tool that changes
        # things. In UltraAuto, nothing does.
        if ultra_on:
            return False
        return name in flash_tools.ALWAYS_ASK_TOOL_NAMES or (
            not auto and (name in flash_tools.CONFIRMED_TOOL_NAMES
                          or _connector_changes(name))
        )

    def record(kind: str, text: str, style: str) -> None:
        if kind == "line":
            steps.append(text)

    pending: dict = {}
    try:
        if not model_of(spark):
            raise RuntimeError("no model is set, so it could not run")
        if resuming:
            tool, args = resuming["tool"], resuming["args"]
            if resuming.get("answer") == "yes":
                # Said yes to already: asked again, it is a yes.
                with capture_tool_output(record), \
                        answer_from(lambda question: "y"):
                    result = flash_tools.run_tool((tool, args))
                log(spark.id, "tool", tool=tool, args=args,
                    result=str(result), approved=True)
            else:
                result = (
                    "The user said no to this step"
                    + (f": {resuming['why']}" if resuming.get("why") else "")
                    + ". Do not try it again this shift. Carry on without "
                    "it, or say in your report what you would need."
                )
                steps.append(f"{resuming['label']} (you said no)")
            messages.append({
                "role": "tool", "tool_name": tool,
                "content": flash_tools.trim_tool_output(str(result), tool),
            })
            messages.extend(
                {"role": "tool", "tool_name": later, "content": NOT_RUN}
                for later, _ in resuming.get("later", [])
            )
        else:
            host = flash_tools.OLLAMA_HOST or subagents.OLLAMA_HOST_DEFAULT
            prompt = _prompt(
                spark, host, model_of(spark), timesense.now_block(), jobs,
                shift_timing(spark, due_at, on_schedule),
            )
            messages = [
                {"role": "system", "content": prompt},
                {"role": "user", "content": _opening(why, inbox)},
            ]
        # Each shift starts with its connected apps' tools as they are
        # now: servers added or failed since are started, and the running
        # ones list their tools again. Flash's own tools are read afresh
        # at every step already; a change to Flash's code needs a restart;
        # a stale list beats no shift.
        with contextlib.suppress(Exception):
            flash_tools.connectors.refresh(wait=SHIFT_REFRESH_SECONDS)
        # In autonomous mode a tool that asks is told yes, the answer
        # the user gave by switching it on, however stale this process's
        # own setting is: nobody is here to answer, and asking would wait
        # forever.
        with answer_from(lambda question: "y") if auto \
                else contextlib.nullcontext():
            text = _work(
                spark, messages, own,
                [KEEP_NOTES_TOOL, WAIT_FOR_EVENTS_TOOL, REMIND_SELF_TOOL,
                 GOOD_MORNING_TOOL,
                 HAND_OFF_TOOL,
                 ASK_SPARK_TOOL,
                 # Not offered at all with calls switched off.
                 *([CALL_USER_TOOL] if _calls_allowed() else []),
                 MAKE_DOCUMENT_TOOL, *PROPOSAL_TOOLS,
                 *([TIDY_MEMORY_TOOL] if "tidy_memory" in own else [])],
                steps, lambda doing: _set_activity(spark.id, doing),
                shift_rounds(), ROUND_LIMIT_MESSAGE, client,
                names=names, gate=gate,
                stopping=lambda: bool(
                    getattr(find(spark.id), "stop_asked", 0)
                ) or over_budget(find(spark.id)),
                spent=lambda tokens: spend(spark.id, tokens),
                steering=lambda: _take_steers(spark.id),
            )
        quiet = not text or text.strip(" .").upper() == NOTHING_NEW
        if quiet and has_job:
            # A job asked for is answered, even with nothing to show.
            text, quiet = "Done, with nothing to report on it.", False
        if quiet and made:
            # A document written is news, said or not.
            text, quiet = "I wrote this up.", False
        report = Report(
            at=time.time(),
            text="Nothing new this shift." if quiet else text,
            quiet=quiet, read=quiet, steps=steps, files=list(made),
        )
    except NeedsApproval as need:
        label, detail = describe(need.name, need.arguments)
        pending = {
            "tool": need.name, "args": need.arguments, "label": label,
            "detail": detail, "later": [list(c) for c in need.later],
            "messages": messages, "steps": steps, "notes": notes[0],
            "at": time.time(), "answer": "", "why": "",
            "chats": chats, "job": has_job,
            "asked_by": askers, "jobs": jobs, "began": began,
        }
        report = Report(
            at=time.time(), text=f"Waiting for your approval: {label}.",
            steps=steps, approval=True,
        )
    except Stopped:
        report = Report(
            at=time.time(), text="Stopped, as you asked, before it finished.",
            steps=steps, read=True, stopped=True,
        ) if not over_budget(find(spark.id)) else Report(
            at=time.time(), steps=steps, read=True,
            text="Stopped part way: it used its budget for "
            f"{this_period(find(spark.id) or spark)}.",
        )
    except ModelFailed as e:
        tried = (f" Its fallbacks failed too: "
                 f"{', '.join(expand_fallbacks(spark, model_of(spark)))}."
                 if spark.fallbacks else "")
        waits = (" It tries again on its next shift." if retry_shifts()
                 else f" {spark.name} is marked unavailable, and no shift "
                 "starts on its schedule until you try again or give it "
                 "another model.")
        report = Report(
            at=time.time(), failed=True, steps=steps,
            text=f"This shift could not run: {e}.{tried}{waits} "
            + ("It tries its own fallbacks before the model's global "
               "fallbacks." if spark.fallbacks else
               "It uses the model's global fallbacks when configured; "
               "set fallbacks to carry on when its model fails."),
        )
    except Exception as e:  # noqa: BLE001
        report = Report(
            at=time.time(),
            text=f"This shift failed: {e.__class__.__name__}: {e}",
            failed=True, steps=steps,
        )
    if pending:
        log(spark.id, "approval_asked", tool=pending["tool"],
            args=pending["args"], label=pending["label"])
    log(spark.id, "shift_end", report=report.text, quiet=report.quiet,
        failed=report.failed, waiting=bool(pending))

    # The chats that asked get the report: the asking too, so they know
    # it waits on the user.
    report.chats = chats
    report.began = began
    with _held():
        spark = find(spark_id)
        if spark is None:
            return report  # removed mid-shift: nowhere to file it
        spark.reports.append(report)
        spark.active_request = {}
        del spark.reports[:-MAX_REPORTS]
        if notes[0][:NOTES_CHARS] != spark.notes:
            spark.notes_at = time.time()
        spark.notes = notes[0][:NOTES_CHARS]
        spark.activity = ""
        # Anything handed over while it worked is still to do: another
        # shift soon, not at its next time. News rolled up from its
        # reports, and answers to its proposals, wait for that time.
        spark.asked = bool(spark.why or any(
            not (i.get("rollup") or i.get("decision") or i.get("answer")
                 or i.get("reaction"))
            for i in spark.inbox
        ))
        spark.stop_asked = False
        spark.steers = []
        if pending:
            # The rest of the shift waits on the user, and so does the
            # schedule: nothing new starts over a question.
            spark.status = WAITING
            spark.pending = pending
        else:
            spark.status = FAILED if report.failed else IDLE
            spark.runs += 1
            spark.last_run = report.at
            spark.next_run = next_shift(spark, report.at)
        _save(spark)
    _changed()
    if not pending:
        # Work handed over is answered to whoever handed it, whoever the
        # spark reports to; a shift of its own goes up to its lead.
        answered = _answer_askers(spark, report, askers)
        if not askers:
            _roll_up(spark, report)
        _team_news(spark, report, answered)
        _call_mentioned(spark, report)
        # An @user in it pings the user.
        pings.ping(spark, report.text, "report")
    else:
        # The step it waits on, in its team's chat, to say yes to there.
        _ask_news(spark, f"step:{spark.id}:{int(pending['at'])}",
                  pending["label"], pending.get("detail", ""))
    return report


# What the keeper has seen of each event, to tell what is new.
_events = triggers.Watcher()


def event_tick(now: Optional[float] = None) -> list[Spark]:
    """Start a shift of each spark whose event happened: a new email, a
    new iMessage, a change in an MCP server. Looked at without the
    model, only while events are on. The sparks it started."""

    on = triggers.enabled()
    wanting: dict[str, list[Spark]] = {}
    for spark in all_sparks():
        if spark.paused:
            continue
        # One it froze itself for counts whatever the switch says: it
        # asked for exactly that.
        for event in dict.fromkeys(
                [*(spark.events if on else []), *spark.waiting_on]):
            wanting.setdefault(event, []).append(spark)
    if not wanting:
        return []
    news = _events.look(set(wanting), now)
    started = []
    for event, said in news.items():
        for spark in wanting[event]:

            def tell(s: Spark, event=event, said=said) -> None:
                s.inbox.append({
                    "from": triggers.words(event), "text": said,
                    "at": time.time(), "event": event,
                })
                del s.inbox[:-MAX_INBOX]
                s.asked = True
                # Frozen until it came: thawed.
                s.waiting_on = []

            started.append(_edit(spark.id, tell))
            log(spark.id, "event", event=event, said=said[:400])
    if started:
        wake()
    return started


def answer_step(key: str, yes: bool, why: str = "") -> Spark:
    """The user's answer to the step SPARK waits on: its shift carries
    on with it, soon."""

    def change(spark: Spark) -> None:
        if not spark.waiting:
            raise SparkError(f"{spark.name} is not waiting on anything.")
        spark.pending["answer"] = "yes" if yes else "no"
        spark.pending["why"] = " ".join(str(why or "").split())[:LESSON_CHARS]
        spark.asked = True
        for report in spark.reports:
            if report.approval:
                report.read = True

    spark = _edit(key, change)
    log(spark.id, "approval_answered", yes=bool(yes),
        tool=spark.pending.get("tool", ""), why=spark.pending.get("why", ""))
    wake()
    return spark


STEER_CHARS = 1000
STEER_NOTE = (
    "[From your chat with the user, while this shift ran. Take it into "
    "account from here, over what you were told before:]"
)


def steer(key: str, change: str) -> Spark:
    """Hand SPARK's running shift CHANGE, for it to take at its next
    step."""

    change = " ".join(str(change or "").split())[:STEER_CHARS]
    if not change:
        raise SparkError("Say what the shift should do differently.")

    def add(spark: Spark) -> None:
        if spark.status != WORKING:
            raise SparkError(
                f"{spark.name} is not in a shift. To start one, use take_on."
            )
        spark.steers.append(change)

    spark = _edit(key, add)
    log(spark.id, "steered", change=change)
    return spark


def _take_steers(spark_id: str) -> list[str]:
    """The changes of course waiting for SPARK_ID's shift, taken."""

    taken: list[str] = []

    def take(spark: Spark) -> None:
        taken.extend(spark.steers)
        spark.steers = []

    # Looked at first, so a shift with none never writes the file.
    spark = find(spark_id)
    if spark is None or not spark.steers:
        return []
    with contextlib.suppress(SparkError):
        _edit(spark_id, take)
    return taken


def stop(key: str) -> Spark:
    """Stop SPARK's shift: the one running, at its next step, or the one
    waiting on an answer, now."""

    def change(spark: Spark) -> None:
        if spark.status == WAITING:
            began = float(spark.pending.get("began") or 0)
            spark.pending = {}
            spark.status = IDLE
            spark.reports.append(Report(
                at=time.time(), read=True, began=began, stopped=True,
                text="Called off while it waited for your approval.",
            ))
            for report in spark.reports:
                if report.approval:
                    report.read = True
            spark.last_run = time.time()
            spark.next_run = next_shift(spark, spark.last_run)
        elif spark.status == WORKING:
            spark.stop_asked = True
        else:
            raise SparkError(f"{spark.name} is not working on anything.")

    spark = _edit(key, change)
    # The step it is on stops too: a command it is running ends now.
    from . import tools as flash_tools  # deferred: avoids a module cycle

    flash_tools.stop_commands(commands_of(spark.id))
    shiftproc.stop_commands(spark.id)
    log(spark.id, "stopped")
    return spark


def _connector_changes(name: str) -> bool:
    """Whether NAME is a connected MCP server's tool that its server does
    not say only reads."""

    from . import connectors  # deferred: only a connector's call needs it

    found = connectors.find(name)
    return found is not None and not connectors.read_only(found[1])


def _call(
    name: str, args: dict, allowed: tuple[str, ...],
    steps: list[str], own: dict[str, Callable[[dict], str]],
) -> str:
    from . import tools as flash_tools  # deferred: avoids a module cycle

    # A spark's own tools too: hand_off, keep_notes and the rest.
    args = tidy_args(args)
    if name in own:
        return own[name](args)
    if name == "reason":
        return "(noted)"
    if name not in allowed:
        steps.append(f"{name}() (not allowed)")
        return f"Unknown tool: {name}. Available: {', '.join(allowed)}."
    return flash_tools.run_tool((name, args))


# --- Chat ----------------------------------------------------------------
#
# A spark can be talked to between shifts: in the web UI as a chat of its
# own on the main screen, in the terminal with /sparks chat. Either way it
# answers as itself, with what it knows, and ChatKit is what lets it
# learn from what it is told and change its own goal or schedule.

# The tools a spark has in a chat, beside its own: a sub-agent's, all of
# them, since the user is there to answer the ones that ask first.
def chat_tool_names() -> tuple[str, ...]:
    from . import tools as flash_tools  # deferred: avoids a module cycle

    return flash_tools.SPARK_TOOL_NAMES


def _until(when: float) -> str:
    minutes = int((when - time.time()) // 60)
    if minutes <= 0:
        return "any moment now"
    if minutes < 90:
        return f"in {minutes} minutes"
    if minutes < 2880:
        return f"in about {round(minutes / 60)} hours"
    return f"in about {round(minutes / 1440)} days"


def status_block(spark: Spark) -> str:
    """SPARK as it is right now, for it to know when it is talked to:
    what it is doing, when it last worked and next will, and what it is
    set up with."""

    if spark.status == WORKING:
        doing = "In the middle of a shift"
        if spark.activity:
            doing += f" ({spark.activity})"
        if spark.stop_asked:
            doing += "; the user asked it to stop at its next step"
    elif spark.waiting:
        detail = " ".join(str(spark.pending.get("detail", "")).split())
        doing = (
            "Stopped part way through a shift, waiting for the user to "
            f"approve a step: {spark.pending.get('label', 'a step')}"
            + (f" ({detail[:200]})" if detail else "")
            + ". You cannot approve it yourself: if they want it, they "
            f"press Approve in your window, or type /sparks approve "
            f"{spark.handle[1:].removesuffix('-spark')}."
        )
    elif spark.status == WAITING:
        doing = "About to carry on with a step the user just answered"
    elif spark.paused:
        doing = "Paused: no shifts run until the user resumes you"
    else:
        doing = "Idle, between shifts"

    lines = ["=== Your status right now ===", f"- {doing}."]
    if spark.last_run:
        last = next((r for r in reversed(spark.reports)), None)
        how = " and it failed" if last and last.failed else ""
        lines.append(
            f"- Last shift: {_since(spark.last_run)} "
            f"({timesense.when(spark.last_run)}){how}."
        )
    else:
        lines.append("- You have not run a shift yet.")
    if not spark.paused and not spark.waiting and spark.status != WORKING:
        if spark.asked:
            lines.append("- Next shift: right away.")
        elif on_call(spark):
            lines.append(
                "- You have no schedule: you are on call. You work when "
                "you are called on (the user's Run now, a hand-off from "
                "another spark, a job given you) and answer when you are "
                "@mentioned."
            )
        else:
            lines.append(
                f"- Next shift: {_until(spark.next_run)} "
                f"({timesense.when(spark.next_run)})."
            )
    lines.append(
        f"- Shifts so far: {spark.runs}. Reports the user has not read: "
        f"{spark.unread}."
    )
    notes = [item for item in spark.inbox if not item.get("reaction")]
    if notes:
        lines.append(
            f"- Handed to you by other sparks, for your next shift: "
            f"{len(notes)} note{'' if len(notes) == 1 else 's'}."
        )
    reactions = [item for item in spark.inbox if item.get("reaction")]
    if reactions:
        lines.append("- Reactions to what you said, since your last shift:")
        lines += [
            f"  {line}" for line in _reaction_lines(reactions).splitlines()
        ]
    lines.append(f"- You run on the model {model_of(spark) or '(none set)'}.")
    lines.append(presence.presence_line())
    mine = projects_of(spark)
    if len(mine) == 1:
        lines.append(f"- You work on the project {mine[0].name}.")
    elif mine:
        lines.append("- You work on the projects "
                     + ", ".join(p.name for p in mine[:-1])
                     + f" and {mine[-1].name}; {mine[0].name} is your "
                     "main one.")
    if spark.watch:
        lines.append(
            f"- A change in {spark.watch} starts a shift too."
        )
    return "\n".join(lines)


def chat_prompt(
    spark: Spark, host: str, model: str, date: str, project: bool = True,
) -> str:
    """The system prompt for talking with SPARK. PROJECT False leaves its
    project out, for a web chat that adds the project itself."""

    lessons = "\n".join(f"- {lesson}" for lesson in spark.lessons)
    reports = "\n\n".join(
        f"[{time.strftime('%a %d %b %H:%M', time.localtime(r.at))}] "
        f"{r.text}"
        for r in [r for r in spark.reports if not r.quiet][-5:]
    )
    body = CHAT_PROMPT.format(
        name=spark.name,
        handle=spark.handle,
        titled=_titled(spark),
        every=schedule_words(spark),
        goal=spark.goal,
        boundaries=lines_of(spark) or "(none beyond your usual care)",
        lessons=lessons or "(nothing yet)",
        notes=spark.notes or "(none yet)",
        reports=reports or "(none yet: you have not reported anything)",
    )
    parts = [
        get_model_system_prompt(host, model), body, status_block(spark),
        project_block(spark) if project else "", team_block(spark), date,
    ]
    return "\n\n".join(part for part in parts if part)


class ChatKit:
    """A spark's own tools in a chat, and what they changed.

    Changes are kept here while the answer is made, and written to the
    spark in one go by apply(), so a shift finishing meanwhile does not
    lose them or have its own undone.
    """

    schemas = [
        KEEP_NOTES_TOOL, HAND_OFF_TOOL, ASK_SPARK_TOOL, TAKE_ON_TOOL,
        MAKE_DOCUMENT_TOOL, REMIND_SELF_TOOL, GOOD_MORNING_TOOL,
        *PROPOSAL_TOOLS, *CHAT_TOOLS,
    ]

    def __init__(self, spark: Spark, chat: str = "") -> None:
        self.spark_id = spark.id
        # The web chat it is talking in, for a job's report to come back
        # to; "" in the terminal, where it goes to its reports.
        self.chat = chat
        self.notes = [spark.notes]
        self.first_notes = spark.notes
        self.lessons: list[str] = []
        self.changes: dict = {}
        self.tools: dict[str, Callable[[dict], str]] = {
            "keep_notes": _keeping_notes(self.notes),
            "remind_self": _reminding(spark),
            "good_morning": _good_morning(spark),
            "learn": self._learn,
            "set_goal": self._set_goal,
            "set_schedule": self._set_schedule,
            "hand_off": _handing_off(spark),
            "ask_spark": _asking(spark),
            "take_on": self._take_on,
            "steer_shift": self._steer_shift,
            "stop_shift": self._stop_shift,
            **_proposing(spark),
        }
        # The documents this answer writes, for whoever shows it.
        self.documents: list[dict] = []
        self.tools["make_document"] = _documenting(spark, self.documents)

    def _take_on(self, args: dict) -> str:
        try:
            take_on(self.spark_id, str(args.get("job", "")), self.chat)
        except SparkError as exc:
            return f"Error: {exc}"
        job = " ".join(str(args.get("job", "")).split())
        tool_line(f"TakeOn({job[:120]})")
        where = "in this chat" if self.chat else "in your reports"
        tool_result(f"A shift starts now; the report comes back {where}")
        return (
            f"(taken on: a shift starts now, and your report on it comes "
            f"back {where})"
        )

    def _steer_shift(self, args: dict) -> str:
        change = str(args.get("change", ""))
        try:
            steer(self.spark_id, change)
        except SparkError as exc:
            return f"Error: {exc}"
        tool_line(f"SteerShift({' '.join(change.split())[:120]})")
        tool_result("The shift takes it from its next step")
        return "(steered: your shift takes it from its next step)"

    def _stop_shift(self, args: dict) -> str:
        why = " ".join(str(args.get("why", "")).split())
        try:
            stop(self.spark_id)
        except SparkError as exc:
            return f"Error: {exc}"
        tool_line(f"StopShift({why[:120]})")
        tool_result("Stopped at its next step")
        return "(stopping: your shift ends at its next step)"

    def offer(self, tools: list[dict]) -> list[dict]:
        """Of TOOLS, the ones a spark may use here, and its own: the
        connected MCP servers' too."""

        from . import connectors  # deferred: only a chat's offer needs it

        names = chat_tool_names()
        return [
            t for t in tools if t["function"]["name"] in names
            or connectors.find(t["function"]["name"]) is not None
        ] + self.schemas

    def _learn(self, args: dict) -> str:
        lesson = " ".join(str(args.get("lesson", "")).split())
        if not lesson:
            return "Error: the lesson was empty."
        self.lessons.append(lesson[:LESSON_CHARS])
        tool_line(f"Learn({lesson})")
        tool_result("Kept: every later shift will follow it")
        return "(kept: every later shift will follow it)"

    def _set_goal(self, args: dict) -> str:
        goal = str(args.get("goal", "")).strip()[:GOAL_CHARS]
        if not goal:
            return "Error: the goal was empty."
        self.changes["goal"] = goal
        tool_line(f"SetGoal({goal})")
        return "(goal changed)"

    def _set_schedule(self, args: dict) -> str:
        try:
            every, at = parse_schedule(args.get("every", ""))
        except SparkError as exc:
            return f"Error: {exc}"
        self.changes["every"] = (every, at)
        words = schedule_words({"every": every, "at": at})
        tool_line(f"SetSchedule({words})")
        return f"(now {words})"

    def apply(self, add: Optional[Message] = None) -> Optional[Spark]:
        """Write what changed to the spark, with ADD put in its chat."""

        with _held():
            spark = find(self.spark_id)
            if spark is None:
                return None
            if add is not None:
                spark.chat.append(add)
                del spark.chat[:-MAX_CHAT]
                spark.replying = 0.0
                spark.reply_activity = ""
            if self.notes[0] != self.first_notes:
                spark.notes = self.notes[0][:NOTES_CHARS]
                spark.notes_at = time.time()
            for lesson in self.lessons:
                _add_lesson(spark, lesson)
            if "goal" in self.changes:
                spark.goal = self.changes["goal"]
            if "every" in self.changes:
                _schedule(spark, *self.changes["every"])
            _save(spark)
        _changed()
        return spark


# @scout, or @scout-spark, standing on its own: not the middle of an
# address (me@scout.com), nor the start of a path (@scout/notes.md).
_MENTION_RE = re.compile(r"(?<![\w@/.])@([a-z0-9][a-z0-9-]*)(?![\w./-])", re.I)

MENTIONED_PROMPT = """
=== You were mentioned ===
The user @mentioned you in a conversation they are having with {host}.
You are shown its latest part, then what they said to you. Answer that,
as yourself: the conversation is theirs and {host}'s, so do not answer
what was said to {host}, and do not speak for it.
""".strip()

# How much of a conversation a spark @mentioned into it is shown: the
# latest messages, each cut to a length, so a long chat costs a small
# model little.
HISTORY_MESSAGES = 12
HISTORY_CHARS = 1500

# What starts the note a conversation keeps when a spark answers in it.
CALLED = "[Spark called]"


def mention_spans(text: str) -> list[tuple[int, int, Optional[Spark]]]:
    """Where TEXT @mentions a spark, start and end, with the spark; None
    for an @everyone. A word after @ that names no spark is left out."""

    spans: list[tuple[int, int, Optional[Spark]]] = []
    for match in _MENTION_RE.finditer(text or ""):
        if match.group(1).lower() == EVERYONE:
            spans.append((match.start(), match.end(), None))
            continue
        spark = find(match.group(1))
        if spark is not None:
            spans.append((match.start(), match.end(), spark))
    return spans


def mentions_everyone(text: str) -> bool:
    """Whether TEXT says @everyone."""

    return any(
        m.group(1).lower() == EVERYONE
        for m in _MENTION_RE.finditer(text or "")
    )


def mentioned(
    text: str, everyone: bool = False, among: Optional[list] = None,
) -> list[Spark]:
    """The sparks TEXT @mentions, in the order it first names them. With
    EVERYONE, an @everyone in it calls on the rest of AMONG too (every
    spark, by default), after those it names, EVERYONE_MOST at most: the
    user's way to ask them all. A spark's own @everyone calls no one."""

    found: list[Spark] = []
    for match in _MENTION_RE.finditer(text or ""):
        if match.group(1).lower() == EVERYONE:
            continue
        spark = find(match.group(1))
        if spark is not None and all(s.id != spark.id for s in found):
            found.append(spark)
    if everyone and mentions_everyone(text):
        named = len(found)
        rest = all_sparks() if among is None else among
        found += [s for s in rest if all(f.id != s.id for f in found)]
        # Those named are always kept; the rest fill up to the most.
        found = found[:max(EVERYONE_MOST, named)]
    return found


def called_note(
    spark: Spark, text: str, used: list[str], shift: bool = False,
) -> str:
    """What a conversation keeps of a spark's answer in it: who was
    called, what it did, and what it said. Kept as a note, not as a
    reply, so whoever the chat is with sees it was not theirs. SHIFT:
    the report of a job the user gave it in this chat, done since."""

    if shift:
        return (
            f"{CALLED} {spark.name} ({spark.handle}), one of the user's "
            "sparks, finished the job the user gave it in this chat, in a "
            f"shift of its own. Its report:\n{text}"
        )
    tools = f", using {', '.join(dict.fromkeys(used))}" if used else ""
    return (
        f"{CALLED} The user @mentioned {spark.name} ({spark.handle}), one "
        f"of their sparks, in this chat. It answered{tools}:\n{text}"
    )


def _cut(text: str) -> str:
    text = " ".join(str(text or "").split())
    if len(text) > HISTORY_CHARS:
        text = text[:HISTORY_CHARS].rstrip() + " [...]"
    return text


def guest_view(messages: list[dict], host: str) -> str:
    """The conversation a spark was @mentioned into, as it is shown to
    it: the latest part, who said what, then what was said to it, and
    what any spark called before it answered.

    MESSAGES are the chat's, the user's message to it among them. What was
    said of the user's health is not for a spark.
    """

    from . import health

    messages = health.without(messages)

    asked_at = max(
        (i for i, m in enumerate(messages) if m.get("role") == "user"),
        default=len(messages),
    )
    asked = messages[asked_at]["content"] if asked_at < len(messages) else ""

    def line(message: dict) -> str:
        role, text = message.get("role"), message.get("content") or ""
        if not str(text).strip():
            return ""
        if role == "user":
            return f"User: {_cut(text)}"
        if role == "assistant":
            return f"{host}: {_cut(text)}"
        if role == "system" and str(text).startswith(CALLED):
            return f"({_cut(text[len(CALLED):])})"
        return ""  # tool results and the like: the work, not the talk

    before = [ln for ln in map(line, messages[:asked_at]) if ln]
    before = before[-HISTORY_MESSAGES:]
    after = [ln for ln in map(line, messages[asked_at + 1:]) if ln]
    parts = []
    if before:
        parts.append(
            f"=== The conversation so far: its latest {len(before)} "
            "messages ===\n" + "\n\n".join(before)
            + "\n=== End of the conversation so far ==="
        )
    parts.append(f"The user now says, to you:\n{asked}")
    if after:
        parts.append(
            "Already answered by others it named:\n" + "\n\n".join(after)
        )
    return "\n\n".join(parts)


def ask(key: str, text: str) -> Spark:
    """Put what the user said in SPARK's chat, and mark it answering.

    The answer is answer()'s to make. Refused while the last answer is
    still on its way, so the two never cross.
    """

    text = str(text or "").strip()[:MESSAGE_CHARS]
    if not text:
        raise SparkError("Say something first.")

    def change(spark: Spark) -> None:
        if spark.answering:
            raise SparkError(f"{spark.name} is still answering.")
        spark.chat.append(Message(at=time.time(), who="you", text=text))
        del spark.chat[:-MAX_CHAT]
        spark.replying = time.time()
        spark.reply_activity = "Thinking"

    return _edit(key, change)


def answer(spark_id: str, client=None) -> Optional[Message]:
    """SPARK_ID's answer to the chat so far, made now on this thread and
    put in its chat: the terminal's chat. None if the spark is gone."""

    from . import tools as flash_tools  # deferred: avoids a module cycle

    spark = find(spark_id)
    if spark is None:
        return None

    steps: list[str] = []
    kit = ChatKit(spark)
    host = flash_tools.OLLAMA_HOST or subagents.OLLAMA_HOST_DEFAULT
    try:
        if not model_of(spark):
            raise RuntimeError("no model is set, so it could not run")
        messages: list[dict] = [{
            "role": "system",
            "content": chat_prompt(
                spark, host, model_of(spark), timesense.now_block(),
            ),
        }] + [
            {
                "role": "user" if m.who == "you" else "assistant",
                # The user's say when they were said, for it to see the
                # gaps; its own are left as they were, so it writes none.
                "content": f"{timesense.stamp(m.at)} {m.text}"
                if m.who == "you" and m.at else m.text,
            }
            for m in spark.chat[-CHAT_CONTEXT:]
            if not m.failed
        ]
        if over_budget(spark):
            raise RuntimeError(out_of_budget(spark))
        text = _work(
            spark, messages, kit.tools, kit.schemas, steps,
            lambda doing: _set_activity(spark.id, doing, "reply_activity"),
            MAX_CHAT_ROUNDS, CHAT_LAST_WORD, client, audit_as="chat",
        )
        text = timesense.unstamp(text).strip()
        reply = Message(
            at=time.time(), who="spark",
            text=text or "(I have nothing to say to that.)", steps=steps,
        )
    except Exception as e:  # noqa: BLE001
        reply = Message(
            at=time.time(), who="spark", steps=steps, failed=True,
            text=f"I could not answer: {e.__class__.__name__}: {e}",
        )

    kit.apply(add=reply)
    return reply


def say(key: str, text: str, client=None) -> Optional[Message]:
    """Say TEXT to a spark and wait for its answer: the terminal's way."""

    return answer(ask(key, text).id, client)


# --- The keeper ----------------------------------------------------------
#
# Every Flash that is open runs a keeper, and so does `flash --sparks`,
# the one the operating system starts at login when sparks are always
# on (see flash/keepalive.py). Only one of them may run shifts, or two
# would run the same spark at once: whichever holds the lock on
# .keeper.lock does, and the rest keep trying for it, so when the one
# holding it quits, another carries on. The holder also writes
# .keeper.json every tick, which is how anyone can tell a keeper is
# running and whether it is the always-on one.
#
# Every keeper, holding the lock or not, watches the folder: a spark
# another process changed is news for this one's page too.

_keeper: Optional[threading.Thread] = None
_nudge = threading.Event()
_floor = None  # the open lock file, while this process holds it

HEARTBEAT = ".keeper.json"
LOCK = ".keeper.lock"

# A heartbeat older than this belongs to a keeper that is gone.
STALE_SECONDS = TICK_SECONDS * 4

# How many ticks apart an always-on keeper checks it is still wanted.
CHECK_EVERY_TICKS = 12


def due(now: Optional[float] = None) -> list[Spark]:
    now = time.time() if now is None else now
    # One whose model failed tries again on its schedule, unless the
    # user would rather say when.
    retrying = retry_shifts()
    return [
        s for s in all_sparks()
        if s.status != WORKING and not s.waiting
        and (s.asked or (
            s.status != WAITING and not s.paused and not on_call(s)
            and (retrying or not s.unavailable) and not s.waiting_on
            and s.next_run <= now
        ))
    ]


def run_now(key: str) -> Spark:
    """Put a spark's next shift ahead of its schedule.

    Asked for in its file, so the keeper doing the work hears of it
    whichever process that is.
    """

    def change(spark: Spark) -> None:
        if over_budget(spark):
            raise SparkError(
                f"{spark.name} has used its budget for {this_period(spark)}: "
                "raise it or switch it off first."
            )
        spark.asked = True
        # Run by hand: no longer frozen waiting for something.
        spark.waiting_on = []

    spark = _edit(key, change)
    wake()
    return spark


def wake() -> None:
    _nudge.set()


REFRESH = ".refresh.json"


def ask_refresh() -> None:
    """Have every spark's tools brought up to date: Flash's own tools and
    extensions read again, and the MCP servers refreshed. The caller has
    done it in its own process; this tells the keeper, which may be
    another process, to do the same before its next shift."""

    folder = sparks_dir()
    folder.mkdir(parents=True, exist_ok=True)
    temp = folder / ".refresh.tmp"
    temp.write_text(json.dumps({"pid": os.getpid(), "at": time.time()}),
                    encoding="utf-8")
    paths.replace(temp, folder / REFRESH)
    wake()


def _refresh_asked(seen: float) -> float:
    """Refresh this process's tools if another one has asked since SEEN;
    when it was last asked, for the next look."""

    try:
        asked = json.loads(
            (sparks_dir() / REFRESH).read_text(encoding="utf-8"))
        at = float(asked.get("at") or 0)
    except (OSError, ValueError, AttributeError, TypeError):
        return seen
    if at > seen and asked.get("pid") != os.getpid():
        from . import tools as flash_tools  # deferred: avoids a module cycle

        with contextlib.suppress(Exception):
            flash_tools.refresh_all()
    return max(at, seen)


def _take_floor() -> bool:
    """Whether this process holds the keeper's lock, taking it if free."""

    global _floor

    if _floor is not None:
        return True
    folder = sparks_dir()
    try:
        folder.mkdir(parents=True, exist_ok=True)
        handle = open(folder / LOCK, "a+b")  # held open while it holds
    except OSError:
        return False
    try:
        if os.name == "nt":
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return False
    _floor = handle
    return True


# Held while a beat is written, and while the floor is given up.
_beating = threading.Lock()


def _give_floor() -> None:
    global _floor

    # Under the beat's lock: a beat being written as the floor goes would
    # put the heartbeat back, and a keeper that stopped look as if it ran.
    with _beating:
        if _floor is None:
            return
        handle, _floor = _floor, None  # the beat stops with it
        with contextlib.suppress(OSError):
            (sparks_dir() / HEARTBEAT).unlink(missing_ok=True)
            handle.close()  # closing it lets the lock go


def _beat(always: bool) -> None:
    """Say a keeper is here for as long as this process holds the lock,
    on a thread of its own, since one shift can outlast many ticks."""

    beat = {
        "pid": os.getpid(), "always": always, "since": time.time(),
        **code_identity(),
    }
    held = _floor

    def keep_beating() -> None:
        while held is not None:
            with _beating:
                if _floor is not held:
                    return
                beat["beat"] = time.time()
                with contextlib.suppress(OSError):
                    temp = sparks_dir() / ".keeper.tmp"
                    temp.write_text(json.dumps(beat), encoding="utf-8")
                    paths.replace(temp, sparks_dir() / HEARTBEAT)
            time.sleep(TICK_SECONDS)

    threading.Thread(target=keep_beating, daemon=True).start()


def keeper() -> Optional[dict]:
    """The keeper running shifts now, if any: its pid, whether it is the
    always-on one, and since when."""

    try:
        beat = json.loads(
            (sparks_dir() / HEARTBEAT).read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        return None
    if not isinstance(beat, dict):
        return None
    if time.time() - float(beat.get("beat") or 0) > STALE_SECONDS:
        return None
    # Gone since its last beat: no keeper, though the beat looks fresh.
    if not alive(beat.get("pid")):
        return None
    return beat


def _alive_on_windows(pid: int) -> bool:
    """Windows' own answer: the process opened for a look, and whether it
    has an exit code yet. One that is there but not ours to open is
    running all the same."""

    import ctypes
    from ctypes import wintypes

    still_active, access_denied = 259, 5
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL,
                                     wintypes.DWORD)
    handle = kernel32.OpenProcess(0x1000, False, pid)  # limited query
    if not handle:
        return ctypes.get_last_error() == access_denied
    try:
        code = wintypes.DWORD()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return True
        return code.value == still_active
    finally:
        kernel32.CloseHandle(handle)


def alive(pid) -> bool:
    """Whether process PID is running."""

    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            return _alive_on_windows(pid)
        except (OSError, AttributeError, ValueError):
            return True  # it cannot tell: taken to be, as before
    try:
        os.kill(pid, 0)  # signal 0: asks, and sends nothing
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _signature() -> tuple:
    """What the folder holds, cheaply: enough to see that it changed."""

    try:
        kept = _spark_files() + [
            p for p in (_teams_path(), _hires_path()) if p.exists()
        ]
        return tuple(sorted(
            (p.name, p.stat().st_mtime_ns, p.stat().st_size) for p in kept
        ))
    except OSError:
        return ()


_watched: dict[str, tuple[str, dict]] = {}


def _snapshot(folder: str) -> dict:
    """Each file under FOLDER and when it last changed, up to a limit."""

    seen: dict = {}
    for root, dirs, files in os.walk(folder):
        dirs[:] = [
            d for d in dirs if d not in WATCH_SKIP and not d.startswith(".")
        ]
        for name in files:
            path = os.path.join(root, name)
            with contextlib.suppress(OSError):
                seen[path] = os.stat(path).st_mtime_ns
            if len(seen) >= WATCH_FILES:
                return seen
    return seen


def _changes(before: dict, now: dict, folder: str) -> list[str]:
    changed = [
        p for p in now.keys() | before.keys() if before.get(p) != now.get(p)
    ]
    return sorted(os.path.relpath(p, folder) for p in changed)


def watch_tick(now: Optional[float] = None) -> list[Spark]:
    """Start a shift of each spark whose watched folder changed. The
    first look at a folder only learns it. The sparks it started."""

    now = time.time() if now is None else now
    started = []
    for spark in all_sparks():
        if not spark.watch or not os.path.isdir(spark.watch):
            _watched.pop(spark.id, None)
            continue
        folder = spark.watch
        known = _watched.get(spark.id)
        if known is None or known[0] != folder:
            _watched[spark.id] = (folder, _snapshot(folder))
            continue
        if spark.paused or spark.status in (WORKING, WAITING) or spark.asked:
            continue
        if now - spark.last_run < WATCH_SETTLE_SECONDS:
            continue  # the changes wait, to be seen after it settles
        latest = _snapshot(folder)
        changed = _changes(known[1], latest, folder)
        if not changed:
            continue
        _watched[spark.id] = (folder, latest)
        shown = ", ".join(changed[:8])
        more = f", and {len(changed) - 8} more" if len(changed) > 8 else ""

        def ask(s: Spark, shown=shown, more=more) -> None:
            s.why = f"files changed in {folder}: {shown}{more}"
            s.asked = True

        started.append(_edit(spark.id, ask))
    return started


def _code_stamp() -> tuple:
    """Flash's own code as it is on disk now: every module's name, size
    and time, to tell an update by."""

    here = Path(__file__).resolve().parent
    stamp = []
    for path in sorted(here.rglob("*.py")):
        with contextlib.suppress(OSError):
            found = path.stat()
            stamp.append((str(path), found.st_size, found.st_mtime_ns))
    return tuple(stamp)


# The code this process runs: what it loaded at start.
_RUNNING_CODE = _code_stamp()


def _fingerprint(stamp: tuple) -> str:
    return hashlib.sha256(repr(stamp).encode("utf-8")).hexdigest()[:16]


def code_identity() -> dict:
    """Which Flash this process is: where its code is, and a short
    fingerprint of that code as it loaded it."""

    return {
        "code": str(Path(__file__).resolve().parent),
        "stamp": _fingerprint(_RUNNING_CODE),
    }


def disk_stamp() -> str:
    """The fingerprint of this Flash's code as it is on disk now, which
    a process started now would run."""

    return _fingerprint(_code_stamp())


def _recover_shift(spark: Spark) -> None:
    """Put back what an interrupted shift was asked, ahead of newer work."""

    request = spark.active_request
    taken = list(request.get("inbox") or [])
    spark.inbox = taken + spark.inbox
    why = str(request.get("why") or "")
    if why:
        spark.why = "\n".join(filter(None, (why, spark.why)))
    # Run again soon only when it had been given something to do.
    spark.asked = spark.asked or bool(why or taken)
    spark.active_request = {}
    spark.status = IDLE


def _keep(
    always: bool = False,
    prepare: Optional[Callable[[], None]] = None,
    announce: Optional[Callable[[Spark, Report], None]] = None,
    stop: Optional[threading.Event] = None,
    wanted: Optional[Callable[[], bool]] = None,
    renew: bool = False,
) -> bool:
    """The keeper's loop, until STOP is set or WANTED says no.

    ALWAYS marks the keeper started at login. PREPARE runs before each
    shift, to pick up settings changed since; ANNOUNCE hears each report
    worth telling someone about. WANTED is asked now and then, so a
    keeper whose login entry was taken away does not run on until
    logout. RENEW ends it, between shifts, once Flash's code on disk is
    not what it is running: True then, for it to start again on the new
    code. A keeper that runs from login would otherwise run every shift
    on the Flash it started with, whatever has been updated since.
    """

    seen = _signature()
    # Only a refresh asked for after this keeper started: one that
    # started since has read everything afresh already.
    refreshed = time.time()
    holding = False
    ticks = 0
    # The code seen at the last look: an update is acted on once it has
    # held still for a look, not while its files are still being written.
    looked = _RUNNING_CODE
    while stop is None or not stop.is_set():
        ticks += 1
        if wanted is not None and ticks % CHECK_EVERY_TICKS == 0:
            if not wanted():
                break
        if holding and ticks % CHECK_EVERY_TICKS == 0:
            with contextlib.suppress(OSError):
                renew_budgets()
        if renew and ticks % CHECK_EVERY_TICKS == 0:
            now_code = _code_stamp()
            if now_code != _RUNNING_CODE and now_code == looked:
                if holding:
                    _give_floor()
                return True
            looked = now_code
        if not holding and _take_floor():
            holding = True
            _beat(always)
            # A spark left working belongs to a keeper that quit mid-shift:
            # holding the lock, this one knows no other is running it, unless
            # its shift is a process of its own that is still going.
            for spark in all_sparks():
                if spark.status == WORKING and not shiftproc.running(spark.id):
                    _edit(spark.id, _recover_shift)
        if holding:
            refreshed = _refresh_asked(refreshed)
            if ticks % WATCH_EVERY_TICKS == 0:
                with contextlib.suppress(OSError):
                    watch_tick()
            with contextlib.suppress(OSError, SparkError):
                event_tick()
            # Flash's own timed reminders, fired once, by the holder.
            from . import timers

            with contextlib.suppress(OSError):
                timers.fire_due()
            # The sparks' own reminders: each said in its chat.
            with contextlib.suppress(OSError, SparkError):
                fire_reminders()
            # Good mornings, each once a day at its time.
            with contextlib.suppress(OSError, SparkError):
                fire_mornings()
            # A team's project passing a milestone: its lead tells the team.
            from . import milestones

            with contextlib.suppress(OSError, SparkError):
                milestones.tick()
            # Each team's morning brief, once a day as quiet hours end.
            from . import teambrief

            with contextlib.suppress(OSError, SparkError):
                teambrief.tick()
            # Tonight's dream, once a night while dreams are on: what the
            # day's ratings and corrections taught, as a few lessons.
            from . import dreams

            with contextlib.suppress(OSError):
                dreams.tick()
            # Flows: started by their triggers, each step handed on as the one
            # before it reports.
            from . import flows

            with contextlib.suppress(OSError, flows.FlowError, SparkError):
                flows.tick()
            _run_due(prepare, announce)

        now = _signature()
        if now != seen:
            seen = now
            _changed()

        _nudge.wait(TICK_SECONDS)
        _nudge.clear()
    if holding:
        _give_floor()
    return False


def _run_due(
    prepare: Optional[Callable[[], None]] = None,
    announce: Optional[Callable[[Spark, Report], None]] = None,
) -> None:
    """Start what is due, each shift as a process of its own (shiftproc.py),
    up to the most at once, and say what has ended since the last tick.

    With FLASH_SHIFT_PROCESSES=0, or where no process can be started, a
    shift runs on this thread, one after another, as it always did."""

    if not shiftproc.enabled() or _procs_failed >= PROCESS_FAILURES_TO_STOP:
        _announce_done(announce)
        for spark in due():
            if not shiftproc.running(spark.id):
                _safe_shift(spark.id, prepare, announce)
        return
    _announce_done(announce)
    for spark in due():
        if shiftproc.running(spark.id):
            continue
        if spark.id in _in_thread:
            # Its last shift's process ended without doing the shift: this
            # one runs here, as shifts did before they had processes, so
            # the job does not sit there waiting for a process that never
            # gets going.
            _in_thread.discard(spark.id)
            _safe_shift(spark.id, prepare, announce)
            continue
        if not shiftproc.room():
            break
        try:
            shiftproc.launch(spark.id)
        except OSError:
            _safe_shift(spark.id, prepare, announce)


# Shift processes that ended without filing a report while their spark
# still had the work waiting: after this many, this keeper runs every
# shift on its own thread, as it did before shifts had processes.
PROCESS_FAILURES_TO_STOP = 2
_procs_failed = 0
# The sparks whose next shift runs on the keeper's thread, once.
_in_thread: set[str] = set()


def _process_failed(spark: Spark, began: float) -> bool:
    """Whether SPARK's shift process, begun at BEGAN, ended without doing
    its shift: no report since, and the work it was started for still
    waiting. A shift that found nothing to do (its budget spent, or
    another already on it) leaves nothing waiting."""

    if any(r.at >= began - 1 for r in spark.reports):
        return False
    return spark.status != WORKING and not spark.waiting and bool(
        spark.asked or spark.why or spark.inbox)


def _announce_done(
    announce: Optional[Callable[[Spark, Report], None]] = None,
) -> None:
    """Tell of each shift process that has ended, whichever keeper
    started it."""

    global _procs_failed

    for spark_id, began in shiftproc.finished():
        spark = find(spark_id)
        if spark is None:
            continue
        if spark.status == WORKING:
            # It ended without filing its report: the spark is not
            # working on anything now, and what it was asked waits for
            # its next shift.
            with contextlib.suppress(OSError, SparkError):
                _edit(spark_id, _recover_shift)
            spark = find(spark_id) or spark
        if _process_failed(spark, began):
            # Started again as it was, it would end the same way every
            # tick, and the job would say it is starting soon for ever.
            _procs_failed += 1
            _in_thread.add(spark_id)
            log(spark_id, "shift_process_failed",
                output=shiftproc.log_tail(spark_id))
            continue
        report = spark.reports[-1] if spark.reports else None
        if announce and report and not report.quiet and report.at >= began - 1:
            announce(spark, report)


def _safe_shift(
    spark_id: str,
    prepare: Optional[Callable[[], None]] = None,
    announce: Optional[Callable[[Spark, Report], None]] = None,
) -> None:
    # A disk that fails mid-shift costs that shift, not the keeper: the
    # rest go on, and this one is tried again when it next comes due.
    with contextlib.suppress(OSError):
        if prepare is not None:
            prepare()
        report = shift(spark_id)
        spark = find(spark_id)
        if announce and report and spark and not report.quiet:
            announce(spark, report)


def start() -> None:
    """Start the keeper, once per process, beside the terminal or web UI."""

    global _keeper

    with _lock:
        if _keeper is not None and _keeper.is_alive():
            return
        _keeper = threading.Thread(target=_keep, daemon=True, name="sparks")
        _keeper.start()


def serve(
    prepare: Optional[Callable[[], None]] = None,
    announce: Optional[Callable[[Spark, Report], None]] = None,
    wanted: Optional[Callable[[], bool]] = None,
) -> bool:
    """Keep sparks working with nothing else open: `flash --sparks`.

    Runs until interrupted, or until WANTED says it is not any more.
    Started at login when sparks are always on, it waits its turn while
    an open Flash holds the lock. True when it ended because Flash was
    updated, to be started again on the new code.
    """

    try:
        return _keep(
            always=True, prepare=prepare, announce=announce, wanted=wanted,
            renew=True,
        )
    finally:
        _give_floor()
