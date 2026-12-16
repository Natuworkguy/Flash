"""What a phone works with besides chats: the code a chat changed (git),
the files in its folder, a board of cards, tasks that run on a schedule,
and notifications pushed to the phone while its app is closed.

The folder of a chat is its worktree, else its project's folder, else the
folder Flash runs in. Git is the user's own: commits carry their own name
and settings, and a push goes where the branch already pushes.

The board and the tasks are kept in ~/.flash/board.json and
~/.flash/tasks.json. A task is a message sent at the times its schedule
names ("every weekday at 9", or a cron line), in a new chat each time or
in the same one. Pushes go through Apple's push service with the user's
own key (~/.flash/apns-key.p8), set up from the phone, which needs a paid
developer account; or, without one, through a relay: a topic on a relay
server that a relay app on the phone subscribes to.
"""

from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess  # nosec B404
import threading
import time
import urllib.parse
import urllib.request
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any, Optional

from . import cron, workspace

PREFIXES = ("git-", "files", "file-read", "board", "task", "push-", "asset")

GIT_SECONDS = 30
PUSH_SECONDS = 120
MOST_DIFF = 200_000
MOST_FILE = 400_000
MOST_PICTURE = 4_000_000
MOST_LISTED = 500
MOST_CARDS = 500
MOST_TASKS = 100
COLUMNS = ["To do", "Doing", "Done"]
TASK_TICK = 30
PICTURES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
            ".gif": "image/gif", ".webp": "image/webp", ".heic": "image/heic"}
ASSETS = {"mermaid": ("mermaid", "mermaid.min.js")}

_lock = threading.RLock()


class WorkbenchError(ValueError):
    pass


def _home() -> Path:
    return Path.home() / ".flash"


