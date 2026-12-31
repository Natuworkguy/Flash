"""Model providers that extensions add.

Flash talks to Ollama. An extension can add a provider for models that
live somewhere else, another local server or a hosted API, and those
models are used like any other: picked with /model, run by sparks and
sub-agents, shown in the web UI's model menu. A provider's models are
named @provider/model, which no Ollama model can be called, so a name
alone says where it goes.

A provider is a program. Flash runs it with one JSON request on stdin
and reads JSON back from stdout:

    {"action": "models"}
        -> {"models": [{"name": "big-model", "capabilities": ["completion",
            "tools", "vision"], "context": 400000}]}

    {"action": "chat", "model": "big-model", "messages": [...],
     "tools": [...], "options": {...}, "think": true, "stream": false}
        -> {"message": {"role": "assistant", "content": "...",
            "thinking": "...", "tool_calls": [{"function": {"name": "...",
            "arguments": {...}}}]}, "prompt_eval_count": 120,
            "eval_count": 40}

Messages and tools are Ollama's shapes, images in base64. A chat may be
answered in pieces instead, one JSON object a line, each with part of
the message, the last with "done": true; Flash shows them as they
arrive where it can. {"error": "..."} on stdout, or a non-zero exit,
is a failure, shown to the user as Ollama's own errors are.

Flash has two providers of its own: llama.cpp, once a llama-server's
address is set (llamacpp.py), which answers in the same protocol over
HTTP rather than from a program, and on a Mac, Apple's own models
(apple_models.py). An extension that calls its provider llamacpp or
apple takes its place.
"""

from __future__ import annotations

import base64
import itertools
import json
import os
import re
import subprocess  # nosec B404 -- running the extension's program
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Optional

import ollama
from ollama import ChatResponse, ListResponse, ResponseError, ShowResponse

from . import apple_models, extensions, llamacpp, onyx3

PREFIX = "@"

# How long a provider's list of models is trusted before it is asked
# again: the model menu asks often, and a provider may be slow to say.
MODELS_SECONDS = 60
MODELS_TIMEOUT = 20

# What a provider model is assumed to do when its listing does not say.
DEFAULT_CAPABILITIES = ["completion", "tools"]


def routed(model: Any) -> bool:
    """Whether MODEL belongs to a provider rather than Ollama."""

    return str(model or "").startswith(PREFIX)


def split(model: str) -> tuple[str, str]:
    """@provider/model as (provider, model), on the account it runs on
    (modelaccounts.py). ResponseError if it is not shaped like one, or
    names a model its account does not have."""

    from . import modelaccounts  # deferred: it reads this module

    model = str(model)
    if model.partition("/")[2]:
        provider, name = modelaccounts.route(model)
        if provider:
            return provider, name
    provider, slash, name = model[len(PREFIX):].partition("/")
    if not provider or not slash or not name:
        raise ResponseError(
            f"{model!r} is not a provider model: name one as "
            "@provider/model", 400,
        )
    return provider.lower(), name


def name_of(provider: str, model: str) -> str:
    return f"{PREFIX}{provider}/{model}"


def _listed_as(provider: str) -> str:
    """What stands before the slash where PROVIDER's models are listed:
    its name, or the account by its label when that is not the default
    one of its service (modelaccounts.py)."""

    from . import modelaccounts  # deferred: it reads this module

    return modelaccounts.listed_as(provider)


def _all() -> list:
    """Every provider, as (extension, provider): the extensions', then
    Flash's own, llama.cpp, while its server's address is set. Its
    extension is None."""

    found = [(e, f) for e, f in extensions.providers()
             if f.name != onyx3.NAME]
    if llamacpp.url() and not any(f.name == llamacpp.NAME for _, f in found):
        found.append((None, extensions.Provider(
            llamacpp.NAME, llamacpp.LABEL, [], llamacpp.CHAT_TIMEOUT)))
    if onyx3.url():
        found.append((None, extensions.Provider(
            onyx3.NAME, onyx3.LABEL, [], onyx3.CHAT_TIMEOUT)))
    # Apple's own models, on a Mac that has them (apple_models.py). Never
    # in the way of a chat on another model, whatever goes wrong there.
    try:
        apple = apple_models.offered()
    except Exception:  # noqa: BLE001
        apple = False
    if apple and not any(
            f.name == apple_models.NAME for _, f in found):
        found.append((None, extensions.Provider(
            apple_models.NAME, apple_models.LABEL, [],
            apple_models.CHAT_TIMEOUT)))
    return found


