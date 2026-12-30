"""The learning loop: what Flash carries from one session to the next.

Two halves. What was learned before goes into the system prompt: saved
memory, and the list of skills. And after enough work, a review runs
in the background over what just happened and writes down what is
worth keeping, as a new or corrected skill or a remembered fact, so
the next session starts out knowing it.

The review is a separate pass after the reply has gone out, never part
of the user's turn, and it only runs once there has been enough work
to learn from: SKILL_REVIEW_AFTER tool calls since the last one, or
MEMORY_REVIEW_EVERY messages.
"""

import os
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Optional

from . import context, loop, providers, skills, skilltrials
from .memory import list_memory
from .theme import capture_tool_output

DEFAULT_SKILL_REVIEW_AFTER = 10
DEFAULT_MEMORY_REVIEW_EVERY = 10

# Memory is sent on every turn, so only this much of it is. The newest
# entries win, and the model is told how many older ones it can still
# reach with recall.
MEMORY_PROMPT_CHARS = 2200

# How much of the conversation the review reads, from the end. A local
# model reads a prompt at around a hundred tokens a second, so the
# whole of a long session would keep it busy for minutes.
REVIEW_INPUT_CHARS = 12000

MAX_REVIEW_ROUNDS = 6

# The tools the review may call. No shell, no files, no forget: it
# works unattended, so it gets nothing it could do damage with.
REVIEW_TOOL_NAMES = ("skill_view", "skill_manage", "remember", "recall",
                     "update_user_model")

NOTHING = "Nothing to save."

MEMORY_GUIDE = """\
Memory is for facts about the user and their environment: who they \
are, how they like to work, project conventions, paths and settings \
that matter. Save a fact with remember, once, in one short line. Use \
recall first to check it is not already saved."""

SKILL_GUIDE = """\
A skill is the procedure for a class of task, done the way this user \
wants it: the steps in order, the commands that work, and the pitfalls \
that cost time, each with one clause of why. A future session should \
be able to follow it and get it right the first time.

Signals that call for a skill update, any one is enough:
- The user corrected your approach, format, tone, or length. Put the \
lesson in the skill for that kind of task.
- A non-obvious fix, workaround, or sequence of steps worked.
- A skill used in this conversation was wrong, missing a step, or out \
of date. Patch it.

How:
- Prefer patching an existing skill that covers the task over creating \
one. Call skill_view on it first and copy old_string from what it \
returns.
- Name a new skill for the kind of task, never for today's instance of \
it. If the name only fits today's task, do not create it.
- Fix a wrong line in place; do not append a correction under it.
- Write rules, not a story of this session: no dates, ticket numbers, \
or quotes.

Do not save:
- Failures from missing tools, packages, or credentials. The user can \
fix those; they are not rules.
- Claims that a tool or feature does not work.
- Attempts that never worked. If nothing worked, save nothing.
- One-off tasks that will not come up again.
- Skills marked as the user's own: you may not change those."""

REVIEW_SYSTEM_PROMPT = f"""\
=== Learning review ===
You are Flash, reviewing a conversation you just had, to learn from it. \
Nobody is watching this pass and it gets no reply, so do not address \
the user. Use the tools to save what is worth keeping, then answer with \
one short line saying what you saved, or exactly "{NOTHING}" if nothing \
was worth it. Saving nothing is right when the conversation was routine."""

# No example skill or fact anywhere in these prompts: a model shown one
# tends to save the example rather than what it learned.
SKILLS_TASK = "Review the conversation above and update the skill library."
MEMORY_TASK = "Review the conversation above and save anything worth " \
    "remembering about the user or their environment."
BOTH_TASK = "Review the conversation above: update the skill library, " \
    "and save anything worth remembering about the user or their " \
    "environment."

PROJECT_GUIDE = """\
This conversation was worked in a project. What it taught you about the \
project itself goes in the project's own memory: remember with project \
true. Worth keeping: the commands that build, test and run it and that \
worked; its conventions and layout; where things live; a mistake that \
cost time and what fixed it; a decision made and why. Keep facts about \
the user out of it (plain remember), and keep it current: one short \
line each, nothing the project's memory below already says."""