def _read(name: str, empty: Any) -> Any:
    try:
        return json.loads((_home() / name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return empty


def _write(name: str, value: Any) -> None:
    path = _home() / name
    path.parent.mkdir(parents=True, exist_ok=True)
    kept = path.with_suffix(".tmp")
    kept.write_text(json.dumps(value, indent=1), encoding="utf-8")
    os.replace(kept, path)


def _plain(text: Any, most: int = 200) -> str:
    return " ".join(str(text or "").split())[:most]


# The chat's folder -----------------------------------------------------------


def folder_of(session: Any, chat_id: str) -> str:
    chat = session.chats.get(chat_id) if chat_id else None
    if chat is not None and chat.worktree and os.path.isdir(chat.worktree):
        return chat.worktree
    found = workspace.project(chat.project) if chat is not None and \
        chat.project else None
    return found.path if found else os.getcwd()


# Git -------------------------------------------------------------------------


def _git(folder: str, *args: str, seconds: int = GIT_SECONDS,
         check: bool = True) -> str:
    try:
        done = subprocess.run(  # nosec B603 B607
            ["git", "-C", folder, *args], capture_output=True, text=True,
            timeout=seconds, env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
    except FileNotFoundError:
        raise WorkbenchError("Git isn't installed on this computer.") from None
    except subprocess.TimeoutExpired:
        raise WorkbenchError("Git took too long to answer.") from None
    if check and done.returncode:
        said = (done.stderr or done.stdout).strip().splitlines()
        raise WorkbenchError(said[-1] if said else "Git said no.")
    return done.stdout


def _top(folder: str) -> str:
    try:
        return _git(folder, "rev-parse", "--show-toplevel").strip()
    except WorkbenchError:
        raise WorkbenchError("This chat's folder isn't a git repository."
                             ) from None


STATES = {"M": "changed", "A": "added", "D": "deleted", "R": "renamed",
          "C": "copied", "U": "conflict", "?": "new", "T": "changed"}


def git_status(folder: str) -> dict:
    top = _top(folder)
    branch = _git(top, "rev-parse", "--abbrev-ref", "HEAD", check=False
                  ).strip() or "(no commits yet)"
    upstream = _git(top, "rev-parse", "--abbrev-ref", "@{u}", check=False
                    ).strip()
    ahead = behind = 0
    if upstream and not upstream.startswith("fatal"):
        counts = _git(top, "rev-list", "--left-right", "--count",
                      "@{u}...HEAD", check=False).split()
        if len(counts) == 2:
            behind, ahead = int(counts[0]), int(counts[1])
    else:
        upstream = ""
    files = []
    raw = _git(top, "status", "--porcelain=v1", "-z", "-uall")
    parts = raw.split("\0")
    at = 0
    while at < len(parts):
        line = parts[at]
        at += 1
        if len(line) < 4:
            continue
        index, tree, path = line[0], line[1], line[3:]
        if index in "RC":
            at += 1  # the name it had before
        mark = tree if tree not in " " else index
        files.append({"path": path, "state": STATES.get(mark, "changed"),
                      "staged": index not in " ?"})
        if len(files) >= MOST_LISTED:
            break
    return {"repo": os.path.basename(top), "folder": top, "branch": branch,
            "upstream": upstream, "ahead": ahead, "behind": behind,
            "files": files}


def git_diff(folder: str, path: str) -> dict:
    top = _top(folder)
    _inside(top, path)
    text = _git(top, "diff", "HEAD", "--", path, check=False)
    if not text.strip():
        text = _git(top, "diff", "--no-index", "--", os.devnull, path,
                    check=False)
    if not text.strip():
        text = _git(top, "diff", "--cached", "--", path, check=False)
    return {"path": path, "diff": text[:MOST_DIFF],
            "cut": len(text) > MOST_DIFF}


def git_log(folder: str, count: int = 30) -> dict:
    top = _top(folder)
    out = _git(top, "log", f"-n{max(1, min(count, 100))}",
               "--format=%h%x1f%s%x1f%an%x1f%at", check=False)
    commits = []
    for line in out.splitlines():
        bits = line.split("\x1f")
        if len(bits) == 4:
            commits.append({"hash": bits[0], "subject": bits[1],
                            "author": bits[2], "at": float(bits[3] or 0)})
    return {"commits": commits}


def git_commit(folder: str, message: str, paths: Optional[list] = None
               ) -> dict:
    message = str(message or "").strip()
    if not message:
        raise WorkbenchError("A commit needs a message.")
    top = _top(folder)
    picked = [str(p) for p in paths or [] if str(p).strip()]
    for path in picked:
        _inside(top, path)
    if picked:
        _git(top, "add", "-A", "--", *picked)
    else:
        _git(top, "add", "-A")
    if not _git(top, "diff", "--cached", "--name-only").strip():
        raise WorkbenchError("Nothing to commit.")
    _git(top, "commit", "-q", "-m", message)
    made = _git(top, "log", "-n1", "--format=%h%x1f%s").strip().split("\x1f")
    return {"hash": made[0], "subject": made[-1],
            "said": f"Committed {made[0]}: {made[-1]}"}


def git_push(folder: str) -> dict:
    top = _top(folder)
    upstream = _git(top, "rev-parse", "--abbrev-ref", "@{u}", check=False
                    ).strip()
    if upstream and not upstream.startswith("fatal"):
        _git(top, "push", "-q", seconds=PUSH_SECONDS)
    else:
        if not _git(top, "remote", check=False).strip():
            raise WorkbenchError("This repository has nowhere to push to.")
        _git(top, "push", "-q", "-u", "origin", "HEAD",
             seconds=PUSH_SECONDS)
    return {"said": "Pushed."}


def git_pull(folder: str) -> dict:
    top = _top(folder)
    _git(top, "pull", "-q", "--ff-only", seconds=PUSH_SECONDS)
    return {"said": "Up to date."}


# Files -----------------------------------------------------------------------


def _inside(base: str, rel: str) -> str:
    root = os.path.realpath(base)
    path = os.path.realpath(os.path.join(root, rel or ""))
    if path != root and not path.startswith(root + os.sep):
        raise WorkbenchError("That's outside this chat's folder.")
    return path


def files(folder: str, rel: str = "", hidden: bool = False) -> dict:
    path = _inside(folder, rel)
    if not os.path.isdir(path):
        raise WorkbenchError("That folder isn't there.")
    entries = []
    with os.scandir(path) as listed:
        for entry in listed:
            if entry.name == ".git" or (entry.name.startswith(".")
                                        and not hidden):
                continue
            try:
                is_dir = entry.is_dir()
                size = 0 if is_dir else entry.stat().st_size
            except OSError:
                continue
            entries.append({"name": entry.name, "dir": is_dir, "size": size})
    entries.sort(key=lambda e: (not e["dir"], e["name"].lower()))
    root = os.path.realpath(folder)
    return {"folder": os.path.basename(root) or root,
            "path": os.path.relpath(path, root).replace(os.sep, "/")
            if path != root else "",
            "entries": entries[:MOST_LISTED],
            "cut": len(entries) > MOST_LISTED}


def file_read(folder: str, rel: str) -> dict:
    path = _inside(folder, rel)
    if not os.path.isfile(path):
        raise WorkbenchError("That file isn't there.")
    size = os.path.getsize(path)
    kind = PICTURES.get(os.path.splitext(path)[1].lower())
    if kind:
        if size > MOST_PICTURE:
            return {"path": rel, "size": size, "binary": True}
        data = Path(path).read_bytes()
        return {"path": rel, "size": size, "mime": kind,
                "data": base64.b64encode(data).decode()}
    with open(path, "rb") as kept:
        head = kept.read(MOST_FILE + 1)
    if b"\0" in head[:8000]:
        return {"path": rel, "size": size, "binary": True}
    return {"path": rel, "size": size,
            "text": head[:MOST_FILE].decode("utf-8", "replace"),
            "cut": size > MOST_FILE}


# The board -------------------------------------------------------------------


def board() -> dict:
    with _lock:
        kept = _read("board.json", {})
        columns = [c for c in kept.get("columns") or [] if isinstance(c, str)]
        return {"columns": columns or list(COLUMNS),
                "cards": [c for c in kept.get("cards") or []
                          if isinstance(c, dict)]}


def _keep_board(value: dict) -> dict:
    _write("board.json", value)
    return value


def _card(value: dict, card_id: str) -> dict:
    for card in value["cards"]:
        if card.get("id") == card_id:
            return card
    raise WorkbenchError("That card isn't on the board any more.")


def board_add(title: str, notes: str = "", column: str = "") -> dict:
    title = _plain(title)
    if not title:
        raise WorkbenchError("A card needs a title.")
    with _lock:
        value = board()
        if len(value["cards"]) >= MOST_CARDS:
            raise WorkbenchError("The board is full.")
        now = time.time()
        value["cards"].append({
            "id": uuid.uuid4().hex[:8], "title": title,
            "notes": str(notes or "")[:4000],
            "column": column if column in value["columns"]
            else value["columns"][0],
            "chat": "", "at": now, "updated": now})
        return _keep_board(value)


def board_update(card_id: str, body: dict) -> dict:
    with _lock:
        value = board()
        card = _card(value, card_id)
        if "title" in body and _plain(body["title"]):
            card["title"] = _plain(body["title"])
        if "notes" in body:
            card["notes"] = str(body["notes"] or "")[:4000]
        if body.get("column") in value["columns"]:
            card["column"] = body["column"]
            value["cards"].remove(card)
            same = [c for c in value["cards"]
                    if c.get("column") == card["column"]]
            index = int(body.get("index", len(same)) or 0)
            index = max(0, min(index, len(same)))
            where = (value["cards"].index(same[index]) if index < len(same)
                     else len(value["cards"]))
            value["cards"].insert(where, card)
        if "chat" in body:
            card["chat"] = str(body["chat"] or "")
        card["updated"] = time.time()
        return _keep_board(value)


def board_delete(card_id: str) -> dict:
    with _lock:
        value = board()
        value["cards"] = [c for c in value["cards"] if c.get("id") != card_id]
        return _keep_board(value)


# Tasks -----------------------------------------------------------------------


def tasks() -> list[dict]:
    with _lock:
        return [t for t in _read("tasks.json", []) if isinstance(t, dict)]


def _schedule(text: str) -> str:
    try:
        return cron.parse(text)
    except ValueError as exc:
        raise WorkbenchError(str(exc) or "That schedule doesn't read."
                             ) from None


def _with_next(task: dict, now: Optional[float] = None) -> dict:
    now = time.time() if now is None else now
    upcoming = cron.next_after(task["cron"], now) if task.get("on") else None
    return {**task, "when": cron.words(task["cron"]), "next": upcoming or 0}


def task_list(now: Optional[float] = None) -> dict:
    return {"tasks": [_with_next(t, now) for t in tasks()]}


def task_save(body: dict, task_id: str = "") -> dict:
    name = _plain(body.get("name"), 80)
    prompt = str(body.get("prompt") or "").strip()[:8000]
    if not prompt:
        raise WorkbenchError("A task needs something to ask Flash.")
    expr = _schedule(str(body.get("schedule") or ""))
    with _lock:
        every = tasks()
        found = next((t for t in every if t.get("id") == task_id), None)
        if found is None:
            if len(every) >= MOST_TASKS:
                raise WorkbenchError("There are too many tasks.")
            found = {"id": uuid.uuid4().hex[:8], "chat": "", "last": 0,
                     "on": True, "made": time.time()}
            every.append(found)
        found.update({
            "name": name or _plain(prompt, 48), "prompt": prompt,
            "cron": expr, "project": str(body.get("project") or ""),
            "same_chat": bool(body.get("same_chat")),
        })
        if "on" in body:
            found["on"] = bool(body["on"])
        _write("tasks.json", every)
        return {"task": _with_next(found), **task_list()}


def task_delete(task_id: str) -> dict:
    with _lock:
        _write("tasks.json", [t for t in tasks() if t.get("id") != task_id])
    return task_list()


def due(now: float) -> list[dict]:
    """Tasks whose time came since they last ran (or were made)."""

    found = []
    for task in tasks():
        if not task.get("on"):
            continue
        since = max(float(task.get("last") or 0),
                    float(task.get("made") or 0), now - 3600)
        upcoming = cron.next_after(task["cron"], since)
        if upcoming is not None and upcoming <= now:
            found.append(task)
    return found


def mark_ran(task_id: str, chat: str, now: float) -> None:
    with _lock:
        every = tasks()
        for task in every:
            if task.get("id") == task_id:
                task["last"] = now
                task["chat"] = chat
        _write("tasks.json", every)


def run_task(session: Any, task: dict, now: Optional[float] = None) -> str:
    now = time.time() if now is None else now
    chat = None
    if task.get("same_chat") and task.get("chat"):
        chat = session.chats.get(task["chat"])
    if chat is None:
        chat = session.new_chat(str(task.get("project") or ""))
        chat.title = task.get("name") or chat.title
    mark_ran(task["id"], chat.id, now)
    session.send(chat, task["prompt"])
    return chat.id


def _tick(session: Any) -> None:
    while True:
        time.sleep(TASK_TICK)
        now = time.time()
        for task in due(now):
            try:
                run_task(session, task, now)
            except Exception as exc:  # noqa: BLE001 -- keep ticking
                session.hub.note("notify", "A task didn't run",
                                 f"{task.get('name')}: {exc}")


# Push ------------------------------------------------------------------------


def push_settings() -> dict:
    kept = _read("push.json", {})
    return {"key_id": str(kept.get("key_id") or ""),
            "team_id": str(kept.get("team_id") or ""),
            "topic": str(kept.get("topic") or ""),
            "devices": [d for d in kept.get("devices") or []
                        if isinstance(d, dict) and d.get("token")],
            "relay": str(kept.get("relay") or ""),
            "relay_token": str(kept.get("relay_token") or ""),
            "relay_text": bool(kept.get("relay_text"))}


def _key_path() -> Path:
    return _home() / "apns-key.p8"


def push_status() -> dict:
    kept = push_settings()
    return {"ready": bool(kept["key_id"] and kept["team_id"]
                          and kept["topic"] and _key_path().is_file()),
            "key_id": kept["key_id"], "team_id": kept["team_id"],
            "topic": kept["topic"],
            "devices": [{"name": d.get("name", ""), "env": d.get("env", ""),
                         "device": d.get("device", "")}
                        for d in kept["devices"]],
            "relay": kept["relay"], "relay_text": kept["relay_text"],
            "relay_token": bool(kept["relay_token"])}


def push_setup(body: dict) -> dict:
    key = str(body.get("key") or "")
    kept = push_settings()
    if key:
        if "PRIVATE KEY" not in key:
            raise WorkbenchError("That isn't a push key (.p8) file.")
        path = _key_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(key, encoding="utf-8")
        os.chmod(path, 0o600)
    for field in ("key_id", "team_id", "topic"):
        if body.get(field):
            kept[field] = _plain(body[field], 100)
    _write("push.json", kept)
    _jwt_cache.clear()
    return push_status()


def push_register(body: dict, device: str, person: str = "") -> dict:
    token = "".join(ch for ch in str(body.get("token") or "")
                    if ch in "0123456789abcdefABCDEF")
    if len(token) < 32:
        raise WorkbenchError("That isn't a push token.")
    with _lock:
        kept = push_settings()
        kept["devices"] = [d for d in kept["devices"]
                           if d.get("token") != token
                           and not (device and d.get("device") == device)]
        kept["devices"].append({
            "token": token, "device": device,
            "env": "development" if body.get("env") == "development"
            else "production",
            "name": _plain(body.get("name"), 60), "person": person,
            "server": _plain(body.get("server"), 60), "at": time.time()})
        if body.get("topic") and not kept["topic"]:
            kept["topic"] = _plain(body["topic"], 100)
        _write("push.json", kept)
    return push_status()


def push_unregister(device: str, token: str = "") -> dict:
    with _lock:
        kept = push_settings()
        kept["devices"] = [d for d in kept["devices"]
                           if not ((device and d.get("device") == device)
                                   or (token and d.get("token") == token))]
        _write("push.json", kept)
    return push_status()


_jwt_cache: dict = {}


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def raw_signature(der: bytes) -> bytes:
    """An ECDSA signature as DER, made the 64 bytes a JWT carries."""

    from cryptography.hazmat.primitives.asymmetric.utils import (
        decode_dss_signature,
    )

    r, s = decode_dss_signature(der)
    return r.to_bytes(32, "big") + s.to_bytes(32, "big")


def _jwt(kept: dict, now: float) -> str:
    made = _jwt_cache.get("token")
    if made and now - _jwt_cache.get("at", 0) < 40 * 60:
        return made
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    key = serialization.load_pem_private_key(_key_path().read_bytes(),
                                             password=None)
    if not isinstance(key, ec.EllipticCurvePrivateKey):
        raise WorkbenchError("That push key isn't an Apple push key.")
    head = _b64(json.dumps({"alg": "ES256", "kid": kept["key_id"]}).encode())
    claims = _b64(json.dumps({"iss": kept["team_id"],
                              "iat": int(now)}).encode())
    signed = key.sign(f"{head}.{claims}".encode(), ec.ECDSA(hashes.SHA256()))
    token = f"{head}.{claims}.{_b64(raw_signature(signed))}"
    _jwt_cache.update(token=token, at=now)
    return token


CATEGORIES = {"ask": "flash.ask", "reply": "flash.reply"}


def payload(note: dict, server: str = "") -> dict:
    alert = {"title": note.get("title") or "Flash",
             "body": note.get("text") or ""}
    aps: dict = {"alert": alert, "sound": "default"}
    if note.get("kind") in CATEGORIES:
        aps["category"] = CATEGORIES[note["kind"]]
    if note.get("chat"):
        aps["thread-id"] = note["chat"]
    return {"aps": aps, "chat": note.get("chat", ""), "server": server,
            "kind": note.get("kind", "")}


def _send_one(kept: dict, device: dict, body: dict, now: float) -> int:
    host = ("api.sandbox.push.apple.com" if device.get("env") == "development"
            else "api.push.apple.com")
    curl = shutil.which("curl")
    if not curl:
        raise WorkbenchError("Pushing needs curl on this computer.")
    done = subprocess.run(  # nosec B603
        [curl, "-sS", "--http2", "-o", os.devnull, "-w", "%{http_code}",
         "-H", f"authorization: bearer {_jwt(kept, now)}",
         "-H", f"apns-topic: {kept['topic']}",
         "-H", "apns-push-type: alert", "-H", "apns-priority: 10",
         "--data-binary", "@-",
         f"https://{host}/3/device/{device['token']}"],
        input=json.dumps(body), capture_output=True, text=True, timeout=20)
    try:
        return int(done.stdout.strip()[-3:])
    except ValueError:
        return 0


def push(note: dict, now: Optional[float] = None,
         may: Optional[Callable[[dict, dict], bool]] = None) -> int:
    """NOTE pushed to every phone that asked for them and MAY see it, and
    to the relay when one is set; how many took it. A phone Apple says is
    gone is forgotten."""

    kept = push_settings()
    sent = 0
    if kept["relay"] and (may is None or may({}, note)):
        sent += relay(note, kept)
    if not push_status()["ready"]:
        return sent
    now = time.time() if now is None else now
    gone = []
    for device in kept["devices"]:
        if may is not None and not may(device, note):
            continue
        try:
            code = _send_one(kept, device, payload(note, device.get("server",
                                                                    "")), now)
        except (OSError, subprocess.SubprocessError, WorkbenchError,
                ValueError):
            continue
        if code == 200:
            sent += 1
        elif code in (400, 410):
            gone.append(device["token"])
    for token in gone:
        push_unregister("", token)
    return sent


# A relay ---------------------------------------------------------------------
# Without an Apple developer account an app can't be pushed to. A relay can:
# Flash sends each note to a topic on a relay server, and a relay app on the
# phone that subscribes to that topic shows it; tapping it opens Flash.

RELAY_SECONDS = 15
TAGS = {"ask": ["question"], "reply": ["speech_balloon"], "call": ["phone"]}


def relay_setup(body: dict) -> dict:
    """The relay's address (https://server/topic), whether notes carry
    what Flash wrote or only what happened, and its access token if the
    topic is protected. An empty address turns it off."""

    with _lock:
        kept = push_settings()
        if "relay" in body:
            address = str(body.get("relay") or "").strip()
            if address:
                parsed = urllib.parse.urlsplit(address)
                if parsed.scheme not in ("https", "http") or not \
                        parsed.netloc or parsed.path.strip("/") == "":
                    raise WorkbenchError(
                        "A relay address looks like https://server/topic.")
            kept["relay"] = address
        if "relay_text" in body:
            kept["relay_text"] = bool(body["relay_text"])
        if "relay_token" in body:
            kept["relay_token"] = str(body["relay_token"] or "").strip()
        _write("push.json", kept)
    return push_status()


def relay_message(note: dict, kept: dict) -> dict:
    """What goes to the relay for NOTE: a server, a topic and the JSON."""

    parsed = urllib.parse.urlsplit(kept["relay"])
    topic = parsed.path.strip("/").split("/")[-1]
    title = note.get("title") or "Flash"
    text = note.get("text") or ""
    if not kept["relay_text"] or not text:
        text = {"ask": "Flash is asking you something.",
                "reply": "Flash replied."}.get(note.get("kind", ""),
                                               "Flash has something for you.")
    body = {"topic": topic, "title": title, "message": text,
            "tags": TAGS.get(note.get("kind", ""), [])}
    if note.get("chat"):
        body["click"] = f"flash://chat/{note['chat']}"
    root = urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, "", "",
                                    ""))
    return {"url": root, "json": body}


def relay(note: dict, kept: Optional[dict] = None) -> int:
    """NOTE sent to the relay: 1 if it took it."""

    kept = push_settings() if kept is None else kept
    if not kept["relay"]:
        return 0
    made = relay_message(note, kept)
    request = urllib.request.Request(  # nosec B310: an address he set
        made["url"], data=json.dumps(made["json"]).encode(),
        headers={"Content-Type": "application/json",
                 **({"Authorization": f"Bearer {kept['relay_token']}"}
                    if kept["relay_token"] else {})},
        method="POST")
    try:
        with urllib.request.urlopen(  # nosec B310
                request, timeout=RELAY_SECONDS) as answer:
            return 1 if 200 <= answer.status < 300 else 0
    except (OSError, ValueError):
        return 0


def _may_see(session: Any) -> Callable[[dict, dict], bool]:
    """Whether a phone may be told of a note: a team's member only of the
    chats they may see."""

    from . import people

    def may(device: dict, note: dict) -> bool:
        chat = session.chats.get(str(note.get("chat") or ""))
        if chat is None or not people.enabled():
            return True
        return people.can_see(chat.owner, chat.shared,
                              device.get("person") or people.OWNER)

    return may


# Started with the server -----------------------------------------------------


def start(session: Any) -> None:
    may = _may_see(session)
    session.hub.listeners.append(lambda note: threading.Thread(
        target=push, args=(note,), kwargs={"may": may}, daemon=True,
        name="push").start())
    threading.Thread(target=_tick, args=(session,), daemon=True,
                     name="tasks").start()


# The page's commands ---------------------------------------------------------


def command(session: Any, name: str, arg: str, chat_id: str, body: dict,
            device: Callable[[], str], person: str = "") -> dict:
    """One of the phone's commands, NAME, with ARG and BODY, from the
    paired DEVICE (its id, asked for when needed) of PERSON."""

    if name == "asset":
        found = ASSETS.get(arg)
        if found is None:
            raise WorkbenchError("No such asset.")
        path = Path(__file__).parent / "web" / found[0] / found[1]
        return {"name": arg, "text": path.read_text(encoding="utf-8")}
    if name.startswith("board"):
        return _board_command(session, name, arg, body)
    if name.startswith("task"):
        return _task_command(session, name, arg, body)
    if name.startswith("push-"):
        if name == "push-status":
            return push_status()
        if name == "push-setup":
            return push_setup(body)
        if name == "push-relay":
            return relay_setup(body)
        if name == "push-register":
            return push_register(body, device(), person)
        if name == "push-unregister":
            return push_unregister(device(), str(body.get("token") or ""))
        if name == "push-test":
            sent = push({"kind": "notify", "title": "Flash",
                         "text": "Notifications reach this phone."})
            return {"sent": sent, **push_status()}
        raise WorkbenchError("No such push step.")

    folder = folder_of(session, chat_id)
    if name == "files":
        return files(folder, arg, bool(body.get("hidden")))
    if name == "file-read":
        return file_read(folder, arg)
    chat = session.chats.get(chat_id) if chat_id else None
    if name in ("git-commit", "git-pull") and chat is not None and \
            (chat.busy or chat.queued):
        raise WorkbenchError("Wait for the reply to finish first.")
    if name == "git-status":
        return git_status(folder)
    if name == "git-diff":
        return git_diff(folder, arg)
    if name == "git-log":
        return git_log(folder)
    if name == "git-commit":
        return git_commit(folder, str(body.get("message") or arg),
                          body.get("paths"))
    if name == "git-push":
        return git_push(folder)
    if name == "git-pull":
        return git_pull(folder)
    raise WorkbenchError("No such step.")


def _board_command(session: Any, name: str, arg: str, body: dict) -> dict:
    if name == "board":
        return board()
    if name == "board-add":
        return board_add(str(body.get("title") or arg),
                         str(body.get("notes") or ""),
                         str(body.get("column") or ""))
    if name == "board-update":
        return board_update(arg, body)
    if name == "board-delete":
        return board_delete(arg)
    if name == "board-start":
        value = board()
        card = _card(value, arg)
        chat = session.new_chat(str(body.get("project") or ""))
        chat.title = card["title"]
        said = card["title"] + (f"\n\n{card['notes']}" if card.get("notes")
                                else "")
        session.send(chat, said)
        moved = board_update(arg, {"chat": chat.id, "column":
                                   value["columns"][min(1, len(
                                       value["columns"]) - 1)]})
        return {**moved, "chat": chat.id}
    raise WorkbenchError("No such board step.")


def _task_command(session: Any, name: str, arg: str, body: dict) -> dict:
    if name == "tasks":
        return task_list()
    if name == "task-save":
        return task_save(body, arg)
    if name == "task-delete":
        return task_delete(arg)
    if name == "task-run":
        found = next((t for t in tasks() if t.get("id") == arg), None)
        if found is None:
            raise WorkbenchError("That task isn't there any more.")
        return {"chat": run_task(session, found), **task_list()}
    raise WorkbenchError("No such task step.")
