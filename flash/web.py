"""Flash in a browser: `flash --web`.

The same agent as the terminal, the same model, tools, confirmations,
skills and extensions, drawn as a web page instead. It serves one page
and a small JSON API from this machine, and streams every token as the
model writes it.

Everything here is standard library. The page is one file,
web/index.html, with no build step and nothing fetched from the
internet, so it works offline like the rest of Flash.

Security is the part that needs care. A server on localhost is
reachable by every web page the browser has open, and this one can run
shell commands. So every request has to carry a token made fresh at
startup, which only the page Flash opened knows; the Host header has
to name this machine, which stops a DNS rebinding attack; and a
request from a page has to come from this server's own origin.
"""

import base64
import contextlib
import functools
import hashlib
import hmac
import html
import io
import ipaddress
import json
import logging
import os
import re
import secrets
import shlex
import shutil
import socket
import subprocess  # nosec B404
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import webbrowser
from collections import Counter, deque
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta, timezone
from http import HTTPStatus
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from queue import Empty, Queue
from typing import Any, Optional
from urllib.parse import parse_qs, quote, unquote, urlencode, urlparse

import httpx
import segno
from rich.text import Text

from . import access as rules_of_access
from . import agent as subagents
from . import (
    agent_reports,
    agentguard,
    askaloud,
    asked_on,
    background,
    briefing,
    calls,
    checkpoint,
    computer,
    computeruse,
    connectors,
    context,
    demo,
    design,
    drafts,
    ext_ui,
    extensions,
    greetings,
    heyflash,
    humanvoice,
    incognito,
    installer,
    instructions,
    interrupt,
    keepalive,
    learning,
    livedocs,
    livetalk,
    llamacpp,
    llamaserver,
    loaders,
    loop,
    macapp,
    maintenance,
    meeting,
    memory,
    modelaccounts,
    modelchain,
    onyx3,
    page_prefs,
    paths,
    people,
    pings,
    progress,
    providers,
    quicktalk,
    realspeech,
    remote_speech,
    rules,
    scope,
    servers,
    showcase,
    signin,
    skills,
    skilltrials,
    sparkcalls,
    sparks,
    speechdirect,
    speechworker,
    store,
    systemone,
    teambrief,
    teamchat,
    themes,
    tidy,
    timesense,
    titles,
    triggers,
    tunnel,
    updater,
    visuals,
    voice,
    voicehooks,
    waits,
    worknotes,
    workspace,
)
from . import btw as btw_side
from .emojis import EMOJIS
from .models import full_name
from .presets import asks_yes_or_no
from .quickbind import QuickServer
from .sysprompt import model_sees_images
from .theme import (
    ACCENT,
    DIM,
    ERROR,
    WARN,
    answer_from,
    capture_tool_output,
    console,
    deny_unattended,
    offered_draft,
    offered_rule,
    set_edited_draft,
)
from .tidy import OutGuard
from .version import __version__

HOST = "127.0.0.1"
# With --lan: every interface, so a phone on the same network can reach it.
LAN_HOST = "0.0.0.0"  # nosec B104 -- only with --lan, and token-gated
DEFAULT_PORT = 7433

WEB_DIR = Path(__file__).parent / "web"
PAGE = WEB_DIR / "index.html"
SERVERS_PAGE = WEB_DIR / "servers.html"
DESIGN_KIT = WEB_DIR / "designkit.js"


# Of the page's own tools, those a guest's turn may use (voiceprint), with
# tools.GUEST_TOOL_NAMES.
GUEST_PAGE_TOOLS = ("reason", "think_harder", "title_chat",
                    "end_conversation", "guide_step")


def _guest_refusal(chat: Any, name: str) -> str:
    """Why a turn said by a voice Flash does not trust may not call the
    page's tool NAME, or "" when it may (or the tool is not the page's)."""

    speaker = (extensions.turn_from.get(chat.id) or {}).get("speaker")
    if not isinstance(speaker, dict) or speaker.get("trusted"):
        return ""
    from . import tools as flash_tools

    if name in GUEST_PAGE_TOOLS or name in flash_tools.GUEST_TOOL_NAMES:
        return ""          # run_tool holds routine and the home in further
    from . import voiceprint

    return voiceprint.refusal(speaker) if voiceprint.limited(speaker) else ""


# The page's own tools, which do not go through tools.run_tool: held to
# whose turn it is here.
PAGE_TOOLS = frozenset((
    "title_chat", "start_chat", "message_chat", "read_chat", "switch_model",
    "end_conversation", "guide_step", "wait_for", "cancel_wait",
    "edit_wait", "give_spark"))


def _not_theirs(name: str, args: Any) -> str:
    """Why whoever this turn is for may not use the page's tool NAME with
    ARGS; "" when they may."""

    if name not in PAGE_TOOLS or not rules_of_access.restricted():
        return ""
    refused = rules_of_access.refuse_tool(name, args)
    if refused:
        return refused
    if name in ("wait_for", "edit_wait") and isinstance(args, dict) and any(
            args.get(k) for k in ("command", "check", "events")) and \
            not rules_of_access.has_panel("run"):
        # Each is looked at later on this computer, by a command or in the
        # owner's mail and messages.
        return ("Error: not set. This person can only wait for a time (at, "
                "or in_minutes).")
    return ""


def _remote_speech_options() -> dict[str, bool]:
    return {"remote_stt": remote_speech.enabled("stt"),
            "remote_tts": remote_speech.enabled("tts")}


def _speech_model_options(remote: dict[str, bool]) -> dict[str, bool]:
    return {kind: enabled for kind, enabled in remote.items() if enabled}


def _speech_models_present(remote: dict[str, bool]) -> bool:
    options = _speech_model_options(remote)
    return (voice.web_models_present(**options) if options
            else voice.models_present())


def _heard_speaker(pcm: bytes) -> dict:
    """Who said PCM, for the page: {"speaker": a token it sends back with
    the turn, "heard_as": a name, "guest" or "unsure", "" for the owner},
    or {} when Flash knows no voice."""

    try:
        from . import voiceprint

        # Used for the wake word only, who is talking changes no turn.
        verdict = voiceprint.identify(pcm) if voiceprint.guards() else None
    except Exception:  # noqa: BLE001
        return {}
    if verdict is None:
        return {}
    return {"speaker": voiceprint.keep(verdict),
            "heard_as": "" if verdict.get("owner") else verdict["who"]}


def _interpret_ask(text: str, own: Any) -> dict:
    """{"interpret": {"a", "b"}} when TEXT asks for an interpreter, the
    first language being the user's OWN (a browser's "en-GB");
    {"interpret_over"} when it tells one to stop."""

    from . import interpreter

    if interpreter.over(text):
        return {"interpret_over": True}
    pair = interpreter.asked(text, str(own or "en").split("-")[0].lower())
    return {"interpret": {
        "a": pair[0], "b": pair[1],
        "names": {c: interpreter.name(c) for c in pair},
    }} if pair else {}


def _speaker_for(body: dict) -> Optional[dict]:
    """The verdict kept for a spoken turn the page sent, or None."""

    note = body.get("voice_note")
    if not isinstance(note, dict) or not note.get("speaker"):
        return None
    try:
        from . import voiceprint

        return voiceprint.take(note["speaker"])
    except Exception:  # noqa: BLE001
        return None


def _told_by_voice(verdict: Optional[dict]) -> tuple[str, bool]:
    """Who on the team VERDICT says is talking, and whether it is a clear
    match by itself. A visitor for a voice Flash does not know, is not sure
    of, or knows but was not told whose account it is."""

    if not verdict or not verdict.get("id"):
        return people.GUEST, False
    person = people.OWNER if verdict.get("owner") \
        else str(verdict.get("account") or "")
    if person != people.OWNER and not people.known(person):
        return people.GUEST, False
    return person, not verdict.get("seen") and \
        float(verdict.get("sure") or 0) >= STRONG_VOICE


def _not_the_one_signed_in(verdict: Optional[dict]) -> Optional[dict]:
    """VERDICT for something said on a page or phone somebody is signed in
    on, on a Flash shared by a team. A voice there only ever takes away: it
    never makes the turn anyone else's. Someone whose voice was never
    taught is who they signed in as."""

    if not people.enabled() or verdict is None:
        return verdict
    me = people.current() or people.OWNER
    who, _ = _told_by_voice(verdict)
    if who == me:
        return None if me != people.OWNER else verdict
    if who == people.GUEST and me != people.OWNER:
        from . import voiceprint

        if not any(v.get("account") == me for v in voiceprint.people()):
            return None if not verdict.get("id") else {
                **verdict, "trusted": False, "owner": False}
    return verdict if who == people.GUEST else {
        **verdict, "trusted": False, "owner": False}


def _speaker_note(speaker: Any) -> str:
    if not isinstance(speaker, dict):
        return ""
    try:
        from . import voiceprint

        return voiceprint.turn_note(speaker)
    except Exception:  # noqa: BLE001
        return ""


def _voice_print_info() -> dict:
    """Who Flash knows the voice of, for Settings."""

    try:
        from . import voiceprint

        known = voiceprint.people()
        if people.enabled() and not people.can_view_people():
            known = [v for v in known
                     if v.get("account") == people.current()]
        return {"on": voiceprint.enabled(), "for": voiceprint.used_for(),
                "people": known,
                "lines": list(voiceprint.LINES),
                "wanted": voiceprint.LINES_WANTED}
    except Exception:  # noqa: BLE001
        return {"on": False, "people": [], "missing": True}


def _voice_print(body: dict) -> dict:
    """The training screen's steps (Settings, Voice): "check" a line just
    read, "teach" a voice from the lines, "test" who a line sounds like,
    "change" a name or trust, "forget" a voice, "on" to switch it, "for"
    to use it for who gets what (answers) or only for the wake word."""

    try:
        from . import voiceprint
    except ImportError:
        raise ValueError("Knowing voices needs Flash's voice extras "
                         "installed.") from None

    def clip(value: Any) -> bytes:
        try:
            return base64.b64decode(str(value or ""), validate=True)
        except (ValueError, TypeError):
            raise ValueError("that recording did not arrive whole") from None

    action = str(body.get("action") or "")
    if people.enabled() and not people.can_view_people() and action not in (
            "list", "check"):
        raise ValueError("The owner has hidden other people from you.")
    if action in ("teach", "change", "forget"):
        _voice_theirs(body, action)
    if action == "check":
        return voiceprint.quality(clip(body.get("data")))
    if action == "teach":
        taught = voiceprint.teach(
            str(body.get("name") or ""),
            [clip(c) for c in
             (body.get("clips") or [])[:voiceprint.MOST_CLIPS]],
            trusted=bool(body.get("trusted")),
            person=str(body.get("person") or ""),
            add=bool(body.get("add")),
            account=str(body.get("account") or ""),
        )
        return {"person": taught, **_voice_print_info()}
    elif action == "test":
        verdict = voiceprint.identify(clip(body.get("data")))
        if verdict is None:
            raise ValueError("Teach Flash your own voice first.")
        return {"verdict": verdict, **_voice_print_info()}
    elif action == "change":
        trusted = body.get("trusted")
        voiceprint.change(str(body.get("person") or ""),
                          name=body.get("name"),
                          trusted=None if trusted is None else bool(trusted),
                          account=body.get("account"))
    elif action == "forget":
        voiceprint.forget(str(body.get("person") or ""))
    elif action == "on":
        voiceprint.set_enabled(bool(body.get("on")))
    elif action == "for":
        voiceprint.set_used_for(str(body.get("for") or ""))
    elif action != "list":
        raise ValueError(f"no voice step {action!r}")
    return _voice_print_info()


def _voice_theirs(body: dict, action: str) -> None:
    """Raises ValueError when whoever this thread works for may not change
    the voice BODY names, on a Flash shared by a team. A voice is how a
    device tells who is talking, so whoever could teach Flash another's
    would be taken for them: the owner sets everyone's, and an admin a
    member's and their own."""

    from . import voiceprint

    me = people.current()
    if not people.enabled() or me in (None, people.OWNER):
        return
    found = next((v for v in voiceprint.people()
                  if v["id"] == str(body.get("person") or "")), None)
    if found is None and action == "teach" and not any(
            v.get("owner") for v in voiceprint.people()):
        raise ValueError("The first voice Flash learns is its owner's. Ask "
                         "them to teach it theirs first.")
    accounts = [str(body.get("account") or "")] + (
        [str(found.get("account") or "")] if found else [])
    if (found and (found.get("owner") or found.get("trusted"))) or \
            body.get("trusted") or any(
                a and a != me and people.role_of(a) != people.MEMBER
                for a in accounts):
        raise ValueError("Only the owner of this Flash can change that "
                         "voice.")


def _voice_api(path: str, body: dict) -> dict:
    """Flash's voice API, for extensions (docs/EXTENSIONS.md, Voice):
    who said a recording, the voices Flash knows, a new voice learned (one
    with a guest's answers, never trusted or the owner's), and who is in
    view right now."""

    try:
        from . import voiceprint
    except ImportError:
        raise ValueError("Knowing voices needs Flash's voice extras "
                         "installed.") from None

    def clip(value: Any) -> bytes:
        try:
            return base64.b64decode(str(value or ""), validate=True)
        except (ValueError, TypeError):
            raise ValueError("that recording did not arrive whole") from None

    def shown(p: dict) -> dict:
        return {k: p.get(k) for k in ("id", "name", "owner", "trusted",
                                      "lines")}

    what = path.rsplit("/", 1)[-1]
    if people.enabled() and not people.can_view_people():
        if what == "people":
            return {"on": voiceprint.enabled(), "people": [
                shown(p) for p in voiceprint.people()
                if p.get("account") == people.current()]}
        raise ValueError("The owner has hidden other people from you.")
    if what == "people":
        return {"on": voiceprint.enabled(),
                "people": [shown(p) for p in voiceprint.people()]}
    if what == "identify":
        verdict = voiceprint.identify(clip(body.get("data")))
        if verdict is None:
            return {"verdict": None, "speaker": ""}
        return {"verdict": {k: verdict[k] for k in
                            ("who", "id", "owner", "trusted", "sure", "why",
                             "seen") if k in verdict},
                # Sent back with a turn (/api/send, voice_note.speaker), it
                # gets that voice's answers.
                "speaker": voiceprint.keep(verdict)}
    if what == "enroll":
        person = str(body.get("person") or "")
        if person:
            found = next((p for p in voiceprint.people()
                          if p["id"] == person), None)
            if found is None:
                raise ValueError("Flash knows no voice by that id.")
            if found.get("owner") or found.get("trusted") \
                    or found.get("account"):
                raise ValueError("Only the owner can add lines to their own "
                                 "or a trusted voice, in Settings.")
        elif not any(p.get("owner") for p in voiceprint.people()):
            raise ValueError("Teach Flash the owner's voice first, in "
                             "Settings, Voice.")
        name = str(body.get("name") or "")
        if not person and not name.strip():
            raise ValueError("whose voice is it? Send a name.")
        clips = [clip(c) for c in
                 (body.get("clips") or [])[:voiceprint.MOST_CLIPS]]
        taught = voiceprint.teach(name, clips, trusted=False, person=person,
                                  add=bool(person))
        return {"person": shown(taught)}
    if what == "hint":
        names = voiceprint.hint(body.get("names") or [],
                                float(body.get("seconds") or 10),
                                owner=bool(body.get("owner")))
        return {"in_view": names}
    raise ValueError(f"no voice step {what!r}")


def _wake_voice_taught() -> bool:
    try:
        from . import wake_voice

        return wake_voice.taught()
    except Exception:  # noqa: BLE001
        return False


def _sandbox() -> dict:
    """The sandbox's state, for Settings."""

    from . import sandbox

    return {"sandbox": sandbox.enabled(),
            "sandbox_auto_allow": sandbox.auto_allow(),
            "sandbox_backend": sandbox.backend(),
            "sandbox_image": sandbox.image(),
            "sandbox_missing": sandbox.missing()}


def _awake_state() -> dict:
    """Keeping the Mac awake, for Settings."""

    from . import awake

    return awake.state()


def _computer_use() -> dict:
    """Computer Use's state, for Settings: on or off, the stop keys, and
    what this computer lacks for it."""

    return {
        "computer_use": computeruse.enabled(),
        "computer_use_keys": computeruse.stop_keys(),
        "computer_use_mouse": computeruse.mouse_stops(),
        "computer_use_locked": computeruse.when_locked(),
        "computer_use_fast": computeruse.fast(),
        "computer_use_human": computeruse.human(),
        "computer_use_missing": computeruse.missing(),
    }


def _computer_kinds() -> dict:
    """What Flash can do on this computer, one by one, for Settings'
    switches, and which the user has switched off."""

    return {
        "computer_kinds": [
            {"name": kind, "title": computer.KINDS[kind][0],
             "what": computer.KINDS[kind][1]}
            for kind in computer.kinds()
        ],
        "computer_off": sorted(computer.switched_off()),
    }


def with_design_kit(page: bytes) -> bytes:
    """A page with the side panel's design tools in it, before its
    closing body tag, or at its end when it has none."""

    kit = (
        '<script id="flash-design-kit">'
        + DESIGN_KIT.read_text(encoding="utf-8")
        + "</script>"
    ).encode("utf-8")
    at = page.lower().rfind(b"</body>")
    return page[:at] + kit + page[at:] if at >= 0 else page + kit


# The only files served without the token: a stylesheet cannot send
# one, and there is nothing in a font to protect.
# What a page the agent sent may do: run its own scripts, forms, and
# pop-ups, all without the same-origin grant that would let it act as
# Flash.
HTML_SANDBOX = "sandbox allow-scripts allow-forms allow-popups allow-modals"
# The addresses the page answers to. Each serves the same page, which
# opens whatever the address names: a chat, a project, a settings tab.
PAGE_PATHS = re.compile(
    r"^/(?:c/[0-9a-f]{8}|p/[0-9a-f]{8}|projects|skills(?:/knowledge)?"
    r"|sparks|extensions(?:/(?:store|installed))?|devices|made"
    r"|briefing|x/[a-z0-9][a-z0-9_-]{0,63}/[a-z][a-z0-9_-]{0,31}"
    r"|settings(?:/(?:general|usage|memory|email|connectors|security"
    r"|people|developer))?)?"
    r"/?$"
)

OAUTH_PAGE = """<!doctype html><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Flash</title><body style="font:16px system-ui;background:#262624;
color:#f5f4ee;display:grid;place-items:center;height:100vh;margin:0">
<p>{said}</p><script>setTimeout(() => window.close(), 1500)</script>"""

STATIC = {"orbit.woff2": "font/woff2", "logo-icon.svg": "image/svg+xml"}

# Flash's own colour picker, opened in place of the system's by every colour
# field.
STATIC["colour.js"] = "text/javascript; charset=utf-8"

# Newsreader, the face the agent writes in: its replies and the
# documents it sends. Shipped with Flash so it reads the same offline.
STATIC.update({
    name: "font/woff2"
    for name in ("newsreader.woff2", "newsreader-italic.woff2")
})

# KaTeX, which turns the math in replies into MathML for the browser to
# draw with its own math font: just the script, shipped with Flash so
# math renders offline too. Served by exact name, and nothing else.
KATEX_TYPES = {".js": "text/javascript; charset=utf-8"}
STATIC.update({
    path.relative_to(WEB_DIR).as_posix(): KATEX_TYPES[path.suffix]
    for path in sorted((WEB_DIR / "katex").rglob("*"))
    if path.is_file() and path.suffix in KATEX_TYPES
})

# three.js and Flash's viewer on it, which draw the 3D models the agent
# makes: shipped with Flash too, and loaded only once a model is opened.
STATIC.update({
    path.relative_to(WEB_DIR).as_posix(): KATEX_TYPES[path.suffix]
    for path in sorted((WEB_DIR / "three").glob("*.js"))
})

# 3Dmol.js, which draws proteins and molecules in 3D in replies: shipped
# with Flash too (BSD licence, web/3dmol/LICENSE.txt), loaded only once a
# structure shows.
STATIC.update({
    path.relative_to(WEB_DIR).as_posix(): KATEX_TYPES[path.suffix]
    for path in sorted((WEB_DIR / "3dmol").glob("*.js"))
})

# Leaflet, which draws the maps in replies on OpenStreetMap's tiles: shipped
# with Flash (BSD licence, web/leaflet/LICENSE.txt), loaded once a map shows.
STATIC.update({
    "leaflet/leaflet.js": "text/javascript; charset=utf-8",
    "leaflet/leaflet.css": "text/css; charset=utf-8",
})

# jsQR, which reads the code from Open on phone on the expired page of a
# phone whose camera the page can't watch live: shipped with Flash
# (Apache licence, web/jsqr/LICENSE.txt), loaded only when scanning.
STATIC["jsqr/jsQR.js"] = "text/javascript; charset=utf-8"

# Mermaid, which draws the diagrams in replies and documents: shipped
# with Flash as well, and loaded only once a diagram shows.
STATIC.update({
    path.relative_to(WEB_DIR).as_posix(): KATEX_TYPES[path.suffix]
    for path in sorted((WEB_DIR / "mermaid").glob("*.js"))
})

# The sparks' fuzzy bodies, dyed each one's colour by the page, and what
# they can wear.
STATIC.update({
    path.relative_to(WEB_DIR).as_posix(): "image/webp"
    for path in sorted((WEB_DIR / "sparks").glob("*.webp"))
})

# The extension store's own catalog and its pictures, for when the one
# in Flash's repository can't be read (store.py).
STATIC.update({
    path.relative_to(WEB_DIR).as_posix(): {
        ".svg": "image/svg+xml", ".png": "image/png",
        ".jpg": "image/jpeg", ".webp": "image/webp",
        ".json": "application/json"}[path.suffix]
    for path in sorted((WEB_DIR / "store").glob("*"))
    if path.suffix in (".svg", ".png", ".jpg", ".webp", ".json")
})

# How often an idle event stream says it is still there. Proxies and
# some browsers drop a stream that has been silent for a minute.
PING_SECONDS = 15

# How long a question waits between checks that the turn was stopped.
ASK_POLL_SECONDS = 0.25

TITLE_CHARS = 48

MAX_BODY_BYTES = 1_000_000
# An upload arrives as base64 in JSON: a third bigger than the file.
MAX_UPLOAD_BODY = workspace.MAX_UPLOAD_BYTES * 4 // 3 + 64_000
# A screen recording carries its stills, and what the user said over it
# as 16 kHz 16-bit audio, besides the video.
MAX_NARRATION_BYTES = 16_000 * 2 * 60 * 5
MAX_RECORDING_BODY = (
    workspace.MAX_UPLOAD_BYTES
    + workspace.MAX_STILLS * workspace.MAX_STILL_BYTES
    + MAX_NARRATION_BYTES
) * 4 // 3 + 64_000
# What a recording sent with nothing typed asks for.
RECORDING_PROMPT = (
    "This is a screen recording of me doing something I want you to be "
    "able to do. Work out the procedure from it, step by step, and save "
    "it as a skill with skill_manage so you can do it for me next time. "
    "Ask me about anything you cannot tell from it."
)
# Voice from the page arrives as base64 16 kHz 16-bit mono audio, up to
# the longest turn the terminal's voice mode would record.
MAX_VOICE_BODY = (
    int(voice.MAX_TURN_SECONDS) * voice.SAMPLE_RATE * 2 * 4 // 3 + 64_000
)
# The most attachments one message carries.
MAX_ATTACHMENTS = 10
# How much of a block of pasted text goes to the model in the message
# itself; past it, the model is told where the rest is kept.
PASTE_INLINE_CHARS = 100_000

# Sub-agents: how often the watcher looks for finished ones, and how many
# times in a row it may wake a chat before waiting for the person, the
# same limit the terminal keeps.
WATCH_SECONDS = 0.5
# How many watch ticks apart it looks for a spark's report to post.
SPARK_POST_TICKS = 20
MAX_WAKES_IN_A_ROW = 3
WAKE_TEXT = "A sub-agent finished. Flash is reading what it found."

# A turn a save woke that finds nothing to do answers with only this.
QUIET_WORD = "NOTHING"
# How much of a saved document's change the model is shown.
SAVED_DIFF_CHARS = 12_000

# Search: how many chats come back, how many words a query may have,
# and how much of a message a result quotes around its match.
SEARCH_LIMIT = 40
SEARCH_TERMS = 8
SNIPPET_BEFORE = 50
SNIPPET_AFTER = 110
SEARCHED = ("user", "assistant", "thought")

# On a phone, the expired page scans the code from Open on phone on the
# computer, and signs in with it. Only a code for this same address is
# followed: one for anywhere else is turned down, so a code put in front
# of the camera cannot send the phone off to another site. With a camera
# it can use (a secure page), it watches live; otherwise it takes a photo.
SCAN_SCRIPT = r"""
(() => {
  const phone = matchMedia("(pointer: coarse)").matches
    || /Android|iPhone|iPad|iPod|Mobile/i.test(navigator.userAgent);
  if (!phone) return;
  document.body.classList.add("phone");
  const $ = (id) => document.getElementById(id);
  const said = $("said"), view = $("view");
  const video = view.querySelector("video");
  const tell = (text, bad) => {
    said.textContent = text;
    said.classList.toggle("bad", !!bad);
  };
  let stream = null, timer = 0, reader = null;

  // The link from the code, when it is Flash's sign-in link for this
  // very address: http(s), this host name, the top page, a token only.
  function signInLink(text) {
    let url;
    try { url = new URL(String(text || "").trim()); } catch { return null; }
    if (!/^https?:$/.test(url.protocol)) return null;
    const host = location.hostname.toLowerCase();
    if (url.hostname.toLowerCase() !== host) return "elsewhere";
    if (url.username || url.password) return null;
    if (url.pathname !== "/" || url.hash) return null;
    const keys = [...url.searchParams.keys()];
    const token = url.searchParams.get("token") || "";
    if (keys.length !== 1 || keys[0] !== "token") return null;
    if (!/^[A-Za-z0-9_-]{16,128}$/.test(token)) return null;
    return url.href;
  }

  function found(text) {
    const link = signInLink(text);
    if (link === "elsewhere") {
      tell("That code is for a different address. "
        + "Scan the code Flash shows for this one.", true);
      return false;
    }
    if (!link) {
      tell("That isn't Flash's sign-in code. "
        + "Scan the one in Open on phone.", true);
      return false;
    }
    stop();
    tell("Signing in…");
    location.replace(link);
    return true;
  }

  function loadReader() {
    if (reader) return reader;
    reader = new Promise((done, fail) => {
      const tag = document.createElement("script");
      tag.src = "/static/jsqr/jsQR.js";
      tag.onload = () => (window.jsQR
        ? done(window.jsQR) : fail(new Error("no reader")));
      tag.onerror = fail;
      document.head.appendChild(tag);
    });
    return reader;
  }

  async function readPixels(source, width, height) {
    const canvas = document.createElement("canvas");
    const scale = Math.min(1, 1280 / Math.max(width, height));
    canvas.width = Math.max(1, Math.round(width * scale));
    canvas.height = Math.max(1, Math.round(height * scale));
    const ctx = canvas.getContext("2d", { willReadFrequently: true });
    ctx.drawImage(source, 0, 0, canvas.width, canvas.height);
    const image = ctx.getImageData(0, 0, canvas.width, canvas.height);
    const jsQR = await loadReader();
    const code = jsQR(image.data, image.width, image.height,
      { inversionAttempts: "attemptBoth" });
    return code ? code.data : "";
  }

  function stop() {
    clearTimeout(timer);
    if (stream) stream.getTracks().forEach((t) => t.stop());
    stream = null;
    view.classList.remove("on");
  }

  async function watch() {
    try {
      stream = await navigator.mediaDevices.getUserMedia(
        { video: { facingMode: "environment" }, audio: false });
    } catch {
      tell("Flash couldn't use the camera. Take a photo of the code instead.");
      return $("photo").click();
    }
    video.srcObject = stream;
    view.classList.add("on");
    tell("Point the camera at the code on your computer.");
    await video.play().catch(() => {});
    const detector = "BarcodeDetector" in window
      ? new BarcodeDetector({ formats: ["qr_code"] }) : null;
    const look = async () => {
      if (!stream) return;
      try {
        if (video.videoWidth) {
          const text = detector
            ? ((await detector.detect(video))[0] || {}).rawValue
            : await readPixels(video, video.videoWidth, video.videoHeight);
          if (text && found(text)) return;
        }
      } catch {}
      timer = setTimeout(look, 250);
    };
    look();
  }

  $("scan-go").addEventListener("click", () => {
    tell("");
    const media = navigator.mediaDevices;
    if (window.isSecureContext && media && media.getUserMedia) watch();
    else $("photo").click();
  });
  $("scan-stop").addEventListener("click", () => { stop(); tell(""); });
  $("photo").addEventListener("change", async (event) => {
    const file = event.target.files && event.target.files[0];
    event.target.value = "";
    if (!file) return;
    tell("Reading the code…");
    try {
      const bitmap = await createImageBitmap(file);
      const text = await readPixels(bitmap, bitmap.width, bitmap.height);
      if (!text) {
        return tell("No code in that photo. "
          + "Try again, closer and straight on.", true);
      }
      found(text);
    } catch {
      tell("Flash couldn't read that photo. Try again.", true);
    }
  });
})();
"""

EXPIRED_PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Flash</title><style>
body{margin:0;min-height:100vh;display:grid;place-items:center;
background:#262624;color:#f5f4ef;font:15px/1.6 -apple-system,system-ui,
sans-serif;text-align:center;padding:24px;box-sizing:border-box}
@media (prefers-color-scheme:light){body{background:#faf9f5;color:#1f1e1d}}
h1{font-size:22px;margin:0 0 8px}p{margin:0;opacity:.7;max-width:420px}
code{font-size:13px}
#scan{display:none;margin-top:28px}
.phone #scan{display:block}
#scan button{font:inherit;font-weight:600;border:0;border-radius:12px;
padding:12px 20px;background:#d97757;color:#fff;cursor:pointer}
#scan .how{margin-top:12px;font-size:13px}
#scan .said{margin-top:12px;font-size:13px;opacity:1;min-height:1.6em}
#scan .said.bad{color:#e5534b}
#view{display:none;margin:16px auto 0;width:min(78vw,320px);aspect-ratio:1;
border-radius:16px;overflow:hidden;background:#000;position:relative}
#view.on{display:block}
#view video{width:100%;height:100%;object-fit:cover;display:block}
#view i{position:absolute;inset:14%;border:2px solid rgba(255,255,255,.85);
border-radius:12px}
#view+button{margin-top:12px}
#scan .quiet{background:transparent;color:inherit;opacity:.7;
font-weight:500;display:none}
#view.on+.quiet{display:inline-block}
#photo{display:none}</style></head><body><div>
<h1>This link has expired</h1>
<p>Flash makes a new link each time it starts. Open the one it printed
in your terminal, or run <code>flash --web</code> again.</p>
<div id="scan">
<button type="button" id="scan-go">Scan the code to sign in</button>
<p class="how">On your computer, open Flash and choose Open on phone,
then scan the code it shows.</p>
<div id="view"><video playsinline muted></video><i></i></div>
<button type="button" class="quiet" id="scan-stop">Cancel</button>
<input type="file" id="photo" accept="image/*" capture="environment">
<p class="said" id="said" role="status"></p>
</div>
</div><script>""" + SCAN_SCRIPT + """</script></body></html>"""

# For a browser signed out from Settings, Security.
SIGNED_OUT_PAGE = EXPIRED_PAGE.replace(
    "<h1>This link has expired</h1>", "<h1>This browser was signed out</h1>"
).replace(
    "Flash makes a new link each time it starts. Open the one it printed\n"
    "in your terminal, or run <code>flash --web</code> again.",
    "Someone signed it out from Flash's settings. To use Flash here again,\n"
    "open the link Flash printed in your terminal.",
)


# On a Flash shared by a team: signing in with a name and password, and
# joining with an invite (people.py). JOIN is set for an invite's link.
TEAM_PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Flash</title><style>
body{margin:0;min-height:100vh;display:grid;place-items:center;
background:#262624;color:#f5f4ef;font:15px/1.6 -apple-system,system-ui,
sans-serif;padding:24px;box-sizing:border-box}
@media (prefers-color-scheme:light){body{background:#faf9f5;color:#1f1e1d}
input{background:#fff!important;color:#1f1e1d!important}}
form{width:min(100%,360px);display:flex;flex-direction:column;gap:16px}
h1{font-size:22px;margin:0}p{margin:0;opacity:.7}
label{display:flex;flex-direction:column;gap:6px;font-size:13px;
font-weight:600}
input{font:inherit;font-weight:400;padding:10px 12px;border-radius:10px;
border:1px solid rgba(128,128,128,.4);background:#1f1e1d;color:#f5f4ef}
.row{display:flex;gap:12px;justify-content:flex-start;margin-top:4px}
button{font:inherit;font-weight:600;border:0;border-radius:12px;
padding:10px 18px;background:#d97757;color:#fff;cursor:pointer}
button:disabled{opacity:.6;cursor:default}
#said{min-height:1.6em;font-size:13px;opacity:1;color:#e5534b}
a{color:inherit}[hidden]{display:none!important}
</style></head><body><form id="f" autocomplete="on">
<h1 id="head">Sign in to Flash</h1>
<p id="sub">This Flash is shared by a team. Sign in with your name and
password.</p>
<label id="code-field" hidden>Invite code<input id="code"
autocomplete="off" spellcheck="false" maxlength="64"></label>
<label>Your name<input id="name" name="username" autocomplete="username"
required maxlength="40"></label>
<label>Password<input id="password" name="password" type="password"
autocomplete="current-password" required minlength="8"></label>
<label id="again-field" hidden>Password again<input id="again"
type="password" autocomplete="new-password" minlength="8"></label>
<div class="row"><button id="go">Sign in</button></div>
<p id="other"><a id="other-link" href="/join">Have an invite code? Join</a></p>
<p id="said" role="status"></p>
</form><script>
(() => {
  const given = new URLSearchParams(location.search).get("code") || "";
  const join = location.pathname === "/join";
  if (join) {
    const field = document.getElementById("code-field");
    field.hidden = !!given;
    document.getElementById("code").value = given;
    document.getElementById("code").required = !given;
    document.getElementById("other-link").textContent = "Already joined? Sign in";
    document.getElementById("other-link").href = "/signin";
    document.getElementById("head").textContent = "Join Flash";
    document.getElementById("sub").textContent = "You were invited to share this Flash with a team. Pick the name they will know you by, and a password of at least 8 characters.";
    document.getElementById("password").autocomplete = "new-password";
    document.getElementById("again-field").hidden = false;
    document.getElementById("again").required = true;
    document.getElementById("go").textContent = "Join";
  }
  const form = document.getElementById("f");
  form.onsubmit = async (e) => {
    e.preventDefault();
    const go = document.getElementById("go"), said = document.getElementById("said");
    said.textContent = "";
    if (join && document.getElementById("again").value !== document.getElementById("password").value) {
      said.textContent = "The two passwords don't match.";
      return;
    }
    go.disabled = true;
    try {
      const r = await fetch(join ? "/api/join" : "/api/signin", {
        method: "POST", credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ code: document.getElementById("code").value.trim(), name: document.getElementById("name").value, password: document.getElementById("password").value }),
      });
      const out = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(out.error || "That didn't work.");
      location.replace("/");
    } catch (error) { said.textContent = error.message; go.disabled = false; }
  };
})();
</script></body></html>"""  # noqa: E501


# For a browser that reached Flash under a name Flash doesn't answer to:
# the owner's own tunnel, before Flash is told its address.
MISDIRECTED_PAGE = """<!doctype html><html lang="en"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Flash</title><style>
body{{margin:0;min-height:100vh;display:grid;place-items:center;
background:#262624;color:#f5f4ef;font:15px/1.6 -apple-system,system-ui,
sans-serif;text-align:center;padding:24px;box-sizing:border-box}}
@media (prefers-color-scheme:light){{body{{background:#faf9f5;color:#1f1e1d}}}}
h1{{font-size:22px;margin:0 0 8px}}p{{margin:0;opacity:.7;max-width:420px}}
</style></head><body><div>
<h1>Flash doesn't know this address</h1>
<p>{said}</p>
</div></body></html>"""


# --- Events --------------------------------------------------------------


# How many of those notes are kept, and how much of each.
NOTES_KEPT = 50
NOTE_CHARS = 400


def shown_pending(pending: list) -> list[dict]:
    """What waits, as the pages list it: not the stretches of a sentence
    still being said, which the chat shows itself."""

    return [{k: v for k, v in p.items() if k != "hint"}
            for p in pending if not p.get("live")]


class Hub:
    """Every open page's event stream, fed from one place.

    Each event is numbered. A page asks for the state, then keeps only
    the live events numbered after it, so nothing is shown twice or
    lost in between.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        # Each open stream, and the signed-in browser it belongs to ("" for
        # one opened with the link's token itself).
        self._queues: dict[Queue, str] = {}
        self.seq = 0
        # What was worth telling the user lately, for a device that asks
        # rather than keeps a page open, a watch say: Flash's notifications,
        # a spark's mention, a reply finished, a question waiting.
        self.notes: deque = deque(maxlen=NOTES_KEPT)
        self.note_seq = 0
        # Told of each note as it is made, a phone's pushes say.
        self.listeners: list[Callable[[dict], None]] = []
        self.event_listener: Optional[Callable[[dict], None]] = None

    def note(self, kind: str, title: str, text: str, chat: str = "") -> None:
        with self._lock:
            self.note_seq += 1
            made = {
                "id": self.note_seq, "at": time.time(), "kind": kind,
                # A spoken reply's cues are the voice's, never shown.
                "title": " ".join(humanvoice.strip(str(title)).split())[:120],
                "text": humanvoice.strip(str(text)).strip()[:NOTE_CHARS],
                "chat": chat,
            }
            self.notes.append(made)
        for listener in list(self.listeners):
            try:
                listener(dict(made))
            except Exception:  # noqa: BLE001, S110 -- a listener's own fault
                pass

    def notes_after(self, since: int) -> dict:
        with self._lock:
            notes = [n for n in self.notes if n["id"] > since]
            last = self.note_seq
        if self.allows is not None:
            # Only those about chats the one asking may see.
            notes = [n for n in notes
                     if self.allows(None, {"type": "notify",
                                           "chat": n.get("chat") or ""})]
        return {"notes": notes, "last": last}

    def watched(self) -> bool:
        """Whether any page is open on this server to see an event."""

        with self._lock:
            return bool(self._queues)

    def listening(self, device: str) -> bool:
        """Whether the paired device DEVICE (its id) holds the event stream
        now: awake, so a signal reaches it at once."""

        with self._lock:
            owners = [o for o in self._queues.values() if o]
        if not device or self.device_of is None:
            return False
        return any(self.device_of(o) == device for o in owners)

    # Which paired device a browser key is, by its id ("" for a page, not a
    # device): set by the session, so an event "to" one device reaches only
    # it (and the pages, which show everything).
    device_of: Optional[Callable[[str], str]] = None
    # Whether the browser holding a key (None: whoever this thread works
    # for) may see an event: on a server shared by a team, one about a
    # chat goes only to the people who can see that chat (people.py).
    allows: Optional[Callable[[Optional[str], dict], bool]] = None

    def subscribe(self, owner: str = "") -> Queue:
        queue: Queue = Queue()
        with self._lock:
            self._queues[queue] = owner
        return queue

    def unsubscribe(self, queue: Queue) -> None:
        with self._lock:
            self._queues.pop(queue, None)

    def close(self) -> None:
        """End every open stream now, rather than at its next ping."""

        with self._lock:
            for queue in self._queues:
                queue.put(None)

    def end(self, owners) -> None:
        """End the streams of browsers just signed out: OWNERS are the
        hashes of their keys, as Access keeps them."""

        with self._lock:
            for queue, owner in self._queues.items():
                if owner and _hashed(owner) in owners:
                    queue.put(None)

    def owners(self) -> set:
        """The browsers with a stream open: the ones watching right now."""

        with self._lock:
            return set(self._queues.values())

    def publish(self, event: dict) -> dict:
        if event.get("type") == "notify":
            self.note("notify", str(event.get("title") or "Flash"),
                      str(event.get("text") or ""),
                      str(event.get("chat") or ""))
        elif event.get("type") == "ping":
            who = event.get("name") or "A spark"
            self.note("mention", f"{who} mentioned you",
                      str(event.get("text") or ""))
        to = str(event.get("to") or "")
        with self._lock:
            self.seq += 1
            event = {**event, "seq": self.seq}
            for queue, owner in self._queues.items():
                if to and owner and self.device_of is not None:
                    device = self.device_of(owner)
                    if device and device != to:
                        continue  # meant for another device
                if self.allows is not None and not self.allows(owner, event):
                    continue  # someone else's private chat or words
                queue.put(event)
        if self.event_listener is not None:
            try:
                self.event_listener(event)
            except Exception:  # noqa: BLE001, S110 -- optional delivery
                pass
        return event


@dataclass
class Chat:
    """One conversation: what the model sees, and what the page draws."""

    id: str
    title: str = "New chat"
    messages: list[dict] = field(default_factory=list)
    # What the page needs to draw the chat again after a reload. Tokens
    # are not kept one by one: a finished reply is kept whole.
    log: list[dict] = field(default_factory=list)
    # Per-caller snapshots of the actual results from this chat's agents.
    # Not included in its shared transcript or in model conversation data.
    agent_reports: dict = field(default_factory=dict)
    partial: str = ""
    thinking: str = ""
    busy: bool = False
    queued: bool = False
    # While queued: the title of a chat whose turn it is waiting for.
    waiting_for: str = ""
    # Messages sent while a turn was running, oldest first: each is
    # {"id", "text", "mode"}. A "steer" one goes to the model at the
    # running turn's next step; a "queue" one becomes the next turn.
    pending: list[dict] = field(default_factory=list)
    # Side questions answered while a turn ran, for the model at its next step:
    # (question, answer).
    asides: list = field(default_factory=list)
    stop: threading.Event = field(default_factory=threading.Event)
    # The turn running now came from voice mode: its reply is heard, so
    # the model is asked to keep it short and plain.
    heard: bool = False
    # How many tools the turn running now, or the last one, has begun.
    tools_begun: int = 0
    # The turn running now was asked to think harder: the model reasons
    # longer where it can, and is told to take its time.
    deep: bool = False
    # The turn running now turned its own thinking on (think_harder).
    thought_harder: bool = False
    # The user named it themselves: the model leaves the title alone.
    named: bool = False
    # Kept at the top of the list, under Pinned.
    pinned: bool = False
    # Out of the list, under Archived, until taken back out: kept whole.
    archived: bool = False
    # The model ended the spoken conversation this turn belongs to: voice
    # mode goes off once its reply is said.
    voice_ended: bool = False
    # The user saved a document in the side panel while a turn ran: the
    # next turn reads it, {"path", "name", "before", "text"}.
    saved_doc: Optional[dict] = None
    # The title its first message gave it, while the model may still
    # write a better one (see titles.py); "" once that is settled.
    auto_title: str = ""
    # The turn running now is one a save of this file woke: it may find
    # nothing in it to do, and then says so in a word nobody sees.
    quiet: str = ""
    created: float = field(default_factory=time.time)
    updated: float = field(default_factory=time.time)
    project: str = ""
    # The other projects it is listed in besides PROJECT, whose folder and
    # instructions it works with: it shows under each of them too.
    also: list[str] = field(default_factory=list)
    # The spark this chat is with, if any: it answers instead of Flash.
    spark: str = ""
    # Every version of a message that was edited, by the group its
    # versions share: what the chat was from that message on, in the log
    # and in what the model saw, with None for the version showing now.
    branches: dict[str, list] = field(default_factory=dict)
    # Its forks, by id: where each began (the fork it came from, and the
    # place in that one's log it kept up to) and, for every fork but the
    # one showing, its log, messages and edited versions, kept aside.
    # Empty until it is first forked; the first fork is "main".
    forks: dict[str, dict] = field(default_factory=dict)
    fork: str = ""
    # How much of its log the user has had open on the page: a reply
    # past that is one they have not read, for the briefing.
    seen: int = 0
    # The model it talks to; "" for Flash's default (MODEL).
    model: str = ""
    # A task handed over from a signed-in Flash. Keep its coding scope
    # and model choice across restarts, without storing connection keys.
    delegation_id: str = ""
    delegation_read_only: bool = False
    # Its own permission mode, for this chat only ("ask", "careful",
    # "auto" or "ultra"); "" goes by Flash's.
    mode: str = ""
    # The git worktree it works in instead of its project's folder, if
    # one was picked (worktrees.py).
    worktree: str = ""
    # Never written to disk, and nothing in it is learned from: gone when
    # deleted, when Flash stops, or after a quiet day (incognito.py).
    incognito: bool = False
    # On a Flash shared by a team (people.py): whose it is, "" for the
    # owner of Flash, and whether everyone on the team may see it and
    # write in it, or only that person.
    owner: str = ""
    shared: bool = False
    # Who asked for its latest turn, for one that carries on by itself.
    asked_by: str = ""
    # The shared device it is spoken at, and whether anything private has
    # been opened in it: whoever is at the device next starts another.
    device: str = ""
    opened_private: bool = False
    # Whether the user's health data was read in it (health.py): it is then
    # theirs alone, and what it says stays in it.
    health: bool = False

    def projects(self) -> list[str]:
        """Every project it is in, the one it works in first."""

        found = [self.project] if self.project else []
        return found + [p for p in self.also if p and p not in found]

    def summary(self) -> dict:
        count, running = agent_reports.counts(self.agent_reports)
        return {
            "agent_count": count,
            "agent_running": running,
            "id": self.id,
            "title": self.title,
            "busy": self.busy,
            "queued": self.queued,
            "waiting_for": self.waiting_for if self.queued else "",
            "pending": shown_pending(self.pending),
            "log": self.log,
            "partial": self.partial,
            "thinking": self.thinking,
            "project": self.project,
            "projects": self.projects(),
            "spark": self.spark,
            "updated": self.updated,
            "pinned": self.pinned,
            "archived": self.archived,
            # By the account it runs on (modelaccounts.py).
            "model": modelaccounts.shown(self.model),
            "mode": self.mode,
            "worktree": self.worktree,
            "incognito": self.incognito,
            **({"health": True} if self.health else {}),
            "forks": len(self.forks),
            "owner": self.owner or people.OWNER,
            "shared": self.shared,
            # What it is waiting for, while it is: a clock in the list.
            "waiting": [w.what for w in waits.for_chat(self.id)
                        if w.status == waits.WAITING],
        }

    def saved(self) -> dict:
        """What goes to disk: the conversation, not the moment."""

        return {
            "id": self.id,
            "title": self.title,
            "messages": self.messages,
            "log": self.log,
            **({"agent_reports": dict(self.agent_reports)}
               if self.agent_reports else {}),
            "created": self.created,
            "updated": self.updated,
            "project": self.project,
            "also": list(self.also),
            "spark": self.spark,
            "branches": self.branches,
            "named": self.named,
            "pinned": self.pinned,
            "archived": self.archived,
            "forks": self.forks,
            "fork": self.fork,
            "seen": self.seen,
            "model": self.model,
            "mode": self.mode,
            "worktree": self.worktree,
            **({"delegation_id": self.delegation_id,
                "delegation_read_only": self.delegation_read_only}
               if self.delegation_id else {}),
            **({"owner": self.owner} if self.owner else {}),
            **({"shared": True} if self.shared else {}),
            **({"asked_by": self.asked_by} if self.asked_by else {}),
            **({"at_device": self.device} if self.device else {}),
            **({"health": True} if self.health else {}),
        }

    @classmethod
    def restore(cls, data: dict) -> "Chat":
        return cls(
            id=data["id"],
            title=str(data.get("title") or "New chat"),
            messages=list(data.get("messages") or []),
            log=list(data.get("log") or []),
            agent_reports=agent_reports.restore(data.get("agent_reports")),
            created=float(data.get("created") or time.time()),
            updated=float(data.get("updated") or time.time()),
            project=str(data.get("project") or ""),
            also=[str(p) for p in data.get("also") or [] if p],
            spark=str(data.get("spark") or ""),
            branches=dict(data.get("branches") or {}),
            named=bool(data.get("named")),
            pinned=bool(data.get("pinned")),
            archived=bool(data.get("archived")),
            forks=dict(data.get("forks") or {}),
            fork=str(data.get("fork") or ""),
            seen=int(data.get("seen") or 0),
            model=str(data.get("model") or ""),
            mode=_chat_mode(data.get("mode")),
            delegation_id=str(data.get("delegation_id") or ""),
            delegation_read_only=bool(data.get("delegation_read_only")),
            worktree=str(data.get("worktree") or ""),
            owner=str(data.get("owner") or ""),
            shared=bool(data.get("shared")),
            asked_by=str(data.get("asked_by") or ""),
            device=str(data.get("at_device") or ""),
            health=data.get("health") is True,
        )


def _maker() -> str:
    """Who what is made now belongs to: the person this thread works
    for on a Flash shared by a team, "" for the owner of Flash."""

    person = people.current()
    return "" if person in (None, people.OWNER) else person


def _project(project_id: str) -> Optional["workspace.Project"]:
    """The project PROJECT_ID, if whoever this thread works for may see
    it."""

    found = workspace.project(project_id)
    if found is None or not people.can_see(found.owner, found.shared):
        return None
    return found


def arg_on(value: Any) -> bool:
    return str(value).strip().lower() in ("1", "true", "on", "yes")


BRIEF_CHATS = 200
BRIEF_CHARS = 2000


def chats_brief(session: "Session") -> list[dict]:
    """The chats whoever asks may see, newest first, each with its last
    reply, to be found by."""

    asks = {a.chat for a in list(session.asks.values())}
    found = sorted((c for c in list(session.chats.values())
                    if session.visible(c) and not c.archived
                    and not c.incognito and not c.health and c.log),
                   key=lambda c: c.updated, reverse=True)[:BRIEF_CHATS]
    rows = []
    for chat in found:
        said = next((str(e.get("text") or "") for e in reversed(chat.log)
                     if e.get("type") == "assistant"
                     and str(e.get("text") or "").strip()), "")
        rows.append({
            "id": chat.id, "title": chat.title, "updated": chat.updated,
            "busy": bool(chat.busy or chat.queued), "asks": chat.id in asks,
            "reply": said.strip()[:BRIEF_CHARS],
        })
    return rows


def visible_projects() -> list["workspace.Project"]:
    if people.own_folder_only():
        return []
    return [p for p in workspace.projects()
            if people.can_see(p.owner, p.shared)]


def set_chat_projects(session: "Session", chat: Chat, ids: Any) -> dict:
    """Put CHAT in the projects IDS names, the first the one it works in
    (its folder and instructions), the rest only listing it too. An
    empty list takes it out of them all. Raises ValueError for one that
    is not there."""

    if isinstance(ids, str):
        ids = [ids]
    wanted: list[str] = []
    for key in ids if isinstance(ids, (list, tuple)) else []:
        key = str(key or "").strip()
        if not key or key in wanted:
            continue
        if _project(key) is None:
            raise ValueError(f"There is no project {key!r}.")
        wanted.append(key)
    home = wanted[0] if wanted else ""
    if home != chat.project:
        # A worktree belongs to the folder it was made from.
        chat.worktree = ""
    chat.project = home
    chat.also = wanted[1:]
    session.save(chat)
    session.hub.publish({"type": "chats", "chat": chat.id})
    return {"project": chat.project, "projects": chat.projects()}


def _changeable(found: "workspace.Project") -> bool:
    """Whether whoever this thread works for may change project FOUND:
    their own, or a shared one when they are an admin."""

    mine = (found.owner or people.OWNER) == (people.current() or people.OWNER)
    return mine or (found.shared and people.is_admin())


def merge_projects(session: "Session", source: "workspace.Project",
                   into: str, preview: bool = False) -> dict:
    """Merge project SOURCE into the project INTO names, so it is one
    project: SOURCE's chats, sparks, teams and scheduled tasks are in it
    after, with SOURCE's folders, instructions and memory, and SOURCE is
    no longer listed. Nothing is deleted: no chat, no file, no folder.
    PREVIEW only says what would move. Raises ValueError for a merge
    that cannot be made, before anything changes."""

    target = _project(into)
    if target is None:
        raise ValueError("Pick the project to merge it into.")
    if not _changeable(target):
        raise ValueError("Only the person who made that project can "
                         "merge into it.")
    try:
        merged = workspace.merged_project(source.id, target.id)
    except workspace.WorkspaceError as exc:
        raise ValueError(str(exc)) from None

    with people.acting(None):
        moving = [c for c in session.chats.values()
                  if source.id in c.projects()]
    their_sparks = [s for s in sparks.all_sparks()
                    if source.id in (s.project, *s.more_projects)]
    from . import workbench  # deferred: the page's tasks, not every turn

    their_tasks = [t for t in workbench.tasks()
                   if t.get("project") == source.id]
    try:
        remembered = len(memory.list_memory(memory.project_path(source.id)))
    except ValueError:
        remembered = 0
    said = {
        "from": {"id": source.id, "name": source.name},
        "into": {"id": target.id, "name": target.name},
        "chats": sum(1 for c in moving if c.log),
        "sparks": len(their_sparks),
        "tasks": len(their_tasks),
        "memories": remembered,
        "folders": merged.folders,
        "instructions": merged.instructions != target.instructions,
        # A team member could see SOURCE and cannot see TARGET.
        "private_now": source.shared and not target.shared,
    }
    if preview:
        return said

    # Everything that names SOURCE moves first, while both are listed:
    # a merge stopped halfway leaves SOURCE there, smaller, never a chat
    # in a project that is gone.
    for chat in moving:
        now: list[str] = []
        for project_id in chat.projects():
            project_id = target.id if project_id == source.id else project_id
            if project_id not in now:
                now.append(project_id)
        # A worktree stays: it was made from a folder TARGET takes in now.
        chat.project, chat.also = now[0], now[1:]
        # Not session.save: moved is not changed, and the list keeps
        # its order.
        if chat.log and not chat.incognito:
            workspace.save_chat(chat.saved())
    sparks.move_project(source.id, target.id)
    workbench.move_project(source.id, target.id)
    from . import bringover  # deferred: only an import needs it

    with contextlib.suppress(OSError):
        bringover.move_project(source.id, target.id)
    try:
        made = workspace.merge_projects(source.id, target.id)
    except workspace.WorkspaceError as exc:
        raise ValueError(str(exc)) from None

    session.hub.publish({"type": "projects",
                         "merged": {"from": source.id, "into": target.id}})
    session.hub.publish({"type": "chats"})
    return {**said, "project": asdict(made)}


def _int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _chat_mode(said: Any) -> str:
    """A chat's own permission mode, as kept: one there is, or ""."""

    said = str(said or "").strip().lower()
    return said if said in _tools().TURN_MODES else ""


def turn_person(chat: Chat) -> Optional[str]:
    """Who CHAT's turn running now is for, on a Flash shared by a team:
    whoever sent its message, whoever asked last for a turn nobody sent, or
    the chat's own person. None (Flash itself) with no team."""

    if not people.enabled():
        return None
    return (extensions.turn_from.get(chat.id) or {}).get("person") \
        or chat.asked_by or chat.owner or people.OWNER


def turn_voice(session: "Session", chat: Chat) -> Optional[dict]:
    """When only a voice at a shared device says who CHAT's turn is for,
    what people.by_voice() gives its tools; None for someone signed in."""

    asked = extensions.turn_from.get(chat.id) or {}
    if not people.enabled() or not asked.get("by_voice"):
        return None
    return {
        "device": str(asked.get("called") or asked.get("name") or "a device"),
        "said": str(asked.get("said") or ""),
        "strong": bool(asked.get("strong")),
        "ask": lambda what, question="": session.ask_on_own_screen(
            chat, what, question),
    }


def _owner_asks(chat: Chat) -> bool:
    """Whether CHAT's turn running now is the owner's own: not a team
    member's, and not said by a voice Flash knows is someone else's."""

    person = turn_person(chat)
    if person is not None and person != people.OWNER:
        return False
    if (extensions.turn_from.get(chat.id) or {}).get("by_voice"):
        return False
    speaker = (extensions.turn_from.get(chat.id) or {}).get("speaker")
    return not isinstance(speaker, dict) or bool(
        speaker.get("owner") or speaker.get("trusted"))


def turn_mode(chat: Chat, person: Optional[str]) -> str:
    """The mode CHAT's turn goes by for PERSON: its own, held to what the
    owner lets members use."""

    if person is None:
        return chat.mode
    from . import ai  # deferred: ai imports half of Flash

    if (extensions.turn_from.get(chat.id) or {}).get("by_voice"):
        # Whoever it sounds like: no more than a member's.
        person = people.GUEST
    return people.mode_for(person, chat.mode, ai.mode())


def chat_model(chat: Optional[Chat]) -> str:
    """The model CHAT talks to: its own, or Flash's default."""

    from . import ai  # deferred: ai imports half of Flash

    return modelaccounts.shown(
        (chat.model if chat is not None else "") or ai.Config.model or "")


@dataclass
class Ask:
    id: str
    chat: str
    question: str
    answer: Optional[str] = None
    done: threading.Event = field(default_factory=threading.Event)
    # Why the user said no, when they said.
    why: str = ""
    # The message the question asks to send, as a draft the page shows
    # to be changed first, and as the user sent it, when they changed it.
    draft: Optional[dict] = None
    edited: Optional[dict] = None
    # The standing rule an Always allow beside it would keep (rules.py),
    # and the rule kept, when the user pressed it.
    rule: Optional[dict] = None
    kept: Optional[dict] = None
    # Only for a screen the person it is for is signed in on: a voice at a
    # device asked for something private to them.
    own_screen: bool = False


# Events that are part of the conversation and drawn again on reload.
# The rest (tokens, status) only matter to a page that is watching.
KEPT = {
    "user", "assistant", "tool", "result", "diff", "ask", "answered",
    "error", "stats", "note", "thought", "file", "plan", "browser", "wait",
    "seen", "debate", "course", "chess", "guide", "call", "canvas", "chatmsg",
}


# How a steering message reaches the model: marked, so it reads as the
# user redirecting the work in progress rather than a new request.
STEER_NOTE = "[Sent while you were working. Take it into account from here.]"

# Carry the token, and the browsers signed in with it, from a server to
# the one that replaces it after an update, across the exec that starts
# the new version.
# This run of Flash, in a word the page can compare: a restart keeps the
# same port and link, so the page tells the new Flash from the old by it.
BOOT = secrets.token_hex(8)
TOKEN_ENV = "FLASH_WEB_TOKEN"  # nosec B105 -- a variable name
# Where this Flash's web API is, for an extension's programs: with the token,
# a tool can ask Flash things (its paired devices) and signal its device.
URL_ENV = "FLASH_WEB_URL"
BROWSERS_ENV = "FLASH_WEB_BROWSERS"

# The most browsers kept signed in at once: past it, the one seen least
# recently is signed out. And how much of a browser's own description
# is kept.
MAX_BROWSERS = 50
# At a device everyone uses: how long someone's conversation is picked up
# where it was, how long a visitor's is (the next one is somebody else),
# and how soon after a reply a word too short to tell a voice by is still
# taken as the same person going on.
DEVICE_TALK_SECONDS = 10 * 60
VISITOR_TALK_SECONDS = 45
FOLLOW_SECONDS = 15
# How long Flash waits for a yes on somebody's own screen.
OWN_SCREEN_SECONDS = 120
# A voice this far past its threshold, in its own usual spread, is a clear
# match by itself.
STRONG_VOICE = 0.5

# On a Flash shared by a team, news about no chat in particular: what a
# device everyone uses hears, what a member's page does, and what is only
# for the panels it belongs to. Any other kind is for who runs Flash.
DEVICE_EVENTS = frozenset((
    "clock", "voice-state", "now-playing", "music", "server-stopping",
    "status", "chats"))
MEMBER_EVENTS = DEVICE_EVENTS | frozenset((
    "browsers", "projects", "people", "skills", "extensions",
    "extension-updated", "course-changed", "update", "voice-end",
    "voice-words", "user"))
SPARK_EVENTS = frozenset((
    "sparks", "team-chat", "spark-ring", "spark-ring-end", "ping"))
OWNER_EVENTS = frozenset((
    "notify", "calendar", "inbox", "briefing", "whiteboard", "widgets"))
AGENT_CHARS = 300


# Remembered browsers. Off, a browser stays signed in until Flash
# stops, and every new Flash needs its link opened again. On (Settings,
# Security), a browser that opened the link once is remembered on disk,
# by a hash of its cookie's key, never the key, and opens Flash at its
# plain address from then on, until it is signed out or REMEMBER_DAYS go
# by without it.
REMEMBER_SETTING = "WEB_REMEMBER_BROWSERS"
REMEMBER_DAYS = 180


def remembering() -> bool:
    return os.environ.get(REMEMBER_SETTING, "").strip().lower() in (
        "1", "true", "on", "yes",
    )


def _remembered_path() -> Path:
    return workspace.FLASH_DIR / "web-browsers.json"


def _hashed(key: str) -> str:
    """What is kept of a cookie's key: enough to know it again, and
    nothing that would let a reader of the file sign in with it."""

    return hashlib.sha256(key.encode("utf-8", "replace")).hexdigest()


def _read_remembered() -> dict:
    try:
        found = json.loads(_remembered_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(found, dict):
        return {}
    stale = time.time() - REMEMBER_DAYS * 86400
    return {
        key: value for key, value in found.items()
        if isinstance(value, dict) and value.get("id")
        and float(value.get("seen") or 0) > stale
    }


def forget_remembered() -> None:
    """Remember no browser on disk; those signed in now stay so until
    Flash stops."""

    with contextlib.suppress(OSError):
        _remembered_path().unlink()


class Access:
    """Who may use Flash.

    The link Flash prints carries a token. A browser that opens it is
    signed in: it gets a cookie of its own, a random key recorded here,
    by its hash, so each browser can be signed out by itself. A new
    token ends the link, and with it the way back in for a browser
    signed out.
    """

    def __init__(
        self,
        token: str = "",  # nosec B107 -- empty means make a new one
        browsers: Optional[dict] = None,
    ) -> None:
        self._lock = threading.Lock()
        self.token = token if len(token) >= 16 else secrets.token_urlsafe(24)
        # key -> {id, agent, address, since, seen}. The key is the
        # cookie's secret; the id is what the page may see and name.
        self._browsers: dict[str, dict] = dict(browsers or {})
        # Keys signed out, so their browser is told why it is locked out.
        self._gone: set[str] = set()

    @classmethod
    def kept(cls) -> "Access":
        """What a restart handed over, or a fresh start without it."""

        token = os.environ.pop(TOKEN_ENV, "")
        try:
            browsers = json.loads(os.environ.pop(BROWSERS_ENV, "") or "{}")
        except ValueError:
            browsers = {}
        if not token or not isinstance(browsers, dict):
            browsers = {}
        kept = _read_remembered() if remembering() else {}
        kept.update({
            key: value for key, value in browsers.items()
            if isinstance(value, dict) and value.get("id")
        })
        return cls(token, kept)

    def remember(self) -> None:
        """Write the signed-in browsers down, if they are remembered."""

        if not remembering():
            return
        with self._lock:
            data = json.dumps(self._browsers)
        path = _remembered_path()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            partial = path.with_suffix(".json.partial")
            partial.write_text(data, encoding="utf-8")
            with contextlib.suppress(OSError):
                os.chmod(partial, 0o600)
            paths.replace(partial, path)
        except OSError:
            pass

    def hand_over(self) -> None:
        """Leave all this where the restarted Flash will look for it."""

        os.environ[TOKEN_ENV] = self.token
        with self._lock:
            os.environ[BROWSERS_ENV] = json.dumps(self._browsers)

    def token_matches(self, given: Optional[str]) -> bool:
        if not given:
            return False
        return secrets.compare_digest(
            given.encode("utf-8", "replace"), self.token.encode()
        )

    def browser(self, key: str, address: str,
                user_agent: str = "") -> Optional[dict]:
        """The signed-in browser holding KEY, now marked as seen. A paired
        device that never said what it is (paired before Flash asked) says
        it now, from USER_AGENT."""

        if not key:
            return None
        with self._lock:
            found = self._browsers.get(_hashed(key))
            if found is not None:
                found["seen"] = time.time()
                found["address"] = address
                if (not found.get("product") and DEVICE_AGENT in user_agent
                        and DEVICE_AGENT in found.get("agent", "")):
                    found["product"] = device_product(user_agent)
        # Check the credential generation outside Access's lock. A password
        # reset can also race a remembered-browser write or a new sign-in.
        return found if self._credentials_current(found) else None

    @staticmethod
    def _credentials_current(found: Optional[dict]) -> bool:
        if found is None:
            return False
        person = str(found.get("person") or "")
        return str(found.get("credential_version") or "") == \
            people.credential_version(person)

    def _seal(self, person: str, extension: str) -> str:
        message = f"{person}\n{extension}"
        # Existing extension tokens stay valid until this account is reset.
        version = people.credential_version(person)
        if version:
            message += f"\n{version}"
        return hmac.new(self.token.encode(), message.encode(),
                        hashlib.sha256).hexdigest()

    def by_id(self, browser_id: str) -> dict:
        """The signed-in browser or device the page knows as BROWSER_ID, as
        a copy ({} for none)."""

        with self._lock:
            return next((dict(b) for b in self._browsers.values()
                         if b["id"] == browser_id), {})

    def token_for(self, person: str, extension: str) -> str:
        """A token for a program of EXTENSION's at work on PERSON's turn: it
        reaches Flash as them, and never as the owner."""

        return f"for.{person}.{extension}.{self._seal(person, extension)}"

    def token_person(self, given: Optional[str]) -> tuple[str, str]:
        """(person, extension) for a token token_for made; ("", "") for
        anything else."""

        parts = str(given or "").split(".")
        if len(parts) != 4 or parts[0] != "for":
            return "", ""
        if not hmac.compare_digest(
                parts[3].encode("utf-8", "replace"),
                self._seal(parts[1], parts[2]).encode()):
            return "", ""
        return parts[1], parts[2]

    def set_shared(self, browser_id: str, on: bool) -> bool:
        """The paired device BROWSER_ID is everyone's in the place (ON), or
        its owner's own."""

        with self._lock:
            found = [b for b in self._browsers.values()
                     if b["id"] == browser_id
                     and DEVICE_AGENT in b.get("agent", "")]
            if not found:
                return False
            found[0]["shared"] = bool(on)
        self.remember()
        return True

    def about(self, key: str) -> dict:
        """The signed-in browser holding KEY, as a copy ({} for none)."""

        if not key:
            return {}
        with self._lock:
            found = dict(self._browsers.get(_hashed(key)) or {})
        return found if self._credentials_current(found) else {}

    def apns_device(self, fingerprint: str) -> dict:
        """Check the exact remembered credential, without keeping its key."""
        with self._lock:
            found = dict(self._browsers.get(fingerprint) or {})
        return found if found and self._credentials_current(found) else {}

    def signed_out(self, key: str) -> bool:
        with self._lock:
            return bool(key) and _hashed(key) in self._gone

    def sign_in(self, address: str, agent: str, product: str = "",
                extension: str = "", person: str = "",
                app: bool = False) -> str:
        """Sign a browser in, and give back the key for its cookie.
        PRODUCT: what a paired device says it is ("watchOS", "FlashBot/0.1");
        EXTENSION: the one whose code it paired with, whose device it is;
        PERSON: who on a team signed in with it ("" for the owner);
        APP: it said it is software (an app), not a device of its own."""

        key = secrets.token_urlsafe(24)
        now = time.time()
        version = people.credential_version(person)
        with self._lock:
            self._browsers[_hashed(key)] = {
                "id": secrets.token_hex(4),
                "agent": agent[:AGENT_CHARS],
                "address": address,
                "since": now,
                "seen": now,
                **({"product": product[:AGENT_CHARS]} if product else {}),
                **({"ext": extension[:64]} if extension else {}),
                **({"app": True} if app else {}),
                **({"person": person}
                   if person and person != people.OWNER else {}),
                **({"credential_version": version} if version else {}),
            }
            while len(self._browsers) > MAX_BROWSERS:
                stalest = min(
                    self._browsers, key=lambda k: self._browsers[k]["seen"]
                )
                self._drop(stalest)
        self.remember()
        return key

    def _drop(self, key: str) -> None:
        del self._browsers[key]
        self._gone.add(key)

    def rename(self, browser_id: str, name: str) -> bool:
        """Give the browser the page knows as BROWSER_ID a name of the
        user's own, or its own description back when NAME is empty."""

        name = " ".join(str(name or "").split())[:DEVICE_NAME_CHARS]
        with self._lock:
            found = [b for b in self._browsers.values()
                     if b["id"] == browser_id]
            for b in found:
                if name:
                    b["name"] = name
                else:
                    b.pop("name", None)
        if found:
            self.remember()
        return bool(found)

    def set_desk(self, browser_id: str, on: bool) -> bool:
        """The paired device BROWSER_ID is the one on the user's desk (ON),
        or not: voice mode on this computer talks through that one of its
        kind (a robot), so asking at the desk doesn't answer in another
        room. One of each kind at most."""

        with self._lock:
            found = [b for b in self._browsers.values()
                     if b["id"] == browser_id]
            if not found:
                return False
            kind = device_kind(found[0].get("product", ""))
            for b in self._browsers.values():
                if device_kind(b.get("product", "")) == kind:
                    b.pop("desk", None)
            if on:
                found[0]["desk"] = True
        self.remember()
        return True

    def desk(self, kind: str = "") -> str:
        """The id of the device of KIND on the user's desk, or ""."""

        with self._lock:
            for b in self._browsers.values():
                if b.get("desk") and (
                    not kind or device_kind(b.get("product", "")) == kind
                ):
                    return b["id"]
        return ""

    def sign_out(self, browser_id: str) -> list[str]:
        """Sign out the browser the page knows as BROWSER_ID."""

        with self._lock:
            keys = [
                k for k, b in self._browsers.items() if b["id"] == browser_id
            ]
            for key in keys:
                self._drop(key)
        self.remember()
        return keys

    def sign_out_person(self, person: str) -> list[str]:
        """Sign out every browser PERSON signed in with."""

        with self._lock:
            keys = [k for k, b in self._browsers.items()
                    if b.get("person") == person]
            for key in keys:
                self._drop(key)
        self.remember()
        return keys

    def sign_out_others(self, keep: str) -> list[str]:
        """Sign out every browser but KEEP's, and end the link.

        A browser that still had the old link could otherwise just open
        it again. The one asking stays signed in by its cookie.
        """

        mine = _hashed(keep) if keep else ""
        with self._lock:
            keys = [k for k in self._browsers if k != mine]
            for key in keys:
                self._drop(key)
            self.token = secrets.token_urlsafe(24)
        self.remember()
        return keys

    def new_token(self) -> str:
        """End the link and make another. Signed-in browsers stay."""

        with self._lock:
            self.token = secrets.token_urlsafe(24)
            return self.token

    def listing(self, current: str, watching: set,
                only: Optional[Callable[[dict], bool]] = None) -> list[dict]:
        """The signed-in browsers, as the page shows them, newest first;
        those ONLY says yes to, when it is given."""

        person = people.current()
        own_only = people.enabled() and not people.can_view_people(person)
        with self._lock:
            items = [(k, b) for k, b in self._browsers.items()
                     if (not own_only or
                         (b.get("person") or people.OWNER) == person)
                     and (only is None or only(b))]
        mine = _hashed(current) if current else ""
        live = {_hashed(w) for w in watching if w}
        shown = [
            {
                "id": b["id"],
                "device": b.get("name") or describe_agent(b.get("agent", "")),
                "named": bool(b.get("name")),
                "kind": describe_agent(b.get("agent", "")),
                "phone": _is_phone(b.get("agent", "")),
                "paired": DEVICE_AGENT in b.get("agent", ""),
                # What a paired device is: "watch", "robot", or "device".
                "product": device_kind(b.get("product", ""))
                if DEVICE_AGENT in b.get("agent", "") else "",
                "address": b.get("address", ""),
                "here": _is_loopback(b.get("address", "")),
                "since": b.get("since", 0),
                "seen": b.get("seen", 0),
                "current": key == mine,
                "active": key in live,
                "desk": bool(b.get("desk")),
                # On a Flash shared by a team: it is everyone's.
                "shared": shared_device(b),
                # The extension it paired through, and what it said it is
                # (for one paired before codes were each extension's own).
                "extension": b.get("ext", ""),
                "said": b.get("product", "")
                if DEVICE_AGENT in b.get("agent", "") else "",
                # It said, as it paired, that it is software (an app).
                "app": bool(b.get("app")),
                # Who on a team it is, "" for the owner's own.
                "person": people.name_of(b["person"])
                if b.get("person") else "",
            }
            for key, b in items
        ]
        shown.sort(key=lambda b: (not b["current"], -b["since"]))
        return shown


def shared_device(b: dict) -> bool:
    """Whether the signed-in device B is one everyone in the place uses, on
    a Flash shared by a team: a robot is until the owner says it is only
    theirs, any other device only when they say so. Its key is then
    nobody's: who is talking to it is told by their voice."""

    if not people.enabled() or DEVICE_AGENT not in b.get("agent", ""):
        return False
    said = b.get("shared")
    return said if isinstance(said, bool) \
        else device_kind(b.get("product", "")) == "robot"


# Checked in order: several browsers name the ones they are built on.
# The longest name the user can give a signed-in device.
DEVICE_NAME_CHARS = 40
# How long a pairing code lasts, and how many wrong tries end it.
PAIR_SECONDS = 300
PAIR_TRIES = 5
# Where a device listens to find Flash on its network while it pairs.
PAIR_BEACON_PORT = 7435
# What a paired device's requests say they are, so the list of
# signed-in devices can name it.
DEVICE_AGENT = "FlashDevice/"

# Public addresses of the owner's own: a tunnel or a forwarded port they
# run outside Flash, comma separated. A request that comes in under one
# is let in like one to this machine, and devices are told it as one
# more way to reach Flash.
OWN_ADDRESS_SETTING = "FLASH_PUBLIC_ADDRESS"


def own_address(typed: str) -> str:
    """TYPED as a public address, "https://name" or "http://name:port",
    or "" for nothing typed. Raises ValueError for what is not one."""

    text = typed.strip()
    if not text:
        return ""
    if "://" not in text:
        text = "https://" + text
    parts = urlparse(text)
    host = (parts.hostname or "").lower()
    if parts.scheme.lower() not in ("http", "https") or not host:
        raise ValueError(f"{typed.strip()!r} isn't an address, like "
                         "https://flash.example.com.")
    port = parts.port
    scheme = parts.scheme.lower()
    if port in (None, 443 if scheme == "https" else 80):
        return f"{scheme}://{host}"
    return f"{scheme}://{host}:{port}"


def own_addresses() -> list[str]:
    """The owner's own public addresses, as kept; a broken one skipped."""

    found: list[str] = []
    for part in os.environ.get(OWN_ADDRESS_SETTING, "").split(","):
        try:
            url = own_address(part)
        except ValueError:
            continue
        if url and url not in found:
            found.append(url)
    return found


def own_hosts() -> set[str]:
    """What the Host header says for a request through one of them."""

    hosts: set[str] = set()
    for url in own_addresses():
        parts = urlparse(url)
        name = parts.hostname or ""
        default = 443 if parts.scheme == "https" else 80
        port = parts.port or default
        hosts.add(f"{name}:{port}")
        if port == default:
            hosts.add(name)
    return hosts


class Pairing:
    """Short codes a device types in to be signed in, like a browser.

    A device with no camera for the QR code, and no good way to type a
    long link, gets six digits to type instead. Each extension that
    brings a device has a code of its own (and there is one for no
    extension in particular), so a device paired with the TV's code is
    the TV extension's. A code ends when it is used, after five minutes,
    or after five wrong tries at any code, which leaves a guesser one
    chance in two hundred thousand for each code out.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        # extension ("" for none): [code, until, tries]
        self._codes: dict[str, list] = {}
        self._announcing = False
        self._announce_until = 0.0

    # The code for no extension in particular, as it was before each had
    # its own.
    @property
    def code(self) -> str:
        return self._codes.get("", ["", 0.0, 0])[0]

    @property
    def until(self) -> float:
        return self._codes.get("", ["", 0.0, 0])[1]

    @until.setter
    def until(self, when: float) -> None:
        with self._lock:
            if "" in self._codes:
                self._codes[""][1] = when

    def _prune(self) -> None:
        now = time.time()
        for ext in [e for e,
                    c in self._codes.items() if not c[0] or now > c[1]]:
            del self._codes[ext]

    def waiting(self) -> bool:
        """Whether any code is out and still good."""

        with self._lock:
            self._prune()
            return bool(self._codes)

    def live(self) -> dict:
        """Each extension's code still out: {extension: {code, expires}}."""

        with self._lock:
            self._prune()
            return {e: {"code": c[0], "expires": c[1]} for e,
                    c in self._codes.items()}

    def announce(self, port: int, seconds: float = 0) -> None:
        """While a code or an explicitly opened link is waiting, say once
        a second, to this network
        only, that Flash is here and on which port, so a device being
        set up (a robot with no phone to type an address on) can find
        it. Says nothing else: the code is still typed in by hand."""

        with self._lock:
            self._announce_until = max(self._announce_until,
                                       time.monotonic() + seconds)
            if self._announcing:
                return
            self._announcing = True

        def say() -> None:
            message = f"FLASH-PAIR {port}".encode()
            try:
                with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as out:
                    out.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                    while self.waiting() or (
                            time.monotonic() < self._announce_until):
                        try:
                            out.sendto(message, ("255.255.255.255",
                                                 PAIR_BEACON_PORT))
                        except OSError:
                            pass  # no network for now: try again in a second
                        time.sleep(1)
            except OSError:
                pass
            finally:
                with self._lock:
                    self._announcing = False

        threading.Thread(target=say, name="pair-beacon", daemon=True).start()

    def start(self, extension: str = "") -> dict:
        with self._lock:
            self._prune()
            taken = {c[0] for e, c in self._codes.items() if e != extension}
            code = f"{secrets.randbelow(10 ** 6):06d}"
            while code in taken:
                code = f"{secrets.randbelow(10 ** 6):06d}"
            until = time.time() + PAIR_SECONDS
            # And whose device it will be: whoever asked for the code.
            self._codes[extension] = [code, until, 0, _maker()]
            return {"code": code, "expires": until, "extension": extension}

    def cancel(self, extension: str = "") -> None:
        with self._lock:
            self._codes.pop(extension, None)

    def take(self, given: str) -> Optional[str]:
        """Whose code GIVEN is (an extension's name, or "" for none), the
        code then used up; None for no code at all."""

        found = self.take_for(given)
        return None if found is None else found[0]

    def take_for(self, given: str) -> Optional[tuple[str, str]]:
        """As take, with who asked for the code ("" for the owner)."""

        given = "".join(ch for ch in str(given) if ch.isdigit())
        with self._lock:
            self._prune()
            for ext, c in list(self._codes.items()):
                if secrets.compare_digest(given.encode(), c[0].encode()):
                    del self._codes[ext]
                    return ext, (c[3] if len(c) > 3 else "")
            # a wrong try counts against every code out
            for ext, c in list(self._codes.items()):
                c[2] += 1
                if c[2] >= PAIR_TRIES:
                    del self._codes[ext]
            return None


_BROWSER_NAMES = (
    ("Edg/", "Edge"), ("OPR/", "Opera"), ("Vivaldi/", "Vivaldi"),
    ("SamsungBrowser/", "Samsung Internet"), ("Firefox/", "Firefox"),
    ("FxiOS/", "Firefox"), ("CriOS/", "Chrome"), ("EdgiOS/", "Edge"),
    ("Chrome/", "Chrome"), ("Safari/", "Safari"),
)
_SYSTEM_NAMES = (
    ("iPhone", "iPhone"), ("iPad", "iPad"), ("Android", "Android"),
    ("Windows", "Windows"), ("CrOS", "ChromeOS"), ("Mac OS X", "macOS"),
    ("Macintosh", "macOS"), ("Linux", "Linux"),
)


def device_product(user_agent: str) -> str:
    """What a paired device says it is, after "FlashDevice/1.0": "watchOS",
    "FlashBot/0.1"."""

    return user_agent.split(DEVICE_AGENT, 1)[1].partition(" ")[2].strip() \
        if DEVICE_AGENT in user_agent else ""


def _device_id(session: Any, browser: str, given: str) -> str:
    """A paired device's id, from its id or its name."""

    return _device(session, browser, given)["id"]


def _device(session: Any, browser: str, given: str) -> dict:
    """A paired device as the Devices page lists it, by its id or name."""

    given = str(given or "").strip()
    paired = [b for b in session.access.listing(browser, session.hub.owners())
              if b.get("paired")]
    for b in paired:
        if b["id"] == given:
            return b
    wanted = given.lower()
    named = [b for b in paired if str(b.get("device", "")).lower() == wanted] \
        or [b for b in paired if wanted and wanted in
            str(b.get("device", "")).lower()]
    if len(named) == 1:
        return named[0]
    if not named and not wanted:
        robots = [b for b in paired if b.get("product") == "robot"]
        if len(robots) == 1:
            return robots[0]
    raise ValueError(f"No one paired device called {given!r}." if given
                     else "Which device?")


def _device_setup(session: Any, browser: str, arg: str, body: dict) -> dict:
    """A device plugged into this computer, given the Wi-Fi and signed in
    (command "device-setup"): wifi (the Wi-Fi this computer is on, to
    fill in), offer (body extension, wifi, password), status (key), and
    for the extension's helper take (key) and report (key, state, line)."""

    from . import device_setup, devices

    key = str(body.get("key") or "")
    if arg == "status":
        return device_setup.status(key)
    if browser and session._device_id(browser):
        raise ValueError("A paired device can't set up another.")
    if arg == "wifi":
        return {"wifi": devices.current_wifi()}
    if arg == "offer":
        ext_name = str(body.get("extension") or "")
        ext = extensions.find(ext_name)
        device = getattr(ext, "device", None) if ext else None
        if device is None or not getattr(device, "usb_setup", False):
            raise ValueError(
                f"{ext_name or 'That extension'} can't set up a device over "
                "USB.")
        server = ""
        if getattr(session, "lan", False) and getattr(session, "port", 0):
            found = lan_addresses()
            if found:
                server = f"http://{found[0]}:{session.port}"
        wifi = str(body.get("wifi") or "")
        here = bool(body.get("from_computer"))
        # Read from this computer: no password comes from the page at all.
        typed = "" if here else str(body.get("password") or "")
        device_setup.check(wifi, typed, server)
        made = device_setup.offer(
            ext.name, wifi, typed, server,
            session.pairing.start(ext.name)["code"] if server else "",
            pending=here)
        session.pairing.announce(session.port)  # as when a code is made
        signal = {"type": "extension-signal", "name": ext.name,
                  "signal": "usb-setup", "data": {"key": made["key"]}}
        if not here:
            session.hub.publish(signal)
            return made

        def read() -> None:
            device_setup.report(
                made["key"], "working",
                "Reading the Wi-Fi password. Allow it if this computer "
                "asks.")
            try:
                found = devices.wifi_password(wifi)
            except ValueError as exc:
                device_setup.report(made["key"], "failed", str(exc))
                return
            ready = device_setup.fill(made["key"], found)
            del found  # only the setup holds it, until the helper takes it
            if ready:
                device_setup.report(made["key"], "working",
                                    "Read it. Sending it to the robot...")
                session.hub.publish(signal)

        threading.Thread(target=read, name="wifi-password",
                         daemon=True).start()
        return made
    if browser:
        # The Wi-Fi password goes only to Flash's own helpers.
        raise ValueError("Only the extension's helper takes a setup.")
    if arg == "take":
        given = device_setup.take(key)
        if given is None:
            raise ValueError("That setup is gone. Start it again.")
        return given
    if arg == "report":
        device_setup.report(key, str(body.get("state") or ""),
                            str(body.get("line") or ""))
        return {"ok": True}
    raise ValueError("device-setup: wifi, offer, status, take or report.")


def managed_tunnel_address(session: Any) -> str:
    """The active Flash-managed internet tunnel, not a tailnet address.

    Separate from addresses (which include private Tailscale DNS and IP
    routes and owner-supplied HTTPS addresses). Never include credentials.
    """
    found = getattr(session, "tunnel", None)
    host = getattr(found, "host", "")
    return f"https://{host}" if host and found.verified else ""


def pairing_local_addresses(session: Any) -> list[str]:
    """Numeric addresses a nearby device can use, without tunnel URLs.

    Only advertise when the server listens on the network. The existing
    address list also contains public names, tailnet and virtual routes;
    those remain available separately.
    """
    port = getattr(session, "port", 0)
    if not getattr(session, "lan", False) or not port:
        return []
    found = []
    for address in lan_addresses():
        try:
            ip = ipaddress.IPv4Address(address)
        except ValueError:
            continue
        if (ip.is_loopback or ip.is_link_local or ip.is_unspecified
                or ip.is_multicast or ip in _TAILNET):
            continue
        url = f"http://{ip}:{port}"
        if url not in found:
            found.append(url)
    return found


def devices_page(session: Any, browser: str) -> dict:
    """What the Devices page shows (see command "devices")."""

    listed = [b for b in session.access.listing(browser, session.hub.owners())
              if b["paired"]]
    installed = extensions.installed()
    # Software, not a device: one that said so as it paired, or one an
    # extension says is an app ("kind": "app"). Listed apart, as apps.
    apps_of = {ext.name for ext in installed
               if getattr(getattr(ext, "device", None), "kind", "") == "app"}
    apps = [dict(b, software=True) for b in listed
            if b.get("app") or b.get("extension") in apps_of]
    listed = [b for b in listed if b["id"] not in {a["id"] for a in apps}]
    codes = session.pairing.live()
    claimed: set = set()
    groups = []
    for ext in installed:
        device = getattr(ext, "device", None)
        # An app that pairs itself through its link has no place to set
        # up here; once paired it is listed with the others.
        if device is None or getattr(device, "pair_link", ""):
            continue
        words = [w.lower() for w in device.matches]
        mine = [
            b for b in listed
            if b["extension"] == ext.name or (
                not b["extension"] and words
                and any(w in b["said"].lower() for w in words))
        ]
        claimed |= {b["id"] for b in mine}
        panels = getattr(getattr(ext, "ui", None), "panels", None) or []
        groups.append({
            "extension": ext.name,
            "label": device.label,
            "about": ext.description,
            "connect": device.connect,
            "app": device.app,
            "icon": device.icon,
            "usb_setup": bool(getattr(device, "usb_setup", False)),
            "panel": panels[0].id if panels else "",
            # Every page of the extension's own, each at its address, so
            # a phone or any other screen can open them the same way.
            "pages": [{"id": p.id, "label": p.label, "icon": p.icon,
                       "route": f"/x/{ext.name}/{p.id}"} for p in panels],
            "code": codes.get(ext.name),
            "devices": mine,
        })
    return {
        "groups": groups,
        "apps": apps,
        "other": [b for b in listed if b["id"] not in claimed],
        "addresses": session.addresses(),
        "local_addresses": pairing_local_addresses(session),
        "lan": bool(getattr(session, "lan", False)),
        "port": getattr(session, "port", 0),
    }


def pair_itself(session: Any, ext: Any) -> dict:
    """A fresh code for EXT's device, handed to its app on this computer
    through the link the extension declared, so the app pairs itself."""

    made = session.pairing.start(ext.name)
    address = f"http://127.0.0.1:{session.port or DEFAULT_PORT}"
    link = ext.device.pair_link
    open_app_link(link.replace("{address}", quote(address, safe=""))
                  .replace("{code}", quote(made["code"], safe="")))
    return made


def auto_pair(session: Any, only: str = "") -> None:
    """Each installed app that pairs itself through its link and has no
    device paired yet is handed a code (ONLY: that extension alone). An
    app that isn't on this computer just doesn't answer."""

    listed = session.access.listing("", set())
    have = {b.get("extension") for b in listed if b.get("paired")}
    for ext in extensions.installed():
        device = getattr(ext, "device", None)
        if device is None or not getattr(device, "pair_link", ""):
            continue
        if (only and ext.name != only) or ext.name in have:
            continue
        try:
            pair_itself(session, ext)
        except OSError:
            continue


def _auto_pair_quietly(session: Any, only: str = "") -> None:
    try:
        auto_pair(session, only)
    except Exception:  # noqa: BLE001, S110 -- pairing by link is a nicety
        pass


def open_app_link(link: str) -> None:
    """Opens an app's own link on this computer, in the background where
    the system allows (so Flash's window stays in front)."""

    if sys.platform == "darwin":
        argv = ["open", "-g", link]
    elif os.name == "nt":
        os.startfile(link)  # type: ignore[attr-defined]  # nosec B606
        return
    else:
        argv = ["xdg-open", link]
    subprocess.Popen(argv, stdout=subprocess.DEVNULL,  # nosec B603
                     stderr=subprocess.DEVNULL)


def device_kind(product: str) -> str:
    """"watch", "robot", "tv" or "device", from what a paired device says it
    is, so each extension lists only its own (a robot is no watch)."""

    said = product.lower()
    if "googletv" in said or "androidtv" in said:
        return "tv"
    if "watchos" in said or "watch" in said:
        return "watch"
    if "flashbot" in said or "robot" in said:
        return "robot"
    return "device"


def describe_agent(agent: str) -> str:
    """ "Firefox on Windows", from what a browser says it is."""

    if DEVICE_AGENT in agent:
        named = agent.split(DEVICE_AGENT, 1)[1].partition(" ")[2].strip()
        return named or "Paired device"
    name = next((n for mark, n in _BROWSER_NAMES if mark in agent), "")
    system = next((n for mark, n in _SYSTEM_NAMES if mark in agent), "")
    if name and system:
        return f"{name} on {system}"
    return name or system or "Unknown browser"


def _is_phone(agent: str) -> bool:
    return any(mark in agent for mark in ("iPhone", "Android", "Mobile"))


def _is_loopback(address: str) -> bool:
    try:
        return ipaddress.ip_address(address).is_loopback
    except ValueError:
        return False


# The most of an update's output the page is sent: the end is what
# explains a failure.
UPDATE_LOG_LINES = 200


class Updates:
    """Checking for a newer Flash, and installing it, for the page.

    The same check and the same install as /update in the terminal; the
    difference is that the page watches the progress as events instead
    of a spinner. What's installed is the global Flash, the one the
    `flash` command runs everywhere on this computer, from the channel
    Dev builds picks: releases, or the dev branch.
    """

    def __init__(self, hub: "Hub") -> None:
        self.hub = hub
        self.lock = threading.Lock()
        self.latest: Optional[str] = None
        self.checked = False
        # What the last check found: see updater.status.
        self.found: dict = {}
        # Counts checks, so one that comes back after a newer one (Dev
        # builds switched meanwhile) is let go.
        self.checks = 0
        # idle, checking, updating, updated, failed, or restarting.
        self.state = "idle"
        self.step = ""
        self.message = ""
        self.log: list[str] = []
        # Whether a finished update can restart into the new version
        # from the page (see Session.restart).
        self.can_restart = False
        # What is running now, in a few words each (set by the Session):
        # a finished update restarts by itself only when it is nothing.
        self.running_now: Callable[[], list[str]] = list
        # Called once an update finishes well (set by the Session).
        self.after: Optional[Callable[[], None]] = None
        # Restart by itself once nothing is running, as the user asked.
        self.when_done = False
        # The branches Flash's repository has, as the last look found
        # them, for the branch picker: releases and dev until then.
        self.branches: list[str] = []
        self.automatic = False
        self.auto_failed = False
        self.waiting = False
        self.wait_blockers: list[str] = []
        self.wait_cancel = threading.Event()
        self.wait_note = ""
        self.auto_cleanup: Optional[Callable[[], None]] = None

    def snapshot(self) -> dict:
        have = updater.installed()
        wanted = updater.channel()
        found = self.found if self.found.get("channel") == wanted else {}
        return {
            "current": __version__,
            "latest": self.latest,
            "available": bool(found.get("available")),
            "label": found.get("label", ""),
            "switching": bool(found.get("switching")),
            "checked": self.checked and bool(found),
            "channel": wanted,
            "dev_builds": wanted == updater.DEV,
            # The branch picker: what is followed, and what there is.
            "branch": wanted,
            "picked": updater.picked_branch(),
            "branches": self._branch_list(wanted),
            "installed_branch": have["branch"],
            "installed_commit": updater.short(have["commit"]),
            "global": updater.running_globally(),
            "state": self.state,
            "step": self.step,
            "message": self.message,
            "log": self.log[-UPDATE_LOG_LINES:],
            "can_restart": self.can_restart,
            # Only after an update: what a restart now would stop.
            "running": (self._running() if self.state == "updated"
                        and self.can_restart else []),
            "when_done": self.when_done,
            "automatic": updater.auto_update(),
            "auto_running": self.automatic,
            "waiting": self.waiting,
            "wait_blockers": list(self.wait_blockers),
            "auto_failed": self.auto_failed,
            "auto_reason": (updater.auto_update_reason() if self.can_restart
                            else "Requires a standalone Flash host."),
        }

    def _branch_list(self, wanted: str) -> list[str]:
        found = list(self.branches) or [updater.RELEASES, updater.DEV]
        # The one followed is always there to show, found or not.
        if wanted not in found:
            found.append(wanted)
        return updater.order_branches(found)

    def look_for_branches(self) -> list[str]:
        """Ask the repository which branches it has now."""

        found = updater.remote_branches()
        if found:
            with self.lock:
                self.branches = found
        return self._branch_list(updater.channel())

    def set_branch(self, name: str) -> None:
        """Follow NAME, a branch the repository has, then look at it."""

        name = (name or "").strip()
        if name in ("releases", "release"):
            name = updater.RELEASES
        known = self.branches or updater.remote_branches() or []
        if known and name not in known:
            raise ValueError(f"Flash's repository has no branch {name!r}.")
        updater.set_branch(name)
        with self.lock:
            if known:
                self.branches = updater.order_branches(known)
            self.message = ""
        self.check_in_background()

    def _running(self) -> list[str]:
        try:
            return list(self.running_now())
        except Exception:  # noqa: BLE001 -- a guess is no reason to fail
            return []

    def _publish(self) -> None:
        self.hub.publish({"type": "update", "update": self.snapshot()})

    def check(self) -> None:
        """Ask GitHub what the channel's newest is. A failed check
        leaves what an earlier one found."""

        with self.lock:
            if self.state in ("updating", "restarting"):
                return
            self.state = "checking"
            self.checks += 1
            mine = self.checks
        self._publish()

        found = updater.status()
        # The branch picker's list, looked at with every check.
        branches = updater.remote_branches()

        with self.lock:
            if branches:
                self.branches = branches
            if mine != self.checks:
                return
            if found["ok"]:
                self.found = found
                self.latest = found["latest"]
                self.checked = True
                self.message = ""
            else:
                self.message = (
                    "Could not check for updates: no network, or GitHub "
                    "did not answer."
                )
            self.state = "idle"
        self._publish()

    def check_in_background(self) -> None:
        threading.Thread(target=self.check, daemon=True).start()

    def set_dev(self, on: bool) -> None:
        """Dev builds on or off, then a fresh look at that channel."""

        updater.set_dev_builds(on)
        with self.lock:
            self.message = ""
        self.check_in_background()

    def start(self, before_install=None, after_install=None,
              branch=None) -> None:
        """Install the newest version, on a thread of its own.

        Unattended installation stages its download, then obtains a
        maintenance window, unlike the explicitly requested manual path.
        """

        with self.lock:
            if self.state in ("updating", "restarting"):
                raise ValueError("An update is already running.")
            self.state = "updating"
            self.checks += 1  # a network check may still be returning
            self.automatic = before_install is not None
            self.waiting = False
            self.wait_blockers = []
            self.wait_cancel.clear()
            self.wait_note = ""
            self.auto_failed = False
            self.step = "Starting"
            self.message = ""
            self.log = []
        self._publish()
        threading.Thread(target=self._install,
                         args=(before_install, after_install, branch),
                         daemon=True).start()

    def _install(self, before_install=None, after_install=None,
                 branch=None) -> None:
        def on_step(label: str) -> None:
            self.step = label
            self._publish()

        def on_output(line: str) -> None:
            self.log.append(line)
            del self.log[:-UPDATE_LOG_LINES]
            self._publish()

        reserved = False

        def gate(source: str, commit: str) -> bool:
            nonlocal reserved
            self.waiting = True
            on_step("Downloaded; checking for ongoing work")
            try:
                reserved = before_install(source, commit)
                return reserved
            finally:
                with self.lock:
                    self.waiting = False
                    self.wait_blockers = []
                self._publish()

        try:
            ok, message = updater.perform_update(
                on_step=on_step, on_output=on_output,
                branch=branch or updater.channel(),
                **({"before_install": gate} if before_install else {}),
            )
        except Exception as exc:  # noqa: BLE001 -- shown, never raised
            ok, message = False, f"Update failed: {exc}"

        with self.lock:
            self.state = "updated" if ok else "failed"
            self.step = ""
            self.message = self.wait_note or message
            if ok:
                # What is installed now is what the channel had.
                self.latest = self.latest or __version__
                if self.found:
                    self.found = {**self.found, "available": False,
                                  "switching": False}
        self._publish()
        if before_install is not None:
            if not reserved:
                # The user disabled it, changed channels, or the download
                # changed. Never change the installation after that.
                if message.startswith("Automatic update deferred"):
                    self.state = "idle"
            try:
                if ok and reserved and after_install is not None:
                    after_install()
            except Exception as exc:  # noqa: BLE001 -- shown to the user
                self.state = "failed"
                self.message = f"Could not restart after the update: {exc}"
            finally:
                if reserved:
                    maintenance.release()
                if self.auto_cleanup is not None:
                    self.auto_cleanup()
                self.automatic = False
                # A failed install/restart requires human attention. A
                # failed download can safely be retried next hour.
                self.auto_failed = reserved and self.state == "failed"
                self._publish()
        elif ok and self.after is not None:
            self.after()

    def restarting(self) -> None:
        with self.lock:
            self.state = "restarting"
            self.message = ""
            self.when_done = False
        self._publish()


# Chats' turns at once, unless FLASH_PARALLEL_CHATS says another number:
# 1 puts them back in a line, one at a time.
PARALLEL_CHATS = 4
PARALLEL_CHATS_MOST = 16


def parallel_chats() -> int:
    try:
        wanted = int(os.environ.get("FLASH_PARALLEL_CHATS")
                     or PARALLEL_CHATS)
    except ValueError:
        wanted = PARALLEL_CHATS
    return max(1, min(PARALLEL_CHATS_MOST, wanted))


class Turns:
    """The chats whose turns are running, and the folder they share.
    Every method but the constructor is called with COND held."""

    def __init__(self) -> None:
        self.cond = threading.Condition()
        # chat id -> (chat, folder key: "" for Flash's own folder)
        self.running: dict[str, tuple[Chat, str]] = {}
        # Where the process was before the running turns' folder.
        self._before = ""

    def room_for(self, key: str) -> bool:
        if not self.running:
            return True
        if len(self.running) >= parallel_chats():
            return False
        return not self.other_folder(key)

    def other_folder(self, key: str) -> bool:
        return any(k != key for _, k in self.running.values())

    def blocking(self, key: str) -> Optional["Chat"]:
        """The running chat a turn in KEY's folder waits for."""

        for chat, k in self.running.values():
            if k != key:
                return chat
        return self.any_running()

    def any_running(self) -> Optional["Chat"]:
        for chat, _ in self.running.values():
            return chat
        return None

    def enter(self, chat: "Chat", key: str, folder: Optional[str]) -> None:
        if not self.running and folder:
            self._before = os.getcwd()
            os.chdir(folder)
        self.running[chat.id] = (chat, key)

    def leave(self, chat: "Chat") -> None:
        gone = self.running.pop(chat.id, None)
        if gone is not None and not self.running and gone[1] \
                and self._before:
            with contextlib.suppress(OSError):
                os.chdir(self._before)
            self._before = ""


class Session:
    """Every chat, and the one turn allowed to run at a time.

    One at a time because a local backend generates one reply at a
    time anyway, and because the plan, the undo history, and the
    confirmation setting are shared by the whole of Flash.
    """

    def __init__(self, hub: Optional[Hub] = None,
                 watch: bool = True) -> None:
        """WATCH False makes one that changes settings only (the
        terminal's /settings): it leaves waits for the real one to watch."""

        from . import uninstall_ui

        self.hub = hub or Hub()
        self.lan = False
        self.ui_uninstall_standalone = False
        self.uninstall_confirmation = uninstall_ui.Confirmation()
        self.pending_uninstall = None
        # Documents the user edited in the page since each chat's last
        # turn: chat id -> the paths, told to the model with its next
        # message so it reads them again rather than writing over them.
        self.edited: dict[str, list[str]] = {}
        # What the page's music player plays: {"id", "title", "playing"}.
        self.music: dict = {}
        # An agent's edit to a file shown as a document reaches the page
        # as it lands.
        livedocs.listen(self.document_changed)
        # The voice models are being downloaded for the page: the first
        # use's pair, or one model picked in Settings, (kind, name).
        self.voice_setup = False
        self.voice_job: Optional[tuple[str, str]] = None
        # The live words last told for each voice turn heard by the
        # page's microphone, so each change is told once (_voice_words).
        self.voice_words: dict[str, tuple[str, bool]] = {}
        self.voice_words_lock = threading.Lock()
        # Sentences Flash acts on while they are still being said, for a
        # chat's whiteboard (livetalk.Lines).
        self.lines = livetalk.Lines()
        # The tools of each spoken conversation, by its chat, and how long
        # its turns took (quicktalk).
        self.kits: dict[str, quicktalk.Kit] = {}
        self.times = quicktalk.Times()
        # Set to call off whichever of those is running.
        self.voice_stop = threading.Event()
        # "Hey Flash" heard on this computer's own microphone, with no
        # page open, when switched on. Started with the server.
        self.always = heyflash.Listener(self)
        # How the user sounds in voice mode, against how they usually do.
        self.ear = humanvoice.Ear()
        # What a spoken turn's model hears with it and the user never
        # sees: how they sounded, what was said to them already.
        self.voice_notes: dict[str, str] = {}
        # A package Flash needs, installed from a button in the page, its
        # lines sent to every page as they come.
        # Meetings being recorded, a piece at a time from the page.
        self.meetings = meeting.Meetings()
        self.installer = installer.Installer(
            lambda said: self.hub.publish({"type": "install", **said})
        )
        # The link's token and the browsers signed in with it. A server
        # restarted after an update takes over the old one's (Server).
        self.access = Access()
        self.hub.device_of = self._device_id
        self.hub.allows = self._allows
        from . import apns

        self.apns = apns.Delivery(self)
        self.hub.event_listener = self.apns.enqueue
        # The code a device types in to sign in (see Pairing).
        self.pairing = Pairing()
        # Tells whoever started Flash its new link, once the old one is
        # ended. Set by whatever runs the server (see _attach).
        self.relink: Optional[Callable[[], None]] = None
        self.updates = Updates(self.hub)
        self.updates.running_now = self.running_now
        self.updates.after = self.after_update
        # An extension fetched and shown, waiting for the user's yes:
        # (id, checkout, source). One at a time.
        self.staged: Optional[tuple[str, Path, str]] = None
        # Starts this same `flash --web` again, as whatever version is
        # installed now. Only a server that owns its process can: one
        # beside a terminal session would take the session down with it.
        self.restart: Optional[Callable[..., None]] = None
        # Opens the server again listening on the network, or not. Set
        # by whatever runs the server (see _attach).
        self.switch_lan: Optional[Callable[[bool], None]] = None
        # Flash on a public address, through a tunnel service, while the
        # user has it on; and the port it forwards to (see _attach).
        self.tunnel = tunnel.Tunnel()
        self.port = 0
        # What /tunnel-check/ answers to while Flash makes sure it can be
        # reached through a new tunnel; "" the rest of the time.
        self.tunnel_nonce = ""
        self.chats: dict[str, Chat] = {
            data["id"]: Chat.restore(data)
            for data in workspace.load_chats()
        }
        self.asks: dict[str, Ask] = {}
        self.email_composers: dict[str, dict] = {}
        # Whose a file kept for a chat is, asked of the chats.
        rules_of_access.shows = self.shows_file
        # The chats whose turns are running, and the folder each runs in.
        self.turns = Turns()
        self._lock = threading.Lock()
        # Which chat started each sub-agent, and how many times in a row
        # each chat has been woken for one, with no message in between.
        self.agents: dict[str, str] = {}
        self.wakes: dict[str, int] = {}
        # Chats another chat started or messaged (start_chat,
        # message_chat): which chat to tell when each answers, and how
        # much of its log that chat has been told of.
        self.handoffs: dict[str, str] = {}
        self.handoff_seen: dict[str, int] = {}
        # Debates being argued now, by id: their chat, how to stop it,
        # and what the user has said to steer it, not yet taken in.
        self.debating: dict[str, dict] = {}
        # A canvas op waiting for the page's answer, by its nonce: set
        # when the answer is in ("done"), and the answer ("out").
        self.canvas_waits: dict[str, dict] = {}
        # Each running turn's message: where it is in the chat's log, and
        # what the model was given, so a turn that fails can be taken
        # back out and tried again.
        self.started: dict[str, int] = {}
        self.asked: dict[str, dict] = {}
        # Chats whose turn broke on a model call, with what it had done
        # kept: Retry asks the model again from there, rather than running
        # the whole turn over. The answering spark's id, or "" for Flash.
        self.resumable: dict[str, str] = {}
        self._watching: Optional[threading.Thread] = None
        # What each extension's waiting update asks for more, once said.
        self.update_asked: dict[str, list] = {}
        # One at a time, so a report is never posted twice.
        self._posting = threading.Lock()
        self._stop_watching = threading.Event()
        self._auto_updating: Optional[threading.Thread] = None
        self.spark_keeper: Optional[maintenance.Keeper] = None
        self._workbench_thread: Optional[threading.Thread] = None
        # Waits being checked now, on threads of their own.
        self._checking: set[str] = set()
        # Waits set before a restart carry on.
        if watch and waits.waiting():
            self.ensure_watching()

    # Chats ---------------------------------------------------------

    def device_extension(self, key: str) -> Optional[str]:
        """For the paired device holding KEY: the extension it paired
        through ("" for none), whose own cues it is sent. None for a page,
        which is sent replies as written and hides their cues itself."""

        found = self.access.about(key) if key else {}
        if DEVICE_AGENT not in found.get("agent", ""):
            return None
        return str(found.get("ext") or "")

    def replies_lately(self, chats: int = 4, each: int = 3) -> list[str]:
        """The latest replies, as written, cues and all, the newest first:
        what a device reads out was shown it without them."""

        newest = sorted(list(self.chats.values()),
                        key=lambda c: c.updated, reverse=True)[:chats]
        out: list[str] = []
        for chat in newest:
            if chat.partial:
                out.append(chat.partial)
            out += [str(e.get("text") or "") for e in reversed(chat.log[-40:])
                    if e.get("type") == "assistant"][:each]
        return out

    def keeps_here(self, said: str) -> bool:
        """Whether SAID, about to be read aloud, is out of an answer about
        the user's health, which they keep from a voice that doesn't run on
        this computer."""

        if not remote_speech.enabled("tts"):
            return False
        from . import health

        if health.settings()["elsewhere"]:
            return False

        def plain(text: Any) -> str:
            return "".join(c for c in str(text or "").lower() if c.isalnum())

        words = plain(humanvoice.strip(said))
        return bool(words) and any(
            words in plain(humanvoice.strip(text))
            for chat in list(self.chats.values()) if chat.health
            for text in (chat.partial, *(
                e.get("text") for e in chat.log[-60:]
                if e.get("type") == "assistant")))

    def _device_id(self, key: str) -> str:
        """The id of the paired device holding KEY, or "" for a page."""

        found = self.access.about(key)
        return (
            found.get("id", "")
            if DEVICE_AGENT in found.get("agent", "")
            else ""
        )

    def person_of(self, key: Optional[str]) -> Optional[str]:
        """Who the browser holding KEY is, on a Flash shared by a team:
        a person's id, or people.OWNER for one signed in with Flash's own
        link; people.GUEST for a device everyone uses. None (no key):
        whoever this thread works for."""

        if key is None:
            return people.current()
        about = self.access.about(key)
        # A missing (or just revoked) browser key is not the owner's key.
        if key and not about:
            return ""
        if shared_device(about):
            return people.GUEST
        return about.get("person") or people.OWNER

    def _allows(self, key: Optional[str], event: dict) -> bool:
        """Whether the browser holding KEY may see EVENT (Hub.allows)."""

        if not people.enabled():
            return True
        person = self.person_of(key)
        # A stream whose key was revoked must not fall back to the owner
        # while it is being closed (for example during a password reset).
        if key and not person:
            return False
        if "heard_by" in event:
            # What someone said, as they say it: theirs alone.
            return person == event["heard_by"]
        chat_id = str(event.get("chat") or "")
        chat = self.chats.get(chat_id)
        about = self.access.about(key) if key else {}
        if key and shared_device(about):
            return self._device_hears(about, chat_id, chat, event)
        if person in (None, people.OWNER):
            return chat is None or people.can_see(chat.owner, chat.shared,
                                                  person)
        if chat_id:
            # Including that a chat they could not see is gone.
            return chat is not None and people.can_see(
                chat.owner, chat.shared, person)
        kind = str(event.get("type") or "")
        if kind in SPARK_EVENTS:
            return rules_of_access.has_panel("sparks", person)
        if kind in OWNER_EVENTS:
            return rules_of_access.has_panel("briefing", person)
        return people.role_of(person) == people.ADMIN or \
            kind in MEMBER_EVENTS

    def _device_hears(self, about: dict, chat_id: str,
                      chat: Optional[Chat], event: dict) -> bool:
        """Whether a device everyone uses hears EVENT: the chats spoken at
        it, and what is meant for it. Nobody's notifications, and no
        question that is for a screen of someone's own."""

        if event.get("own_screen"):
            return False
        if chat_id:
            return chat is not None and chat.device == about.get("id")
        kind = str(event.get("type") or "")
        if kind in ("extension-signal", "extension-setting"):
            return event.get("name") == self.device_extension_name(about)
        return kind in DEVICE_EVENTS

    @staticmethod
    def device_extension_name(about: dict) -> str:
        """The extension whose device ABOUT is, by its name; "" for none."""

        ext = asked_on.device_extension(str(about.get("ext") or ""),
                                        str(about.get("product") or ""))
        return ext.name if ext is not None else ""

    def visible(self, chat: Chat) -> bool:
        """Whether whoever this thread works for may see CHAT."""

        if people.device():
            # A device everyone uses: only what is spoken at it.
            return chat.device == people.device()
        return people.can_see(chat.owner, chat.shared)

    def shows_file(self, file_id: str, person: str) -> bool:
        """Whether a chat PERSON can see has the attached or shown file
        FILE_ID in it."""

        for chat in list(self.chats.values()):
            if not people.can_see(chat.owner, chat.shared, person):
                continue
            for entry in list(chat.log):
                if entry.get("id") == file_id:
                    return True
                if any(isinstance(f, dict) and f.get("id") == file_id
                       for f in entry.get("files") or []):
                    return True
        return False

    def device_chat(self, about: dict, person: str, follows: bool) -> Chat:
        """The chat the shared device ABOUT talks to PERSON in: the one
        going on there, or a new one. Each person at it has their own, so
        nobody is answered from what someone else was told. FOLLOWS: said
        straight after the last reply."""

        device = str(about.get("id") or "")
        now = time.time()
        mine = [c for c in list(self.chats.values()) if c.device == device
                and (c.owner or people.OWNER) == person]
        latest = max(mine, key=lambda c: c.updated, default=None)
        lasts = DEVICE_TALK_SECONDS if person != people.GUEST \
            else VISITOR_TALK_SECONDS
        if latest is not None and (follows or latest.busy or latest.queued
                                   or now - latest.updated < lasts):
            return latest
        if person == people.GUEST:
            for old in mine:
                if not (old.busy or old.queued):
                    self.delete_chat(old.id)
        with people.acting(person):
            chat = self.new_chat(incognito_chat=person == people.GUEST)
        chat.device = device
        # Now that it is this device's, tell it.
        self.hub.publish({"type": "chats", "chat": chat.id})
        return chat

    def talking_at(self, device: str) -> Optional[Chat]:
        """The chat Flash answered in last at the shared DEVICE, while it is
        still that conversation."""

        latest = max((c for c in list(self.chats.values())
                      if c.device == device), key=lambda c: c.updated,
                     default=None)
        if latest is None or latest.busy or latest.queued or \
                time.time() - latest.updated > FOLLOW_SECONDS:
            return None
        return latest

    def new_chat(self, project: str = "", spark: str = "",
                 incognito_chat: bool = False) -> Chat:
        if project and people.own_folder_only():
            raise ValueError("This account is limited to its own folder.")
        if project and _project(project) is None:
            raise KeyError(project)
        if spark and incognito_chat:
            raise ValueError("A chat with a spark can't be incognito.")
        self.drop_expired()
        if spark and not rules_of_access.has_panel("sparks"):
            raise ValueError(rules_of_access.refuse_command("sparks"))
        if spark:
            found = sparks.find(spark)
            if found is None:
                raise ValueError("That spark is not here any more.")
            spark = found.id
            # A chat with a spark starts in the spark's project, if it
            # has one, unless it was asked to start in another.
            if not project and sparks.project_of(found) is not None:
                project = found.project
        chat = Chat(id=uuid.uuid4().hex[:8], project=project, spark=spark,
                    incognito=bool(incognito_chat), owner=_maker())
        incognito.mark(chat.id, chat.incognito)
        with self._lock:
            self.chats[chat.id] = chat
        self.emit(chat, {"type": "chats"})
        return chat

    def drop_expired(self, now: Optional[float] = None) -> list[str]:
        """Delete the incognito chats that have had a quiet day, unless
        one is answering now. Their ids."""

        gone = [
            chat_id for chat_id in incognito.expired(
                list(self.chats.values()), now)
            if not (self.chats[chat_id].busy or self.chats[chat_id].queued)
        ]
        for chat_id in gone:
            self.delete_chat(chat_id)
        return gone

    def chat(self, chat_id: str) -> Chat:
        chat = self.chats.get(chat_id)
        # Someone else's private chat, on a Flash shared by a team, is
        # not there for this person at all.
        if chat is None or not self.visible(chat):
            raise KeyError(chat_id)
        return chat

    def delete_chat(self, chat_id: str) -> None:
        chat = self.chats.pop(chat_id, None)
        self.resumable.pop(chat_id, None)
        for agent_id in self.owned(chat_id):
            self.agents.pop(agent_id, None)
        if chat is not None:
            chat.stop.set()
            keep_usage_of(chat)
        # What it waited for goes with it.
        for wait in waits.for_chat(chat_id):
            if wait.status == waits.WAITING:
                waits.end(wait.id, waits.CANCELLED, "Its chat was deleted.")
        workspace.delete_chat(chat_id)
        worknotes.clear(chat_id)
        incognito.mark(chat_id, False)
        self.hub.publish({"type": "chats", "chat": chat_id})

    def save(self, chat: Chat) -> None:
        """Keep a chat that has something in it; an empty one is not
        worth a file."""

        chat.updated = time.time()
        if chat.incognito:
            # Kept in this Flash only: no file, so nothing reads it back.
            return
        if (chat.log or chat.agent_reports) and chat.id in self.chats:
            workspace.save_chat(chat.saved())

    def clear_chat(self, chat: Chat) -> None:
        chat.stop.set()
        keep_usage_of(chat)
        self.unqueue(chat)
        self.resumable.pop(chat.id, None)
        chat.messages.clear()
        chat.log.clear()
        chat.agent_reports.clear()
        chat.health = False
        for agent_id in self.owned(chat.id):
            self.agents.pop(agent_id, None)
        chat.branches.clear()
        chat.forks.clear()
        chat.fork = ""
        chat.partial = chat.thinking = ""
        workspace.delete_chat(chat.id)
        self.emit(chat, {"type": "cleared"})

    def _chat_job(self, chat: Chat, job: Callable[[], None]) -> None:
        """Run JOB for CHAT on a thread of its own, its tool output in
        the chat, as a turn's would be. The chat is busy meanwhile, so a
        message sent while it works waits its turn, and runs after."""

        with self._lock:
            if chat.busy or chat.queued:
                raise ValueError("Wait for the reply to finish first.")
            chat.busy = True
        job = people.bound(job)
        self.emit(chat, {"type": "busy", "busy": True})

        def work() -> None:
            following = None
            try:
                found = (workspace.project(chat.project)
                         if chat.project else None)
                with self._turn_slot(chat, where(chat, found)) as held:
                    if held:
                        with capture_tool_output(_sink(self, chat)), \
                                _tools().running_as(chat.id):
                            job()
            except Exception as exc:  # noqa: BLE001
                self.emit(chat, {
                    "type": "error",
                    "text": f"{exc.__class__.__name__}: {exc}",
                })
            finally:
                self.save(chat)
                with self._lock:
                    following = self._take_next(chat)
                    chat.busy = False
                self.emit(chat, {"type": "busy", "busy": False})
                self.hub.publish({"type": "status"})
            if following is not None:
                self._publish_pending(chat)
                self._begin(
                    chat, following["text"], bool(following.get("note")),
                    following.get("files") or [],
                    note=following.get("note") or "",
                    chess=following.get("chess") or "",
                    live=following.get("live") or "",
                    hint=following.get("hint") or "",
                )
                self._run(
                    chat, following["text"], following.get("files") or [],
                    quiet=following.get("quiet") or "",
                    deep=following.get("deep", False),
                    chess=following.get("chess") or "",
                )

        threading.Thread(target=work, daemon=True).start()

    def compact_chat(self, chat: Chat) -> None:
        """/compact: CHAT so far, summarized, in place of its messages,
        to free up room."""

        from . import ai  # deferred: ai imports half of Flash
        from . import tools as flash_tools

        if chat.busy or chat.queued:
            raise ValueError("Wait for the reply to finish, then compact.")
        if not chat.messages:
            raise ValueError("There is nothing to compact yet.")
        if not chat_model(chat):
            raise ValueError("No model is set. Pick one with Alt+M.")

        def job() -> None:
            flash_tools.tool_line(f"Compact({len(chat.messages)} messages)")
            was = context.total_tokens(chat.messages)
            summary = ai._summarize(
                ai.console, ai._client(), list(chat.messages))
            if summary is None:
                flash_tools.tool_result(
                    "The model returned no summary; the chat is kept as "
                    "it was.", style=WARN)
                return
            chat.messages[:] = [context.summary_message(
                worknotes.with_notes(summary, chat.id))]
            flash_tools.tool_result(
                f"{was} tokens of history down to "
                f"{context.total_tokens(chat.messages)}")

        self._chat_job(chat, job)

    def review_chat(self, chat: Chat, target: str = "") -> None:
        """/review: the change TARGET names (the uncommitted one by
        default), reviewed for bugs in CHAT, in its project's folder.
        What it found joins the conversation, as Flash's answer to
        being asked, so "fix them" is the obvious next message."""

        from . import tools as flash_tools

        if chat.busy or chat.queued:
            raise ValueError("Wait for the reply to finish, then review.")
        model = chat_model(chat)
        if not model:
            raise ValueError("No model is set. Pick one with Alt+M.")
        target = " ".join(str(target or "").split())

        def job() -> None:
            said = flash_tools.review_code(target, model=model)
            if said.startswith("Error:"):
                return
            asked = "Review " + (f"{target}" if target
                                 else "my uncommitted changes") \
                + " for bugs."
            chat.messages += [
                {"role": "user", "content": asked},
                {"role": "assistant", "content": said},
            ]

        self._chat_job(chat, job)

    def emit(self, chat: Chat, event: dict) -> dict:
        event = {**event, "chat": chat.id}
        if event["type"] == "ask":
            self.hub.note("ask", chat.title, str(event.get("question") or "")
                          .split("\n")[0], chat.id)
        if event["type"] in KEPT:
            chat.log.append({k: v for k, v in event.items() if k != "chat"})
        return self.hub.publish(event)

    def addresses(self) -> list[str]:
        """Where another device can reach this Flash: the tunnel's
        public address while it is on, and this machine on the network
        while that is on."""

        found = []
        public = managed_tunnel_address(self)
        if public:
            found.append(public)
        found += [url for url in own_addresses() if url not in found]
        if self.lan and self.port:
            # On a tailnet, its name and address reach Flash from anywhere
            # the owner's devices are.
            private = tailnet_addresses()
            found += [f"http://{name}:{self.port}" for name in tailnet_names()]
            found += [f"http://{ip}:{self.port}" for ip in private]
            found += [f"http://{ip}:{self.port}"
                      for ip in lan_addresses(every=True) if ip not in private]
            host = socket.gethostname().split(".")[0]
            if host and host != "localhost":
                found.append(f"http://{host}.local:{self.port}")
        return found

    def state(self, lite: bool = False) -> dict:
        """Everything a page needs to draw, from scratch or to catch up.

        LITE leaves out each chat's log: the page asks for that when a
        title or a status changed, and already has the conversation.
        """

        from . import ai  # deferred: ai imports half of Flash

        self.drop_expired()
        # A device everyone uses gets its chats' names, never what was said.
        lite = lite or bool(people.device())
        chats = sorted((c for c in self.chats.values() if self.visible(c)),
                       key=lambda c: c.created)
        summaries = [c.summary() for c in chats]

        if lite:
            for summary in summaries:
                for key in ("log", "partial", "thinking"):
                    summary.pop(key)

        return {
            "seq": self.hub.seq,
            "boot": BOOT,
            "chats": summaries,
            "projects": [asdict(p) for p in visible_projects()],
            # Who this page is, and the team, on a Flash shared by one.
            "me": {**people.me(), "panels": rules_of_access.panels_for()},
            "team": people.listing_for_viewer() if people.enabled() else [],
            # The picture behind a new chat, drawn by the page: sent
            # with the whole state only, not with every quick refresh.
            "scene": None if lite else scene_data(ai.Config.background or ""),
            # The words the loader cycles through, the terminal's own.
            "words": [s["now"] for s in ai._load_thinking_states()],
            # What :name in the message box offers, the terminal's list.
            "emojis": None if lite else EMOJIS,
            # Enough of each spark to draw its badge on a chat with it,
            # and its place in the sidebar's roster: face, name, title,
            # and what it is doing.
            "sparks": [
                {
                    "id": s.id,
                    "name": s.name,
                    "handle": s.handle,
                    "title": s.title,
                    "colour": s.colour,
                    **sparks.look_of(s),
                    "status": s.status,
                    "paused": s.paused,
                    "waiting": s.waiting,
                    "answering": s.answering,
                    "unread": s.unread,
                    "activity": s.activity,
                    "next_run": s.next_run,
                    "waiting_on": s.waiting_on,
                    "pending": {
                        k: s.pending[k]
                        for k in ("label", "detail")
                        if k in s.pending
                    },
                    "project": s.project if sparks.project_of(s) else "",
                    "project_ids": [p.id for p in sparks.projects_of(s)],
                }
                for s in (
                    sparks.all_sparks()
                    if rules_of_access.has_panel("sparks")
                    else []
                )
            ],
            "status": {
                **status(ai),
                "lan": self.lan,
                "tunnel": self.tunnel.status(),
                "can_switch_lan": self.switch_lan is not None,
                "update": self.updates.snapshot(),
                "wake_always": self.always.snapshot(),
                # Cards the last briefing did not show: a dot by it.
                # Switched off, there is no briefing and nothing looked
                # at for it.
                "briefing": briefing.enabled()
                and rules_of_access.has_panel("briefing"),
                "briefing_new": briefing.enabled()
                and rules_of_access.has_panel("briefing")
                and briefing.new_waiting(
                    self, lambda: self.hub.publish({"type": "status"})
                ),
            },
        }

    # Voice ---------------------------------------------------------

    def quick_write_step(self, step: dict) -> None:
        """Something written in another app by voice: the pages show that
        Flash is listening, and what went wrong."""

        self.hub.publish({"type": "quick-write", **step})

    def set_up_voice(self, *, local: bool = False) -> None:
        """Download the voice models, once, telling every page how far
        along it is."""

        with self._lock:
            if self.voice_setup or self.voice_job:
                return
            self.voice_setup = True
            self.voice_stop.clear()

        def run() -> None:
            said: dict[str, int] = {}

            def progress(label: str, percent: int) -> None:
                if said.get(label) != percent:
                    said[label] = percent
                    self.hub.publish({
                        "type": "voice-setup", "label": label,
                        "percent": percent,
                    })

            why = ""
            try:
                why = voice.ensure_models(
                    progress,
                    self.voice_stop,
                    **(
                        {}
                        if local
                        else _speech_model_options(_remote_speech_options())
                    ),
                )
            finally:
                with self._lock:
                    self.voice_setup = False
                cancelled = why == voice.CANCELLED
                self.hub.publish({
                    "type": "voice-setup", "done": True,
                    "error": "" if cancelled else why, "cancelled": cancelled,
                })

        threading.Thread(target=run, daemon=True).start()

    def fetch_voice_model(self, kind: str, name: str) -> None:
        """Download one voice model picked in Settings and, once it is
        in, make it the one in use. Pages follow along through
        "voice-model" events."""

        from . import ai  # deferred: ai imports half of Flash

        with self._lock:
            if self.voice_setup or self.voice_job:
                raise ValueError("A voice model is already downloading.")
            self.voice_job = (kind, name)
            self.voice_stop.clear()

        def run() -> None:
            said: list[int] = [-1]

            def progress(label: str, percent: int) -> None:
                if said[0] != percent:
                    said[0] = percent
                    self.hub.publish({
                        "type": "voice-model", "kind": kind, "name": name,
                        "label": label, "percent": percent,
                    })

            why = ""
            try:
                fetch = (voice.download_listening
                         if kind in ("listening", "streaming")
                         else voice.download_voice)
                why = fetch(name, progress, self.voice_stop)
                if not why:
                    ai.set_config_var(VOICE_SETTINGS[kind], name)
            except Exception as exc:  # noqa: BLE001
                why = str(exc)
            finally:
                with self._lock:
                    self.voice_job = None
                cancelled = why == voice.CANCELLED
                self.hub.publish({
                    "type": "voice-model", "kind": kind, "name": name,
                    "done": True, "error": "" if cancelled else why,
                    "cancelled": cancelled,
                })

        threading.Thread(target=run, daemon=True).start()

    def cancel_voice_download(self) -> bool:
        """Call off the voice download running, if one is. True when one
        was: it stops at its next chunk and says so to every page."""

        with self._lock:
            running = self.voice_setup or self.voice_job is not None
        if running:
            self.voice_stop.set()
        return running

    # Sub-agents ----------------------------------------------------

    def adopt(self, chat: Chat, agent_ids: set) -> None:
        """Note that CHAT started these sub-agents, and watch for them."""

        if not agent_ids or chat.stop.is_set():
            return
        caller = people.current() or people.OWNER
        for agent_id in agent_ids:
            entry = subagents.status(agent_id)
            if entry is None or (entry.person or people.OWNER) != caller:
                continue
            with self._lock:
                self.agents.setdefault(agent_id, chat.id)
        self._sync_agent_reports(chat)
        self.hub.publish({"type": "status"})
        self.ensure_watching()

    def _sync_agent_reports(self, chat: Chat) -> None:
        """Save meaningful progress and final replies even when the parent
        model has already collected the result or is busy with work."""

        owned = self.owned(chat.id)
        if not owned:
            return
        snapshots = []
        for entry in subagents.list_all():
            if entry.id not in owned:
                continue
            old = chat.agent_reports.get(entry.id, {})
            if (entry.finished and old.get("finished") == entry.finished
                    and old.get("status") == entry.status
                    and old.get("steps") == [
                        s.label for s in entry.steps[-4:]]):
                continue
            snapshots.append(agent_reports.snapshot(entry))
        changed = set()
        with self._lock:
            if self.chats.get(chat.id) is not chat:
                return
            reports = dict(chat.agent_reports)
            for report in snapshots:
                ident = report["id"]
                if self.agents.get(ident) != chat.id:
                    continue
                if reports.get(ident) != report:
                    reports[ident] = report
                    changed.add(report["person"])
            if not changed:
                return
            chat.agent_reports = reports
        self.save(chat)
        for person in changed:
            # Existing SSE caller filtering (heard_by) also applies to
            # shared chats. No result or credentials travel in the event.
            own = [r for r in reports.values() if r["person"] == person]
            self.hub.publish({
                "type": "agent-state", "chat": chat.id, "heard_by": person,
                "count": len(own), "running": sum(
                    r["status"] == subagents.RUNNING for r in own),
            })

    def ensure_watching(self) -> None:
        """Start the watch on sub-agents and waits, once."""

        if self._watching is None:
            self._watching = threading.Thread(target=self._watch, daemon=True)
            self._watching.start()

    def sparks_changed(self) -> None:
        """A spark started, finished, or was changed: the page redraws."""

        self.hub.publish({"type": "sparks"})
        self.post_spark_reports()

    def post_spark_reports(self) -> None:
        """Put each report of a job given in a chat into that chat: as
        the spark's, and, for whoever the chat is with, as a note that
        it came. A chat mid-turn gets it once the turn is over."""

        from . import ai  # deferred: ai imports half of Flash

        # Marking one posted is a change to the spark, which calls this
        # again from inside itself: that call, or one on another thread
        # meanwhile, leaves it to the one already posting, and the next
        # look picks up anything it missed.
        if not self._posting.acquire(blocking=False):
            return
        try:
            self._post_spark_reports(ai)
        finally:
            self._posting.release()

    def _post_spark_reports(self, ai) -> None:
        for spark, report, chat_id in sparks.to_post():
            chat = self.chats.get(chat_id)
            if chat is None:
                # Gone, unless another Flash has it open to post it in.
                if not workspace.chat_saved(chat_id):
                    sparks.posted(spark.id, report.at, chat_id)
                continue
            if chat.busy or chat.queued:
                continue
            self.emit(chat, {
                "type": "assistant", "text": report.text,
                "thinking": "", "spark": spark.id, "shift": True,
            })
            chat.messages.append(ai._message(
                "system", sparks.called_note(
                    spark, report.text, [], shift=True,
                ),
            ))
            self.save(chat)
            sparks.posted(spark.id, report.at, chat_id)

    def tell_handoffs(self) -> None:
        """Wake each chat that started or messaged another, once that one
        has answered and is done (not mid-reply, nothing waiting)."""

        for child_id, parent_id in list(self.handoffs.items()):
            child = self.chats.get(child_id)
            parent = self.chats.get(parent_id)
            if child is None or parent is None:
                self.handoffs.pop(child_id, None)
                continue
            if child.busy or child.queued or child.pending:
                continue
            seen = self.handoff_seen.get(child_id, 0)
            new = [e for e in child.log[seen:]
                   if e.get("type") == "assistant" and e.get("text")]
            if not new:
                continue
            if parent.busy or parent.queued:
                continue  # told once it is free
            if self.wakes.get(parent_id, 0) >= MAX_WAKES_IN_A_ROW:
                continue
            self.handoff_seen[child_id] = len(child.log)
            self.wakes[parent_id] = self.wakes.get(parent_id, 0) + 1
            said = replies(child, 2) if child.health else \
                [str(e.get("text")) for e in new][-2:]
            self.send(parent, handoff_note(child, said), wake=True,
                      note=f"{child.title} answered.",
                      note_card=chat_message_entry("from", child, said[-1]))

    def keep_extensions_updated(self) -> None:
        """Extensions looked at for a newer version a few minutes after
        Flash opens, then every UPDATE_CHECK_SECONDS: each one found is
        marked with a dot, and, while the setting is on (Settings,
        Extensions), updated by itself."""

        def run() -> None:
            wait = 90
            while not self._stop_watching.wait(wait):
                wait = UPDATE_CHECK_SECONDS
                with maintenance.activity() as admitted:
                    if admitted:
                        _quietly(lambda: update_extensions(self))

        threading.Thread(target=run, name="extension-updates",
                         daemon=True).start()

    def owned(self, chat_id: str) -> set:
        return {a for a, c in list(self.agents.items()) if c == chat_id}

    def _watch(self) -> None:
        """Wake a chat when a sub-agent it started finishes.

        The terminal does this at its prompt. Here nothing else would:
        the model ended its turn expecting to be told, and without this
        the answer sat unread until someone typed again.
        """

        running = None
        ticks = 0
        while not self._stop_watching.wait(WATCH_SECONDS):
            with maintenance.activity() as admitted:
                if not admitted:
                    continue
                ticks += 1
                if ticks % SPARK_POST_TICKS == 0:
                    # A report filed by the keeper in another Flash, which
                    # this one hears of by looking.
                    self.post_spark_reports()
                self.tick_waits()
                now = subagents.running_count()
                if now != running:
                    running = now
                    self.hub.publish({"type": "status"})

                from . import bgtasks

                self.tell_handoffs()
                ended = {t.owner for t in bgtasks.unseen()}
                for chat_id in set(self.agents.values()) | ended:
                    chat = self.chats.get(chat_id)
                    if chat is None:
                        continue
                    self._sync_agent_reports(chat)
                    if chat.busy or chat.queued:
                        continue
                    if not (subagents.unseen(self.owned(chat_id))
                            or chat_id in ended):
                        continue
                    if self.wakes.get(chat_id, 0) >= MAX_WAKES_IN_A_ROW:
                        continue
                    self.wakes[chat_id] = self.wakes.get(chat_id, 0) + 1
                    self.send(chat, ai_wake_note(), wake=True)

    # Waits ---------------------------------------------------------

    def tick_waits(self) -> None:
        """Each wait whose time, or next look, has come: over, or looked
        at, on a thread of its own."""

        now = time.time()
        for wait in waits.due(now):
            if wait.id in self._checking:
                continue
            chat = self.chats.get(wait.chat)
            if chat is None:
                self.wait_changed(waits.end(
                    wait.id, waits.CANCELLED, "Its chat is gone.",
                ))
            elif wait.give_up is not None and now >= wait.give_up:
                self.end_wait(chat, wait, gave_up=True)
            elif wait.found or not (wait.check or wait.command
                                    or wait.events):
                # Its time came, or a look already found it so: over, as
                # soon as the chat is free to hear it.
                self.end_wait(chat, wait)
            else:
                self._checking.add(wait.id)
                threading.Thread(
                    target=self._check_wait, args=(wait,), daemon=True,
                ).start()

    def _check_wait(self, wait: "waits.Wait") -> None:
        try:
            ready, said = waits.check(wait)
        except Exception as exc:  # noqa: BLE001
            ready, said = False, f"{exc.__class__.__name__}: {exc}"
        now = waits.find(wait.id)
        if now is None or now.status != waits.WAITING:
            self._checking.discard(wait.id)
            return
        later = waits.EVENT_SECONDS if now.events else now.every * 60
        changed = waits.update(
            wait.id, checks=now.checks + 1, found=ready,
            next=now.next if ready else time.time() + later,
            # An event wait keeps what came in until its chat hears it.
            **({"said": said[:waits.SAID_CHARS]}
               if ready or not now.events else {}),
        )
        self.wait_changed(changed)
        self._checking.discard(wait.id)

    def end_wait(
        self, chat: Chat, wait: "waits.Wait", gave_up: bool = False,
    ) -> None:
        """WAIT is over: its chat takes up the task again, with a turn
        nobody typed. Left for the next look while the chat is busy."""

        with self._lock:
            if chat.busy or chat.queued:
                return
        if wait.keep and not gave_up:
            # It goes on waiting: the chat hears this one, and the next
            # look starts from here.
            kept = waits.update(wait.id, found=False,
                                next=time.time() + waits.EVENT_SECONDS)
            self.wait_changed(kept)
            self.send(chat, (
                f"Something came in for your wait ({wait.what}):\n"
                f"{wait.said}\n\nNow, as you planned: {wait.then}\n"
                f"You go on waiting for more (wait id {wait.id}); "
                "cancel_wait stops it."
            ), wake=True, note=f"New for: {wait.what}")
            return
        ended = waits.end(wait.id, waits.GAVE_UP if gave_up else waits.DONE,
                          wait.said)
        if ended is None:
            return
        self.wait_changed(ended)
        if gave_up:
            hours = round(((ended.give_up or 0) - (ended.at or ended.created))
                          / 3600, 1)
            told = (
                f"You stopped waiting: {ended.what} was still not so after "
                f"{hours:g} hours."
                + (f" The last look found: {ended.said}" if ended.said
                   else "")
                + f"\nOnce it happened, you had planned: {ended.then}\n"
                "Tell the user, and what they could do now."
            )
            note = f"Stopped waiting: {ended.what}"
        else:
            why = (
                f"It is {waits.when(ended)}, the time you were waiting for."
                if not (ended.check or ended.command or ended.events)
                else f"It came in:\n{ended.said}" if ended.events
                else "What you were waiting for is so."
                + (f" What the look found: {ended.said}" if ended.said
                   else "")
            )
            told = (
                f"Your wait is over: {ended.what}. {why}\n"
                f"Now, as you planned: {ended.then}"
            )
            note = f"Done waiting: {ended.what}"
        self.send(chat, told, wake=True, note=note)

    def wait_changed(self, wait: Optional["waits.Wait"],
                     was: str = "") -> None:
        """Its card, in its chat and on every page, brought up to date.
        WAS: what it waited for before an edit, to take off the list."""

        if wait is None:
            return
        card = wait.card()
        chat = self.chats.get(wait.chat)
        if chat is not None:
            for entry in chat.log:
                if entry.get("type") == "wait" and entry.get("id") == wait.id:
                    entry.update(card)
                    self.save(chat)
                    break
        self.hub.publish({"type": "wait-state", "chat": wait.chat, **card,
                          **({"was": was} if was else {})})

    def close(self) -> None:
        self._stop_watching.set()
        if self.spark_keeper is not None:
            self.spark_keeper.close()
        self.always.stop()
        if getattr(self, "home", None) is not None:
            self.home.stop()
        self.tunnel.stop()

    def reopen(self) -> None:
        """Carry on under a new server after a LAN switch."""

        self._stop_watching.clear()

    def agent_list(self, chat_id: str) -> list[dict]:
        """The caller's actual agent results for this visible chat."""

        chat = self.chats.get(chat_id)
        if chat is None or not self.visible(chat) or people.device():
            return []
        self._sync_agent_reports(chat)
        from . import agent_recovery
        records = dict(chat.agent_reports)
        if not chat.shared and not chat.incognito:
            for ident, recovery in agent_recovery.reports(chat.id).items():
                live = subagents.status(ident)
                if live is None and (
                    ident not in records or
                    records[ident].get("status") in ("running", "unknown")
                ):
                    records[ident] = recovery
        return agent_reports.visible(records)

    # Background ----------------------------------------------------

    def background(self) -> dict:
        """Everything working on its own, in any chat: sub-agents, chats
        mid-turn, spark shifts, commands running, and waits. For the
        Background panel and its bar."""

        titles = {c.id: c.title for c in list(self.chats.values())}
        agents = [
            {
                "id": entry.id, "task": entry.task,
                "model": entry.model, "computer": entry.computer,
                "activity": entry.activity,
                "seconds": round(entry.elapsed),
                "chat": self.agents.get(entry.id, ""),
                "chat_title": titles.get(self.agents.get(entry.id, ""), ""),
            }
            for entry in subagents.list_all()
            if entry.status == subagents.RUNNING
        ]
        chats = [
            {"id": c.id, "title": c.title}
            for c in list(self.chats.values()) if c.busy or c.queued
        ]
        working = [
            {"id": sp.id, "name": sp.name}
            for sp in sparks.all_sparks() if sp.status == sparks.WORKING
        ]
        shells = []
        for row in _tools().running_shells():
            owner = row["owner"]
            kind, _, key = owner.partition(":")
            if kind == "agent":
                found = next((a for a in agents if a["id"] == key), None)
                by = f"Sub-agent: {found['task']}" if found else "A sub-agent"
            elif kind == "spark":
                found = sparks.find(key)
                by = found.name if found else "A spark"
            else:
                by = titles.get(owner, "Flash")
            shells.append({**row, "by": by[:80]})
        waiting = [
            {"id": w.id, "what": w.what, "chat": w.chat,
             "chat_title": titles.get(w.chat, ""), "when": waits.when(w)}
            for w in waits.waiting()
        ]
        return {"agents": agents, "chats": chats, "sparks": working,
                "shells": shells, "waits": waiting}

    def running_now(self) -> list[str]:
        """What a restart now would stop, in a few words each: replies
        being written, sub-agents, spark shifts, commands, background
        tasks and dreams. Waits are left out: they outlast a restart."""

        now = self.background()
        busy = {c["id"] for c in now["chats"]}
        out = [f"A reply in {c['title'] or 'a chat'}" for c in now["chats"]]
        out += [f"Sub-agent: {a['task'][:60]}" for a in now["agents"]]
        out += [f"{sp['name']}'s shift" for sp in now["sparks"]]
        # A command of a chat mid-reply is part of that reply.
        out += [f"Command: {row['command'][:60]}" for row in now["shells"]
                if row["owner"] not in busy]
        from . import bgtasks, dreams

        out += [f"Background task: {(t.description or t.command)[:60]}"
                for t in bgtasks.running()]
        if dreams.running():
            out.append("A dream")
        return out

    def auto_update_blockers(self) -> list[str]:
        """Also cover work whose last reply/recording is not yet durable."""
        from . import (
            bgtasks,
            quickwrite,
            remoteagent,
            shiftproc,
            simulator_preview,
        )

        out = self.running_now()
        if self.turn_holder or any(c.pending or c.saved_doc
                                   for c in list(self.chats.values())):
            out.append("Queued or finishing chat work")
        if self._checking or self.asks or self.debating or self.canvas_waits:
            out.append("A pending check or agent interaction")
        if self.always.talking or self.always.page_voice_active():
            out.append("A voice conversation")
        if quickwrite.active():
            out.append("Writing by voice")
        # Inspect the existing recorder's state; do not start or alter it.
        with self.meetings._lock:
            if self.meetings._open:
                out.append("A meeting being recorded")
        if any(d["state"] in ("open", "sending") and d["until"] > time.time()
               for d in list(self.email_composers.values())):
            out.append("An open email draft")
        if calls._owner:
            out.append("A call")
        if self.voice_setup or self.voice_job or self.installer.running:
            out.append("A model or package installation")
        if remoteagent.active(self):
            out.append("Remote agent access")
        if simulator_preview.active(self):
            out.append("An iOS simulator preview")
        if shiftproc.busy():
            out.append("Spark shift processes")
        keeper = sparks.keeper()
        if keeper and keeper.get("pid") != os.getpid():
            out.append("A separate Spark keeper (manual update required)")
        if any(subagents.unseen(self.owned(chat_id)) or bgtasks.unseen(chat_id)
               for chat_id in list(self.chats)):
            out.append("An agent or background result awaiting delivery")
        for child_id, parent_id in self.handoffs.copy().items():
            child = self.chats.get(child_id)
            if child and self.chats.get(parent_id) and any(
                e.get("type") == "assistant" and e.get("text")
                for e in child.log[self.handoff_seen.get(child_id, 0):]
            ):
                out.append("An answer awaiting its parent chat")
                break
        if any(cid in self.chats for cid in self.resumable):
            out.append("A failed turn waiting to be retried")
        return out

    def _wait_to_install(self, branch: str, expected: str,
                         source: str, commit: str) -> bool:
        """An uninterrupted source checkout can wait, not a live install."""
        if (branch != source or not re.fullmatch(r"[0-9a-f]{40}", commit)
                or (expected and commit != expected)):
            return False
        deadline = time.monotonic() + UPDATE_WAIT_LIMIT
        updates = self.updates

        def report(blockers: list[str]) -> None:
            # This status is shared with connected clients. Do not expose
            # another person’s chat titles, commands or agent prompts.
            labels = []
            for item in blockers:
                if item.startswith("A reply in "):
                    item = "A chat reply or queued message"
                elif item.startswith("Sub-agent: "):
                    item = "A sub-agent"
                elif item.startswith("Command: "):
                    item = "A terminal command"
                elif item.startswith("Background task: "):
                    item = "A background task"
                elif item.endswith("'s shift"):
                    item = "A Spark shift"
                if item not in labels:
                    labels.append(item)
            if labels != updates.wait_blockers:
                updates.wait_blockers = labels
                updates._publish()

        while not self._stop_watching.is_set() and updater.auto_update():
            if updates.wait_cancel.is_set() or time.monotonic() >= deadline:
                why = ("Cancelled" if updates.wait_cancel.is_set()
                       else "Timed out")
                updates.wait_note = (f"{why} waiting for an idle update. "
                                     "No installation was started.")
                if updates.wait_blockers:
                    updates.wait_note += " Waiting for: " + "; ".join(
                        updates.wait_blockers) + "."
                return False
            if updater.channel() != branch or updater.auto_update_reason():
                return False
            keeper = self.spark_keeper
            blockers = self.auto_update_blockers()
            if blockers:
                report(blockers)
                if keeper is not None:
                    keeper.resume()
                self._stop_watching.wait(UPDATE_WAIT_LOOK)
                continue
            if keeper is not None and not keeper.drain():
                report(["The Spark scheduler is finishing its current tick"])
                # The existing keeper may have started work since the
                # previous look. Wait for its normal tick boundary.
                self._stop_watching.wait(UPDATE_WAIT_LOOK)
                continue
            if maintenance.reserve_if_idle(self.auto_update_blockers):
                # Off may have been selected just before admission closed.
                with updates.lock:
                    if (updater.auto_update() and updater.channel() == branch
                            and not self._stop_watching.is_set()
                            and not updates.wait_cancel.is_set()):
                        updates.waiting = False
                        return True
                maintenance.release()
                return False
            report(["Finishing current requests"])
            if keeper is not None:
                keeper.resume()
            self._stop_watching.wait(UPDATE_WAIT_LOOK)
        return False

    def _restart_automatically(self) -> None:
        """No POSTs or scheduled jobs can start between install and exec."""
        if self.restart is None:
            raise RuntimeError("The standalone host stopped.")
        self.updates.restarting()
        time.sleep(RESTART_DELAY)
        self.restart(installed=True)

    def auto_update_once(self) -> bool:
        """Check the selected branch; never install while another runs."""
        if (self.restart is None or not updater.auto_update()
                or updater.auto_update_reason() or self.updates.auto_failed
                or self.updates.state not in ("idle", "failed")):
            return False
        branch = updater.channel()
        found = updater.status(branch)
        if not found["ok"] or not found["available"]:
            return False
        if (not updater.auto_update() or updater.channel() != branch
                or self._stop_watching.is_set()):
            return False
        # Use the exact commit for dev/other branches. The release status
        # is version-based; also resolve its commit before downloading.
        wanted = found.get("commit") or updater.remote_commit(branch)
        if not wanted or not re.fullmatch(r"[0-9a-f]{40}", wanted):
            return False
        if self.updates.state not in ("idle", "failed"):
            return False
        self.updates.start(
            before_install=lambda source, commit: self._wait_to_install(
                branch, wanted, source, commit),
            after_install=self._restart_automatically, branch=branch,
        )
        return True

    def keep_tasks_running(self) -> None:
        """One existing task ticker per host, held during installation."""
        from . import workbench

        if (self._workbench_thread is not None
                and self._workbench_thread.is_alive()):
            return

        def run() -> None:
            while not self._stop_watching.wait(workbench.TASK_TICK):
                maintenance.dispatch_due(self)

        self._workbench_thread = threading.Thread(
            target=run, daemon=True, name="tasks")
        self._workbench_thread.start()

    def keep_auto_updated(self) -> None:
        """One worker per standalone host; a CLI toggle is picked up."""
        if self._auto_updating is not None and self._auto_updating.is_alive():
            return

        def run() -> None:
            next_check = 0.0
            while not self._stop_watching.wait(AUTO_UPDATE_LOOK):
                if not updater.auto_update():
                    next_check = 0.0
                    continue
                if self.updates.state not in ("idle", "failed"):
                    continue
                if time.monotonic() >= next_check:
                    next_check = time.monotonic() + AUTO_UPDATE_INTERVAL
                    try:
                        self.auto_update_once()
                    except Exception:  # noqa: BLE001 -- retry next check
                        logging.getLogger(__name__).warning(
                            "Automatic update check could not finish")

        self._auto_updating = threading.Thread(
            target=run, name="automatic-update", daemon=True)
        self._auto_updating.start()

    def restart_after_update(self) -> None:
        """Into the version just installed, once this answer is out."""

        with self.updates.lock:
            if self.restart is None or self.updates.state == "restarting":
                return
        self.updates.restarting()
        threading.Timer(RESTART_DELAY, self.restart,
                        kwargs={"installed": True}).start()

    def after_update(self) -> None:
        """An update finished: straight into it when nothing is running.
        Otherwise the page says what is, and the user picks now or when
        it's done."""

        if self.restart is None or self.running_now():
            self.hub.publish({"type": "update",
                              "update": self.updates.snapshot()})
            return
        self.restart_after_update()

    def restart_when_done(self) -> None:
        """Restart once nothing is running, looked at every few
        seconds, unless the user says otherwise meanwhile."""

        if self.updates.when_done:
            return
        self.updates.when_done = True

        def watch() -> None:
            while self.updates.when_done and self.updates.state == "updated":
                if not self.running_now():
                    self.restart_after_update()
                    return
                time.sleep(UPDATE_WAIT_LOOK)

        threading.Thread(target=watch, daemon=True).start()

    def stop_background(self, what: str) -> int:
        """Stop one thing the Background panel lists, named
        "kind:key" (agent, chat, spark, shell), or everything working
        for "all". Waits are left: they are cancelled one by one. How
        many were stopped."""

        kind, _, key = what.partition(":")
        stopped = 0
        now = self.background()
        if kind in ("agent", "all"):
            for a in now["agents"]:
                if kind == "all" or a["id"] == key:
                    stopped += subagents.stop(a["id"])
        if kind in ("chat", "all"):
            for c in now["chats"]:
                if kind == "all" or c["id"] == key:
                    self.halt(self.chat(c["id"]))
                    stopped += 1
        if kind in ("spark", "all"):
            for sp in now["sparks"]:
                if kind == "all" or sp["id"] == key:
                    with contextlib.suppress(sparks.SparkError):
                        sparks.stop(sp["id"])
                        stopped += 1
        if kind in ("shell", "all"):
            for row in now["shells"]:
                if kind == "all" or str(row["pid"]) == key:
                    stopped += _tools().stop_shell(row["pid"])
        if stopped:
            self.hub.publish({"type": "status"})
        return stopped

    # Search --------------------------------------------------------

    def search(self, query: str, limit: int = SEARCH_LIMIT) -> list[dict]:
        """Chats containing every word of QUERY, best first.

        A chat whose title has them all comes first, then the ones that
        mention them most, then the most recent. Each result carries up
        to three messages that matched, by their place in the chat's
        log, so the page can jump to the one picked. No words at all
        lists the most recent chats.
        """

        terms = [t for t in query.lower().split() if t][:SEARCH_TERMS]
        found = []

        for chat in list(self.chats.values()):
            log = list(chat.log)
            if not log or not self.visible(chat):
                continue

            messages = [
                (index, entry["type"], str(entry.get("text") or ""))
                for index, entry in enumerate(log)
                if entry.get("type") in SEARCHED and entry.get("text")
            ]
            title = chat.title.lower()
            said = "\n".join(text for _, _, text in messages)
            everything = f"{title}\n{said}".lower()
            if not all(term in everything for term in terms):
                continue

            hits = []
            mentions = 0
            for index, kind, text in messages if terms else ():
                flat = " ".join(text.split())
                low = flat.lower()
                count = sum(low.count(term) for term in terms)
                if not count:
                    continue
                mentions += count
                at = min(low.find(term) for term in terms if term in low)
                hits.append({
                    "index": index,
                    "type": kind,
                    "snippet": _snippet(flat, at),
                })

            found.append((
                (bool(terms) and all(t in title for t in terms), mentions,
                 chat.updated),
                {
                    "chat": chat.id,
                    "title": chat.title,
                    "project": chat.project,
                    "updated": chat.updated,
                    "hits": hits[:3],
                    "matches": len(hits),
                },
            ))

        found.sort(key=lambda pair: pair[0], reverse=True)
        return [result for _, result in found[:limit]]

    # Questions -----------------------------------------------------

    def answerer(self, chat: Chat):
        """Ask the page, and wait for it, for the tools on this turn."""

        def ask(question: str) -> str:
            entry = Ask(id=uuid.uuid4().hex[:8], chat=chat.id,
                        question=question, draft=offered_draft(),
                        rule=offered_rule())
            proposal = livedocs.take_proposal()
            self.asks[entry.id] = entry
            self.emit(chat, {
                "type": "ask", "id": entry.id, "question": question,
                "say": askaloud.said(question, entry.draft),
                **({"draft": entry.draft} if entry.draft else {}),
                **({"rule": entry.rule["words"]} if entry.rule else {}),
            })
            if proposal is not None:
                self.document_proposed(entry.id, *proposal)

            while not entry.done.wait(ASK_POLL_SECONDS):
                if chat.stop.is_set():
                    entry.answer = "n"
                    break

            self.asks.pop(entry.id, None)
            answer = entry.answer or "n"
            if answer == "y" and entry.edited:
                # Read on this thread by the tool that asked.
                set_edited_draft(entry.edited)
            self.emit(chat, {
                "type": "answered", "id": entry.id, "answer": answer,
                **({"why": entry.why} if entry.why else {}),
                **({"edited": True} if answer == "y" and entry.edited
                   else {}),
                **({"kept": rules.words(entry.kept)} if entry.kept else {}),
            })
            # The reason, on a line of its own after the answer.
            return f"{answer}\n{entry.why}" if entry.why else answer

        return ask

    def signed_in(self, person: str) -> bool:
        """Whether PERSON has a page or a phone of their own signed in,
        seen lately: somewhere to ask them."""

        since = time.time() - 14 * 86400
        return bool(self.access.listing("", set(), only=lambda b: (
            (b.get("person") or people.OWNER) == person
            and not shared_device(b) and float(b.get("seen") or 0) > since)))

    def ask_on_own_screen(self, chat: Chat, what: str,
                          question: str = "") -> bool:
        """Ask whoever CHAT's turn is for, on a screen they are signed in
        on, whether Flash may do WHAT for the voice that asked. The device
        it was said at never sees the question, only that there is one."""

        person = turn_person(chat) or people.OWNER
        asked = extensions.turn_from.get(chat.id) or {}
        where_at = str(asked.get("called") or asked.get("name") or "a device")
        if not self.signed_in(person):
            self.emit(chat, {"type": "note", "text": (
                "This is private, and nobody is signed in as you on a phone "
                "or a computer to say yes.")})
            return False
        said = " ".join(str(asked.get("said") or "").split())[:200]
        entry = Ask(id=uuid.uuid4().hex[:8], chat=chat.id, own_screen=True,
                    question=(f"Someone who sounds like you is at {where_at} "
                              f"and said \u201c{said}\u201d. "
                              + (question or f"Let Flash {what} for them?")))
        self.asks[entry.id] = entry
        self.emit(chat, {"type": "assistant", "text": (
            "That's private, so I've asked you on your own screen. Say yes "
            "there and I'll carry on.")})
        self.emit(chat, {"type": "ask", "id": entry.id, "own_screen": True,
                         "question": entry.question})
        self.hub.publish({"type": "notify", "chat": chat.id,
                          "own_screen": True, "title": "Is this you?",
                          "text": entry.question.split("\n")[0]})
        until = time.monotonic() + OWN_SCREEN_SECONDS
        while not entry.done.wait(ASK_POLL_SECONDS):
            if chat.stop.is_set() or time.monotonic() > until:
                entry.answer = "n"
                break
        self.asks.pop(entry.id, None)
        yes = entry.answer == "y"
        if yes:
            chat.opened_private = True
        self.emit(chat, {"type": "answered", "id": entry.id,
                         "own_screen": True, "answer": "y" if yes else "n"})
        return yes

    def browser_is_mine(self) -> bool:
        """Whether whoever this thread works for may watch or drive the
        agent's one browser: on a team, the owner, an admin, or someone
        whose own turn is running now."""

        if not people.enabled() or people.current() in (None, people.OWNER):
            return True
        # It is signed in to what the owner signed it in to.
        me = people.current()
        return rules_of_access.offers("open_page") and any(
            chat.busy and turn_person(chat) == me
            for chat in list(self.chats.values())
        )

    def may_answer(self, ask_id: str) -> bool:
        """Whether whoever this thread works for may answer question
        ASK_ID: on a team, the one whose turn asked it, or the owner or an
        admin, if they can see its chat."""

        entry = self.asks.get(ask_id)
        if entry is None or not people.enabled():
            return True
        chat = self.chats.get(entry.chat)
        if chat is None:
            return True
        if not self.visible(chat):
            return False
        if people.device():
            # Asked for at this device, about what is everyone's to see.
            return not entry.own_screen
        me = people.current() or people.OWNER
        asker = turn_person(chat)
        if entry.own_screen:
            # About their own things: no one runs Flash enough to say yes
            # for them.
            return asker == me
        return people.is_admin() or asker == me

    def answer(
        self, ask_id: str, answer: str, why: str = "", draft: Any = None,
        always: bool = False,
    ) -> bool:
        entry = self.asks.get(ask_id)
        if entry is None:
            return False
        entry.answer = "y" if str(answer).lower().startswith("y") else "n"
        if entry.answer == "n":
            entry.why = " ".join(str(why or "").split())[:500]
        else:
            if entry.draft and draft:
                # Only a draft that was offered can come back changed,
                # and only in the fields of its own kind.
                entry.edited = drafts.changed(entry.draft, draft)
            if always and entry.rule:
                # The rule kept is the one Flash offered, never one the
                # page names: the page only says yes to it.
                entry.kept = rules.keep(entry.rule)
        entry.done.set()
        return True

    # Documents -----------------------------------------------------

    def document_changed(self, path: str, text: str) -> None:
        """An agent wrote PATH: each document shown from it is brought up
        to date, and an open panel shows the change going in."""

        for file_id in workspace.documents_from(path):
            size = workspace.refresh_document(file_id, text)
            if size is not None:
                self.hub.publish({
                    "type": "doc-changed", "id": file_id, "text": text,
                    "size": size,
                })

    def document_saved(
        self, chat: Chat, path: str, before: str, text: str,
    ) -> None:
        """The user saved a document in CHAT's side panel, from BEFORE to
        TEXT: Flash wakes to read it and do whatever they left for it.
        A save while a turn runs is read once that turn is done, with
        any other saves since as one change."""

        if before == text:
            return
        saved = {
            "path": path, "name": Path(path).name, "before": before,
            "text": text,
        }
        with self._lock:
            if chat.busy or chat.queued:
                was = chat.saved_doc
                if was is not None and was["path"] == path:
                    saved["before"] = was["before"]
                chat.saved_doc = saved
                return
        turn = _saved_turn(saved)
        self.send(chat, turn["text"], wake=True, note=turn["note"],
                  quiet=turn["quiet"])

    def document_proposed(self, ask_id: str, path: str, text: str) -> None:
        """The question ASK_ID is whether PATH may become TEXT: a panel
        showing it shows the change, to allow or deny there."""

        ids = workspace.documents_from(path)
        if ids:
            self.hub.publish({
                "type": "doc-proposal", "ask": ask_id, "ids": ids,
                "text": text,
            })

    # Turns ---------------------------------------------------------

    def send(
        self, chat: Chat, text: str, wake: bool = False, mode: str = "",
        files: Optional[list] = None, heard: bool = False,
        note: str = "", quiet: str = "", deep: bool = False,
        asked_from: Optional[dict] = None, note_card: Optional[dict] = None,
        chess: str = "", live: str = "", hint: str = "",
    ) -> dict:
        """Start a turn on a thread of its own and return at once.

        While one is already running, the message waits in the chat's
        pending list instead: MODE "steer" hands it to the model at the
        running turn's next step, "now" stops the running turn and makes
        it the next one, and anything else makes it the next turn after
        those already waiting. WAKE is a turn nobody typed: a sub-agent
        finished, and the model is woken to report back. It never waits in
        line. CHESS is the game a move on the board in the chat was made
        in: the message goes to the model, but the page shows the move on
        the board, not as a message, and the turn is a quiet one, with no
        notice that it began or finished. LIVE is the sentence a stretch
        heard while it is still being said belongs to (livetalk): the chat
        shows the sentence, once, and the stretch goes to the model with
        HINT, what it is told about it.
        """

        text = text.strip()
        attached = attachments(files)
        if not text and not attached:
            return {}
        asked_from = self._asked_by(chat, asked_from)
        if not wake:
            # A key pasted in goes to the vault; the message, kept and
            # sent, has only its name. So does one in a block of text
            # pasted as a card of its own.
            text, kept = _capture(text)
            attached, in_pasted = _capture_pasted(attached)
            kept = [*kept, *in_pasted]
            if kept:
                from . import vault

                self.hub.publish({"type": "notify", "chat": chat.id,
                                  "title": "Kept in your vault",
                                  "text": vault.note(kept)})

        with self._lock:
            if chat.busy or chat.queued:
                if wake:
                    return {}
                item = {
                    "id": uuid.uuid4().hex[:8],
                    "text": text,
                    # Steered into a turn, it is read as whoever that turn
                    # is for: only their own words are.
                    "mode": "steer" if mode == "steer"
                    and self._same_asker(chat, asked_from) else "queue",
                    "files": attached,
                    # Only when asked, so a plain one stays as it was.
                    **({"deep": deep} if deep else {}),
                    **({"chess": chess} if chess else {}),
                    # Said, not typed: the model is told so.
                    **({"heard": True} if heard else {}),
                    **({"live": live, "hint": hint} if live else {}),
                }
                # Where it was asked from, kept beside it (not shown).
                extensions.turn_from[f"{chat.id}:{item['id']}"] = {
                    **dict(asked_from or {}), "said": str(text or "")}
                if mode == "now":
                    chat.pending.insert(0, item)
                else:
                    chat.pending.append(item)
                waiting = True
            else:
                chat.stop.clear()
                chat.queued = True
                chat.heard = heard
                # Where the person asked from, for extension tools (a robot
                # may only be used when asked from one, or by voice): none
                # for a turn nobody typed or said.
                extensions.turn_from[chat.id] = {
                    **dict(asked_from or {}), "said": str(text or "")}
                chat.voice_ended = False
                chat.tools_begun = 0
                waiting = False
                if heard:
                    self.times.sent(chat.id)

        if live and hint:
            # Kept beside the message, for the model alone.
            if not waiting:
                self.voice_notes[chat.id] = "\n\n".join(
                    p for p in (self.voice_notes.get(chat.id, ""), hint) if p)
        if waiting:
            self._publish_pending(chat)
            if mode == "now":
                self.halt(chat)
            return {"pending": item["id"]}

        self._begin(chat, text, wake, attached, note=note, note_card=note_card,
                    chess=chess, live=live)
        threading.Thread(
            target=self._run, args=(chat, text, attached, quiet, deep),
            kwargs={"chess": chess} if chess else {},
            daemon=True,
        ).start()
        return {}

    def _asked_by(self, chat: Chat, asked_from: Optional[dict]) -> dict:
        """ASKED_FROM, saying whose turn it is on a Flash shared by a team:
        whoever this thread works for, or, for one that carries on by
        itself (a sub-agent done, a wait over), whoever asked before it."""

        found = dict(asked_from or {})
        if not people.enabled() or found.get("person"):
            return found
        person, voice = people.current(), people.by_voice()
        if person is not None:
            found["person"] = person
            if voice is not None:
                found["by_voice"] = True
            return found
        before = extensions.turn_from.get(chat.id) or {}
        for key in ("person", "by_voice", "strong", "called"):
            if before.get(key):
                found[key] = before[key]
        if not found.get("person"):
            found["person"] = turn_person(chat)
        return found

    @staticmethod
    def _same_asker(chat: Chat, asked_from: dict) -> bool:
        if not people.enabled():
            return True
        now = extensions.turn_from.get(chat.id) or {}
        return asked_from.get("person") == turn_person(chat) and \
            bool(asked_from.get("by_voice")) == bool(now.get("by_voice"))

    def _asks_again(self, chat: Chat, text: str = "") -> None:
        """A message sent again (edited, or tried again) is asked by who
        sends it now, not by who sent it first."""

        if people.enabled():
            extensions.turn_from[chat.id] = {
                "from": "typed", **self._asked_by(chat, None), "said": text}

    def _begin(
        self, chat: Chat, text: str, wake: bool = False,
        files: Optional[list] = None, version: Optional[dict] = None,
        note: str = "", note_card: Optional[dict] = None, chess: str = "",
        live: str = "", hint: str = "",
    ) -> None:
        """Put a turn's message in the chat, as its turn starts. An
        edited one says which of its versions it is. One nobody typed
        shows as NOTE, a line saying why it began. A move made on a
        chess board says which game (CHESS): the page draws it there. A
        sentence heard live (LIVE) may be in the chat already, and HINT is
        for the model alone."""

        if wake:
            self.started.pop(chat.id, None)
            self.emit(chat,
                      note_card or {"type": "note", "text": note or WAKE_TEXT})
            return
        self.wakes[chat.id] = 0
        if hint:
            self.voice_notes[chat.id] = hint
        said = self._live_entry(chat, live)
        if said >= 0:
            # Its turn starts with a sentence the chat shows already.
            chat.log[said].setdefault("turn", uuid.uuid4().hex[:8])
            self.started[chat.id] = said
            return
        if chat.title == "New chat":
            # Untyped, a recording names its chat for what it is, and
            # pasted text by its first line, not by its file's name.
            first = files[0] if files else {}
            if first.get("kind") == "video":
                named = text or "Screen recording"
            elif first.get("kind") == "pasted":
                line = str(first.get("preview") or "").split("\n")[0]
                named = text or line or "Pasted text"
            else:
                named = text or first.get("name", "")
            chat.title = " ".join(named.split())[:TITLE_CHARS] or chat.title
            chat.auto_title = chat.title
            self.hub.publish({"type": "chats", "chat": chat.id})
        event: dict = {
            "type": "user", "text": text, "turn": uuid.uuid4().hex[:8],
            **(version or {}),
        }
        if files:
            event["files"] = files
        if chess:
            event["chess"] = chess
        if live:
            event["live"] = live
        self.emit(chat, event)
        self.started[chat.id] = len(chat.log) - 1

    # Words said while a turn runs (livetalk) -------------------------

    @staticmethod
    def _live_entry(chat: Chat, live: str) -> int:
        """Where in CHAT's log the sentence LIVE is, or -1."""

        if not live:
            return -1
        return next((i for i in range(len(chat.log) - 1, -1, -1)
                     if chat.log[i].get("live") == live), -1)

    def _show_live(self, chat: Chat, live: str, text: str) -> None:
        """Show the sentence LIVE as TEXT, the words of it so far: where
        it is in the chat, or as a message to the turn running now."""

        at = self._live_entry(chat, live)
        if at < 0:
            self.emit(chat, {"type": "user", "text": text, "steer": True,
                             "live": live})
            return
        if chat.log[at].get("text") == text:
            return
        chat.log[at]["text"] = text
        self.hub.publish({"type": "user-words", "chat": chat.id,
                          "live": live, "text": text})

    def hear_line(
        self, chat_id: str, stream: str, text: str, quiet: float = 0.0,
        board: bool = False, pcm: bytes = b"", asked_from: Any = None,
        note: Any = None, final: bool = False,
    ) -> dict:
        """The words so far (TEXT) of the sentence STREAM, being said to
        CHAT_ID with its whiteboard up (BOARD), QUIET seconds after the
        last of them: what can be drawn already goes to Flash. FINAL: the
        sentence is over, and TEXT is all of it. {"live": {"chat"}} once
        Flash has begun on it, so the page knows not to send it again."""

        line = self.lines.lines.get(stream)
        if final:
            if line is None or not line.started:
                self.lines.lines.pop(stream, None)
                return {}
            chat = self.chat(line.chat)
            whole = text.strip() or line.cut.said
            self._show_live(chat, stream, whole)
            # Queued before the line is over, so the turn waiting for the
            # rest of it can't end in between.
            self.send(chat, whole, mode="steer", heard=True, live=stream,
                      hint=livetalk.end_note(whole, line.cut.said),
                      asked_from=asked_from)
            self.lines.take(stream)
            return {"live": {"chat": chat.id}}
        if line is None:
            line = self.lines.get(stream, chat_id, board)
        line.at = time.monotonic()
        if line.refused:
            return {}
        if pcm and not line.started:
            line.pcm += pcm
        stretch = line.cut.feed(text, quiet)
        if not stretch:
            return {"live": {"chat": line.chat}} if line.started else {}
        first = not line.started
        if first:
            if self._not_theirs(bytes(line.pcm)):
                # A guest's turn has few tools, the board not among them,
                # and is settled once the whole sentence is heard.
                line.refused = True
                return {}
            line.pcm.clear()
            chat = self.chat(line.chat) if line.chat else self.new_chat()
            if (chat.busy or chat.queued) and self._anothers(chat):
                line.refused = True
                return {}
            line.chat = chat.id
            line.started = True
            if chat.busy or chat.queued:
                self._show_live(chat, stream, stretch)
            else:
                self.voice_notes[chat.id] = humanvoice.note_for(note)
            self.send(chat, stretch, mode="steer", heard=True, live=stream,
                      hint=livetalk.LIVE_NOTE, asked_from=asked_from)
        else:
            chat = self.chat(line.chat)
            self._show_live(chat, stream, line.cut.said)
            self.send(chat, stretch, mode="steer", heard=True, live=stream,
                      hint=livetalk.MORE_NOTE, asked_from=asked_from)
        return {"live": {"chat": chat.id}}

    @staticmethod
    def _not_theirs(pcm: bytes) -> bool:
        """Whether PCM was said by a voice held to a guest's tools."""

        try:
            from . import voiceprint

            return bool(pcm) and voiceprint.guards() and \
                voiceprint.limited(voiceprint.identify(pcm))
        except Exception:  # noqa: BLE001 -- voices aren't known here
            return False

    @staticmethod
    def _anothers(chat: Chat) -> bool:
        """Whether CHAT's turn running now is someone else's, on a Flash
        shared by a team, than whoever is asking."""

        return people.enabled() and \
            (people.current() or people.OWNER) != turn_person(chat)

    def also(self, chat: Chat, text: str, speaker: Optional[dict] = None,
             asked_from: Optional[dict] = None) -> dict:
        """TEXT, said out loud while CHAT's turn runs. {"did"}: "stopped",
        "answer" (with "say", to be read out now), "steer" (it goes to the
        turn at its next step), "queued" (a turn of its own, next), or
        "idle" when nothing is running and it is an ordinary turn."""

        kind = livetalk.sort(text)
        if not kind:
            return {"did": ""}
        with self._lock:
            going = chat.busy or chat.queued
        if not going:
            return {"did": "idle"}
        asked = {**dict(asked_from or {}),
                 **({"speaker": speaker} if speaker else {})}
        guest = False
        if speaker:
            from . import voiceprint  # only there once voices are known

            guest = voiceprint.limited(speaker)
        if guest or self._anothers(chat):
            # A guest's words never join the owner's work, nor one
            # person's another's: a turn of their own, with what they are
            # allowed, once it is done.
            self.send(chat, text, mode="queue", heard=True, asked_from=asked)
            return {"did": "queued"}
        if kind == "stop":
            self.halt(chat)
            return {"did": "stopped"}
        if kind == "ask":
            said = self._answer_aside(chat, text)
            if said:
                return {"did": "answer", "say": said}
        self.send(chat, text, mode="steer", heard=True, asked_from=asked)
        return {"did": "steer"}

    def go_on(self, chat: Chat, text: str, speaker: Optional[dict] = None,
              asked_from: Optional[dict] = None, note: Any = None) -> str:
        """TEXT, said a moment after a message Flash took to be whole: they
        had only stopped for breath. What was begun on the first half is
        dropped, and the turn starts again with all of it, which is given
        back. "" when it is too late for that, or no such thing: a tool
        has run, it is somebody else talking, or it says to stop."""

        if livetalk.sort(text) in ("", "stop"):
            return ""
        asked = {**dict(asked_from or {}),
                 **({"speaker": speaker} if speaker else {})}
        before = (extensions.turn_from.get(chat.id) or {}).get("speaker")
        if speaker or before:
            from . import voiceprint  # only there once voices are known

            if any(v and voiceprint.limited(v) for v in (speaker, before)):
                return ""
        if self._anothers(chat):
            return ""

        def first_half() -> int:
            """Where it is in the log, or -1 when it can't be taken back."""

            if not chat.heard or chat.deep or chat.pending \
                    or chat.tools_begun:
                return -1
            for i in range(len(chat.log) - 1, -1, -1):
                entry = chat.log[i]
                if entry["type"] == "user":
                    return -1 if entry.get("steer") or entry.get("live") \
                        or entry.get("chess") or entry.get("group") else i
                if entry["type"] not in ("assistant", "speaker", "stats",
                                         "note"):
                    return -1
            return -1

        with self._lock:
            at = first_half()
            if at < 0:
                return ""
            # Only this turn, and only its words: no tool of it has run.
            chat.stop.set()
        until = time.monotonic() + 3
        while (chat.busy or chat.queued) and time.monotonic() < until:
            time.sleep(0.01)
        with self._lock:
            if chat.busy or chat.queued or first_half() != at:
                return ""
            entry = chat.log[at]
            whole = livetalk.join(str(entry.get("text") or ""), text)
            files = [str(f.get("id") or "") for f in entry.get("files") or []
                     if isinstance(f, dict)]
            cut = self._cut(chat, at)
            del chat.log[at:]
            del chat.messages[cut:]
        self.hub.publish({"type": "rewound", "chat": chat.id, "keep": at,
                          "tail": []})
        self.voice_notes[chat.id] = humanvoice.note_for(note)
        self.send(chat, whole, files=[f for f in files if f], heard=True,
                  asked_from=asked)
        return whole

    def take_back(self, chat: Chat) -> bool:
        """The last message of CHAT, heard but not meant for Flash, taken
        out again. False when there is more to its turn than that."""

        with self._lock:
            at = next((i for i in range(len(chat.log) - 1, -1, -1)
                       if chat.log[i]["type"] == "user"), -1)
            if at < 0 or chat.pending or any(
                    e["type"] == "tool" for e in chat.log[at:]):
                return False
            cut = self._cut(chat, at)
            del chat.log[at:]
            del chat.messages[cut:]
        self.hub.publish({"type": "rewound", "chat": chat.id, "keep": at,
                          "tail": [], "unmeant": True})
        return True

    def _answer_aside(self, chat: Chat, question: str) -> str:
        """A short answer to QUESTION, given while CHAT's turn runs, from
        what is known already; "" when it is for the work itself."""

        from . import ai  # deferred: ai imports half of Flash
        from . import btw as side

        spark = sparks.find(chat.spark) if chat.spark else None
        model = (
            sparks.model_of(spark, chat_model(chat)) if spark
            else chat_model(chat)
        )
        if not model:
            return ""
        log = list(chat.log)
        began = max((i for i, e in enumerate(log) if e["type"] == "user"
                     and not e.get("steer")), default=0)
        steps = [str(e.get("label") or "") for e in log[began:]
                 if e["type"] == "tool"]
        messages = livetalk.side_messages(side.context(
            list(chat.messages), question,
            str(log[began].get("text") or "") if log else "",
            "" if chat.health else chat.partial,
        ), steps)
        try:
            said = side.ask(ai._client(), model, messages,
                            ai._chat_options()).strip()
        except Exception:  # noqa: BLE001 -- the work itself answers then
            return ""
        if livetalk.passed(said):
            return ""
        with self._lock:
            if chat.busy or chat.queued:
                chat.asides.append((question, said))
            else:
                chat.messages.append(
                    ai._message("user", side.aside(question, said)))
        return said

    def quick_kit(self, chat: Chat, text: str) -> "Optional[quicktalk.Kit]":
        """The tools of the spoken conversation CHAT, with those TEXT asks
        for: None for a turn that has them all."""

        if not chat.heard or chat.deep or not quicktalk.enabled():
            return None
        from . import whiteboard

        with self._lock:
            while len(self.kits) > 32:
                del self.kits[next(iter(self.kits))]
            quick = self.kits.setdefault(chat.id, quicktalk.Kit())
        _quick_offer(quick, _tools().turn_tools() + chat_tools(chat))
        names = quicktalk.brought(quick.waiting, text) \
            | quicktalk.used(chat.messages)
        if whiteboard.exists(chat.id):
            names.add("whiteboard")
        quick.bring(n for n in names if n in quick.waiting)
        return quick

    def warm_voice(self, chat_id: str = "", project: str = "") -> None:
        """Voice mode opened, or is still open: what hears is loaded, and
        a model on this computer reads what every turn of the conversation
        starts with, before anything is said."""

        from . import ai  # deferred: ai imports half of Flash

        threading.Thread(target=voice.warm, daemon=True).start()
        if not quicktalk.enabled():
            return
        known = self.chats.get(chat_id)
        if known is not None and (known.busy or known.queued or known.spark):
            return
        chat = Chat(id=chat_id or "warm", heard=True,
                    project=known.project if known else project,
                    messages=list(known.messages) if known else [],
                    model=known.model if known else "",
                    worktree=known.worktree if known else "",
                    incognito=known.incognito if known else False)
        model = chat_model(chat) or ""
        # Known before the first thing is said, wherever it runs.
        think = _quick_think(model) if model else None
        if not _model_here(model):
            return
        found = workspace.project(chat.project) if chat.project else None
        prompt = _chat_prompt(
            chat, found, ai._session_system_prompt(heard=True) + "\n\n"
            + WEB_PROMPT)
        quick = self.kits.get(chat_id) or quicktalk.Kit()
        offered = _quick_offer(
            quick, _tools().turn_tools() + chat_tools(chat)
            + _tools().think_tools(_tools().think_auto()
                                   and think_harder(model) is not None))
        client = ai._client()

        def ask() -> None:
            client.one(
                model, messages=[ai._message("system", prompt),
                                 *chat.messages, ai._message("user", "Hi.")],
                tools=offered, stream=False,
                options={**ai._chat_options(), "num_predict": 1},
                **({"think": think} if think is not None else {}))

        threading.Thread(
            target=quicktalk.warm, daemon=True,
            args=(f"{model} {chat_id}", ask, lambda: True)).start()

    # Side questions ------------------------------------------------

    def btw(self, chat: Chat, question: str) -> str:
        """Answer QUESTION on the side, from what CHAT holds, without
        tools and without joining the conversation; a turn running in
        it carries on. The answer streams to the page as "btw" events,
        none of them kept in the chat."""

        from . import ai  # deferred: ai imports half of Flash
        from . import btw as side

        question = question.strip()
        if not question:
            raise ValueError(side.USAGE)
        spark = sparks.find(chat.spark) if chat.spark else None
        model = (
            sparks.model_of(spark, chat_model(chat)) if spark
            else chat_model(chat)
        )
        if not model:
            raise ValueError("No model is set. Pick one with Alt+M.")
        asked_id = uuid.uuid4().hex[:8]
        working_on = ""
        if chat.busy or chat.queued:
            working_on = next(
                (e.get("text", "") for e in reversed(chat.log)
                 if e["type"] == "user"),
                "",
            )
        messages = side.context(
            list(chat.messages), question, working_on,
            "" if chat.health else chat.partial,
        )

        def say(**event: Any) -> None:
            self.hub.publish({
                "type": "btw", "chat": chat.id, "id": asked_id, **event,
            })

        def answer() -> None:
            try:
                said = side.ask(
                    ai._client(), model, messages, ai._chat_options(),
                    on_text=lambda piece: say(text=piece),
                )
            except Exception as exc:  # noqa: BLE001
                say(done=True, error=f"{exc.__class__.__name__}: {exc}")
                return
            say(done=True)
            # The working model hears of it: at its next step while a turn
            # runs, else with the next message.
            with self._lock:
                if chat.busy or chat.queued:
                    chat.asides.append((question, said))
                else:
                    chat.messages.append(
                        ai._message("user", side.aside(question, said))
                    )

        say(question=question)
        threading.Thread(target=answer, daemon=True).start()
        return asked_id

    def stop_debate(self, debate_id: str = "", chat: str = "") -> int:
        """Stop the debate DEBATE_ID, or every one in CHAT: what was said
        so far is kept. How many were stopped."""

        stopped = 0
        for key, going in list(self.debating.items()):
            if key == debate_id or (chat and going["chat"] == chat):
                going["stop"].set()
                stopped += 1
        return stopped

    def steer_debate(self, debate_id: str, text: str) -> None:
        """Steer DEBATE_ID: both sides take TEXT in from their next turn,
        and so does the summary."""

        text = " ".join(str(text or "").split())[:1000]
        going = self.debating.get(debate_id)
        if going is None:
            raise ValueError("That debate is over. Keep debating to go on.")
        if not text:
            raise ValueError("Say how to steer it.")
        going["steers"].append(text)

    def debate(self, chat: Chat, text: str = "", continues: str = "",
               steer: str = "", models: Optional[list] = None,
               rounds: int = 0, until: "bool | str" = False) -> str:
        """Argue a question out (debate.py), in CHAT, on a thread of its
        own: each side's words stream to the page as "debate-live"
        events, and the whole debate is kept in the chat at the end, its
        summary in what the model sees, to go on from. CONTINUES is a
        debate kept in the chat to keep going, from where it got to;
        STEER, what the user wants it to turn to."""

        from . import ai  # deferred: ai imports half of Flash
        from . import debate as argue

        before: Optional[dict] = None
        if continues:
            before = next((e for e in reversed(chat.log)
                           if e.get("type") == "debate"
                           and e.get("id") == continues), None)
            if before is None:
                raise ValueError("That debate is gone.")
            question, models = before["question"], before.get("models", [])
            until = until or argue.until_mode(before.get("until"))
        else:
            asked = argue.parse_full(text)
            question = asked["question"]
            # Picked in the page's form, or named in the text.
            models = [str(m) for m in models or [] if str(m).strip()][:2] \
                or asked["models"]
            rounds = rounds or asked["rounds"]
            until = argue.until_mode(until) or asked["until"]
        if not question:
            raise ValueError(argue.USAGE)
        if chat.busy or chat.queued:
            raise ValueError("Wait for the reply to finish first.")
        if any(g["chat"] == chat.id for g in self.debating.values()):
            raise ValueError("A debate is going on in this chat already.")
        judge = chat_model(chat)
        if not judge:
            raise ValueError("No model is set. Pick one with Alt+M.")
        # Auto is not a model: the one it picks for the question argues and
        # judges (a new chat starts on Auto, and "auto" on its own reached the
        # model server as a name it did not know)
        from . import modelchain
        asked_for = [{"role": "user", "content": question}]
        judge, _ = modelchain.resolve(ai.Config.host, judge, asked_for,
                                      ai.Config.model)
        if modelchain.is_auto(judge) or not judge:
            raise ValueError("Auto has no models to pick from: pin one, or "
                             "pick a model with Alt+M.")
        models = [modelchain.resolve(ai.Config.host, m, asked_for, judge)[0]
                  for m in models]
        debate_id = uuid.uuid4().hex[:8]
        going = {"chat": chat.id, "stop": threading.Event(),
                 "steers": [steer] if steer.strip() else []}
        self.debating[debate_id] = going

        def say(event: dict) -> None:
            self.hub.publish({"type": "debate-live", "chat": chat.id,
                              "id": debate_id, **event})

        def steers() -> list[str]:
            taken, going["steers"] = going["steers"], []
            return taken

        def go() -> None:
            try:
                done = argue.run(
                    question, ai._client(), models, judge,
                    history=list(chat.messages),
                    options=ai._chat_options(), say=say,
                    stopped=going["stop"].is_set,
                    turns=(before or {}).get("turns"), steers=steers,
                    rounds=int(rounds or argue.ROUNDS), until=until,
                )
            except Exception as exc:  # noqa: BLE001
                say({"done": True, "error": f"{exc.__class__.__name__}: "
                     f"{exc}"})
                return
            finally:
                self.debating.pop(debate_id, None)
            grew = len(done["turns"]) > len((before or {}).get("turns", []))
            if grew:
                chat.messages.extend(argue.note(done))
                self.emit(chat, {"type": "debate", "id": debate_id, **done,
                                 **({"continues": continues}
                                    if continues else {})})
                self.save(chat)
            say({"done": True, "stopped": done["stopped"],
                 "empty": not grew})

        say({"question": question, "sides": argue.SIDES,
             "turns": (before or {}).get("turns", []),
             "names": (before or {}).get("sides", []),
             "continues": continues})
        threading.Thread(target=go, daemon=True).start()
        return debate_id

    # Editing -------------------------------------------------------

    def _cut(self, chat: Chat, at: int) -> int:
        """Where, in what the model sees, the turn the message at AT in
        the log began: everything from there on came after it.

        Each turn's message carries the turn it began. A chat from
        before that is matched by counting turns back from the end.
        """

        entry = chat.log[at]
        if entry.get("turn"):
            later = [
                e["turn"] for e in chat.log[at:]
                if e["type"] == "user" and e.get("turn")
            ]
            for turn in later:
                for index, message in enumerate(chat.messages):
                    if message.get("turn") == turn:
                        return index
        else:
            turns = sum(
                1 for e in chat.log[at:]
                if e["type"] == "user" and not e.get("steer")
                or e["type"] == "note" and e.get("text") == WAKE_TEXT
            )
            for index in range(len(chat.messages) - 1, -1, -1):
                message = chat.messages[index]
                if (
                    message.get("role") == "user"
                    and not context.is_summary(message)
                    and not str(message.get("content") or "")
                    .startswith(STEER_NOTE)
                ):
                    turns -= 1
                    if turns == 0:
                        return index
        # None of it is in what the model sees: those turns failed, or
        # were summarized to make room, and a summary can't be undone.
        if any(context.is_summary(m) for m in chat.messages):
            raise ValueError(
                "That part of the chat was summarized to make room, "
                "so it can't be changed."
            )
        return len(chat.messages)

    def _message_at(self, chat: Chat, at: int) -> dict:
        if not 0 <= at < len(chat.log):
            raise ValueError("That message is not in the chat any more.")
        entry = chat.log[at]
        if entry["type"] != "user" or entry.get("steer"):
            raise ValueError("Only a message you sent can be edited.")
        return entry

    def edit(
        self, chat: Chat, at: int, text: str,
        files: Optional[list] = None,
    ) -> None:
        """Send the message at AT in the log again, as TEXT.

        The chat goes back to just before it and the turn runs again.
        What came after is kept as the message's earlier version, to
        go back to.
        """

        text = text.strip()
        with self._lock:
            if chat.busy or chat.queued:
                raise ValueError("Wait for the reply to finish.")
            entry = self._message_at(chat, at)
            if files is None:
                files = entry.get("files") or []
            if not text and not files:
                raise ValueError("The message is empty.")
            cut = self._cut(chat, at)
            group = entry.get("group") or entry.get("turn") \
                or uuid.uuid4().hex[:8]
            versions = chat.branches.setdefault(group, [None])
            versions[int(entry.get("version") or 0)] = {
                "log": chat.log[at:], "messages": chat.messages[cut:],
            }
            versions.append(None)
            del chat.log[at:]
            del chat.messages[cut:]
            chat.stop.clear()
            chat.queued = True
            chat.heard = False
            self._asks_again(chat, text)
        self.hub.publish({
            "type": "rewound", "chat": chat.id, "keep": at, "tail": [],
        })
        self._begin(chat, text, False, files, {
            "group": group, "version": len(versions) - 1,
            "versions": len(versions),
        })
        threading.Thread(
            target=self._run, args=(chat, text, files), daemon=True,
        ).start()

    def show_version(self, chat: Chat, at: int, version: int) -> None:
        """Show another version of the edited message at AT, and the
        chat as it went on from that version."""

        with self._lock:
            if chat.busy or chat.queued:
                raise ValueError("Wait for the reply to finish.")
            entry = self._message_at(chat, at)
            group = str(entry.get("group") or "")
            versions = chat.branches.get(group)
            now = int(entry.get("version") or 0)
            if not versions or not 0 <= version < len(versions) \
                    or versions[version] is None:
                raise ValueError("That version is not here.")
            if version == now:
                return
            cut = self._cut(chat, at)
            versions[now] = {
                "log": chat.log[at:], "messages": chat.messages[cut:],
            }
            shown, versions[version] = versions[version], None
            tail = list(shown["log"])
            tail[0] = {
                **tail[0], "group": group, "version": version,
                "versions": len(versions),
            }
            chat.log[at:] = tail
            chat.messages[cut:] = shown["messages"]
        self.save(chat)
        self.hub.publish({
            "type": "rewound", "chat": chat.id, "keep": at, "tail": tail,
        })

    # Forks --------------------------------------------------------

    def fork(self, chat: Chat, at: int) -> str:
        """Fork CHAT after the turn whose reply is at AT in its log: the
        chat goes on from there as a new fork, and the way it went before
        is kept as the fork it was. The same chat; only what it shows
        changes. Returns the new fork's id."""

        with self._lock:
            if chat.busy or chat.queued:
                raise ValueError("Wait for the reply to finish.")
            if not 0 <= at < len(chat.log):
                raise ValueError("That message is not in the chat any more.")
            # The whole of that turn: up to the next message sent.
            after = next((
                i for i in range(at + 1, len(chat.log))
                if chat.log[i]["type"] == "user"
                and not chat.log[i].get("steer")
            ), None)
            keep = len(chat.log) if after is None else after
            cut = len(chat.messages) if after is None \
                else self._cut(chat, after)
            if not chat.forks:
                chat.forks["main"] = {
                    "id": "main", "parent": "", "at": -1,
                    "label": chat.title, "created": chat.created,
                }
                chat.fork = "main"
            self._park(chat)
            made = uuid.uuid4().hex[:8]
            said = next((
                str(e.get("text") or "") for e in reversed(chat.log[:keep])
                if e["type"] in ("assistant", "user")
                and str(e.get("text") or "").strip()
            ), "")
            chat.forks[made] = {
                "id": made, "parent": chat.fork, "at": keep - 1,
                "label": " ".join(said.split())[:80] or "Fork",
                "created": time.time(),
            }
            del chat.log[keep:]
            del chat.messages[cut:]
            chat.branches = json.loads(json.dumps(chat.branches))
            chat.fork = made
        self._forked(chat)
        return made

    def _park(self, chat: Chat) -> None:
        """Keep the fork showing aside, as it is now."""

        chat.forks[chat.fork].update(
            log=list(chat.log), messages=list(chat.messages),
            branches=chat.branches,
        )

    def switch_fork(self, chat: Chat, fork_id: str) -> None:
        """Show fork FORK_ID of CHAT, keeping the one showing aside."""

        with self._lock:
            if chat.busy or chat.queued:
                raise ValueError("Wait for the reply to finish.")
            found = chat.forks.get(fork_id)
            if found is None:
                raise ValueError("That fork is not in this chat.")
            if fork_id == chat.fork:
                return
            self._park(chat)
            chat.log = list(found.pop("log", None) or [])
            chat.messages = list(found.pop("messages", None) or [])
            chat.branches = found.pop("branches", None) or {}
            chat.fork = fork_id
        self._forked(chat)

    def delete_fork(self, chat: Chat, fork_id: str) -> None:
        """Let fork FORK_ID of CHAT go. Its own forks move up to the one it
        came from (or, for the first fork, under the oldest of them). The
        one showing goes to where it came from first; with one fork left,
        the chat has no forks at all."""

        with self._lock:
            if chat.busy or chat.queued:
                raise ValueError("Wait for the reply to finish.")
            gone = chat.forks.get(fork_id)
            if gone is None:
                raise ValueError("That fork is not in this chat.")
            parent = gone.get("parent", "")
            kids = sorted(
                (f for f in chat.forks.values()
                 if f.get("parent") == fork_id),
                key=lambda f: f.get("created", 0),
            )
            if not parent and kids:
                parent = kids[0]["id"]
                kids[0]["parent"] = ""
            for kid in kids:
                if kid["id"] != parent:
                    kid["parent"] = parent
            if fork_id == chat.fork:
                showing = parent if parent in chat.forks else next(
                    f for f in chat.forks if f != fork_id)
                found = chat.forks[showing]
                chat.log = list(found.pop("log", None) or [])
                chat.messages = list(found.pop("messages", None) or [])
                chat.branches = found.pop("branches", None) or {}
                chat.fork = showing
            del chat.forks[fork_id]
            if len(chat.forks) < 2:
                chat.forks.clear()
                chat.fork = ""
        self._forked(chat)

    def _forked(self, chat: Chat) -> None:
        self.save(chat)
        self.hub.publish({"type": "forked", "chat": chat.id,
                          "log": chat.log, "forks": len(chat.forks)})
        self.hub.publish({"type": "chats", "chat": chat.id})

    def fork_tree(self, chat: Chat) -> list[dict]:
        """CHAT's forks for the graph: each with where it came from, how
        long it is, and its last words, the one showing marked."""

        found = []
        for fork in chat.forks.values():
            showing = fork["id"] == chat.fork
            log = chat.log if showing else fork.get("log") or []
            said = [e for e in log if e.get("type") in ("user", "assistant")
                    and str(e.get("text") or "").strip()]
            last = " ".join(str(said[-1]["text"]).split())[:90] \
                if said else ""
            found.append({
                "id": fork["id"], "parent": fork.get("parent", ""),
                "label": fork.get("label", ""), "created":
                fork.get("created", 0), "messages": len(said),
                "last": last, "current": showing,
            })
        return found

    def retry(self, chat: Chat) -> None:
        """Try a failed turn again. One that broke on a model call is
        carried on from there: that call is asked again, and the steps
        the turn took stand. Any other runs again from its message: the
        error and whatever the turn showed before it leave the chat, and
        a steer sent during it waits to be read again.
        """

        with self._lock:
            if chat.busy or chat.queued:
                raise ValueError("Wait for the reply to finish.")
            if not chat.log or not chat.log[-1].get("retry"):
                raise ValueError("Nothing to retry.")
            self._asks_again(chat)
            if chat.log[-1].get("resume"):
                # After a restart: carried on by the chat's own speaker.
                self.resumable.setdefault(
                    chat.id, chat.log[-1].get(
                        "resume_spark", chat.spark or ""))
                # Only the model call that failed is asked again: the
                # error goes, and every step before it stays.
                del chat.log[-1]
                chat.stop.clear()
                chat.queued = True
                keep = len(chat.log)
            else:
                keep = -1
        if keep >= 0:
            self.hub.publish({"type": "retrying", "chat": chat.id,
                              "keep": keep})
            threading.Thread(
                target=self._run, args=(chat, "", []),
                kwargs={"resume": True}, daemon=True,
            ).start()
            return
        with self._lock:
            if chat.busy or chat.queued:
                raise ValueError("Wait for the reply to finish.")
            at = next((
                i for i in range(len(chat.log) - 1, -1, -1)
                if chat.log[i]["type"] == "user"
                and not chat.log[i].get("steer")
            ), None)
            if at is None:
                raise ValueError("Nothing to retry.")
            entry = chat.log[at]
            steers = [
                {
                    "id": uuid.uuid4().hex[:8],
                    "text": e.get("text", ""),
                    "mode": "steer",
                    "files": e.get("files") or [],
                }
                for e in chat.log[at + 1:]
                if e["type"] == "user" and e.get("steer")
            ]
            del chat.log[at + 1:]
            chat.pending[:0] = steers
            chat.stop.clear()
            chat.queued = True
            self.started[chat.id] = at
        self.hub.publish({"type": "retrying", "chat": chat.id, "keep": at + 1})
        if steers:
            self._publish_pending(chat)
        threading.Thread(
            target=self._run,
            args=(chat, entry.get("text", ""), entry.get("files") or []),
            daemon=True,
        ).start()

    def _take_back(self, chat: Chat) -> bool:
        """Take a failed turn's message back out of what the model sees,
        as the terminal does, so it is not left there unanswered. True
        when the turn had a message of its own to try again."""

        asked = self.asked.pop(chat.id, None)
        for at, message in enumerate(chat.messages):
            if message is asked:
                del chat.messages[at:]
                break
        at = self.started.pop(chat.id, None)
        return (
            at is not None and at < len(chat.log)
            and chat.log[at]["type"] == "user"
        )

    def _publish_pending(self, chat: Chat) -> None:
        self.hub.publish({
            "type": "pending", "chat": chat.id,
            "pending": shown_pending(chat.pending),
        })

    def take_asides(self, chat: Chat) -> list:
        """Side questions answered since the model's last step, taken off the
        list."""

        with self._lock:
            taken, chat.asides = chat.asides, []
        return taken

    def take_steers(self, chat: Chat) -> list[dict]:
        """The steering messages waiting for this turn, taken off the
        list and shown in the chat where the model reads them."""

        with self._lock:
            steers = [p for p in chat.pending if p["mode"] == "steer"]
            chat.pending = [p for p in chat.pending if p["mode"] != "steer"]
        if not steers:
            return []
        self._publish_pending(chat)
        for item in steers:
            if item.get("live"):
                continue        # in the chat already, as it was said
            event: dict = {"type": "user", "text": item["text"],
                           "steer": True}
            if item.get("files"):
                event["files"] = item["files"]
            self.emit(chat, event)
        return steers

    def _title(self, chat: Chat) -> None:
        """After a chat's first turn: the model names it, when the user
        has that on, on a thread of its own. Not over a name they gave
        it meanwhile, and only once."""

        from . import ai  # deferred: ai imports half of Flash

        was, chat.auto_title = chat.auto_title, ""
        if not titles.enabled() or chat.title != was or chat.health:
            # One about their health keeps their own first words.
            return
        asked = next(
            (e.get("text", "") for e in chat.log if e["type"] == "user"), "",
        )
        answered = humanvoice.strip(next(
            (e.get("text", "") for e in chat.log
             if e["type"] == "assistant" and (e.get("text") or "").strip()),
            "",
        ))
        spark = sparks.find(chat.spark) if chat.spark else None
        model = (
            sparks.model_of(spark, chat_model(chat)) if spark
            else chat_model(chat)
        )
        if not asked.strip() or not model:
            return

        def name() -> None:
            if chat.heard and _model_here(model):
                # One model on this computer does one thing at a time, and
                # a title would hold up the next thing they say.
                self._until_quiet(chat)
            try:
                said = titles.write(
                    ai._client(), model, asked, answered, TITLE_CHARS,
                    ai._chat_options(),
                )
            except Exception:  # noqa: BLE001
                return  # its first message still names it
            if said and chat.title == was and chat.id in self.chats:
                chat.title = said
                self.save(chat)
                self.hub.publish({
                    "type": "retitle", "chat": chat.id, "from": was,
                    "title": said,
                })
                self.hub.publish({"type": "chats", "chat": chat.id})

        threading.Thread(target=name, daemon=True).start()

    @staticmethod
    def _until_quiet(chat: Chat, still: float = 45.0,
                     longest: float = 1800.0) -> None:
        """Waits until nothing has been said in the spoken conversation
        CHAT for STILL seconds, LONGEST at most."""

        began = last = time.monotonic()
        length = len(chat.log)
        while time.monotonic() - last < still and \
                time.monotonic() - began < longest:
            time.sleep(1)
            if chat.busy or chat.queued or len(chat.log) != length:
                last, length = time.monotonic(), len(chat.log)

    def _take_next(self, chat: Chat) -> Optional[dict]:
        """The next waiting message to run as a turn, if any. A steer
        the turn ended before it could read comes first: it is older.
        Stopping emptied the list, so anything here was sent after it,
        and runs. Called with the lock held."""

        if not chat.pending:
            if chat.saved_doc is None:
                return None
            saved, chat.saved_doc = chat.saved_doc, None
            chat.queued = True
            chat.stop.clear()
            return _saved_turn(saved)
        item = chat.pending.pop(0)
        chat.queued = True
        if item.get("heard"):
            chat.heard = True
        chat.stop.clear()
        # The turn it starts was asked from where it was.
        extensions.turn_from[chat.id] = extensions.turn_from.pop(
            f"{chat.id}:{item.get('id', '')}", {})
        return item

    @contextlib.contextmanager
    def _turn_slot(self, chat: Chat, folder: Optional[str] = None):
        """Hold a place for CHAT's turn, run in FOLDER (None: Flash's own).
        Yields whether it is held.

        Chats' turns run side by side, as many at once as
        parallel_chats() allows. The process has one working folder,
        which every relative path and shell command goes by, so turns run
        together only while they work in the same one: a turn in another
        project's folder waits for those to end, and the process is in
        its folder from when the first of its turns starts until the last
        one ends.

        Waiting is not blind: Stop on a chat that waits gives up its
        place at once (yields False, and the turn is not run), and a chat
        that waits long says in its log whose turn it is waiting for."""

        if folder and not os.path.isdir(folder):
            raise FileNotFoundError(
                f"the project's folder {folder} is not there any more"
            )
        key = os.path.realpath(folder) if folder else ""
        turns = self.turns
        said = False
        waited = time.monotonic()
        while True:
            with turns.cond:
                if chat.stop.is_set():
                    chat.waiting_for = ""
                    held = False
                    break
                if turns.room_for(key):
                    turns.enter(chat, key, folder)
                    chat.waiting_for = ""
                    held = True
                    break
                holder = turns.blocking(key)
            chat.waiting_for = holder.title if holder is not None else ""
            if not said and time.monotonic() - waited > QUEUE_NOTE_SECONDS \
                    and holder is not None and holder is not chat:
                said = True
                why = ("it works in another folder"
                       if turns.other_folder(key)
                       else f"{parallel_chats()} chats are answering "
                       "already")
                self.emit(chat, {
                    "type": "note",
                    "text": f"Waiting for \u201c{holder.title}\u201d to "
                            f"finish its turn: {why}. Stop takes this one "
                            "off the line.",
                })
                self.hub.publish({"type": "status"})
            with turns.cond:
                turns.cond.wait(.2)
        if not held:
            yield False
            return
        try:
            yield True
        finally:
            with turns.cond:
                turns.leave(chat)
                turns.cond.notify_all()

    @property
    def turn_holder(self) -> Optional[Chat]:
        """A chat whose turn is running now, if any."""

        return self.turns.any_running()

    def halt(self, chat: Chat) -> None:
        """Stop the turn CHAT is running, and everything it has going,
        now. What waits to run is left (unqueue drops it)."""

        # First, before anything that could be slow: the turn sees it at
        # its next word from the model and before its next tool call, and
        # a chat still waiting for its turn gives up its place.
        chat.stop.set()
        # A command it is running ends now, not when it would have.
        _tools().stop_commands(chat.id)
        # A call Flash is on stops mid-word, and the Mac gets its own
        # microphone and speakers back.
        calls.halt(chat.id)
        # The sub-agents it started (and their commands) and the debates
        # it is running stop too: they are its tool calls, in another
        # thread.
        for agent_id in list(self.owned(chat.id)):
            with contextlib.suppress(Exception):
                subagents.stop(agent_id)
        self.stop_debate(chat=chat.id)

    def send_now(self, chat: Chat, item_id: str) -> None:
        """Stop the running turn and run the waiting message ITEM_ID next,
        ahead of the rest."""

        with self._lock:
            found = next((p for p in chat.pending if p["id"] == item_id), None)
            if found is None:
                raise ValueError("That message has already been sent.")
            chat.pending.remove(found)
            found["mode"] = "queue"
            chat.pending.insert(0, found)
        self._publish_pending(chat)
        if chat.busy:
            self.halt(chat)

    def unqueue(self, chat: Chat) -> list[dict]:
        """Drop every waiting message, handing back the messages."""

        with self._lock:
            items, chat.pending = chat.pending, []
        if items:
            self._publish_pending(chat)
        return items

    def _run(
        self, chat: Chat, text: str, files: Optional[list] = None,
        quiet: str = "", deep: bool = False, resume: bool = False,
        chess: str = "",
    ) -> None:
        # A local backend runs one generation at a time, and this turn
        # is the one somebody is now waiting on.
        learning.cancel()

        # One runner per chat, so its waiting messages go in the order
        # they were sent. The lock is let go between turns, so another
        # chat is not held up behind a long queue.
        following: Optional[dict] = {
            "text": text, "files": files or [], "quiet": quiet,
            "deep": deep, "resume": resume, "chess": chess,
        }
        while following is not None:
            text, files = following["text"], following.get("files") or []
            try:
                place = where(chat, workspace.project(chat.project)
                              if chat.project else None)
            except Exception:  # noqa: BLE001 -- the turn says what failed
                place = None
            # A project folder that is gone: the turn takes its place
            # and then says so in the chat.
            gone = place if place and not os.path.isdir(place) else None
            with self._turn_slot(chat, None if gone else place) as held:
                chat.queued = False
                chat.busy = True
                chat.quiet = following.get("quiet") or ""
                chat.deep = _deep_of(following.get("deep"))
                self.emit(chat, {"type": "busy", "busy": True})
                # A move on a chess board is watched as it happens: a
                # quiet turn, which nothing announces begun or finished.
                board_move = bool(following.get("chess"))
                # Followed by any extension that asked to be.
                progress.begin("web", chat.id, chat.title, text,
                               quiet=board_move)
                begun = len(chat.log)
                try:
                    found = (
                        workspace.project(chat.project)
                        if chat.project else None
                    )
                    if gone:
                        raise FileNotFoundError(
                            f"the project's folder {gone} is not there "
                            "any more")
                    if chat.stop.is_set() or not held:
                        self.emit(chat, {"type": "note", "text": "Stopped."})
                    else:
                        # Its commands are this chat's, for Stop to end. On
                        # a team, the turn is for whoever sent it, in the
                        # mode they are allowed.
                        person = turn_person(chat)
                        chat.asked_by = person or ""
                        with _tools().running_as(chat.id), \
                                people.acting(person,
                                              turn_voice(self, chat)), \
                                _tools().mode_for_turn(turn_mode(
                                    chat, person)):
                            run_turn(self, chat, text, found, files,
                                     resume=bool(following.get("resume")))
                    progress.end(*_outcome(chat, begun))
                except Exception as exc:  # noqa: BLE001
                    progress.failed(f"{exc.__class__.__name__}: {exc}")
                    failed: dict = {
                        "type": "error",
                        "text": f"{exc.__class__.__name__}: {exc}",
                    }
                    if chat.id in self.resumable:
                        # Retry asks the model again from the steps the
                        # turn took: the message stays where it is.
                        failed["retry"] = failed["resume"] = True
                        failed["resume_spark"] = self.resumable[chat.id]
                        self.asked.pop(chat.id, None)
                    elif self._take_back(chat):
                        failed["retry"] = True
                    self.emit(chat, failed)
                finally:
                    chat.quiet = ""
                    progress.end(False)
                    self.asked.pop(chat.id, None)
                    self.started.pop(chat.id, None)
                    said = humanvoice.strip(_reply_since(chat, begun))
                    if said and chat.health:
                        # Seen on a lock screen: that it answered, not what.
                        from . import health

                        said = health.QUIET_SUMMARY
                    if said and not board_move:
                        self.hub.note("reply", chat.title, said, chat.id)
                    # Saved before it is done: whatever looks once it is
                    # done finds the reply on disk too.
                    chat.partial = chat.thinking = ""
                    self.save(chat)
                    if (not chat.incognito and chat.log
                            and chat.log[-1].get("resume")
                            and "resume_spark" in chat.log[-1]):
                        # Retry is now durable, including its speaker.
                        self.resumable.pop(chat.id, None)
                    with self._lock:
                        following = self._take_next(chat)
                        chat.busy = False
                    if following is None:
                        self.apns.enqueue({
                            "type": "apns-finished", "chat": chat.id,
                            "ok": _outcome(chat, begun)[0],
                        })
                    self.emit(chat, {"type": "busy", "busy": False})
                    self.hub.publish({"type": "status"})
            # Not after one cut short: the next turn's reply names it.
            if chat.auto_title and not chat.stop.is_set():
                self._title(chat)
            # A spark's report that came in while the turn ran.
            if following is None:
                self.post_spark_reports()
            if following is not None:
                self._publish_pending(chat)
                self._begin(
                    chat, following["text"], bool(following.get("note")),
                    following.get("files") or [],
                    note=following.get("note") or "",
                    chess=following.get("chess") or "",
                    live=following.get("live") or "",
                    hint=following.get("hint") or "",
                )


# --- A turn --------------------------------------------------------------


def _outcome(chat: Chat, begun: int) -> tuple[bool, str, str]:
    """How the turn that began at BEGUN in CHAT's log went, for
    progress.end: done, its reply's first words, or what stopped it."""

    added = chat.log[begun:]
    errors = [e.get("text", "") for e in added if e["type"] == "error"]
    if errors:
        return False, "", errors[-1]
    if chat.stop.is_set():
        return False, "", "Stopped."
    replies = [
        e.get("text", "") for e in added
        if e["type"] == "assistant" and (e.get("text") or "").strip()
    ]
    return True, replies[-1] if replies else "", ""


@dataclass
class Streamed:
    content: str = ""
    thinking: str = ""
    calls: list = field(default_factory=list)
    stopped: bool = False
    tokens: int = 0
    seconds: float = 0.0
    # A woken turn's word that it found nothing to do: never shown.
    quiet: bool = False


# Tools the model has in a chat in the browser, for the chat itself.
# Chats working with chats: one starts another for a piece of work that
# wants its own conversation (another model, another project, a long
# job the user can watch and join in the sidebar), sends it more, and
# reads what it said. The chat that sent is woken when it answers.
# How long a chat waits for its turn before its log says what it is
# waiting for.
QUEUE_NOTE_SECONDS = 3.0

HANDOFF_PREVIEW = 1500   # characters of an answer carried in the wake note
HANDOFF_READ = 6000      # characters read_chat gives back, at most

START_CHAT_TOOL = {
    "type": "function",
    "function": {
        "name": "start_chat",
        "description": (
            "Start a new chat of its own for a piece of work, give it the "
            "task, and return at once with its id. It shows in the "
            "user's sidebar, where they can watch it and join in. Use it "
            "when the work wants its own conversation: on another model, "
            "in another project, or long enough to follow separately, "
            "and when you will want to send it more afterwards "
            "(message_chat). For a one-off you only need the answer to, "
            "use agent instead. You are woken with its answer when it "
            "finishes each reply; end your turn after starting it."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "task": {
                    "type": "string",
                    "description": (
                        "Everything the new chat needs to do the work "
                        "with no other context: what, where, what to "
                        "report back."
                    ),
                },
                "title": {
                    "type": "string",
                    "description": "A few words for the sidebar.",
                },
                "model": {
                    "type": "string",
                    "description": (
                        "The model it runs on, when the user named one "
                        "or the work needs a different one. Leave it out "
                        "for this chat's."
                    ),
                },
                "project": {
                    "type": "string",
                    "description": (
                        "The user's project it works in, by name, if not "
                        "this chat's."
                    ),
                },
            },
            "required": ["task"],
        },
    },
}

MESSAGE_CHAT_TOOL = {
    "type": "function",
    "function": {
        "name": "message_chat",
        "description": (
            "Send a message to another of the user's chats (one you "
            "started, or one the user named) as from this chat: a follow-"
            "up, an answer to its question, more work. It replies in "
            "that chat on its own, and you are woken with what it says. "
            "If it is busy, the message waits for its turn."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "chat": {
                    "type": "string",
                    "description": "Its id, or its title.",
                },
                "text": {"type": "string", "description": "The message."},
            },
            "required": ["chat", "text"],
        },
    },
}

READ_CHAT_TOOL = {
    "type": "function",
    "function": {
        "name": "read_chat",
        "description": (
            "Read another of the user's chats: whether it is working, "
            "and its latest replies. With no chat, the chats this one "
            "started or messaged, and how each stands."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "chat": {
                    "type": "string",
                    "description": "Its id, or its title.",
                },
                "last": {
                    "type": "integer",
                    "description": (
                        "How many of its latest replies (1 to 5, "
                        "default 2)."
                    ),
                },
            },
        },
    },
}

TITLE_TOOL = {
    "type": "function",
    "function": {
        "name": "title_chat",
        "description": (
            "Give this chat a new title when the one it has no longer says "
            "what it is about: it was named from a message you misread, "
            "or the talk has moved on to something else. A few words, "
            "like a heading. Not for every turn: only when the title is "
            "wrong."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "title": {
                    "type": "string",
                    "description": "The new title: a few words, no quotes.",
                },
            },
            "required": ["title"],
        },
    },
}

END_VOICE_TOOL = {
    "type": "function",
    "function": {
        "name": "end_conversation",
        "description": (
            "End this spoken conversation once your reply has been said: "
            "when the user is done (they said goodbye, or that is all), or "
            "it has come to a natural end. Voice mode turns off after your "
            "reply. Still answer them as usual."
        ),
        "parameters": {"type": "object", "properties": {}},
    },
}


# The most marks one step of a guide may put on a photo, and the most
# words of a label on one.
GUIDE_MARKS = 6
GUIDE_LABEL_CHARS = 40

GUIDE_TOOL = {
    "type": "function",
    "function": {
        "name": "guide_step",
        "description": (
            "Walk the user through something hands-on with their camera, "
            "one step at a time: show this step on the photo you just "
            "got, circling or pointing at what to touch, turn, press or "
            "look at. For when they want to be shown how to do it (fix, "
            "set up, assemble, find, use). One step per call, then say "
            "the step in a sentence or two and stop: their next message "
            "brings a new photo, so check the step was done before you "
            "show the next one. Positions are fractions of the photo: x "
            "from its left edge, y from its top, 0 to 1."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "step": {"type": "integer",
                         "description": "This step's number, from 1."},
                "of": {"type": "integer",
                       "description": "How many steps, as best you know."},
                "say": {"type": "string",
                        "description": "The step, short: what to do."},
                "marks": {
                    "type": "array",
                    "description": "Up to 6 things to point out.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "x": {"type": "number"},
                            "y": {"type": "number"},
                            "size": {
                                "type": "number",
                                "description": "Its width, as a fraction "
                                "of the photo's: 0.05 for a button, 0.3 "
                                "for a whole panel.",
                            },
                            "label": {"type": "string"},
                            "kind": {
                                "type": "string",
                                "enum": ["circle", "arrow"],
                                "description": "circle (the default) "
                                "rings it; arrow points at it.",
                            },
                        },
                        "required": ["x", "y"],
                    },
                },
                "done": {
                    "type": "boolean",
                    "description": "True on the last call, once it is all "
                    "done: the guide closes.",
                },
            },
            "required": ["say"],
        },
    },
}


WAIT_TOOL = {
    "type": "function",
    "function": {
        "name": "wait_for",
        "description": (
            "Set this task aside until something happens, then carry on "
            "in this chat, knowing all you did: a time comes (\"in two "
            "hours, check the download\"), a command succeeds (\"when CI "
            "is green, deploy\": `gh pr checks 12`), or something you look "
            "for with your tools is so (\"their reply is in my inbox\"), "
            "or something comes in: a new email, a new iMessage, a change "
            "in a connected app (events, looked for without the model). "
            "With events and keep, you wake up for each one that comes in "
            "and go on waiting: \"wait for new messages and answer "
            "them\". It outlasts Flash restarting. Set it, tell the user "
            "what you are waiting for, and end your turn: you are woken "
            "when it is over, or told when you gave up. Give at or "
            "in_minutes for a "
            "time, command or check for a condition, or a time and a "
            "condition to start looking then."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "what": {"type": "string", "description": (
                    "What you are waiting for, in a few words, as the "
                    "user will see it."
                )},
                "then": {"type": "string", "description": (
                    "What to do once it happens: written for yourself, "
                    "with what you will need."
                )},
                "at": {"type": "string", "description": (
                    "A local date and time, ISO 8601: 2026-10-23T09:00."
                )},
                "in_minutes": {"type": "number", "description": (
                    "Or minutes from now. With events or a condition, "
                    "this is when looking starts, not how long: to watch "
                    "for the next 5 minutes, leave it out and give "
                    "give_up_after_hours."
                )},
                "command": {"type": "string", "description": (
                    "A shell command that succeeds (exit 0) once it is "
                    "so, run every so often here. The user says yes to "
                    "it once."
                )},
                "check": {"type": "string", "description": (
                    "Or, in words, what has to be so: looked for with "
                    "your tools every so often, changing nothing."
                )},
                "events": {"type": "string", "description": (
                    "Or what coming in ends the wait, space-separated: "
                    "email (a new email), imessage (a new iMessage, on a "
                    "Mac), call (a call ringing, from anyone, on a Mac), "
                    "call:<name> (a call from that person), mcp:<server> "
                    "(a change in a connected MCP server), home:<device> "
                    "or home:<device>=<state> (a device at home changing, "
                    "like home:mailbox=open), case:open, case:away or "
                    "case:snap (the case of the user's headphones opened, "
                    "closed on both earbuds, or shut and opened again at "
                    "once). You are told what came in. "
                    "Watching starts "
                    "now unless at or in_minutes is given."
                )},
                "keep": {"type": "boolean", "description": (
                    "With events: wake for each one and go on waiting, "
                    "until cancel_wait or the user stops it. Defaults to "
                    "true when events has a call event; false otherwise."
                )},
                "every_minutes": {"type": "number", "description": (
                    f"How often to look. Default {waits.DEFAULT_EVERY}."
                )},
                "give_up_after_hours": {"type": "number", "description": (
                    "Stop looking after this long. Default "
                    f"{waits.DEFAULT_GIVE_UP_HOURS}."
                )},
            },
            "required": ["what", "then"],
        },
    },
}

CANCEL_WAIT_TOOL = {
    "type": "function",
    "function": {
        "name": "cancel_wait",
        "description": (
            "Stop waiting for something you set with wait_for, by its id: "
            "it is no longer needed, or the user asked."
        ),
        "parameters": {
            "type": "object",
            "properties": {"id": {"type": "string"}},
            "required": ["id"],
        },
    },
}


EDIT_WAIT_TOOL = {
    "type": "function",
    "function": {
        "name": "edit_wait",
        "description": (
            "Change something you are waiting for with wait_for, by its "
            "id, in place: the same wait and card, now waiting for what "
            "you say. Give only what changes, as wait_for takes it (what, "
            "then, at or in_minutes, command, check, events, keep, "
            "every_minutes, give_up_after_hours); \"\" takes one away. A "
            "new command is put to the user again."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "id": {"type": "string"},
                **WAIT_TOOL["function"]["parameters"]["properties"],
            },
            "required": ["id"],
        },
    },
}


def _tools():
    from . import tools  # deferred: tools imports a lot

    return tools


def _reply_since(chat: Chat, begun: int) -> str:
    """The last reply a turn wrote, from log entry BEGUN on: "" if none."""

    for entry in reversed(chat.log[begun:]):
        text = str(entry.get("text") or "").strip()
        if entry.get("type") == "assistant" and text:
            return str(entry["text"]).strip()
    return ""


SWITCH_MODEL_TOOL = {
    "type": "function",
    "function": {
        "name": "switch_model",
        "description": (
            "Carry on this chat on another model, from your next step: when "
            "the user asks (\"switch to X, write the code, then go back to Y "
            "and do the rest\"), or a part of the work wants one. Say the "
            "model by its name as the model menu shows it: a name alone is on "
            "the user's default account, and \"@service:account/model\" on "
            "another one, only when they ask for that account. The user is "
            "asked first unless UltraAuto is on. Switch back the same way "
            "when that part is done, if they asked you to."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "model": {"type": "string",
                          "description": "The model, as named in the model "
                                         "menu (\"Fable 5.2\")."},
                "why": {"type": "string",
                        "description": "A few words: what it is for."},
            },
            "required": ["model"],
        },
    },
}


def _model_key(name: str) -> str:
    """NAME as compared: lower case, letters and digits only."""

    return re.sub(r"[^a-z0-9]", "", str(name or "").lower())


def find_model(asked: str, listed: list[str]) -> str:
    """The model in LISTED that ASKED names ("Fable 5.2", "fable-5-2",
    "claude-fable-5-2:latest"), or ""."""

    want = _model_key(asked)
    if not want:
        return ""
    keys = {
        name: _model_key(name.rpartition("/")[2].split(":")[0]
                         .removeprefix("@"))
        for name in listed
    }
    for name, key in keys.items():
        if key == want or _model_key(name) == want:
            return name
    found = [name for name, key in keys.items() if want in key]
    return min(found, key=len) if found else ""


def switch_model(session: "Session", chat: Chat, args: dict, ai_mod) -> str:
    """switch_model: CHAT carries on, from the next step, on another model."""

    from . import tools as flash_tools  # deferred: tools imports a lot

    asked = str(args.get("model") or "").strip()
    if not asked:
        return "Error: say the model."
    listed = list_models(ai_mod) or []
    if asked.startswith("@"):
        # Said whole: on the account it names, or the default one.
        asked = modelaccounts.shown(asked)
    model = find_model(asked, listed)
    try:
        # Said by its name alone, a model is on the default account.
        model = modelaccounts.picked(model, asked)
    except modelaccounts.NotOnAccount as exc:
        return f"Error: {exc.error}"
    if not model:
        shown = ", ".join(listed[:20]) or "none could be listed"
        return f"Error: no model called {asked!r} here. The models: {shown}."
    if model == chat_model(chat):
        return f"Already on {model}."
    why = " ".join(str(args.get("why") or "").split())[:120]
    if not flash_tools.ultra_auto() and not flash_tools._user_allows(
        f"Switch this chat to {model}" + (f" ({why})" if why else "") + "?"
    ):
        return ("The user said no: this chat stays on "
                f"{chat_model(chat) or 'its model'}.")
    before = chat_model(chat)
    chat.model = model
    session.emit(
        chat,
        {
            "type": "note",
            "text": f"Switched to {model}" + (f": {why}" if why else "") + ".",
        },
    )
    session.hub.publish({"type": "chats", "chat": chat.id})
    session.save(chat)
    return (f"Switched from {before or 'the default'} to {model}. Your next "
            "step runs on it. "
            "Switch back with switch_model when that part is done, if the "
            "user asked.")


def chat_tools(chat: Chat) -> list[dict]:
    """The tools for CHAT itself: retitling it, waiting for something,
    working with other chats, and in a spoken conversation, ending
    that."""

    return _tools()._theirs([
        TITLE_TOOL, WAIT_TOOL, EDIT_WAIT_TOOL, CANCEL_WAIT_TOOL,
        START_CHAT_TOOL, MESSAGE_CHAT_TOOL, READ_CHAT_TOOL,
        *([] if chat.spark else [SWITCH_MODEL_TOOL]),
        *([END_VOICE_TOOL] if chat.heard else []),
        *([GUIDE_TOOL] if latest_photo(chat) else [])])


def latest_photo(chat: Chat) -> str:
    """The id of the photo with the user's latest message, if it came
    with one: what the camera saw as they spoke, or a picture they sent.
    """

    for entry in reversed(chat.log):
        if entry.get("type") != "user":
            continue
        photos = [f for f in entry.get("files") or []
                  if isinstance(f, dict) and f.get("kind") == "image"]
        return str(photos[-1].get("id") or "") if photos else ""
    return ""


def _fraction(value, default: float = 0.0) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if number != number:  # NaN
        return default
    return min(1.0, max(0.0, number))


def guide_step(session: "Session", chat: Chat, args: dict) -> str:
    """guide_step: one step of a hands-on task, shown on the photo the
    user just sent, with what to touch or turn marked on it."""

    photo = latest_photo(chat)
    if not photo:
        return ("Error: there is no photo with their latest message to "
                "mark. Ask them to point the camera at it.")
    say = " ".join(str(args.get("say") or "").split())
    if not say:
        return "Error: say what this step is."
    marks = []
    for given in (args.get("marks") or [])[:GUIDE_MARKS]:
        if not isinstance(given, dict):
            continue
        marks.append({
            "x": _fraction(given.get("x")),
            "y": _fraction(given.get("y")),
            "size": max(0.02, _fraction(given.get("size"), 0.08)),
            "label": " ".join(str(given.get("label") or "").split())[
                :GUIDE_LABEL_CHARS],
            "kind": "arrow" if given.get("kind") == "arrow" else "circle",
        })
    try:
        step = max(1, int(args.get("step") or 1))
        of = max(step, int(args.get("of") or step))
    except (TypeError, ValueError):
        step, of = 1, 1
    done = bool(args.get("done"))
    session.emit(chat, {
        "type": "guide", "image": photo, "step": step, "of": of,
        "text": say, "marks": marks, "done": done,
    })
    if done:
        return "Shown. The guide closes: tell them they are done."
    return (f"Shown as step {step} of {of}. Now say it, briefly, and stop "
            "for them to do it.")


def _command_allowed(wait: "waits.Wait") -> bool:
    """Whether WAIT's command may run again and again with nobody
    watching: the user says yes to it once, unless autonomous."""

    from . import tools as flash_tools  # deferred: tools imports a lot

    every = f"every {wait.every} minute{'s' if wait.every != 1 else ''}"
    return not wait.command or flash_tools.auto_mode() or \
        flash_tools.ultra_auto() or flash_tools._user_allows(
            f"Wait for this, running it {every} until it succeeds?\n"
            f"{wait.command}"
        )


def _waiting_words(wait: "waits.Wait") -> str:
    """What WAIT waits for, for the model."""

    every = f"every {wait.every} minute{'s' if wait.every != 1 else ''}"
    hours = f"{round(((wait.give_up or 0) - wait.next) / 3600, 1):g}"
    if wait.events:
        from . import triggers

        return (
            f"Waiting (id {wait.id}) for "
            + " or ".join(triggers.words(e) for e in wait.events)
            + (", waking for each one that comes in" if wait.keep else "")
            + f", for at most {hours} hours."
        )
    if wait.command or wait.check:
        how = (f"running `{wait.command}`" if wait.command
               else f"looking for: {wait.check}")
        start = (f" from {waits.when(wait)}" if wait.at else "")
        return (f"Waiting (id {wait.id}): {how}, {every}{start}, until it "
                f"is so, or for at most {hours} hours.")
    return f"Waiting (id {wait.id}) until {waits.when(wait)}."


def wait_for(session: "Session", chat: Chat, args: dict) -> str:
    """wait_for: CHAT's task, set aside until something happens."""

    from . import tools as flash_tools  # deferred: tools imports a lot

    try:
        wait = waits.make(chat.id, args, cwd=os.getcwd())
    except waits.WaitError as exc:
        return f"Error: {exc}"
    flash_tools.tool_line(f"WaitFor({wait.what})")
    # Run again and again with nobody watching: the user says yes once.
    if not _command_allowed(wait):
        return "Blocked by user: no wait was set."
    waits.add(wait)
    session.emit(chat, {"type": "wait", **wait.card()})
    session.ensure_watching()
    said = _waiting_words(wait)
    flash_tools.tool_result(said)
    return (
        f"{said} Tell the user, in a sentence, what you are waiting for "
        "and what you will do then, and end your turn. You are woken here "
        "when it is over."
    )


def edit_wait(session: "Session", chat: Chat, args: dict) -> str:
    """edit_wait: one of CHAT's waits, changed where it is."""

    from . import tools as flash_tools  # deferred: tools imports a lot

    wait_id = str(args.get("id") or "").strip()
    found = waits.find(wait_id)
    flash_tools.tool_line(f"EditWait({found.what if found else wait_id})")
    if "command" in args and found is not None and found.chat == chat.id \
            and str(args.get("command") or "").strip() not in ("",
                                                               found.command):
        # A new command is asked about before anything changes, as
        # wait_for asks; one that fails to check is not asked about.
        try:
            trial = waits.make(chat.id, {**waits._as_args(found), **{
                k: args[k] for k in waits.EDITABLE if k in args}},
                found.cwd, counted=False)
        except waits.WaitError:
            trial = None
        if trial is not None and not _command_allowed(trial):
            return "Blocked by user: the wait was not changed."
    try:
        before, wait = waits.edit(wait_id, chat.id, args)
    except waits.WaitError as exc:
        flash_tools.tool_result(str(exc), style=flash_tools.ERROR)
        return f"Error: {exc}"
    session.wait_changed(wait, was=before.what)
    session.ensure_watching()
    said = _waiting_words(wait)
    flash_tools.tool_result(said)
    return f"Changed. {said} Tell the user, in a sentence, what changed."


def cancel_wait(session: "Session", chat: Chat, args: dict) -> str:
    try:
        wait = waits.cancel(str(args.get("id") or ""), chat.id)
    except waits.WaitError as exc:
        return f"Error: {exc}"
    session.wait_changed(wait)
    return f"Stopped waiting for {wait.what}."


def find_chat(session: "Session", key: str) -> Optional[Chat]:
    """A chat by its id, or else its title (exactly, then the newest
    whose title contains KEY), ignoring case."""

    key = " ".join(str(key or "").split())
    if not key:
        return None
    # Only those whoever this turn is for can see.
    chats = sorted((c for c in list(session.chats.values())
                    if session.visible(c)), key=lambda c: c.updated,
                   reverse=True)
    for c in chats:
        if c.id == key:
            return c
    low = key.lower()
    for c in chats:
        if c.title.lower() == low:
            return c
    return next((c for c in chats if low in c.title.lower()), None)


def chat_state(chat: Chat) -> str:
    return "working" if chat.busy else "waiting to start" if chat.queued \
        else "idle"


def replies(chat: Chat, last: int = 2,
            chars: int = HANDOFF_READ) -> list[str]:
    """CHAT's latest LAST replies, oldest first, cut to CHARS in all."""

    if chat.health:
        from . import health

        return [health.ELSEWHERE]
    said = [str(e.get("text") or "") for e in chat.log
            if e.get("type") == "assistant" and e.get("text")]
    picked = said[-max(1, min(5, last)):]
    out, room = [], chars
    for text in reversed(picked):
        if room <= 0:
            break
        out.insert(0, text if len(text) <= room else text[-room:])
        room -= len(text)
    return out


def start_chat(session: "Session", chat: Chat, args: dict) -> str:
    """start_chat: a new chat for a piece of work, started on it."""

    task = str(args.get("task") or "").strip()
    if not task:
        return "Error: say the task."
    project = str(args.get("project") or "").strip() or chat.project
    try:
        # Work handed on from an incognito chat stays off the record too.
        child = session.new_chat(project=project,
                                 incognito_chat=chat.incognito)
    except KeyError:
        return f"Error: there is no project called {project!r}."
    title = " ".join(str(args.get("title") or "").split())
    # Named for its work, not for the note that hands it over.
    child.title = (title or " ".join(task.split())[:TITLE_CHARS])[:TITLE_CHARS]
    child.named = bool(title)
    model = str(args.get("model") or "").strip()
    child.model = model or chat.model
    child.worktree = chat.worktree if child.project == chat.project else ""
    session.handoffs[child.id] = chat.id
    session.handoff_seen[child.id] = 0
    session.ensure_watching()
    session.send(child, handoff_text(chat, task))
    session.emit(chat, chat_message_entry("to", child, task, started=True))
    session.save(child)
    session.hub.publish({"type": "chats", "chat": child.id})
    return (
        f"Started the chat {child.title!r} (id {child.id})"
        + (f" on {child.model}" if child.model else "")
        + (f" in {child.project}" if child.project else "")
        + ". It is working now; you are woken with its answer. End your "
        "turn unless there is other work to do meanwhile."
    )


def handoff_text(sender: Chat, text: str) -> str:
    # The page shows it as a message from that chat (with a way back to
    # it), not as something the user typed.
    return (
        f"[From the chat {sender.title!r} (id {sender.id}), not typed by "
        "the user. Do the work it asks; your reply is passed back to "
        "it.]\n\n" + text
    )


def chat_message_entry(direction: str, other: Chat, text: str, **more) -> dict:
    """A message between chats, as the page draws it: DIRECTION "to"
    (this chat sent it to OTHER) or "from" (OTHER's reply)."""

    # "other", not "chat": every event already names the chat it is in.
    return {"type": "chatmsg", "dir": direction, "other": other.id,
            "title": other.title, "text": text[:HANDOFF_PREVIEW], **more}


def message_chat(session: "Session", chat: Chat, args: dict) -> str:
    """message_chat: a message to another chat, as from CHAT."""

    target = find_chat(session, str(args.get("chat") or ""))
    text = str(args.get("text") or "").strip()
    if target is None:
        return ("Error: no chat by that id or title. read_chat lists "
                "the ones you started.")
    if target.id == chat.id:
        return "Error: that is this chat."
    if not text:
        return "Error: say the message."
    if target.spark:
        return (f"Error: {target.title!r} is a chat with a spark: use "
                "give_spark or ask_spark for sparks.")
    session.handoffs[target.id] = chat.id
    session.handoff_seen.setdefault(target.id, len(target.log))
    session.ensure_watching()
    queued = bool(session.send(target, handoff_text(chat, text)))
    session.emit(chat, chat_message_entry("to", target, text, waits=queued))
    return (f"Sent to {target.title!r}"
            + (" (it is busy: the message waits for its turn)"
               if queued else "")
            + ". You are woken with its answer.")


def read_chat(session: "Session", chat: Chat, args: dict) -> str:
    """read_chat: another chat's state and latest replies, or the chats
    this one works with."""

    key = str(args.get("chat") or "").strip()
    if not key:
        mine = [session.chats[c] for c, p in session.handoffs.items()
                if p == chat.id and c in session.chats]
        if not mine:
            return "This chat hasn't started or messaged any other chat."
        return "\n".join(f"- {c.title!r} (id {c.id}): {chat_state(c)}"
                         for c in mine)
    target = find_chat(session, key)
    if target is None:
        return "Error: no chat by that id or title."
    try:
        last = int(args.get("last") or 2)
    except (TypeError, ValueError):
        last = 2
    said = replies(target, last)
    head = f"{target.title!r} (id {target.id}) is {chat_state(target)}."
    if not said:
        return head + " It hasn't replied yet."
    return head + "\n\n" + "\n\n---\n\n".join(said)


def handoff_note(child: Chat, said: list[str]) -> str:
    """For the chat that started or messaged CHILD: what it answered."""

    text = "\n\n".join(said)
    if len(text) > HANDOFF_PREVIEW:
        text = text[:HANDOFF_PREVIEW] + (
            f"\n[... cut short: read_chat {child.id!r} for all of it]")
    return (
        f"[The chat {child.title!r} (id {child.id}) answered. Carry on "
        "with your work using it, tell the user what matters, or send it "
        f"more with message_chat.]\n\n{text}"
    )


def retitle(session: "Session", chat: Chat, args: dict) -> str:
    """title_chat: CHAT's new title, from the model."""

    title = " ".join(str(args.get("title") or "").split()).strip("\"'")
    if not title:
        return "Error: say the new title."
    if chat.named:
        return (
            "Not renamed: the user gave this chat its title themselves, "
            "so it stays."
        )
    was = chat.title
    chat.title = title[:TITLE_CHARS]
    # Settled: a title written after the first turn does not replace it.
    chat.auto_title = ""
    session.save(chat)
    # The page types it in over the old one, then catches up.
    session.hub.publish({
        "type": "retitle", "chat": chat.id, "from": was, "title": chat.title,
    })
    session.hub.publish({"type": "chats", "chat": chat.id})
    return f"Renamed this chat to {chat.title!r}."


def end_voice(session: "Session", chat: Chat) -> str:
    """end_conversation: voice mode goes off once the reply is said."""

    if not chat.heard:
        return "Error: this is not a spoken conversation."
    chat.voice_ended = True
    session.hub.publish({"type": "voice-end", "chat": chat.id})
    return "Voice mode ends once your reply is said. Say a short goodbye."


def _contemplate(session: "Session", chat: "Chat", client: Any, text: Any,
                 model: str) -> list:
    """Asked to contemplate: several takes on the message at once, each
    from its own angle, shown as they come in, and handed to the turn's
    model as a note to weigh. None when no take comes back."""

    from . import contemplate

    asked = text if isinstance(text, str) else str(text or "")
    wanted = contemplate.takes_wanted()
    session.emit(chat, {"type": "thought", "text":
                        f"Contemplating: {wanted} takes at once, each "
                        "from its own angle."})

    def heard(_i: int, angle: str, said: str) -> None:
        session.emit(chat, {"type": "thought",
                            "text": f"{angle}: {said}"})

    takes = contemplate.run(asked, chat.messages[:-1], client, model,
                            n=wanted, on_take=heard,
                            stopped=chat.stop.is_set)
    session.emit(chat, {"type": "thought",
                        "text": contemplate.summary(takes, wanted)})
    said = contemplate.note(takes)
    return [{"role": "system", "content": said}] if said else []


def _deep_of(value: Any) -> Any:
    """What the page sent as "deep": "contemplate" for Contemplate, else
    whether to think harder."""

    return "contemplate" if value == "contemplate" else bool(value)


# Asked to think harder: what the model is told, on top of reasoning
# longer where it can.
THINK_HARDER_PROMPT = """=== Think harder ===
The user asked you to think harder about this message. Before you
answer, work through it carefully: what is really being asked, what
could go wrong, the alternatives, and a check of your reasoning, any
numbers and any code. Take the time it needs, then answer."""


def tools_think_auto() -> bool:
    from . import tools as flash_tools  # deferred: tools imports a lot

    return flash_tools.think_auto()


def think_harder(model: str) -> Any:
    """What to ask MODEL for, to reason longer: the most it offers, or
    None for one that cannot reason apart from its answer."""

    from . import ai  # deferred: ai imports half of Flash
    from .sysprompt import level_from

    return level_from(_show_model(ai.Config.host, model), model)


def _show_model(host: str, model: str) -> dict:
    from .sysprompt import _show

    try:
        found = _show(host, model)
    except Exception:  # noqa: BLE001
        return {}
    return found if isinstance(found, dict) else {}


def stream_reply(
    session: Session,
    chat: Chat,
    client: Any,
    messages: list,
    tools_arg: Optional[list],
    model: str = "",
) -> Streamed:
    """One model call, sent to the page a token at a time. MODEL is
    Flash's unless given: a spark answers on its own. A chat asked to
    think harder has the model reason longer, where it can. A call that
    breaks on the way (the server or the connection dropped it, mid-answer
    too) is asked again, alone: never the whole turn."""

    from . import providers

    # What was on the page before this call: a call asked again starts
    # from here, its broken answer taken away.
    partial_before, thinking_before = chat.partial, chat.thinking
    attempt = 0
    while True:
        try:
            return _stream_once(session, chat, client, messages, tools_arg,
                                model)
        except (KeyboardInterrupt, SystemExit):
            raise
        except Exception as exc:
            attempt += 1
            if chat.stop.is_set() or attempt >= providers.CALL_TRIES \
                    or not providers.transient(exc):
                raise
            # Only this call is asked again: the steps the turn already
            # took stand, and what it showed of the broken answer goes.
            chat.partial, chat.thinking = partial_before, thinking_before
            session.emit(chat, {"type": "partial-reset",
                                "partial": chat.partial,
                                "thinking": chat.thinking})
            session.emit(chat, {"type": "note", "text": (
                f"The answer broke off ({providers._why(exc)}). "
                "Trying again.")})
            if chat.stop.wait(providers.call_wait(attempt)):
                return Streamed(stopped=True)


# How often a turn waiting on the model looks whether it was stopped.
STOP_LOOK = 0.05


def read_until_stopped(stop: threading.Event, client: Any,
                       start: Callable[[], Any],
                       ready: Optional[Callable[[], None]] = None):
    """The parts of the stream START asks the model for, read on a thread
    of their own, so Stop ends the wait at once: before the first word
    too, and while a slow model is between two. READY runs once the call
    is under way. What the call raises is raised here.

    The thread runs as this one's owner, so a program a provider runs
    for it is the turn's, for Stop to end; and with this thread's
    fallbacks for the turn, so a model that took over goes on doing so.
    Stopped, the stream is closed at its next part, which tells the model
    to stop answering."""

    owner = _tools().current_owner()
    holder = getattr(client, "_held", None)
    if not hasattr(holder, "__dict__"):
        holder = None
    held = getattr(holder, "models", None) if holder is not None else None
    box: Queue[tuple[str, Any]] = Queue()
    quit_ = threading.Event()

    def work() -> None:
        parts = None
        try:
            with _tools().running_as(owner):
                if holder is not None and held is not None:
                    holder.models = held
                parts = start()
                box.put(("ready", getattr(holder, "models", None)
                         if holder is not None else None))
                for part in parts:
                    if quit_.is_set():
                        break
                    box.put(("part", part))
        except BaseException as exc:  # noqa: BLE001 -- handed over
            box.put(("error", exc))
            return
        finally:
            close = getattr(parts, "close", None)
            if close is not None:
                with contextlib.suppress(Exception):
                    close()
        box.put(("end", None))

    threading.Thread(target=people.bound(work), daemon=True,
                     name="flash-model").start()
    try:
        while True:
            try:
                kind, value = box.get(timeout=STOP_LOOK)
            except Empty:
                if stop.is_set():
                    return
                continue
            if kind == "ready":
                if holder is not None and value is not None:
                    holder.models = value
                if ready is not None:
                    ready()
            elif kind == "part":
                yield value
            elif kind == "error":
                raise value
            else:
                return
    finally:
        quit_.set()


def _stream_once(
    session: Session,
    chat: Chat,
    client: Any,
    messages: list,
    tools_arg: Optional[list],
    model: str = "",
) -> Streamed:
    """One try at the call stream_reply makes."""

    from . import ai  # deferred: ai imports half of Flash

    out = Streamed()
    # The prompt asks for no dashes; this makes sure of it, a
    # token at a time.
    content = OutGuard()
    thinking: list[str] = []
    # A turn a save woke may answer with only QUIET_WORD: what could
    # still be that word is held back, not shown, until it is not.
    held: Optional[str] = "" if chat.quiet else None

    def show(text: str) -> None:
        nonlocal held
        if held is not None:
            held += text
            if QUIET_WORD.startswith(held.strip().rstrip(".").upper()):
                return
            text, held = held, None
        chat.partial += text
        session.emit(chat, {"type": "token", "text": text})

    asked: dict = {}
    if chat.deep or chat.thought_harder:
        think = think_harder(model or ai.Config.model or "")
        if think is not None:
            asked["think"] = think
    elif chat.heard and quicktalk.enabled():
        # Said out loud, with somebody waiting: the answer straight away.
        think = _quick_think(model or ai.Config.model or "")
        if think is not None:
            asked["think"] = think
    options = ai._chat_options()

    def start():
        # A named delegated model is a contract, not a fallback suggestion.
        ask = client.one if chat.delegation_id else client.chat
        return ask(
            model=model or ai.Config.model,
            messages=messages,
            tools=tools_arg,
            options=options,
            stream=True,
            **asked,
        )

    def ready() -> None:
        # Auto's pick, or a model that failed and the one that took over.
        for said in modelchain.notes(client):
            session.emit(chat, {"type": "note", "text": said})

    parts = read_until_stopped(chat.stop, client, start, ready)
    try:
        for part in parts:
            message = getattr(part, "message", None)
            thought = getattr(message, "thinking", "") or ""
            text = getattr(message, "content", "") or ""

            if chat.heard and (thought or text):
                session.times.word(chat.id, thinking=not text)
            if thought:
                thinking.append(thought)
                chat.thinking += thought
                session.emit(chat, {"type": "thinking", "text": thought})
            text = content.feed(text) if text else ""
            if text:
                show(text)

            out.calls.extend(getattr(message, "tool_calls", None) or [])

            if getattr(part, "done", False):
                out.tokens = int(getattr(part, "eval_count", 0) or 0)
                out.seconds = (
                    int(getattr(part, "eval_duration", 0) or 0) / 1e9
                )
            # What came before Stop is shown; nothing after it. Leaving
            # the loop closes the stream, which is what tells the model
            # to stop answering.
            if chat.stop.is_set():
                break
    finally:
        close = getattr(parts, "close", None)
        if close is not None:
            close()

    if chat.stop.is_set():
        out.stopped = True
    rest = content.flush()
    if rest:
        show(rest)
    out.content = content.text()
    if held is not None:
        if out.content.strip().rstrip(".").upper() == QUIET_WORD:
            out.quiet = True
        elif held:
            chat.partial += held
            session.emit(chat, {"type": "token", "text": held})
    out.thinking = "".join(thinking)
    return out


# How long a canvas op waits for the page showing the canvas to answer.
CANVAS_WAIT = 10.0
# Patches kept with a canvas, made again when it is drawn after a reload.
CANVAS_KEPT_PATCHES = 200


def _kept_canvas(chat: Chat, cid: str) -> Optional[dict]:
    """The canvas CID's entry in CHAT's log, if it was shown there."""

    for event in chat.log:
        if isinstance(event, dict) and event.get("type") == "canvas" \
                and event.get("id") == cid:
            return event
    return None


def _canvas_op(session: Session, chat: Chat, asked: dict) -> dict:
    """A patch, run, read or look on a live canvas: sent to the pages,
    and the first answer from one showing it returned. Patches are kept
    with the canvas too, so it is drawn changed when the chat is opened
    again."""

    cid = str(asked.get("id") or "")
    kept = _kept_canvas(chat, cid)
    if kept is None:
        return {"error": f"There is no canvas {cid} in this chat."}
    op = str(asked.get("op") or "")
    if op != "show" and kept.get("format") != "html":
        return {"error": "Only an HTML canvas is live; show it again with "
                         "the whole new content."}
    if op == "patch":
        kept["patches"] = (list(kept.get("patches") or [])
                           + list(asked.get("patches") or []))[
                               -CANVAS_KEPT_PATCHES:]
        session.save(chat)
    if not session.hub.watched():
        if op == "patch":
            return {"later": True}
        return {"error": "No page has Flash open: the user needs the chat "
                         "open in the web app."}
    nonce = uuid.uuid4().hex
    waiting = {"done": threading.Event(), "out": None}
    session.canvas_waits[nonce] = waiting
    try:
        session.hub.publish({"type": "canvas-op", "chat": chat.id,
                             "nonce": nonce, **asked})
        if not waiting["done"].wait(CANVAS_WAIT):
            if op == "patch":
                return {"later": True}
            return {"error": "No open page is showing this chat's canvas "
                             "now: the user needs the chat open."}
    finally:
        session.canvas_waits.pop(nonce, None)
    out = waiting["out"]
    return out if isinstance(out, dict) else {"error": "The page's answer "
                                              "made no sense."}


def _sink(session: Session, chat: Chat):
    """Where a tool's output goes: to the page, as it happens."""

    def sink(kind: str, text: str, style: str) -> Optional[bool]:
        if kind == "notify":
            if not session.hub.watched():
                # No page open to pop it up: the desktop, then, and the
                # notes a device asks for.
                shown = json.loads(text)
                session.hub.note("notify", str(shown.get("title") or "Flash"),
                                 str(shown.get("message") or ""), chat.id)
                return False
            shown = json.loads(text)
            session.emit(chat, {
                "type": "notify", "title": str(shown.get("title") or ""),
                "text": str(shown.get("message") or ""),
            })
            return True
        if kind == "debate":
            # A debate the agent started: live on the page as it goes,
            # stopped and steered as one the user starts, and kept in the
            # chat once it is done.
            event = json.loads(text)
            kept = event.pop("kept", None)
            if "question" in event and not event.get("done"):
                session.debating[event["id"]] = {
                    "chat": chat.id, "stop": threading.Event(),
                    "steers": []}
            if event.get("done"):
                session.debating.pop(event["id"], None)
            if kept and kept.get("turns"):
                session.emit(chat, {"type": "debate", "id": event["id"],
                                    "by": "flash", **kept})
            session.hub.publish({"type": "debate-live", "chat": chat.id,
                                 **event})
            return True
        if kind == "call":
            # A turn of the call Flash is on, drawn as it is said, and
            # its start and end, which bring the mic button and take it
            # away.
            session.emit(chat, {"type": "call", **json.loads(text)})
            return True
        if kind == "music":
            # The page's player: one for all the pages, as the music is.
            asked = json.loads(text)
            action = asked.get("action")
            now = session.music
            if action == "play":
                session.music = {"id": asked["id"], "title": asked["title"],
                                 "playing": True}
            elif not now:
                return None
            elif action == "pause" and not now.get("playing", True):
                return None  # already paused: the music playing is elsewhere
            elif action == "stop":
                session.music = {}
            elif action in ("pause", "resume"):
                now["playing"] = action == "resume"
            session.hub.publish({"type": "music", **asked})
            if action == "play":
                return f"Playing {asked['title']} in Flash's own player."
            return {"pause": "Paused.", "resume": "Playing again.",
                    "stop": "Stopped.", "volume": "Volume set.",
                    "next": "One song plays at a time: play another."}.get(
                        action, "Done.")
        if kind == "course":
            # A subject the agent teaches: its course, once in the chat,
            # and every card showing it brought up to date.
            from . import tutor

            key = tutor._key(json.loads(text).get("subject"))
            if not key:
                return False
            if not any(e.get("type") == "course" and e.get("subject") == key
                       for e in chat.log if isinstance(e, dict)):
                session.emit(chat, {"type": "course", "subject": key})
            session.hub.publish({"type": "course-changed", "subject": key})
            return True
        if kind == "chess":
            # A lesson: a board in the chat, stepped through there.
            lesson = json.loads(text)
            session.emit(chat, {"type": "chess", "id": uuid.uuid4().hex[:12],
                                **lesson})
            return True
        if kind == "canvas":
            # The canvas as it is now: one card in the chat per canvas,
            # brought up to date in place, and the panel redrawn live.
            # Kept once in the chat's log, where it was first shown,
            # with the patches made since it was last drawn whole.
            state = json.loads(text)
            kept = _kept_canvas(chat, str(state.get("id") or ""))
            if kept is None:
                session.emit(chat, {"type": "canvas", **state})
            else:
                kept.clear()
                kept.update({"type": "canvas", **state})
                session.save(chat)
                session.hub.publish({"type": "canvas", "chat": chat.id,
                                     **state})
            return True
        if kind == "canvas-op":
            return _canvas_op(session, chat, json.loads(text))
        if kind == "chess-move":
            # Flash's move in a game with the user, checked and shown.
            from . import chess

            asked = json.loads(text)
            try:
                return _chess_play(session, chat, str(asked.get("id") or ""),
                                   str(asked.get("move") or ""), "flash")
            except (chess.ChessError, ValueError) as exc:
                return {"error": str(exc)}
        if kind == "project":
            # "Make this a project": made, and this chat moved into it.
            asked = json.loads(text)
            made = workspace.create_project(
                str(asked.get("name") or ""), str(asked.get("path") or ""),
                str(asked.get("instructions") or ""))
            chat.project = made.id
            session.save(chat)
            session.hub.publish({"type": "projects"})
            session.hub.publish({"type": "chats", "chat": chat.id})
            return {"id": made.id, "name": made.name, "path": made.path}
        if kind == "chat-projects":
            # Flash moving this chat in or out of projects (chat_project).
            asked = json.loads(text)
            key = str(asked.get("project") or "")
            have = chat.projects()
            wanted = {
                "add": have + [key],
                "move": [key] + [p for p in have if p != key],
                "only": [key],
                "remove": [p for p in have if p != key],
                "clear": [],
            }.get(str(asked.get("action") or ""))
            if wanted is None:
                return {"error": "Say add, move, only, remove or clear."}
            try:
                return set_chat_projects(session, chat, wanted)
            except ValueError as exc:
                return {"error": str(exc)}
        if kind == "debate-poll":
            asked = json.loads(text)
            going = session.debating.get(asked["id"]) or {}
            steers: list = []
            if asked.get("take") and going:
                steers, going["steers"] = going["steers"], []
            stop = going.get("stop")
            return {"stopped": chat.stop.is_set()
                    or bool(stop and stop.is_set()), "steers": steers}
        if kind == "say":
            session.emit(chat, {"type": "note", "text": text})
        elif kind == "line":
            session.emit(chat, {"type": "tool", "label": text})
        elif kind == "result":
            session.emit(chat, {
                "type": "result", "text": text,
                "error": style == ERROR,
                "warn": style == WARN,
            })
        elif kind == "diff":
            session.emit(chat, {"type": "diff", "text": text})
        elif kind == "plan":
            session.emit(chat, {"type": "plan", "steps": json.loads(text)})
        elif kind == "browser":
            # A frame of the agent's browser: kept like any file shown,
            # so the chat still has it after a restart.
            shown = json.loads(text)
            try:
                kept = workspace.keep_file(shown["path"])
            except (workspace.WorkspaceError, OSError):
                return
            session.emit(chat, {
                "type": "browser", **kept, "run": str(shown["run"]),
                "url": str(shown.get("url") or ""),
                "title": str(shown.get("title") or ""),
                "note": str(shown.get("note") or ""),
                **({"device": str(shown["device"])}
                   if shown.get("device") else {}),
            })
        elif kind == "step":
            # What a long tool is doing now: for a page that is watching,
            # not part of the conversation.
            session.hub.publish({"type": "tool-step", "chat": chat.id,
                                 "text": text})
        elif kind in ("file", "document", "audio"):
            shown = json.loads(text) if kind != "file" else {"path": text}
            try:
                kept = workspace.keep_file(shown["path"])
                if shown.get("comments"):
                    kept["comments"] = shown["comments"]
                if shown.get("play"):
                    # Played as it arrives; not again when the chat is
                    # opened later.
                    kept["play"] = True
                session.emit(chat, {"type": "file", **kept})
            except (workspace.WorkspaceError, OSError) as exc:
                session.emit(chat, {
                    "type": "result", "text": f"Could not show it: {exc}",
                    "error": True,
                })

    return sink


def _capture(text: str) -> tuple[str, list[str]]:
    """TEXT with any key in it kept in the vault (vault.capture)."""

    from . import vault

    try:
        return vault.capture(text)
    except Exception:  # noqa: BLE001  (no vault: the text as it was)
        return text, []


def _capture_pasted(attached: list[dict]) -> tuple[list[dict], list[str]]:
    """ATTACHED, with any key in text pasted as a card kept in the vault
    and swapped for its name, as one typed is (_capture); and the names
    the keys were kept under."""

    out, kept = [], []
    for info in attached:
        path = workspace.upload_path(str(info.get("id") or "")) \
            if info.get("kind") == "pasted" else None
        if path is None:
            out.append(info)
            continue
        try:
            text = path.read_text("utf-8")
        except (OSError, UnicodeDecodeError):
            out.append(info)
            continue
        swapped, found = _capture(text)
        if found:
            path.write_text(swapped, "utf-8")
            kept.extend(found)
            # Its card shows its first words: those, now, without the key.
            fresh = workspace.upload_info(info["id"]) or info
            fresh.pop("path", None)
            info = fresh
        out.append(info)
    return out, kept


# The start of each kind of image a tool hands the model, for the name
# its copy is kept under.
_IMAGE_STARTS = ((b"\x89PNG", ".png"), (b"\xff\xd8", ".jpg"),
                 (b"GIF8", ".gif"), (b"RIFF", ".webp"), (b"BM", ".bmp"))


def _show_seen(session: Session, chat: Chat, images: list) -> None:
    """What a tool showed the model (Computer Use's screenshots, a page's,
    an image it viewed), shown to the user too, under that tool."""

    import tempfile

    kept = []
    with tempfile.TemporaryDirectory(prefix="flash-seen-") as folder:
        for n, image in enumerate(images):
            data = image
            if isinstance(image, str):
                try:
                    data = base64.b64decode(image)
                except ValueError:
                    continue
            if not isinstance(data, (bytes, bytearray)):
                continue
            suffix = next((ext for start, ext in _IMAGE_STARTS
                           if data.startswith(start)), "")
            if not suffix:
                continue
            path = os.path.join(folder, f"seen-{n + 1}{suffix}")
            with open(path, "wb") as out:
                out.write(data)
            with contextlib.suppress(workspace.WorkspaceError, OSError):
                kept.append(workspace.keep_file(path))
    if kept:
        session.emit(chat, {"type": "seen", "images": kept})


def _finish_reply(
    session: Session, chat: Chat, reply: Streamed,
    spark: "Optional[sparks.Spark]" = None,
) -> None:
    """Record a reply the page has watched stream in, and whose it is."""

    chat.partial = chat.thinking = ""
    event = {
        "type": "assistant",
        "text": reply.content,
        "thinking": reply.thinking,
    }
    if spark is not None:
        event["spark"] = spark.id
    if chat.health:
        # For the page: not to be handed to a voice that runs elsewhere.
        event["health"] = True
    session.emit(chat, event)


def _snippet(flat: str, at: int) -> str:
    """The stretch of FLAT around AT, with the cut ends marked."""

    start = max(0, at - SNIPPET_BEFORE)
    end = min(len(flat), at + SNIPPET_AFTER)
    # Cut at a space rather than through a word.
    if start > 0:
        space = flat.find(" ", start, at)
        start = space + 1 if space != -1 else start
    if end < len(flat):
        space = flat.rfind(" ", at, end)
        end = space if space > at else end
    return (
        ("…" if start > 0 else "")
        + flat[start:end]
        + ("…" if end < len(flat) else "")
    )


def where(chat: "Chat", found: Optional["workspace.Project"]) -> Optional[str]:
    """The folder CHAT's turns run in: its worktree when it has one that
    is still there, else its project's folder. On a Flash shared by a team,
    a turn that is not the owner's own runs in one its person may use:
    their project's, or their own folder."""

    person = turn_person(chat)
    if person is not None and (
            person != people.OWNER or (extensions.turn_from.get(
                chat.id) or {}).get("by_voice")):
        if found and person != people.OWNER and rules_of_access.Reach(
                person).look(Path(found.path)).read:
            return found.path
        return str(rules_of_access.own_folder(
            person if person != people.OWNER else people.GUEST))
    if chat.worktree and os.path.isdir(chat.worktree):
        return chat.worktree
    return found.path if found else None


@contextmanager
def inside(folder: Optional[str]):
    """Run a project's turn in its folder, then go back.

    One turn runs at a time, so for its length the process can simply
    be in the folder: every tool that takes a relative path, and every
    shell command, then works on the project without being told where
    it is.
    """

    if not folder:
        yield
        return

    if not os.path.isdir(folder):
        raise FileNotFoundError(
            f"the project's folder {folder} is not there any more"
        )

    before = os.getcwd()
    os.chdir(folder)
    try:
        yield
    finally:
        os.chdir(before)


# Where a chat in the browser is, for what the prompt says differs from
# the terminal: there is no ! here to run a command with.
WEB_PROMPT = (
    "=== Where you are ===\n"
    "This chat is in Flash's web UI, in a browser, not Flash's terminal. "
    "There is no `!` here: a command for the user to run themselves goes "
    "in a code block, for them to paste into their own terminal."
)


def project_prompt(found: "workspace.Project") -> str:
    lines = [
        f"=== Project: {found.name} ===",
        f"You are working in {found.path}; relative paths start there.",
    ]
    if found.folders:
        lines.append(
            "The project also takes in these folders; work in them by "
            "their full paths:\n"
            + "\n".join(f"- {folder}" for folder in found.folders)
        )
    if found.instructions:
        lines += ["", found.instructions]
    kept = memory.list_memory(memory.project_path(found.id))
    lines += ["", "What you remember about this project (remember with "
              "project true adds to it, and every chat in the project "
              "sees it):"]
    lines += [f"- {entry}" for entry in kept] or ["(nothing yet)"]
    return "\n".join(lines)


def _saved_turn(saved: dict) -> dict:
    """The turn a save starts: what Flash is told, and the line the chat
    shows for it."""

    import difflib

    from . import livedocs

    diff = "".join(difflib.unified_diff(
        saved["before"].splitlines(keepends=True),
        saved["text"].splitlines(keepends=True),
        fromfile="before", tofile="saved", n=3,
    ))
    if len(diff) > SAVED_DIFF_CHARS:
        diff = diff[:SAVED_DIFF_CHARS] + "\n[the rest of the change is cut]"
    gaps = livedocs.placeholders(saved["text"])
    listed = (
        "\n\nGaps still in it: " + "; ".join(gaps[:20]) if gaps else ""
    )
    text = (
        f"[The user saved {saved['path']} in the side panel. You were "
        "woken to read it; they have not written to you otherwise. What "
        f"changed:\n\n```diff\n{diff.rstrip()}\n```{listed}\n\n"
        "Look at what they changed and at what is around it. If they "
        "left anything for you (a placeholder to fill in, a note or "
        "instruction meant for you, a question, a sentence or section "
        "they started and left unfinished, a list to finish, a TODO), "
        "do it now: find out what you need, then edit the file in place, "
        "one change at a time, while they watch. Their version is the one "
        "that counts: build on it and never undo what they wrote. Say in "
        "a line or two what you did. If nothing in it asks anything of "
        f"you, answer with only the word {QUIET_WORD}.]"
    )
    return {
        "text": text, "note": f"You saved {saved['name']}.",
        "quiet": saved["path"],
    }


def edited_note(paths: list[str]) -> str:
    """What the model is told about documents the user edited by hand."""

    names = ", ".join(paths)
    return (
        f"[The user edited {names} in the side panel and saved it. Read "
        "it again before you change it: their version is the one that "
        "counts.]"
    )


# How many files the picker for another chat's files offers at most.
MOST_CHAT_FILES = 80


def chat_files(session: "Session") -> list[dict]:
    """Every file in every chat, to attach again elsewhere: those the
    user attached and those the agent showed, the latest first, each
    once, with the chat it is in."""

    found: dict[str, dict] = {}
    for chat in sorted(session.chats.values(), key=lambda c: c.updated,
                       reverse=True):
        if not session.visible(chat):
            continue
        for entry in reversed(chat.log):
            kind = entry.get("type")
            given = [entry] if kind == "file" else (
                entry.get("files") or [] if kind == "user" else [])
            for item in given:
                file_id = str(item.get("id") or "")
                if not file_id or file_id in found:
                    continue
                found[file_id] = {
                    "id": file_id, "name": str(item.get("name") or ""),
                    "kind": str(item.get("kind") or "file"),
                    "size": item.get("size") or 0,
                    "by": "agent" if kind == "file" else "you",
                    "chat": chat.id, "chat_title": chat.title,
                }
    return list(found.values())[:MOST_CHAT_FILES]


# How many things the Made page shows at most.
MOST_MADE = 500


def byte_range(header: str, size: int):
    """The part of a SIZE-byte file a Range header asks for, as (first,
    last) bytes; None for the whole file; "bad" for a part past its end."""

    m = re.fullmatch(r"\s*bytes=(\d*)-(\d*)\s*", header or "")
    if not m or not (m.group(1) or m.group(2)):
        return None
    if m.group(1):
        start = int(m.group(1))
        end = min(int(m.group(2)), size - 1) if m.group(2) else size - 1
    else:   # the last N bytes
        start, end = max(0, size - int(m.group(2))), size - 1
    if start >= size or start > end:
        return "bad"
    return start, end


def made_files(session: "Session") -> list[dict]:
    """Everything Flash made, in every chat, newest first: each file it
    showed, once, with the chat it is in and its place in that chat's
    log, so the page can open the chat at it."""

    found: dict[str, dict] = {}
    for chat in list(session.chats.values()):
        if not session.visible(chat):
            continue
        for index, entry in enumerate(chat.log):
            if entry.get("type") != "file":
                continue
            file_id = str(entry.get("id") or "")
            if not file_id or file_id in found:
                continue
            kept = workspace.kept_file(file_id)
            if kept is None:
                continue
            try:
                made = os.path.getmtime(kept[0])
            except OSError:
                continue
            kind = str(entry.get("kind") or "file")
            # Kept before videos had a kind of their own, a recording was
            # filed as a picture: its type says what it is.
            if kind in ("image", "file") and str(kept[1]).startswith("video/"):
                kind = "video"
            found[file_id] = {
                "id": file_id, "name": str(entry.get("name") or kept[0].name),
                "kind": kind,
                "mime": kept[1], "size": entry.get("size") or 0,
                "made": made, "chat": chat.id, "chat_title": chat.title,
                "index": index,
                **({"path": entry["path"]} if entry.get("path") else {}),
            }
    return sorted(found.values(), key=lambda f: -f["made"])[:MOST_MADE]


def attachments(files: Optional[list]) -> list[dict]:
    """The files a message carries, as the page shows them: those that
    are really there, and no more than MAX_ATTACHMENTS."""

    found = []
    for file_id in (files or [])[:MAX_ATTACHMENTS]:
        if not rules_of_access.may_open_kept(str(file_id)):
            continue
        info = workspace.upload_info(str(file_id))
        if info is not None:
            info.pop("path", None)
            found.append(info)
    return found


def recording_stills(body: dict) -> tuple[list[dict], str]:
    """A screen recording's stills from the page, each with what the
    user said from its moment to the next one's, when they narrated and
    the listening model is there to hear it; and, when it is not, why
    their words could not be heard."""

    stills = []
    for still in (body.get("stills") or [])[:workspace.MAX_STILLS]:
        try:
            jpeg = base64.b64decode(str(still.get("data") or ""),
                                    validate=True)
            at = max(0.0, float(still.get("at") or 0))
        except (ValueError, TypeError, AttributeError):
            continue
        if jpeg:
            stills.append({"jpeg": jpeg, "at": at, "said": ""})
    try:
        pcm = base64.b64decode(str(body.get("narration") or ""),
                               validate=True)[:MAX_NARRATION_BYTES]
    except (ValueError, TypeError):
        pcm = b""
    # No listening model: the stills go without the words.
    return stills, demo.said_over(stills, pcm, voice.transcribe)


def pasted_note(info: dict) -> str:
    """What the model is given of a block of text the user pasted: the
    words themselves, fenced off from what was typed, and where the rest
    is when it runs past PASTE_INLINE_CHARS."""

    try:
        text = Path(info["path"]).read_text("utf-8", errors="replace")
    except OSError:
        return f"Attached file: {info['path']}"
    shown = text[:PASTE_INLINE_CHARS].rstrip("\n")
    # A fence longer than any run of backticks in the text itself.
    runs = re.findall(r"`+", shown)
    fence = "`" * max(3, max((len(r) for r in runs), default=0) + 1)
    rest = (
        f"\n(Cut short here: all {len(text):,} characters are in "
        f"{info['path']})" if len(text) > PASTE_INLINE_CHARS else ""
    )
    return f"Pasted text:\n{fence}\n{shown}\n{fence}{rest}"


def recording_note(info: dict) -> str:
    """What the model is told of a screen recording it is shown the
    stills of."""

    return demo.note(info["path"], workspace.recording_stills(info["id"]))


def outgoing(ai, text: str, files: Optional[list]) -> tuple[str, list]:
    """What the model gets for a message with attachments: its images
    alongside it, a screen recording's stills with what was said over
    them, text pasted into the box in so many words, and any other file
    named by path, for its tools to open."""

    images: list[str] = []
    notes: list[str] = []
    pasted: list[str] = []
    recorded = False
    met = False
    for meta in files or []:
        if not rules_of_access.may_open_kept(str(meta.get("id", ""))):
            continue
        info = workspace.upload_info(meta.get("id", ""))
        if info is None:
            continue
        if info.get("meeting"):
            # A meeting's transcript: the write-up is what it is for.
            met = True
            notes.append(meeting.note(info))
        elif info["kind"] == "pasted":
            # Pasted into the box: the words go with the message.
            pasted.append(pasted_note(info))
        elif info["kind"] == "image":
            images.append(info["path"])
        elif info["kind"] == "video" and info.get("stills"):
            recorded = True
            images.extend(
                s["path"] for s in workspace.recording_stills(info["id"])
            )
            notes.append(recording_note(info))
        else:
            notes.append(f"Attached file: {info['path']}")
    # An image sent with no words goes as it is: the model sees just
    # the picture, with nothing put in the user's mouth.
    asked = text or (
        RECORDING_PROMPT if recorded
        else meeting.PROMPT if met
        else ""
    )
    content = "\n\n".join(
        part for part in (asked, "\n".join(notes), *pasted) if part
    )
    return content, images


def export_name(title: str) -> str:
    """A file name for a chat called TITLE: safe on every system."""

    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', " ", str(title or "")).strip()
    return (" ".join(name.split())[:80] or "Chat") + ".md"


def chat_markdown(chat: "Chat") -> str:
    """CHAT as Markdown: its title, then each message of the user's and
    each reply, in order. Tool steps and what only the model saw stay
    out; a file sent along is named."""

    parts = [f"# {chat.title or 'Chat'}", ""]
    made = time.localtime(chat.created)
    # The day by itself: "%-d" is an error on Windows.
    stamp = f"{time.strftime('%B', made)} {made.tm_mday}, {made.tm_year}"
    parts += [f"_{stamp}_", ""]
    for entry in chat.log:
        kind = entry.get("type")
        if kind == "user":
            text = str(entry.get("text") or "").strip()
            files = [str(f.get("name") or "") for f in entry.get("files")
                     or [] if isinstance(f, dict)]
            if files:
                text = (text + "\n\n" if text else "") + "\n".join(
                    f"(attached: {name})" for name in files if name)
            if text:
                parts += ["## You", "", text, ""]
        elif kind == "assistant":
            # A spoken reply's cues are the voice's, never written down.
            text = humanvoice.strip(str(entry.get("text") or "")).strip()
            if text:
                parts += ["## Flash", "", text, ""]
    return "\n".join(parts).rstrip() + "\n"


def run_turn(
    session: Session,
    chat: Chat,
    text: str,
    found: "Optional[workspace.Project]" = None,
    files: Optional[list] = None,
    resume: bool = False,
) -> None:
    """One exchange, with as many tool rounds as it takes.

    The same steps as the terminal's main loop, minus the drawing: the
    same system prompt, history budget, tools, undo point, and learning
    review, so a chat here and a chat in the terminal behave alike.
    """

    from . import ai  # deferred: ai imports half of Flash

    if people.own_folder_only():
        found = None
    if resume:
        _resume_turn(session, chat, found)
        return
    session.resumable.pop(chat.id, None)

    # Who answers: a spark the message @mentions, each in turn, or else
    # the chat's own, a spark or Flash.
    own = sparks.find(chat.spark) if chat.spark else None
    if chat.spark and own is None:
        session.emit(chat, {
            "type": "error",
            "text": "That spark is not here any more, so nobody can answer.",
        })
        return
    if own is not None and not rules_of_access.has_panel("sparks"):
        session.emit(chat, {"type": "error", "text":
                            rules_of_access.refuse_command("sparks")})
        return
    # Sparks know what their owner told them: mentioned by someone without
    # them, a name is only a word.
    speakers: list = (sparks.mentioned(text, everyone=True)
                      if not chat.delegation_id and
                      rules_of_access.has_panel("sparks") else []) or [own]

    # Each needs a model to answer on: Flash its own, a spark the one it
    # was given, or Flash's.
    if not all(
        sparks.model_of(s, chat_model(chat)) if s is not None
        else chat_model(chat)
        for s in speakers
    ):
        # Tried again once one is picked.
        session.emit(chat, {
            "type": "error",
            "text": "No model is set. Pick one with Alt+M or /model.",
            "retry": chat.id in session.started,
        })
        return

    client = ai._client()

    # What this chat's sub-agents have done since, carried in the same
    # message the way the terminal carries it, so the model hears about
    # its own sub-agents and never another chat's.
    owned = session.owned(chat.id)
    news, delivered = subagents.notices(owned) if owned else ("", [])
    from . import bgtasks

    task_news, task_ids = bgtasks.notices(chat.id)
    news = "\n\n".join(p for p in (news, task_news) if p)
    edited = session.edited.pop(chat.id, [])
    if edited:
        news = "\n\n".join(
            part for part in (news, edited_note(edited)) if part
        )
    said, images = outgoing(ai, text, files)
    if images and not model_sees_images(ai.Config.host, chat_model(chat)):
        session.emit(chat, {"type": "note", "text": (
            f"{chat_model(chat)} reports no vision support; the image is "
            "sent anyway, but expect an error."
        )})
    # Heard, not typed: how they sounded, and what was said to them at
    # once, for the model alone.
    spoken = session.voice_notes.pop(chat.id, "") if chat.heard else ""
    # A meeting going on in this chat: what it is, and what was said.
    live = session.meetings.in_chat(chat.id)
    happening = live.context() if live is not None else ""
    # Asked on a paired device (the TV): which, and what was on its
    # screen, with a picture of it for a model that can see one. The
    # picture is for this message only: those before lose theirs.
    where, screen_picture = asked_on.for_turn(
        extensions.turn_from.get(chat.id) or {},
        lambda: model_sees_images(ai.Config.host, chat_model(chat)),
    )
    asked_on.forget_pictures(chat.messages)
    if screen_picture:
        images = [*images, screen_picture]
    # Said by someone other than the owner: who, and what not to share.
    who = _speaker_note(
        (extensions.turn_from.get(chat.id) or {}).get("speaker"))
    # Sent by someone on the team other than the owner: who.
    sender = people.turn_note(turn_person(chat))
    places = rules_of_access.places_note()
    spoken = "\n\n".join(p for p in (sender, places, who, spoken) if p)
    # Past iMessages that bear on it, for the owner alone.
    recalled = ""
    if _owner_asks(chat) and not chat.delegation_id:
        from . import lookback

        recalled, read = lookback.context_for(text, chat.id)
        if read:
            session.emit(chat, {"type": "note", "text": read})
    content = "\n\n".join(
        part for part in (happening, news, where, recalled, said, spoken)
        if part
    )
    asked = ai._message("user", content, images or None)
    if screen_picture:
        asked["screen"] = screen_picture
    # Which turn it began, so editing the message finds where to cut.
    at = session.started.get(chat.id)
    if at is not None and at < len(chat.log) and chat.log[at].get("turn"):
        asked["turn"] = chat.log[at]["turn"]
    chat.messages.append(asked)
    session.asked[chat.id] = asked

    stopped = False
    flash_spoke = False
    tools_ran = 0
    try:
        # In a project, its memory is the tools' to reach.
        with memory.in_project(found.id if found is not None else ""), \
                worknotes.in_chat(chat.id, kept=not chat.incognito):
            for number, spark in enumerate(speakers):
                if chat.stop.is_set():
                    break
                stopped, tools_ran = _respond(
                    session, chat, client, text, found, spark,
                    guest=spark is not None and spark.id != chat.spark,
                    first=number == 0,
                )
                flash_spoke = flash_spoke or spark is None
                if stopped:
                    break
    finally:
        # A yes to Computer Use lasts the one reply.
        computeruse.end(chat.id)

    if delivered and not stopped:
        subagents.mark_delivered(delivered)
    if task_ids and not stopped:
        bgtasks.mark_delivered(task_ids)

    if (flash_spoke and not stopped and not chat.incognito
            and not chat.delegation_id):
        learning.after_turn(
            chat.messages, tools_ran,
            host=ai.Config.host, model=ai.Config.model or "",
            project=found.id if found is not None else "",
        )


def _resume_turn(
    session: Session,
    chat: Chat,
    found: "Optional[workspace.Project]" = None,
) -> None:
    """Carry on the turn that broke on a model call: the same speaker is
    asked again, from the steps it had taken. Nothing is sent twice and
    no tool runs again."""

    from . import ai  # deferred: ai imports half of Flash

    speaker_id = session.resumable.pop(chat.id, "")
    spark = sparks.find(speaker_id) if speaker_id else None
    if speaker_id and (spark is None or people.own_folder_only()):
        session.emit(chat, {
            "type": "error",
            "text": "That spark is not here any more, so nobody can answer.",
        })
        return
    text = next((
        m.get("content") for m in reversed(chat.messages)
        if m.get("role") == "user" and isinstance(m.get("content"), str)
    ), "")
    client = ai._client()
    with memory.in_project(found.id if found is not None else ""), \
            worknotes.in_chat(chat.id, kept=not chat.incognito):
        try:
            _respond(
                session, chat, client, text, found, spark,
                guest=spark is not None and spark.id != chat.spark,
                first=False,
            )
        finally:
            computeruse.end(chat.id)


def _chat_prompt(chat: Chat, found: "Optional[workspace.Project]",
                 prompt: str) -> str:
    """PROMPT, with what goes for CHAT on this turn: its project, the
    folder it works in, and how it was asked."""

    if found is not None:
        prompt = f"{prompt}\n\n{project_prompt(found)}".strip()
    if not people.own_folder_only() and chat.worktree and os.path.isdir(
            chat.worktree):
        from . import worktrees

        prompt = f"{prompt}\n\n{worktrees.describe(chat.worktree)}"
    if chat.deep:
        prompt = f"{prompt}\n\n{THINK_HARDER_PROMPT}"
    if chat.incognito:
        prompt = f"{prompt}\n\n{incognito.PROMPT}"
    return prompt


def _quick_offer(quick: "quicktalk.Kit", tools: list[dict]) -> list[dict]:
    chats = (TITLE_TOOL, WAIT_TOOL, EDIT_WAIT_TOOL, CANCEL_WAIT_TOOL,
             START_CHAT_TOOL, MESSAGE_CHAT_TOOL, READ_CHAT_TOOL,
             SWITCH_MODEL_TOOL, END_VOICE_TOOL, GUIDE_TOOL)
    return quick.offer(tools, {*_tools().FUNCTIONS, *(
        t["function"]["name"] for t in chats)})


# What each model is asked for so it answers at once, by where it runs.
_quick_levels: dict[tuple[str, str], Any] = {}
# Those being looked up, and how long a turn waits to know: somebody is
# waiting on it, and a server that is not there can take seconds to say so.
_quick_asking: dict[tuple[str, str], threading.Thread] = {}
QUICK_WAIT = 0.2


def _quick_think(model: str) -> Any:
    """What to ask MODEL for on a spoken turn (quicktalk.quick_think),
    looked up once for each: None for nothing."""

    from . import ai  # deferred: ai imports half of Flash
    from .sysprompt import level_from

    key = (ai.Config.host, model)
    if key in _quick_levels:
        return _quick_levels[key]

    def look() -> None:
        shown = _show_model(*key)
        if shown:
            _quick_levels[key] = quicktalk.quick_think(
                level_from(shown, model))

    asking = _quick_asking.get(key)
    if asking is None or not asking.is_alive():
        asking = _quick_asking[key] = threading.Thread(
            target=look, daemon=True)
        asking.start()
        asking.join(QUICK_WAIT)
    # Not known yet: this turn goes without, and the next one has it.
    return _quick_levels.get(key)


def _model_here(model: str) -> bool:
    """Whether MODEL answers from a server of the user's own, where it
    costs nothing to ask and does one thing at a time."""

    from . import ai, llamacpp, providers
    from .sysprompt import is_remote

    if not model or model.startswith("auto"):
        return False
    if providers.routed(model):
        if model.startswith(onyx3.PREFIX):
            return onyx3.is_loopback()
        return model.startswith(llamacpp.PREFIX)
    try:
        return not is_remote(ai.Config.host, model)
    except Exception:  # noqa: BLE001
        return False


def _resumable(kept: list[dict]) -> list[dict]:
    """KEPT, a broken turn's steps, cut back to where the model can be
    asked again: a step whose tools had not all answered is taken off."""

    for at in range(len(kept) - 1, -1, -1):
        message = kept[at]
        if message.get("role") != "assistant" or not message.get(
                "tool_calls"):
            continue
        answered = sum(1 for m in kept[at + 1:] if m.get("role") == "tool")
        if answered < len(message["tool_calls"]):
            return kept[:at]
        break
    return kept


def _read_health(chat: Chat, call: tuple, by_spark: bool) -> str:
    """The health tool in CHAT: only where nobody but the owner reads what
    comes of it, and the chat is theirs alone from then on."""

    from . import health

    refuse = ""
    if by_spark or chat.delegation_id or chat.device \
            or not _owner_asks(chat):
        refuse = health.NOT_ASKED
    elif chat.shared:
        refuse = health.SHARED
    with health.asked_in(chat.id, refuse, bool(
            chat.heard and remote_speech.enabled("tts"))):
        output = _tools().run_tool(call)
    if str(output).startswith(health.MARK):
        chat.health = True
    return output


def _respond(
    session: Session,
    chat: Chat,
    client: Any,
    text: str,
    found: "Optional[workspace.Project]",
    spark: "Optional[sparks.Spark]",
    guest: bool = False,
    first: bool = True,
) -> tuple[bool, int]:
    """One answer to the message just put in CHAT: Flash's, or SPARK's
    in its own voice and with its own tools, keeping what it learns. A
    GUEST spark was @mentioned into someone else's chat: its reply is
    marked as its own. Only the FIRST of a turn's answers marks where
    /undo goes back to, so it takes back the whole turn. Whether it was
    stopped, and how many tools ran.
    """

    from . import ai  # deferred: ai imports half of Flash
    from . import tools as flash_tools

    kit = sparks.ChatKit(spark, chat.id) if spark is not None else None
    # Whose chat it is: Flash's, or the spark it is with.
    owner = sparks.find(chat.spark) if chat.spark else None
    host_name = owner.name if owner else "Flash"
    # The tools a guest used, for the note the chat keeps.
    used: list[str] = []
    # A spark answers on its own model, the one it was given.
    model = (
        sparks.model_of(spark, chat_model(chat)) if spark is not None
        else chat_model(chat)
    ) or ""
    started = time.monotonic()
    tokens = 0
    generating = 0.0
    # Who is answering, for the page to put a name on what streams in.
    session.emit(chat, {"type": "speaker", "spark": spark.id if spark else ""})

    if spark is not None and sparks.over_budget(spark):
        # Its month's tokens are spent: it says so, and asks nothing of
        # the model.
        reply = Streamed(content=sparks.out_of_budget(spark))
        _finish_reply(session, chat, reply, spark)
        chat.messages.append(ai._message(
            "system" if guest else "assistant",
            sparks.called_note(spark, reply.content, []) if guest
            else reply.content,
        ))
        return False, 0

    # What System One holds this turn's tool calls up against.
    systemone.set_request(text)

    with capture_tool_output(_sink(session, chat)), \
            answer_from(session.answerer(chat)):
        if chat.delegation_id:
            ai._trim_history(chat.messages)
        else:
            ai._fit_and_compact(ai.console, client, chat.messages)
        if spark is not None:
            # The chat's project, not the spark's, is added below, and
            # the turn runs in its folder.
            prompt = sparks.chat_prompt(
                spark, ai.Config.host, model, timesense.now_block(),
                project=False,
            )
            if guest:
                prompt += "\n\n" + sparks.MENTIONED_PROMPT.format(
                    host=host_name,
                )
        else:
            prompt = ai._session_system_prompt(heard=chat.heard) \
                + "\n\n" + WEB_PROMPT
        if first:
            prompt += _browser_back(chat.id)
        system = ai._message("system", _chat_prompt(chat, found, prompt))
        if first:
            checkpoint.start_turn(ai._turn_label(text))
            scope.set_request(text if isinstance(text, str) else "")

        # Flash may turn its own thinking on, for a reply that needs it.
        chat.thought_harder = False
        can_think = spark is None and not chat.deep \
            and flash_tools.think_auto() \
            and think_harder(model or "") is not None
        # A spoken turn has the long tools by name, to be asked for.
        quick = session.quick_kit(chat, text) \
            if spark is None and first else None

        def offer() -> list[dict]:
            now = flash_tools.turn_tools()
            if chat.delegation_id:
                from . import delegation
                allowed = (delegation.READ_TOOLS if chat.delegation_read_only
                           else delegation.BUILD_TOOLS)
                return [t for t in now if t["function"]["name"] in allowed]
            if kit is not None:
                now = kit.offer(now)
            now = now + chat_tools(chat) + flash_tools.think_tools(
                can_think, chat.thought_harder)
            return _quick_offer(quick, now) if quick is not None else now

        offered = offer()
        if guest:
            # A bit of the conversation, not all of it, and as a
            # transcript: whose words are whose stays plain, and a small
            # model is not asked to read a long chat that is not its own.
            asked = next(
                (m for m in reversed(chat.messages) if m["role"] == "user"),
                {},
            )
            convo = [system, {
                **asked, "role": "user",
                "content": sparks.guest_view(chat.messages, host_name),
            }]
        else:
            convo = [system, *chat.messages]
            if first and chat.deep == "contemplate":
                convo += _contemplate(session, chat, client, text,
                                      model or ai.Config.model or "")
        keep_from = len(convo)
        tool_count = 0

        def ask(messages: list, with_tools: bool) -> loop.Reply:
            nonlocal tokens, generating
            if chat.heard:
                session.times.asked(
                    chat.id, (chat_model(chat) or model) if spark is None
                    else model, len(offered) if with_tools else 0,
                    len(json.dumps(offered, default=str)) + sum(
                        len(str(m.get("content") or "")) for m in messages))
            # switch_model may have moved this chat to another model mid-turn.
            streamed = stream_reply(
                session, chat, client, messages,
                offered if with_tools else None,
                (chat_model(chat) or model) if spark is None else model,
            )
            tokens += streamed.tokens
            generating += streamed.seconds
            said = loop.Reply(
                content=streamed.content, stopped=streamed.stopped,
                calls=[ai._tool_call_name_args(c) for c in streamed.calls],
            )
            said.streamed = streamed
            return said

        def shown(said: loop.Reply) -> None:
            _finish_reply(session, chat, said.streamed, spark)

        def call(name: str, args: dict) -> str:
            nonlocal tool_count
            chat.tools_begun += 1
            if chat.heard:
                session.times.tool(chat.id)
            if name != "reason":
                used.append(name)
            guest = _guest_refusal(chat, name) or _not_theirs(name, args)
            if chat.stop.is_set():
                output = "Stopped by the user before this ran."
            elif chat.delegation_id and not any(
                    name == t["function"]["name"] for t in offered):
                output = "This tool is not allowed in a delegated coding task."
            elif guest:
                output = guest
            elif name == "reason":
                # It prints straight to the terminal, which is not
                # where anyone is looking.
                session.emit(chat, {
                    "type": "thought",
                    "text": str(args.get("thought", "")).strip(),
                })
                output = "(noted)"
            elif name == quicktalk.MORE and quick is not None:
                output = quick.more(args)
            elif name == "think_harder" and can_think:
                # Every step after this one thinks first.
                chat.thought_harder = True
                session.emit(chat, {
                    "type": "thought",
                    "text": "Thinking harder: "
                    + str(args.get("why", "")).strip(),
                })
                output = flash_tools.THOUGHT_HARDER
            elif name == "title_chat":
                output = retitle(session, chat, args)
            elif name == "start_chat":
                output = start_chat(session, chat, args)
            elif name == "message_chat":
                output = message_chat(session, chat, args)
            elif name == "read_chat":
                output = read_chat(session, chat, args)
            elif name == "switch_model":
                output = switch_model(session, chat, args, ai)
            elif name == "end_conversation":
                output = end_voice(session, chat)
            elif name == "guide_step":
                output = guide_step(session, chat, args)
            elif name == "wait_for":
                output = wait_for(session, chat, args)
            elif name == "cancel_wait":
                output = cancel_wait(session, chat, args)
            elif name == "edit_wait":
                output = edit_wait(session, chat, args)
            elif name == "digest":
                # File parsing and a provider call can both take a long time.
                # The worker checks this same event before each model call and
                # before caching, while the turn can stop immediately.
                digest_stop = threading.Event()

                def run_digest():
                    with capture_tool_output(_sink(session, chat)):
                        return iter(
                            [
                                flash_tools.run_tool(
                                    (name, args), stop=digest_stop
                                )
                            ]
                        )

                try:
                    output = next(
                        read_until_stopped(chat.stop, client, run_digest),
                        "Stopped by the user.",
                    )
                finally:
                    if chat.stop.is_set():
                        digest_stop.set()
                tool_count += 1
            elif name == "agent_result":
                output = flash_tools.run_tool((name, args), stop=chat.stop)
                tool_count += 1
            elif name == "computer_use":
                # This chat's: the stop keys stop this reply.
                with flash_tools.computer_user(chat.id, chat.stop.set):
                    output = flash_tools.run_tool((name, args))
                tool_count += 1
            elif kit is not None and name in kit.tools:
                output = kit.tools[name](args)
                tool_count += 1
            elif kit is not None and name not in sparks.chat_tool_names() \
                    and flash_tools.connectors.find(name) is None:
                output = f"Unknown tool: {name}."
            elif name == "give_spark":
                # Its report comes back to this chat, not only to
                # the spark's reports.
                output = flash_tools.give_spark(
                    str(args.get("spark", "")), str(args.get("job", "")),
                    chat.id,
                )
                tool_count += 1
            elif name == "health":
                output = _read_health(chat, (name, args), spark is not None)
                tool_count += 1
            else:
                output = flash_tools.run_tool((name, args))
                if name == "agent":
                    # Adopt exactly the ID returned by this tool invocation,
                    # not another chat's agent spawned at the same time.
                    started = re.match(
                        r"Started sub-agent\. ID: ([0-9a-f]{6})\b",
                        str(output),
                    )
                    if started:
                        session.adopt(chat, {started.group(1)})
                tool_count += 1
            if spark is not None and name != "reason":
                sparks.log(spark.id, "tool", tool=name, args=args,
                           result=str(output), during="chat")
            return output

        def take_in(messages: list) -> int:
            """What the user sent, or said, to steer this turn."""

            taken = session.take_steers(chat)
            for steer in taken:
                said, shown_files = outgoing(ai, steer["text"],
                                             steer.get("files"))
                if steer.get("live"):
                    # A stretch of a sentence still being said, or its end.
                    said = f"{said}\n{steer.get('hint') or ''}"
                else:
                    note = livetalk.STEER_NOTE if steer.get("heard") \
                        else STEER_NOTE
                    said = (f"{note}"
                            f"\n{said}")
                messages.append(ai._message("user", said, shown_files or None))
            return len(taken)

        def more(said: loop.Reply, messages: list) -> bool:
            """Before the turn ends: the rest of a sentence the user is
            still saying, which this turn is drawing as it comes."""

            def waiting() -> bool:
                return any(p.get("live") for p in list(chat.pending))

            if not session.lines.talking(chat.id) and not waiting():
                return False
            while not waiting():
                if chat.stop.wait(0.05) or \
                        not session.lines.talking(chat.id) and not waiting():
                    return False
            if livetalk.silent(said.content):
                chat.partial = chat.thinking = ""
                session.emit(chat, {"type": "partial-reset", "partial": "",
                                    "thinking": ""})
            else:
                shown(said)
            messages.append(ai._message("assistant", said.content or "\u2026"))
            take_in(messages)
            return True

        def after(messages: list, calls: list) -> None:
            nonlocal offered
            if any(name in ("refresh_tools", quicktalk.MORE)
                   for name, _ in calls):
                # New tools from the connected apps, or those a spoken turn
                # asked for, from the next step.
                offered = offer()
            if chat.thought_harder:
                # On already: not offered again.
                offered = [t for t in offered
                           if t["function"]["name"] != "think_harder"]

            images = flash_tools.take_pending_images()
            if images:
                _show_seen(session, chat, images)
                messages.append(
                    ai._message("user", ai.TOOL_IMAGE_NOTE, images)
                )

            # Whatever the user sent to steer this turn, read before the
            # model decides its next step.
            take_in(messages)
            # And what they asked on the side meanwhile, with the answer they
            # got.
            for question, said in session.take_asides(chat):
                messages.append(ai._message("user",
                                            btw_side.aside(question, said)))

        # The one agent loop (loop.py): an empty reply is asked for
        # again, changed code is checked, and at the round limit the
        # steps asked for still run before the answer.
        try:
            done = loop.run(
                convo, ask=ask, call=call, on_reply=shown, after_round=after,
                stopping=chat.stop.is_set,
                trim=flash_tools.trim_tool_output, more=more,
            )
        except Exception:
            kept = [] if guest else _resumable(
                ai._worth_keeping(convo, keep_from))
            if any(m.get("role") == "assistant" for m in kept):
                # The steps it took stand, for Retry to carry on from:
                # only the call that failed is asked again. With none
                # taken, Retry sends the message again, as before.
                chat.messages.extend(kept)
                session.resumable[chat.id] = spark.id if spark else ""
            raise
        reply = getattr(done.reply, "streamed", None) or Streamed(stopped=True)
        if tool_count and reply.content and livetalk.silent(reply.content):
            # Drawn, with nothing said (livetalk): nothing to show either.
            reply.content = ""
        # What was heard made no sense as something said to Flash
        # (realspeech.NOTE): taken back, as if it had not been.
        unmeant = chat.heard and not tool_count and not guest and bool(
            reply.content) and not reply.stopped and livetalk.silent(
                reply.content)

    # Woken by a save that asked nothing of it: nothing to show, and
    # nothing kept but that the file changed, for the next message.
    nothing = reply.quiet and not tool_count
    if unmeant and session.take_back(chat):
        chat.partial = chat.thinking = ""
        return False, 0
    if reply.stopped and not reply.content:
        chat.partial = chat.thinking = ""
        session.emit(chat, {"type": "note", "text": "Stopped."})
    elif nothing:
        chat.partial = chat.thinking = ""
    else:
        _finish_reply(session, chat, reply, spark)

    if nothing:
        asked = session.asked.get(chat.id)
        if asked is not None and asked in chat.messages:
            chat.messages.remove(asked)
        listed = session.edited.setdefault(chat.id, [])
        if chat.quiet and chat.quiet not in listed:
            listed.append(chat.quiet)
    elif guest:
        # Whoever the chat is with sees a spark was called, and what it
        # said and did, as a note: not as a reply of its own, and not
        # with the spark's tool calls in its history.
        if reply.content:
            chat.messages.append(ai._message(
                "system", sparks.called_note(spark, reply.content, used),
            ))
    else:
        chat.messages.extend(ai._worth_keeping(convo, keep_from))
        if reply.content:
            chat.messages.append(ai._message("assistant", reply.content))
    if chat.health:
        # Its answers go no further than what they were made from.
        for message in chat.messages:
            if message.get("role") == "assistant" or \
                    str(message.get("content") or "").startswith(
                        sparks.CALLED):
                message["health"] = True
    # Side questions answered after the turn's last step: kept for the next
    # one.
    for question, said in session.take_asides(chat):
        chat.messages.append(ai._message("user",
                                         btw_side.aside(question, said)))

    if not nothing:
        session.emit(chat, {
            "type": "stats",
            # When, and on what: the settings page counts days and models.
            "at": round(time.time()),
            "model": model,
            "tokens": tokens,
            "rate": round(tokens / generating, 1) if generating else 0,
            "seconds": round(time.monotonic() - started, 1),
            "tools": tool_count,
        })
    # Counted with the terminal's replies, for Settings > Usage.
    showcase.record(ai.Config.host, model, tokens, tool_count)
    if spark is not None:
        # And against the spark's own month, when it has a budget.
        sparks.spend(spark.id, tokens)

    if kit is not None:
        # What it learned, and any goal or schedule it was given.
        kit.apply()
    return reply.stopped, tool_count


# --- Status and commands -------------------------------------------------


def ai_wake_note() -> str:
    from . import ai  # deferred: ai imports half of Flash

    return ai.WAKE_NOTE


def _streaks(days: set, today: date) -> tuple[int, int]:
    """The run of active days up to today, and the longest run."""

    longest = run = 0
    previous = None
    for day in sorted(days):
        run = run + 1 if previous == day - timedelta(days=1) else 1
        longest = max(longest, run)
        previous = day

    # A streak survives until a whole day goes by without a message,
    # so it still counts in the morning, before today's first one.
    current = 0
    day = today if today in days else today - timedelta(days=1)
    while day in days:
        current += 1
        day -= timedelta(days=1)

    return current, longest


# On unless switched off: a deleted (or cleared) chat's turns still count
# on the usage dashboard.
KEEP_USAGE_SETTING = "WEB_KEEP_DELETED_USAGE"
_keeping = threading.Lock()


def keeping_usage() -> bool:
    return os.environ.get(KEEP_USAGE_SETTING, "").strip().lower() not in (
        "0", "false", "off", "no",
    )


def _tally() -> dict:
    return {"chats": 0, "messages": 0, "turns": 0, "tokens": 0, "tools": 0,
            "seconds": 0.0, "generating": 0.0, "days": Counter(),
            "models": Counter()}


def _usage_of(chat: "Chat") -> dict:
    """What one chat adds to the dashboard.

    Newer turns record when they ran and on which model;
    an older one counts on the day its chat was last used.
    """

    tally = _tally()
    log = list(chat.log)
    tally["chats"] = 1 if log else 0
    for entry in log:
        if entry.get("type") == "user":
            tally["messages"] += 1
        if entry.get("type") != "stats":
            continue
        tally["turns"] += 1
        at = entry.get("at") or chat.updated
        # Days as this computer's clock has them, like the page's.
        day = datetime.fromtimestamp(at, timezone.utc).astimezone()
        tally["days"][day.date().isoformat()] += 1
        if entry.get("model"):
            tally["models"][entry["model"]] += 1
        count = int(entry.get("tokens") or 0)
        rate = float(entry.get("rate") or 0)
        tally["tokens"] += count
        tally["tools"] += int(entry.get("tools") or 0)
        tally["seconds"] += float(entry.get("seconds") or 0)
        if rate > 0:
            tally["generating"] += count / rate
    return tally


def _add(into: dict, more: dict) -> dict:
    for key, value in more.items():
        if key in ("days", "models"):
            into[key].update({
                str(k): int(n) for k, n in dict(value).items()
                if isinstance(n, (int, float))
            })
        elif key in into and isinstance(value, (int, float)):
            into[key] += value
    return into


def keep_usage_of(chat: "Chat") -> None:
    """Add CHAT's turns to what deleted chats left behind, before it goes
    (when keeping them is on), so the dashboard does not lose them."""

    if not keeping_usage():
        return
    gone = _usage_of(chat)
    if not gone["chats"]:
        return
    with _keeping:
        kept = _add(_add(_tally(), workspace.kept_usage()), gone)
        workspace.keep_usage({
            **kept, "days": dict(kept["days"]), "models": dict(kept["models"]),
        })


def usage(chats, today: Optional[date] = None) -> dict:
    """What the settings page's dashboard shows, counted from the
    saved web chats, and from deleted ones when they are kept."""

    today = today or datetime.now(timezone.utc).astimezone().date()
    total = _tally()
    for chat in chats:
        _add(total, _usage_of(chat))
    deleted = 0
    if keeping_usage():
        kept = workspace.kept_usage()
        deleted = int(kept.get("chats") or 0)
        _add(total, kept)
    per_day: Counter = Counter()
    for day, n in total["days"].items():
        with contextlib.suppress(ValueError):
            per_day[date.fromisoformat(day)] += n
    tokens, generating = total["tokens"], total["generating"]

    current, longest = _streaks(set(per_day), today)

    return {
        "chats": total["chats"],
        "deleted": deleted,
        "keep_deleted": keeping_usage(),
        "messages": total["messages"],
        "turns": total["turns"],
        "tokens": tokens,
        "tools": total["tools"],
        "seconds": round(total["seconds"]),
        "rate": round(tokens / generating, 1) if generating else 0,
        "days": {day.isoformat(): n for day, n in sorted(per_day.items())},
        "active_days": len(per_day),
        "streak": current,
        "longest_streak": longest,
        "models": total["models"].most_common(),
        "today": today.isoformat(),
        "memories": len(memory.list_memory()),
        "skills": len(skills.all_skills()),
        "projects": len(workspace.projects()),
    }


def status(ai) -> dict:
    """The facts the page shows beside the composer."""

    from . import remoteagent

    host = ai.Config.host
    named = next(
        (h["name"] for h in workspace.hosts(host)
         if workspace.host_key(h["url"]) == workspace.host_key(host)),
        host,
    )
    return {
        "version": __version__,
        "model": modelaccounts.shown(ai.Config.model or ""),
        # Extensions' slash commands, for the box to offer and run.
        "ext_commands": [
            {"slash": f"/{c.name}", "label": c.description or e.name,
             "ext": e.name}
            for e, c in extensions.commands()
        ],
        "host": host,
        # The entry in the host list that is in use, by the URL the list
        # gives it: 127.0.0.1 is listed as This computer's localhost.
        "host_url": workspace.listed_url(host),
        "host_name": named,
        "auto": bool(ai.Config.no_command_confirmation),
        "mode": ai.mode(),
        "ultra_allowed": bool(ai.Config.ultra_allowed),
        # Asks with nobody there to answer are denied, not waited on.
        "deny_unattended": deny_unattended(),
        "system_one": systemone.enabled(),
        "system_one_model": systemone.model() if systemone.enabled() else "",
        "compact": bool(ai.Config.auto_compact),
        "compact_amount": ai.Config.compact_amount,
        "model_titles": titles.enabled(),
        "computer": computer.enabled(),
        "remote_agent_access": remoteagent.setting(),
        **_computer_use(),
        **_sandbox(),
        **_awake_state(),
        "spark_events": triggers.enabled(),
        "spark_retry": sparks.retry_shifts(),
        **_computer_kinds(),
        "visuals": visuals.level(),
        # What a new chat says hello with, for the page to pick from by
        # the browser's clock.
        "greetings": greetings.POOLS,
        "voice_style": voice.voice_style(),
        "voice_interrupt": voice.interrupt_how("voice"),
        "voice_along": livetalk.enabled(),
        # Said at once, before an answer, and while the user talks on:
        # made ahead by the page, so they cost no wait when said.
        "voice_acks": sorted({a for kind in humanvoice._ACKS.values()
                              for a in kind}),
        "voice_backchannels": list(humanvoice.BACKCHANNELS),
        "voice_fillers": list(humanvoice.FILLERS),
        "voice_quiet": dict(humanvoice.QUIET),
        "spark_calls": teamchat.calls_allowed(),
        # Whether each team's lead posts a morning brief in its chat.
        "team_brief": teambrief.enabled(),
        # What a double tap on a team chat message reacts with.
        "team_chat_quick_react": teamchat.quick_react(),
        "extension_updates": extensions.updates_on(),
        # {name: version} of each extension with a newer version out.
        "extension_newer": extensions.newer(),
        "call_interrupt": voice.interrupt_how("calls"),
        "wake_sensitivity": voice.wake_sensitivity(),
        "wake_voice": _wake_voice_taught(),
        "voice_print": _voice_print_info(),
        "wake_word": voice.wake_title(),
        # The scene actually in effect: a name that no longer finds one,
        # because the extension that brought it was removed, is none.
        "background": (
            ai.Config.background
            if ai.Config.background and background.find(ai.Config.background)
            else ""
        ),
        "cwd": str(Path.cwd()),
        "folder": Path.cwd().name,
        "home": str(Path.home()),
        "learning": learning.running(),
        "agents": subagents.running_count(),
        "sparks_unread": sparks.unread_total(),
        # Shown under the box while a reply is on its way.
        "tips": showcase.web_tips(),
        # The animation beside "Thinking", the same one the terminal
        # turns, and every one there is to pick from.
        "loader": loaders.chosen(),
        "loader_morph": loaders.morphing(),
        # What the page once kept in each browser: its look, voice
        # mode's, chess pieces, the model picker, listening in the page.
        "page_prefs": page_prefs.read(),
        "loader_eggs": loaders.eggs_on(),
        "loader_tasks": loaders.tasks_shown(),
        "loader_seasonal": loaders.seasonal_on(),
        "think_auto": tools_think_auto(),
        # Whether an extension follows voice mode: if none does, the page
        # does not tell Flash of every moment of it.
        "voice_hooks": voicehooks.wanted(),
        # The moments of it that wait for an extension to decide.
        "voice_asks": voicehooks.deciding() if voicehooks.wanted() else [],
        "loaders": [loader.summary() for loader in loaders.all_loaders()],
        # Colour themes from extensions, beside the page's own.
        "themes": [t.summary() for t in themes.extension_themes()],
        # What extensions change of the page, and their status lines.
        # "device": it brings a device, so its pages open from the Devices
        # page and start hidden in the sidebar.
        "extension_ui": [
            {**e.ui.summary(e.name, extensions.settings_values(e)),
             "device": getattr(e, "device", None) is not None}
            for e in ext_ui.with_ui()],
        "extension_status": [
            {"name": name, "text": text,
             "when_model": ext_ui.status_model(name)}
            for name, text in ext_ui.status_lines()
        ],
    }


def _normal(url: str) -> str:
    try:
        return workspace.normalize_host(url)
    except workspace.WorkspaceError:
        return url


def context_use(ai, chat: Chat) -> dict:
    """How full CHAT's context is, for the bar under the composer: its
    share of the history budget, and the counts behind it."""

    budget = ai._history_budget()
    used = context.total_tokens(chat.messages) if chat.messages else 0
    limit = ai._context_limit() or 0
    share = min(100, round(100 * used / budget)) if budget and used else 0
    return {"share": share, "used": used, "budget": budget, "window": limit}


# How long the page waits for a host to list its models. One that has
# not answered by then is reported as not answering, rather than
# holding the model menu shut until the connection gives up.
MODEL_LIST_SECONDS = 4.0


def _spark_default(models: Optional[list[str]]) -> dict:
    """The model new sparks are made on, for the page: whether it is
    still on this computer (None when the host did not say), and the
    one a new spark gets instead when it is not."""

    from . import ai  # deferred: ai imports half of Flash

    chosen = sparks.default_model()
    here = None if models is None else {
        full_name(m) for m in models
    }
    model, gone = sparks.model_for_new(
        ai.Config.model or "", here, look=False,
    )
    return {
        "spark_default": chosen,
        "spark_default_here": sparks.is_here(chosen, here),
        "spark_model": model, "spark_default_note": gone,
    }


MODEL_SIZES: dict[str, int] = {}


def _quietly(job) -> None:
    try:
        job()
    except Exception:  # noqa: BLE001, S110  (a warm-up; the menu asks again)
        pass


OLLAMA_CHECK_SECONDS = 2.0


def ollama_answers(host: str, seconds: float = OLLAMA_CHECK_SECONDS) -> bool:
    """Whether Ollama answers at HOST within SECONDS: onboarding says
    "Ollama not detected" when it does not."""

    import ollama

    found: dict = {}

    def ask() -> None:
        try:
            client = ollama.Client(host=host, timeout=seconds,
                                   **workspace.client_options(host))
            client.list()
            found["yes"] = True
        except Exception:  # noqa: BLE001  (any failure is the same answer)
            found["yes"] = False

    asking = threading.Thread(target=ask, daemon=True)
    asking.start()
    asking.join(seconds + 0.5)
    return bool(found.get("yes"))


def _engines(ai) -> dict:
    """Where models run: Ollama, and the llama.cpp server if one is set."""

    server = llamacpp.url()
    listed = llamacpp.models(server) if server else None
    return {
        "ollama": ollama_answers(ai.Config.host),
        "ollama_host": ai.Config.host,
        "llamacpp": server,
        "llamacpp_up": listed is not None,
        "llamacpp_models": [llamacpp.model_name(m["name"])
                            for m in listed or []],
        "llamacpp_running": llamaserver.running(),
        "model": ai.Config.model or "",
    }


def _provider_models_only() -> list[str]:
    """The extensions' and the Mac's own models, without the host's: what
    the model menu still offers while the host isn't answering."""

    try:
        return sorted(providers.every_model())
    except Exception:  # noqa: BLE001  (a broken extension lists nothing)
        return []


def _favorites(host: str) -> list[str]:
    """HOST's pinned models, on the accounts they run on."""

    return modelaccounts.one_each(workspace.favorite_models(host))


def list_models(ai) -> Optional[list[str]]:
    """The models on the current host, or None if it did not answer."""

    found: dict = {}

    def ask() -> None:
        try:
            found["listed"] = providers.client(ai.Config.host).list()
        except Exception:  # noqa: BLE001
            found["failed"] = True

    # On a thread of its own, so a host that never answers costs this
    # long and no longer; the thread gives up when the connection does.
    asking = threading.Thread(target=ask, daemon=True)
    asking.start()
    asking.join(MODEL_LIST_SECONDS)
    if "listed" not in found:
        return None

    models = getattr(found["listed"], "models", None) or []
    # Their sizes, for whether each fits this computer.
    MODEL_SIZES.update({str(getattr(m, "model", "")): int(
        getattr(m, "size", 0) or 0) for m in models})
    # Extensions' models first, then Ollama's.
    return sorted(
        (str(getattr(m, "model", "") or "") for m in models
         if getattr(m, "model", "")),
        key=lambda name: (not name.startswith("@"), name),
    )


def system_one_state(ai, models: bool = False) -> dict:
    """System One's settings and the server's version, for Settings
    and the model menu. MODELS scans the server for System One models
    too, which asks it about each model it has."""

    state: dict[str, Any] = {
        "on": systemone.enabled(),
        # The model in use, "" for None.
        "model": systemone.model() if systemone.enabled() else "",
        "auto": bool(ai.Config.no_command_confirmation),
        "mode": ai.mode(),
        "ultra_allowed": bool(ai.Config.ultra_allowed),
        "least": systemone.MIN_VERSION_TEXT,
        "counts": systemone.counts(),
        "version": "",
        "problem": "",
        "too_old": False,
        "models": [],
        # The ones that only judge and cannot chat, for the menu to
        # leave out of the chat models.
        "judge_only": [],
    }
    served = systemone.extension_models()
    try:
        state["version"] = systemone.check(ai.Config.host)
        if models:
            found = systemone.catalog(ai.Config.host)
            state["models"] = sorted(
                n for n, can in found.items() if systemone.CAPABILITY in can
            )
            state["judge_only"] = [
                n for n in state["models"] if "completion" not in found[n]
            ]
            if not state["models"]:
                state["problem"] = systemone.no_models(ai.Config.host)
    except systemone.TooOld as exc:
        state.update(version=exc.version, problem=str(exc), too_old=True)
    except systemone.SystemOneError as exc:
        state["problem"] = str(exc)
    # An extension's models answer with no Ollama at all: there to pick
    # whatever Ollama said, and nothing wrong while one is in use.
    if models and served:
        state["models"] = sorted({*state["models"], *served})
        state["judge_only"] = sorted(
            ({*state["judge_only"], *served})
            - systemone.chat_capable_models(served))
    if systemone.is_extension(state["model"]) or (
            models and served and not state["too_old"]):
        state["problem"] = ""
    return state


def scene_data(name: str) -> Optional[dict]:
    """A background scene as the page draws it: its palette, and every
    pixel as an index into that palette, row by row. None when there is
    no such scene, or it cannot be read."""

    path = background.find(name) if name else None
    if path is None:
        return None
    try:
        scene = background.load(path)
    except background.SceneError:
        return None

    palette: list[str] = []
    index: dict[str, int] = {}
    pixels: list[int] = []
    for row in scene.rows:
        for colour in row:
            if colour not in index:
                index[colour] = len(palette)
                palette.append(colour)
            pixels.append(index[colour])

    return {
        "name": path.stem, "title": scene.name,
        "width": scene.width, "height": scene.height,
        "palette": palette, "pixels": pixels,
    }


# The two kinds of voice model Settings manages: which catalogue, how to
# tell one is in, which setting names the one in use, how to remove one.
VOICE_KINDS = {
    "listening": ("LISTENING", "listening_installed", "vosk_model",
                  "remove_listening"),
    "speaking": ("SPEAKING", "voice_installed", "piper_voice",
                 "remove_voice"),
}
VOICE_SETTINGS = {
    "listening": "VOICE_VOSK_MODEL", "speaking": "VOICE_PIPER_VOICE",
    # The model that shows the words while you talk (voice-streaming).
    "streaming": voice.STREAMING_SETTING,
}


def _voice_words(session: "Session", stream: str, text: str,
                 final: bool) -> None:
    """Tell the pages and devices of whoever is talking the words heard
    in STREAM: live ones as they come (final False), then what the
    listening model heard, which takes their place. Published only when
    they change, and only to the one who said them."""

    told = session.voice_words
    with session.voice_words_lock:
        if told.get(stream) == (text, final):
            return
        if final:
            told.pop(stream, None)
        else:
            told[stream] = (text, final)
            while len(told) > voice.LIVE_STREAMS * 4:
                told.pop(next(iter(told)))
    session.hub.publish({
        "type": "voice-words", "id": stream, "text": text, "final": final,
        "heard_by": people.current() or people.OWNER,
    })


def voice_models(session: "Session") -> dict:
    """Every voice model Settings offers, and where each one stands."""

    def listed(kind: str) -> list[dict]:
        _, installed, setting, _ = VOICE_KINDS[kind]
        in_use = getattr(voice, setting)()
        return [
            {
                "name": c.name, "size": c.size, "label": c.label,
                "engine": voice.engine_label(c.name),
                # An extension's: nothing to download or delete.
                "extension": voice.is_extension(c.name),
                # This Mac's own (Siri's): the same.
                "system": voice.siri.is_siri(c.name)
                or voice.apple_listen.is_apple(c.name),
                "installed": getattr(voice, installed)(c.name),
                "current": c.name == in_use,
                # A Phonon or Kokoro voice or a Moonshine model, with
                # what it runs on not installed.
                "needs": voice.PHONON_HINT if (
                    voice.is_phonon(c.name) and not phonon
                ) else voice.KOKORO_HINT if (
                    voice.is_kokoro(c.name) and not kokoro
                ) else voice.MOONSHINE_HINT if (
                    voice.is_moonshine(c.name) and not moonshine
                ) else voice.PARAKEET_HINT if (
                    voice.is_parakeet(c.name) and not parakeet
                ) else "",
            }
            for c in voice.by_engine(voice.offered(kind))
        ]

    kokoro = voice.kokoro_ready()
    phonon = voice.phonon_ready()
    moonshine = voice.moonshine_ready()
    parakeet = voice.parakeet_ready()

    job = session.voice_job
    streaming = voice.streaming_model()
    remote = _remote_speech_options()
    return {
        "listening": listed("listening"),
        "speaking": listed("speaking"),
        # What shows the words while you talk, apart from what hears
        # them once you stop.
        "streaming": [
            {"name": c.name, "size": c.size, "label": c.label,
             "installed": voice.streaming_installed(c.name),
             "current": c.name == streaming,
             "needs": voice.streaming_needs(c.name)}
            for c in voice.STREAMING_CHOICES
        ],
        "downloading": {"kind": job[0], "name": job[1]} if job else None,
        # Why there are no Siri voices to pick, and how to get some.
        "siri_note": voice.siri.note(),
        "missing": voice.web_missing(**_speech_model_options(remote)),
        "install": voice.install_hint(),
        **remote,
        # How the voice delivers what it says.
        "styles": [
            {"name": name, "label": style.label,
             "current": name == voice.voice_style()}
            for name, style in voice.STYLES.items()
        ],
        # How often it thinks aloud: an um, a second thought.
        "disfluency": [
            {"name": name, "label": label,
             "current": name == humanvoice.disfluency()}
            for name, label in humanvoice.DISFLUENCIES.items()
        ],
    }


def _extension_info(ext: "extensions.Extension") -> dict:
    return {
        "name": ext.name,
        "description": ext.description,
        "version": ext.version,
        "source": ext.source,
        # Made by XN Software: marked official in the official catalog.
        "official": store.is_official(ext.source),
        # A newer version out, found by the background look: a dot.
        "newer": extensions.newer().get(ext.name, ""),
        # Its own picture, when its manifest names one.
        "icon": store.bundled_icon(ext.source, ext.name) or (
                 f"/extension-icon/{quote(ext.name)}?v="
                 f"{int(ext.icon.stat().st_mtime)}"
                 if ext.icon and ext.icon.is_file() else ""),
        "contents": ext.contents(),
        "commands": [f"/{c.name}" for c in ext.commands],
        "tools": [t.name for t in ext.tools],
        # How much each tool asks first: as it says, and as it is now.
        "tool_permissions": extensions.tool_permissions(ext),
        # Its own settings panel: each choice, and what the user picked.
        "settings": [s.summary() for s in ext.settings],
        "values": extensions.shown_values(ext) if ext.settings else {},
        # A device voice mode can speak through, while its switch is on.
        **({"speaker": {"setting": ext.speaker.setting,
                        "label": ext.speaker.label,
                        "microphone": ext.speaker.microphone}}
           if ext.speaker else {}),
    }


def _store(session: Session) -> dict:
    return {
        "catalogs": store.catalogs(),
        "added": store.added(),
        "official_owner": store.OFFICIAL_OWNER,
    }


def _discard_staged(session: Session) -> None:
    if session.staged is not None:
        extensions.discard(session.staged[1])
        session.staged = None


def _stage_extension(session: Session, spec: str) -> dict:
    """Fetch an extension and say what it adds, installing nothing.

    The same checks as /extension install in the terminal: it has to be
    a real extension, and none of its names may already be taken. The
    fetched copy waits here for the user's yes.
    """

    from .repl_input import RESERVED_COMMANDS
    from .tools import FUNCTIONS

    _discard_staged(session)
    try:
        source = extensions.canonical(spec)
        checkout = extensions.fetch(spec)
    except (extensions.ExtensionError, OSError) as exc:
        raise ValueError(str(exc)) from None

    try:
        ext = extensions.load(checkout)
    except extensions.ExtensionError as exc:
        extensions.discard(checkout)
        raise ValueError(
            f"{source} is not a Flash extension: {exc}"
        ) from None

    clashes = extensions.clashes(
        ext, RESERVED_COMMANDS, frozenset(FUNCTIONS)
    )
    if clashes:
        extensions.discard(checkout)
        raise ValueError(
            f"Cannot install {ext.name}: " + "; ".join(clashes) + "."
        )

    staged_id = uuid.uuid4().hex[:12]
    session.staged = (staged_id, checkout, spec)
    existing = extensions.find(ext.name)

    return {
        **_extension_info(ext),
        "id": staged_id,
        "source": source,
        "update": existing is not None,
        "replaces": (
            existing.source
            if existing and existing.source and existing.source != source
            else ""
        ),
        "runs_programs": bool(ext.commands or ext.tools),
        # Where it comes from, when that is worth a line: a git bundle.
        "note": extensions.source_note(spec),
    }


def self_update(session: Session, name: str, quiet: bool = False) -> dict:
    """Extension NAME pulled again from where it came from and, when it
    asks for nothing more than the copy in place does (no new programs,
    tools, services or reach), put in at once. An update asking for more
    waits for the user, shown like an install. QUIET: from the
    background check, so a copy already current says nothing."""

    from .repl_input import RESERVED_COMMANDS
    from .tools import FUNCTIONS

    have = extensions.find(name)
    if have is None:
        raise ValueError(f"No extension called {name!r}.")
    try:
        spec = extensions.update_source(name)
        checkout = extensions.fetch(spec)
    except (extensions.ExtensionError, OSError) as exc:
        raise ValueError(str(exc)) from None
    try:
        new = extensions.load(checkout)
        if new.name != have.name:
            raise extensions.ExtensionError(
                f"it is now called {new.name!r}")
        if extensions.tree_digest(checkout) == extensions.tree_digest(
            have.path
        ):
            extensions.discard(checkout)
            if not extensions.is_newer(new.version, have.version):
                extensions.forget_newer(have.name)
            return {"status": "current", "name": have.name,
                    "version": have.version}
        clashes = extensions.clashes(new, RESERVED_COMMANDS,
                                     frozenset(FUNCTIONS))
        if clashes:
            raise extensions.ExtensionError("; ".join(clashes))
        more = sorted(extensions.asks(new) - extensions.asks(have))
    except extensions.ExtensionError as exc:
        extensions.discard(checkout)
        raise ValueError(f"Could not update {name}: {exc}") from None
    if more:
        # Asking for more than the user said yes to: their yes again first.
        extensions.discard(checkout)
        if quiet and session.update_asked.get(have.name) == more:
            return {"status": "review", "name": have.name, "adds": more}
        session.update_asked[have.name] = more  # said once, not every check
        session.hub.publish({
            "type": "notify", "title": f"{have.name} has an update",
            "text": ("It asks for more than before (" + ", ".join(more)
                     + "), so it waits for you: Settings, Extensions, "
                     "Update."),
        })
        return {"status": "review", "name": have.name, "adds": more}
    try:
        ext = extensions.install(checkout, spec)
    except (extensions.ExtensionError, OSError) as exc:
        raise ValueError(f"Could not update {name}: {exc}") from None
    finally:
        extensions.discard(checkout)
    extensions.forget_newer(ext.name)
    session.hub.publish({"type": "status"})
    session.hub.publish({"type": "extension-updated", "name": ext.name,
                         "version": ext.version})
    session.hub.publish({
        "type": "notify", "title": f"{ext.name} updated",
        "text": f"Now {ext.version or 'the newest version'}.",
    })
    return {"status": "updated", "name": ext.name, "version": ext.version}


# How often extensions are looked at for a newer version: only their
# manifests are read, so this can be often.
UPDATE_CHECK_SECONDS = 3600


def latest_version(ext: "extensions.Extension") -> str:
    """The version EXT would update to, from where it came from: read
    from its manifest in its repository where it can be, otherwise from
    a fresh copy fetched and thrown away."""

    try:
        return store.latest_version(ext.source)
    except store.StoreError:
        if store._GITHUB_RE.match(ext.source or ""):
            raise
    spec = extensions.update_source(ext.name)
    kind, target = extensions.parse_source(spec)
    if kind == "path" and not extensions.is_bundle(target):
        return extensions.load(Path(target)).version
    checkout = extensions.fetch(spec)
    try:
        return extensions.load(checkout).version
    finally:
        extensions.discard(checkout)


def check_extension_versions(session: Optional[Session] = None
                             ) -> dict[str, str]:
    """Which extensions have a newer version out than the one in place:
    {name: version}, kept for the dots on the page. One that can't be
    looked at keeps what was known of it."""

    before = extensions.newer()
    found = {}
    for ext in extensions.installed():
        if not ext.source:
            continue
        try:
            version = latest_version(ext)
        except (store.StoreError, extensions.ExtensionError, OSError,
                ValueError):
            if ext.name in before and extensions.is_newer(
                    before[ext.name], ext.version):
                found[ext.name] = before[ext.name]
            continue
        if extensions.is_newer(version, ext.version):
            found[ext.name] = version
    if extensions.set_newer(found) and session is not None:
        session.hub.publish({"type": "status"})
    return found


def update_extensions(session: Session) -> list[dict]:
    """The background look: which extensions have a newer version out,
    and, while the setting is on, those (and only those) updated."""

    newer = check_extension_versions(session)
    if not extensions.updates_on():
        return []
    done = []
    for name in newer:
        try:
            done.append(self_update(session, name, quiet=True))
        except ValueError as exc:
            done.append({"status": "failed", "name": name,
                         "error": str(exc)})
    return done


def _install_staged(session: Session, staged_id: str) -> dict:
    if session.staged is None or session.staged[0] != staged_id:
        raise ValueError("Check the extension again before installing it.")

    _, checkout, spec = session.staged
    try:
        ext = extensions.install(checkout, spec)
    except (extensions.ExtensionError, OSError) as exc:
        raise ValueError(f"Could not install it: {exc}") from None
    finally:
        _discard_staged(session)

    session.hub.publish({"type": "status"})
    # An app that pairs itself through its link is handed a code at once.
    threading.Thread(target=_auto_pair_quietly, args=(session, ext.name),
                     daemon=True).start()
    return _extension_info(ext)


def _chess_game_of(chat: Any, asked: Any) -> str:
    """The id of the chess game a message sent from its board is a move
    in (ASKED), when it is one in CHAT: "" for any other message, so a
    stray id never hides a message."""

    if not isinstance(asked, str) or not asked:
        return ""
    for event in chat.log:
        if isinstance(event, dict) and event.get("type") == "chess" \
                and event.get("mode") == "play" and event.get("id") == asked:
            return asked
    return ""


def _chess_play(session: Session, chat: Any, game_id: str, move: str,
                by: str, expected_fen: Any = None,
                expected_ply: Any = None) -> dict:
    """A move in chess game GAME_ID in CHAT, by "user" or "flash": kept
    in the chat's log, and every page showing it brought up to date.

    A page may have heard a move while another page changed the board.
    Check its expected position with the move under the same lock.
    """

    from . import chess

    with session._lock:  # pylint: disable=protected-access
        for n, event in enumerate(chat.log):
            if (isinstance(event, dict)
                    and event.get("type") == "chess"
                    and event.get("mode") == "play"
                    and event.get("id") == game_id):
                wrong_fen = (expected_fen is not None
                             and expected_fen != event.get("fen"))
                wrong_ply = (expected_ply is not None
                             and expected_ply != len(event.get("moves") or []))
                if wrong_fen or wrong_ply:
                    raise chess.ChessError(
                        "The position changed. Try your move again.")
                game = chess.play_move(event, move, by)
                chat.log[n] = game
                session.save(chat)
                session.hub.publish({"type": "chess-changed", "chat": chat.id,
                                     "game": game})
                return game
    raise ValueError("That chess game is not in this chat.")


def _course_command(session: Session, name: str, subject: str,
                    body: dict) -> dict:
    """A course card's: what to show, and answers given on it, marked
    without the model."""

    from . import tutor

    pid = str(body.get("id") or "")
    if name == "course":
        found = tutor.course(subject)
        found["step"] = tutor.step(subject, pid or found["current"]) \
            if pid or found["current"] else None
        return found
    if name == "course-answer":
        said = tutor.answer(subject, pid, body.get(
            "answer", body.get("choice")))
    elif name == "course-run":
        # Run because the user pressed Run on code they wrote.
        said = tutor.check(subject, pid, str(body.get("code") or ""))
    elif name == "course-read":
        said = tutor.understood(subject, pid)
    else:
        raise ValueError(f"Not a course command: {name}.")
    session.hub.publish({"type": "course-changed",
                         "subject": tutor._key(subject)})
    return said


# What a small screen (the watch) keeps of each log entry, and how much
# of any one text: a chat with screenshots and long tool output is
# megabytes as it is, and the watch asks for it every second or two.
SMALL_FIELDS = ("type", "text", "label", "id", "question", "answer", "what",
                "name", "at", "versions")
SMALL_TEXT = 4000


def small_view(summary: dict) -> dict:
    """SUMMARY (a chat's) with each log entry cut to what a small screen
    shows: no tool output, no pictures, long texts shortened."""

    def cut(value: Any) -> Any:
        if isinstance(value, str) and len(value) > SMALL_TEXT:
            return value[:SMALL_TEXT] + "\u2026"
        return value

    out = dict(summary)
    out["log"] = [
        {k: cut(entry[k]) for k in SMALL_FIELDS if k in entry}
        for entry in summary.get("log") or [] if isinstance(entry, dict)
    ]
    out["partial"] = cut(out.get("partial") or "")
    out["thinking"] = cut(out.get("thinking") or "")
    return out


def _last_reply(log: list) -> Optional[int]:
    """Where in LOG the last reply is, when nothing the user said came
    after it; else None."""

    for at in range(len(log) - 1, -1, -1):
        kind = log[at].get("type") if isinstance(log[at], dict) else None
        if kind == "user":
            return None
        if kind == "assistant":
            return at
    return None


def _whiteboard_act(whiteboard, boardprint, printers, arg: str,
                    body: dict, since: int) -> dict:
    """One whiteboard command, on the board using() has set."""

    if arg in ("", "state"):
        return whiteboard.state(since)
    if arg == "open":
        paper = body.get("paper")
        whiteboard.open_board(None if paper is None else bool(paper),
                              by="you")
    elif arg == "close":
        whiteboard.close_board(by="you")
    elif arg == "clear":
        whiteboard.clear(by="you")
    elif arg == "paper":
        whiteboard.paper(bool(body.get("on", True)))
    elif arg == "pen":
        whiteboard.pen(body.get("strokes"),
                       str(body.get("color") or "ink"),
                       body.get("width") or 2.0)
    elif arg == "erase":
        whiteboard.erase(str(body.get("id") or ""),
                         last=not body.get("id"))
    elif arg == "undo":
        whiteboard.undo(by="you")
    elif arg == "camera":
        whiteboard.camera(body.get("x"), body.get("y"),
                          body.get("zoom"), str(body.get("to") or ""))
    elif arg == "pdf":
        title = whiteboard.state().get("title") or "Notes"
        return {"name": f"{title}.pdf",
                "pdf": base64.b64encode(whiteboard.pdf()).decode()}
    elif arg == "sheets":
        # The sheets for a print window: what changed since the last
        # print, or body "pages" (all, changed, "2,3"). The screen says
        # "printed" with the token once they are on paper.
        made = boardprint.sheets(body.get("pages") or "")
        return {**{k: v for k, v in made.items() if k not in ("pdf", "svg")},
                **({"svg": made["svg"]} if body.get("as") == "svg" else
                   {"pdf": base64.b64encode(made["pdf"]).decode()})}
    elif arg == "printed":
        boardprint.printed(str(body.get("token") or ""))
    elif arg == "not-printed":
        boardprint.not_printed(str(body.get("token") or ""))
    elif arg == "copies":
        # When an older board could have been printed: its writing,
        # sitting by sitting.
        return {"sittings": boardprint.sittings()}
    elif arg == "had":
        boardprint.printed_at(float(body.get("at") or 0))
    elif arg == "no-copy":
        boardprint.forget()
    elif arg == "print":
        # Pressed Print on the page: the user's own ask, so no
        # second question.
        made = boardprint.sheets(body.get("pages") or "")
        with tempfile.TemporaryDirectory(prefix="flash-board-") as folder:
            path = Path(folder) / f"{whiteboard.file_name()}.pdf"
            path.write_bytes(made["pdf"])
            used = printers.print_file(
                str(path), str(body.get("printer") or "")
            )
        boardprint.printed(made["token"])
        return {"printed": used, "numbers": made["numbers"],
                "count": made["count"], "todo": made["todo"]}
    else:
        raise ValueError(f"No whiteboard action {arg!r}.")
    return whiteboard.state(since)


def command(session: Session, body: dict, browser: str = "",
            for_extension: str = "") -> dict:
    """The page's commands: models, modes, chats, undo.

    BROWSER is the key of the signed-in browser asking, if it is one.
    FOR_EXTENSION: the extension whose program asks, on one person's turn.
    """

    from . import ai  # deferred: ai imports half of Flash

    name = str(body.get("name", ""))
    arg = str(body.get("arg", "") or "").strip()
    chat_id = str(body.get("chat", "") or "")

    if name == "phone-push":
        return session.apns.command(body, browser, for_extension)

    if name in ("task-inbox", "task-inbox-action"):
        from . import taskinbox

        person = people.current()
        if (not browser or for_extension or people.device() or
                (people.enabled() and not people.known(person or "")) or
                (not people.enabled() and person not in (None, people.OWNER))):
            raise ValueError("Open the task inbox from your signed-in "
                             "browser.")
        if name == "task-inbox":
            return taskinbox.listing(session)
        return taskinbox.action(session, arg, str(body.get("action") or ""))
    if name.startswith("simulator-preview-"):
        from . import simulator_preview

        return simulator_preview.command(session, name, body, browser,
                                         for_extension)
    if name.startswith("remote-agent-"):
        from . import remoteagent
        if name == "remote-agent-setting":
            remoteagent._owner(session, browser, for_extension)
            if arg:
                remoteagent.set_setting(arg)
                session.hub.publish({"type": "status"})
            return {"remote_agent_access": remoteagent.setting()}
        if name in remoteagent.COMMANDS:
            return remoteagent.receive(session, name, body, browser,
                                       for_extension)
        raise ValueError("Unknown remote agent command.")
    if name.startswith("delegation-"):
        from . import delegation
        if name in delegation.COMMANDS:
            return delegation.receive(session, name, body, browser,
                                      for_extension)
        raise ValueError("Unknown delegation command.")
    if name.startswith("backup-"):
        from . import backups

        if (not browser or for_extension or people.device() or
                people.current() != people.OWNER):
            raise ValueError("Manage backups from the owner's browser.")
        if name == "backup-status":
            return backups.status()
        if name == "backup-now":
            backups.create()
            return backups.status()
        if name == "backup-setting" and arg in ("on", "off"):
            return backups.enable(arg == "on")
        if name == "backup-delete" and body.get("confirmed") is True:
            return backups.delete(arg)
        raise ValueError("Unknown or unconfirmed backup command.")
    if name.startswith("email-compose"):
        if (for_extension or people.device()
                or (people.enabled() and
                    people.current() not in (None, people.OWNER))):
            raise ValueError("Write email from the owner's signed-in browser.")
        return _compose_email_command(session, name, body, browser)
    if name == "people-password-reset" and for_extension:
        raise ValueError("Reset passwords from your signed-in browser.")
    if name == "people" or name.startswith("people-") or \
            name == "chat-share":
        return _people_command(session, name, arg, body, chat_id, browser)
    if people.own_folder_only() and for_extension:
        raise ValueError("This account is limited to its own folder.")
    if people.enabled() and people.current() not in (None, people.OWNER):
        # The owner runs Flash; everyone else has what they were given.
        for_extension = for_extension if not people.device() else \
            session.device_extension_name(session.access.about(browser))
        if not _extension_may(name, arg, for_extension):
            if not (for_extension and name in ("browsers", "extensions")):
                _person_may(name, arg, body)
            closed = _closed_panel(session, name, arg, for_extension)
            if closed is not None:
                return closed

    if name == "chat-link-preview":
        from . import link_previews

        if for_extension or people.device():
            raise ValueError("Previews are for the chat page.")
        chat = session.chat(chat_id)
        # Never preview an incognito conversation or arbitrary URLs supplied
        # by another endpoint. Look only at a single completed visible turn.
        at = body.get("at")
        if (chat.incognito or type(at) is not int
                or not 0 <= at < len(chat.log)
                or len(arg) > link_previews.MAX_URL):
            return {"preview": {}}
        entry = chat.log[at]
        if (entry.get("type") not in ("user", "assistant")
                or not link_previews.in_message(
                    arg, str(entry.get("text") or ""))):
            return {"preview": {}}
        return {"preview": link_previews.preview(
            arg, str(people.current() or people.OWNER))}

    if name == "new":
        chat = session.new_chat(
            str(body.get("project") or ""), str(body.get("spark") or ""),
            incognito_chat=bool(body.get("incognito")),
        )
        # Picked for it before it had a message.
        if body.get("model"):
            chat.model = str(body["model"]).strip()
        return {"chat": chat.id, "model": chat.model,
                "incognito": chat.incognito}

    if name == "delete":
        if people.enabled() and chat_id in session.chats:
            chat = session.chat(chat_id)
            if (chat.owner or people.OWNER) != (
                    people.current() or people.OWNER):
                raise ValueError("Only the person who started a shared "
                                 "chat can delete it.")
        session.delete_chat(chat_id)
        return {}

    if name == "chess-step":
        # Where the user is in a lesson, so the chat opens there again.
        chat = session.chat(chat_id)
        for event in chat.log:
            if isinstance(event, dict) and event.get("type") == "chess" \
                    and event.get("id") == arg:
                event["at"] = max(0, int(body.get("at") or 0))
                event["solved"] = sorted({
                    int(n) for n in body.get("solved") or []
                    if str(n).isdigit()})
                session.save(chat)
                return {}
        raise ValueError("That lesson is not in this chat.")

    if name == "canvas-result":
        # A page's answer to a canvas op: the first one in is the one.
        waiting = session.canvas_waits.get(arg)
        result = body.get("result")
        if waiting and not waiting["done"].is_set() \
                and isinstance(result, dict):
            waiting["out"] = result
            waiting["done"].set()
        return {}

    if name == "chess-review":
        # Read only a saved game in this caller's chat. Snapshot under the
        # lock; tactical checks do not hold the live game's lock.
        from . import chess

        chat = session.chat(chat_id)
        with session._lock:  # pylint: disable=protected-access
            game = next((dict(event) for event in chat.log
                         if isinstance(event, dict)
                         and event.get("type") == "chess"
                         and event.get("mode") == "play"
                         and event.get("id") == arg), None)
        if game is None:
            raise ValueError("That chess game is not in this chat.")
        return chess.review_move(game, body.get("ply"))

    if name == "chess-play":
        # The user's move in a game with Flash, checked against the rules.
        from . import chess

        try:
            return _chess_play(session, session.chat(chat_id), arg,
                               str(body.get("move") or ""), "user",
                               body.get("fen"), body.get("ply"))
        except chess.ChessError as exc:
            raise ValueError(str(exc)) from None

    if name == "rename":
        chat = session.chat(chat_id)
        chat.title = arg[:TITLE_CHARS] or chat.title
        chat.named = bool(arg)
        session.save(chat)
        session.hub.publish({"type": "chats", "chat": chat.id})
        return {}

    if name in ("pasted-text", "reuse-file") and \
            not rules_of_access.may_open_kept(arg):
        raise ValueError("That file is no longer kept.")

    if name == "chat-files":
        return {"files": chat_files(session)}

    if name == "made":
        return {"files": made_files(session)}

    if name == "pasted-text":
        # The whole of a block of pasted text, for the page to show.
        try:
            return {"text": workspace.pasted_text(arg)}
        except workspace.WorkspaceError as exc:
            raise ValueError(str(exc)) from None

    if name == "reuse-file":
        try:
            info = workspace.reuse_file(arg, str(body.get("file_name") or ""))
        except workspace.WorkspaceError as exc:
            raise ValueError(str(exc)) from None
        return {"file": info}

    if name == "fork":
        chat = session.chat(chat_id)
        made = session.fork(chat, int(arg))
        return {"fork": made, "forks": session.fork_tree(chat)}

    if name == "fork-switch":
        chat = session.chat(chat_id)
        session.switch_fork(chat, arg)
        return {"forks": session.fork_tree(chat)}

    if name == "fork-delete":
        chat = session.chat(chat_id)
        session.delete_fork(chat, arg)
        return {"forks": session.fork_tree(chat)}

    if name == "forks":
        return {"forks": session.fork_tree(session.chat(chat_id))}

    if name == "briefing":
        # "open" when the page opens it: teams then count from the last
        # one. A refresh counts from the same time again.
        problems: list[str] = []
        since = briefing.opened() if arg == "open" else None
        shown = briefing.cards(session, problems=problems, since=since)
        if arg == "open":
            briefing.mark_seen(c["id"] for c in shown)
            session.hub.publish({"type": "status"})
        return {"cards": shown, "problems": problems}

    if name == "clock":
        # Timers and alarms, as they stand: what the page's clock panel
        # and the watch show, with the jingle's tag so a watch knows when
        # to fetch it again.
        from . import clock, jingles

        out = clock.state()
        with contextlib.suppress(Exception):
            out["jingle"] = jingles.tag()
        return out

    if name == "device-wake":
        # Wake a paired device that sleeps (Flash Bot in deep sleep): ARG
        # its id or name; it wakes at its next check. Said to it as well,
        # in case it is awake already.
        from . import wake

        found = _device(session, browser, arg)
        said = wake.ask(found["id"], str(body.get("why") or ""))
        if found.get("extension"):
            session.hub.publish({"type": "extension-signal",
                                 "name": found["extension"],
                                 "signal": "wake", "data": {},
                                 "to": found["id"]})
        return said

    if name == "device-wake-pending":
        # Whether a wake asked for ARG (its id or name) is still waiting
        # for it to check in: it is asleep, or can't check.
        from . import wake

        found = _device(session, browser, arg)
        return {"pending": bool(wake.pending(found["id"]))}

    if name == "device-wake-check":
        # Asked by a sleeping device as it checks: whether it is wanted.
        from . import wake

        return wake.take(str(session.access.about(browser).get("id") or ""))

    if name == "device-file":
        # A file one device fetches from Flash itself (new firmware):
        # offer (body path, device), status (key), report (key, ok, why),
        # done (key).
        from . import device_files

        key = str(body.get("key") or "")
        if arg == "offer":
            device = str(body.get("device") or "")
            return device_files.offer(
                str(body.get("path") or ""),
                _device_id(session, browser, device) if device else "")
        if arg == "status":
            return device_files.status(key)
        if arg == "report":
            device_files.report(key, bool(body.get("ok")),
                                str(body.get("why") or ""))
            return {"ok": True}
        if arg == "done":
            device_files.done(key)
            return {"ok": True}
        raise ValueError("device-file: offer, status, report or done.")

    if name == "device-setup":
        return _device_setup(session, browser, arg, body)

    if name == "apple-apps":
        # Settings, General, Apple apps: how new apps' bundle ids start,
        # and the team that signs them for a real phone.
        from . import iosapp

        if not arg:
            return iosapp.settings()
        try:
            return iosapp.choose(arg, str(body.get("value") or ""))
        except iosapp.AppError as exc:
            raise ValueError(str(exc)) from None

    if name == "system-clock":
        # Settings, Timers and alarms: whether Flash's timers are set in
        # this computer's own clock too, where, and why not.
        from . import sysclock

        if arg in ("on", "off"):
            ai.set_config_var(sysclock.SETTING, arg)
        return sysclock.status()

    if name == "system-clock-shortcut":
        # On a Mac: make the shortcut Clock takes Flash's timers through,
        # and open it so Shortcuts asks to add it.
        from . import sysclock

        return {**sysclock.make_mac_shortcut(), "status": sysclock.status()}

    if name == "siri-and-apple":
        # Settings, Siri and Apple's apps, on a Mac: what of Apple's Flash
        # uses instead of its own, and what Siri can ask of Flash here.
        from . import apple_apps

        try:
            return apple_apps.change(arg, str(body.get("value") or ""))
        except apple_apps.AppleError as exc:
            raise ValueError(str(exc)) from None

    if name == "jingles":
        # The jingles a timer can play, and the one that does.
        from . import jingles

        return {"jingles": jingles.choices(), "chosen": jingles.chosen()}

    if name == "jingle":
        # The chosen jingle's audio, for a watch or phone to play.
        from . import jingles

        return jingles.for_device(jingles.check(arg) if arg else "")

    if name == "jingle-play":
        # Plays one once on this computer, to hear it.
        from . import jingles

        value = jingles.check(arg)
        threading.Thread(target=jingles.play_once, args=(value,),
                         name="jingle", daemon=True).start()
        return {"said": "Playing it"}

    if name == "jingle-add":
        # A sound of your own: its file name and its bytes as base64.
        import base64
        import binascii

        from . import jingles
        from .page_prefs import put as put_pref

        try:
            data = base64.b64decode(str(body.get("data") or ""),
                                    validate=True)
        except (binascii.Error, ValueError):
            raise ValueError("That sound file didn't come through.") \
                from None
        value = jingles.add(str(body.get("file") or arg), data)
        put_pref(jingles.PREF, value)
        session.hub.publish({"type": "status"})
        return {"jingles": jingles.choices(), "chosen": value}

    if name == "jingle-remove":
        from . import jingles
        from .page_prefs import put as put_pref
        from .page_prefs import read as read_prefs

        value = jingles.check(arg)
        jingles.remove(value)
        if read_prefs().get(jingles.PREF) == value:
            put_pref(jingles.PREF, "")
            session.hub.publish({"type": "status"})
        return {"jingles": jingles.choices(), "chosen": jingles.chosen()}

    if name == "whiteboard":
        # The board of body "chat" (none: the shared one). arg: "" for
        # the board (body "since": a rev, for only what is new), or open,
        # close, clear, paper, pen, erase, camera, pdf, print, and for a
        # print window sheets, printed, not-printed; copies, had and
        # no-copy say which copy on paper the user has; "boards" lists
        # the chats that have one. The user's own acts, from the
        # page or the phone.
        from . import boardprint, printers, whiteboard

        since = int(body.get("since") or 0)
        if arg == "boards":
            return {"boards": whiteboard.boards()}
        if arg == "open" and whiteboard.board_kind(chat_id) == "spark":
            # A spark's own board is there only during a call with it.
            if teamchat.open_call_in(chat_id) is None:
                raise ValueError("A spark's whiteboard opens during a call "
                                 "with it. Call it first.")
        try:
            with whiteboard.using(chat_id):
                return _whiteboard_act(whiteboard, boardprint, printers,
                                       arg, body, since)
        except (whiteboard.BoardError, printers.PrinterError) as exc:
            raise ValueError(str(exc)) from None

    if name == "printers":
        from . import printers

        return printers.listing()

    if name in ("printer-default", "printer-add", "printer-remove"):
        from . import printers

        try:
            if name == "printer-default":
                printers.set_default(str(arg or ""))
            elif name == "printer-add":
                added = printers.add(str(body.get("address") or arg or ""),
                                     str(body.get("printer") or ""))
                if not printers.listing()["default"]:
                    printers.set_default(added)
            else:
                printers.remove(str(arg or ""))
        except printers.PrinterError as exc:
            raise ValueError(str(exc)) from None
        return printers.listing()

    if name == "clock-act":
        # arg: timer, alarm, cancel, stop, snooze, pause, resume, add_time,
        # on, off, ringer; the rest from the body ("length", "at", "days",
        # "label", "id", "minutes"; "device", "kind", "on" for a ringer).
        from . import clock

        # A timer or an alarm set by hand on a phone or watch, as Flash's
        # own clock tool sets them, so they ring everywhere the same.
        try:
            if arg == "timer":
                clock.add_timer(body.get("length") or "",
                                str(body.get("label") or ""))
            elif arg == "alarm":
                clock.add_alarm(body.get("at") or "",
                                str(body.get("label") or ""),
                                body.get("days") or "")
            elif arg in ("cancel", "stop", "pause", "resume"):
                getattr(clock, arg)(str(body.get("id") or ""))
            elif arg == "snooze":
                clock.snooze(str(body.get("id") or ""),
                             float(body.get("minutes")
                                   or clock.SNOOZE_MINUTES))
            elif arg == "add_time":
                clock.add_time(str(body.get("id") or ""),
                               clock.parse_length(body.get("length") or "1m"))
            elif arg in ("on", "off"):
                clock.toggle(str(body.get("id") or ""), arg == "on")
            elif arg == "ringer":
                # A device that rings them with its own system's alarms
                # says so (or no longer does); the others read it in
                # "ringers" and can leave the ringing to it.
                clock.note_ringer(str(body.get("device") or ""),
                                  str(body.get("kind") or "system"),
                                  body.get("on", True) is not False)
            else:
                raise ValueError(f"No clock action {arg!r}.")
        except clock.ClockError as exc:
            raise ValueError(str(exc)) from None
        return clock.state()

    if name == "briefing-dismiss":
        # One card's id, or "all" with the ids in "cards".
        ids = body.get("cards") if arg == "all" else [arg]
        briefing.dismiss(i for i in ids or [] if isinstance(i, str))
        return {}

    if name == "rate":
        # A reply rated good or bad (or the rating taken back), at "at"
        # in the chat's log: kept on it, and learned from now.
        chat = session.chat(chat_id)
        try:
            at = int(body.get("at"))
            entry = chat.log[at]
        except (TypeError, ValueError, IndexError):
            raise ValueError("That reply is gone.") from None
        if entry.get("type") != "assistant" or arg not in (
                "good", "bad", "clear"):
            raise ValueError("Only a reply can be rated good or bad.")
        if arg == "good" and not entry.get("rating") \
                and not (chat.busy or chat.queued) \
                and _last_reply(chat.log) == at \
                and asks_yes_or_no(str(entry.get("text") or "")):
            # A thumbs-up on the last reply, when it asks a yes or no
            # question, is a yes: the page sends it as the next message.
            # Not a rating, so no review runs on it.
            return {"rating": "", "answer": "Yes"}
        if arg == "clear":
            entry.pop("rating", None)
            from . import dreams

            # Taken back: tonight's dream does not learn from it.
            with contextlib.suppress(OSError):
                dreams.unrated(str(entry.get("text") or ""))
        elif chat.incognito:
            # Shown on the reply, but not learned from: nothing in an
            # incognito chat teaches Flash anything.
            entry["rating"] = arg
        else:
            entry["rating"] = arg
            learning.rated(
                chat.messages, str(entry.get("text") or ""), arg == "good",
                str(body.get("why") or ""), host=ai.Config.host,
                model=ai.Config.model or "")
        session.save(chat)
        return {"rating": entry.get("rating", "")}

    if name in ("secrets", "secret-set", "secret-delete"):
        # The vault: names only ever come back, never a value.
        from . import vault

        try:
            if name == "secret-set":
                vault.set_secret(arg, str(body.get("value") or ""))
                learning.refresh()
            elif name == "secret-delete":
                vault.delete(arg)
                learning.refresh()
        except vault.VaultError as exc:
            raise ValueError(str(exc)) from None
        return {"secrets": vault.names(), "kept_in": vault.where_kept()}

    if name == "doctor":
        from . import doctor

        return {"checks": [c.to_dict() for c in doctor.run()]}

    if name == "doctor-fix":
        # The fix for the check named ARG, as the check now finds it, then
        # every check again.
        from . import doctor

        found = next((c for c in doctor.run() if c.name == arg
                      and c.fixable), None)
        if found is None:
            raise ValueError("That is fine now, or has no command to fix it.")
        ok, said = doctor.run_fix(found)
        return {"ok": ok, "said": said,
                "checks": [c.to_dict() for c in doctor.run()]}

    if name == "chat-seen":
        # The page has the chat open, the reply in front of the user: not
        # news for the briefing. Kept without counting as a change.
        chat = session.chats.get(chat_id)
        if chat is not None and chat.seen != len(chat.log):
            chat.seen = len(chat.log)
            if chat.log and not chat.incognito:
                workspace.save_chat(chat.saved())
            # Its card may have been all the briefing's dot was for.
            briefing.stale()
            if getattr(session, "hub", None) is not None:
                session.hub.publish({"type": "status"})
        return {}

    if name == "briefing-mark-read":
        # An iMessage card's conversation, by who it is with: marked read
        # in Messages, and its cards ("cards") out of the feed.
        try:
            said = computer.mark_imessages_read(str(body.get("with") or ""))
        except computer.ComputerError as exc:
            raise ValueError(str(exc)) from None
        marked = said.startswith("Marked read")
        if marked:
            ids = body.get("cards") or [arg]
            briefing.dismiss(i for i in ids if isinstance(i, str))
        return {"said": said, "marked": marked}

    if name == "briefing-undo":
        briefing.undismiss(arg)
        return {}

    if name == "compare":
        from . import compare

        if arg in ("board", "tally"):
            return {"standings": compare.standings()}
        try:
            models, prompt = compare.parse(arg)
        except ValueError as exc:
            raise ValueError(str(exc)) from None
        history = (list(session.chat(chat_id).messages)
                   if chat_id in session.chats else [])
        return compare.run(ai._client(), models, prompt, ai._chat_options(),
                           history=history)

    if name.startswith("course"):
        return _course_command(session, name, arg, body)

    if name == "compare-pick":
        from . import compare

        return compare.pick(arg, str(body.get("choice") or ""))

    if name.startswith("worktree"):
        return _worktree_command(session, name, arg, chat_id, body)

    from . import workbench

    if name.startswith(workbench.PREFIXES):
        return workbench.command(
            session, name, arg, chat_id, body,
            lambda: session._device_id(browser) if browser else "",
            session.person_of(browser or None) or "")

    if name == "compare-keep":
        # Carry on the chat from one side: its answer kept as the reply, and
        # its model the chat's from now on.
        from . import compare

        prompt, answer, model = compare.keep(arg, str(body.get("side") or "a"))
        chat = session.chat(chat_id)
        chat.messages.append(ai._message("user", prompt))
        chat.messages.append(ai._message("assistant", answer))
        session.emit(chat, {"type": "user", "text": prompt})
        session.emit(chat, {"type": "assistant", "text": answer})
        chat.model = model
        session.save(chat)
        session.hub.publish({"type": "chats", "chat": chat.id})
        return {"model": model}

    if name == "music" and arg == "heard":
        # The robot started playing what it was sent, VALUE seconds ago:
        # the player's clock runs from that very moment.
        from . import player as own_player

        with contextlib.suppress(TypeError, ValueError):
            own_player.heard("", float(body.get("value") or 0))
        return {"said": ""}

    if name == "music" and arg in ("hold", "release"):
        # A robot spoken to while it plays music holds it, and lets it go
        # when the talk is over (a pause asked for meanwhile stays).
        from . import player as own_player

        if not own_player.playing():
            return {"said": ""}
        return {"said": own_player.control(arg)}

    if name == "music-services":
        # Each music service and what it can do here.
        from . import music

        return {"services": music.services()}

    if name == "music-outputs":
        from . import player as own_player
        from .page_prefs import read as read_prefs

        return {"outputs": own_player.outputs(),
                "out": read_prefs().get("music-out", ""),
                "ready": own_player.ready()}

    if name == "widgets":
        # The widgets Flash made, for the phone app's list and its own
        # widgets' link: the owner's alone, as the link reads them all.
        from . import widgets

        if people.enabled() and not people.is_admin():
            raise ValueError("Only the owner of this Flash has widgets.")
        if arg == "remove":
            widgets.remove(str(body.get("id") or ""))
        elif arg == "new-link":
            # The old link stops working on every phone that had it.
            widgets.feed_key(new=True)
        found = session.addresses()
        return {"widgets": widgets.listing(),
                "shown": widgets.feed()["widgets"],
                "link": widgets.link(found),
                "addresses": found}

    if name == "settings-panel":
        # Settings drawn in a phone's own screens: every page and setting
        # as the terminal's /settings has them (settings_panel), and a
        # change to one, made through the same commands the page uses.
        from . import settings_panel as sp

        def panel() -> "sp.Panel":
            return sp.Panel(sp._Here(session, True))

        try:
            if arg in ("", "pages"):
                return {"pages": sp.contents()}
            found = sp.page(str(body.get("page") or ""))
            if arg == "page":
                if found is None:
                    raise ValueError("There's no settings page by that name.")
                return sp.describe_page(panel(), found)
            if arg == "set":
                done = sp.apply(panel(), str(body.get("page") or ""),
                                str(body.get("id") or ""), body.get("value"))
                session.hub.publish({"type": "status"})
                if found is not None:
                    done["page"] = sp.describe_page(panel(), found)
                return done
        except sp.SettingError as exc:
            raise ValueError(str(exc)) from None
        raise ValueError("settings-panel: pages, page or set.")

    if name == "tether":
        # Tether from a phone: the arena's state (started if need be), the
        # keys you hold and a line over your head. You are always "you";
        # Flash plays its side from its own browser, as on the computer.
        from . import tether

        if arg in ("", "state"):
            tether.start()
            return tether.GAME.state()
        if arg == "keys":
            tether.start()
            held = body.get("keys") or []
            tether.GAME.keys("you", [str(k) for k in held][:12]
                             if isinstance(held, list) else [],
                             bool(body.get("ready")))
            return tether.GAME.state()
        if arg == "say":
            tether.GAME.say("you", str(body.get("text") or "")[:120])
            return {}
        raise ValueError(f"Not a thing to do in Tether: {arg!r}.")

    if name == "music-now":
        # What Flash plays itself, for the page's controls.
        from . import player as own_player

        own_player.watch_apps()  # a song changing in Music or Spotify
        return own_player.news()

    if name == "player-shows":
        # Settings, Connectors, Music, and the player's own menu: every
        # song, only what Flash plays itself, or no player at all.
        from . import player as own_player

        if not arg:
            return own_player.news()
        try:
            return own_player.set_shows(arg)
        except own_player.PlayerError as exc:
            raise ValueError(str(exc)) from None

    if name == "music-player":
        # The page's controls for what Flash plays itself: pause, resume,
        # stop, previous, volume (body value) and move (body output).
        from . import liked
        from . import player as own_player
        from .tools import _music_target

        try:
            if arg == "like":
                # The heart on the player: what plays, kept as liked.
                shown = own_player.now() or own_player.outside()
                if not shown:
                    raise ValueError("Nothing is playing.")
                return {"said": liked.add(shown["title"],
                                          shown.get("artist", ""),
                                          own_player.playing_id()),
                        **own_player.news()}
            if not own_player.playing():
                # Music or Spotify playing it itself: its own controls,
                # or its sound sent on to a device.
                if not own_player.outside():
                    raise ValueError("Flash isn't playing anything itself.")
                if arg == "move":
                    target = _music_target(str(body.get("output") or ""))
                    if target is None or target[0] != "device":
                        raise ValueError("The app plays on this Mac itself: "
                                         "pick a device to send it to.")
                    said = own_player.play(own_player.from_app(
                        own_player.outside()["app"]), *target)
                else:
                    said = own_player.app_control(
                        arg, float(body.get("value") or 0))
                return {"said": said, **own_player.news()}
            if arg == "move":
                target = _music_target(str(body.get("output") or ""))
                if target is None:
                    raise ValueError("Pick where it plays.")
                said = own_player.move(*target)
            elif arg in ("pause", "resume", "stop", "previous", "next",
                         "volume", "seek"):
                said = own_player.control(arg, float(body.get("value") or 0))
            else:
                raise ValueError(f"Unknown music control {arg!r}.")
        except own_player.PlayerError as exc:
            raise ValueError(str(exc)) from None
        return {"said": said, **own_player.news()}

    if name == "music":
        from . import player as own_player

        if own_player.playing() and arg in ("pause", "resume", "stop") \
                and not (arg == "pause" and own_player.now().get("paused")
                         and own_player.outside().get("paused") is False):
            return {"said": own_player.control(arg)}
        if not own_player.playing() and own_player.outside() and arg in (
                "pause", "resume", "stop", "next"):
            # Music or Spotify plays it itself on this Mac.
            try:
                return {"said": own_player.app_control(arg)}
            except own_player.PlayerError as exc:
                raise ValueError(str(exc)) from None
        if own_player.playing() and arg in ("louder", "quieter"):
            level = own_player.volume() + (15 if arg == "louder" else -15)
            return {"said": own_player.control("volume", level)}
        # Said by voice with no player on the page that heard it: the
        # music another page plays, else an app's on this computer.
        if arg == "stop":
            session.music = {}
            session.hub.publish({"type": "music", "action": "stop"})
            return {"said": "Stopped."}
        if session.music and arg in ("pause", "resume") and \
                session.music.get("playing", True) != (arg == "resume"):
            session.music["playing"] = arg == "resume"
            session.hub.publish({"type": "music", "action": arg})
            return {"said": "Paused." if arg == "pause" else "Playing."}
        wanted = {"pause": "pause", "resume": "play", "next": "next_track",
                  "louder": "volume_up", "quieter": "volume_down"}.get(arg)
        if not wanted:
            raise ValueError(f"Not a thing to do to music: {arg!r}.")
        try:
            return {"said": computer.do(wanted)}
        except computer.ComputerError as exc:
            raise ValueError(str(exc)) from None

    if name == "calendar":
        from . import calendars

        problems: list[str] = []
        found = calendars.events(problems=problems) if arg == "events" \
            else []
        return {"feeds": calendars.feeds(),
                "google": calendars.google_connected(),
                "google_waiting": calendars.google_waiting(),
                "apple": calendars.apple_connected(),
                "apple_available": calendars.apple_available(),
                "events": [e.summary() for e in found],
                "problems": problems,
                "redirect": f"http://127.0.0.1:{session.port}/oauth/google"
                if session.port else ""}

    if name == "calendar-feed":
        from . import calendars

        try:
            if body.get("remove"):
                calendars.remove_feed(arg)
            else:
                calendars.add_feed(arg, str(body.get("url") or ""))
        except calendars.CalendarError as exc:
            raise ValueError(str(exc)) from None
        return {"feeds": calendars.feeds()}

    if name == "calendar-apple":
        from . import calendars

        try:
            calendars.apple_connect(arg != "off")
        except calendars.CalendarError as exc:
            raise ValueError(str(exc)) from None
        return {"apple": calendars.apple_connected()}

    if name == "calendar-google":
        from . import calendars

        if arg == "off":
            calendars.google_sign_out()
            return {"google": False}
        if arg == "cancel":
            return {"cancelled": calendars.google_cancel()}
        if not session.port:
            raise ValueError("This Flash has no web address to sign in at.")
        try:
            url, _ = calendars.google_sign_in_url(
                str(body.get("client_id") or ""),
                str(body.get("client_secret") or ""),
                f"http://127.0.0.1:{session.port}/oauth/google")
        except calendars.CalendarError as exc:
            raise ValueError(str(exc)) from None
        return {"url": url}

    if name == "fallbacks":
        # Every model's fallbacks, and ARG's, or the default's.
        model = arg.strip() or ai.Config.model or ""
        return {"chains": modelchain.all_fallbacks(),
                "model": modelaccounts.shown(model),
                "chain": modelchain.fallbacks(model),
                "auto": modelchain.auto_models(ai.Config.host,
                                               ai.Config.model or "")}

    if name == "fallbacks-set":
        try:
            chain = modelchain.set_fallbacks(
                arg, [str(m) for m in body.get("chain") or []])
        except ValueError as exc:
            raise ValueError(str(exc)) from None
        return {"model": arg, "chain": chain}

    if name == "ext-command":
        # An extension's slash command, typed in the box: a prompt one
        # comes back to be sent, a program's output to be shown.
        found = extensions.find_command(arg.strip())
        if found is None:
            raise ValueError(f"No extension has {arg.split(' ', 1)[0]}.")
        ext, command, rest = found
        if command.prompt is not None:
            return {"send": extensions.expand_prompt(command, rest)}
        try:
            words = shlex.split(rest) if rest else []
        except ValueError as exc:
            raise ValueError(f"Could not read its arguments: {exc}") from None
        try:
            done = subprocess.run(  # nosec B603  (its own program, no shell)
                extensions.argv(ext, command.run or []) + words,
                capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=command.timeout,
                cwd=ext.path, env=extensions.environment(ext), check=False,
            )
        except subprocess.TimeoutExpired:
            return {"say": f"/{command.name} took longer than "
                           f"{command.timeout} seconds."}
        except OSError as exc:
            return {"say": f"Could not start /{command.name}: {exc}"}
        outputs = (done.stdout.strip(), done.stderr.strip())
        said = "\n".join(p for p in outputs if p)
        return {"say": said[:8000] or f"/{command.name} said nothing.",
                "failed": done.returncode != 0}

    if name == "chat-model":
        # This chat's own model; "" to go back to the default.
        chat = session.chat(chat_id)
        chat.model = arg.strip()
        session.save(chat)
        session.hub.publish({"type": "chats", "chat": chat.id})
        return {"model": modelaccounts.shown(chat.model),
                "default": modelaccounts.shown(ai.Config.model or "")}

    if name == "chat-mode":
        # This chat's own permission mode, for it alone; "" goes back to
        # Flash's.
        chat = session.chat(chat_id)
        mode = _chat_mode(arg)
        if arg.strip() and not mode:
            raise ValueError(
                f"{arg!r} is not a mode: ask, careful, auto or ultra.")
        if mode == "ultra" and not ai.Config.ultra_allowed:
            raise ValueError(
                "UltraAuto is not allowed yet: turn it on in Settings first.")
        if mode and people.mode_for(people.current(), mode, ai.mode()) \
                != mode:
            raise ValueError(
                "Members of this team go by "
                f"{people.member_mode()} at most. Ask the owner for more.")
        chat.mode = mode
        session.save(chat)
        session.hub.publish({"type": "chats", "chat": chat.id})
        return {"mode": chat.mode, "flash": ai.mode()}

    if name == "chat-projects":
        # The projects it is in, the one it works in first; none takes it
        # out of every project.
        chat = session.chat(chat_id)
        return set_chat_projects(session, chat, body.get("projects") or [])

    if name == "pin":
        # "on" or "off", or nothing to flip it.
        chat = session.chat(chat_id)
        chat.pinned = not chat.pinned if arg in ("", "toggle") else \
            arg in ("on", "1", "true")
        session.save(chat)
        session.hub.publish({"type": "chats", "chat": chat.id})
        return {"pinned": chat.pinned}

    if name == "archive":
        # "on" or "off", or nothing to flip it. An archived chat leaves
        # the list for Archived, and comes off Pinned.
        chat = session.chat(chat_id)
        chat.archived = not chat.archived if arg in ("", "toggle") else \
            arg in ("on", "1", "true")
        if chat.archived:
            chat.pinned = False
        session.save(chat)
        session.hub.publish({"type": "chats", "chat": chat.id})
        return {"archived": chat.archived, "pinned": chat.pinned}

    if name == "chat-export":
        # The chat as a Markdown file to download: what each side said.
        chat = session.chat(chat_id)
        return {"name": export_name(chat.title), "text": chat_markdown(chat)}

    if name == "clear":
        session.clear_chat(session.chat(chat_id))
        return {}

    if name == "compact":
        session.compact_chat(session.chat(chat_id))
        return {}

    if name == "review":
        session.review_chat(session.chat(chat_id), arg)
        return {}

    if name in ("headphones", "headphones-mode", "headphones-control",
                "headphones-live"):
        from . import headphones, system_headphones

        try:
            if name == "headphones-live":
                return system_headphones.any_live()
            if name == "headphones-control":
                return system_headphones.any_control(
                    body.get("action"), body.get("value"), again=arg == "again"
                )
            if name == "headphones-mode":
                value = body.get("mode")
                if not isinstance(value, int) or isinstance(value, bool):
                    raise ValueError("Choose a headphone mode.")
                return system_headphones.any_status(value)
            return system_headphones.any_status(again=arg == "again")
        except headphones.HeadphoneError as exc:
            raise ValueError(str(exc)) from exc

    if name == "headphone-case":
        # The headphones' case, as Flash's own app on the Mac sees it: which
        # cases count, what it saw ("seen"), and music for a lid that plays
        # and pauses it ("music").
        from . import computer_headphones, headphone_case, headphones

        if arg == "seen":
            return headphone_case.seen(body)
        if arg == "ring":
            return {"said": headphone_case.find_my()}
        if arg == "music":
            from . import player

            shown = player.now() or player.outside()
            if not shown:
                raise ValueError("Nothing is playing.")
            try:
                return {"said": computer_headphones.change(
                    {"id": ""}, "playing", bool(shown.get("paused")))}
            except headphones.HeadphoneError as exc:
                raise ValueError(str(exc)) from None
        return {"paired": headphone_case.paired(),
                "said": headphone_case.words()}

    if name in ("headphones-places", "headphones-set", "headphones-link",
                "headphones-supported", "headphones-shortcut"):
        # Everything Flash can change on headphones, here and on paired
        # devices, as the "headphones" tool has it (headphones_tool.py).
        from . import headphone_models, headphones_tool, noise_shortcut

        if name == "headphones-supported":
            return headphone_models.listing()
        which = str(body.get("headphones") or "")
        try:
            if name == "headphones-shortcut":
                return noise_shortcut.for_phone(
                    str(body.get("name") or "")[:60], which)
            if name == "headphones-link":
                return {"said": headphones_tool.link(
                    which, body.get("on") is True)}
            if name == "headphones-set":
                return {"said": headphones_tool.change(
                    str(body.get("device") or ""), which,
                    str(body.get("control") or ""), body.get("value"))}
        except (headphones_tool.ToolError, noise_shortcut.NoiseError) as exc:
            raise ValueError(str(exc)) from None
        return {"places": headphones_tool.places()}

    if name in ("device-headphones", "device-headphones-asks",
                "device-headphones-done", "headphone-profiles"):
        # A paired device's headphones (device_headphones.py): what it says
        # is connected, the asks waiting for it, its answer to one, and the
        # profiles that tell it how to reach known headphones' controls.
        from . import device_headphones, headphone_profiles

        if name == "headphone-profiles":
            found = headphone_profiles.every()
            return {"profiles": found,
                    "version": headphone_profiles.version(found)}
        sender = session.access.about(browser) if browser else {}
        if DEVICE_AGENT not in str(sender.get("agent") or ""):
            raise ValueError("Only a paired device has headphones to report.")
        device = str(sender.get("id") or "")
        named = str(sender.get("name") or sender.get("product") or "Device")
        if name == "device-headphones":
            device_headphones.report(device, named, body)
            found = headphone_profiles.every()
            return {"profiles_version": headphone_profiles.version(found)}
        if name == "device-headphones-asks":
            return {"asks": device_headphones.asks_for(device)}
        return device_headphones.answered(device, named, body)

    if name == "smarthome":
        from . import smarthome

        found = {"connected": smarthome.connected(),
                 "url": smarthome.address()}
        if found["connected"] and arg == "check":
            try:
                found["said"] = smarthome.check()
                found["devices"] = len(
                    [x for x in smarthome.listing().splitlines() if x])
            except smarthome.HomeError as exc:
                found["error"] = str(exc)
        return found

    if name == "smarthome-connect":
        from . import smarthome

        try:
            return smarthome.connect(str(body.get("url") or ""),
                                     str(body.get("token") or ""))
        except smarthome.HomeError as exc:
            raise ValueError(str(exc)) from None

    if name == "say-aloud":
        # Said aloud on this computer, in Flash's voice: for a shortcut
        # on a paired phone. Answers once it has been said.
        text = str(body.get("text") or arg or "").strip()
        if not text:
            raise ValueError("Give the words to say.")
        reason, _ = voice.speak(text[:4000])
        if reason:
            raise ValueError(reason)
        return {"said": text}

    if name == "speakers":
        from . import media

        try:
            names = media.speaker_names()
        except Exception as exc:  # noqa: BLE001 (shown, not raised)
            return {"names": [], "default": "", "error": str(exc)}
        return {"names": names,
                "default": os.environ.get(media.DEFAULT_DEVICE, "")}

    if name == "speaker-default":
        from . import media

        ai.set_config_var(media.DEFAULT_DEVICE,
                          str(arg or "").replace(" (AirPlay)", "").strip())
        return {"default": os.environ.get(media.DEFAULT_DEVICE, "")}

    if name == "home-alerts":
        from . import homewatch

        if arg in homewatch.LEVELS:
            ai.set_config_var(homewatch.LEVEL_SETTING, arg)
        if "speak" in body:
            ai.set_config_var(homewatch.SPEAK_SETTING,
                              "1" if body.get("speak") else "0")
        if "quiet" in body:
            quiet = str(body.get("quiet") or "").strip()
            if quiet and not re.fullmatch(r"\d{1,2}-\d{1,2}", quiet):
                raise ValueError("Quiet hours are two hours, like 22-7.")
            ai.set_config_var(homewatch.QUIET_SETTING, quiet)
        home = getattr(session, "home", None)
        return (home.snapshot() if home is not None else
                {"level": homewatch.level(), "speak": homewatch.speaking(),
                 "quiet": os.environ.get(homewatch.QUIET_SETTING,
                                         homewatch.QUIET_DEFAULT),
                 "watching": homewatch.watched(), "state": "off",
                 "error": ""})

    if name == "home-setup":
        from . import homesetup

        url = str(body.get("url") or "").strip()
        try:
            if arg == "find":
                from . import toolinstall

                busy = session.installer.snapshot()
                has_docker = bool(homesetup.docker())
                return {"found": homesetup.find(extra=url),
                        "docker": has_docker,
                        # Docker's own row, to install it from there too.
                        "docker_tool": None if has_docker else next(
                            (t for t in toolinstall.status()
                             if t["tool"] == "docker"), None),
                        "can_install": _runs_this_computer(),
                        "here": homesetup.LOCAL,
                        "install": busy if busy["packages"] == [
                            homesetup.NAME] else None}
            if arg == "install":
                _owner_of_computer()
                return session.installer.run_steps(
                    [homesetup.NAME], homesetup.install_steps(),
                    said=homesetup.INSTALL_SAID)
            if arg == "probe":
                return homesetup.probe(url or homesetup.LOCAL)
            if arg == "owner":
                access = homesetup.make_owner(
                    url, str(body.get("fullname") or ""),
                    str(body.get("username") or ""),
                    str(body.get("password") or ""))
                return homesetup.finish(url, access)
            if arg == "signin":
                got = homesetup.sign_in(
                    url, str(body.get("username") or ""),
                    str(body.get("password") or ""),
                    code=str(body.get("code") or ""),
                    flow=str(body.get("flow") or ""))
                if "access" not in got:
                    return got
                return homesetup.finish(url, got["access"])
        except (homesetup.SetupError, installer.InstallError) as exc:
            raise ValueError(str(exc)) from None
        raise ValueError("Say find, install, probe, owner or signin.")

    if name == "smarthome-off":
        from . import smarthome, vault

        ai.set_config_var(smarthome.URL_SETTING, "")
        vault.delete(smarthome.TOKEN)
        return {"connected": False}
    if name == "retry":
        session.retry(session.chat(chat_id))
        return {}

    if name == "edit":
        session.edit(
            session.chat(chat_id), int(body.get("at", -1)), arg,
            attachments(body["files"]) if "files" in body else None,
        )
        return {}

    if name == "version":
        session.show_version(
            session.chat(chat_id), int(body.get("at", -1)),
            int(body.get("version", -1)),
        )
        return {}

    if name == "stop":
        chat = session.chat(chat_id)
        session.halt(chat)
        # What was waiting goes back to the page, to send again or not.
        items = session.unqueue(chat)
        return {
            "restored": [item["text"] for item in items],
            "files": [f for item in items for f in item.get("files") or []],
        }

    if name == "pending-mode" and body.get("mode") == "now":
        chat = session.chat(chat_id)
        session.send_now(chat, arg)
        return {"pending": [dict(p) for p in chat.pending]}

    if name in ("pending-remove", "pending-mode"):
        chat = session.chat(chat_id)
        with session._lock:
            found = next((p for p in chat.pending if p["id"] == arg), None)
            if found is None:
                raise ValueError("That message has already been sent.")
            if name == "pending-remove":
                chat.pending.remove(found)
            else:
                found["mode"] = (
                    "steer" if body.get("mode") == "steer"
                    and session._same_asker(chat, extensions.turn_from.get(
                        f"{chat.id}:{arg}") or {}) else "queue"
                )
        session._publish_pending(chat)
        return {"pending": [dict(p) for p in chat.pending]}

    if name == "update-cancel-wait":
        from . import remoteagent

        remoteagent._owner(session, browser, for_extension)
        with session.updates.lock:
            if not session.updates.waiting:
                raise ValueError("No update is waiting for ongoing work.")
            session.updates.wait_cancel.set()
        return session.updates.snapshot()

    if name == "update-auto":
        from . import remoteagent

        remoteagent._owner(session, browser, for_extension)
        if arg not in ("on", "off"):
            raise ValueError("Choose on or off for automatic updates.")
        if arg == "on":
            reason = (updater.auto_update_reason() if session.restart
                      else "Requires a standalone Flash host.")
            if reason:
                raise ValueError(reason)
        updater.set_auto_update(arg == "on")
        if arg == "off":
            session.updates.auto_failed = False
        session.updates._publish()
        return session.updates.snapshot()

    if name == "update-check":
        session.updates.check()
        return session.updates.snapshot()

    if name == "update":
        session.updates.start()
        return session.updates.snapshot()

    if name == "update-dev":
        # Dev builds: updates follow the dev branch, or releases.
        on = str(arg or body.get("on") or "").lower() in ("1", "on", "true")
        session.updates.set_dev(on)
        return session.updates.snapshot()

    if name == "update-branches":
        # The branch picker opening: which branches there are now.
        session.updates.look_for_branches()
        return session.updates.snapshot()

    if name == "update-branch":
        # Follow any branch the repository has.
        session.updates.set_branch(str(arg or body.get("branch") or ""))
        return session.updates.snapshot()

    if name == "update-restart":
        if session.restart is None:
            raise ValueError(
                "This Flash runs beside a terminal session. Quit it there "
                "and start it again to use the new version."
            )
        when = str(body.get("when") or arg or "now")
        if when == "cancel":
            session.updates.when_done = False
            session.updates._publish()
            return session.updates.snapshot()
        running = session.running_now()
        if when == "done" and running:
            # Restarts by itself once all of it has finished.
            session.restart_when_done()
            session.updates._publish()
            return session.updates.snapshot()
        if running and not body.get("force"):
            raise ValueError("Still running: " + "; ".join(running) + ".")
        # Late enough that this answer reaches the page first. Into the
        # global Flash, which is what the update installed.
        session.restart_after_update()
        return session.updates.snapshot()

    if name == "server-stop":
        # From the page or `flash --stop`: the server stops, after this
        # answer is out. A reply still being written waits, unless told.
        stop = getattr(session, "stop_server", None)
        if stop is None:
            raise ValueError("This Flash can't be stopped from here.")
        if not body.get("force") and any(c.busy or c.queued
                                         for c in session.chats.values()):
            raise ValueError("A reply is still being written. Stop it first, "
                             "or stop anyway.")
        session.hub.publish({"type": "server-stopping"})
        threading.Timer(RESTART_DELAY, stop).start()
        return {"stopping": True}

    if name == "server-restart":
        # From the page's shortcut: Flash started again, with a new link.
        # The page is handed the new token to come back in with.
        if session.restart is None:
            raise ValueError(
                "This Flash runs beside a terminal session. Quit it there "
                "and start it again."
            )
        if any(c.busy or c.queued for c in session.chats.values()):
            raise ValueError("Wait for the reply to finish first.")
        token = session.access.new_token()
        threading.Timer(
            RESTART_DELAY, session.restart,
            ("Restarting, as asked from the page. The new link follows.",),
        ).start()
        return {"token": token}

    if name == "skills":
        own = skills.all_skills()
        mine = {s.name for s in own}
        # The knowledge base after: the guides that come with Flash and
        # its extensions, to read and use but not to change. One the
        # user saved a skill of the same name over is theirs instead.
        guides = [g for g in skills.knowledge() if g.name not in mine]
        # How each of the user's own is going: its recent runs' score,
        # and a new version being tried.
        going = {s.name: skilltrials.report(s.name) for s in own}
        return {"skills": [
            {
                "name": s.name,
                "description": s.description,
                "by": s.by,
                "builtin": s.builtin,
                "size": len(s.body),
                "score": going.get(s.name, {}).get("score"),
                "trial": going.get(s.name, {}).get("trial"),
            }
            for s in (*own, *guides)
        ]}

    if name == "skill":
        found = skills.find(arg)
        if found is None:
            raise ValueError(f"No skill called {arg!r}.")
        return {
            "name": found.name, "description": found.description,
            "by": found.by, "builtin": found.builtin,
            "content": found.body,
            "trials": None if found.builtin else skilltrials.report(
                found.name),
        }

    if name in ("skill-improve", "skill-restore"):
        # Rewritten from its runs and tried, or an earlier version back.
        try:
            if name == "skill-restore":
                said = skilltrials.restore(arg, str(body.get("version")
                                                    or ""))
            else:
                said = skilltrials.improve(arg, skilltrials._ask_model(
                    ai.Config.host, ai.Config.model or ""), asked=True)
        except (skilltrials.TrialError, skills.SkillError) as exc:
            raise ValueError(str(exc)) from None
        return {"said": said}

    if name == "skill-code":
        # The skill as a code, to give someone.
        try:
            return {"code": skills.share_code(arg)}
        except skills.SkillError as exc:
            raise ValueError(str(exc)) from None

    if name == "skill-code-check":
        # What a pasted code would add, and whether its name is taken,
        # so the page can ask before anything of the user's is changed.
        try:
            return skills.code_status(str(body.get("code") or ""), arg or "")
        except skills.SkillError as exc:
            raise ValueError(str(exc)) from None

    if name == "skill-add-code":
        # A skill someone gave as a code, saved as one of the user's.
        # clash: "replace" or "keep" when the name is already taken.
        clash = str(body.get("clash") or "")
        if not clash and body.get("replace"):
            clash = "replace"
        try:
            saved, message = skills.add_code(str(body.get("code") or ""),
                                             name=arg or "", clash=clash)
        except (skills.SkillError, OSError) as exc:
            raise ValueError(str(exc)) from None
        learning.refresh()
        return {"message": message, "name": saved}

    if name in ("skill-save", "skill-delete"):
        found = skills.find(arg)
        if found is not None and found.builtin:
            raise ValueError(
                f"{found.name} is built into "
                f"{'Flash' if found.builtin == 'flash' else found.builtin}"
                .replace(skills.SHARED, "")
                + " and can't be changed. Make a skill of your own "
                "instead.")

    if name in ("skill-create", "skill-save", "skill-delete"):
        action = {
            "skill-create": "create", "skill-save": "rewrite",
            "skill-delete": "delete",
        }[name]
        try:
            message = skills.manage(
                action, arg,
                description=str(body.get("description") or ""),
                content=str(body.get("content") or ""),
                by="you",
            )
        except (skills.SkillError, OSError) as exc:
            raise ValueError(str(exc)) from None
        # The list of skills rides in the system prompt.
        learning.refresh()
        return {"message": message}

    if name == "sparks-read-all":
        # Every spark's new reports and every team chat, read at once.
        marked = 0
        for spark in sparks.all_sparks():
            if spark.unread:
                sparks.mark_read(spark.id)
                marked += 1
        for team in sparks.teams():
            if teamchat.mark_read(team.id):
                marked += 1
        if marked:
            briefing.stale()
        return {"marked": marked}
    if name == "sparks-refresh":
        # Every spark's tools, as refresh_tools brings one's: here, and
        # in the keeper running shifts, which may be another process.
        from . import tools as flash_tools  # deferred: tools imports a lot

        changes, found = flash_tools.refresh_all()
        sparks.ask_refresh()
        return {"changed": changes,
                "servers": [s.name for s in found
                            if s.state == connectors.READY]}

    if name == "sparks":
        return {
            "sparks": [s.to_dict() for s in sparks.all_sparks()],
            "teams": [team_info(t) for t in sparks.teams()],
            "hires": [
                {**h, "details": sparks.hire_details(h)}
                for h in sparks.hires()
            ],
            "held": sparks.held_count(),
            "always": keepalive.status(),
            "trash": sparks.trash(),
        }

    if name == "sparks-pause-all":
        return {"paused": len(sparks.pause_all())}
    if name == "sparks-stop-all":
        return sparks.stop_all()
    if name == "sparks-resume-all":
        return {"resumed": len(sparks.resume_all())}

    if name == "flows" or name.startswith("flow-"):
        return _flow_command(name, arg, body)

    if name.startswith(("team-", "hire-")):
        return _team_command(name, arg, body, for_extension=for_extension)

    if name == "spark-rounds":
        # No arg: only what it is, for the box in Settings. "limited"
        # puts the limit back on at the number it had.
        try:
            if arg == "limited":
                sparks.set_shift_rounds_unlimited(False)
            elif arg:
                sparks.set_shift_rounds(arg)
        except sparks.SparkError as exc:
            raise ValueError(str(exc)) from None
        return {
            "rounds": sparks.shift_rounds_number(),
            "unlimited": sparks.shift_rounds_unlimited(),
            "least": sparks.SHIFT_ROUNDS_MIN,
            "most": sparks.SHIFT_ROUNDS_MAX,
            "default": sparks.SHIFT_ROUNDS_DEFAULT,
        }

    if name == "install":
        # A package Flash needs: "packages", or the one in arg.
        wanted = body.get("packages") or [arg]
        try:
            return session.installer.start([str(p) for p in wanted])
        except installer.InstallError as exc:
            raise ValueError(str(exc)) from None

    if name == "install-status":
        return session.installer.snapshot()

    if name == "tools":
        # Ollama, llama.cpp and Docker here: whether each is, its
        # version, and what its buttons can do, which is nothing for
        # anyone but the owner.
        from . import toolinstall

        mine = _runs_this_computer()
        return {"tools": [t if mine else {**t, "can": []}
                          for t in toolinstall.status()], "mine": mine}

    if name == "tool-removal":
        # What removing a tool would take and leave, to show before it
        # is asked for.
        from . import toolinstall

        _owner_of_computer()
        try:
            return toolinstall.removal(arg)
        except installer.InstallError as exc:
            raise ValueError(str(exc)) from None

    if name == "install-tool":
        # "ollama install", "docker upgrade", "docker remove": a fixed
        # recipe, in the one install that runs at a time. A removal has
        # "sure", once the person said yes, and "data" when what the tool
        # keeps goes too.
        tool, _, action = str(body.get("tool") or arg).strip().partition(" ")
        action = str(body.get("action") or action).strip().lower()
        from . import toolinstall

        _owner_of_computer()
        try:
            return toolinstall.start(session.installer, tool, action,
                                     data=body.get("data") is True,
                                     sure=body.get("sure") is True)
        except installer.InstallError as exc:
            raise ValueError(str(exc)) from None

    if name == "instructions":
        # How every reply should be. With "text", replaces them.
        if "text" in body:
            instructions.save(str(body.get("text") or ""))
        return {"text": instructions.read(), "max": instructions.MAX_CHARS}

    if name == "wake-sensitivity":
        # No arg: only what it is, for the slider in Settings.
        if arg:
            heyflash.set_sensitivity(arg)
            session.hub.publish({"type": "status"})
        return {"sensitivity": voice.wake_sensitivity()}

    if name == "briefing-enabled":
        # The briefing on or off; no arg: only what it is, for Settings.
        if arg not in ("", "on", "off"):
            raise ValueError(f"{name} takes on or off")
        if arg:
            briefing.set_enabled(arg == "on")
            session.hub.publish({"type": "status"})
        return {"on": briefing.enabled()}

    if name == "briefing-trash-email":
        # on or off; no arg: only what it is, for Settings.
        if arg not in ("", "on", "off"):
            raise ValueError(f"{name} takes on or off")
        if arg:
            briefing.set_trash_dismissed_email(arg == "on")
        return {"on": briefing.trash_dismissed_email()}

    if name in ("remove-dashes", "remove-emojis"):
        # on or off; no arg: only what they are, for Settings.
        if arg not in ("", "on", "off"):
            raise ValueError(f"{name} takes on or off")
        if arg:
            return tidy.set_setting(name.split("-")[1], arg == "on")
        return tidy.settings()

    if name == "call-monitor":
        # on or off; no arg: only what it is, for Settings.
        if arg not in ("", "on", "off"):
            raise ValueError("call-monitor takes on or off")
        if arg:
            return {**calls.set_monitor(on=arg == "on"),
                    **calls.mic_settings(), **calls.silence_settings()}
        return {**calls.monitor_settings(), **calls.mic_settings(),
                **calls.silence_settings()}

    if name == "call-monitor-device":
        # The device the call is heard on; empty: the computer's speakers.
        return {**calls.set_monitor(device=arg), **calls.mic_settings()}

    if name == "call-user-mic":
        # The user's own mic for calls; empty: the system default.
        # Settings reads it with call-monitor.
        return {**calls.monitor_settings(), **calls.set_user_mic(arg)}

    if name == "call-greeting":
        # default, own, or custom:<words>; no arg: only what it is.
        if not arg:
            return calls.greeting_settings()
        mode, _, text = arg.partition(":")
        return calls.set_greeting(mode, text)

    if name == "call-silence":
        # Seconds of quiet on the line before Flash answers.
        # Settings reads it with call-monitor.
        return calls.set_pause_seconds(arg)

    if name == "call-pause":
        # Hold Flash's voice on the call (on), or let it speak (off).
        if arg not in ("on", "off"):
            raise ValueError("call-pause takes on or off")
        try:
            return calls.set_paused(arg == "on", owner=chat_id)
        except calls.CallError as exc:
            raise ValueError(str(exc)) from None

    if name == "call-takeover":
        # The user takes the call over from Flash (on), or hands it back.
        if arg not in ("on", "off"):
            raise ValueError("call-takeover takes on or off")
        try:
            return calls.take_over(arg == "on", owner=chat_id)
        except calls.CallError as exc:
            raise ValueError(str(exc)) from None

    if name == "call-mic":
        # The user's own mic into the call Flash is on, or out of it;
        # no arg: only where it stands.
        if arg not in ("", "on", "off"):
            raise ValueError("call-mic takes on or off")
        if arg:
            try:
                return calls.set_mic(arg == "on", owner=chat_id)
            except calls.CallError as exc:
                raise ValueError(str(exc)) from None
        return calls.live()

    if name == "wake-word":
        # The words that wake Flash; no arg: only what they are.
        if arg:
            heyflash.set_wake_word(arg)
            session.hub.publish({"type": "status"})
        return {"word": voice.wake_title()}

    if name == "wake-service":
        # The "Hey Flash" background service. No arg: only how it stands,
        # for the switch in Settings.
        if arg not in ("", "on", "off"):
            raise ValueError("wake-service takes on or off")
        how = ""
        try:
            if arg == "on":
                how = keepalive.turn_on(keepalive.LISTENER)
            elif arg == "off":
                keepalive.turn_off(keepalive.LISTENER)
        except keepalive.KeepAliveError as exc:
            raise ValueError(str(exc)) from None
        return {
            "on": keepalive.installed(keepalive.LISTENER), "how": how,
            "elsewhere": heyflash.first_listener() not in (None, os.getpid()),
        }

    if name == "wake-always":
        # No arg: only how it stands, for the switch in Settings.
        if arg not in ("", "on", "off"):
            raise ValueError("wake-always takes on or off")
        if arg:
            heyflash.set_enabled(arg == "on")
            session.always.switched()
            session.hub.publish({"type": "status"})
        return session.always.snapshot()

    if name == "sparks-always":
        # No arg: only how it stands, for the switch in Settings.
        if arg not in ("", "on", "off"):
            raise ValueError("sparks-always takes on or off")
        how = ""
        try:
            if arg == "on":
                how = keepalive.turn_on()
            elif arg == "off":
                keepalive.turn_off()
        except keepalive.KeepAliveError as exc:
            raise ValueError(str(exc)) from None
        return {"always": keepalive.status(), "how": how}

    if name == "sparks-auto-takeover":
        if arg:
            keepalive.set_auto_takeover(arg in ("on", "1", "true"))
        return {"auto": keepalive.auto_takeover()}

    if name == "sparks-takeover":
        try:
            # "stop": the user said to stop another Flash open elsewhere.
            return {"always": keepalive.take_over(force=arg == "stop")}
        except keepalive.KeepAliveError as exc:
            raise ValueError(str(exc)) from None

    if name == "rules":
        # The user's standing rules (rules.py): listed, made or taken
        # away, from Settings.
        if arg == "add":
            # A ValueError says what is missing, as the page shows it.
            rules.add(str(body.get("kind") or ""),
                      str(body.get("match") or ""),
                      str(body.get("verdict") or ""))
        elif arg == "remove":
            rules.remove(str(body.get("id") or ""))
        return {"rules": [dict(r, words=rules.words(r))
                          for r in rules.load()]}

    if name == "checkins":
        # What to tell the user about, and quiet hours: read, or changed.
        from . import checkins

        try:
            if "interests" in body:
                checkins.set_interests(str(body.get("interests") or ""))
            if "quiet" in body:
                checkins.set_quiet_hours(str(body.get("quiet") or ""))
        except checkins.CheckinError as exc:
            raise ValueError(str(exc)) from None
        return {"interests": checkins.interests(),
                "quiet": checkins.quiet_words(), "now": checkins.is_quiet()}

    if name == "notify-limit":
        # No arg: only what it is, for the row in Settings. "off" stops
        # them; "4/15" lets the agent send 4 every 15 minutes.
        from . import notify

        try:
            if arg == "off":
                notify.set_limits(0, notify.limits()[1] // 60)
            elif arg:
                count, _, minutes = arg.partition("/")
                notify.set_limits(count, minutes)
        except notify.LimitError as exc:
            raise ValueError(str(exc)) from None
        count, window = notify.limits()
        return {
            "count": count, "minutes": window // 60,
            "words": notify.limit_words(),
            "default_count": notify.NOTIFY_LIMIT,
            "default_minutes": notify.NOTIFY_WINDOW // 60,
            "most": notify.LIMIT_MOST,
            "most_minutes": notify.WINDOW_MOST_MINUTES,
        }

    if name == "spark-default-model":
        # No arg: only what it is. "flash" makes it Flash's own again.
        if arg:
            sparks.set_default_model(arg)
        return _spark_default(list_models(ai))

    if name == "spark-models":
        # Many sparks onto one model at once, from the bulk editor.
        try:
            # A model and fallbacks, either left as each has them when
            # not given ("keep").
            falls = body.get("fallbacks")
            changed = sparks.set_many(
                list(body.get("ids") or []),
                None if body.get("model") is None else str(body["model"]),
                None if falls is None or falls == "keep" else falls,
            )
        except sparks.SparkError as exc:
            raise ValueError(str(exc)) from None
        return {"changed": [spark.name for spark in changed]}

    if name.startswith("spark-"):
        return _spark_command(name, arg, body)

    if name in ("extensions", "shared-remove"):
        from . import outside, vault

        # The open chat's folder, for the skills and commands other tools
        # put in a project; home's are listed either way.
        chat = session.chats.get(chat_id)
        found = workspace.project(chat.project) \
            if chat is not None and chat.project else None
        folder = (chat.worktree if chat.worktree
                  and os.path.isdir(chat.worktree)
                  else found.path if found else None) \
            if chat is not None else None
        if name == "shared-remove":
            kind, _, what = arg.partition(" ")
            if not outside.remove(kind, what.strip(), folder):
                raise ValueError(f"No {kind} called {what.strip()!r}.")
            session.hub.publish({"type": "status"})
        return {
            "extensions": [_extension_info(e) for e in extensions.installed()],
            "problems": extensions.problems(),
            # What a text setting can be set to instead of a value.
            "secrets": vault.names(),
            # Skills and commands other tools added (outside.py).
            "shared": outside.listed(folder or os.path.expanduser("~")),
        }

    if name == "extension-update":
        # Pulled again from where it came from, and shown first like any
        # install: the copy in place stays until the new one is.
        try:
            source = extensions.update_source(arg)
        except extensions.ExtensionError as exc:
            raise ValueError(str(exc)) from None
        staged = _stage_extension(session, source)
        have = extensions.find(arg)
        if have is not None and session.staged is not None and \
                extensions.tree_digest(session.staged[1]) == \
                extensions.tree_digest(have.path):
            # Nothing changed out there: said so, and no dot left behind.
            _discard_staged(session)
            extensions.forget_newer(have.name)
            session.hub.publish({"type": "status"})
            return {**_extension_info(have), "current": True}
        return staged

    if name == "extension-self-update":
        # From the extension's own page or programs ("update me"): from
        # where it came from, in at once unless it asks for more.
        return self_update(session, arg)

    if name == "extension-updates-setting":
        on = arg in ("on", "1", "true")
        ai.set_config_var(extensions.UPDATES_SETTING, "1" if on else "0")
        if session is not None:
            session.hub.publish({"type": "status"})
        return {"extension_updates": on}

    if name in ("store", "store-refresh"):
        # The extension store: the official catalog, then each added one.
        if name == "store-refresh":
            store.forget()
        return _store(session)

    if name in ("store-catalog-add", "store-catalog-remove"):
        try:
            if name == "store-catalog-add":
                store.add(arg)
            else:
                store.remove(arg)
        except store.StoreError as exc:
            raise ValueError(str(exc)) from None
        return _store(session)

    if name == "store-preview":
        # What a listed extension adds, from its own manifest, before it
        # is fetched to install.
        try:
            return store.preview(arg)
        except store.StoreError as exc:
            raise ValueError(str(exc)) from None

    if name == "extension-preview":
        return _stage_extension(session, arg)

    if name == "extension-install":
        return _install_staged(session, arg)

    if name == "extension-cancel":
        _discard_staged(session)
        return {}

    if name == "extension-choices":
        ext = extensions.find(arg)
        if ext is None:
            raise ValueError(f"No extension called {arg!r}.")
        setting = str(body.get("id") or "")
        try:
            choices = extensions.setting_choices(ext, setting)
        except extensions.ExtensionError as exc:
            raise ValueError(str(exc)) from None
        return {"choices": choices,
                "value": extensions.shown_values(ext).get(setting, "")}

    if name == "extension-setting":
        # One of an extension's own settings, from its panel.
        ext = extensions.find(arg)
        if ext is None:
            raise ValueError(f"No extension called {arg!r}.")
        try:
            extensions.set_setting(
                ext, str(body.get("id") or ""), body.get("value"),
            )
        except extensions.ExtensionError as exc:
            raise ValueError(str(exc)) from None
        values = extensions.shown_values(ext)
        # Said at once, so a device showing it (a robot's eye colour) changes
        # as you pick it.
        setting = str(body.get("id") or "")
        if session is not None:
            session.hub.publish({"type": "extension-setting", "name": ext.name,
                                 "id": setting, "value": values.get(setting)})
        return {"values": values}

    if name == "tool-permission":
        # How much one of an extension's tools asks first, from its panel:
        # "" goes back to what the extension says.
        ext = extensions.find(arg)
        if ext is None:
            raise ValueError(f"No extension called {arg!r}.")
        try:
            now = extensions.set_tool_permission(
                ext, str(body.get("tool") or ""),
                str(body.get("level") or ""))
        except extensions.ExtensionError as exc:
            raise ValueError(str(exc)) from None
        return {"now": now,
                "tool_permissions": extensions.tool_permissions(ext)}

    if name == "deny-unattended":
        # Settings: deny a permission request with nobody there to answer
        # (a spark's shift, a sub-agent, work on its own) at once, rather
        # than waiting for the user.
        ai.set_config_var("DENY_UNATTENDED_ASKS",
                          "1" if arg in ("on", "1", "true") else "0")
        if session is not None:
            session.hub.publish({"type": "status"})
        return {"deny_unattended": deny_unattended()}

    if name in ("extension-press", "extension-press-status",
                "extension-press-stop"):
        # One of an extension's buttons (signing in, say): run in the
        # background, its page asking how it is going until it ends.
        ext = extensions.find(arg)
        if ext is None:
            raise ValueError(f"No extension called {arg!r}.")
        setting = str(body.get("id") or "")
        try:
            if name == "extension-press":
                return extensions.press(ext, setting)
            if name == "extension-press-stop":
                return extensions.press_stop(ext, setting)
            extensions.button(ext, setting)
        except extensions.ExtensionError as exc:
            raise ValueError(str(exc)) from None
        return extensions.press_status(ext, setting)

    if name == "extension-services":
        # How an extension's background programs are doing (its page asks
        # when one of them doesn't answer).
        from . import services

        if extensions.find(arg) is None:
            raise ValueError(f"No extension called {arg!r}.")
        return {"services": services.report(arg)}

    if name == "extension-signal":
        # A word between an extension's page and its device ("sleep now",
        # "here is how I am"): said to everything listening, kept nowhere.
        ext = extensions.find(arg)
        if ext is None:
            raise ValueError(f"No extension called {arg!r}.")
        signal = str(body.get("signal") or "").strip()[:40]
        if not signal:
            raise ValueError("which signal?")
        data = body.get("data")
        if data is not None and not isinstance(data, dict):
            raise ValueError("a signal's data is an object")
        if len(json.dumps(data or {})) > 4000:
            raise ValueError("that signal's data is too long")
        # Which device said it (a robot's status, say, among several), and
        # the one device it is for, if only one.
        sender = session.access.about(browser) if session is not None else {}
        # A picture with it (the TV's screen after a step) is too big to be
        # said to everything listening: kept as a file of the device's own,
        # and the signal says where. Only Flash names that file.
        data = {k: v for k, v in (data or {}).items() if k != "picture"}
        if body.get("picture"):
            kept = asked_on.signal_picture(body.get("picture"),
                                           str(sender.get("id") or ""))
            if kept:
                data["picture"] = kept
        to = str(body.get("to") or "")[:16]
        if to == "desk":
            # Voice mode here: the robot on the desk, when one is marked;
            # every one listening otherwise.
            to = session.access.desk("robot") if session is not None else ""
        if session is not None:
            session.hub.publish(
                {
                    "type": "extension-signal",
                    "name": ext.name,
                    "signal": signal,
                    "data": data,
                    **(
                        {"from": sender.get("id", "")}
                        if sender.get("id")
                        and DEVICE_AGENT in sender.get("agent", "")
                        else {}
                    ),
                    **({"to": to} if to else {}),
                }
            )
        return {}

    if name == "extension-remove":
        try:
            removed = extensions.remove(arg)
        except extensions.ExtensionError as exc:
            raise ValueError(str(exc)) from None
        if not removed:
            raise ValueError(f"No extension called {arg!r}.")
        # Its scenes, commands and prompt text went with it.
        session.hub.publish({"type": "status"})
        return {"removed": arg}

    if name == "device-pair":
        # A code for a device, and where it can reach this computer: ARG
        # the extension whose device it is (its own code), none for any.
        if arg == "cancel" or body.get("cancel"):
            session.pairing.cancel("" if arg == "cancel" else arg)
            return {}
        ext = extensions.find(arg) if arg else None
        if arg and ext is None:
            raise ValueError(f"No extension called {arg!r}.")
        if body.get("open"):
            # The extension's app pairs itself again, on this computer,
            # through the link it declared.
            if ext is None or not getattr(ext.device, "pair_link", ""):
                raise ValueError("That device's app can't pair itself.")
            try:
                made = pair_itself(session, ext)
            except OSError as exc:
                raise ValueError("Couldn't open the app on this computer: "
                                 f"{exc}") from None
            return {**made, "opened": True}
        made = session.pairing.start(arg)
        if session.lan and session.port:
            session.pairing.announce(session.port)
        return {**made, "addresses": session.addresses(),
                "local_addresses": pairing_local_addresses(session),
                "tunnel_address": managed_tunnel_address(session)}

    if name == "devices":
        # The Devices page: each extension that brings a device, how to
        # connect one, its code if one is out, and its devices; then any
        # paired device no extension claims.
        return devices_page(session, browser)

    if name == "addresses":
        # Where this Flash can be reached from now: a device away from
        # home learns the public address without typing it.
        return {"addresses": session.addresses(),
                "tunnel_address": managed_tunnel_address(session)}

    if name == "location":
        # A watch with "Let Flash see my location" on tells where it
        # is; turned off, it sends "off" and the place is forgotten.
        from . import location

        if arg == "off":
            location.forget()
            return {"location": None}
        return {"location": location.save(
            body.get("lat"), body.get("lon"), body.get("accuracy"))}

    if name in HEALTH_COMMANDS:
        return _health_command(session, name, body, browser, for_extension)

    if name == "device":
        # The watch's battery, sent when Flash is opened on it.
        from . import devices

        return {"device": devices.save_watch(
            body.get("battery"), body.get("charging"),
            str(body.get("watch") or ""))}

    if name == "device-desk":
        # The device on the user's desk: voice mode here talks through it.
        if not session.access.set_desk(arg, bool(body.get("on", True))):
            raise ValueError("That device is not signed in any more.")
        session.hub.publish({"type": "browsers"})
        return {}

    if name == "device-shared":
        # On a Flash shared by a team: a device everyone in the place uses,
        # or its owner's own, which acts as the owner whoever talks to it.
        if people.current() not in (None, people.OWNER):
            raise ValueError("Only the owner of this Flash says that.")
        if not session.access.set_shared(arg, bool(body.get("on", True))):
            raise ValueError("That device is not signed in any more.")
        session.hub.publish({"type": "browsers"})
        return {}

    if name == "device-rename":
        if not session.access.rename(arg, str(body.get("to") or "")):
            raise ValueError("That device is not signed in any more.")
        session.hub.publish({"type": "browsers"})
        return {}

    if name == "notifications":
        # What was worth telling the user since note ARG: for a device
        # that asks now and then instead of keeping a page open.
        try:
            since = int(arg or 0)
        except ValueError:
            since = 0
        return session.hub.notes_after(since)

    if name == "chat-view":
        # One chat, log and all: what a small screen asks for instead
        # of every chat at once. Each entry keeps only what a small
        # screen shows (no tool output, no pictures), so a long chat
        # stays small: a watch asks for it again every second or two.
        return {"chat": small_view(session.chat(chat_id).summary())}

    if name == "chats-brief":
        # The newest chats, each with the last thing said in it: what an
        # app shows the system it is on (its search, its assistant). None
        # that is private, put away or about the user's health.
        return {"chats": chats_brief(session)}

    if name == "browsers":
        return {"browsers": session.access.listing(
            browser, session.hub.owners(), only=_browsers_mine()
        ), "remember": remembering()}

    if name == "web-opens":
        # Settings > General, Flash shortcut: what flash --web opens.
        if arg in ("app", "browser"):
            ai.set_config_var(WEB_OPENS_SETTING, arg)
        return {"opens": "app" if web_opens_app() else "browser",
                "mac": sys.platform == "darwin"}

    if name == "shortcut-window":
        # Settings > General: the Flash shortcut opens Flash as an app of its
        # own, or in the browser.
        if arg in ("app", "browser"):
            ai.set_config_var(WINDOW_SETTING, "1" if arg == "app" else "0")
            from . import launcher

            def remake() -> None:
                try:
                    if launcher.place().exists():
                        launcher.install()
                except Exception:  # noqa: BLE001, S110 -- the setting is saved either way
                    pass
            threading.Thread(target=remake, daemon=True).start()
        return {"window": opens_in_window(), "mac": sys.platform == "darwin"}

    if name == "routing":
        # Settings > Usage: each model's calls, health, the presets, and
        # how the cache, health routing and traces are set.
        from . import routing

        if arg == "clear-activity":
            routing.clear_activity()
        elif arg == "clear-cache":
            routing.clear_cache()
        elif arg == "forget-health":
            routing.forget_health(str(body.get("model") or ""))
        elif arg == "set":
            for key, setting in (("cache", routing.CACHE_SETTING),
                                 ("health", routing.HEALTH_SETTING)):
                if key in body:
                    ai.set_config_var(setting, "1" if body[key] else "0")
            if "trace" in body:
                ai.set_config_var(routing.TRACE_SETTING,
                                  str(body["trace"] or "").strip()[:500])
        elif arg == "save-preset":
            routing.save_preset(str(body.get("preset") or ""),
                                dict(body.get("value") or {}))
        elif arg == "remove-preset":
            routing.remove_preset(str(body.get("preset") or ""))
        now = time.time()
        return {
            "models": routing.summary(float(body.get("days") or 7)),
            "recent": routing.activity(1, most=40),
            "health": [{"model": m, **h, "resting": float(
                h.get("rest_until") or 0) > now}
                for m, h in sorted(routing.health().items())],
            "presets": routing.presets(),
            "cache": routing.cache_on(),
            "health_on": routing.health_on(),
            "trace": os.getenv(routing.TRACE_SETTING, ""),
            "fastest": routing.fastest(),
        }

    if name == "keep-deleted-usage":
        # No arg: only how it stands, for the switch on the usage tab.
        if arg:
            ai.set_config_var(
                KEEP_USAGE_SETTING, "1" if arg in ("on", "1", "true") else "0",
            )
        return {"keep": keeping_usage()}

    if name == "remember-browsers":
        # On, every browser signed in now is written down at once, so
        # this one is known to the next Flash without opening the link.
        on = arg in ("on", "1", "true")
        ai.set_config_var(REMEMBER_SETTING, "1" if on else "0")
        if on:
            session.access.remember()
        else:
            forget_remembered()
        return {"remember": remembering()}

    if name in ("sign-out", "sign-out-others"):
        mine = _browsers_mine()
        if mine is not None:
            # On a team: the owner's own browsers, and the link, are the
            # owner's to sign out; an admin's, theirs and members'.
            if name == "sign-out-others":
                raise ValueError("Only the owner can sign out every "
                                 "browser.")
            if not session.access.listing(
                    "", set(), only=lambda b: b["id"] == arg and mine(b)):
                raise ValueError("That browser isn't one you can sign out.")
        gone = (
            session.access.sign_out(arg) if name == "sign-out"
            else session.access.sign_out_others(browser)
        )
        session.hub.end(set(gone))
        session.hub.publish({"type": "browsers"})
        if name == "sign-out-others" and session.relink is not None:
            session.relink()
        return {"signed_out": len(gone),
                "you": bool(browser) and _hashed(browser) in gone}

    if name == "remote-speech":
        from . import vault

        if not people.is_admin():
            raise ValueError("Only the owner or an admin can set up speech.")
        try:
            if arg == "share":
                speechworker.share(True, web=True)
            elif arg == "direct":
                address = str(body.get("address") or "")
                if address not in tailnet_addresses() + lan_addresses():
                    raise ValueError(
                        "Choose one of this computer's private addresses."
                    )
                was_sharing = bool(speechworker.share_key())
                speechworker.share(True)
                try:
                    speechdirect.start(address)
                except ValueError:
                    if not was_sharing:
                        speechworker.share(False)
                    raise
            elif arg == "stop-sharing":
                speechworker.share(False)
                speechdirect.stop()
            elif arg == "new-code":
                speechworker.share(True, rotate=True)
            elif arg == "code":
                key = speechworker.share_key()
                if not key:
                    raise ValueError("Start sharing speech first.")
                url = str(body.get("url") or "")
                direct = speechdirect.status()
                pinned = url.strip().rstrip("/") == direct["url"] and bool(url)
                code = remote_speech.encode_code(
                    url, key, direct.get("cert", "") if pinned else "")
                if not pinned:
                    # An explicit choice of an existing HTTPS address.
                    speechworker.share(True, web=True)
                return {"code": code}
            elif arg == "prepare":
                if voice.web_missing():
                    raise ValueError(
                        "Install the local voice packages below first."
                    )
                session.set_up_voice(local=True)
            elif arg in ("connect", "test"):
                if body.get("trusted") is not True:
                    raise ValueError(
                        "Confirm that you trust this speech server."
                    )
                ready = remote_speech.configure(
                    str(body.get("code") or ""), body.get("stt") is True,
                    body.get("tts") is True, test=arg == "test")
                if arg == "test":
                    return ready
                session.hub.publish({"type": "status"})
            elif arg in (
                "add-fallback",
                "add-local",
                "move-fallback",
                "remove-fallback",
            ):
                if arg == "add-fallback" and body.get("trusted") is not True:
                    raise ValueError(
                        "Confirm that you trust this speech server."
                    )
                remote_speech.change_fallbacks(
                    arg, code=str(body.get("code") or ""),
                    stt=body.get("stt") is True, tts=body.get("tts") is True,
                    index=body.get("index"), direction=body.get("direction"))
                session.hub.publish({"type": "status"})
            elif arg == "disconnect":
                remote_speech.disconnect()
                session.hub.publish({"type": "status"})
            elif arg:
                raise ValueError("Unknown remote speech action.")
            ready = speechworker.readiness()
            # Only suggest HTTPS addresses. The client validates the actual
            # TLS route and key before it sends speech.
            choices = [url for url in own_addresses()
                       if url.startswith("https://")]
            for host in tailnet_names():
                if (
                    host.endswith(".ts.net")
                    and "https://" + host not in choices
                ):
                    choices.append("https://" + host)
            direct = speechdirect.status()
            ips = [{"address": ip, "label": "Tailscale"} for ip in
                   tailnet_addresses() if speechdirect.private_ip(ip)]
            ips += [{"address": ip, "label": "Local network"} for ip in
                    lan_addresses() if speechdirect.private_ip(ip)
                    and ip != "127.0.0.1" and not any(
                        item["address"] == ip for item in ips)]
            return {"sharing": bool(speechworker.share_key()),
                    "private_addresses": ips,
                    "direct_url": direct["url"],
                    "direct_error": direct.get("error", ""),
                    "local_stt": ready["stt"], "local_tts": ready["tts"],
                    "preparing": bool(session.voice_setup),
                    "missing": voice.web_missing(),
                    "install": voice.install_hint(),
                    "addresses": choices,
                    "url": os.environ.get("FLASH_REMOTE_SPEECH_URL", ""),
                    "fallbacks": remote_speech.fallbacks(),
                    **_remote_speech_options()}
        except vault.VaultError:
            raise ValueError("Flash could not store the speech connection "
                             "securely. Check its vault.") from None

    if name == "voice-status":
        remote = _remote_speech_options()
        return {
            "missing": voice.web_missing(**_speech_model_options(remote)),
            "ready": _speech_models_present(remote),
            "install": voice.install_hint(),
            # The languages the listening model knows; none when that
            # can't be told (another Flash's, or an extension's).
            **({} if remote["remote_stt"] or voice.hears() is None
               else {"languages": voice.hears()}),
            **remote,
        }

    if name == "voice-setup":
        # The models download once, on a thread; the page follows along
        # through "voice-setup" events.
        if _speech_models_present(_remote_speech_options()):
            return {"ready": True}
        session.set_up_voice()
        return {"ready": False}

    if name == "onyx3":
        if for_extension:
            raise ValueError("Connect Onyx 3 from your signed-in browser.")
        if arg == "connect":
            found = onyx3.connect(
                str(body.get("url") or onyx3.DEFAULT_URL),
                str(body.get("key") or ""),
                trusted=body.get("trusted") is True)
            providers.forget_models()
            providers.refresh_models(onyx3.NAME)
            session.hub.publish({"type": "status"})
            return found
        if arg == "disconnect":
            onyx3.disconnect()
            providers.forget_models()
            session.hub.publish({"type": "status"})
        elif arg == "picture-model":
            onyx3.choose_picture_model(str(body.get("model") or ""))
            session.hub.publish({"type": "status"})
        elif arg not in ("", "check"):
            raise ValueError("Unknown Onyx 3 setting.")
        return onyx3.status(refresh=arg == "check")

    if name == "voice-models":
        return voice_models(session)

    if name == "interrupt-setting":
        # How talking over a reply cuts it off: in voice mode, or on calls.
        how = str(body.get("how") or "")
        if arg not in voice.INTERRUPT_SETTINGS or how not in \
                voice.INTERRUPT_HOWS:
            raise ValueError("pick voice or calls, and word or anything")
        ai.set_config_var(voice.INTERRUPT_SETTINGS[arg][0], how)
        return {"voice_interrupt": voice.interrupt_how("voice"),
                "call_interrupt": voice.interrupt_how("calls")}

    if name == "quick-write":
        # Writing in any app by holding a key (quickwrite.py): on or off,
        # and "tidy" for whether dictated words are tidied first.
        from . import quickwrite

        if arg in ("on", "off"):
            quickwrite.set_enabled(arg == "on", session.quick_write_step)
        elif arg in ("tidy-on", "tidy-off"):
            quickwrite.set_tidy(arg == "tidy-on")
        elif arg:
            raise ValueError("on, off, tidy-on or tidy-off")
        return quickwrite.state()

    if name == "interpreter":
        # The languages it can go between; ARG, words said to a device
        # that hears for itself, for whether they ask for it (or to stop).
        from . import interpreter

        return {"languages": interpreter.choices(),
                **(_interpret_ask(arg, body.get("lang")) if arg else {})}

    if name == "voice-times":
        # How long the last spoken turns took, part by part: a person's
        # own chats only.
        return {**session.times.listed(
            lambda c: c in session.chats and session.visible(
                session.chats[c])), "quick": quicktalk.enabled()}

    if name == "voice-quick":
        if arg not in ("on", "off"):
            raise ValueError("on or off")
        ai.set_config_var(quicktalk.SETTING, "1" if arg == "on" else "0")
        return {"quick": quicktalk.enabled()}

    if name == "voice-along":
        # Talking to Flash while it works (livetalk): off unless wanted.
        if arg not in ("on", "off"):
            raise ValueError("on or off")
        ai.set_config_var(livetalk.SETTING, "1" if arg == "on" else "0")
        return {"voice_along": livetalk.enabled()}

    if name == "voice-disfluency":
        if arg not in humanvoice.DISFLUENCIES:
            raise ValueError("pick off, light or more")
        ai.set_config_var(humanvoice.DISFLUENCY_SETTING, arg)
        return voice_models(session)

    if name == "voice-print-for":
        # What knowing voices is for: who gets what, or only Hey Flash.
        # No arg: only how it stands.
        try:
            from . import voiceprint
        except ImportError:
            if arg:
                raise ValueError("Knowing voices needs Flash's voice extras "
                                 "installed.") from None
            return {"for": "answers", "on": False, "missing": True}
        if arg:
            voiceprint.set_used_for(arg)
        return {"for": voiceprint.used_for(), "on": voiceprint.enabled()}

    if name == "voice-streaming":
        # The model that shows the words as you talk: one not here yet
        # downloads, and is in use once it is in.
        if arg not in {c.name for c in voice.STREAMING_CHOICES}:
            raise ValueError(f"{arg!r} is not a streaming model Flash "
                             "offers")
        needs = voice.streaming_needs(arg)
        if needs:
            raise ValueError(needs)
        if voice.streaming_installed(arg):
            if arg == voice.STREAMING_SAME:
                ai.unset_config_var(voice.STREAMING_SETTING)
            else:
                ai.set_config_var(voice.STREAMING_SETTING, arg)
            return voice_models(session)
        session.fetch_voice_model("streaming", arg)
        return voice_models(session)

    if name == "voice-style":
        if arg not in voice.STYLES:
            raise ValueError(f"{arg!r} is not a voice style")
        ai.set_config_var("VOICE_STYLE", arg)
        return voice_models(session)

    if name == "voice-cancel":
        return {"cancelling": session.cancel_voice_download()}

    if name in ("voice-model", "voice-model-remove"):
        kind = str(body.get("kind") or "")
        if kind not in VOICE_KINDS:
            raise ValueError("pick listening or speaking")
        _, installed, setting, remove = VOICE_KINDS[kind]
        if arg not in {c.name for c in voice.offered(kind)}:
            raise ValueError(f"{arg!r} is not a model Flash offers")
        if name == "voice-model-remove":
            if arg == getattr(voice, setting)():
                raise ValueError("That one is in use. Pick another first.")
            if kind == "listening" and arg == voice.streaming_model():
                raise ValueError("That one shows your words as you talk. "
                                 "Pick another streaming model first.")
            getattr(voice, remove)(arg)
            return voice_models(session)
        if voice.is_kokoro(arg) and not voice.kokoro_ready():
            raise ValueError(voice.KOKORO_HINT)
        if voice.is_phonon(arg) and not voice.phonon_ready():
            raise ValueError(voice.PHONON_HINT)
        if voice.is_moonshine(arg) and not voice.moonshine_ready():
            raise ValueError(voice.MOONSHINE_HINT)
        if voice.is_parakeet(arg) and not voice.parakeet_ready():
            raise ValueError(voice.PARAKEET_HINT)
        if getattr(voice, installed)(arg):
            ai.set_config_var(VOICE_SETTINGS[kind], arg)
            return voice_models(session)
        if arg in (onyx3.LISTEN, onyx3.SPEAK):
            raise ValueError("This Onyx 3 checkpoint is not ready. "
                             "Check the Onyx 3 server.")
        session.fetch_voice_model(kind, arg)
        return voice_models(session)

    if name == "tunnel":
        if arg == "off":
            session.tunnel.stop()
        elif arg:
            if not session.port:
                raise ValueError("This Flash cannot open a tunnel.")
            try:
                session.tunnel.start(arg, session.port,
                                     check=reaches(session))
            except tunnel.TunnelError as exc:
                raise ValueError(str(exc)) from None
            _warn_public(session)
        session.hub.publish({"type": "status"})
        return tunnel_info(session)

    if name == "browser-link":
        # A paired phone opens Flash in its browser at the address it
        # already reaches Flash at, with no tunnel: the page's token, for
        # the owner's own devices only (members never get it).
        if people.enabled() and people.current() not in (None,
                                                         people.OWNER):
            raise ValueError("Only the owner's own devices open Flash that "
                             "way. Sign in with your name and password.")
        return {"token": session.access.token}

    if name == "public-address":
        # The owner's own tunnel or forwarded port: Flash answers to it,
        # and devices learn it as a way to reach this computer.
        if arg.strip().lower() in ("off", "none"):
            ai.unset_config_var(OWN_ADDRESS_SETTING)
        elif arg.strip():
            kept = [own_address(part) for part in arg.split(",")]
            kept = list(dict.fromkeys(url for url in kept if url))
            ai.set_config_var(OWN_ADDRESS_SETTING, ",".join(kept))
        session.hub.publish({"type": "status"})
        return {"own": own_addresses(), "addresses": session.addresses()}

    if name == "lan":
        if session.switch_lan is None:
            raise ValueError("This Flash cannot reopen its server.")
        on = arg in ("on", "1", "true")
        if on == session.lan:
            return {"lan": on, "switching": False}
        session.switch_lan(on)
        return {"lan": on, "switching": True}

    if name == "backgrounds":
        listed = [scene_data(n) for n in background.names()]
        return {
            "current": ai.Config.background or "",
            "scenes": [scene for scene in listed if scene],
        }

    if name == "background-scene":
        return {"scene": scene_data(ai.Config.background or "")}

    if name == "background":
        if arg.lower() in ("", "off", "none"):
            ai.unset_config_var("BACKGROUND")
            session.hub.publish({"type": "status"})
            return {"background": "", "scene": None}
        scene = scene_data(arg)
        if scene is None:
            raise ValueError(f"No background called {arg!r}.")
        # The same setting /background writes, so the terminal and the
        # page show the same scene.
        ai.set_config_var("BACKGROUND", scene["name"])
        session.hub.publish({"type": "status"})
        return {"background": scene["name"], "scene": scene}

    if name in ("connectors", "connector-add", "connector-edit",
                "connector-remove", "connector-import",
                "connector-switch", "connector-reload",
                "connector-access"):
        return _connector_command(name, arg, body)

    if name == "bg-stop":
        return {"stopped": session.stop_background(arg or "all")}

    if name == "wait-cancel":
        try:
            wait = waits.cancel(arg)
        except waits.WaitError as exc:
            raise ValueError(str(exc)) from None
        session.wait_changed(wait)
        return {"wait": wait.card()}

    if name == "retry-shifts-setting":
        # Whether a spark whose model failed tries again each shift.
        on = arg in ("on", "1", "true")
        ai.set_config_var(sparks.RETRY_SETTING, "1" if on else "0")
        session.hub.publish({"type": "status"})
        return {"on": on}

    if name == "events-setting":
        if arg in ("on", "off"):
            triggers.set_enabled(arg == "on")
            session.hub.publish({"type": "status"})
        return {"on": triggers.enabled(), "kinds": triggers.kinds()}

    if name == "computer-setting":
        # "on" or "off" for all of it, or "on music", "off imessage" for
        # one thing it can do.
        said, _, kind = arg.partition(" ")
        on = said in ("on", "1", "true")
        if kind:
            if kind not in computer.kinds():
                raise ValueError(f"{kind} is not something Flash can do here.")
            ai.set_config_var(computer.OFF_SETTING,
                              computer.off_after(kind, on))
        else:
            ai.set_config_var(computer.SETTING, "1" if on else "0")
            if not on:
                # Computer Use goes with it: it needs this on.
                computeruse.end()
        session.hub.publish({"type": "status"})
        return {"computer": computer.enabled(), **_computer_kinds(),
                **_computer_use()}

    if name == "computer-use-stop":
        computeruse.taken_back()
        return {}

    if name == "computer-use-setting":
        computeruse.set_enabled(arg in ("on", "1", "true"))
        session.hub.publish({"type": "status"})
        return _computer_use()

    if name == "page-prefs":
        # The page's look and the like, kept by Flash so every page and
        # the terminal share them: "set" with a key and value, or read.
        if arg == "set":
            try:
                prefs = page_prefs.put(str(body.get("key") or ""),
                                       body.get("value"))
            except page_prefs.PrefError as exc:
                raise ValueError(str(exc)) from None
            session.hub.publish({"type": "status"})
            return {"page_prefs": prefs}
        return {"page_prefs": page_prefs.read()}

    if name == "keep-awake-setting":
        # Keep the Mac awake while Flash serves, for the watch and calls.
        from . import awake

        awake.set_setting(arg in ("on", "1", "true"))
        session.hub.publish({"type": "status"})
        return awake.state()

    if name in ("sandbox-backend", "sandbox-image"):
        # Which sandbox: the system's own, or a Docker container, and
        # the image that one runs.
        from . import sandbox

        try:
            if name == "sandbox-backend":
                sandbox.set_backend(arg)
            else:
                sandbox.set_image(arg)
        except sandbox.SandboxError as exc:
            raise ValueError(str(exc)) from None
        session.hub.publish({"type": "status"})
        return _sandbox()

    if name in ("sandbox-setting", "sandbox-auto-setting"):
        # Every command in the sandbox; and, in Ask first, sandboxed ones
        # without asking.
        from . import sandbox

        sandbox.set_setting(
            sandbox.SETTING if name == "sandbox-setting"
            else sandbox.AUTO_ALLOW_SETTING, arg in ("on", "1", "true"))
        session.hub.publish({"type": "status"})
        return _sandbox()

    if name == "computer-use-human":
        # The mouse along curves at a hand's speed, keys in a typist's rhythm.
        computeruse.set_human(arg in ("on", "1", "true"))
        session.hub.publish({"type": "status"})
        return _computer_use()

    if name == "computer-use-fast":
        # Fast mode: several actions a step, buttons clicked by name.
        computeruse.set_fast(arg in ("on", "1", "true"))
        session.hub.publish({"type": "status"})
        return _computer_use()

    if name == "computer-use-locked":
        # Keep working when locked: the screen kept from locking by
        # itself while Flash has it.
        computeruse.set_when_locked(arg in ("on", "1", "true"))
        session.hub.publish({"type": "status"})
        return _computer_use()

    if name == "computer-use-mouse":
        # Whether moving the mouse takes the computer back.
        computeruse.set_mouse_stops(arg in ("on", "1", "true"))
        session.hub.publish({"type": "status"})
        return _computer_use()

    if name == "computer-use-apps":
        # The only apps Computer Use may control, and the apps it keeps
        # out of, with the shared file's apps beside them.
        return agentguard.lists()

    if name == "computer-use-apps-set":
        # Either list, as the user wrote it: both only ever keep Computer
        # Use out of more.
        return agentguard.set_lists(body.get("only"), body.get("never"))
    if name == "sign-in-sources":
        # Where Flash may read a login from to sign in to a site, each
        # off until the user turns it on.
        return signin.status()
    if name == "sign-in-set":
        try:
            return signin.set_source(str(body.get("source") or ""),
                                     body.get("on") is True)
        except signin.SignInError as exc:
            raise ValueError(str(exc)) from exc

    if name == "incoming-calls-setting":
        # Whether sparks may call the user at all.
        on = arg in ("on", "1", "true")
        ai.set_config_var(teamchat.CALLS_SETTING, "1" if on else "0")
        session.hub.publish({"type": "status"})
        return {"spark_calls": on}

    if name == "brief-teams-setting":
        # Whether each team's lead posts a morning brief in its chat.
        on = arg in ("on", "1", "true")
        ai.set_config_var(teambrief.SETTING, "1" if on else "0")
        session.hub.publish({"type": "status"})
        return {"team_brief": on}

    if name == "quick-react-setting":
        # The emoji a double tap on a team chat message reacts with; no
        # arg: only what it is, for Settings.
        if arg:
            try:
                teamchat.set_quick_react(arg)
            except teamchat.TeamChatError as exc:
                raise ValueError(str(exc)) from None
            session.hub.publish({"type": "status"})
        return {"emoji": teamchat.quick_react()}

    if name == "titles-setting":
        on = arg in ("on", "1", "true")
        ai.set_config_var(titles.SETTING, "1" if on else "0")
        session.hub.publish({"type": "status"})
        return {"model_titles": on}

    if name == "visuals-setting":
        level = "less" if arg == "less" else "more"
        ai.set_config_var(visuals.SETTING, level)
        session.hub.publish({"type": "status"})
        return {"visuals": level}

    if name == "compact-setting":
        if arg.startswith("amount"):
            # How much each compaction takes, in percent of the history.
            try:
                amount = max(0, min(ai.COMPACT_MOST, int(arg.split()[-1])))
            except ValueError:
                raise ValueError("The amount is a percent, 0 to "
                                 f"{ai.COMPACT_MOST}.") from None
            ai.set_config_var("COMPACT_AMOUNT", str(amount))
            session.hub.publish({"type": "status"})
            return {"compact_amount": amount}
        on = arg in ("on", "1", "true")
        ai.set_config_var("AUTO_COMPACT", "1" if on else "0")
        session.hub.publish({"type": "status"})
        return {"compact": on}

    if name == "auto":
        # "toggle" goes round the modes there are; "on" and "off" are
        # autonomous or not, and "ask", "auto" and "ultra" say which.
        ai.set_mode(ai.next_mode() if arg in ("", "toggle") else
                    {"1": "auto", "true": "auto", "0": "ask",
                     "false": "ask"}.get(arg, arg))
        session.hub.publish({"type": "status"})
        return {"auto": bool(ai.Config.no_command_confirmation),
                "mode": ai.mode()}

    if name == "ultra-setting":
        ai.allow_ultra(arg in ("on", "1", "true"))
        session.hub.publish({"type": "status"})
        return {"ultra_allowed": bool(ai.Config.ultra_allowed),
                "auto": bool(ai.Config.no_command_confirmation),
                "mode": ai.mode()}

    if name == "system-one-reviews":
        return {"reviews": list(reversed(systemone.reviews()[-30:]))}

    if name == "system-one-rate":
        try:
            rated = systemone.rate_review(
                arg, str(body.get("rating") or ""),
                str(body.get("why") or ""), str(body.get("reason") or ""))
        except systemone.SystemOneError as exc:
            raise ValueError(str(exc)) from None
        return {"review": rated}

    if name == "system-one":
        # No arg: only what it is, for Settings. "models" scans the
        # server for System One models too, for the model menu. "on"
        # checks the server first, and "model" picks which model
        # answers, None switching it off.
        if arg in ("", "models"):
            return system_one_state(ai, models=arg == "models")
        try:
            if arg in ("on", "1", "true"):
                systemone.turn_on(ai.Config.host)
            elif arg in ("off", "0", "false"):
                systemone.set_enabled(False)
            elif arg == "model":
                systemone.choose(
                    ai.Config.host, str(body.get("model") or ""),
                )
            else:
                raise ValueError(f"Unknown System One setting {arg!r}.")
        except systemone.SystemOneError as exc:
            raise ValueError(str(exc)) from None
        ai.Config.refresh()
        session.hub.publish({"type": "status"})
        return system_one_state(ai)

    if name == "model":
        if arg:
            ai.set_config_var("MODEL", arg)
            session.hub.publish({"type": "status"})
        if body.get("source") == "extensions":
            # The extensions' and the Mac's own, at once, without waiting
            # on the host: the menu shows these while the host is asked.
            return {"model": modelaccounts.shown(ai.Config.model or ""),
                    "models": _provider_models_only(), "partial": True,
                    "loading": providers.loading(),
                    "notes": providers.notes(),
                    "problems": providers.problems(),
                    "accounts": providers.accounts(),
                    "favorites": _favorites(ai.Config.host)}
        models = list_models(ai)
        from . import hardware

        # A host that doesn't answer in time still leaves the extensions'
        # and the Mac's own models to pick from: only its own are missing.
        shown = models if models is not None else _provider_models_only()
        return {"model": modelaccounts.shown(ai.Config.model or ""),
                "models": shown,
                # The ones that would not run quickly here, and why.
                "fits": {m: hardware.fit(MODEL_SIZES.get(m, 0))
                         for m in shown
                         if hardware.fit(MODEL_SIZES.get(m, 0)) in (
                             hardware.TIGHT, hardware.TOO_BIG)},
                "machine": hardware.machine().describe(),
                "reachable": models is not None,
                # Extensions still being asked: shown as loading, and the
                # menu asks again until they answer.
                "loading": providers.loading(),
                # Beside a model: the system it only runs on (Apple's, on
                # macOS) and, when it can't answer here, why.
                "notes": providers.notes(),
                # Why a provider listed nothing, when it failed to.
                "problems": providers.problems(),
                # Providers that are accounts of one service, for the
                # pickers' account badge (providers.accounts()).
                "accounts": providers.accounts(),
                "favorites": _favorites(ai.Config.host),
                **_spark_default(models)}

    if name == "model-pin":
        if body.get("on") is False:
            # Pinned by a name that says no account, perhaps: whichever
            # one shows as this model goes.
            for kept in workspace.favorite_models(ai.Config.host):
                if modelaccounts.same(kept, arg):
                    workspace.pin_model(ai.Config.host, kept, False)
        workspace.pin_model(
            ai.Config.host, arg, body.get("on") is not False,
        )
        return {"favorites": _favorites(ai.Config.host)}

    if name == "model-account":
        # The account a service's models run on unless a name says
        # another: ARG is the service, "account" the one to make the
        # default ("" for none). No ARG: only how it stands.
        if arg:
            try:
                modelaccounts.set_default(arg, str(body.get("account") or ""))
            except ValueError as exc:
                raise ValueError(str(exc)) from None
            ai.forget_model_facts()
            session.hub.publish({"type": "status"})
            session.hub.publish({"type": "sparks"})
            session.hub.publish({"type": "chats"})
        # With each, what is set up on a model its default account does
        # not have.
        return {"groups": [{**g, "missing": modelaccounts.missing(g["group"])
                            if g["default"] and g["here"] else []}
                           for g in modelaccounts.groups()],
                "accounts": providers.accounts()}

    if name == "hosts":
        return {"hosts": workspace.hosts_with_health(ai.Config.host),
                "current": workspace.listed_url(ai.Config.host)}

    if name == "loader":
        found = loaders.find(arg)
        if found is None:
            raise ValueError(f"No loader is called {arg!r}.")
        ai.set_config_var(loaders.SETTING, found.id)
        session.hub.publish({"type": "status"})
        return {"loader": found.id}

    if name == "loader-tasks":
        on = arg.lower() in ("on", "1", "true")
        ai.set_config_var(loaders.TASKS_SETTING, "1" if on else "0")
        session.hub.publish({"type": "status"})
        return {"loader_tasks": on}

    if name == "ext-status":
        return {"status": [{"name": n, "text": t,
                            "when_model": ext_ui.status_model(n)}
                           for n, t in ext_ui.status_lines()]}

    if name == "ext-button":
        # An extension's button: what it does with TEXT, the reply or
        # the box it was pressed on.
        # From a 3D model's bar: the model's file, by the id the page
        # has for it.
        file = ""
        if body.get("file"):
            kept = workspace.kept_file(str(body["file"]))
            if kept is None:
                raise ValueError("That model is not here any more.")
            file = str(kept[0])
        return ext_ui.pressed(
            str(body.get("extension") or ""), arg,
            str(body.get("text") or ""), chat_id, file,
            str(body.get("choice") or ""),
        )

    if name == "think-auto":
        on = arg.lower() in ("on", "1", "true")
        ai.set_config_var("THINK_AUTO", "1" if on else "0")
        session.hub.publish({"type": "status"})
        return {"think_auto": on}

    if name == "loader-morph":
        on = arg.lower() in ("on", "1", "true")
        ai.set_config_var(loaders.MORPH_SETTING, "1" if on else "0")
        session.hub.publish({"type": "status"})
        return {"loader_morph": on}

    if name == "loader-seasonal":
        on = arg.lower() in ("on", "1", "true")
        ai.set_config_var(loaders.SEASONAL_SETTING, "1" if on else "0")
        session.hub.publish({"type": "status"})
        return {"loader_seasonal": on}

    if name == "host":
        url = workspace.normalize_host(arg)
        ai.set_config_var("OLLAMA_HOST", url)
        ai.forget_model_facts()
        session.hub.publish({"type": "status"})
        # The quick check first: a host that is down has no models to
        # list, and asking would only make the switch wait.
        state = workspace.host_state(url)
        up = state == "up"
        return {"host": url, "host_url": workspace.listed_url(url),
                "models": (list_models(ai) or []) if up else [], "up": up,
                "refused": state == "refused",
                "favorites": workspace.favorite_models(url)}

    if name == "host-add":
        # The key, if the server asks for one, comes in the body rather
        # than the address, and is never sent back.
        added = workspace.add_host(
            str(body.get("label") or ""), arg, str(body.get("key") or ""),
        )
        state = workspace.host_state(added["url"])
        return {**added, "up": state == "up", "refused": state == "refused"}

    if name == "host-remove":
        if workspace.host_key(arg) == workspace.host_key(ai.Config.host):
            raise ValueError(
                "That host is in use. Switch to another one first."
            )
        return {"removed": workspace.remove_host(arg)}

    if name in ("project-new", "project-update"):
        _folders_theirs([arg if name == "project-new" else body.get("path"),
                         *(body.get("folders") or [])])
    if name == "project-new":
        made = workspace.create_project(
            str(body.get("label") or ""), arg,
            str(body.get("instructions") or ""),
            body.get("folders") or [],
            owner=_maker(),
        )
        session.hub.publish({"type": "projects"})
        return asdict(made)

    if name in ("project-update", "project-delete", "project-share",
                "project-merge"):
        # On a Flash shared by a team: a project there is for this person,
        # theirs to change, or a shared one an admin may change.
        found = _project(arg)
        if found is None:
            raise ValueError(f"There is no project {arg!r}.")
        mine = (found.owner or people.OWNER) == (
            people.current() or people.OWNER)
        if not mine and not (found.shared and people.is_admin()):
            raise ValueError("Only the person who made that project can "
                             "change it.")
        if name == "project-merge":
            return merge_projects(session, found,
                                  str(body.get("into") or ""),
                                  preview=arg_on(body.get("preview")))
        if name == "project-share":
            if not mine:
                raise ValueError("Only the person who made that project "
                                 "can share it.")
            shared = arg_on(body.get("shared"))
            updated = workspace.update_project(arg, shared=shared)
            session.hub.publish({"type": "projects"})
            return asdict(updated)

    if name == "project-update":
        changes: dict = {
            key: str(body[key]) for key in ("path", "instructions")
            if key in body
        }
        # "name" is the command's own name in the body, so the page sends
        # the project's new name as "label".
        if "label" in body:
            changes["name"] = str(body["label"])
        if "folders" in body:
            changes["folders"] = body["folders"] or []
        updated = workspace.update_project(arg, **changes)
        session.hub.publish({"type": "projects"})
        return asdict(updated)

    if name == "project-delete":
        workspace.delete_project(arg)
        # Its chats stay, out of it, and in any other project they are in,
        # whoever's they are.
        with people.acting(None):
            for chat in list(session.chats.values()):
                if arg in chat.projects():
                    set_chat_projects(session, chat, [
                        p for p in chat.projects()
                        if p != arg and workspace.project(p) is not None])
        # What it remembered goes with it.
        with contextlib.suppress(ValueError):
            memory.project_path(arg).unlink(missing_ok=True)
        session.hub.publish({"type": "projects"})
        return {}

    if name == "dirs" and rules_of_access.restricted():
        return {"dirs": _their_folders(arg)}
    if name == "mkdir" and rules_of_access.restricted():
        _folders_theirs([str(Path(os.path.expanduser(arg)).parent)], True)
    if name == "dirs":
        return {"dirs": workspace.folder_suggestions(arg)}

    if name == "mkdir":
        return {"path": workspace.make_folder(arg)}

    if name == "design-save":
        saved = design.save(
            arg, list(body.get("edits") or []), dict(body.get("vars") or {}),
        )
        if chat_id in session.chats and saved["path"]:
            # Told to the model with the chat's next message.
            listed = session.edited.setdefault(chat_id, [])
            if saved["path"] not in listed:
                listed.append(saved["path"])
        return saved

    if name == "document-save":
        kept = workspace.kept_file(arg)
        try:
            before = kept[0].read_text(encoding="utf-8") if kept else ""
        except (OSError, UnicodeDecodeError):
            before = ""
        text = str(body.get("text") or "")
        saved = workspace.save_document(arg, text)
        where = saved["path"] or arg
        if chat_id not in session.chats:
            return saved
        if saved["path"] and not body.get("quiet"):
            # Flash reads what changed, now, and does what was left for it.
            session.document_saved(
                session.chat(chat_id), saved["path"], before, text,
            )
        else:
            # Told to the model with the chat's next message.
            listed = session.edited.setdefault(chat_id, [])
            if where not in listed:
                listed.append(where)
        return saved

    if name == "inbox":
        from . import inbox

        return {"items": inbox.items()}

    if name in ("inbox-yes", "inbox-no"):
        from . import inbox

        said = inbox.answer(arg, name == "inbox-yes",
                            str(body.get("why") or ""))
        session.hub.publish({"type": "sparks"})
        return {"said": said, "items": inbox.items()}

    if name == "inbox-add":
        # From an extension's page (Flash.inbox): a note or a question
        from . import inbox

        item = body.get("item") if isinstance(body.get("item"), dict) else {}
        try:
            got = inbox.notify(str(item.get("from") or item.get("label")
                                   or "Extension"),
                               str(item.get("title") or ""),
                               str(item.get("body") or ""),
                               id=str(item.get("id") or ""),
                               url=str(item.get("url") or ""),
                               ask=bool(item.get("ask")),
                               detail=str(item.get("detail") or ""),
                               colour=str(item.get("colour")
                                          or item.get("color") or ""))
        except ValueError as exc:
            return {"error": str(exc)}
        session.hub.publish({"type": "sparks"})
        return {"id": got}

    if name == "inbox-answer":
        # From an extension's page: the user's answer to one it asked, or null
        # while it waits
        from . import inbox

        return {"answer": inbox.answer_of(str(body.get("from") or ""), arg)}

    if name == "inbox-seen":
        from . import inbox

        if arg == "all":
            inbox.seen_all()
        else:
            inbox.seen(arg)
        return {"items": inbox.items()}

    if name == "setup-status":
        # The first run's checklist: what is set up already, so it only asks
        # for the rest.
        from . import calendars, mail

        kept = " \n".join(memory.list_memory()).lower()
        return {
            "model": bool(ai.Config.model),
            "you": "the user's name is" in kept or "name:" in kept,
            "mail": mail.configured(),
            "calendar": calendars.google_connected() or bool(calendars.feeds())
            or calendars.apple_connected(),
            "files": "documents are in" in kept or "files are in" in kept,
            "phone": bool(session.lan or session.tunnel.url),
        }

    if name == "setup-about-me":
        said = []
        who = " ".join(str(body.get("who") or "").split())[:60]
        if who:
            said.append(memory.add_memory(f"The user's name is {who}."))
        how = " ".join(str(body.get("style") or "").split())[:200]
        if how:
            said.append(
                memory.add_memory(f"How the user likes answers: {how}.")
            )
        where = " ".join(str(body.get("folder") or "").split())[:300]
        if where:
            said.append(memory.add_memory("The user's documents are in "
                                          f"{where}."))
        return {"saved": len(said)}

    if name == "setup-engines":
        # Where models can run, for onboarding: whether Ollama answers,
        # and the llama.cpp server, if one is set, with what it serves.
        return {**_engines(ai), "llamacpp_default": llamacpp.DEFAULT_URL}

    if name == "llamacpp-connect":
        # A llama.cpp server, from onboarding: checked, kept, and its
        # model picked, so chats run on it.
        where = llamacpp.clean_url(body.get("url") or llamacpp.DEFAULT_URL)
        if not where:
            raise ValueError("That is not a web address. llama-server's "
                             "looks like http://127.0.0.1:8080.")
        listed = llamacpp.models(where, timeout=6)
        if listed is None:
            raise ValueError(
                f"Nothing answered at {where}. Start llama-server there "
                "(llama-server -m model.gguf --jinja), then connect again.")
        ai.set_config_var(llamacpp.SETTING, where)
        providers.refresh_models(llamacpp.NAME)
        names = [llamacpp.model_name(m["name"]) for m in listed]
        wanted = str(body.get("model") or "")
        model = ai.Config.model or ""
        if wanted in names:
            model = wanted
        elif model not in names and names:
            model = names[0]
        if names and model != (ai.Config.model or ""):
            ai.set_config_var("MODEL", model)
        session.hub.publish({"type": "status"})
        return {"url": where, "models": names,
                "model": model if model in names else ""}

    if name == "llamacpp-files":
        # The .gguf model files on this computer, for onboarding to run
        # one, and whether llama-server is here to run them.
        return {"program": llamaserver.program(),
                "files": llamaserver.model_files(),
                "folders": [str(p) for p in llamaserver.folders()],
                "running": llamaserver.running()}

    if name == "llamacpp-run":
        # A model file, served by a llama-server Flash starts, and picked,
        # so chats run on it. Kept, so the next start of Flash serves it.
        try:
            started = llamaserver.start(body.get("path"))
        except llamaserver.ServerError as exc:
            raise ValueError(str(exc)) from None
        listed = llamacpp.models(started["url"], timeout=6) or []
        ai.set_config_var(llamacpp.SETTING, started["url"])
        ai.set_config_var(llamaserver.FILE_SETTING, started["file"])
        providers.refresh_models(llamacpp.NAME)
        names = [llamacpp.model_name(m["name"]) for m in listed]
        model = names[0] if names else ""
        if model and model != (ai.Config.model or ""):
            ai.set_config_var("MODEL", model)
        session.hub.publish({"type": "status"})
        return {"url": started["url"], "file": started["file"],
                "models": names, "model": model}

    if name == "llamacpp-forget":
        # Back to Ollama alone: a model on the server is no longer picked,
        # and a server Flash started is stopped.
        if llamaserver.running():
            llamaserver.stop()
        ai.set_config_var(llamaserver.FILE_SETTING, "")
        ai.set_config_var(llamacpp.SETTING, "")
        if (ai.Config.model or "").startswith(llamacpp.PREFIX):
            ai.set_config_var("MODEL", "")
        providers.forget_models()
        session.hub.publish({"type": "status"})
        return {"url": "", "model": ai.Config.model or ""}

    if name == "dev-info":
        # The Developer tab: what Flash runs on, where it keeps things,
        # where its models run, and its last few model calls.
        import platform

        from . import routing

        # Not "calls": that is the phone calls module, here as everywhere
        # else in this function.
        recent = [
            {key: entry[key] for key in (
                "at", "model", "ok", "ms", "ttft_ms", "tok_s", "error")
             if key in entry}
            for entry in routing.activity(days=1, most=12)
        ]
        return {
            "version": __version__,
            "python": platform.python_version(),
            "platform": platform.platform(terse=True),
            "flash_dir": str(paths.FLASH_DIR),
            "env_file": paths.ENV_PATH,
            "calls": recent,
            **_engines(ai),
        }

    if name == "chat-json":
        # Developer mode's copy key: the chat's own file, as it is kept.
        # One that has a message but no file yet is kept first.
        if chat_id in session.chats \
                and not workspace.chat_saved(chat_id):
            session.save(session.chat(chat_id))
        kept = workspace.chat_file_text(chat_id)
        if kept is None:
            raise ValueError("This chat has no file yet. It gets one "
                             "with its first message.")
        return {"name": kept[0], "text": kept[1]}

    if name == "history":
        return {"turns": checkpoint.history()}

    if name == "undo_to":
        try:
            index = int(body.get("index"))
        except (TypeError, ValueError):
            raise ValueError("Say which point to go back to.") from None
        message = checkpoint.undo_to(index)
        if chat_id in session.chats:
            session.emit(session.chat(chat_id),
                         {"type": "note", "text": message})
        return {"message": message, "turns": checkpoint.history()}

    if name == "undo":
        message = checkpoint.undo()
        if chat_id in session.chats:
            session.emit(session.chat(chat_id), {
                "type": "note", "text": message,
            })
        return {"message": message}

    if name == "showcase":
        return showcase.totals()

    if name == "usage":
        return usage([c for c in session.chats.values()
                      if session.visible(c)])

    # Memory commands with "project" in the body work on that project's
    # memory instead of the user's.
    if name.startswith("memory") and body.get("project") and \
            _project(str(body["project"])) is None:
        raise ValueError("There is no such project.")
    kept_in = memory.project_path(str(body["project"])) \
        if name.startswith("memory") and body.get("project") else None

    if name == "memory":
        return {
            "entries": memory.list_memory(kept_in),
            "prompt": memory.IMPORT_PROMPT,
            "path": str(kept_in or memory._file(None)),
        }

    if name == "profile":
        from . import usermodel

        return {"text": usermodel.text(), "on": usermodel.enabled(),
                "age": usermodel.age(), "path": str(usermodel.path()),
                "sections": [[k, h] for k, h, _ in usermodel.SECTIONS]
                + [list(usermodel.NOTES)],
                "parsed": usermodel.load()}

    if name == "profile-save":
        from . import usermodel

        sections = usermodel.save_text(str(body.get("text") or ""))
        learning.refresh()
        return {"text": usermodel.text(), "parsed": sections,
                "age": usermodel.age()}

    if name == "profile-auto":
        from . import usermodel

        usermodel.set_enabled(bool(body.get("on")))
        return {"on": usermodel.enabled()}

    if name in ("dreams", "dreams-on", "dreams-at", "dreams-save",
                "dreams-forget", "dreams-now"):
        # Dreams: what Flash learns overnight from ratings and
        # corrections, without retraining (flash/dreams.py).
        from . import dreams

        if name == "dreams-on":
            dreams.set_enabled(bool(body.get("on")))
        elif name == "dreams-at":
            try:
                dreams.set_dream_at(str(body.get("at") or ""))
            except ValueError as exc:
                raise ValueError(f"Say a time of day: {exc}.") from None
        elif name == "dreams-save":
            lines = body.get("lessons")
            if isinstance(lines, str):
                lines = lines.splitlines()
            dreams.save_lessons(str(line) for line in lines or [])
        elif name == "dreams-forget":
            dreams.forget()
        elif name == "dreams-now":
            if not dreams.enabled():
                raise ValueError("Turn dreams on first.")
            if not dreams.running():
                threading.Thread(target=dreams.dream, daemon=True).start()
            # Under way, though the thread may not have said so yet: the
            # page asks again until it is done.
            return {**dreams.status(), "running": True}
        return dreams.status()

    if name.startswith("recall-"):
        return _recall_command(name, body)

    if name == "memory-preview":
        known = {e.lower() for e in memory.list_memory()}
        facts = memory.parse_import(str(body.get("text") or ""))
        return {
            "new": [f for f in facts if f.lower() not in known],
            "known": sum(f.lower() in known for f in facts),
        }

    if name == "memory-import":
        added, skipped = memory.import_memory(str(body.get("text") or ""))
        # Memory rides in the system prompt, which is kept as it was
        # when the server started until something asks for it again.
        learning.refresh()
        return {"added": added, "skipped": skipped,
                "entries": memory.list_memory()}

    if name in ("bringover-scan", "bringover-browse", "bringover-preview",
                "bringover"):
        return _bringover_command(session, name, body)

    if name in ("memory-add", "memory-edit"):
        # One line each: the file holds one fact per line.
        text = " ".join(str(body.get("text") or "").split())
        try:
            if name == "memory-add":
                if not text:
                    raise ValueError("Nothing to remember.")
                memory.add_memory(text, kept_in)
            else:
                memory.edit_memory(int(arg), text, kept_in)
        except IndexError as exc:
            raise ValueError(str(exc)) from None
        learning.refresh()
        return {"entries": memory.list_memory(kept_in), "text": text}

    if name == "progress-email":
        return {"progress_email": _progress_email(ai, body)}

    if name.startswith("email"):
        return _email_command(name, body)

    if name == "memory-forget":
        try:
            memory.forget_memory(int(arg), kept_in)
        except IndexError as exc:
            raise ValueError(str(exc)) from None
        learning.refresh()
        return {"entries": memory.list_memory(kept_in)}

    if name == "context":
        return context_use(ai, session.chat(chat_id))

    raise ValueError(f"unknown command {name!r}")


def _bringover_source(body: dict) -> tuple[str, str]:
    """Where what to bring over is: a path on this computer, a file the
    page or phone uploaded, or pasted text. (path, text)."""

    text = str(body.get("text") or "")
    if text.strip():
        return "", text
    upload = str(body.get("file") or "")
    if upload:
        kept = workspace.upload_path(upload)
        if kept is None:
            raise ValueError("That upload is not here any more. Pick the "
                             "file again.")
        return str(kept), ""
    path = str(body.get("path") or "").strip()
    if not path:
        raise ValueError("Pick a file or folder to bring over.")
    return path, ""


def _bringover_browse(path: str = "") -> dict:
    """Directory listing for the owner's import picker. No file contents."""
    folder = Path(path).expanduser() if path else Path.home()
    if not folder.is_dir():
        raise ValueError("That folder is not available.")
    folder = folder.resolve()
    suffixes = {".zip", ".json", ".jsonl", ".md", ".txt", ".toml", ".mdc"}
    entries = []
    for item in folder.iterdir():
        if item.name.startswith("."):
            continue
        try:
            if item.is_dir():
                kind = "folder"
            elif item.is_file() and item.suffix.lower() in suffixes:
                kind = "file"
            else:
                continue
        except OSError:
            continue
        entries.append({"name": item.name, "path": str(item), "kind": kind})
        if len(entries) >= 2000:
            break
    entries.sort(key=lambda item: (item["kind"] != "folder",
                                   item["name"].casefold()))
    return {"path": str(folder), "parent": str(folder.parent)
            if folder.parent != folder else "", "entries": entries}


def _bringover_command(session: "Session", name: str, body: dict) -> dict:
    """Bringing over what another agent kept (bringover.py): the agent
    folders on this computer, what a source holds, and keeping it."""

    from . import bringover  # deferred: only the import dialog needs it

    _owner_of_computer()
    if name == "bringover-browse":
        try:
            return _bringover_browse(str(body.get("path") or ""))
        except OSError as exc:
            raise ValueError("Could not open that folder.") from exc
    if name == "bringover-scan":
        return {"agents": bringover.agents_here(),
                "labels": bringover.LABELS, "kinds": list(bringover.KINDS),
                "default": list(bringover.DEFAULT_KINDS)}
    path, text = _bringover_source(body)
    try:
        with bringover.reading(path, text) as found:
            if name == "bringover-preview":
                return bringover.summary(found)
            kinds = body.get("kinds")
            result = bringover.keep(
                found, [str(k) for k in kinds] if isinstance(kinds, list)
                else None, owner=_maker())
    except (OSError, ValueError, TypeError, AttributeError, KeyError,
            OverflowError, RecursionError) as exc:
        raise ValueError("Could not finish importing this export: "
                         f"{exc}") from None
    # The chats made are this Flash's now: in its list straight away.
    for saved in result.pop("chats"):
        with session._lock:  # pylint: disable=protected-access
            session.chats[saved["id"]] = Chat.restore(saved)
    if result["added"]["chats"]:
        session.hub.publish({"type": "chats"})
    return {**result, "said": bringover.said(result)}


# --- People sharing one Flash (people.py) -----------------------------------


# What a member of a team may do: use Flash, not run it. Each is about
# their own chats, projects, memory or look, or only reads what the page
# needs to draw.
MEMBER_COMMANDS = {
    "new", "delete", "rename", "chess-step", "chess-play", "chess-review",
    "canvas-result",
    "chat-link-preview",
    "chat-files", "made", "pasted-text", "reuse-file", "fork",
    "fork-switch", "fork-delete", "forks", "rate", "chat-seen", "compare",
    "compare-pick", "compare-keep", "chat-model", "chat-mode",
    "chat-projects", "pin", "archive", "chat-export", "clear", "compact",
    "review", "retry", "edit", "version", "stop", "pending-mode",
    "pending-remove", "voice-status", "notifications", "chat-view",
    "browsers", "sign-out", "page-prefs", "voice-times", "chats-brief",
    "usage", "memory", "profile", "profile-save", "memory-preview",
    "memory-import", "memory-add",
    "memory-edit", "memory-forget", "context", "chat-json", "project-new",
    "project-update", "project-delete", "project-share", "project-merge",
    "dirs", "asset", "interpreter",
}
MEMBER_PREFIXES = ("course",)
# Asked with nothing more than their name, these only read, for the page
# to draw: a member may ask.
MEMBER_READS = {
    "model", "hosts", "sparks", "skills", "backgrounds",
    "background-scene", "voice-models", "extensions", "flows", "tools",
    "install-status", "setup-status", "loader-tasks", "ext-status",
    "interpreter", "quick-write",
}


# What a device everyone uses may ask for: its own page of its own
# extension, the music and timers in the room, and a file sent to it.
DEVICE_COMMANDS = {
    "extension-signal", "extension-setting", "extensions", "browsers",
    "device-file", "music", "music-now", "music-player", "clock",
    "clock-act",
}
DEVICE_GETS = frozenset((
    "/api/state", "/api/events", "/api/wake", "/api/device-file"))
DEVICE_POSTS = frozenset((
    "/api/send", "/api/answer", "/api/command", "/api/wake",
    "/api/voice/hear", "/api/voice/live", "/api/voice/wake",
    "/api/voice/say", "/api/voice/state"))
# Those of its own extension alone, for its device and for its tools on
# someone's turn.
OWN_EXTENSION_COMMANDS = {"extension-signal", "extension-setting"}


def _extension_may(name: str, arg: str, extension: str) -> bool:
    """Whether an extension's own device, or its program on someone's
    turn, may run NAME: a word to its device, a setting of its own."""

    if not extension:
        return False
    if name in OWN_EXTENSION_COMMANDS:
        return arg == extension and (name == "extension-signal"
                                     or bool(people.device()))
    return not people.device() and name == "device-wake"


def _person_may(name: str, arg: str, body: dict) -> None:
    """Raises ValueError unless whoever this thread works for, not the
    owner, may run command NAME."""

    if people.device():
        if name in DEVICE_COMMANDS - OWN_EXTENSION_COMMANDS and not (
                name == "device-file" and arg not in ("report", "done",
                                                      "status")):
            return
        raise ValueError("Not from a device everyone uses.")
    if not people.known(people.current() or ""):
        raise ValueError("Sign in first.")
    if people.own_folder_only() and name not in (
            MEMBER_COMMANDS | MEMBER_READS):
        raise ValueError("This account is limited to its own folder.")
    if people.own_folder_only() and name in (
            "interpreter", "asset", "compare", "review", "context",
            "memory-import", "quick-write"):
        raise ValueError("This account is limited to its own folder.")
    panel = rules_of_access.panel_of(name)
    reads = name in MEMBER_READS and not arg and set(body) <= {
        "name", "arg", "chat", "source"}
    if name in MEMBER_COMMANDS or name.startswith(MEMBER_PREFIXES):
        # For themselves, unless the owner closed the panel it is in.
        if panel != "settings" and not rules_of_access.has_panel(panel):
            raise ValueError(rules_of_access.refuse_command(name))
        return
    if reads:
        return
    if not people.is_admin():
        raise ValueError("Only the owner of this Flash or an admin can do "
                         "that.")
    refused = rules_of_access.refuse_command(name)
    if refused:
        raise ValueError(refused)


def _closed_panel(session: "Session", name: str, arg: str,
                  extension: str = "") -> Optional[dict]:
    """What the page's NAME reads for someone without its panel: nothing of
    it, in the shape the page expects. None to answer as ever. EXTENSION's
    own program, on their turn, gets what is its own."""

    has = rules_of_access.has_panel
    if name == "browsers" and extension and not people.device():
        # Its devices, those everyone uses and theirs, and nobody's browsers.
        me = people.current()
        return {"browsers": session.access.listing(
            "", session.hub.owners(), only=lambda b: (
                DEVICE_AGENT in b.get("agent", "")
                and session.device_extension_name(b) == extension
                and (shared_device(b) or b.get("person") == me)))}
    if name == "sparks" and not has("sparks"):
        return {"sparks": [], "teams": [], "hires": [], "held": 0,
                "always": {}, "trash": []}
    if name == "flows" and not has("sparks"):
        return {"flows": []}
    if name == "skills" and not has("skills"):
        return {"skills": []}
    if name == "extensions" and not extension and (
            people.role_of(people.current()) == people.MEMBER
            or people.own_folder_only()):
        return {"readonly": True, "problems": [], "extensions": [
            {"name": e.name, "description": e.description,
             "version": e.version}
            for e in extensions.installed()] if has("extensions") else []}
    if name == "extensions" and not has("extensions"):
        # What each adds to the page, without how it is set up; for a
        # device, how its own is.
        own = session.device_extension_name(
            session.access.by_id(people.device())) if people.device() \
            else extension
        return {"extensions": [
            info if info["name"] == own else {
                **info, "values": {}, "settings": [], "source": "",
                "tool_permissions": {}}
            for info in map(_extension_info, extensions.installed())]}
    return None


def _folders_theirs(given: list, write: bool = False) -> None:
    """Raises ValueError for a folder GIVEN that whoever this thread works
    for has not got: a project works in its folder, so it has to be one of
    theirs."""

    reach = rules_of_access.reach()
    if reach is None:
        return
    for folder in given:
        if folder in (None, ""):
            continue
        look = reach.look(Path(os.path.expanduser(str(folder))))
        if not look.read or (write and not look.write):
            raise ValueError("Pick a folder of yours, or one that was "
                             "shared with you.")


def _their_folders(typed: str) -> list[str]:
    """The folders that complete TYPED, for someone who is not the owner:
    with nothing typed yet, the places they have."""

    reach = rules_of_access.reach()
    if reach is None:
        return []
    places = [str(path) for path, _ in reach.places]
    if typed.strip() in ("", "~", "~/", "/"):
        return places
    low = os.path.expanduser(typed).lower()
    return [p for p in places if p.lower().startswith(low)] + [
        d for d in workspace.folder_suggestions(typed)
        if d not in places and reach.look(
            Path(os.path.expanduser(d))).read]


def _seen_background(session: "Session") -> dict:
    """What works on its own, in the chats whoever asks can see."""

    found = session.background()
    if not rules_of_access.restricted():
        return found
    mine = {c.id for c in list(session.chats.values()) if session.visible(c)}
    return {
        "agents": [a for a in found["agents"] if a["chat"] in mine],
        "chats": [c for c in found["chats"] if c["id"] in mine],
        "sparks": found["sparks"] if rules_of_access.has_panel("sparks")
        else [],
        "shells": [x for x in found["shells"] if x["owner"] in mine],
        "waits": [w for w in found["waits"] if w["chat"] in mine],
    }


def _runs_this_computer() -> bool:
    """Whether whoever this thread works for may install and remove
    programs on Flash's computer: its owner, and nobody else on a team."""

    return not people.enabled() or \
        people.role_of(people.current()) == people.OWNER


def _owner_of_computer() -> None:
    if not _runs_this_computer():
        raise ValueError("Only the owner of this Flash can install or "
                         "remove programs on its computer.")


def _browsers_mine() -> Optional[Callable[[dict], bool]]:
    """On a team, which signed-in browsers whoever this thread works for
    may see and sign out: their own, and for an admin members' too. None
    with no team, or for the owner: every one."""

    if not people.enabled():
        return None
    person = people.current() or people.OWNER
    if person == people.OWNER:
        return None
    admin = people.is_admin(person) and people.can_view_people(person)

    def mine(b: dict) -> bool:
        whose = b.get("person") or people.OWNER
        return whose == person or (
            admin and people.role_of(whose) == people.MEMBER)

    return mine


def _people_command(
    session: "Session",
    name: str,
    arg: str,
    body: dict,
    chat_id: str,
    browser: str,
) -> dict:
    """Settings, Team: sharing this Flash with people, and a chat with
    them."""

    me = people.current() or people.OWNER
    if people.enabled() and not people.known(me):
        raise ValueError("Sign in first.")
    if people.own_folder_only(me) and name not in (
            "people", "people-password", "people-rename",
            "people-sign-out", "chat-share"):
        raise ValueError("This account is limited to its own folder.")

    def told() -> dict:
        session.hub.publish({"type": "people"})
        return people_info_for(session)

    try:
        if name == "chat-share":
            chat = session.chat(chat_id)
            if (chat.owner or people.OWNER) != me:
                raise people.TeamError(
                    "Only the person who started a chat can share it.")
            if chat.incognito:
                raise people.TeamError("An incognito chat can't be shared.")
            if chat.health and arg_on(arg):
                raise people.TeamError(
                    "This chat has your health data in it, so it can't be "
                    "shared. Start another one to share.")
            chat.shared = arg_on(arg)
            session.save(chat)
            # Everyone's page: it comes or goes from their list.
            session.hub.publish({"type": "chats"})
            return {"shared": chat.shared}
        if name == "people":
            return people_info_for(session)
        if name == "people-on":
            if me != people.OWNER:
                raise people.TeamError("Only the owner turns this on.")
            people.turn_on(arg or str(body.get("label") or ""))
            return told()
        if name == "people-off":
            if me != people.OWNER:
                raise people.TeamError("Only the owner turns this off.")
            people.turn_off()
            # Everyone else's browsers are signed out at once.
            gone = [k for p in people.listing() if p["id"] != people.OWNER
                    for k in session.access.sign_out_person(p["id"])]
            session.hub.end(set(gone))
            session.hub.publish({"type": "browsers"})
            return told()
        if name == "people-invite":
            role = arg or people.MEMBER
            code = people.invite(me, role, own_only=bool(body.get(
                "own_only", role == people.MEMBER)),
                hide_paths=bool(body.get("hide_paths", role == people.MEMBER)))
            found = session.addresses()
            # For a phone's camera: the app's own join link, with every
            # address this Flash has, so it works away from home too.
            app_link = "flash://join?" + urlencode(
                [("a", a) for a in found[:8]] + [("invite", code)])
            return {**told(), "code": code, "path": f"/join?code={code}",
                    "addresses": found, "app_link": app_link,
                    "qr": qr_svg(app_link)}
        if name == "people-invites-cancel":
            if not people.is_admin(me) or not people.can_view_people(me):
                raise people.TeamError("Only the owner or an admin can.")
            people.cancel_invites()
            return told()
        if name == "people-role":
            people.set_role(me, arg, str(body.get("role") or ""))
            return told()
        if name == "people-remove":
            people.remove(me, arg)
            gone = session.access.sign_out_person(arg)
            session.hub.end(set(gone))
            session.hub.publish({"type": "browsers"})
            return told()
        if name == "people-rename":
            # Your own name; the owner may rename anyone on the team.
            who = str(body.get("person") or me)
            if who != me and not (me == people.OWNER
                                  and people.known(who)):
                raise people.TeamError("You can change your own name.")
            people.rename(who, arg)
            return told()
        if name == "people-password":
            if me == people.OWNER:
                raise people.TeamError(
                    "The owner signs in with Flash's own link.")
            people.set_password(me, str(body.get("password") or ""),
                                str(body.get("old") or ""))
            return {"ok": True}
        if name == "people-password-reset":
            people.reset_password(me, arg, str(body.get("password") or ""))
            # End browser and paired-device sessions, but not the admin's.
            gone = session.access.sign_out_person(arg)
            session.hub.end(set(gone))
            session.hub.publish({"type": "browsers"})
            return {"ok": True}
        if name == "people-member-mode":
            if me != people.OWNER:
                raise people.TeamError("Only the owner sets this.")
            people.set_member_mode(arg)
            return told()
        if name == "people-file-access":
            people.set_file_access(me, arg,
                                   own_only=body.get("own_only"),
                                   hide=body.get("hide_paths"))
            # Stop any current work for the member before its narrowed
            # permission takes effect for the next tool call.
            if people.own_folder_only(arg):
                for chat in list(session.chats.values()):
                    if turn_person(chat) == arg and chat.busy:
                        session.halt(chat)
                for worker in subagents.list_all():
                    if worker.person == arg:
                        subagents.stop(worker.id)
            return told()
        if name == "people-panel":
            # A panel opened or closed for a role, or for one person ("on"
            # null: back to what their role has).
            on = body.get("on")
            rules_of_access.set_panel(
                me, arg, None if on is None else bool(on),
                str(body.get("role") or ""), str(body.get("person") or ""))
            return told()
        if name == "people-visibility":
            rules_of_access._owner_only(me)
            people.set_people_visibility(
                me, on=body.get("on"),
                person=str(body.get("person") or ""),
                role=str(body.get("role") or ""))
            return told()
        if name == "people-folder":
            rules_of_access.share_folder(me, arg, body.get("who"),
                                         bool(body.get("write")))
            return told()
        if name == "people-folder-remove":
            rules_of_access.unshare_folder(me, arg)
            return told()
        if name == "people-use":
            # Whose chats an extension's or a connector's tools work in.
            rules_of_access.let_use(me, str(body.get("kind") or ""), arg,
                                    body.get("who"))
            return told()
        if name == "people-voice-private":
            rules_of_access.set_voice_private(me, arg)
            return told()
        if name == "people-sign-out":
            # This browser, for a person leaving it.
            gone = []
            if browser:
                found = session.access.about(browser)
                gone = session.access.sign_out(found.get("id", ""))
            session.hub.end(set(gone))
            session.hub.publish({"type": "browsers"})
            return {"signed_out": len(gone)}
    except (people.TeamError, rules_of_access.AccessError) as exc:
        raise ValueError(str(exc)) from None
    raise ValueError(f"unknown command {name}")


def people_info_for(session: "Session") -> dict:
    """What Settings, Team shows whoever this thread works for."""

    me = people.me()
    info: dict = {
        "me": me,
        "people": people.listing_for_viewer() if me["team"] else [],
    }
    if me["team"] and people.is_admin() and people.can_view_people():
        info["invites"] = people.invites()
    if me["team"] and people.current() in (None, people.OWNER):
        info["access"] = _access_info(session)
    elif me["team"]:
        reach = rules_of_access.reach()
        info["places"] = [{
            "path": ("Your files" if people.hide_paths()
                     and path == rules_of_access._home_of(me["id"])
                     else rules_of_access.display_paths(str(path))),
            "everyone": everyone,
        } for path, everyone in (reach.places if reach else [])]
    return info


def _access_info(session: "Session") -> dict:
    """Who may use what, for the owner to see and change."""

    kept = rules_of_access._kept()

    def role_has(panel: dict, role: str) -> bool:
        said = (kept["panels"].get(role) or {}).get(panel["id"])
        return said if isinstance(said, bool) else panel["on"][role]

    return {
        "panels": [{
            "id": p["id"], "label": p["label"], "help": p["help"],
            "member": p["member"],
            "on": {role: role_has(p, role)
                   for role in (people.ADMIN, people.MEMBER)},
        } for p in rules_of_access.PANELS],
        # What was set for one person, over what their role has.
        "person": {k: dict(v) for k, v in kept["person"].items()},
        "people_visibility": people.visibility_settings(),
        "folders": rules_of_access.folders(),
        "file_access": {p["id"]: {
            "own_only": people.own_folder_only(p["id"]),
            "hide_paths": people.hide_paths(p["id"])}
            for p in people.listing() if p["id"] != people.OWNER},
        "extensions": [
            {"name": e.name, "tools": len(e.tools),
             "who": kept["extensions"].get(e.name) or []}
            for e in extensions.installed() if e.tools],
        "connectors": [
            {"name": n, "who": kept["connectors"].get(n) or []}
            for n in _connector_names()],
        "voice_private": rules_of_access.voice_private(),
        "devices": [
            {"id": b["id"], "name": b["device"], "shared": b["shared"]}
            for b in session.access.listing("", set(), only=lambda b: (
                DEVICE_AGENT in b.get("agent", "") and not b.get("app")))],
        "voices": len([v for v in _voice_print_info().get("people") or []
                       if v.get("owner") or v.get("account")]),
    }


def _connector_names() -> list[str]:
    try:
        return [str(c.name) for c in connectors.servers()]
    except Exception:  # noqa: BLE001 -- a broken list of them is none
        return []


HEALTH_COMMANDS = ("health", "health-set", "health-delete", "device-health")


def _health_command(session: Session, name: str, body: dict, browser: str,
                    for_extension: str) -> dict:
    """The user's health data (health.py): what is on, changing it,
    deleting what is kept, and a paired device's days. The owner's own
    screens and devices only, and no answer says what the data is."""

    from . import ai, health

    about = session.access.about(browser) if browser else {}
    if for_extension or people.device() or shared_device(about) or \
            (about.get("person") or people.OWNER) != people.OWNER or \
            people.current() not in (None, people.OWNER):
        raise ValueError("Health data is only for the owner of this Flash, "
                         "on a screen of their own.")
    if name == "device-health":
        if DEVICE_AGENT not in str(about.get("agent") or ""):
            raise ValueError("Only a paired device can send health data.")
        return health.report(
            str(about.get("id") or ""),
            str(about.get("name") or about.get("product") or "Device"), body)
    if name == "health-set":
        if not browser and body.get("on") is True:
            # A program on this computer can't turn it on by itself.
            raise ValueError("Turn health data on from Flash's own page or "
                             "the app on your phone.")
        on, elsewhere = body.get("on"), body.get("elsewhere")
        health.change(
            on=on if isinstance(on, bool) else None,
            kinds=body.get("kinds"),
            elsewhere=elsewhere if isinstance(elsewhere, bool) else None,
            keep_days=body.get("keep_days"))
        session.hub.publish({"type": "status"})
    elif name == "health-delete":
        health.delete()
    return health.status(ai.Config.model or "", ai.Config.host or "")


def _recall_command(name: str, body: dict) -> dict:
    """Settings > Memory > Recall: what the index holds, recall or one
    source on or off, reading what came since, and clearing it."""

    from . import ai, lookback

    if name == "recall-setting":
        source = str(body.get("source") or "")
        on = bool(body.get("on"))
        if source:
            if source not in lookback.SOURCES:
                raise ValueError(f"{source!r} is not a recall source.")
            ai.set_config_var(lookback.SOURCES_SETTING,
                              lookback.with_source(source, on))
            if not on:
                lookback.forget(source)
            elif lookback.enabled():
                lookback.refresh_soon([source])
        else:
            ai.set_config_var(lookback.SETTING, "1" if on else "0")
            if on:
                lookback.warm()
    elif name == "recall-context":
        ai.set_config_var(lookback.CONTEXT_SETTING,
                          "1" if body.get("on") else "0")
    elif name == "recall-update":
        lookback.refresh_soon(lookback.sources_on(), force=True)
    elif name == "recall-clear":
        lookback.forget()
    elif name != "recall-status":
        raise ValueError(f"Unknown command {name!r}.")
    state = lookback.status()
    if name == "recall-update":
        # Being read now, though the thread may not have begun.
        for source in state["sources"]:
            source["reading"] = source["reading"] or (
                source["on"] and source["available"])
    for source in state["sources"]:
        source["ago"] = lookback.ago(source["updated"])
    return state


def _connector_command(name: str, arg: str, body: dict) -> dict:
    """The MCP servers whose tools Flash has, for Settings, and changes
    to them. Never a token: only the names of what each is given."""

    try:
        env: dict = {}
        for line in str(body.get("env") or "").splitlines():
            if not line.strip():
                continue
            if "=" not in line:
                raise connectors.ConnectorError(
                    f"{line.strip()!r} is not KEY=VALUE."
                )
            key, value = line.split("=", 1)
            env[key.strip()] = value.strip()
        if name == "connector-add":
            connectors.add(arg, str(body.get("target") or ""), env,
                           str(body.get("start") or ""))
        elif name == "connector-import":
            connectors.import_json(str(body.get("json") or ""))
        elif name == "connector-edit":
            connectors.edit(arg, str(body.get("target") or ""), env,
                            str(body.get("start") or ""),
                            str(body.get("rename") or ""))
        elif name == "connector-remove":
            connectors.remove(arg)
        elif name == "connector-switch":
            connectors.switch(arg, bool(body.get("on")))
        elif name == "connector-access":
            connectors.set_access(arg, str(body.get("access") or ""))
        elif name == "connector-reload":
            connectors.reload()
        else:
            connectors.start()
    except connectors.ConnectorError as exc:
        raise ValueError(str(exc)) from None
    return {
        "connectors": connectors.listing(),
        "path": str(connectors.config_path()),
    }


def _worktree_command(session: "Session", name: str, arg: str,
                      chat_id: str, body: dict) -> dict:
    """A chat's git worktrees: listed, made, picked, merged back or
    removed. The folder they belong to is the chat's project's, or the
    folder Flash runs in."""

    from . import worktrees

    chat = session.chats.get(chat_id)
    if chat is None:
        raise ValueError("no such chat")
    found = workspace.project(chat.project) if chat.project else None
    base = found.path if found else os.getcwd()
    try:
        if name == "worktrees":
            listed = worktrees.listing(base)
            current = (chat.worktree if chat.worktree
                       and os.path.isdir(chat.worktree) else "")
            for wt in listed:
                wt["current"] = (
                    (os.path.realpath(wt["path"]) == os.path.realpath(current))
                    if current
                    else wt["main"]
                )
            return {"worktrees": listed, "repo": worktrees.repo_of(base)}
        if chat.busy or chat.queued:
            raise ValueError("Wait for the reply to finish first.")
        said = ""
        if name == "worktree-new":
            made = worktrees.create(base,
                                    arg or body.get("label") or chat.title)
            chat.worktree = made["path"]
            said = ("This chat now works in its own worktree, on the branch "
                    f"{made['branch']}.")
        elif name == "worktree-use":
            if not arg:
                chat.worktree = ""
                said = "This chat works in the main checkout again."
            else:
                picked = worktrees.find(base, arg)
                chat.worktree = "" if picked["main"] else picked["path"]
                said = ("This chat now works in the worktree on "
                        f"{picked['branch']}." if chat.worktree
                        else "This chat works in the main checkout again.")
        elif name == "worktree-merge":
            said = worktrees.merge(base, arg or chat.worktree)
        elif name == "worktree-remove":
            path = arg or chat.worktree
            said = worktrees.remove(base, path, force=bool(body.get("force")))
            for other in session.chats.values():
                if other.worktree and os.path.realpath(
                    other.worktree
                ) == os.path.realpath(path):
                    other.worktree = ""
        else:
            raise ValueError("no such worktree step")
    except worktrees.WorktreeError as exc:
        raise ValueError(str(exc)) from None
    session.emit(chat, {"type": "note", "text": said})
    session.save(chat)
    session.hub.publish({"type": "chats", "chat": chat.id})
    return {"worktree": chat.worktree, "said": said}


def _meeting_post(session: "Session", path: str, body: dict) -> dict:
    """A meeting being recorded: started in a chat of its own, heard a
    piece at a time (anything said to Flash in it asked there as it is
    said, and live notes kept if wanted), and ended, its transcript then
    attached to that chat for the write-up."""

    meetings = session.meetings
    what = path.removeprefix("/api/meeting/")
    try:
        if what != "start":
            at = session.chats.get(
                meetings.get(str(body.get("id") or "")).chat)
            if at is not None and not session.visible(at):
                raise ValueError("That meeting is someone else's.")
        if what == "start":
            session.always.page_listening()
            started = meetings.start()
            project = str(body.get("project") or "")
            if project and workspace.project(project) is None:
                project = ""
            chat = session.new_chat(project=project)
            chat.title = (f"Meeting, {started.began:%b} {started.began.day} "
                          f"{started.began:%H:%M}")
            chat.auto_title = chat.title
            session.hub.publish({"type": "chats", "chat": chat.id})
            started.chat = chat.id
            started.live_notes = bool(body.get("notes"))
            return {"id": started.id, "chat": chat.id}
        if what == "hear":
            session.always.page_listening()
            found = meetings.get(str(body.get("id") or ""))
            try:
                pcm = base64.b64decode(
                    str(body.get("data") or ""), validate=True
                )
            except (ValueError, TypeError):
                raise ValueError(
                    "that recording did not arrive whole"
                ) from None
            if pcm:
                found.hear(pcm)
            heard = found.since(int(body.get("count") or 0))
            chat = session.chats.get(found.chat)
            if chat is not None:
                asked = found.asks()
                for ask in asked:
                    session.send(chat, meeting.ASKED.format(ask=ask["ask"]))
                if asked:
                    heard["asked"] = [ask["ask"] for ask in asked]
                elif found.notes_due() and not (chat.busy or chat.queued):
                    session.send(chat,
                                 meeting.NOTES_ASK.format(cid=found.notes_id()),
                                 wake=True,
                                 note="Bringing the live notes up to date")
            return heard
        if what == "ask":
            # Typed in the meeting bar, for when saying it aloud is not
            # the moment.
            found = meetings.get(str(body.get("id") or ""))
            text = " ".join(str(body.get("text") or "").split())
            chat = session.chats.get(found.chat)
            if not text or chat is None:
                raise ValueError("say what Flash should do")
            session.send(chat, text)
            return {}
        if what == "notes":
            found = meetings.get(str(body.get("id") or ""))
            found.live_notes = bool(body.get("on"))
            return {"notes": found.live_notes}
        if what == "stop":
            ended, lines = meetings.stop(str(body.get("id") or ""))
            info = meeting.keep(ended, lines)
            chat = session.chats.get(ended.chat)
            if chat is None:
                project = str(body.get("project") or "")
                if project and workspace.project(project) is None:
                    project = ""
                chat = session.new_chat(project=project)
            session.send(chat, "", files=[info["id"]])
            return {"chat": chat.id, "file": info,
                    "seconds": round(ended.seconds)}
        if what == "discard":
            meetings.discard(str(body.get("id") or ""))
            return {}
    except meeting.MeetingError as exc:
        raise ValueError(str(exc)) from None
    raise ValueError("no such meeting step")


def _progress_email(ai: Any, body: dict) -> dict:
    """Settings > Email > Progress emails: change what is in BODY (on,
    to, account, kinds, or test), then say how they are set up."""

    from . import mail
    from . import progress_mail as pm

    sent = ""
    if "on" in body:
        ai.set_config_var(pm.SETTING, "1" if body["on"] else "0")
    if "to" in body:
        to = str(body["to"] or "").strip()
        if to and ("@" not in to or " " in to):
            raise ValueError("That isn't one email address.")
        if to:
            ai.set_config_var(pm.TO_SETTING, to)
        else:
            ai.unset_config_var(pm.TO_SETTING)
    if "account" in body:
        account = str(body["account"] or "").strip()
        if account and account.lower() not in (
            a.lower() for a in mail.addresses()
        ):
            raise ValueError(f"{account} is not a connected account.")
        if account:
            ai.set_config_var(pm.FROM_SETTING, account)
        else:
            ai.unset_config_var(pm.FROM_SETTING)
    if "kinds" in body:
        kinds = [k for k in pm.KINDS if k in (body["kinds"] or [])]
        ai.set_config_var(pm.KINDS_SETTING, ",".join(kinds))
    if body.get("test"):
        try:
            sent = pm.test()
        except (mail.MailError, RuntimeError) as exc:
            raise ValueError(f"Not sent: {exc}") from None
    now = pm.settings()
    return {
        **now, "recipient": pm.recipient(now), "own": mail.default_address(),
        "accounts": mail.addresses(), "about": pm.ABOUT,
        "problem": pm.last_problem(), "sent": sent,
    }


def _compose_email_command(session: Session, name: str, body: dict,
                           browser: str) -> dict:
    """A user-operated composer: no model call, one send per browser draft."""
    from . import mail

    if name == "email-compose-accounts":
        return mail.composer_accounts()
    if session is None:
        raise ValueError("Open the composer in Flash first.")
    now = time.time()
    if name == "email-compose":
        accounts = mail.composer_accounts()
        if not accounts["accounts"]:
            raise ValueError("Connect an email in Settings > Email first.")
        with session._lock:
            # Memory only; no mail content is stored here. Expired drafts
            # cannot be sent, and a bounded number of open drafts is kept.
            for key, value in list(session.email_composers.items()):
                if value["until"] < now and value["state"] != "sending":
                    session.email_composers.pop(key, None)
            if len(session.email_composers) >= 64:
                raise ValueError("Too many open email drafts. Close one "
                                 "or try again later.")
            key = uuid.uuid4().hex
            session.email_composers[key] = {
                "browser": browser, "until": now + 3600, "state": "open"}
        return {**accounts, "draft_id": key}
    key = str(body.get("draft_id") or "")
    with session._lock:
        draft = session.email_composers.get(key)
        if not draft or draft["browser"] != browser or draft["until"] < now:
            raise ValueError("This email draft expired. Open a new composer.")
        if name == "email-compose-cancel":
            if draft["state"] == "open":
                session.email_composers.pop(key, None)
            return {}
        if name != "email-compose-send":
            raise ValueError("Unknown email composer action.")
        if draft["state"] == "sent":
            return {"sent_to": draft["sent_to"]}
        if draft["state"] != "open":
            raise ValueError("This draft already attempted to send. "
                             "Check Sent before trying again.")
        fields = drafts.clean(body, "email")
        if not fields or not fields["account"]:
            raise ValueError("Choose the From account.")
        if not fields["body"].strip():
            raise ValueError("Write a message before sending.")
        try:
            msg = mail.compose(fields["to"], fields["subject"], fields["body"],
                               cc=fields["cc"], account=fields["account"],
                               bcc=fields["bcc"], require_recipient=True)
        except mail.MailError as exc:
            raise ValueError(str(exc)) from None
        draft["state"] = "sending"
    try:
        sent_to = mail.send(msg)
    except Exception as exc:
        # A failure/timeout might occur after delivery. Never silently
        # retry a potentially irreversible send on the same draft.
        with session._lock:
            draft["state"] = "uncertain"
        if isinstance(exc, mail.MailError):
            raise ValueError(f"{exc} Check Sent before trying again.") \
                from None
        raise
    with session._lock:
        draft.update(state="sent", sent_to=sent_to)
    return {"sent_to": sent_to}


def _email_command(name: str, body: dict) -> dict:
    """Settings > Email: connect the user's email, test it, disconnect."""

    from . import mail

    try:
        if name == "email":
            return {"email": mail.settings()}
        address = str(body.get("address") or body.get("arg") or "").strip()
        if name == "email-save":
            # A blank password keeps the one already saved for it.
            password = str(body.get("password") or "")
            mail.save(
                address, password or None,
                str(body.get("imap") or ""), str(body.get("smtp") or ""),
            )
            return {"email": mail.settings(), "said": mail.test(address)}
        if name == "email-signin-cancel":
            return {"cancelled": mail.cancel_sign_in(address)}
        if name == "email-signin":
            # An address an extension signs in to: its own password,
            # then what the service asks for next. Kept nowhere here.
            answer = mail.connect_provider(
                address, str(body.get("password") or ""),
                code=str(body.get("code") or ""),
                mailbox_password=str(body.get("mailbox_password") or ""),
                restart=bool(body.get("restart")),
                provider=str(body.get("provider") or ""),
            )
            out: dict = {"email": mail.settings(),
                         "done": bool(answer.get("done")),
                         "needs": answer.get("needs", ""),
                         "text": answer.get("text", "")}
            # Only a web page goes on as a link to open.
            if str(answer.get("url") or "").startswith("https://"):
                out["url"] = answer["url"]
            if out["done"]:
                try:
                    out["said"] = mail.test(address)
                except mail.MailError as exc:
                    out["said"] = (f"Signed in, but reading the mail did "
                                   f"not work yet: {exc}")
            return out
        if name == "email-test":
            return {"email": mail.settings(), "said": mail.test(address)}
        if name == "email-default":
            return {"email": mail.set_default(address)}
        if name == "email-open":
            # Where the briefing opens mail: a desktop app for every
            # account, one picked for each, or the web.
            mail.set_open_settings(
                str(body.get("mode") or "all"), str(body.get("app") or ""),
                body.get("accounts") if isinstance(
                    body.get("accounts"), dict) else {})
            return {"email": mail.settings()}
        if name == "email-open-app":
            # A briefing card's mail, in the desktop app it opens in.
            opens = mail.open_in_app(str(body.get("app") or ""),
                                     str(body.get("message_id") or ""))
            return {"opens": opens}
        if name == "email-forget":
            if not address:
                raise ValueError("Say which address to disconnect.")
            mail.forget(address)
            return {"email": mail.settings()}
    except mail.MailError as exc:
        raise ValueError(str(exc)) from None
    raise ValueError(f"unknown command {name!r}")


def team_info(team: "sparks.Team") -> dict:
    """A team for the page: its name and colour, and its org chart."""

    return {
        "id": team.id, "name": team.name, "colour": team.colour,
        "created": team.created, "chart": sparks.org_chart(team.id),
        "chat_unread": teamchat.unread(team.id), "paused": team.paused,
        "rules": team.rules,
        # Only one still there: a deleted project leaves the team on none.
        "project": team.project if sparks.team_project(team) else "",
    }


def _ringing_now() -> list[dict]:
    """Sparks' calls to the user ringing now, in every private chat."""

    out = []
    with contextlib.suppress(OSError):
        for path in teamchat._folder().glob(teamchat.DM_PREFIX + "*.json"):
            for entry in teamchat._read(path.stem)["entries"]:
                if sparkcalls._ringing(entry):
                    out.append({"team": path.stem, **_ring_event(entry)})
    return out


def _ring_event(entry: dict) -> dict:
    return {"call": entry.get("call"), "spark": entry.get("spark"),
            "name": entry.get("name"), "reason": entry.get("reason"),
            "at": entry.get("at")}


def _number(value) -> int:
    """VALUE as a message's number, 0 for none."""

    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _team_command(name: str, arg: str, body: dict,
                  for_extension: str = "") -> dict:
    """The Sparks page's teams, their templates, and hires to decide."""

    try:
        if name == "team-create":
            return {"team": team_info(sparks.create_team(
                arg, str(body.get("colour") or ""),
            ))}
        if name == "team-update":
            team = sparks.update_team(
                arg, str(body.get("rename") or ""),
                str(body.get("colour") or ""),
            )
            if "rules" in body:
                team = sparks.set_team_rules(
                    team.id, str(body.get("rules") or ""),
                )
            if "project" in body and str(body.get("project") or "") != (
                    team.project if sparks.team_project(team) else ""):
                team, _ = sparks.set_team_project(
                    team.id, str(body.get("project") or ""),
                )
            return {"team": team_info(team)}
        if name == "team-remove":
            return {"team": team_info(sparks.remove_team(arg))}
        if name == "team-model":
            # Everyone on the team onto one model; "flash" is Flash's own.
            team, changed = sparks.set_team_model(
                arg, str(body.get("model") or ""),
            )
            return {"team": team_info(team),
                    "changed": [spark.name for spark in changed]}
        if name in ("team-pause", "team-resume"):
            team, changed = (
                sparks.pause_team if name == "team-pause"
                else sparks.resume_team
            )(arg)
            return {"team": team_info(team), "changed": len(changed)}
        if name == "team-chat":
            # The page with the chat open reads what it has not drawn,
            # and, while it is in front of the user, marks it read.
            # When it was last read, from before this look marks it:
            # what came after is what the page shows as new.
            seen, seen_seq = teamchat.read_marker(arg)
            if body.get("read"):
                teamchat.mark_read(arg)
            return {**teamchat.history(arg, int(body.get("since") or 0)),
                    "seen_up_to": seen, "seen_up_to_seq": seen_seq}
        if name == "team-chat-say":
            try:
                reply_to = int(body.get("reply_to") or 0)
            except (TypeError, ValueError):
                reply_to = 0
            try:
                thread = int(body.get("thread") or 0)
            except (TypeError, ValueError):
                thread = 0
            return {"entry": teamchat.send(
                arg, str(body.get("text") or ""), reply_to=reply_to,
                files=attachments(body.get("files")),
                # The call's id from team-chat-call; true for voice
                # mode's calls of old, kept with no call entry.
                call=str(body["call"])[:40]
                if isinstance(body.get("call"), str)
                else bool(body.get("call")),
                hidden=bool(body.get("hidden")),
                note=humanvoice.note_for(body.get("voice_note")),
                thread=thread,
            )}
        if name == "team-chat-call":
            # A call begun (with a spark, or a team), or a step of one:
            # still there, connected, answered, declined, hung up.
            # Which page or terminal it is on, so another can take it.
            holder = str(body.get("holder") or "")[:80]
            if body.get("end"):
                return {"entry": teamchat.call_step(
                    arg, str(body.get("end"))[:40], "end", holder,
                )}
            step = str(body.get("step") or "")
            if step:
                return {"entry": teamchat.call_step(
                    arg, str(body.get("call") or "")[:40], step, holder,
                )}
            return {"entry": teamchat.start_call(arg, holder)}
        if name == "team-chat-call-state":
            # A call as it stands: still here, moved, or over.
            found = teamchat._call_entry(
                teamchat._settled(teamchat._team(arg).id),
                str(body.get("call") or "")[:40])
            return {"entry": found}
        if name == "team-chat-live":
            # Calls going on now, anywhere: to take one over here.
            return {"calls": teamchat.live_calls()}
        if name == "team-chat-call-log":
            # Who said what on a call, from the chat itself.
            return {"lines": teamchat.call_log(
                arg, str(body.get("call") or "")[:40],
            )}
        if name == "team-chat-ringing":
            # A spark's call ringing now, for a page that just opened.
            return {"rings": _ringing_now()}
        if name == "team-chat-retry":
            # A spark's message, answered again in its place.
            try:
                entry_id = int(body.get("id") or 0)
            except (TypeError, ValueError):
                entry_id = 0
            return {"entry": teamchat.retry(arg, entry_id)}
        if name == "team-chat-answer":
            # The user's yes or no to an ask's card in the chat.
            return {"entry": teamchat.answer_ask(
                arg, _number(body.get("id")), bool(body.get("yes")),
                str(body.get("why") or ""),
            )}
        if name == "team-chat-resolve":
            # A thread marked resolved, or opened again.
            return {"entry": teamchat.resolve(
                arg, _number(body.get("thread")),
                bool(body.get("resolved", True)),
            )}
        if name == "team-chat-send-draft":
            # A spark's draft, sent as the user left it, or set aside.
            changes = {
                key: str(body[key]) for key in
                ("account", "to", "cc", "bcc", "subject", "body")
                if isinstance(body.get(key), str)
            }
            if ((for_extension or people.device()
                 or (people.enabled() and
                     people.current() not in (None, people.OWNER)))
                    and "account" in changes):
                raise ValueError("Only the owner can change the From account.")
            return {"entry": teamchat.send_draft(
                arg, _number(body.get("id")), changes,
                send=bool(body.get("send", True)),
            )}
        if name == "team-chat-react":
            # The user's reaction, on or off as it was not.
            try:
                entry_id = int(body.get("id") or 0)
            except (TypeError, ValueError):
                entry_id = 0
            return {"entry": teamchat.react(
                arg, entry_id, str(body.get("emoji") or ""),
            )}
        if name == "team-share":
            return {"code": sparks.share_team_code(arg)}
        if name == "team-code":
            return {"team": sparks.read_team_code(arg)}
        if name == "team-templates":
            return {"templates": sparks.team_templates()}
        if name == "team-add":
            # Its sparks start paused unless asked otherwise: a whole team
            # at once is a lot to set going before it is looked over.
            from . import ai  # deferred: ai imports half of Flash

            # Given none, it is made on the model new sparks are made on.
            model, gone = str(body.get("model") or ""), ""
            if not model:
                model, gone = sparks.model_for_new(ai.Config.model or "")
            return {"team": team_info(sparks.add_team(
                arg, model, bool(body.get("paused", True)),
            )), "note": gone}
        if name == "hire-decide":
            return {"hire": sparks.decide_hire(
                arg, bool(body.get("yes")), str(body.get("why") or ""),
            )}
    except (sparks.SparkError, teamchat.TeamChatError) as exc:
        raise ValueError(str(exc)) from None
    raise ValueError(f"unknown command {name!r}")


def _flow_command(name: str, arg: str, body: dict) -> dict:
    """Flows on the Sparks page: steps handed from spark to spark, with
    the user's yes where a step asks for it."""
    from . import flows  # deferred: only the Sparks page asks

    try:
        if name == "flows":
            return {"flows": [flows.summary(f) for f in flows.all_flows()]}
        if name == "flow-create":
            flow = flows.create(arg, body.get("steps"),
                                body.get("trigger") or "")
        elif name == "flow-update":
            flow = flows.update(
                arg, body.get("rename"), body.get("steps"),
                body.get("trigger"), body.get("paused"))
        elif name == "flow-run":
            flows.start(arg)
            flow = flows.find(arg)
        elif name == "flow-answer":
            flows.answer(arg, str(body.get("step") or ""),
                         bool(body.get("yes")))
            flow = flows.find(arg)
        elif name == "flow-stop":
            flows.stop(arg)
            flow = flows.find(arg)
        elif name == "flow-delete":
            if not flows.remove(arg):
                raise flows.FlowError(f"No flow called {arg!r}.")
            return {"deleted": arg}
        else:
            raise ValueError(f"unknown command {name!r}")
    except flows.FlowError as exc:
        raise ValueError(str(exc)) from None
    if flow is None:
        raise ValueError(f"No flow called {arg!r}.")
    return {"flow": flows.summary(flow)}


def _spark_command(name: str, arg: str, body: dict) -> dict:
    """The Sparks page: make, change, run, teach, and read them."""

    try:
        if name == "spark-create":
            spark = sparks.create(
                arg, str(body.get("goal") or ""),
                str(body.get("boundaries") or ""),
                str(body.get("every") or ""),
                str(body.get("project") or ""),
                str(body.get("watch") or ""),
                str(body.get("model") or ""),
                str(body.get("title") or ""),
                bool(body.get("paused")),
                str(body.get("colour") or ""),
                body.get("events") or (),
            )
            look = {part: str(body[part]) for part in ("shape", "eyes", "wear")
                    if body.get(part)}
            if look:
                spark = sparks.update(spark.id, **look)
            # Several projects: the first its main one.
            if isinstance(body.get("projects"), list) and \
                    len(body["projects"]) > 1:
                spark = sparks.update(spark.id, projects=[
                    str(p) for p in body["projects"]])
        elif name == "spark-update":
            # The new name comes as "rename": "name" names the command.
            fields = {"rename": "name", "goal": "goal", "every": "every",
                      "boundaries": "boundaries", "project": "project",
                      "watch": "watch", "model": "model",
                      "title": "title", "colour": "colour",
                      "voice": "voice", "pitch": "pitch",
                      "morning": "morning", "morning_tasks": "morning_tasks",
                      "shape": "shape", "eyes": "eyes", "wear": "wear"}
            changes = {
                field: str(body[key])
                for key, field in fields.items() if key in body
            }
            if "events" in body:
                changes["events"] = body["events"] or ()
            if "fallbacks" in body:
                changes["fallbacks"] = body["fallbacks"] or []
            if isinstance(body.get("projects"), list):
                # Every project it works on, its main one first.
                changes.pop("project", None)
                changes["projects"] = [str(p) for p in body["projects"]]
            spark = sparks.update(arg, **changes)
        elif name == "spark-run":
            spark = sparks.run_now(arg)
        elif name == "spark-team":
            spark = sparks.set_team(arg, str(body.get("team") or ""))
        elif name == "spark-lead":
            # One or more, as equals: "leads", or the one "lead".
            picked = body.get("leads")
            spark = sparks.set_leads(
                arg, [str(p) for p in picked] if isinstance(picked, list)
                else [str(body.get("lead") or "")],
            )
        elif name == "spark-mode":
            spark = sparks.set_mode(arg, str(body.get("mode") or ""))
        elif name == "spark-budget":
            spark = sparks.set_budget(
                arg, bool(body.get("on")), body.get("tokens") or None,
                body.get("period") or None,
            )
        elif name == "spark-audit":
            return sparks.audit_log(arg)
        elif name == "spark-audit-export":
            return {"text": sparks.audit_export(arg)}
        elif name in ("spark-approve", "spark-deny"):
            spark = sparks.answer_step(
                arg, name == "spark-approve", str(body.get("why") or ""),
            )
        elif name == "spark-stop":
            spark = sparks.stop(arg)
        elif name == "spark-steer":
            # A change of course for the shift it is on, from the chat.
            spark = sparks.steer(arg, str(body.get("change") or ""))
        elif name == "spark-share":
            return {"code": sparks.share_code(arg)}
        elif name == "spark-code":
            return {"template": sparks.read_code(arg)}
        elif name == "spark-add":
            spark = sparks.add_from(
                arg, str(body.get("project") or ""),
                str(body.get("model") or ""), bool(body.get("paused")),
            )
        elif name == "spark-documents":
            return {"documents": sparks.documents(sparks._must_find(arg).id)}
        elif name == "spark-document":
            # One of a spark's documents, kept for the page to show and
            # edit, the edits landing in the spark's own copy.
            spark = sparks._must_find(arg)
            path = sparks.document_of(spark.id, str(body.get("path") or ""))
            try:
                return {"file": workspace.keep_file(str(path))}
            except (workspace.WorkspaceError, OSError) as exc:
                raise ValueError(str(exc)) from None
        elif name == "spark-templates":
            return {"templates": sparks.TEMPLATES}
        elif name == "spark-schedule":
            # A schedule as the form's box reads it, before it is saved.
            every, at = sparks.parse_schedule(arg)
            schedule = {"every": every, "at": at}
            return {
                **schedule, "schedule": sparks.schedule_words(schedule),
                "next": sparks.next_shift(
                    sparks.Spark(id="", name="", goal="", **schedule),
                    time.time(),
                ),
            }
        elif name in ("spark-pause", "spark-resume"):
            spark = sparks.set_paused(arg, name == "spark-pause")
        elif name == "spark-read":
            spark = sparks.mark_read(arg)
            briefing.stale()
        elif name == "spark-teach":
            at = body.get("at")
            spark = sparks.teach(
                arg, str(body.get("lesson") or ""),
                float(at) if isinstance(at, (int, float)) else None,
            )
        elif name == "spark-rate":
            at = body.get("at")
            if not isinstance(at, (int, float)):
                raise sparks.SparkError("Which report?")
            spark = sparks.rate(arg, float(at), body.get("rating"))
        elif name == "spark-unteach":
            spark = sparks.forget_lesson(arg, int(body.get("index") or 0))
        elif name == "spark-remove":
            spark = sparks.remove(arg)
            return {"removed": spark.id}
        elif name == "spark-restore":
            spark = sparks.restore(arg)
        elif name == "spark-delete-forever":
            spark = sparks.delete_forever(arg)
            return {"deleted": spark.id}
        else:
            raise ValueError(f"unknown command {name!r}")
    except (sparks.SparkError, OSError) as exc:
        raise ValueError(str(exc)) from None
    return {"spark": spark.to_dict()}


# --- HTTP ----------------------------------------------------------------


class Handler(BaseHTTPRequestHandler):
    """The page, the API, and the event stream."""

    server: "Server"
    protocol_version = "HTTP/1.1"
    # The key of the signed-in browser asking, once it is known.
    browser = ""

    def log_message(self, *args: Any) -> None:
        """Quiet: the terminal running the server is not a log."""

    # Checks ---------------------------------------------------------

    def _host_allowed(self, host: str) -> bool:
        """Whether HOST names this server.

        A name that is not this machine is how a DNS rebinding attack
        looks: an attacker's domain, pointed at 127.0.0.1 after the
        page loaded. On the network, any IP address is fine, since it
        reached this server, and so is the machine's own name.
        """

        # The tunnel's own public name, exactly, while it is on: what a
        # request through it comes in as.
        public = self.server.session.tunnel.host
        if public and host.lower() in (
                (public,) if ":" in public else (public, public + ":443")):
            return True
        # The owner's own tunnel, or a port they forward, once Flash is
        # told its address.
        if host.lower() in own_hosts():
            return True

        name, _, port = host.rpartition(":")
        if port != str(self.server.server_address[1]):
            return False

        name = name.strip("[]").lower()
        if name in ("127.0.0.1", "localhost", "::1"):
            return True
        if not self.server.lan:
            return False

        try:
            ipaddress.ip_address(name)
            return True
        except ValueError:
            pass

        machine = socket.gethostname().lower().removesuffix(".local")
        return (name in (machine, machine + ".local")
                or name in tailnet_names())

    def _address(self) -> str:
        """Where the browser is: through the tunnel, the address the
        service says it came from, never this machine's, which the
        tunnel's own program connects from."""

        public = self.server.session.tunnel.host
        host = self.headers.get("Host", "").lower()
        through = ((public and host in (
            (public,) if ":" in public else (public, public + ":443")))
                   or host in own_hosts()
                   or not self._host_allowed(host))
        if through:
            given = (self.headers.get("CF-Connecting-IP")
                     or self.headers.get("X-Forwarded-For", "")
                     .split(",")[0]).strip()
            try:
                return str(ipaddress.ip_address(given))
            except ValueError:
                return "through the tunnel"
        return self.client_address[0]

    def _same_site(self) -> bool:
        host = self.headers.get("Host", "")
        if not self._host_allowed(host):
            return False

        origin = self.headers.get("Origin")
        return origin is None or urlparse(origin).netloc == host

    def _cookie(self) -> str:
        """The token this browser was given, if it was given one."""

        try:
            jar = SimpleCookie(self.headers.get("Cookie", ""))
        except CookieError:
            return ""
        morsel = jar.get(self.server.cookie_name)
        return morsel.value if morsel else ""

    def _authorized(self, query: dict) -> bool:
        """Whether this request may use Flash.

        The token arrives one of three ways: in the link Flash printed,
        in a header the page adds, or in the cookie the link left behind,
        which is what lets a reload work once the page has taken the
        token out of the address bar.
        """

        if not self._same_site():
            return self._device_elsewhere()

        # A signed-in browser, by its cookie. Anything else has to show
        # the token: in the link, a header, or a cookie from before
        # browsers were signed in one by one.
        access = self.server.session.access
        cookie = self._cookie()
        people.set_acting(None)
        self.for_extension = ""
        # A paired device sends its key in a header: it keeps no cookies.
        for key in (cookie, self.headers.get("X-Flash-Device", "")):
            found = access.browser(key, self._address(),
                                   self.headers.get("User-Agent", ""))
            if found is None:
                continue
            person = found.get("person") or people.OWNER
            if person != people.OWNER and not (
                    people.enabled() and people.known(person)):
                # Someone taken off the team, or a team turned off.
                continue
            self.browser = key
            # What this request does, it does for that person.
            self._acts_for(person, found)
            return True
        self.browser = ""
        # A program of an extension's, at work on someone's turn: them.
        person, extension = access.token_person(
            self.headers.get("X-Flash-Token"))
        if person:
            if not people.enabled():
                return False
            if person == people.GUEST:
                # Asked by voice, or by a visitor: a word to the extension's
                # own device, and nothing else.
                if self.command != "POST" or \
                        self.path.split("?")[0] != "/api/command":
                    return False
            elif not people.known(person):
                return False
            people.set_acting(person)
            self.for_extension = extension
            return True
        if any(access.token_matches(given) for given in (
            self.headers.get("X-Flash-Token"),
            query.get("token", [""])[0],
            cookie,
        )):
            # Flash's own link is the owner's.
            people.set_acting(people.OWNER)
            return True
        return False

    def _device_elsewhere(self) -> bool:
        """A paired device (a watch, a robot) through an address Flash
        was not told of: a tunnel its owner runs, say.

        Its key is what lets it in, as anywhere. The check on the name
        stops a page on another site from reaching Flash, and such a
        page never has a device's key; a browser also says where a
        request comes from, which a device does not. So only a device's
        key, with no Origin, is let in under a name Flash doesn't know.
        """

        people.set_acting(None)
        key = self.headers.get("X-Flash-Device", "")
        if not key or self.headers.get("Origin") is not None:
            return False
        about = self.server.session.access.about(key)
        if DEVICE_AGENT not in about.get("agent", ""):
            return False
        person = about.get("person") or people.OWNER
        if person != people.OWNER and not (
                people.enabled() and people.known(person)):
            # Someone taken off the team, or a team turned off.
            return False
        if self.server.session.access.browser(
                key, self._address(), self.headers.get("User-Agent", "")
        ) is None:
            return False
        self.browser = key
        self.for_extension = ""
        self._acts_for(person, about)
        return True

    # The extension whose program this request is from, when it came with a
    # token for one person's turn.
    for_extension = ""

    @staticmethod
    def _acts_for(person: str, about: dict) -> None:
        """This request's work is for PERSON; one from a device everyone
        uses (ABOUT it) is for nobody until a voice says who is there."""

        if shared_device(about):
            people.set_acting(people.GUEST, str(about.get("id") or ""))
        else:
            people.set_acting(person)

    def _may_get(self, path: str, query: dict) -> bool:
        """Whether whoever asks may have what is at PATH. The page itself,
        and what no person's things are in, is for anyone signed in."""

        if not people.enabled() or people.current() in (None, people.OWNER):
            return True
        if people.own_folder_only() and path.startswith((
                "/ext/", "/api/browser/", "/api/device-screen/",
                "/api/device-file")):
            return False
        session = self.server.session
        if people.device() or not people.known(people.current() or ""):
            return path in DEVICE_GETS
        if path.startswith("/api/files/"):
            file_id, _, more = path.removeprefix("/api/files/").partition("/")
            # Drawn as a picture by a browser here, a page someone attached
            # could show any file on this computer.
            return more != "export" and rules_of_access.may_open_kept(file_id)
        if path.startswith("/api/device-screen/"):
            return rules_of_access.has_panel("devices")
        if path.startswith("/api/browser/"):
            return session.browser_is_mine()
        return True

    def _unknown_host(self) -> str:
        """The name asked for, when it isn't one Flash answers to."""

        host = self.headers.get("Host", "")
        return "" if self._host_allowed(host) else host

    # Responses ------------------------------------------------------

    def _send(
        self,
        status: int,
        body: bytes,
        kind: str,
        headers: Optional[dict] = None,
    ) -> None:
        self.send_response(status)
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        # A request answered before its body was read (refused, too
        # large) leaves that body on the connection, where it would be
        # read as the start of the next request: hang up instead.
        unread = self.command == "POST" and not self._body_read
        if unread:
            self.send_header("Connection", "close")
            self.close_connection = True
        if self.server.closing.is_set():
            # A server replaced after a LAN switch still answers what
            # arrives on a connection the browser kept open, then hangs
            # up, so the browser's next request reaches the new one.
            self.send_header("Connection", "close")
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        if "Cache-Control" not in (headers or {}):
            self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        if self.server.closing.is_set():
            self.close_connection = True
        self.wfile.write(body)

    def _json(self, value: Any, status: int = HTTPStatus.OK) -> None:
        keep = self._device_extension()
        if keep is not None:
            # A device shows a reply as it comes: its voice cues ("[warm]")
            # stay out, all but its own extension's.
            value = humanvoice.uncued(value, keep)
        self._send(status, json.dumps(value).encode(), "application/json")

    def _device_extension(self) -> Optional[str]:
        """As Session.device_extension(), for whoever asked: None for a
        page."""

        session = getattr(self.server, "session", None)
        if session is None or not getattr(self, "browser", ""):
            return None
        return session.device_extension(self.browser)

    def _music_stream(self, query: dict) -> None:
        from . import player

        key = (query.get("k") or [""])[0]
        form = "mp3" if (query.get("as") or [""])[0] == "mp3" else "pcm"
        process = player.stream(key, form)
        if process is None or process.stdout is None:
            self._json({"error": "not playing"}, HTTPStatus.NOT_FOUND)
            return
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "audio/mpeg" if form == "mp3" else
                         f"audio/L16;rate={player.RATE};channels=1")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        ran_out = False
        first = True
        try:
            while True:
                piece = process.stdout.read(8192)
                if not piece:
                    ran_out = process.wait(timeout=5) == 0
                    break
                self.wfile.write(piece)
                if first:
                    # Sound is on its way: the player's clock starts.
                    first = False
                    player.flowing(key)
        except (OSError, subprocess.SubprocessError):
            pass
        finally:
            if process.poll() is None:
                process.kill()
            player.finished(key, ran_out)

    def _widget_feed(self, query: dict) -> None:
        from . import widgets

        origin = self.headers.get("Origin")
        if origin is not None and not self._same_site():
            # A page elsewhere never has the key; it is turned away all
            # the same.
            self._refuse()
            return
        if not widgets.key_matches((query.get("k") or [""])[0]):
            self._json({"error": "This widget link no longer works: copy "
                                 "a new one from the Flash app."},
                       HTTPStatus.FORBIDDEN)
            return
        try:
            found = widgets.feed((query.get("w") or [""])[0])
        except (OSError, widgets.WidgetError) as exc:
            self._json({"error": str(exc)}, HTTPStatus.INTERNAL_SERVER_ERROR)
            return
        self._json(found)

    def _device_file(self, query: dict) -> None:
        """A file offered to the device asking, with its own key."""

        from . import device_files

        key = (query.get("k") or [""])[0]
        about = self.server.session.access.about(self.browser)
        found = device_files.opened(key, str(about.get("id") or ""))
        if found is None:
            self._json({"error": "not found"}, HTTPStatus.NOT_FOUND)
            return
        path, size = found
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(size))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        count = 0
        try:
            with path.open("rb") as f:
                while piece := f.read(16384):
                    self.wfile.write(piece)
                    count += len(piece)
                    device_files.sent(key, count)
        except OSError:
            pass

    def _refuse(self) -> None:
        host = self._unknown_host()
        if host:
            # Said, not just refused, and not as a sign-out: a device
            # told "forbidden" forgets its key.
            self._json({"error": misdirected(host, self.server.lan)},
                       HTTPStatus.MISDIRECTED_REQUEST)
            return
        self._json({"error": "forbidden"}, HTTPStatus.FORBIDDEN)

    def _refuse_page(self) -> None:
        """A page, not JSON, for a person who opened a stale link."""

        host = self._unknown_host()
        if host:
            self._send(HTTPStatus.MISDIRECTED_REQUEST, MISDIRECTED_PAGE.format(
                said=html.escape(misdirected(host, self.server.lan))).encode(),
                "text/html; charset=utf-8")
            return
        if people.enabled():
            # Shared by a team: a way in with a name and a password.
            self._send(HTTPStatus.FORBIDDEN, TEAM_PAGE.encode(),
                       "text/html; charset=utf-8")
            return
        gone = self.server.session.access.signed_out(self._cookie())
        page = SIGNED_OUT_PAGE if gone else EXPIRED_PAGE
        self._send(HTTPStatus.FORBIDDEN, page.encode(),
                   "text/html; charset=utf-8")

    # Routes ---------------------------------------------------------

    def do_GET(self) -> None:
        url = urlparse(self.path)
        query = parse_qs(url.query)
        people.set_acting(None)

        if url.path in ("/signin", "/join"):
            # A team's way in: no key yet, so nothing else is shown.
            if not self._same_site():
                self._refuse()
                return
            if not people.enabled():
                self._refuse_page()
                return
            self._send(HTTPStatus.OK, TEAM_PAGE.encode(),
                       "text/html; charset=utf-8")
            return

        if url.path.startswith("/tunnel-check/"):
            # Flash asking itself through a new tunnel: the code it gave
            # comes back, and nothing else is told.
            given = url.path.removeprefix("/tunnel-check/")
            wanted = self.server.session.tunnel_nonce
            if wanted and hmac.compare_digest(given, wanted):
                self._send(HTTPStatus.OK, wanted.encode(),
                           "text/plain; charset=utf-8")
            else:
                self._refuse()
            return

        if url.path == "/oauth/google":
            # Google, sending the browser back after signing in: the
            # state Flash made is the proof, as the page's cookie may be
            # for another name for this computer.
            from . import calendars

            try:
                calendars.google_finish(
                    (query.get("code") or [""])[0],
                    (query.get("state") or [""])[0])
                said = ("Google Calendar is connected. You can close this "
                        "tab.")
                self.server.session.hub.publish({"type": "calendar"})
            except (calendars.CalendarError, httpx.HTTPError) as exc:
                said = f"Google Calendar did not connect: {exc}"
            self._send(HTTPStatus.OK, OAUTH_PAGE.format(
                said=html.escape(said)).encode(),
                "text/html; charset=utf-8")
            return

        if url.path == "/api/music/stream":
            # What Flash's own player plays, to Flash Bot or the Music app:
            # only with the key made for this song, as neither signs in.
            self._music_stream(query)
            return

        if url.path == "/api/widgets/feed":
            # A phone's widgets, which run apart from the app that signed
            # in: the widget link's key reads widgets and nothing else.
            self._widget_feed(query)
            return

        if url.path == "/servers":
            # The Flash servers page. Coming back to it from another
            # server's page brings no cookie, so the page itself is shown
            # to anyone here; its list is asked for with the cookie.
            if not self._same_site():
                self._refuse()
                return
            self._send(HTTPStatus.OK, SERVERS_PAGE.read_bytes(),
                       "text/html; charset=utf-8",
                       {"X-Frame-Options": "DENY"})
            return

        name = url.path.removeprefix("/static/")
        if name in STATIC and url.path.startswith("/static/"):
            if not self._same_site():
                self._refuse()
                return
            self._send(HTTPStatus.OK, (WEB_DIR / name).read_bytes(),
                       STATIC[name])
            return

        if not self._authorized(query):
            if PAGE_PATHS.match(url.path):
                self._refuse_page()
            else:
                self._refuse()
            return

        if not self._may_get(url.path, query):
            self._refuse()
            return

        if url.path.startswith("/voice-sounds/"):
            # Voice mode's own small sounds (voicesounds.py).
            from . import voicesounds

            wanted = url.path.removeprefix("/voice-sounds/") \
                .removesuffix(".wav")
            if wanted not in voicesounds.SOUNDS:
                self._json({"error": "not found"}, HTTPStatus.NOT_FOUND)
                return
            self._send(HTTPStatus.OK, voicesounds.make(wanted), "audio/wav",
                       {"Cache-Control": "private, max-age=86400"})
            return

        if url.path.startswith("/extension-icon/"):
            # An installed extension's own picture ("icon" in its
            # manifest), drawn on the Extensions page. A picture can't
            # run anything here, whatever it holds.
            wanted = unquote(url.path.removeprefix("/extension-icon/"))
            ext = next((e for e in extensions.installed()
                        if e.name == wanted), None)
            if ext is None or ext.icon is None or not ext.icon.is_file():
                self._json({"error": "not found"}, HTTPStatus.NOT_FOUND)
                return
            kinds = {".png": "image/png", ".jpg": "image/jpeg",
                     ".jpeg": "image/jpeg", ".webp": "image/webp",
                     ".svg": "image/svg+xml"}
            self._send(HTTPStatus.OK, ext.icon.read_bytes(),
                       kinds.get(ext.icon.suffix.lower(),
                                 "application/octet-stream"),
                       {"Content-Security-Policy":
                        "default-src 'none'; style-src 'unsafe-inline'; "
                        "sandbox",
                        "X-Content-Type-Options": "nosniff"})
            return

        if url.path.startswith("/ext/"):
            # An extension's web folder: its stylesheet, script, panels.
            name, _, rest = url.path.removeprefix("/ext/").partition("/")
            found = ext_ui.web_file(name, unquote(rest))
            if found is None:
                self._json({"error": "not found"}, HTTPStatus.NOT_FOUND)
            else:
                self._send(HTTPStatus.OK, *found)
            return

        if PAGE_PATHS.match(url.path):
            # The page. Opened with the token rather than as a signed-in
            # browser, it signs this browser in: a cookie with a key of
            # its own, HttpOnly so no script can read it, SameSite=Strict
            # so no other site's request carries it, and no expiry, so it
            # goes when the browser closes. A new server knows none of
            # the old keys, unless browsers are remembered: then the
            # cookie lasts REMEMBER_DAYS, renewed each time the page
            # opens, and the next Flash knows it from the file.
            headers = {}
            key = self.browser
            if not key:
                key = self.server.session.access.sign_in(
                    self._address(),
                    self.headers.get("User-Agent", ""),
                )
                self.server.session.hub.publish({"type": "browsers"})
            if not self.browser or remembering():
                lasts = (
                    f"; Max-Age={REMEMBER_DAYS * 86400}"
                    if remembering() else ""
                )
                headers["Set-Cookie"] = (
                    f"{self.server.cookie_name}={key}; Path=/; "
                    f"HttpOnly; SameSite=Strict{lasts}"
                )
            self._send(
                HTTPStatus.OK, PAGE.read_bytes(), "text/html; charset=utf-8",
                headers,
            )
        elif url.path == "/api/servers":
            try:
                self._json(self._servers({}))
            except ValueError as exc:
                self._json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
        elif url.path == "/api/wake":
            # A sleeping device, as it checks: whether it is wanted.
            from . import wake

            about = self.server.session.access.about(self.browser)
            self._json(wake.take(str(about.get("id") or "")))
        elif url.path == "/api/device-file":
            self._device_file(query)
        elif url.path == "/api/state":
            self._json(self.server.session.state(
                lite=query.get("lite", [""])[0] == "1"
            ))
        elif url.path == "/api/events":
            self._events()
        elif url.path.startswith("/api/files/") and url.path.endswith(
                "/board"):
            self._board(
                url.path.removeprefix("/api/files/").removesuffix("/board"),
                query.get("format", [""])[0],
            )
        elif url.path.startswith("/api/files/") and url.path.endswith(
                "/export"):
            self._export(
                url.path.removeprefix("/api/files/").removesuffix("/export"),
                query.get("format", [""])[0],
            )
        elif url.path.startswith("/api/device-screen/"):
            self._device_screen(url.path.removeprefix("/api/device-screen/"))
        elif url.path.startswith("/api/files/"):
            self._file(url.path.removeprefix("/api/files/"),
                       download=query.get("download", [""])[0] == "1",
                       design=query.get("design", [""])[0] == "1")
        elif url.path.startswith("/api/tile/"):
            # The map's tiles, through Flash: named and kept, as the tile
            # servers ask.
            from . import maps

            try:
                z, x, y = (
                    int(p)
                    for p in url.path.removeprefix("/api/tile/")
                    .removesuffix(".png")
                    .split("/")
                )
                self._send(HTTPStatus.OK, maps.tile(z, x, y), "image/png",
                           {"Cache-Control": "private, max-age=604800"})
            except (ValueError, maps.MapsError):
                self._send(HTTPStatus.NOT_FOUND, b"", "image/png")
        elif url.path == "/api/geocode":
            from . import maps

            try:
                self._json(maps.geocode(query.get("q", [""])[0])[0])
            except maps.MapsError as exc:
                self._json({"error": str(exc)}, HTTPStatus.NOT_FOUND)
        elif url.path == "/api/route":
            # the road or path between a map block's places, for it to draw
            from . import maps

            try:
                points = [
                    tuple(float(x) for x in p.split(",")[:2])
                    for p in query.get("points", [""])[0].split(";")
                    if p
                ]
                self._json(maps.line(points,
                                     query.get("mode", ["driving"])[0]))
            except (ValueError, maps.MapsError) as exc:
                self._json({"error": str(exc)}, HTTPStatus.NOT_FOUND)
        elif url.path == "/api/structure":
            # A protein or molecule for the 3D viewer in a reply, fetched
            # here (and kept), so the page needs no other site.
            from . import science

            try:
                fmt, text = science.structure(query.get("kind", [""])[0],
                                              query.get("id", [""])[0])
            except science.ScienceError as exc:
                self._json({"error": str(exc)}, HTTPStatus.NOT_FOUND)
            else:
                self._json({"format": fmt, "data": text})
        elif url.path == "/api/background":
            self._json(_seen_background(self.server.session))
        elif url.path == "/api/agents":
            self._json({"agents": self.server.session.agent_list(
                query.get("chat", [""])[0]
            )})
        elif url.path == "/api/search":
            self._json({"results": self.server.session.search(
                query.get("q", [""])[0]
            )})
        elif url.path == "/api/qr":
            # The link signs in whoever opens it as the owner: anyone else
            # gets the address, and signs in with their own name.
            owner = people.current() in (None, people.OWNER)
            if owner and self._at_this_computer() and self.server.session.lan:
                self.server.session.pairing.announce(self.server.port, 60)
            self._json(phone_link(self.server, owner))
        elif url.path.startswith("/api/browser/") and \
                not self.server.session.browser_is_mine():
            self._refuse()
        elif url.path == "/api/browser/live":
            self._browser_live(query)
        elif url.path == "/api/browser/frame":
            # The agent's browser as it is now, for the user watching or
            # driving it.
            from . import browser

            frame = browser.live_frame()
            if frame:
                self._send(HTTPStatus.OK, frame, "image/jpeg")
            else:
                self._json({"error": "no browser open"},
                           HTTPStatus.NOT_FOUND)
        else:
            self._json({"error": "not found"}, HTTPStatus.NOT_FOUND)

    # Whether this request's body has been read off the connection.
    _body_read = True

    def do_POST(self) -> None:
        # Uninstall itself must reserve an idle maintenance window. Its
        # dedicated authenticated endpoint does not count as occupied work.
        if self.path == "/api/uninstall":
            self._post_request()
            return
        with maintenance.activity() as admitted:
            if not admitted:
                self._body_read = False
                self._json({"error": "Flash is installing an update. "
                            "Try again after it restarts."},
                           HTTPStatus.SERVICE_UNAVAILABLE)
                return
            self._post_request()

    def _post_request(self) -> None:
        url = urlparse(self.path)
        self._body_read = False

        people.set_acting(None)
        # A deliberately independent, narrowly scoped speech bearer.
        # It cannot authenticate to any chat, device or command endpoint.
        if url.path in speechworker.PATHS:
            self.browser = ""
            self._shared_speech(url)
            return
        # Pairing is how a device gets its key, so it cannot have one
        # yet: the code it sends is what lets it in. Nor can a person on
        # a team signing in or joining.
        pairing = url.path == "/api/pair" and self._same_site()
        if url.path in ("/api/signin", "/api/join") and self._same_site():
            self._team_sign_in(url.path)
            return
        if not pairing and not self._authorized({}):
            self._refuse()
            return

        # JSON only. An HTML form on another site can post to any
        # address, but not as JSON, and a script there that tries is
        # stopped by the browser before the request is sent.
        kind = self.headers.get("Content-Type", "").split(";")[0].strip()
        if kind != "application/json":
            self._json({"error": "expected JSON"},
                       HTTPStatus.UNSUPPORTED_MEDIA_TYPE)
            return

        length = int(self.headers.get("Content-Length") or 0)
        limit = {
            "/api/upload": MAX_RECORDING_BODY,
            "/api/voice/hear": MAX_VOICE_BODY,
            "/api/pronounce": MAX_VOICE_BODY,
            "/api/voice/live": MAX_VOICE_BODY,
            "/api/voice/wake": MAX_VOICE_BODY,
            # The lines read to learn a voice, all at once.
            "/api/voice/print": MAX_VOICE_BODY * 2,
            "/api/voice/identify": MAX_VOICE_BODY,
            "/api/voice/enroll": MAX_VOICE_BODY * 2,
        }.get(url.path, MAX_BODY_BYTES)
        if length > limit:
            self._json(
                {"error": "too large"}, HTTPStatus.REQUEST_ENTITY_TOO_LARGE
            )
            return

        try:
            raw = self.rfile.read(length)
            self._body_read = True
            body = json.loads(raw or b"{}")
            if not isinstance(body, dict):
                raise ValueError("expected an object")
            self._json(self._post(url.path, body))
        except (BrokenPipeError, ConnectionResetError):
            # The page went away before its answer: nothing to tell it.
            self.close_connection = True
        except KeyError:
            self._json({"error": "not found"}, HTTPStatus.NOT_FOUND)
        except (ValueError, calls.CallError) as exc:
            self._json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
        except Exception as exc:
            if url.path not in ("/api/voice/hear", "/api/voice/live",
                                "/api/voice/say"):
                raise
            logging.getLogger(__name__).warning(
                "Voice request %s failed: %s", url.path, type(exc).__name__)
            self._json({"error": "Flash could not finish processing speech "
                        "on this computer. Try again, or check Voice models "
                        "and Remote speech in Settings."},
                       HTTPStatus.INTERNAL_SERVER_ERROR)

    def _shared_speech(self, url) -> None:
        def reply(status, data):
            self._send(status, json.dumps(data).encode(), "application/json")

        # No browser-origin calls, no cookies, no query credentials, no
        # Flash device or session token accepted here.
        key = speechworker.web_key()
        if not key:
            reply(404, {"error": "speech sharing is off"})
            return
        if (url.query or self.headers.get("Origin") is not None or
                not speechworker.authorized(
                    key, self.headers.get("Authorization", ""))):
            reply(401, {"error": "speech connection key required"})
            return
        if (self.headers.get_content_type() != "application/json"
                or self.headers.get("Transfer-Encoding")):
            reply(415, {"error": "expected a sized JSON request"})
            return
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            length = -1
        if not 0 < length <= speechworker.body_limit(url.path):
            reply(413, {"error": "invalid request size"})
            return
        try:
            data = json.loads(self.rfile.read(length))
            self._body_read = True
        except (TypeError, ValueError):
            reply(400, {"error": "invalid speech input"})
            return
        status, result = speechworker.process(url.path, data)
        reply(status, result)

    def _from_voice(self, body: dict) -> dict:
        """Where words said out loud came from, for the turn they are in:
        as /api/send works it out, without what is on a device's screen."""

        device = self.server.session.access.about(self.browser)
        paired = DEVICE_AGENT in device.get("agent", "")
        kind = device_kind(device.get("product", "")) if paired else ""
        return {
            "from": "robot" if kind == "robot" else "voice",
            "device": device.get("id", ""),
            "name": device.get("name", "") or kind,
            **({"paired": True, "kind": kind, "ext": device.get("ext", ""),
                "product": device.get("product", ""),
                "called": device.get("name", "")
                or device_product(device.get("agent", ""))}
               if paired else {}),
            **({"person": people.current()}
               if people.enabled() and people.current() else {}),
        }

    def _live_line(self, session: "Session", body: dict, words: str,
                   pcm: bytes = b"") -> dict:
        """The words so far of a sentence said with the whiteboard up."""

        if people.device():
            # At a device everyone uses, whose words they are is only known
            # once all of them are heard.
            return {}
        try:
            quiet = max(0.0, float(body.get("quiet") or 0))
        except (TypeError, ValueError):
            quiet = 0.0
        return session.hear_line(
            str(body.get("chat") or ""), str(body.get("id") or "")[:32],
            words, quiet=quiet, board=bool(body.get("board")), pcm=pcm,
            asked_from=self._from_voice(body), note=body.get("voice_note"))

    def _team_sign_in(self, path: str) -> None:
        """Sign a person on a team in, by name and password or with an
        invite: the same cookie a browser gets from Flash's link, kept
        for that person."""

        self._body_read = False
        kind = self.headers.get("Content-Type", "").split(";")[0].strip()
        length = int(self.headers.get("Content-Length") or 0)
        if kind != "application/json" or length > 4096:
            self._json({"error": "expected a little JSON"},
                       HTTPStatus.BAD_REQUEST)
            return
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
            self._body_read = True
            if not isinstance(body, dict):
                raise ValueError
        except ValueError:
            self._json({"error": "expected JSON"}, HTTPStatus.BAD_REQUEST)
            return
        address = self._address()
        session = self.server.session
        try:
            # Verify the password and issue its session under one lock.
            # A concurrent reset cannot issue a key for an old password
            # with the newly reset credential generation.
            with people._lock:
                if path == "/api/join":
                    person = people.join(body.get("code"), body.get("name"),
                                         body.get("password"), address)
                else:
                    person = people.sign_in(body.get("name"),
                                            body.get("password"), address)
                key = session.access.sign_in(
                    address, self.headers.get("User-Agent", ""),
                    person=person)
        except people.TeamError as exc:
            self._json({"error": str(exc)}, HTTPStatus.FORBIDDEN)
            return
        session.hub.publish({"type": "browsers"})
        if path == "/api/join":
            session.hub.publish({"type": "people"})
        lasts = f"; Max-Age={REMEMBER_DAYS * 86400}" if remembering() else ""
        self._send(HTTPStatus.OK, json.dumps({"ok": True}).encode(),
                   "application/json", {
                       "Set-Cookie": f"{self.server.cookie_name}={key}; "
                       f"Path=/; HttpOnly; SameSite=Strict{lasts}"})

    def _at_this_computer(self) -> bool:
        """Whether whoever asks is the owner of this Flash, in a browser on
        its own computer."""

        name = self.headers.get("Host", "").rpartition(":")[0].strip("[]")
        about = self.server.session.access.about(self.browser)
        return (name.lower() in ("127.0.0.1", "localhost", "::1")
                and _is_loopback(self.client_address[0])
                and DEVICE_AGENT not in about.get("agent", "")
                and _runs_this_computer())

    def _uninstall(self, body: dict) -> dict:
        from . import uninstall_ui

        # Same-site cookie, not an extension/device/API token. Require the
        # actual loopback browser and refuse forwarded/tunneled requests.
        host = self.headers.get("Host", "")
        about = self.server.session.access.about(self.browser)
        if (not self._at_this_computer() or not _is_loopback(self._address())
                or self.headers.get("Origin") != f"http://{host}"
                or self.headers.get("Sec-Fetch-Site", "same-origin")
                != "same-origin"
                or not self.browser or self._cookie() != self.browser
                or self.for_extension or people.device()
                or people.current() != people.OWNER
                or not about or about.get("app") or about.get("product")
                or about.get("ext") or DEVICE_AGENT in about.get("agent", "")
                or any(self.headers.get(key) is not None for key in (
                    "X-Flash-Token", "X-Flash-Device", "Forwarded",
                    "X-Forwarded-For", "X-Forwarded-Host",
                    "X-Forwarded-Proto", "X-Real-IP", "CF-Connecting-IP"))):
            raise ValueError("Uninstall is only available to the owner "
                             "in a signed-in browser on this computer.")
        return uninstall_ui.request(self.server.session, self.browser, body)

    def _reading_now(self, body: dict) -> dict:
        """A page on this computer reads something aloud, holds it or is
        over with it: a press on the headphones, or a media key, is its
        meanwhile (nowplaying.py)."""

        from . import nowplaying

        if not self._at_this_computer() or not nowplaying.usable():
            return {"keys": False}
        hub = self.server.session.hub

        def pressed(page: str, verb: str) -> None:
            hub.publish({"type": "reading-do", "page": page, "do": verb})

        nowplaying.reading(str(body.get("page") or "")[:40],
                           str(body.get("title") or ""),
                           body.get("paused") is True, pressed)
        return {"keys": True}

    def _servers(self, body: dict) -> dict:
        """The Flash servers page: other Flashes, added and opened from
        this one (servers.py). Each opens on this computer, signed in as
        its owner is there, so only they use the list, and only here."""

        if not self._at_this_computer():
            raise ValueError("Other Flash servers are opened on the "
                             "computer this Flash runs on, by its owner.")
        what = str(body.get("do") or "list")
        one = str(body.get("id") or "")
        given: dict[str, Any] = {
            "agent": self.headers.get("User-Agent", "")[:AGENT_CHARS],
            "port": DEFAULT_PORT, "own_token": self.server.token,
            "clear": bool(body.get("clear")),
        }
        if what == "discover":
            return {"nearby": servers.discover(
                PAIR_BEACON_PORT, set(lan_addresses(every=True)))}
        if what == "confirm":
            return servers.pairing_status(one)
        if what == "preview":
            return servers.preview(str(body.get("link") or ""),
                                   port=DEFAULT_PORT,
                                   own_token=self.server.token)
        if what in ("add", "again"):
            link = str(body.get("link") or "")
            try:
                made = (servers.add(link, str(body.get("name") or ""),
                                    **given) if what == "add"
                        else servers.sign_in_again(one, link, **given))
            except servers.InTheClear as exc:
                if what == "again":
                    raise
                return {"in_the_clear": str(exc)}
            return {"id": made["id"], "paired": made.get("paired", False),
                    "name": servers.get(made["id"])["name"],
                    "servers": servers.listing(),
                    "app": sys.platform != "darwin",
                    "url": servers.open_link(made["id"], made["path"])}
        if what == "open":
            return {"url": servers.open_link(one)}
        if what == "window":
            link = servers.open_link(one)
            if sys.platform == "darwin" or not _app_window(link):
                webbrowser.open(link)
            return {"ok": True}
        if what == "check":
            return {"states": servers.check()}
        if what == "rename":
            servers.rename(one, str(body.get("name") or ""))
        elif what == "remove":
            servers.remove(one)
        elif what != "list":
            raise ValueError("unknown request")
        return {"servers": servers.listing(),
                "app": sys.platform != "darwin"}

    def _post(self, path: str, body: dict) -> dict:
        session = self.server.session

        if people.own_folder_only() and path not in (
                "/api/send", "/api/answer", "/api/command", "/api/upload",
                "/api/voice/hear", "/api/voice/live", "/api/voice/say",
                "/api/voice/words", "/api/pronounce"):
            raise ValueError("This account is limited to its own folder.")
        if people.enabled() and people.current() == people.GUEST \
                and path not in DEVICE_POSTS:
            raise ValueError("Not from a device everyone uses.")
        if path == "/api/voice/state" and people.device():
            pass
        elif (
            path
            in (
                "/api/voice/print",
                "/api/voice/wake-teach",
                "/api/voice/hook",
                "/api/voice/state",
                "/api/voice/identify",
                "/api/voice/people",
                "/api/voice/enroll",
                "/api/voice/hint",
            )
            and not people.is_admin()
        ):
            # Voices Flash knows, and the wake word, are this computer's.
            raise ValueError("Only the owner of this Flash or an admin can "
                             "do that.")

        if path == "/api/pair":
            paired = session.pairing.take_for(str(body.get("code", "")))
            if paired is None:
                raise ValueError(
                    "That code did not work. Make a new one on the computer."
                )
            extension, whose = paired
            name = " ".join(str(body.get("name") or "").split())[:40]
            agent = self.headers.get("User-Agent", "")
            if DEVICE_AGENT not in agent:
                agent = f"{DEVICE_AGENT}1"
            # "kind": "app" from one that is software, not a device: the
            # Devices page lists it with the apps.
            key = session.access.sign_in(
                self._address(), f"{agent.split()[0]} {name}".strip(),
                device_product(agent), extension, person=whose,
                app=str(body.get("kind") or "").strip().lower() == "app")
            session.hub.publish({"type": "browsers"})
            session.hub.publish({"type": "paired", "name": name,
                                 "extension": extension})
            return {"key": key}

        if path == "/api/servers":
            return self._servers(body)

        if path == "/api/uninstall":
            return self._uninstall(body)

        if path == "/api/wake":
            # Wake a sleeping device: {"device": its id or name, "why"}.
            return command(session, {"name": "device-wake",
                                     "arg": str(body.get("device") or ""),
                                     "why": str(body.get("why") or "")},
                           self.browser)

        if path == "/api/send" and people.device():
            return self._said_at_device(session, body)

        if path == "/api/send":
            chat_id = str(body.get("chat") or "")
            chat = (
                session.chat(chat_id) if chat_id else session.new_chat()
            )
            # Only for a turn about to start: a message steered into one
            # running has it to no turn.
            if body.get("voice") and body.get("voice_note") and \
                    not (chat.busy or chat.queued):
                session.voice_notes[chat.id] = humanvoice.note_for(
                    body["voice_note"])
            device = session.access.about(self.browser)
            paired = DEVICE_AGENT in device.get("agent", "")
            kind = device_kind(device.get("product", "")) if paired else ""
            # A paired device's own: which extension's it is, and what was
            # on its screen as it was spoken to (asked_on), for the model.
            mine = {
                "paired": True,
                "kind": kind,
                "ext": device.get("ext", ""),
                "product": device.get("product", ""),
                # the user's name for it, else the one it paired with
                "called": device.get("name", "")
                or device_product(device.get("agent", "")),
                "screen": asked_on.screen(body.get("screen"),
                                          device.get("id", "")),
            } if paired else {}
            # Who said it, when it was said: kept from when it was heard
            # (voiceprint). Typed on this page, it is the owner's.
            speaker = _not_the_one_signed_in(
                _speaker_for(body)) if body.get("voice") else None
            sent = session.send(
                chat, str(body.get("text", "")),
                mode=str(body.get("mode") or ""),
                chess=_chess_game_of(chat, body.get("chess")),
                files=[str(f) for f in body.get("files") or []],
                heard=bool(body.get("voice")),
                deep=_deep_of(body.get("deep")),
                asked_from={
                    "from": "robot" if kind == "robot" else
                    "voice" if body.get("voice") else "typed",
                    "device": device.get("id", ""),
                    "name": device.get("name", "") or kind,
                    **mine,
                    **({"speaker": speaker} if speaker else {}),
                    # Who on a team sent it: the turn is theirs.
                    **({"person": people.current()}
                       if people.enabled() and people.current() else {}),
                },
            )
            return {"chat": chat.id, **sent}

        if path == "/api/pronounce":
            # A phrase said aloud, judged by its sound; a tutor's say step is
            # measured with it.
            from . import pronounce, tutor

            def flash_says(word: str) -> bytes:
                wav, why = voice.synthesize(word)
                return b"" if why else wav

            try:
                pcm = base64.b64decode(str(body.get("audio") or ""))
                said = pronounce.assess(str(body.get("text") or ""),
                                        str(body.get("lang") or "en-US"), pcm,
                                        flash_says)
            except pronounce.PronounceError as exc:
                raise ValueError(str(exc)) from None
            if body.get("subject") and body.get("id"):
                said["measured"] = tutor.spoken(str(body["subject"]),
                                                str(body["id"]), said["score"])
                session.hub.publish(
                    {
                        "type": "course-changed",
                        "subject": tutor._key(str(body["subject"])),
                    }
                )
            return said

        if path == "/api/btw":
            chat_id = str(body.get("chat") or "")
            chat = (
                session.chat(chat_id) if chat_id else session.new_chat()
            )
            return {
                "chat": chat.id,
                "id": session.btw(chat, str(body.get("text", ""))),
            }

        if path == "/api/debate":
            chat_id = str(body.get("chat") or "")
            chat = (
                session.chat(chat_id) if chat_id else session.new_chat()
            )
            return {
                "chat": chat.id,
                "id": session.debate(
                    chat, str(body.get("text", "")),
                    continues=str(body.get("continues") or ""),
                    steer=str(body.get("steer") or ""),
                    models=list(body.get("models") or []),
                    rounds=_int(body.get("rounds")),
                    until=body.get("until") or ""),
            }

        if path.startswith("/api/browser/") and \
                not session.browser_is_mine():
            raise ValueError("The agent's browser is at work for someone "
                             "else.")

        if path == "/api/browser/control":
            # The user takes the agent's browser, or hands it back. A chat
            # whose turn it stops hears which, and where it was left.
            from . import browser

            chat_id = str(body.get("chat") or "")
            try:
                said = browser.take_control(
                    bool(body.get("on")), chat_id,
                    quiet=bool(body.get("quiet")))
            except browser.PageProblem as exc:
                raise ValueError(str(exc)) from None
            if chat_id in session.chats and session.chat(chat_id).busy:
                chat = session.chat(chat_id)
                note = ("You took over Flash's browser. Flash waits until "
                        "you hand it back." if said["taken"] else
                        f"You handed the browser back, at {said['url']}.")
                session.emit(chat, {"type": "note", "text": note})
            return said

        if path == "/api/browser/open":
            # The user's own way in: the browser, at an address or at what
            # they want to look up, theirs from the start.
            from . import browser

            try:
                return browser.show_page(
                    str(body.get("text") or ""), str(body.get("chat") or ""),
                    local=people.current() in (None, people.OWNER))
            except browser.PageProblem as exc:
                raise ValueError(str(exc)) from None
            except Exception as exc:  # noqa: BLE001  (the page's own error)
                raise ValueError(str(exc).splitlines()[0]) from None

        if path == "/api/browser/answer":
            # A question on the page (alert, confirm, prompt): what waits
            # for it holds the browser, so this goes past that.
            from . import browser

            browser.answer_page(bool(body.get("accept")),
                                str(body.get("text") or ""))
            return {}

        if path == "/api/browser/act":
            from . import browser

            acts = body.get("acts")
            if not isinstance(acts, list):
                acts = [body]
            try:
                return browser.user_acts(
                    [act for act in acts if isinstance(act, dict)],
                    local=people.current() in (None, people.OWNER))
            except browser.PageProblem as exc:
                raise ValueError(str(exc)) from None
            except Exception as exc:  # noqa: BLE001  (the page's own error)
                raise ValueError(str(exc).splitlines()[0]) from None

        if path == "/api/debate-steer":
            session.steer_debate(str(body.get("id") or ""),
                                 str(body.get("text") or ""))
            return {}

        if path == "/api/debate-stop":
            return {"stopped": session.stop_debate(
                str(body.get("id") or ""), str(body.get("chat") or ""))}

        if path == "/api/upload":
            try:
                data = base64.b64decode(
                    str(body.get("data") or ""), validate=True
                )
            except (ValueError, TypeError):
                raise ValueError("that upload did not arrive whole") from None
            stills, unheard = recording_stills(body)
            kept = workspace.keep_upload(
                str(body.get("name") or ""), data, stills or None,
                pasted=bool(body.get("pasted")),
            )
            # Narrated, but nothing to hear it with: the page says so.
            return {**kept, "unheard": unheard} if unheard else kept

        if path == "/api/voice/hear":
            session.always.page_listening()
            stream = str(body.get("id") or "")[:32]
            size = _int(body.get("settled"))
            if size:
                # Heard whole already, at the pause that ended it: only
                # what goes with the words is left to do.
                kept = voice.take_settled(stream, size)
                if kept is None:
                    return {"again": True}
                pcm, text = kept
            else:
                try:
                    pcm = base64.b64decode(
                        str(body.get("data") or ""), validate=True
                    )
                except (ValueError, TypeError):
                    raise ValueError(
                        "that recording did not arrive whole"
                    ) from None
                text, why = remote_speech.with_fallback(
                    "stt", pcm,
                    # A chess move is one short word: all of it is taken.
                    voice.transcribe if body.get("dictation") is True
                    else functools.partial(voice.transcribe, turn=True)
                )
                if why:
                    raise ValueError(why)
            sure = getattr(text, "sure", None)
            if realspeech.filler(text) and body.get("asked") is not True \
                    and body.get("dictation") is not True:
                # An "um", or a cough heard as one: nothing to answer.
                text = ""
            if stream:
                # What the live words were, heard right: shown in place.
                _voice_words(session, stream, text, final=True)
            speaking = str(body.get("speaking") or "")
            return {
                # The end of a sentence Flash was drawing as it was said:
                # it has all of it now, and the page sends nothing more.
                **(session.hear_line("", stream, text, final=True,
                                     asked_from=self._from_voice(body))
                   if stream else {}),
                "text": text,
                "final": True,
                # Only to show they are listening ("right", "okay"): said
                # over Flash, it is no reason to stop.
                "nod": bool(text) and not livetalk.sort(text),
                # Maybe not meant for Flash: the page says so with the turn.
                "unsure": bool(text) and sure is not None
                and sure < realspeech.DOUBT,
                **voice.voice_command(text, speaking,
                                      bool(body.get("first"))),
                # "Help me talk to someone who speaks French": the two
                # languages to carry words between.
                **_interpret_ask(text, body.get("lang")),
                # Said over a reply, it is not a turn of its own to read.
                **({} if speaking else {
                    "mood": session.ear.mood(pcm, text),
                    "ack": humanvoice.ack_for(text),
                }),
                # Who said it: a token the page sends back with the turn
                # (talked over a reply too, it may be the next), and the
                # name, to show.
                **(_heard_speaker(pcm) if text.strip() else {}),
            }

        if path.startswith("/api/meeting/"):
            return _meeting_post(session, path, body)

        if path == "/api/voice/gpt-live":
            from . import gptlive

            # Never expose the owner's separately billed route to paired
            # devices, LAN users, extension tokens, or a public tunnel.
            address = self._address()
            local = (address in ("127.0.0.1", "::1") and self.browser
                     and self._cookie() == self.browser
                     and not self.headers.get("X-Flash-Device")
                     and not self.for_extension
                     and self.headers.get("Host", "").rsplit(":", 1)[0]
                     in ("localhost", "127.0.0.1", "[::1]"))
            result = gptlive.handle(body, local_browser=bool(local))
            if body.get("action") in ("start", "alive"):
                session.always.page_listening()
            return result

        if path == "/api/voice/live":
            session.always.page_listening()
            if remote_speech.enabled("stt"):
                # Only the final clip goes to the worker. No rolling upload.
                return {"text": "", "final": False, "off": True}
            # The words so far, while the user is still talking.
            try:
                pcm = base64.b64decode(
                    str(body.get("data") or ""), validate=True
                )
            except (ValueError, TypeError):
                raise ValueError(
                    "that recording did not arrive whole"
                ) from None
            stream = str(body.get("id") or "")[:32]
            if not stream:
                raise ValueError("which recording is that?")
            end = bool(body.get("end"))
            words, why = voice.hear_live(stream, pcm, end)
            if why:
                raise ValueError(why)
            off = voice.streaming_model() == voice.STREAMING_NONE
            if not end and not off:
                _voice_words(session, stream, words, final=False)
            # Words to show as they come, which the listening model's
            # (from /api/voice/hear) replace once the speaker stops; none
            # at all ("off") when the streaming model is set to none.
            # A pause: all of it heard now, and how long the pause has to
            # get to be the end of their turn (a part of the usual one).
            whole = voice.settle(stream) if body.get("settle") \
                and not end and not off else None
            return {
                "text": words, "final": False, "off": off,
                **({"settled": whole[0], "whole": whole[1],
                    "wait": humanvoice.end_pause(whole[1], settled=True)}
                   if whole else {}),
                **(self._live_line(session, body, words, pcm)
                   if body.get("draw") and not end and not off else {}),
            }

        if path == "/api/voice/words":
            # A device that hears for itself: the words so far of what is
            # being said, or all of them ("final"), for the whiteboard.
            stream = str(body.get("id") or "")[:32]
            if not stream:
                raise ValueError("which sentence is that?")
            text = " ".join(str(body.get("text") or "").split())[:4000]
            if body.get("final"):
                return session.hear_line(
                    "", stream, text, final=True,
                    asked_from=self._from_voice(body))
            return self._live_line(session, {**body, "draw": True}, text)

        if path == "/api/voice/interpret":
            # One line of a conversation between two people, said again
            # in the other's language (interpreter.py).
            from . import ai, interpreter

            return interpreter.carry(
                ai._client(), ai.Config.model or "",
                str(body.get("text") or ""), body.get("a"), body.get("b"),
                said_in=body.get("from"),
                before=body.get("before") if isinstance(
                    body.get("before"), list) else None,
                options=ai._chat_options())

        if path == "/api/voice/also":
            # Said while Flash works on something: into the work, an
            # answer at once, or stop (livetalk).
            chat = session.chat(str(body.get("chat") or ""))
            said = " ".join(str(body.get("text") or "").split())[:4000]
            speaker = _not_the_one_signed_in(_speaker_for(body))
            asked_from = self._from_voice(body)
            if body.get("only") == "go-on" and not livetalk.sort(said):
                return {"did": ""}
            if body.get("go_on") is True:
                # Said right after a message taken to be whole: the rest
                # of it, unless Flash has started on something already.
                whole = session.go_on(chat, said, speaker, asked_from,
                                      body.get("voice_note"))
                if whole:
                    return {"did": "went-on", "text": whole}
                if body.get("only") == "go-on":
                    # It is their next turn, then: the page sends it.
                    return {"did": "talked-over"}
            return session.also(chat, said, speaker=speaker,
                                asked_from=asked_from)

        if path == "/api/voice/ready":
            # Voice mode opened on a page or a phone, and every few minutes
            # while it is: everything it uses is kept ready.
            session.always.page_listening()
            if body.get("heartbeat") is True:
                return {}
            if body.get("muted") is True:
                # Their microphone is off there, and "Hey Flash" on this
                # computer's own is not to hear them instead.
                return {}
            session.warm_voice(str(body.get("chat") or ""),
                               str(body.get("project") or ""))
            return {}

        if path == "/api/voice/timed":
            # How long a spoken turn took, as whoever played it saw it.
            chat = session.chat(str(body.get("chat") or ""))
            return session.times.done(chat.id, body)

        if path == "/api/voice/wake":
            session.always.page_listening(passive=True)
            # Listening for "Hey Flash", while the page is open.
            try:
                pcm = base64.b64decode(
                    str(body.get("data") or ""), validate=True
                )
            except (ValueError, TypeError):
                raise ValueError(
                    "that recording did not arrive whole"
                ) from None
            stream = str(body.get("id") or "")[:32]
            if not stream:
                raise ValueError("which recording is that?")
            woke, why = voice.hear_wake(stream, pcm, bool(body.get("end")))
            if why:
                raise ValueError(why)
            if woke and voicehooks.ask("wake")["ignore"]:
                woke = False
            return {"woke": woke}

        if path == "/api/voice/print":
            return _voice_print(body)

        if path in ("/api/voice/identify", "/api/voice/people",
                    "/api/voice/enroll", "/api/voice/hint"):
            return _voice_api(path, body)

        if path == "/api/voice/wake-teach":
            # The owner saying the wake word a few times, kept so it knows
            # their voice (wake_voice). "forget" drops what it kept.
            from . import wake_voice

            if body.get("forget"):
                wake_voice.forget()
                return {"taught": False}
            clips = []
            for item in body.get("clips") or []:
                try:
                    clips.append(base64.b64decode(str(item), validate=True))
                except (ValueError, TypeError):
                    raise ValueError(
                        "that recording did not arrive whole"
                    ) from None
            kept = wake_voice.teach(clips[:8])
            return {"taught": True, **kept}

        if path == "/api/voice/state":
            # Where voice mode is (listening, paused, off...), and why when
            # paused ("music"), for any paired device's screen to show.
            state = str(body.get("state") or "")[:20]
            if state not in VOICE_STATES:
                raise ValueError("state is one of "
                                 + ", ".join(VOICE_STATES) + ".")
            session.hub.publish({"type": "voice-state", "state": state,
                                 "why": str(body.get("why") or "")[:20]})
            return {}

        if path == "/api/voice/hook":
            # A moment of voice mode, for the extensions in the middle of
            # it: what they decide for the ones they are asked, nothing
            # for the ones they are only told.
            event = str(body.get("event") or "")
            talk = str(body.get("conversation") or "")
            data = {k: body[k] for k in ("text", "state", "how", "speaker")
                    if k in body}
            if event == "words" or event == "reply" and "final" in body:
                # Live words, or the listening model's in their place; a
                # reply so far, or all of it.
                data["final"] = bool(body.get("final"))
            if event == "alive":
                # The page is still there, its conversation still going.
                voicehooks.alive(talk)
                return {}
            if event in voicehooks.DECIDED and body.get("told") is True:
                # Nobody to wait for: only those following it, told.
                voicehooks.tell(event, talk, **data)
                return {}
            if event in voicehooks.ASKED:
                return voicehooks.ask(event, talk, **data)
            if event in voicehooks.TOLD:
                voicehooks.tell(event, talk, **data)
                return {}
            raise ValueError(f"no voice moment called {event!r}")

        if path == "/api/voice/say":
            session.always.page_listening()
            # A spark on a call speaks in a voice of its own; a voice and
            # pitch given are one being tried, before they are saved.
            if "voice" in body:
                own = voice.spark_voice(
                    str(body.get("spark") or "new spark"),
                    chosen=str(body.get("voice") or ""),
                    pitch=_int(body.get("pitch")))
            else:
                own = voice.spark_voice(str(body.get("spark") or ""))
            said = str(body.get("text") or "")
            if self._device_extension() is not None:
                # A device was shown the reply without its cues: they
                # go back in, so it is said as it was meant.
                said = humanvoice.recue(said, session.replies_lately())
            said = voice.speakable(said)

            def local_say(line):
                return (voice.synthesize(line, speaker=own["voice"])
                        if own.get("voice") else voice.synthesize(line))

            if session.keeps_here(said):
                wav, why = local_say(said)
            else:
                wav, why = remote_speech.with_fallback("tts", said, local_say)
            if why:
                raise ValueError(why)
            # Its own pitch on top: the feeling it is said with, and the
            # line's small variation.
            return {"audio": base64.b64encode(wav).decode("ascii"),
                    "detune": own.get("detune", 0) + voice.pitch_of(said)}

        if path == "/api/answer":
            if not session.may_answer(str(body.get("id", ""))):
                raise ValueError("That question is for someone else.")
            return {
                "ok": session.answer(
                    str(body.get("id", "")), str(body.get("answer", "")),
                    str(body.get("why") or ""), body.get("draft"),
                    # A rule kept for good is for those who run Flash.
                    body.get("always") is True and people.is_admin(),
                )
            }

        if path == "/api/command" and body.get("name") == "reading-now":
            return self._reading_now(body)
        if path == "/api/command":
            return command(session, body, self.browser,
                           self.for_extension)

        raise ValueError(f"unknown endpoint {path}")

    def _said_at_device(self, session: "Session", body: dict) -> dict:
        """Something said at a device everyone uses. Its voice says whose
        turn it is, and the chat is that person's own at this device,
        whichever one the device named."""

        about = session.access.about(self.browser)
        device = str(about.get("id") or "")
        verdict = _speaker_for(body) if body.get("voice") else None
        person, strong = _told_by_voice(verdict)
        follows = False
        if verdict and verdict.get("why") == "short":
            # A word or two, too little to tell a voice by, straight after
            # a reply: the same person going on, unless something private
            # has been opened with them.
            going_on = session.talking_at(device)
            if going_on is not None and not going_on.opened_private:
                person, follows = going_on.owner or people.OWNER, True
        chat = session.device_chat(about, person, follows)
        kind = device_kind(about.get("product", ""))
        called = about.get("name", "") or device_product(
            about.get("agent", "")) or kind
        with people.acting(person):
            sent = session.send(
                chat, str(body.get("text", "")), heard=bool(body.get("voice")),
                asked_from={
                    "from": "robot" if kind == "robot" else "voice",
                    "device": device, "name": about.get("name", "") or kind,
                    "paired": True, "kind": kind, "ext": about.get("ext", ""),
                    "product": about.get("product", ""), "called": called,
                    "screen": asked_on.screen(body.get("screen"), device),
                    "person": person, "by_voice": True, "strong": strong,
                },
            )
        return {"chat": chat.id, **sent}

    def _device_screen(self, device_id: str) -> None:
        """The latest picture a paired device (a TV) sent with a signal,
        for its page: one file for each device, the newest over the last,
        kept where only Flash writes it. The page asks for it by the
        device's id, which is hex and nothing else."""

        if re.fullmatch(r"[0-9a-f]{1,16}", device_id or ""):
            for suffix, mime in ((".jpg", "image/jpeg"),
                                 (".png", "image/png")):
                path = asked_on.screens_dir() / f"{device_id}-signal{suffix}"
                try:
                    data = path.read_bytes()
                except OSError:
                    continue
                self._send(HTTPStatus.OK, data, mime, {
                    "Cache-Control": "no-store",
                    "X-Content-Type-Options": "nosniff",
                })
                return
        self._json({"error": "not found"}, HTTPStatus.NOT_FOUND)

    def _file(
        self, file_id: str, download: bool, design: bool = False,
    ) -> None:
        """A file the agent showed, as the type it was stored as.

        Only types a browser shows are ever stored, and nosniff keeps it
        from guessing another. A web page is served sandboxed: it runs
        on an origin of its own, so its scripts cannot reach this one's
        cookie, its API, or the rest of the page. The name in a download
        comes from the page, which knows it.
        """

        kept = workspace.kept_file(file_id)
        if kept is None:
            self._json({"error": "not found"}, HTTPStatus.NOT_FOUND)
            return
        path, mime = kept
        try:
            data = path.read_bytes()
        except OSError:
            self._json({"error": "not found"}, HTTPStatus.NOT_FOUND)
            return
        headers = {
            "Content-Disposition": "attachment" if download else "inline",
        }
        if mime == "text/html":
            headers["Content-Security-Policy"] = HTML_SANDBOX
            if design and not download:
                data = with_design_kit(data)
        # Videos and sound are asked for in pieces (Safari will not play
        # one otherwise, and seeking asks for the part it needs).
        headers["Accept-Ranges"] = "bytes"
        part = byte_range(self.headers.get("Range", ""), len(data))
        if part == "bad":
            self._send(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE, b"", mime,
                       {"Content-Range": f"bytes */{len(data)}"})
            return
        if part:
            start, end = part
            headers["Content-Range"] = f"bytes {start}-{end}/{len(data)}"
            self._send(HTTPStatus.PARTIAL_CONTENT, data[start:end + 1], mime,
                       headers)
            return
        self._send(HTTPStatus.OK, data, mime, headers)

    def _board(self, file_id: str, fmt: str) -> None:
        """A board Flash designed, as a board house's zip, a KiCad
        board, or a 3D model, made from its file."""

        from . import pcb

        kept = workspace.kept_file(file_id)
        if kept is None or kept[0].suffix != pcb.SUFFIX:
            self._json({"error": "not found"}, HTTPStatus.NOT_FOUND)
            return
        try:
            board = pcb.load(kept[0].read_text(encoding="utf-8"))
            stem = re.sub(r"[^A-Za-z0-9_-]+", "-", board["name"]).strip(
                "-") or "board"
            if fmt == "fab":
                data, kind, name = (pcb.fab_zip(board), "application/zip",
                                    f"{stem}-fab.zip")
            elif fmt == "kicad":
                data, kind, name = (pcb.kicad(board).encode(),
                                    "application/octet-stream",
                                    f"{stem}.kicad_pcb")
            elif fmt == "glb":
                data, kind, name = (pcb.glb(board), "model/gltf-binary",
                                    f"{stem}.glb")
            else:
                raise pcb.PcbError("format is fab, kicad or glb")
        except (pcb.PcbError, OSError, ValueError, KeyError) as exc:
            self._json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
            return
        self._send(HTTPStatus.OK, data, kind, {
            "Content-Disposition": f'attachment; filename="{name}"',
        })

    def _export(self, file_id: str, fmt: str) -> None:
        """A design drawn as a PNG, a PDF or slides, as a download."""

        try:
            out = design.export(
                file_id, fmt, workspace.store() / "exports" / file_id,
            )
            data = out.read_bytes()
        except (design.DesignError, OSError) as exc:
            self._json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
            return
        kinds = {
            "png": "image/png", "pdf": "application/pdf",
            "pptx": "application/vnd.openxmlformats-officedocument"
                    ".presentationml.presentation",
        }
        self._send(HTTPStatus.OK, data, kinds[fmt], {
            "Content-Disposition": f'attachment; filename="{out.name}"',
        })

    def _browser_live(self, query: dict) -> None:
        """The agent's browser as it moves, for a panel of the size asked
        for: each new picture (a JPEG) and what there is to say of the page
        (JSON), one after another, each with a letter for which it is and
        its length in four bytes before it."""

        from . import browser

        def asked(name: str, otherwise: float) -> float:
            try:
                return float(query.get(name, [""])[0])
            except ValueError:
                return otherwise

        here = self.client_address[0] in ("127.0.0.1", "::1") and \
            self.headers.get("Host", "").split(":")[0] in (
                "127.0.0.1", "localhost")
        me = browser.view.join(asked("w", 1280), asked("h", 800),
                               asked("scale", 1), here)
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Accel-Buffering", "no")
        self.send_header("Connection", "keep-alive")
        self.end_headers()
        self.close_connection = True
        picture, said = 0, 0
        first = True
        try:
            self.connection.setsockopt(socket.IPPROTO_TCP,
                                       socket.TCP_NODELAY, 1)
            while not self.server.closing.is_set():
                now, words = browser.view.wait(picture, said, 5)
                if not self.server.session.browser_is_mine():
                    break
                out = b""
                # Every few seconds even when nothing is new, so one who
                # has gone is noticed.
                if first or words[0] != said or now[0] == picture:
                    told = json.dumps(words[1]).encode()
                    out += b"s" + len(told).to_bytes(4, "big") + told
                if now[0] != picture and now[1] and words[1].get("open"):
                    out += b"p" + len(now[1]).to_bytes(4, "big") + now[1]
                picture, said, first = now[0], words[0], False
                self.wfile.write(out)
                self.wfile.flush()
        except OSError:
            pass
        finally:
            browser.view.leave(me)

    def _events(self) -> None:
        """A Server-Sent Events stream of everything that happens."""

        hub = self.server.session.hub
        keep = self._device_extension()
        # For a device: the reply each chat is streaming, its cues held
        # back until they are whole and then left out.
        streams: dict[str, humanvoice.Uncued] = {}
        queue = hub.subscribe(self.browser)
        if self.browser:
            # Settings, Security shows which browsers are watching.
            hub.publish({"type": "browsers"})
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "keep-alive")
        self.end_headers()
        # Once the stream ends the connection goes with it, rather than
        # waiting for another request, so the page sees it end. Set
        # after the headers: send_header("Connection", "keep-alive")
        # quietly turns this back off.
        self.close_connection = True

        try:
            self.wfile.write(b": connected\n\n")
            self.wfile.flush()
            while not self.server.closing.is_set():
                try:
                    event = queue.get(timeout=PING_SECONDS)
                except Empty:
                    # An event, not a comment: the page sees it, and a
                    # stream that has gone quiet without closing, after
                    # a laptop sleeps or the network changes, is one it
                    # can notice and open again.
                    self.wfile.write(b"event: ping\ndata: {}\n\n")
                    self.wfile.flush()
                    continue
                if event is None:
                    break
                if keep is not None:
                    event = _for_device(event, streams, keep)
                    if event is None:
                        continue
                data = f"data: {json.dumps(event)}\n\n".encode()
                self.wfile.write(data)
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            hub.unsubscribe(queue)
            if self.browser and not self.server.closing.is_set():
                hub.publish({"type": "browsers"})


def _browser_back(chat_id: str) -> str:
    """A turn begins in CHAT_ID: the browser its user was driving there is
    Flash's again, and Flash is told that it is open."""

    browser = sys.modules.get(f"{__package__}.browser")
    if browser is None:
        return ""
    try:
        said = browser.turn_began(chat_id)
    except Exception:  # noqa: BLE001  (a browser on its way out)
        return ""
    return f"\n\n{said}" if said else ""


def _for_device(event: dict, streams: dict, keep: str) -> Optional[dict]:
    """EVENT as a paired device is sent it: the voice cues out of any
    reply in it, all but those of KEEP, the extension it paired through.
    A reply streaming in is fed through STREAMS, one for each chat, so a
    cue cut in two between tokens never shows; None when nothing of a
    token is left to send yet."""

    chat = str(event.get("chat") or "")
    kind = event.get("type")
    if kind == "token":
        stream = streams.get(chat)
        if stream is None:
            stream = streams[chat] = humanvoice.Uncued(keep)
        text = stream.feed(str(event.get("text") or ""))
        return {**event, "text": text} if text else None
    if kind in ("assistant", "partial-reset", "cleared"):
        # The reply is whole now, or starts again: anything held of it
        # is in the reply itself.
        streams.pop(chat, None)
    return humanvoice.uncued(event, keep)


class Server(QuickServer):
    daemon_threads = True
    # SO_REUSEADDR only lets a restart take back a port its old
    # connections still hold, on Linux and macOS. On Windows it lets a
    # second server bind a port another is listening on, and the two
    # then split its connections; and Windows lets a port be reused
    # without it anyway.
    allow_reuse_address = os.name != "nt"

    def __init__(
        self,
        port: int,
        session: Optional[Session] = None,
        lan: bool = False,
    ):
        # Set before binding: a port already in use makes the base class
        # call server_close() from inside its own __init__, before any of
        # the rest is set up.
        self.closing = threading.Event()
        self.keep_session = False
        super().__init__((LAN_HOST if lan else HOST, port), Handler)
        # Cookies ignore the port, so two servers on one machine each
        # need a name of their own.
        self.cookie_name = f"flash_{self.server_address[1]}"
        # One reopened after a LAN switch carries its session's access
        # on. A restart after an update keeps the token and who was
        # signed in, so an open page carries on rather than being
        # locked out.
        if session is None:
            session = Session()
            session.access = Access.kept()
            session.keep_extensions_updated()
        self.session = session
        # A link the owner explicitly shared is available after restart.
        speechdirect.resume()
        self.session.lan = lan
        self.lan = lan
        # Extensions' models asked for now, in the background, so the model
        # menu has them when first opened.
        threading.Thread(target=lambda: _quietly(providers.every_model),
                         daemon=True).start()
        # A LAN switch in progress: the server that replaces this one,
        # once it is listening, and whether to leave the session open.
        self.swapping = False
        self.swapped = threading.Event()
        self.replacement: Optional[Server] = None

    @property
    def port(self) -> int:
        return self.server_address[1]

    @property
    def token(self) -> str:
        return self.session.access.token

    def handle_error(self, request, client_address) -> None:
        """Say nothing when a browser simply hangs up.

        A reload, a closed tab, or a phone locking its screen all drop
        the connection mid-request. The base class prints a traceback
        for each into the terminal running Flash; anything else still
        gets one.
        """

        import sys

        if isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError)):
            return
        super().handle_error(request, client_address)

    @property
    def url(self) -> str:
        """The link for this machine's own browser."""

        return f"http://{HOST}:{self.port}/?token={self.token}"

    @property
    def network_url(self) -> Optional[str]:
        """The link for another device, when there is a network to use."""

        if not self.lan:
            return None
        return f"http://{lan_address()}:{self.port}/?token={self.token}"

    def server_close(self) -> None:
        self.closing.set()
        # No session yet when the port could not be had: there is nothing
        # to close but the socket, and the OSError that says why has to
        # get out.
        session = getattr(self, "session", None)
        if session is not None:
            session.hub.close()
            if not self.keep_session:
                session.close()
        super().server_close()


_VIRTUAL = ("lo", "utun", "tun", "tap", "ipsec", "ppp", "bridge", "vmnet",
            "vboxnet", "docker", "veth", "awdl", "llw", "gif", "stf", "anpi")


def _interfaces() -> tuple[str, dict[str, list[str]]]:
    """The default route's interface and each interface's IPv4 addresses,
    from route and ifconfig (macOS and the BSDs); empty where they are
    missing."""

    default, found = "", {}
    try:
        said = subprocess.run(["route", "-n", "get", "default"],
                              capture_output=True, text=True,
                              encoding="utf-8", errors="replace",
                              timeout=3).stdout
        default = next((line.split(":", 1)[1].strip()
                        for line in said.splitlines()
                        if line.strip().startswith("interface:")), "")
        said = subprocess.run(["ifconfig"], capture_output=True, text=True,
                              encoding="utf-8", errors="replace",
                              timeout=3).stdout
    except (OSError, subprocess.SubprocessError):
        return default, found
    name = ""
    for line in said.splitlines():
        if line and not line[0].isspace():
            name = line.split(":", 1)[0]
        elif line.strip().startswith("inet ") and name:
            found.setdefault(name, []).append(line.split()[1])
    return default, found


def lan_addresses(every: bool = False) -> list[str]:
    """This machine's addresses on the local network, best first.

    The interface with the default route comes first: that is the Wi-Fi
    or Ethernet a phone or watch shares. VPNs (utun), VM bridges and
    Internet Sharing are left out: a VPN can take over routing, so asking
    the system which way it would send a packet names the tunnel, not
    the Wi-Fi. Without ifconfig, that probe is the fallback. EVERY keeps
    those too, after the rest, for a device that tries each in turn.
    """

    default, interfaces = _interfaces()
    found: list[str] = []
    names = sorted(interfaces, key=lambda n: (
        n != default, n != default and n.startswith(_VIRTUAL)))
    for name in names:
        if not every and name != default and name.startswith(_VIRTUAL):
            continue
        for ip in interfaces[name]:
            if not ip.startswith(("127.", "169.254.")) and ip not in found:
                found.append(ip)
    if not found:
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            probe.connect(("10.255.255.255", 1))
            found.append(probe.getsockname()[0])
        except OSError:
            pass
        finally:
            probe.close()
    return found or ["127.0.0.1"]


# A tailnet, a private network of the owner's own devices, gives each
# machine an address in this range, which no home network hands out.
_TAILNET = ipaddress.ip_network("100.64.0.0/10")
# Its name for this machine, asked of the network's own name server by
# address: (when asked, names).
_tailnet_named: tuple[float, list[str]] = (0.0, [])
_TAILNET_NAME_FOR = 300


def tailnet_addresses() -> list[str]:
    """This machine's addresses on a tailnet, if it is on one."""

    _, interfaces = _interfaces()
    found: list[str] = []
    for ips in interfaces.values():
        for ip in ips:
            try:
                inside = ipaddress.ip_address(ip) in _TAILNET
            except ValueError:
                continue
            if inside and ip not in found:
                found.append(ip)
    return found


def tailnet_names() -> list[str]:
    """The names a tailnet gives this machine, like
    studio.example.ts.net: what its address looks up as, asked at most
    once in five minutes, waiting a second and a half at most; [] when
    it has none."""

    global _tailnet_named
    asked, names = _tailnet_named
    if time.monotonic() - asked < _TAILNET_NAME_FOR and asked:
        return list(names)
    found: list[str] = []

    def look(ip: str) -> None:
        try:
            name = socket.gethostbyaddr(ip)[0].rstrip(".").lower()
        except (OSError, UnicodeError):
            return
        if "." in name and name not in found:
            try:
                ipaddress.ip_address(name)
            except ValueError:
                found.append(name)

    for ip in tailnet_addresses():
        asking = threading.Thread(target=look, args=(ip,), daemon=True)
        asking.start()
        asking.join(1.5)
    _tailnet_named = (time.monotonic(), list(found))
    return list(found)


def lan_address() -> str:
    """The best of lan_addresses: the one to show and put in the QR."""

    return lan_addresses()[0]


def qr_svg(url: str) -> str:
    """The QR code as an SVG that scales to whatever box holds it.

    omitsize gives it a viewBox rather than a fixed width and height.
    With a fixed size, the page shrinking it to its box clipped the
    right and bottom edges, quiet zone included, which a camera needs.
    """

    return segno.make(url, error="m").svg_inline(
        omitsize=True, dark="#000", light="#fff", border=2
    )


def qr_text(url: str) -> str:
    """The QR code as half blocks, for a terminal with a dark background."""

    out = io.StringIO()
    segno.make(url, error="m").terminal(out=out, compact=True, border=2)
    return out.getvalue()


# What a tunnel service answers with when it cannot reach this computer.
_UNREACHED = (502, 503, 504, 530)


def reaches(session: "Session") -> Callable[[str], str]:
    """A check for Tunnel.start: whether this Flash answers through the
    public address, with a code only it knows. "" when it does, or why
    not."""

    def check(url: str) -> str:
        nonce = secrets.token_urlsafe(16)
        session.tunnel_nonce = nonce
        try:
            with urllib.request.urlopen(  # nosec B310  (the tunnel's https)
                f"{url}/tunnel-check/{nonce}", timeout=8,
            ) as got:
                said = got.read(200).decode("utf-8", "replace").strip()
        except urllib.error.HTTPError as exc:
            return f"the service answered {exc.code}" + (
                ", so it could not get through to Flash on this computer"
                if exc.code in _UNREACHED else "")
        except (urllib.error.URLError, OSError) as exc:
            return str(getattr(exc, "reason", "") or exc)
        finally:
            session.tunnel_nonce = ""
        return "" if said == nonce else "something other than Flash answered"

    return check


def tunnel_info(session: "Session") -> dict:
    """The tunnel, for Settings: its state, the link through it with the
    token, a QR code of that, and the services to pick from."""

    found = session.tunnel
    link = ""
    if found.state == tunnel.ON and found.verified:
        link = f"{found.url}/"
        if people.current() in (None, people.OWNER) or not people.enabled():
            # With the token it signs in as the owner: theirs alone.
            link += f"?token={session.access.token}"
    return {
        "tunnel": {**found.status(), "link": link,
                   "svg": qr_svg(link) if link else ""},
        "services": tunnel.services(),
        "own": own_addresses(),
    }


def misdirected(host: str, lan: bool = False) -> str:
    """Why a request under HOST was turned away, and what to do. LAN:
    whether Flash is open to the network here."""

    name = host.strip().lower()
    if name.startswith("["):
        name = name[1:name.find("]")] if "]" in name else name[1:]
    elif name.count(":") == 1:
        name = name.split(":")[0]
    if name in ("127.0.0.1", "localhost", "::1", ""):
        return f"Flash doesn't answer to {host}. Check the port."
    try:
        ipaddress.ip_address(name)
        on_network = True
    except ValueError:
        on_network = "." not in name or name.endswith(".local")
    if on_network and not lan:
        return ("Flash isn't open to your network. Turn on Settings, "
                "General, Network, Reach Flash from your network.")
    return (f"Flash doesn't answer to {host} yet. If it's a tunnel of "
            "your own, add it in Flash under Settings, General, Network, "
            "Your own public address.")


def _service_title(name: str) -> str:
    service = tunnel.find(name)
    return service.title if service else name


def _warn_public(session: "Session") -> None:
    """Say in the terminal, loudly, that Flash is on the internet."""

    found = session.tunnel
    if found.state != tunnel.ON:
        return
    console.print(Text(
        f"Flash is on the internet at {found.url}, through "
        f"{_service_title(found.service)}. Anyone with the link "
        "can use Flash as you: read your chats, run commands, change "
        "files, send messages. Turn it off in Settings, Network, when "
        "you're done.",
        style=WARN,
    ))


def phone_link(server: "Server", owner: bool = True) -> dict:
    """What the page's "open on your phone" panel shows: the link that
    signs in as the OWNER, or for anyone else the address alone."""

    url = server.network_url
    if url and not owner:
        url = url.split("?", 1)[0]
    return {
        "lan": url is not None,
        "url": url or "",
        "svg": qr_svg(url) if url else "",
    }


def over_ssh() -> bool:
    """Whether this Flash runs in an SSH session: a browser opened here
    would open on the far computer, or nowhere."""

    return bool(os.environ.get("SSH_CONNECTION") or os.environ.get(
        "SSH_TTY")) and not os.environ.get("DISPLAY", "").startswith(":")


def announce(server: "Server") -> None:
    """Say where the web UI is, with a QR code for a phone."""

    line = Text("Flash web UI at ", style=DIM)
    line.append(server.url, style=f"bold {ACCENT}")
    console.print(line)

    if remembering():
        plain = Text("Browsers signed in before open it at ", style=DIM)
        plain.append(f"http://{HOST}:{server.port}/", style=ACCENT)
        console.print(plain)

    if server.network_url is None:
        console.print(Text(
            ("Only this machine can reach it. " if remembering() else
             "Only this machine can reach it, and only with that link. ")
            + "Add --lan (or /web lan) to open it on your phone.",
            style=DIM,
        ))
        return

    phone = Text("On your network: ", style=DIM)
    phone.append(server.network_url, style=f"bold {ACCENT}")
    console.print(phone)
    console.print(Text(qr_text(server.network_url), no_wrap=True,
                       overflow="ignore"))
    console.print(Text(
        "Scan it with your phone's camera. If the phone cannot connect, "
        "let Python accept incoming connections in your firewall (on a "
        "Mac: System Settings, Network, Firewall).",
        style=DIM,
    ))
    console.print(Text(
        "Anyone on this network who has the link can use Flash as you, "
        "and it travels unencrypted, so use --lan only on a network you "
        "trust.",
        style=WARN,
    ))


def _listen(
    port: int, lan: bool, session: Optional[Session] = None,
) -> "Server":
    if not lan:
        # An extension that pairs a device (a watch) needs Flash where
        # that device can reach it, from the start.
        from . import extensions

        wanting = extensions.wanting_network()
        if wanting:
            lan = True
            console.print(Text(
                "On your network for " + ", ".join(wanting)
                + ": its extension asks for that.",
                style=DIM))
    try:
        server = Server(port, session=session, lan=lan)
        os.environ[URL_ENV] = (
            f"http://127.0.0.1:{getattr(server, 'port', port)}"
        )
        # The token, for extension programs only (their tools and buttons
        # call Flash's API with it), not for every command run: Access
        # took it out of the environment as it started.
        from . import extensions as installed
        serving = getattr(server, "session", None) or session
        if serving is not None:
            installed.web_token = serving.access.token
            installed.web_token_for = lambda person, extension: \
                serving.access.token_for(person, extension)
            _player_hooks(serving)
            installed.web_token_source = lambda: serving.access.token
        # Extensions' services (programs that run while Flash is open), now
        # that they can reach Flash's API.
        from . import services

        services.start()
        # Apps that pair themselves through their own link get a code now.
        if serving is not None:
            threading.Timer(2.0, _auto_pair_quietly, (serving,)).start()
        return server
    except OSError as exc:
        raise OSError(
            f"could not listen on port {port} ({exc.strerror}); pass "
            "--port to pick another"
        ) from exc


# How long a restart waits, so the page hears it is coming.
RESTART_DELAY = 0.4
# How often a restart waiting for work to finish looks again, in seconds.
UPDATE_WAIT_LOOK = 3.0
UPDATE_WAIT_LIMIT = 15 * 60
AUTO_UPDATE_LOOK = 5.0
AUTO_UPDATE_INTERVAL = 3600


def _restart(
    server: "Server", why: str = "Restarting to finish the update.",
    installed: bool = False,
) -> None:
    """Start this `flash --web` again as the version now installed.

    exec replaces the process in place: the same port, the same
    arguments, and through TOKEN_ENV and BROWSERS_ENV the same token and
    signed-in browsers, so an open page reloads straight into the new
    version. No second tab opens.
    """

    server.session.access.hand_over()
    # The restarted Flash starts them again; left running, they'd be twice.
    from . import services

    services.stop()
    args = restart_args(server.port, server.lan)
    console.print(Text(why, style=DIM))
    # After an update, the global Flash it installed, even when this one
    # runs from a clone; otherwise this same Flash again.
    again = (updater.restart_command() if installed
             else [sys.executable, *_safe_path(), "-m", "flash"])
    try:
        os.execv(  # nosec B606 -- this Python or the installed Flash
            again[0], [*again, *args]
        )
    except OSError:
        # The installed one can't be run: this same Flash again, rather
        # than no Flash at all.
        os.execv(  # nosec B606 -- this Python
            sys.executable,
            [sys.executable, *_safe_path(), "-m", "flash", *args])


def _safe_path() -> list[str]:
    """-P where Python has it (3.11 on): the folder Flash runs in is not
    looked in first, where a folder named flash would be taken for it."""

    return ["-P"] if sys.version_info >= (3, 11) else []


def restart_args(port: int, lan: bool) -> list[str]:
    """What a restarted Flash is started with: the web UI again, on the
    same port, as reachable as it is now, with no new browser window.
    Never what this one was started with as it was: started by the Mac
    app or a flash:// link it was `--uri flash://open`, and that with
    --no-open is refused before anything listens, leaving the page
    waiting for a Flash that is gone."""

    args = ["--web", "--port", str(port), "--no-open"]
    if lan:
        args.append("--lan")
    return args


# How long a LAN switch waits, so the page hears the answer first.
SWITCH_DELAY = 0.4


def _switch_lan(server: "Server", lan: bool) -> None:
    """Open SERVER again, listening on the network or only here.

    Which interfaces a server listens on is fixed when it opens, so this
    closes it and opens another on the same port, with the same token
    and the same session: chats, running turns, and open pages all
    carry on, and the pages reconnect by themselves. If the new one
    cannot listen, the old choice is opened again instead.
    """

    server.swapping = True
    server.keep_session = True
    server.shutdown()
    server.server_close()
    server.session.reopen()

    for choice in (lan, server.lan):
        try:
            server.replacement = Server(
                server.port, session=server.session, lan=choice,
            )
            break
        except OSError:
            pass

    server.swapped.set()
    if server.replacement is not None:
        announce(server.replacement)


# A paired device seen this long ago is awake, though it holds no stream.
AWAKE_SEEN = 60


def clock_news(st: dict) -> dict:
    """The "clock" event: timers and alarms changed, with what rings now
    (id, title, kind), so a paired device rings with no second ask and goes
    quiet when it is stopped anywhere."""

    return {"type": "clock", "ringing": [
        {"id": d.get("id", ""), "title": str(d.get("title", ""))[:60],
         "kind": d.get("kind", "timer")}
        for d in (st or {}).get("ringing", [])[:4]]}


# Where voice mode can be, as "voice-state" tells paired devices.
VOICE_STATES = ("setup", "listening", "hearing", "thinking", "speaking",
                "paused", "asking", "off")


def _player_hooks(session: "Session") -> None:
    """Flash's own player signals devices through this session's stream,
    and finds the paired devices that play music: those whose extension
    says so in its manifest ("plays_music"). None is built in."""

    from . import player

    player.publish = session.hub.publish
    from . import device_headphones

    device_headphones.publish = session.hub.publish
    from . import health

    health.publish = session.hub.publish
    health.listening = session.hub.listening

    def devices() -> list[dict]:
        found = session.access.listing("", set(), only=lambda b: (
            DEVICE_AGENT in b.get("agent", "")))
        out = []
        for b in found:
            ext = asked_on.device_extension(
                str(b.get("extension") or ""), str(b.get("said") or ""))
            device = ext.device if ext is not None else None
            if device is None or not device.plays_music:
                continue
            # Awake: it holds the event stream, or asked for something a
            # moment ago. Otherwise asleep (a robot in deep sleep), and
            # picking it wakes it.
            awake = session.hub.listening(b["id"]) or (
                time.time() - float(b["seen"] or 0) < AWAKE_SEEN)
            out.append({"id": b["id"], "name": b["device"],
                        "label": device.label, "desk": b["desk"],
                        "seen": b["seen"], "ext": ext.name, "awake": awake})
        return out

    def wake(device: str) -> None:
        """Wake a sleeping device: it takes the wake as it next checks (any
        device, through Flash's own wake), and one that is awake after all
        hears it through its extension."""

        from . import wake as waking

        waking.ask(device, "music")
        for b in devices():
            if b["id"] == device:
                session.hub.publish({"type": "extension-signal",
                                     "name": b["ext"], "signal": "wake",
                                     "data": {}, "to": device})

    player.devices = devices
    player.wake = wake
    player.system_controls = True


_home_speaking = threading.Lock()


def _home_say(session: "Session", text: str, urgent: bool,
              title: str = "Home") -> None:
    """A home alert, everywhere the user might be: the page, the desktop
    and the watch, and aloud here and on the TV unless quiet."""

    from . import extensions, homewatch, notify

    session.hub.publish({"type": "notify", "title": title, "text": text})
    if not session.hub.watched():
        notify.desktop(title, text)
    if not homewatch.speaking() or (homewatch.quiet_now() and not urgent):
        return
    if extensions.find("tv") is not None:
        session.hub.publish({"type": "extension-signal", "name": "tv",
                             "signal": "say", "data": {"text": text}})

    def speak() -> None:
        with _home_speaking:
            try:
                voice.speak(text)
            except Exception:  # noqa: BLE001, S110  # nosec B110
                pass

    threading.Thread(target=speak, name="home-say", daemon=True).start()


def _home_watcher(session: "Session"):
    from . import homewatch, routines

    def arrived(kind: str) -> None:
        for routine in routines.for_when(kind):
            try:
                did, said = routines.run_unattended(routine)
            except Exception as exc:  # noqa: BLE001 (said, not raised)
                did, said = [f"could not run: {exc}"], []
            left = [d for d in did if "left for you" in d]
            line = " ".join(said) or f"I ran {routine['name']}."
            if left:
                line += " " + " ".join(left)
            _home_say(session, line, False, title=routine["name"])

    return homewatch.Watcher(
        lambda text, urgent: _home_say(session, text, urgent), arrived)


def _attach(server: "Server", standalone: bool) -> None:
    """Give the page its handles on the process running SERVER."""

    global _background

    session = server.session
    session.relink = lambda: announce(server)
    # Asleep, the watch cannot reach Flash and no spark can call: hold
    # the Mac awake for as long as this process serves (on by default).
    from . import awake

    awake.start()
    # Timers and alarms: the page and the watch hear the moment one is set,
    # rings or stops.
    from . import clock

    clock.on_change(lambda st: session.hub.publish(clock_news(st)))
    clock.state()
    # The whiteboard: every screen hears the moment Flash or the user
    # writes on it, and asks for what is new.
    from . import whiteboard

    whiteboard.on_change(session.hub.publish)
    # Writing in any app by holding a key, while it is switched on.
    from . import quickwrite

    if quickwrite.enabled():
        quickwrite.follow(True, session.quick_write_step)
    # Widgets: a phone with Flash open draws its own again at once.
    from . import widgets

    widgets.on_change(lambda widget: session.hub.publish(
        {"type": "widgets", "widget": widget}))
    # The home, heard as it changes: alerts said everywhere, and the
    # routines set to run when someone comes home or leaves.
    session.home = _home_watcher(session)
    session.home.start()
    # The llama.cpp model file run last time is served again, in the
    # background, since a big one takes a while to load.
    if os.getenv(llamaserver.FILE_SETTING, "").strip():
        def serve_kept() -> None:
            if llamaserver.start_kept():
                providers.refresh_models(llamacpp.NAME)
                session.hub.publish({"type": "status"})

        threading.Thread(target=serve_kept, daemon=True,
                         name="llama-server").start()
    # Sparks work for as long as the server runs, and the page hears of
    # every shift they start and finish.
    sparks.on_change(session.sparks_changed)
    teamchat.on_change(
        lambda team: session.hub.publish({"type": "team-chat", "team": team})
    )

    # A spark calling the user: every open page rings, and with none
    # open the computer does, its Answer opening this page on the call.
    def ringing(team: str, entry: dict) -> None:
        session.hub.publish({"type": "spark-ring", "team": team,
                             **_ring_event(entry)})
        session.hub.note("call", f"{entry.get('name') or 'A spark'} is "
                         "calling", str(entry.get("reason") or ""), team)
        if not session.hub.watched() and \
                sparkcalls.claim(str(entry.get("call") or "")):
            sparkcalls.ring_desktop(team, entry, answer_url=(
                f"{server.url}&answer={team}:{entry.get('call')}"))

    sparkcalls.listen(ringing, lambda team, entry: session.hub.publish({
        "type": "spark-ring-end", "team": team, "call": entry.get("call"),
        "state": teamchat._state(entry)}))
    # A spark's @user: the page plays a ping and says who it was.
    pings.on_ping(lambda said: session.hub.publish({"type": "ping", **said}))
    # Flash read the briefing out: the page's dot clears.
    briefing.on_seen(lambda: session.hub.publish({"type": "status"}))
    from . import tools as tools_for_briefing

    tools_for_briefing._BRIEFING_SESSION[0] = session
    # A terminal's Flash, or the keeper, talking in a team's chat is news
    # to the page as soon as it is written.
    teamchat.watch()
    if standalone and os.name != "nt":
        if session.spark_keeper is None:
            session.spark_keeper = maintenance.Keeper()
        session.spark_keeper.start()
        session.updates.auto_cleanup = session.spark_keeper.resume
    else:
        sparks.start()
    # Scheduled tasks run, and notes reach phones that asked for pushes.
    from . import workbench

    if standalone and os.name != "nt":
        session.keep_tasks_running()
    else:
        workbench.start(session)

    # Another Flash running them, and this one set to take over: done in
    # the background, as it waits for that keeper to go.
    threading.Thread(target=keepalive.take_over_if_wanted, kwargs={
        "say": lambda said: session.hub.publish(
            {"type": "notify", "title": "Sparks", "text": said})},
        daemon=True).start()
    # The MCP servers start with Flash, not with the first chat that
    # wants their tools.
    connectors.start()
    # Recall's index catches up on what came in while Flash was closed.
    from . import lookback

    lookback.warm()
    session.always.start()
    session.port = server.port
    # Other Flash servers opened from this one carry on where they were.
    threading.Thread(
        target=servers.start, args=(f"http://{HOST}:{server.port}",),
        daemon=True, name="flash-servers").start()
    # Stopped from the page or `flash --stop`: serving ends (the whole
    # process, for `flash --web`; just the web UI beside a terminal chat).
    session.stop_server = ((lambda: server.shutdown()) if standalone
                           else stop_background)
    session.ui_uninstall_standalone = standalone and os.name != "nt"
    session.switch_lan = lambda on: threading.Timer(
        SWITCH_DELAY, _switch_lan, (server, on),
    ).start()
    if standalone:
        # Calls show on the page and in their saved file, not here.
        calls.terminal = False
        if os.name != "nt":
            # Windows cannot replace a running Flash at all: its update
            # finishes after this one quits, so there is nothing to
            # restart.
            session.restart = lambda *why, **how: _restart(
                server, *why, **how)
            session.updates.can_restart = True
            session.keep_auto_updated()
    else:
        _background = server


def _serve(server: "Server", standalone: bool, running: list) -> None:
    """Serve until stopped, carrying on through LAN switches. RUNNING
    holds the server serving now, for whoever has to close it."""

    running[:] = [server]
    while True:
        server.serve_forever(poll_interval=0.5)
        if not server.swapping:
            return
        server.swapped.wait()
        if server.replacement is None:
            return
        server = server.replacement
        running[:] = [server]
        _attach(server, standalone)


# Where the web UI that is running says it is, for flash://open to find
# it: its link, token and all, in a file only this user can read.
RUNNING_FILE = "running.json"


def _running_path() -> Path:
    return workspace.store() / RUNNING_FILE


def note_running(server: "Server") -> None:
    """Write down SERVER's link, for another Flash to open."""

    path = _running_path()
    with contextlib.suppress(OSError):
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            from . import macapp

            # "app": Flash.app's path when it started this Flash, so it
            # knows its permissions are its own (window.swift).
            json.dump({"pid": os.getpid(), "port": server.port,
                       "url": server.url,
                       "network_url": server.network_url or "",
                       "app": macapp.path()}, out)


def running_links() -> Optional[dict]:
    """Where the web UI running on this computer is, as `flash --url`
    says: its own link and, with --lan, the one for the network. None
    when none is running."""

    try:
        found = json.loads(_running_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    pid = int(found.get("pid") or 0)
    # Asked without a signal: on Windows os.kill(pid, 0) sends Ctrl+C.
    if pid and not sparks.alive(pid):
        return None
    if not found.get("url"):
        return None
    return {"url": str(found["url"]),
            "network_url": str(found.get("network_url") or "")}


def print_links() -> bool:
    """`flash --url`: the running web UI's links, and a QR code for a
    phone, without starting anything. False when none is running."""

    found = running_links()
    if found is None:
        console.print(Text("No Flash web UI is running here. Start one with "
                           "flash --web.", style=DIM))
        return False
    line = Text("Flash web UI at ", style=DIM)
    line.append(found["url"], style=f"bold {ACCENT}")
    console.print(line)
    if found["network_url"]:
        phone = Text("On your network: ", style=DIM)
        phone.append(found["network_url"], style=f"bold {ACCENT}")
        console.print(phone)
        console.print(Text(qr_text(found["network_url"]), no_wrap=True,
                           overflow="ignore"))
        console.print(Text("Scan it with your phone's camera.", style=DIM))
    else:
        console.print(Text("Only this computer can reach it. Start it with "
                           "flash --web --lan for a phone.",
                           style=DIM))
    return True


def stop_running(timeout: float = 10.0) -> tuple:
    """Stop the web UI running on this computer, as `flash --stop`: asked
    through its own API, so it closes as it would from the page; ended
    with a signal if it doesn't answer. (what happened, whether it stopped)."""

    import signal
    import urllib.error
    import urllib.request
    from urllib.parse import parse_qs
    from urllib.parse import urlparse as parse

    path = _running_path()
    try:
        found = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "No Flash web UI is running here.", True
    url, pid = str(found.get("url") or ""), int(found.get("pid") or 0)
    where = parse(url)
    token = (parse_qs(where.query).get("token") or [""])[0]

    def alive() -> bool:
        # Asked without a signal: on Windows os.kill(pid, 0) sends Ctrl+C.
        return bool(pid) and sparks.alive(pid)

    if not alive():
        with contextlib.suppress(OSError):
            path.unlink()
        return "No Flash web UI is running here.", True
    try:
        ask = urllib.request.Request(
            f"{where.scheme}://{where.netloc}/api/command",
            json.dumps({"name": "server-stop", "force": True}).encode(),
            {"Content-Type": "application/json", "X-Flash-Token": token})
        urllib.request.urlopen(ask,
                               timeout=5).read()  # nosec B310 -- this computer's own Flash
    except (OSError, urllib.error.URLError, ValueError):
        pass
    until = time.time() + timeout
    while time.time() < until and alive():
        time.sleep(0.2)
    if alive():
        with contextlib.suppress(OSError):
            os.kill(pid, signal.SIGTERM)
        time.sleep(1)
    if alive():
        return f"Flash (process {pid}) didn't stop.", False
    with contextlib.suppress(OSError):
        path.unlink()
    return "Flash's web UI stopped.", True


def forget_running(server: "Server") -> None:
    path = _running_path()
    with contextlib.suppress(OSError, ValueError):
        if json.loads(path.read_text(encoding="utf-8")).get("pid") \
                == os.getpid():
            path.unlink()


def running_url() -> Optional[str]:
    """The link of a web UI running on this machine, or None: one that
    was written down and still answers on its port."""

    try:
        found = json.loads(_running_path().read_text(encoding="utf-8"))
        port, url = int(found["port"]), str(found["url"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    try:
        with socket.create_connection((HOST, port), timeout=0.5):
            return url
    except OSError:
        return None


WINDOW_SETTING = "FLASH_WINDOW"
APP_BROWSERS = {
    "windows": [r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe",
                r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe",
                r"%LocalAppData%\Microsoft\Edge\Application\msedge.exe",
                r"%ProgramFiles%\Google\Chrome\Application\chrome.exe",
                r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe",
                r"%LocalAppData%\Google\Chrome\Application\chrome.exe",
                r"%ProgramFiles%\BraveSoftware\Brave-Browser\Application\brave.exe",
                r"%LocalAppData%\BraveSoftware\Brave-Browser\Application\brave.exe"],
    "linux": ["google-chrome", "google-chrome-stable", "chromium",
              "chromium-browser", "microsoft-edge",
              "brave-browser"],
}


def opens_in_window() -> bool:
    """Whether the Flash shortcut opens Flash as an app of its own (the
    setting), not a browser tab."""

    # Flash's own app unless the browser is asked for: the Flash app on a
    # Mac, a browser's app window elsewhere (a tab when there is none).
    return (os.environ.get(WINDOW_SETTING) or "1").strip() != "0"


def _app_window(url: str) -> bool:
    """URL in a browser's window of its own (Edge, Chrome, Brave or
    Chromium in app mode), if one is here."""

    kind = "windows" if os.name == "nt" else "linux"
    for found in APP_BROWSERS[kind]:
        path = (os.path.expandvars(found) if kind == "windows"
                else shutil.which(found))
        if path and os.path.exists(path):
            try:
                subprocess.Popen([path, f"--app={url}",
                                  "--window-size=1280,860"],  # nosec B603
                                 stdin=subprocess.DEVNULL,
                                 stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL,
                                 start_new_session=True)
                return True
            except OSError:
                continue
    return False


def open_page(url: str) -> None:
    """URL in a window of its own when the setting asks for one and a
    browser that can make one is here, else in the browser. On a Mac the
    Flash app is the window."""

    if opens_in_window() and sys.platform != "darwin" and _app_window(url):
        return
    webbrowser.open(url)


# What flash --web opens once it serves: "browser", a tab in the browser
# (as it always did), or "app", Flash as an app of its own.
WEB_OPENS_SETTING = "FLASH_WEB_OPENS"


def web_opens_app() -> bool:
    return (os.environ.get(WEB_OPENS_SETTING) or "").strip() == "app"


def _mac_app() -> bool:
    """The Flash app, on a Mac that has it. It shows the Flash that
    running.json names, so it opens onto the one just started."""

    from . import launcher

    app = launcher.place()
    if not app.exists():
        return False
    try:
        subprocess.Popen(["/usr/bin/open", str(app)],  # nosec B603
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
        return True
    except OSError:
        return False


def open_web(url: str) -> None:
    """flash --web's page: in Flash's own app when the setting says so and
    there is one (the Flash app on a Mac, a browser's app window
    elsewhere), else in the browser."""

    if web_opens_app():
        if sys.platform == "darwin" and _mac_app():
            return
        if sys.platform != "darwin" and _app_window(url):
            return
    webbrowser.open(url)


def open_ui(port: int = DEFAULT_PORT, lan: bool = False,
            prompt: str = "") -> None:
    """flash://open: the web UI in the browser, the one already running
    if there is one, else a new one, served from here. With PROMPT (a
    flash://?prompt= link's), the page opens with it in the message box,
    not sent: it is read before anything is asked."""

    tail = f"#prompt={urllib.parse.quote(prompt)}" if prompt else ""
    url = running_url()
    if url:
        console.print(Text("Opening Flash.", style=DIM))
        # Flash.app opens the one running itself, in its window.
        if not macapp.window_shows_page():
            open_page(url + tail)
        return
    try:
        serve(port=port, open_browser=True, lan=lan, opener=open_page,
              **({"tail": tail} if tail else {}))
    except OSError:
        # A second press of the shortcut while the first is still starting
        # finds the port taken: the first one's page, once it answers.
        url = _await_running(10.0)
        if not url:
            raise
        if not macapp.window_shows_page():
            open_page(url + tail)


def _await_running(seconds: float) -> Optional[str]:
    """The link of a web UI that starts here within SECONDS, or None."""

    until = time.time() + seconds
    while True:
        url = running_url()
        if url or time.time() >= until:
            return url
        time.sleep(0.25)


def serve(
    port: int = DEFAULT_PORT, open_browser: bool = True, lan: bool = False,
    tail: str = "", opener=None,
) -> None:
    """Run the web UI until Ctrl+C."""

    server = _listen(port, lan)
    note_running(server)
    announce(server)
    console.print(Text("Ctrl+C stops it.", style=DIM))
    # One press: serving is all this process does, so there is nothing a
    # stray press would lose.
    interrupt.release()

    _attach(server, standalone=True)
    server.session.updates.check_in_background()

    if open_browser and over_ssh():
        console.print(Text(
            "Over SSH, so no browser here: forward the port (ssh -L "
            f"{server.port}:localhost:{server.port} ...) and open the "
            "link above where you are.", style=DIM))
    elif open_browser and not macapp.window_shows_page():
        # Flash.app shows the page in its own window: no tab beside it.
        (opener or webbrowser.open)(server.url + tail)

    running = [server]
    try:
        _serve(server, True, running)
    except KeyboardInterrupt:
        console.print(Text("Stopped.", style=DIM))
    finally:
        forget_running(server)
        running[0].server_close()
        plan = running[0].session.pending_uninstall
        if plan is not None:
            from . import uninstall_ui

            uninstall_ui.launch_after_close(plan)


# The server /web started from inside a terminal session, if any.
_background: Optional[Server] = None


def start_background(
    port: Optional[int] = None, lan: bool = False
) -> Server:
    """Serve on a thread of its own, beside the terminal session.

    A second /web with a different --lan choice starts over, since
    which interfaces a server listens on is fixed when it opens.
    """

    if _background is not None and _background.lan == lan and (
            port is None or _background.server_address[1] == port):
        return _background

    stop_background()
    server = _listen(DEFAULT_PORT if port is None else port, lan)
    note_running(server)
    _attach(server, standalone=False)
    server.session.updates.check_in_background()
    threading.Thread(
        target=_serve, args=(server, False, []), daemon=True,
    ).start()
    return server


def running_background() -> Optional[Server]:
    """The server /web started beside this session, if it runs."""

    return _background


def stop_background() -> bool:
    global _background

    if _background is None:
        return False

    forget_running(_background)
    _background.shutdown()
    _background.server_close()
    _background = None
    servers.stop()
    return True