PROJECT_TASK = " And save what it taught you about this project in the " \
    "project's memory."

# Said by the user, a decision or a standing preference is worth keeping at
# once, not ten messages later: the next turn may already be in a new session.
import re as _re  # noqa: E402

DECIDED = _re.compile(
    r"\b(let'?s (go|stick) with|we'?ll (go with|use)|(i|we) "
    r"(decided|chose|picked|went with)|decided (to|on)|"
    r"from now on|going forward|always (use|do|write|keep|put|call|ask)|never "
    r"(use|do|write|put|call|again)|"
    r"don'?t ever|stop (doing|using|adding)|i (prefer|want you to|like it "
    r"when|hate it when)|"
    r"(use|call it|name it) .{1,40} instead|stick to|the rule is|make sure "
    r"(you|to) always)\b", _re.I)

DECISION_GUIDE = """The user just stated a decision or a standing preference. Keep it now, so it is never asked again: the decision as one short line that starts with "Decided:" and ends with the reason when they gave one, in the project's memory (remember with project true) when it is about the project, else in plain memory. If an older line says the opposite, correct that line instead of adding a second one. Save nothing for a choice that only held for this one task."""  # noqa: E501


def decided(text: str) -> bool:
    """Whether TEXT, the user's words, states a decision or a standing
    preference."""

    return bool(DECIDED.search(text or ""))


PROFILE_TASK = " Then, only if the conversation showed something lasting " \
    "about the user that the profile misses or gets wrong, update that " \
    "section of the profile."


def _setting(name: str, default: int) -> int:
    try:
        return max(0, int(os.getenv(name, str(default))))
    except ValueError:
        return default


def skill_review_after() -> int:
    """Tool calls between skill reviews; 0 turns them off."""

    return _setting("SKILL_REVIEW_AFTER", DEFAULT_SKILL_REVIEW_AFTER)


def memory_review_every() -> int:
    """Messages between memory reviews; 0 turns them off."""

    return _setting("MEMORY_REVIEW_EVERY", DEFAULT_MEMORY_REVIEW_EVERY)


# --- What goes into the system prompt ------------------------------------


def memory_block() -> str:
    """Saved memory for the system prompt, newest first to be cut."""

    entries = list_memory()

    if not entries:
        return ""

    kept: list[str] = []
    used = 0

    for entry in reversed(entries):
        line = f"- {entry}"
        if used + len(line) > MEMORY_PROMPT_CHARS:
            break
        kept.insert(0, line)
        used += len(line) + 1

    older = len(entries) - len(kept)
    note = (
        f"\n({older} older entries are not shown; recall searches them.)"
        if older else ""
    )

    return (
        "=== Memory ===\n"
        "Facts saved in past sessions. Use them without being asked.\n"
        + "\n".join(kept)
        + note
    )


_snapshot: Optional[str] = None


def prompt_block() -> str:
    """Memory and skills for the system prompt, as of session start.

    Frozen until refresh(): Ollama reuses its work on a prompt whose
    start has not changed, and a local model rereads a changed one at a
    hundred tokens a second. So what is saved during a session reaches
    the prompt in the next one, or after /clear.
    """

    global _snapshot

    from . import access, people

    if access.restricted():
        # Someone else on a Flash shared by a team: their own memory, read
        # now, and nothing of the owner's (their secrets' names, what the
        # dreams made of their chats). By voice, none of it: they have not
        # said yes to that.
        if people.by_voice() is not None or \
                not people.known(people.current() or ""):
            return skills.listing()
        from . import usermodel

        return "\n\n".join(part for part in (
            usermodel.prompt_block(), memory_block(), skills.listing())
            if part)

    if _snapshot is None:
        from . import vault  # the names of the user's secrets, never more

        try:
            secrets = vault.prompt_block()
        except Exception:  # noqa: BLE001
            secrets = ""
        from . import usermodel  # deferred: kept beside memory

        try:
            profile = usermodel.prompt_block()
        except Exception:  # noqa: BLE001
            profile = ""
        from . import dreams  # deferred: kept beside memory

        try:
            # What the nights' dreams learned, while they are on.
            dreamt = dreams.prompt_block()
        except Exception:  # noqa: BLE001
            dreamt = ""
        _snapshot = "\n\n".join(
            part for part in (profile, dreamt, memory_block(),
                              skills.listing(), secrets)
            if part
        )

    return _snapshot


