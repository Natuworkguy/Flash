"""llama.cpp as a place models run, beside Ollama or instead of it.

Flash talks to a running llama-server over its OpenAI-style HTTP API.
Its models are named @llamacpp/<model>, the way an extension's provider
models are (providers.py), so the model menu, sparks and fallbacks use
them like any other. This module turns Flash's requests, which are in
Ollama's shapes, into the server's, and its answers back into the
provider protocol: one dict for an answer, or one per piece when
streamed, with {"error": ...} for a failure.

The server is wherever LLAMACPP_URL says, set from onboarding (or the
env file). With it unset, llama.cpp is not offered at all. A server
started with --api-key takes it from LLAMACPP_API_KEY.
"""

from __future__ import annotations

import base64
import http.client
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterator
from typing import Any, Optional

NAME = "llamacpp"
LABEL = "llama.cpp"
PREFIX = f"@{NAME}/"
SETTING = "LLAMACPP_URL"
KEY_SETTING = "LLAMACPP_API_KEY"
DEFAULT_URL = "http://127.0.0.1:8080"
# Asking what it serves should be quick; an answer can take a while.
LIST_TIMEOUT = 4
CHAT_TIMEOUT = 300

# What a model is said to do when the server does not say more: llama-server
# calls tools with --jinja, and says when it can see.
CAPABILITIES = ["completion", "tools"]

# Ollama's options that the server takes under the same name.
SAME_OPTIONS = ("temperature", "top_p", "top_k", "min_p", "typical_p",
                "seed", "presence_penalty", "frequency_penalty",
                "repeat_penalty", "repeat_last_n")

LOOPBACK = ("localhost", "127.0.0.1", "::1")


def clean_url(given: Any) -> str:
    """GIVEN as the server's base address: http:// when it has no
    scheme, and without a trailing slash or /v1. "" for anything that
    is not an http(s) address."""

    text = str(given or "").strip()
    if not text:
        return ""
    if "://" not in text:
        text = "http://" + text
    parts = urllib.parse.urlsplit(text)
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        return ""
    path = parts.path.rstrip("/")
    if path.endswith("/v1"):
        path = path[:-3].rstrip("/")
    return urllib.parse.urlunsplit(
        (parts.scheme.lower(), parts.netloc, path, "", ""))


def url() -> str:
    """Where the llama.cpp server is: "" when none has been set."""

    return clean_url(os.getenv(SETTING, ""))


def model_name(name: str) -> str:
    """A model the server serves, by Flash's name for it."""

    return f"{PREFIX}{name}"


# Talking to it -----------------------------------------------------------


class Unreachable(Exception):
    """Nothing answered at the address, or it did not answer usefully."""


def _open(base: str, path: str, body: Optional[dict] = None,
          timeout: float = LIST_TIMEOUT):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    request = urllib.request.Request(
        base + path, data=data, method="POST" if data is not None else "GET",
        headers={"Content-Type": "application/json",
                 "Accept": "application/json"},
    )
    key = os.getenv(KEY_SETTING, "").strip()
    if key:
        request.add_header("Authorization", f"Bearer {key}")
    host = urllib.parse.urlsplit(base).hostname or ""
    # A server on this computer is reached directly, never through a
    # proxy set for the internet.
    handlers = [urllib.request.ProxyHandler({})] if host in LOOPBACK else []
    opener = urllib.request.build_opener(*handlers)
    # The address is the user's own server, and only ever http(s).
    return opener.open(request, timeout=timeout)  # nosec B310


def _get(base: str, path: str, timeout: float) -> Any:
    try:
        with _open(base, path, timeout=timeout) as answer:
            return json.loads(answer.read().decode("utf-8", "replace"))
    except (OSError, ValueError, http.client.HTTPException) as exc:
        raise Unreachable(str(exc)) from None


def _short(model_id: str) -> str:
    """A model's name from the server's id for it: the file's name when
    the id is the path of a .gguf file (one model, which the server
    serves whatever it is called), and otherwise the id itself, which a
    server with several models needs back to pick one."""

    given = str(model_id)
    path = given.replace("\\", "/").rstrip("/")
    if not path.lower().endswith(".gguf"):
        return given
    return path.rsplit("/", 1)[-1] or given


def models(base: str = "",
           timeout: float = LIST_TIMEOUT) -> Optional[list[dict]]:
    """What the server at BASE (or the one set) serves, each {"name",
    "capabilities", "context"}: None when nothing answers there."""

    base = clean_url(base) or url()
    if not base:
        return None
    try:
        listed = _get(base, "/v1/models", timeout)
    except Unreachable:
        return None
    if not isinstance(listed, dict):
        return None
    try:
        props = _get(base, "/props", timeout)
    except Unreachable:
        props = {}
    props = props if isinstance(props, dict) else {}
    sees = bool((props.get("modalities") or {}).get("vision"))
    window = (props.get("default_generation_settings") or {}).get("n_ctx")
    found: list[dict] = []
    seen: set = set()
    for entry in listed.get("data") or listed.get("models") or []:
        if not isinstance(entry, dict):
            continue
        given = entry.get("id") or entry.get("model") or entry.get("name")
        if not given:
            continue
        name = _short(given)
        if name in seen:
            continue
        seen.add(name)
        meta = entry.get("meta") if isinstance(entry.get("meta"), dict) else {}
        context = window if isinstance(window, int) and window > 0 else \
            meta.get("n_ctx_train")
        item: dict = {
            "name": name,
            "capabilities": CAPABILITIES + (["vision"] if sees else []),
        }
        if isinstance(context, int) and context > 0:
            item["context"] = context
        found.append(item)
    return found