def _find(provider: str):
    # A long-running spark keeper may predate an extension installed by
    # another Flash process. Recheck disk before reporting it missing.
    for refresh in (False, True):
        if refresh:
            extensions.reload()
        for extension, found in _all():
            if found.name == provider:
                return extension, found
    raise ResponseError(
        f"No provider called @{provider}. /extension lists what is "
        "installed.", 404,
    )


# Running the program ----------------------------------------------------


def _plain(value: Any) -> Any:
    """VALUE as plain JSON: ollama's typed messages and tool calls are
    pydantic models, and images may be paths or bytes."""

    if hasattr(value, "model_dump"):
        value = value.model_dump(exclude_none=True)
    if isinstance(value, dict):
        return {
            key: (_images(item) if key == "images" else _plain(item))
            for key, item in value.items() if item is not None
        }
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    if isinstance(value, bytes):
        return base64.b64encode(value).decode("ascii")
    return value


# What Flash keeps on a message for itself: which turn of a chat it
# began, so an edit can find it, and which of its pictures is a paired
# device's screen, for that one message only (asked_on).
OWN_KEYS = ("turn", "screen")


def _own(message: Any) -> Any:
    """A message without what Flash keeps on it for itself (OWN_KEYS)."""

    if isinstance(message, dict) and any(k in message for k in OWN_KEYS):
        return {k: v for k, v in message.items() if k not in OWN_KEYS}
    return message


def _images(images: Any) -> list[str]:
    """Every image as base64, the way Ollama sends them."""

    found = []
    for image in images or []:
        if hasattr(image, "value"):
            image = image.value
        if isinstance(image, bytes):
            found.append(base64.b64encode(image).decode("ascii"))
            continue
        text = str(image)
        path = Path(text)
        try:
            is_file = len(text) < 4096 and path.is_file()
        except OSError:
            is_file = False
        found.append(
            base64.b64encode(path.read_bytes()).decode("ascii")
            if is_file else text
        )
    return found


def _lines(extension, provider, request: dict) -> Iterator[dict]:
    """Run PROVIDER with REQUEST, and give back each JSON object it
    prints, as it prints it. A program that prints one document over
    several lines is read whole at the end. Flash's own provider (no
    EXTENSION) answers over HTTP instead."""

    from . import people

    if extension is not None and people.own_folder_only():
        raise ResponseError("This account is limited to its own folder. "
                            "Choose a built-in model server.", 403)
    if extension is None:
        answers = (apple_models.lines if provider.name == apple_models.NAME
                   else onyx3.lines if provider.name == onyx3.NAME
                   else llamacpp.lines)
        for found in answers(request, timeout=provider.timeout):
            _check(found, provider)
            yield found
        return
    from . import tools  # deferred: tools imports half of Flash

    try:
        # In a process group of its own, the turn's: Stop ends it and all
        # it started at once, mid-answer.
        process = subprocess.Popen(  # nosec B603
            extensions.argv(extension, provider.run),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=extensions.environment(extension),
            **tools.own_group(),
        )
    except OSError as exc:
        raise ResponseError(
            f"Could not start the @{provider.name} provider: {exc}", 500,
        ) from None
    with tools.owned_process(process):
        yield from _read_lines(process, provider, request)


def _read_lines(process: subprocess.Popen, provider,
                request: dict) -> Iterator[dict]:
    """What _lines gives: PROCESS's answer, a JSON object at a time."""

    timer = threading.Timer(provider.timeout, _kill_group, args=(process,))
    timer.daemon = True
    timer.start()
    errors: list[str] = []
    reader = threading.Thread(
        target=lambda: errors.append(process.stderr.read()), daemon=True,
    )
    reader.start()
    rest: list[str] = []
    try:
        try:
            process.stdin.write(json.dumps(request))
            process.stdin.close()
        except OSError:
            pass
        for line in process.stdout:
            if not line.strip():
                continue
            try:
                found = json.loads(line)
            except ValueError:
                rest.append(line)
                continue
            if isinstance(found, dict):
                _check(found, provider)
                yield found
        if rest:
            try:
                found = json.loads("".join(rest))
            except ValueError:
                found = None
            if not isinstance(found, dict):
                raise ResponseError(
                    f"The @{provider.name} provider did not answer in JSON.",
                    502,
                )
            _check(found, provider)
            yield found
        code = process.wait()
        reader.join(timeout=1)
        if code:
            said = _what_failed("".join(errors))
            raise ResponseError(
                f"The @{provider.name} provider failed (exit {code})"
                + (f": {said}" if said else
                   " after its timeout" if not timer.is_alive() else ""),
                502,
            )
    finally:
        timer.cancel()
        if process.poll() is None:
            _kill_group(process)
            process.wait()