def refresh() -> None:
    global _snapshot
    _snapshot = None


# --- The background review -----------------------------------------------


@dataclass
class Review:
    """One background pass, and what it did."""

    skills: bool
    memory: bool
    started: float = field(default_factory=time.time)
    # A review the user asked for by rating a reply: what they thought
    # of which reply, and why, if they said.
    rating: str = ""
    # The project the conversation was worked in ("" for none): what it
    # learned about the project goes in the project's own memory.
    project: str = ""
    # Whether it may rewrite the user profile (flash/usermodel.py), which
    # it does alongside memory while the setting is on.
    profile: bool = False
    # Started because the user stated a decision or a standing preference: kept
    # at once.
    decision: bool = False
    actions: list[str] = field(default_factory=list)
    reply: str = ""
    error: str = ""
    done: bool = False


@dataclass
class _State:
    tool_calls: int = 0
    turns: int = 0
    running: Optional[Review] = None
    finished: list[Review] = field(default_factory=list)
    cancel: threading.Event = field(default_factory=threading.Event)


_state = _State()
_lock = threading.Lock()

# ai.py swaps in its own, so the review asks for the same window.
chat_options: Callable[[], dict] = dict


def reset() -> None:
    """Start the counts over, as a new session does."""

    global _state
    cancel()
    with _lock:
        _state = _State()


def running() -> bool:
    with _lock:
        return _state.running is not None


def _task(review: Review) -> str:
    if review.rating:
        return review.rating
    if review.skills and review.memory:
        return BOTH_TASK
    return SKILLS_TASK if review.skills else MEMORY_TASK


RATED_GOOD = (
    "The user marked this reply of yours as a good one:\n\n{reply}\n{why}\n"
    "Work out what made it good for them (its approach, format, length, "
    "tone) and, only if that is a way of working worth repeating for a "
    "class of task, save it as a skill or a remembered preference. A "
    "reply that was simply right needs nothing saved."
)

RATED_BAD = (
    "The user marked this reply of yours as a bad one:\n\n{reply}\n{why}\n"
    "Work out what was wrong with it from the conversation and what they "
    "said, and save what to do differently next time: correct the skill "
    "that led to it, or save the preference it went against. Save "
    "nothing you would have to guess at."
)

RATED_REPLY_CHARS = 3000


def rated(
    messages: list[dict],
    reply: str,
    good: bool,
    why: str = "",
    *,
    host: str,
    model: str,
    start: Callable[..., Any] = threading.Thread,
) -> Optional[Review]:
    """The user rated REPLY, in the conversation MESSAGES: a review now,
    of that, on a thread of its own. Not counted against the reviews
    after turns, and run even while one of those is."""

    from . import access, people

    if access.restricted():
        # What they rate is in a chat of their own: nothing of it goes to
        # the skills, which are everyone's, or to the owner's dreams.
        return None
    try:
        skilltrials.rated(reply, good)
    except OSError:
        pass
    from . import dreams  # deferred: kept beside memory

    try:
        # Kept for tonight's dream too, while dreams are on.
        dreams.noted_rating(messages, reply, good, why)
    except OSError:
        pass
    if not model:
        return None
    reply = str(reply or "").strip()
    if len(reply) > RATED_REPLY_CHARS:
        reply = reply[:RATED_REPLY_CHARS] + "\n(cut)"
    why = " ".join(str(why or "").split())
    task = (RATED_GOOD if good else RATED_BAD).format(
        reply="\n".join(f"> {line}" for line in reply.splitlines()),
        why=f"\nWhy, in their words: {why}\n" if why else "")
    review = Review(skills=True, memory=True, rating=task)
    worker = start(
        target=people.bound(_run),
        args=(review, [dict(m) for m in messages], host, model),
        daemon=True,
    )
    worker.start()
    return review


