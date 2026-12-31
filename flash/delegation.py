"""Explicit model and computer targets for agent handoffs.

Only already-connected Flash servers are eligible. On the destination,
a delegated chat uses the normal authenticated command API and tool
approval path. No files, credentials or conversation history are copied.
"""

from __future__ import annotations

import re
import threading
from typing import Any

from . import modelaccounts, people, providers, remoteagent, servers

COMMANDS = {"delegation-catalog", "delegation-start",
            "delegation-status", "delegation-stop"}
MAX_TASK = 24000
MAX_RESULT = 12000
POLL_SECONDS = 2
MAX_MISSED_POLLS = 6
READ_TOOLS = frozenset(("glob", "grep", "read", "get_os", "get_date",
                        "web_search", "fetch", "reason", "more_output"))
BUILD_TOOLS = READ_TOOLS | {"shell", "write", "edit", "multi_edit"}
_MODES = ("ask", "careful", "auto", "ultra")
_start_lock = threading.Lock()


def _key(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", value.casefold())


def choose_model(asked: str, listed: list[str]) -> str:
    """Require a unique match; never guess between providers. Of a
    service's accounts, a name that says none means the default one."""
    asked = str(asked).strip()
    names = sorted(set(str(n) for n in listed if n))
    if asked.startswith("@") and asked not in names:
        settled = modelaccounts.shown(asked)
        asked = settled if settled in names else asked
    exact = [n for n in names if n.casefold() == asked.casefold()]
    if len(exact) == 1:
        return exact[0]
    key = _key(asked)
    namesakes = [n for n in names if key and key in (
        _key(n), _key(n.split("/")[-1].removesuffix(":latest")))]
    matches = _on_account(asked, namesakes or [
        n for n in names if key and key in _key(n.split("/")[-1])])
    if len(matches) == 1:
        return matches[0]
    if matches:
        raise ValueError("That model is ambiguous. Choose the full name: "
                         + ", ".join(matches[:20]))
    raise ValueError(f"No connected model called {asked!r}. Available: "
                     + (", ".join(names[:30]) or "none"))


def _on_account(asked: str, matches: list[str]) -> list[str]:
    """MATCHES on the accounts they run on when ASKED says none, each
    once. ValueError when the default account has none of them."""

    found: list[str] = []
    why = ""
    for name in matches:
        try:
            on = modelaccounts.picked(name, asked)
        except modelaccounts.NotOnAccount as exc:
            why = str(exc.error)
            continue
        if on not in found:
            found.append(on)
    if why and not found:
        raise ValueError(why)
    return found


def eligible_names(names: list[str]) -> list[str]:
    return sorted({n for n in names if not providers.routed(n)}
                  | providers.completion_models(names))


def local_models(host: str) -> list[str]:
    names = [m.model for m in providers.client(host).list().models if m.model]
    return eligible_names(names)


def computer(asked: str) -> dict:
    found = [s for s in servers.listing()
             if asked.casefold() in (s["id"].casefold(), s["name"].casefold())]
    if len(found) != 1:
        raise ValueError("Choose one connected computer by its exact name or "
                         "ID: " + ", ".join(s["name"] + " (" + s["id"] + ")"
                                            for s in servers.listing()))
    return found[0]


def request(target: dict, command: str, **fields: Any) -> dict:
    """Use only a still-saved, unchanged authenticated route."""
    if command not in COMMANDS | remoteagent.COMMANDS:
        raise ValueError("Unsupported delegation command")
    saved = servers.get(target["id"])
    address = saved["addresses"][0]
    if address != target["address"]:
        raise ValueError("The computer's address changed. "
                         "Reopen it in Computers.")
    jar = servers._jar(target["id"])
    if not jar:
        raise ValueError("Sign in to this computer in Computers first.")
    status, _, data = servers._ask(
        address, "POST", "/api/command", jar,
        body={"name": command, **fields}, seconds=20)
    said = servers._said(data)
    if not 200 <= status < 300 or not said or said.get("error"):
        raise ValueError(str((said or {}).get("error") or
                             "The computer refused the request. Update Flash "
                             "on both computers and check the sign-in.")[:500])
    return said


def targets(host: str, destination: str = "") -> dict:
    if destination and destination.casefold() not in (
            "local", "this computer"):
        target = computer(destination)
        return {"computer": target["name"],
                **request(target, "delegation-catalog")}
    try:
        models = local_models(host)
    except Exception:  # noqa: BLE001 -- remote machines still work
        models = []
    return {"computer": "This computer", "models": models,
            "other_computers": [{"id": row["id"], "name": row["name"]}
                                for row in servers.listing()]}


def choose_project(asked: str, projects: list[dict]) -> str:
    if not asked:
        return ""
    found = [p for p in projects if asked.casefold() in (
        str(p.get("id", "")).casefold(), str(p.get("name", "")).casefold())]
    if len(found) != 1:
        raise ValueError("Choose an existing project on that computer: " +
                         ", ".join(str(p.get("name", "")) for p in projects))
    return str(found[0]["id"])


def safe_mode(parent: str, destination: str) -> str:
    """Never give a delegated turn more authority than either computer."""
    levels = [_MODES.index(s) if s in _MODES else 0
              for s in (parent, destination)]
    return _MODES[min(*levels, 2)]


def receive(session, name: str, body: dict, browser: str,
            for_extension: str = "") -> dict:
    """Called only through Flash's ordinary authenticated HTTP command path."""
    from . import ai, web

    if (not browser or for_extension or people.device() or
            (people.enabled() and people.current() != people.OWNER)):
        raise ValueError("Delegation requires the destination owner's "
                         "signed-in browser.")
    if name == "delegation-catalog":
        names = web.list_models(ai) or []
        return {"models": eligible_names(names),
                "remote_agent_access": remoteagent.setting(),
                "remote_agent_gui": remoteagent.gui_status(),
                "projects": [{"id": p.id, "name": p.name}
                             for p in web.visible_projects()]}
    job = str(body.get("job") or "")
    if not re.fullmatch(r"[0-9a-f]{32}", job):
        raise ValueError("Invalid delegation ID.")
    with _start_lock:
        chat = next((c for c in list(session.chats.values())
                     if c.delegation_id == job and session.visible(c)), None)
        if name == "delegation-start" and chat is None:
            task = str(body.get("task") or "").strip()
            if not task or len(task) > MAX_TASK:
                raise ValueError("The task must contain 1 to 24000 "
                                 "characters.")
            names = web.list_models(ai) or []
            model = choose_model(str(body.get("model") or ""),
                                 eligible_names(names))
            project = str(body.get("project") or "")
            if project and not any(p.id == project
                                   for p in web.visible_projects()):
                raise ValueError("The destination project is not available.")
            chat = session.new_chat(project=project)
            chat.title = ("Delegated: " + " ".join(task.split()))[
                :web.TITLE_CHARS]
            chat.named = True
            chat.model = model
            chat.mode = safe_mode(str(body.get("mode") or ""), ai.mode())
            chat.delegation_id = job
            chat.delegation_read_only = body.get("read_only") is True
            session.save(chat)
            # Attribution: this is not a user's new direct instruction.
            note = ("[Delegated by another Flash chat. Complete only the "
                    "approved task below, in this computer's selected "
                    "project. "
                    "Follow this computer's permissions. Report what you "
                    "actually tested; do not push or merge unless asked.]\n\n")
            session.send(chat, note + task)
        if chat is None:
            raise ValueError("No such delegated task on this computer.")
        if name == "delegation-stop":
            session.halt(chat)
            return {"chat": chat.id, "stopping": True}
        if name == "delegation-start":
            return {"chat": chat.id, "model": chat.model, "mode": chat.mode}
        if name == "delegation-status":
            if chat.busy or chat.queued:
                return {"state": "running", "chat": chat.id,
                        "model": chat.model,
                        "approval": any(ask.chat == chat.id
                                        for ask in list(session.asks.values())
                                        )}
            error = next((str(e.get("text") or "") for e in reversed(chat.log)
                          if e.get("type") == "error"), "")
            answers = web.replies(chat, last=1, chars=MAX_RESULT)
            state = ("error" if error or not answers or chat.stop.is_set()
                     else "done")
            return {"state": state, "chat": chat.id, "model": chat.model,
                    "result": (error or ("Stopped." if chat.stop.is_set() else
                                         "\n".join(answers)
                                         or "No final reply."))[:MAX_RESULT]}
        raise ValueError("Unsupported delegation command.")