def _kill_group(process: subprocess.Popen) -> None:
    """End PROCESS, and on a Mac or Linux what it started too."""

    if os.name != "nt":
        import signal

        try:
            os.killpg(process.pid, signal.SIGKILL)
            return
        except (ProcessLookupError, PermissionError):
            pass
    process.kill()


def _what_failed(stderr: str) -> str:
    """What a provider's program printed as it failed, said usefully: a
    Python traceback's first line ("Traceback (most recent call last):")
    says nothing, its last says what went wrong."""

    text = stderr.strip()
    if "Traceback (most recent call last):" not in text:
        return text
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return lines[-1] if lines else text


def _check(found: dict, provider) -> None:
    if found.get("error"):
        raise ResponseError(
            f"@{provider.name}: {found['error']}",
            int(found.get("status") or 502)
            if str(found.get("status") or "").isdigit() else 502,
        )


# What it offers ---------------------------------------------------------

_models: dict[str, tuple[float, list[dict]]] = {}
_models_lock = threading.Lock()
_asking: set = set()
# Why each provider's last listing failed, while it has: for the menu.
_failed: dict[str, str] = {}
MODELS_FILE = "provider-models.json"
# How long a listing waits for a provider asked for its models the first time.
FIRST_WAIT = 1.5


def _ask_models(provider: str) -> list[dict]:
    """PROVIDER's models, asked now: [] when it cannot say."""

    try:
        extension, found = _find(provider)
    except ResponseError as exc:
        _failed[provider] = str(getattr(exc, "error", "") or exc)
        return []
    asked = type(found)(
        found.name, found.description, found.run,
        min(found.timeout, MODELS_TIMEOUT),
    )
    listed: list[dict] = []
    try:
        for answer in _lines(extension, asked, {"action": "models"}):
            for entry in answer.get("models") or []:
                if isinstance(entry, str):
                    entry = {"name": entry}
                if isinstance(entry, dict) and entry.get("name"):
                    listed.append(entry)
    except ResponseError as exc:
        _failed[provider] = str(getattr(exc, "error", "") or exc)
        return []
    _failed.pop(provider, None)
    return listed


def _saved_models() -> dict:
    """The last lists, kept on disk, so the menu has them at once after a
    restart."""

    from . import workspace

    data = workspace._read(MODELS_FILE, {})  # pylint: disable=W0212
    return data if isinstance(data, dict) else {}


def _refresh(provider: str) -> list[dict]:
    listed = _ask_models(provider)
    with _models_lock:
        if not listed and provider != onyx3.NAME:
            # A listing that failed (a slow start, a hiccup) never wipes
            # the models it gave before: they stay, and are asked again
            # when they are next due.
            listed = (_models.get(provider) or (0, []))[1] or (
                _saved_models().get(provider) or [])
        _models[provider] = (time.monotonic(), listed)
        _asking.discard(provider)
    if listed or provider == onyx3.NAME:
        from . import workspace

        with _models_lock:
            saved = _saved_models()
            saved[provider] = listed
            workspace._write(MODELS_FILE, saved)  # pylint: disable=W0212
    return listed


def provider_models(provider: str, wait: bool = True) -> list[dict]:
    """PROVIDER's models, each {"name", "capabilities", "context"}. What
    was last heard comes back at once, even if it is old (from disk after a
    restart), and an old list is asked again in the background: a slow
    extension never holds up the model menu. Only the very first time,
    with nothing kept anywhere, is it waited for (unless WAIT is false)."""

    now = time.monotonic()
    with _models_lock:
        kept = _models.get(provider)
        if kept is None:
            disk = _saved_models().get(provider)
            if disk:
                # known, but old: shown, and asked again
                kept = (0.0, disk)
                _models[provider] = kept
        fresh = kept is not None and now - kept[0] < MODELS_SECONDS
        asking = provider in _asking
        if kept is not None and not fresh and not asking:
            _asking.add(provider)
    if kept is not None:
        if not fresh and not asking:
            threading.Thread(target=_refresh, args=(provider,),
                             daemon=True).start()
        return kept[1]
    if not wait:
        with _models_lock:
            if provider not in _asking:
                _asking.add(provider)
                threading.Thread(target=_refresh, args=(provider,),
                                 daemon=True).start()
        return []
    with _models_lock:
        _asking.add(provider)
    return _refresh(provider)