# Requests, from Ollama's shapes ------------------------------------------


def _picture_type(data: str) -> str:
    try:
        head = base64.b64decode(data[:16] + "=" * (-len(data[:16]) % 4))
    except ValueError:
        return "image/png"
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head.startswith(b"GIF8"):
        return "image/gif"
    if head.startswith(b"RIFF") and head[8:12] == b"WEBP":
        return "image/webp"
    return "image/png"


def _picture(image: Any) -> str:
    text = str(image)
    if text.startswith("data:"):
        return text
    return f"data:{_picture_type(text)};base64,{text}"


def _arguments(value: Any) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value if value is not None else {})


def messages_for(messages: Any) -> list[dict]:
    """MESSAGES, in Ollama's shapes, as the server takes them: pictures
    as image parts, tool calls with ids, and each tool's result tied to
    the call it answers."""

    out: list[dict] = []
    waiting: list[tuple[str, str]] = []   # (id, tool) not answered yet
    made = 0
    for message in messages or []:
        if not isinstance(message, dict):
            continue
        role = str(message.get("role") or "user")
        content = message.get("content")
        content = "" if content is None else str(content)
        if role == "tool":
            tool = str(message.get("tool_name") or message.get("name") or "")
            pick = next((i for i, (_, name) in enumerate(waiting)
                         if tool and name == tool), 0)
            if waiting:
                call_id = waiting.pop(pick)[0]
            else:
                made += 1
                call_id = f"call_{made}"
            entry = {"role": "tool", "content": content,
                     "tool_call_id": call_id}
            if tool:
                entry["name"] = tool
            out.append(entry)
            continue
        images = [i for i in message.get("images") or [] if i]
        entry: dict = {"role": role}
        if images and role == "user":
            entry["content"] = (
                ([{"type": "text", "text": content}] if content else [])
                + [{"type": "image_url", "image_url": {"url": _picture(i)}}
                   for i in images])
        else:
            entry["content"] = content
        calls = message.get("tool_calls") or []
        if role == "assistant" and calls:
            waiting = []
            entry["tool_calls"] = []
            for call in calls:
                function = (call.get("function")
                            if isinstance(call, dict) else None)
                if not isinstance(function, dict):
                    continue
                made += 1
                call_id = str(call.get("id") or f"call_{made}")
                name = str(function.get("name") or "")
                entry["tool_calls"].append({
                    "id": call_id, "type": "function",
                    "function": {
                        "name": name,
                        "arguments": _arguments(function.get("arguments")),
                    },
                })
                waiting.append((call_id, name))
        out.append(entry)
    return out


def options_for(options: Any) -> dict:
    """Ollama's OPTIONS, as the server's own settings."""

    if not isinstance(options, dict):
        return {}
    out = {key: options[key] for key in SAME_OPTIONS
           if options.get(key) is not None}
    most = options.get("num_predict")
    if isinstance(most, int) and most > 0:
        out["max_tokens"] = most
    if options.get("stop"):
        out["stop"] = options["stop"]
    return out


def body_for(request: dict) -> dict:
    """The server's chat request, from the provider protocol's."""

    stream = bool(request.get("stream"))
    body: dict = {
        "model": str(request.get("model") or ""),
        "messages": messages_for(request.get("messages")),
        "stream": stream,
        **options_for(request.get("options")),
    }
    if request.get("tools"):
        body["tools"] = list(request["tools"])
    if request.get("think") is False:
        # Models that think by default (Qwen3 and the like) are asked not to.
        body["chat_template_kwargs"] = {"enable_thinking": False}
    if stream:
        body["stream_options"] = {"include_usage": True}
    return body


# Answers, back to the provider protocol ---------------------------------


def _calls(calls: Any) -> list[dict]:
    found = []
    for call in calls or []:
        function = call.get("function") if isinstance(call, dict) else None
        if not isinstance(function, dict) or not function.get("name"):
            continue
        given = function.get("arguments")
        if isinstance(given, str):
            try:
                given = json.loads(given) if given.strip() else {}
            except ValueError:
                given = {}
        found.append({"function": {
            "name": str(function["name"]),
            "arguments": given if isinstance(given, dict) else {},
        }})
    return found