def review_messages(review: Review, messages: list[dict]) -> list[dict]:
    """What the review model is sent."""

    guides = [REVIEW_SYSTEM_PROMPT]
    if review.skills:
        guides.append(SKILL_GUIDE)
        guides.append(
            skills.listing() or "=== Skills ===\nNo skills saved yet."
        )
    if review.decision:
        guides.append(DECISION_GUIDE)
    if review.memory:
        guides.append(MEMORY_GUIDE)
        guides.append(memory_block() or "=== Memory ===\nNothing saved yet.")
    if review.profile:
        from . import usermodel  # deferred: kept beside memory

        guides.append(usermodel.GUIDE)
        guides.append(usermodel.review_block())
    if review.memory and review.project:
        from . import memory  # deferred: memory imports nothing of ours

        guides.append(PROJECT_GUIDE)
        try:
            kept = memory.list_memory(memory.project_path(review.project))
        except ValueError:
            kept = []
        guides.append("=== The project's memory ===\n" + (
            "\n".join(f"- {entry}" for entry in kept[-60:])
            or "Nothing saved yet."))

    conversation = context.transcript(messages)
    if len(conversation) > REVIEW_INPUT_CHARS:
        conversation = (
            "(earlier conversation cut)\n"
            + conversation[-REVIEW_INPUT_CHARS:]
        )

    return [
        {"role": "system", "content": "\n\n".join(guides)},
        {
            "role": "user",
            "content": (
                "=== Conversation ===\n"
                f"{conversation}\n"
                "=== End of conversation ===\n\n"
                f"{_task(review)}"
                + (PROJECT_TASK if review.memory and review.project
                   else "")
                + (PROFILE_TASK if review.profile else "")
                + (" First of all, keep the decision or preference the user "
                   "just stated." if review.decision else "")
            ),
        },
    ]


def _schemas(names: tuple[str, ...]) -> list[dict[str, Any]]:
    from . import tools as flash_tools  # deferred: avoids a module cycle

    return [t for t in flash_tools.tools if t["function"]["name"] in names]


def _allowed(review: Review) -> tuple[str, ...]:
    names = []
    if review.skills:
        names += ["skill_view", "skill_manage"]
    if review.memory:
        names += ["remember", "recall"]
    if review.profile:
        names += ["update_user_model"]
    return tuple(names)


def _call(review: Review, name: str, args: dict) -> str:
    """Run one of the review's tools, keeping a note of what changed."""

    from . import tools as flash_tools  # deferred: avoids a module cycle

    if name not in _allowed(review):
        return f"Unknown tool: {name}."

    if name == "skill_manage":
        args.pop("managed_only", None)
        result = flash_tools.skill_manage_tool(**args, managed_only=True)
    else:
        result = flash_tools.run_tool((name, args))

    succeeded = (
        (name == "skill_manage" and not result.startswith("Error"))
        or (name == "remember" and result.startswith("Remembered"))
        or (name == "update_user_model"
            and result.startswith(("Updated", "Cleared")))
    )
    if succeeded:
        review.actions.append(result)

    return result


def _stream(client, model: str, messages: list, tools: list) -> Any:
    """One chat call, streamed so a cancel can cut it off between chunks.

    Closing a stream is what tells Ollama to stop, which matters on a
    machine that can only run one generation at a time: the user's own
    turn would otherwise wait behind this one.
    """

    content = []
    calls: list = []

    for chunk in client.chat(
        model=model,
        messages=messages,
        tools=tools,
        options=chat_options(),
        stream=True,
    ):
        if _state.cancel.is_set():
            raise InterruptedError("review cancelled")
        message = getattr(chunk, "message", None)
        content.append(getattr(message, "content", "") or "")
        calls.extend(getattr(message, "tool_calls", None) or [])

    return "".join(content), calls


def _run(review: Review, messages: list[dict], host: str, model: str):
    from . import memory  # deferred: memory imports nothing of ours

    # remember with project true reaches the project's memory.
    with memory.in_project(review.project):
        _review(review, messages, host, model)