def forget_models() -> None:
    with _models_lock:
        _models.clear()
        _failed.clear()


def refresh_models(provider: str) -> list[dict]:
    """PROVIDER's models, asked again now: after its address changes."""

    with _models_lock:
        _asking.add(provider)
    return _refresh(provider)


def every_model() -> list[str]:
    """Every provider model, by its full @provider/model name. Never
    waits: a provider asked for the first time is asked in the
    background, and loading() says so meanwhile."""

    from . import people

    found = [f for ext, f in _all()
             if ext is None or not people.own_folder_only()]
    lists = {f.name: provider_models(f.name, wait=False) for f in found}
    # One asked for the first time gets a moment to answer (all of them
    # at once), then the list goes without it.
    end = time.monotonic() + FIRST_WAIT
    while time.monotonic() < end and any(
            not lists[f.name] and f.name in _asking for f in found):
        time.sleep(0.05)
        for f in found:
            if not lists[f.name] and f.name not in _asking:
                lists[f.name] = provider_models(f.name, wait=False)
    return [name_of(_listed_as(f.name),
                    str(e["name"])) for f in found for e in lists[f.name]]


def completion_models(names: list[str]) -> set[str]:
    """Which named models are actually listed by a chat provider.

    A dual-role extension can declare the same name as a chat model and
    as a System One model. A decision-only entry (or one absent from the
    provider catalogue) must not be made a chat model by assumption.
    """
    if not names:
        return set()
    from . import people

    available = {f.name for ext, f in _all()
                 if ext is None or not people.own_folder_only()}
    from . import modelaccounts

    wanted: dict[str, set[str]] = {}
    for full in names:
        if routed(full):
            provider, _, model = modelaccounts.plain(full)[1:].partition("/")
            if provider in available and model:
                wanted.setdefault(provider, set()).add(model)
    result = set()
    for provider, models in wanted.items():
        for entry in provider_models(provider):
            name = str(entry.get("name", ""))
            if name not in models:
                continue
            capabilities = entry.get("capabilities") or DEFAULT_CAPABILITIES
            if isinstance(capabilities, list) and "completion" in capabilities:
                result.add(name_of(_listed_as(provider), name))
    return result


def notes() -> dict[str, dict]:
    """What the model menu shows beside a provider's model, from what it
    last listed: the system it only runs on ("platform": "macos", tagged
    so), whether it can answer here now, and if not, why. Never waits."""

    found: dict[str, dict] = {}
    with _models_lock:
        kept = {name: listed for name, (_, listed) in _models.items()}
    for provider, listed in kept.items():
        shown = _listed_as(provider)
        for entry in listed:
            note = {k: entry[k] for k in ("platform", "available", "why",
                                          "label") if k in entry}
            if note:
                found[name_of(shown, str(entry.get("name")))] = note
    return found


def declared_accounts() -> dict[str, dict]:
    """Each provider that says which account of a service it reaches, by
    its name: {"group", "label", "detail"}."""

    try:
        found = extensions.providers()
    except Exception:  # noqa: BLE001  (a broken extension lists nothing)
        return {}
    return {f.name: dict(f.account) for _, f in found
            if getattr(f, "account", None)}


def accounts() -> dict[str, dict]:
    """The accounts, by what stands before the slash in the names of
    their models as they are listed. Pickers show a group's accounts as
    one, with the account as a badge, and send back the name they were
    given: that is what says which account was picked."""

    from . import modelaccounts  # deferred: it reads this module

    return modelaccounts.for_pickers()


def problems() -> dict[str, str]:
    """Why a provider's models could not be listed, by its name, for each
    whose last try failed: the menu says so beside its models, or in
    their place."""

    return {_listed_as(name): why for name, why in _failed.items()}


def loading() -> list[dict]:
    """The providers being asked for their models right now: each with
    whether it has never answered yet (first) or is only being checked
    again over a list already shown."""

    with _models_lock:
        asking = [(name, not (_models.get(name) or (0, []))[1])
                  for name in sorted(_asking)]
    return [{"provider": _listed_as(name), "first": first}
            for name, first in asking]