def _counts(usage: Any, timings: Any) -> dict:
    out: dict = {}
    if isinstance(usage, dict):
        if usage.get("prompt_tokens") is not None:
            out["prompt_eval_count"] = usage["prompt_tokens"]
        if usage.get("completion_tokens") is not None:
            out["eval_count"] = usage["completion_tokens"]
    if isinstance(timings, dict) and timings.get("predicted_ms"):
        out["eval_duration"] = int(float(timings["predicted_ms"]) * 1e6)
    return out


def _reason(finish: Any) -> str:
    return "length" if finish == "length" else "stop"


def answer_from(found: dict) -> dict:
    """A whole answer from the server, as the provider protocol's."""

    choice = (found.get("choices") or [{}])[0] or {}
    message = choice.get("message") or {}
    said: dict = {"role": "assistant",
                  "content": str(message.get("content") or "")}
    if message.get("reasoning_content"):
        said["thinking"] = str(message["reasoning_content"])
    calls = _calls(message.get("tool_calls"))
    if calls:
        said["tool_calls"] = calls
    return {"message": said, "done": True,
            "done_reason": _reason(choice.get("finish_reason")),
            **_counts(found.get("usage"), found.get("timings"))}


def pieces_from(lines: Any) -> Iterator[dict]:
    """A streamed answer's server-sent LINES, as the provider protocol's
    pieces: words and thinking as they come, and the tool calls, put
    together from their parts, with the last one."""

    calls: dict[int, dict] = {}
    counts: dict = {}
    finish = None
    for raw in lines:
        line = (raw.decode("utf-8", "replace") if isinstance(raw, bytes)
                else str(raw)).strip()
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if data == "[DONE]":
            break
        try:
            chunk = json.loads(data)
        except ValueError:
            continue
        if not isinstance(chunk, dict):
            continue
        if chunk.get("error"):
            yield {"error": _said(chunk["error"])}
            return
        counts.update(_counts(chunk.get("usage"), chunk.get("timings")))
        for choice in chunk.get("choices") or []:
            delta = choice.get("delta") or {}
            finish = choice.get("finish_reason") or finish
            words = delta.get("content")
            thought = delta.get("reasoning_content")
            if words or thought:
                piece: dict = {"role": "assistant",
                               "content": str(words or "")}
                if thought:
                    piece["thinking"] = str(thought)
                yield {"message": piece, "done": False}
            for part in delta.get("tool_calls") or []:
                held = calls.setdefault(int(part.get("index") or 0),
                                        {"name": "", "arguments": ""})
                function = part.get("function") or {}
                held["name"] += str(function.get("name") or "")
                held["arguments"] += str(function.get("arguments") or "")
    last: dict = {"role": "assistant", "content": ""}
    made = _calls([{"function": calls[i]} for i in sorted(calls)])
    if made:
        last["tool_calls"] = made
    yield {"message": last, "done": True, "done_reason": _reason(finish),
           **counts}


def _said(error: Any) -> str:
    if isinstance(error, dict):
        error = error.get("message") or error.get("error") or json.dumps(error)
    text = str(error).strip() or "it failed"
    if "jinja" in text.lower():
        text += " Start llama-server with --jinja so Flash can use tools."
    return text


def _http_error(exc: urllib.error.HTTPError) -> dict:
    try:
        found = json.loads(exc.read().decode("utf-8", "replace"))
        said = _said(found.get("error") if isinstance(found, dict) else found)
    except (OSError, ValueError, http.client.HTTPException):
        said = f"{exc.code} {exc.reason}"
    return {"error": said, "status": exc.code}


def lines(request: dict, timeout: float = CHAT_TIMEOUT) -> Iterator[dict]:
    """The provider protocol's answers to REQUEST, from the server that
    is set: {"action": "models"} or {"action": "chat", ...}."""

    base = url()
    if not base:
        yield {"error": "No llama.cpp server is set. Connect one with /setup.",
               "status": 400}
        return
    if request.get("action") == "models":
        found = models(base, timeout=min(timeout, LIST_TIMEOUT * 3))
        if found is None:
            yield {"error": f"Nothing answered at {base}.", "status": 502}
            return
        yield {"models": found}
        return
    body = body_for(request)
    try:
        answer = _open(base, "/v1/chat/completions", body, timeout=timeout)
    except urllib.error.HTTPError as exc:
        yield _http_error(exc)
        return
    except (OSError, http.client.HTTPException) as exc:
        yield {"error": f"Nothing answered at {base} ({exc}). Start "
                        "llama-server, or connect another with /setup.",
               "status": 502}
        return
    try:
        if body["stream"]:
            yield from pieces_from(answer)
            return
        try:
            found = json.loads(answer.read().decode("utf-8", "replace"))
        except ValueError:
            yield {"error": "llama-server did not answer in JSON.",
                   "status": 502}
            return
        if isinstance(found, dict) and found.get("error"):
            yield {"error": _said(found["error"]), "status": 502}
            return
        yield answer_from(found if isinstance(found, dict) else {})
    except (OSError, http.client.HTTPException) as exc:
        yield {"error": f"llama-server stopped answering: {exc}",
               "status": 502}
    finally:
        answer.close()