def _review(review: Review, messages: list[dict], host: str, model: str):
    try:
        client = providers.client(host)
        tools = _schemas(_allowed(review))
        chat = review_messages(review, messages)

        def ask(convo: list, with_tools: bool) -> loop.Reply:
            reply, calls = _stream(client, model, convo,
                                   tools if with_tools else None)
            return loop.Reply(content=reply, calls=[
                (call.function.name, dict(call.function.arguments or {}))
                for call in calls
            ])

        def call(name: str, args: dict) -> str:
            try:
                return _call(review, name, args)
            except TypeError as exc:
                return f"Error: {exc}"

        # Tool output goes to a sink, never the terminal: this thread
        # would otherwise print into the middle of the user's prompt.
        # The main loop's rules (loop.py), less the code checks: a
        # review only writes skills and memories.
        with capture_tool_output(lambda *_event: None):
            done = loop.run(chat, ask=ask, call=call,
                            rounds=MAX_REVIEW_ROUNDS, check_code=False)
        reply = done.reply.content

        review.reply = reply.strip()
    except InterruptedError:
        review.error = "cancelled"
    except Exception as exc:  # noqa: BLE001
        review.error = f"{exc.__class__.__name__}: {exc}"
    finally:
        review.done = True
        with _lock:
            if _state.running is review:
                _state.running = None
            if review.error == "cancelled" and not review.actions:
                # Nothing was learned, so the work it was reviewing is
                # still owed a review, and the counts carry on from it.
                if review.skills:
                    _state.tool_calls += skill_review_after()
                if review.memory:
                    _state.turns += memory_review_every()
            else:
                _state.finished.append(review)


def after_turn(
    messages: list[dict],
    tool_calls: int,
    *,
    host: str,
    model: str,
    start: Callable[..., Any] = threading.Thread,
    project: Optional[str] = None,
) -> Optional[Review]:
    """Count a finished turn, and start a review if one is due. PROJECT:
    the project it was worked in, the current one by default."""

    if project is None:
        from . import memory  # deferred: memory imports nothing of ours

        project = memory.current_project()

    from . import access, people

    if access.restricted():
        # Skills are everyone's and a review writes them from what was said,
        # so nothing is learned from anyone's chats but the owner's. What
        # they ask to be remembered goes to their own memory as they ask.
        return None

    from . import health

    if health.in_messages(messages):
        # Nothing about the user's health is learned from what they asked.
        return None

    try:
        # The skills it used: scored, judged, rewritten if they keep
        # going badly. Never at the cost of the turn.
        skilltrials.after_turn(messages, host=host, model=model, start=start)
    except Exception:  # noqa: BLE001, S110  # nosec B110
        pass

    skill_every = skill_review_after()
    memory_every = memory_review_every()

    with _lock:
        _state.tool_calls += tool_calls
        _state.turns += 1

        if _state.running is not None or not model:
            return None

        due_skills = bool(skill_every) and _state.tool_calls >= skill_every
        due_memory = bool(memory_every) and _state.turns >= memory_every
        asked = next((m.get("content") for m in reversed(messages)
                      if m.get("role") == "user"
                      and isinstance(m.get("content"), str)), "")
        due_decision = bool(memory_every) and decided(asked)
        due_memory = due_memory or due_decision

        if not (due_skills or due_memory):
            return None

        if due_skills:
            _state.tool_calls = 0
        if due_memory:
            _state.turns = 0

        # Work in a project is worth learning from for the project, too,
        # whenever enough of it was done for a review.
        from . import usermodel  # deferred: kept beside memory

        review = Review(skills=due_skills,
                        memory=due_memory or bool(project),
                        project=project or "",
                        profile=due_memory and usermodel.enabled(),
                        decision=due_decision)
        _state.running = review
        _state.cancel.clear()

    worker = start(
        target=people.bound(_run),
        args=(review, [dict(m) for m in messages], host, model),
        daemon=True,
    )
    worker.start()
    return review


def cancel() -> None:
    """Stop a running review, so the user's next turn is not kept
    waiting behind it. It is owed again after the next turn. A dream in
    progress stops too, and tries again once they have been quiet."""

    _state.cancel.set()
    from . import dreams  # deferred: kept beside memory

    dreams.cancel()


def news() -> list[str]:
    """What finished reviews learned, once each, for the user to see."""

    with _lock:
        finished, _state.finished = _state.finished, []

    lines = skilltrials.news()
    for review in finished:
        if review.actions:
            lines.extend(review.actions)
        elif review.error:
            lines.append(f"Learning review failed: {review.error}")

    return lines