def _same_name(provider: str, name: str) -> str:
    """NAME as it compares: no case, a version's dot as a dash, and without
    the provider's own name in front (claude-opus-5-5 is opus-5.5)."""

    n = re.sub(r"(?<=\d)\.(?=\d)", "-", str(name).strip().lower())
    for lead in (provider.lower() + "-", provider.lower() + "/"):
        if n.startswith(lead):
            n = n[len(lead):]
    return n


def _entry(model: str) -> dict:
    """What MODEL's provider listed for it. Found however its version is
    written (opus-5.5, opus-5-5, claude-opus-5-5): a model picked by
    another spelling than the list's is still the same model, with what
    it can do, not a bare one that seems unable to see."""

    provider, name = split(model)
    listed = provider_models(provider)
    exact = next((e for e in listed if str(e["name"]) == name), None)
    if exact is not None:
        return exact
    want = _same_name(provider, name)
    return next(
        (e for e in listed if _same_name(provider, str(e["name"])) == want),
        {"name": name},
    )


def show_payload(model: str) -> dict:
    """What Ollama's /api/show would say of MODEL, from what its provider
    listed: what it can do, and its window. It runs elsewhere, so it is
    remote, whatever machine the provider talks to."""

    entry = _entry(model)
    capabilities = entry.get("capabilities")
    if not isinstance(capabilities, list) or not capabilities:
        capabilities = DEFAULT_CAPABILITIES
    context = entry.get("context")
    payload: dict = {
        "capabilities": [str(c) for c in capabilities],
        "remote_host": split(model)[0],
        "system": str(entry.get("system") or ""),
        "model_info": {},
        "parameters": "",
    }
    if isinstance(context, int) and context > 0:
        payload["parameters"] = f"num_ctx {context}"
        payload["model_info"] = {"provider.context_length": context}
    return payload


# Chat -------------------------------------------------------------------


def _response(model: str, found: dict, started: float,
              done: bool = True) -> ChatResponse:
    message = found.get("message") or {}
    if not isinstance(message, dict):
        message = {}
    message = {"role": "assistant", "content": "", **message}
    for call in message.get("tool_calls") or []:
        function = call.get("function") if isinstance(call, dict) else None
        if isinstance(function, dict) and isinstance(
            function.get("arguments"), str
        ):
            # Some APIs give the arguments as a JSON string.
            try:
                function["arguments"] = json.loads(function["arguments"])
            except ValueError:
                function["arguments"] = {}
    took = int((time.monotonic() - started) * 1e9) if done else None
    return ChatResponse.model_validate({
        "model": model,
        "created_at": None,
        "done": bool(found.get("done", done)),
        "done_reason": found.get("done_reason") or ("stop" if done else None),
        "prompt_eval_count": found.get("prompt_eval_count"),
        "eval_count": found.get("eval_count"),
        "eval_duration": found.get("eval_duration") or took,
        "total_duration": found.get("total_duration") or took,
        "message": message,
    })


def chat(
    model: str,
    messages: Any,
    tools: Any = None,
    options: Any = None,
    think: Any = None,
    stream: bool = False,
    **_: Any,
):
    """MODEL's answer to MESSAGES, as ollama.Client.chat gives one: a
    ChatResponse, or with STREAM, an iterator of them."""

    provider, name = split(model)
    extension, found = _find(provider)
    from . import people

    # Extension providers run arbitrary host programs; Flash's file-tool
    # checks do not sandbox them. Fail closed for own-folder-only users.
    if extension is not None and people.own_folder_only():
        raise ResponseError("This account is limited to its own folder. "
                            "Choose a built-in model server (Ollama, "
                            "llama.cpp or Apple), not an extension model.",
                            403)
    request = {
        "action": "chat",
        "model": name,
        "messages": _plain([_own(m) for m in
                            _own_folder_messages(messages) or []]),
        "stream": bool(stream),
    }
    if tools:
        request["tools"] = _plain(list(tools))
    if options:
        request["options"] = _plain(options)
    if think is not None:
        request["think"] = think
    started = time.monotonic()

    if stream:
        def pieces() -> Iterator[ChatResponse]:
            last = None
            for answer in _lines(extension, found, request):
                last = _response(model, answer, started,
                                 done=bool(answer.get("done")))
                yield last
            if last is None or not last.done:
                yield _response(model, {"done": True}, started)
        return pieces()

    # Answered in pieces when not asked to be: put them together.
    content, thinking, calls = [], [], []
    last: dict = {}
    for answer in _lines(extension, found, request):
        message = answer.get("message") or {}
        if isinstance(message, dict):
            content.append(str(message.get("content") or ""))
            thinking.append(str(message.get("thinking") or ""))
            calls += list(message.get("tool_calls") or [])
        last = answer
    whole = {**last, "message": {
        "role": "assistant", "content": "".join(content),
        **({"thinking": "".join(thinking)} if any(thinking) else {}),
        **({"tool_calls": calls} if calls else {}),
    }}
    return _response(model, whole, started)


# The client -------------------------------------------------------------


def _peeked(pieces: Iterator) -> Iterator:
    """PIECES, with the first taken already: a stream that fails at once
    fails here, where another model can still be tried."""

    try:
        first = next(pieces)
    except StopIteration:
        return iter(())
    return itertools.chain([first], pieces)


# A call that failed on the way, not because of what was asked: asked
# again this many times, after these waits, before it counts as failed.
CALL_TRIES = 3
CALL_WAITS = (2.0, 5.0)

# Words a failure is said with when the model's server, or the way to it,
# let the answer drop part way, rather than refusing what it was asked.
_DROPPED = re.compile(
    r"went quiet|broke off|cut off|connection (?:reset|closed|aborted|"
    r"refused|lost)|timed? ?out|temporarily|overloaded|try again|"
    r"unexpected eof|incomplete|stream (?:ended|closed)|bad gateway|"
    r"service unavailable|gateway timeout|server error|disconnected",
    re.IGNORECASE)


def transient(exc: BaseException) -> bool:
    """Whether EXC is a call that broke on the way (the server or the
    connection to it), which asking again can fix: a 5xx, a 429, a
    dropped connection or stream. A refusal of what was asked (a bad
    request, no such model) is not."""

    if isinstance(exc, (KeyboardInterrupt, SystemExit)):
        return False
    code = getattr(exc, "status_code", None)
    try:
        code = int(code) if code is not None else None
    except (TypeError, ValueError):
        code = None
    if code is not None and code >= 0:
        if code == 429 or code >= 500:
            return True
        if 400 <= code < 500:
            return False
    if isinstance(exc, (ConnectionError, TimeoutError)):
        return True
    name = type(exc).__name__
    if name in ("RemoteProtocolError", "ReadError", "ReadTimeout",
                "ConnectError", "ConnectTimeout", "WriteError",
                "PoolTimeout", "ProtocolError", "IncompleteRead",
                "ChunkedEncodingError"):
        return True
    return bool(_DROPPED.search(str(getattr(exc, "error", "") or exc)))


def call_wait(attempt: int) -> float:
    """How long to wait before asking again for the ATTEMPT-th time (1 is
    the first time again)."""

    return CALL_WAITS[min(attempt, len(CALL_WAITS)) - 1]


def _why(exc: BaseException) -> str:
    said = str(getattr(exc, "error", "") or exc).strip().splitlines()
    return (said[0] if said else exc.__class__.__name__)[:200]


def _own_folder_messages(messages: Any) -> Any:
    """Pass only authorized image paths to a model SDK. Ordinary text
    remains chat history; old attachments are not a new grant."""
    from . import access, people

    if not people.own_folder_only():
        return messages
    clean = []
    for message in messages or []:
        if hasattr(message, "model_dump"):
            message = message.model_dump(exclude_none=True)
        if isinstance(message, dict) and message.get("images"):
            images = []
            for image in message["images"]:
                value = getattr(image, "value", image)
                if isinstance(value, bytes):
                    images.append(value)
                    continue
                text = str(value)
                # Raw base64 is supplied data, not a filesystem path.
                try:
                    images.append(base64.b64decode(text, validate=True))
                    continue
                except (ValueError, TypeError):
                    pass
                path = Path(text).expanduser()
                if not path.is_absolute():
                    path = access.own_folder() / path
                if not access.check(path):
                    images.append(str(path))
            message = {**message, "images": images}
        clean.append(message)
    return clean


class Client:
    """An ollama.Client that also knows the providers' models: a chat
    with one of them goes to its provider, they are listed first, beside
    Ollama's, and shown from what their provider said. A chat with
    "auto" goes to the model Auto picks, and one that fails goes on down
    its fallbacks (modelchain.py). Everything else is Ollama's,
    untouched.

    What it did of its own accord, Auto's pick or a fallback, waits in
    take_notes() for whoever shows the turn."""

    def __init__(self, inner: ollama.Client, host: str = "") -> None:
        self._inner = inner
        self._host = host
        self._notes: list[dict] = []
        # The fallback that took over from a model that failed, kept for
        # the rest of the turn on this thread: its next steps go straight
        # to it, without asking the failed one again or saying so again.
        self._held = threading.local()

    def _turn_held(self, messages) -> dict[str, str]:
        """This thread's fallbacks for the turn: a new turn, one that
        ends on the user's word, starts with none."""

        held = getattr(self._held, "models", None)
        last = messages[-1] if messages else None
        role = last.get("role") if isinstance(last, dict) else getattr(
            last, "role", None)
        if held is None or role == "user":
            held = self._held.models = {}
        return held

    def __getattr__(self, name: str):
        return getattr(self._inner, name)

    def take_notes(self) -> list[dict]:
        taken, self._notes = self._notes, []
        return taken

    def _one(self, model: str, **kwargs):
        if "messages" in kwargs:
            from . import health  # deferred: only a call needs it

            # Health data goes to no model the user didn't let have it,
            # whichever one this call came down to.
            kwargs["messages"] = _own_folder_messages(health.for_model(
                kwargs["messages"], model, self._host))
        if not routed(model):
            return self._inner.chat(model=model, **kwargs)
        return chat(model, **kwargs)

    def one(self, model: str, **kwargs):
        """MODEL asked once, by itself: no fallbacks, nothing counted."""

        return self._one(model, **kwargs)

    @staticmethod
    def _say_stayed(exc: BaseException, model: str) -> None:
        """Say with EXC that MODEL, on the default account of its service,
        was not tried on another."""

        from . import modelaccounts

        if not isinstance(exc, ResponseError) or isinstance(
                exc, modelaccounts.NotOnAccount):
            return
        said = modelaccounts.stayed(model)
        if said and said not in str(exc.error):
            exc.error = str(exc.error).rstrip() + said

    def _asked(self, model: str, **kwargs):
        """MODEL's answer, asked again when the call breaks on the way (the
        server or the connection dropped it): only that one call, never
        the turn around it. A stream is asked again only until its first
        piece; one that breaks later is the caller's to ask again, since
        what it showed so far has to go."""

        stream = bool(kwargs.get("stream"))
        attempt = 0
        while True:
            try:
                answer = self._one(model, **kwargs)
                return _peeked(iter(answer)) if stream else answer
            except (KeyboardInterrupt, SystemExit):
                raise
            except Exception as exc:
                attempt += 1
                if attempt >= CALL_TRIES or not transient(exc):
                    raise
                time.sleep(call_wait(attempt))

    def chat(self, *args, **kwargs):
        from . import modelaccounts, modelchain  # deferred: the workspace

        kwargs = {**dict(zip(("model", "messages", "tools", "stream",
                              "think"), args)), **kwargs}
        from . import routing  # deferred: it reads the workspace

        model = str(kwargs.pop("model", "") or "")
        # The caller's own fallbacks, a spark's, first: then the model's.
        own = [str(m) for m in kwargs.pop("fallbacks", None) or []]
        asked_cache = kwargs.pop("cache", None)
        # A preset, a shortcut or ":online": the real model, and what
        # comes with it (routing.py).
        model, preset_fallbacks = routing.prepare(
            self, model, kwargs, default=os.getenv("MODEL", ""))
        own += [m for m in preset_fallbacks if m not in own]
        model, how = modelchain.resolve(
            self._host, model, kwargs.get("messages"),
            default=os.getenv("MODEL", ""))
        # Where it runs, when its service has more than one account. One
        # the default account cannot run is asked for as written, and
        # says why; its fallbacks still get their turn.
        model = modelaccounts.settled(model)
        if how:
            self._notes.append({"kind": "auto", "model": model, "how": how})
        chain = [model]
        # A chat with no fallbacks of its own (not a spark's) also goes
        # on to those the sparks on its model were given, so the chat
        # falls back the way they do.
        sparked: list[str] = []
        if not own:
            try:
                from . import sparks  # deferred: sparks imports this
                # Never onto another account for that: only a fallback of
                # its own takes a chat to one it was not put on.
                sparked = [m for m in sparks.fallbacks_for_model(model)
                           if not modelaccounts.moved(model, m)]
            except Exception:  # noqa: BLE001 -- never in the way
                sparked = []
        for name in (*own, *modelchain.fallbacks(model), *sparked):
            name = modelaccounts.settled(name)
            if name and name not in chain:
                chain.append(name)
        held = self._turn_held(kwargs.get("messages"))
        took_over = held.get(model)
        if took_over:
            # Failed earlier this turn: what took over goes first, and
            # the one that failed is not asked again.
            chain = [took_over] + [n for n in chain
                                   if n not in (model, took_over)]
        else:
            # Models that keep failing wait at the back for a while.
            chain = routing.order(chain)
        stream = bool(kwargs.get("stream"))
        tools = bool(kwargs.get("tools"))
        from . import health

        keep = routing.cacheable(kwargs, asked_cache) \
            and not health.in_messages(kwargs.get("messages"))
        if keep:
            for name in chain[:1]:
                hit = routing.cached(name, kwargs)
                if hit is not None:
                    routing.record(name, time.monotonic(), ok=True,
                                   answer=hit, cached_hit=True)
                    return hit
        failed: list[tuple[str, str]] = []
        last: Optional[BaseException] = None
        for name in chain:
            started = time.monotonic()
            watched = False
            try:
                answer = self._asked(name, **kwargs)
                if stream:
                    watched = True
                    answer = _peeked(routing.watch(
                        name, iter(answer), started, tools=tools))
                else:
                    routing.record(name, started, ok=True, answer=answer,
                                   tools=tools)
                    if keep:
                        routing.remember(name, kwargs, answer)
            except (KeyboardInterrupt, SystemExit):
                raise
            except Exception as exc:
                if not watched:
                    routing.record(name, started, ok=False,
                                   error=_why(exc), stream=stream,
                                   tools=tools)
                if len(chain) == 1 and not took_over:
                    self._say_stayed(exc, name)
                    raise
                failed.append((name, _why(exc)))
                last = exc
                continue
            # On another account than the chat's: always said, also when
            # the first was only passed over for failing before.
            where = modelaccounts.moved(model, name)
            if failed or (where and not took_over):
                self._notes.append({"kind": "fallback", "model": name,
                                    "failed": failed, "asked": model,
                                    **({"account": where} if where else {})})
            if name != model:
                held[model] = name
            return answer
        raise ResponseError(
            "Every model failed: " + "; ".join(
                f"{name} ({why})" for name, why in failed)
            + ("." + modelaccounts.stayed(model) if all(
                not modelaccounts.moved(model, n) for n, _ in failed)
               and modelaccounts.stayed(model) else ""),
            getattr(last, "status_code", -1),
        )

    def list(self) -> ListResponse:
        extra = [
            ListResponse.Model(model=name, size=0)
            for name in every_model()
        ]
        if not extra:
            return self._inner.list()
        try:
            found = list(self._inner.list().models)
        except Exception:  # noqa: BLE001  (Ollama down, or not here at all)
            # With providers to offer: offer those.
            found = []
        # The providers' first, then Ollama's listing as it came, not
        # checked over again.
        return ListResponse.model_construct(models=[*extra, *found])

    def show(self, model: str) -> ShowResponse:
        from . import modelchain

        if modelchain.is_auto(model):
            # Whatever Auto picks: said to do all of it.
            return ShowResponse.model_validate({
                "capabilities": ["completion", "tools", "vision",
                                 "thinking"],
                "parameters": "", "model_info": {},
            })
        if not routed(model):
            return self._inner.show(model)
        payload = show_payload(model)
        return ShowResponse.model_validate({
            "capabilities": payload["capabilities"],
            "parameters": payload["parameters"],
            "modelinfo": payload["model_info"],
        })

    def pull(self, model: str, *args, **kwargs):
        if routed(model):
            raise ResponseError(
                f"{model} comes from a provider, with nothing to download.",
                400,
            )
        return self._inner.pull(model, *args, **kwargs)


def client(host: str) -> Client:
    """The client for HOST, with every provider's models alongside."""

    from . import workspace  # deferred: only a client needs its key

    return Client(ollama.Client(host=host, **workspace.client_options(host)),
                  host)
