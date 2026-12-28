"""An authenticated Flash can grant one local agent access to this host.

A grant does not run an inference model here. The source agent runs its
normal model and sends bounded tool calls, never authentication keys, via
the already signed-in Flash computer connection. All grants are in memory,
bound to their issuing browser and destination session, and expire.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import io
import json
import os
import re
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import people

SETTING = "REMOTE_AGENT_ACCESS"
REVISION = "REMOTE_AGENT_ACCESS_REVISION"
MODES = ("off", "inspect", "terminal")
LEASE_SECONDS = 30 * 60
HEARTBEAT_SECONDS = 90
MAX_GRANTS = 12
MAX_CALLS = 120
MAX_ARGS = 128_000
MAX_OUTPUT = 48_000
MAX_SCREEN_BYTES = 1_200_000
POLL_SECONDS = 0.25
COMMANDS = {"remote-agent-grant", "remote-agent-call", "remote-agent-poll",
            "remote-agent-revoke"}
# Only these tools, with the public tool arguments; never is_user,
# background, sandbox overrides, tools from extensions, or credentials.
READ_TOOLS = {
    "get_os": set(), "get_date": set(), "glob": {"pattern", "path"},
    "remote_list_directory": {"path", "show_hidden", "cwd_only"},
    "grep": {"pattern", "path", "glob_filter", "case_insensitive"},
    "read": {"path", "offset", "limit"},
}
WRITE_TOOLS = {
    "shell": {"command", "timeout", "description"},
    "write": {"path", "content", "append"},
    "edit": {"path", "old_string", "new_string", "replace_all"},
    "multi_edit": {"path", "edits"},
}
DIRECTORY_SCHEMA = {
    "type": "function",
    "function": {
        "name": "remote_list_directory",
        "description": (
            "Read the destination's actual working directory and list its "
            "immediate entries, like non-recursive ls. Works with "
            "inspection-only access; no shell is run. Use for ls or pwd "
            "instead of asking for broader terminal permission."),
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Directory, "
                         "relative to the granted folder (default .)"},
                "show_hidden": {"type": "boolean",
                                "description": "Include dotfiles (ls -A)."},
                "cwd_only": {"type": "boolean",
                             "description": "Only the working folder (pwd)."},
            },
        },
    },
}
MAX_LIST_ENTRIES = 500
MAX_LIST_SCAN = 10000
_ID = re.compile(r"[0-9a-f]{32}")
_LOCK = threading.RLock()
_GUI_LOCK = threading.Lock()


@dataclass
class Call:
    id: str
    result: str = ""
    done: bool = False
    image: str = field(default="", repr=False)


@dataclass
class Grant:
    id: str
    browser: str
    session: Any
    chat: Any
    folder: str
    task: str
    mode: str
    read_only: bool
    expires: float
    seen: float
    revision: str
    gui: bool = False
    calls: dict[str, Call] = field(default_factory=dict)
    revoked: bool = False


_GRANTS: dict[str, Grant] = {}
_FILE_SCOPE = threading.local()


def _desktop(kind: str) -> bool:
    """A GUI session must actually be available to this host process."""
    if kind == "linux":
        return bool(os.environ.get("DISPLAY"))  # Computer Use needs X11
    if kind == "mac":
        try:
            return os.stat("/dev/console").st_uid == os.getuid()
        except OSError:
            return False
    if kind == "windows":
        import ctypes

        try:
            user = ctypes.windll.user32
            user.OpenInputDesktop.restype = ctypes.c_void_p
            user.CloseDesktop.argtypes = [ctypes.c_void_p]
            desktop = user.OpenInputDesktop(0, False, 1)
            if desktop:
                user.CloseDesktop(desktop)
                return True
        except (AttributeError, OSError):
            return False
    return False


def gui_status() -> dict:
    from . import computeruse

    reason = ""
    if setting() != "terminal":
        reason = "Terminal and files must be enabled for remote GUI control."
    elif not computeruse.enabled():
        reason = "Computer Use is off on the destination."
    elif not _desktop(computeruse.system()):
        reason = "No usable graphical desktop session on the destination."
    else:
        reason = computeruse.missing()
    if reason:
        return {"available": False, "reason": reason}
    return {"available": True, "system": computeruse.system(),
            "fast": computeruse.fast()}


def source_vision(host: str, model: str) -> bool:
    """Remote screens are sensitive: unlike ordinary images, fail closed
    when a provider does not explicitly report vision capability."""
    from . import routing, sysprompt

    capabilities = sysprompt._show(
        host, routing.preset_model(model)).get("capabilities")
    return isinstance(capabilities, list) and "vision" in capabilities


def gui_authorized() -> bool:
    grant = getattr(_FILE_SCOPE, "grant", None)
    return bool(grant and grant.gui and not grant.read_only
                and _live(grant) and gui_status()["available"])


def _screen_bytes(image: bytes) -> bytes:
    """Bound screenshot transport without changing its coordinate system."""
    if len(image) <= MAX_SCREEN_BYTES:
        if image.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8")):
            return image
        raise ValueError("The screenshot has an unsupported format.")
    try:
        from PIL import Image

        with Image.open(io.BytesIO(image)) as picture:
            rgb = picture.convert("RGB")
            for quality in (85, 65, 45, 25):
                buffer = io.BytesIO()
                rgb.save(buffer, format="JPEG", quality=quality)
                packed = buffer.getvalue()
                if len(packed) <= MAX_SCREEN_BYTES:
                    return packed
    except (ImportError, OSError, ValueError):
        raise ValueError(
            "Screenshot exceeds the remote transfer limit.") from None
    raise ValueError("Screenshot exceeds the remote transfer limit.")


def capture_gui_image(image: bytes) -> None:
    """Store this grant/call's screenshot, never in the global image queue."""
    from . import agentguard, computeruse

    grant = getattr(_FILE_SCOPE, "grant", None)
    call = getattr(_FILE_SCOPE, "call", None)
    if (grant is None or call is None or not gui_authorized()
            or not computeruse.holds(grant.chat.id)
            or computeruse.screen_locked()):
        raise ValueError("Remote screen access ended or the screen is locked.")
    why = agentguard.check(computeruse.system())
    if why:
        raise ValueError(f"Remote screenshot withheld: {why}")
    encoded = base64.b64encode(_screen_bytes(image)).decode("ascii")
    with _LOCK:
        if not _live(grant):
            raise ValueError("Remote screen permission ended.")
        call.image = encoded


def _inside(root: Path, path: Path) -> bool:
    try:
        resolved = path.resolve()
        if not resolved.is_relative_to(root):
            return False
        # Direct file tools cannot ask for the Flash configuration,
        # credentials or symlink into these directories.
        from . import paths, sandbox

        hidden = [paths.FLASH_DIR.resolve(),
                  Path(paths.ENV_PATH).resolve()]
        hidden.extend((Path.home() / name).resolve()
                      for name in sandbox.SECRET_PLACES)
        return (resolved.name not in (".env", ".flash.env", ".git-credentials")
                and not any(resolved.is_relative_to(d) for d in hidden))
    except (OSError, ValueError, RuntimeError):
        return False


def file_ok(path: Path) -> bool:
    root = getattr(_FILE_SCOPE, "root", None)
    return root is None or _inside(root, path)


@contextlib.contextmanager
def file_scope(grant: Grant, call: Call):
    before = getattr(_FILE_SCOPE, "grant", None)
    old_root = getattr(_FILE_SCOPE, "root", None)
    old_call = getattr(_FILE_SCOPE, "call", None)
    _FILE_SCOPE.root = Path(grant.folder).resolve()
    _FILE_SCOPE.grant = grant
    _FILE_SCOPE.call = call
    try:
        yield
    finally:
        _FILE_SCOPE.root = old_root
        _FILE_SCOPE.grant = before
        _FILE_SCOPE.call = old_call


def in_grant() -> bool:
    return getattr(_FILE_SCOPE, "grant", None) is not None


def cancelled() -> bool:
    grant = getattr(_FILE_SCOPE, "grant", None)
    return bool(grant and not _live(grant))


def setting() -> str:
    from .notify import _saved

    value = _saved(SETTING).lower()
    return value if value in MODES else "off"


def _revision() -> str:
    from .notify import _saved

    return _saved(REVISION)


def set_setting(value: str) -> None:
    from .envfile import set_env_var
    from .paths import ENV_PATH

    if value not in MODES:
        raise ValueError("Remote agent access: off, inspect or terminal.")
    set_env_var(ENV_PATH, SETTING, value)
    set_env_var(ENV_PATH, REVISION, uuid.uuid4().hex)
    # A setting change revokes old permissions across CLI and host processes,
    # even if switching back.
    revoke_all()


def active(session) -> bool:
    """A live remote credential or its work must survive until release."""
    with _LOCK:
        return any(g.session is session and _live(g)
                   for g in _GRANTS.values())


def revoke_all() -> None:
    with _LOCK:
        for grant in list(_GRANTS.values()):
            _revoke(grant)


def _revoke(grant: Grant) -> None:
    if not grant.revoked:
        grant.revoked = True
        grant.session.halt(grant.chat)
        if grant.gui:
            from . import computeruse

            computeruse.end(grant.chat.id)
        grant.calls.clear()


def _hash(browser: str) -> str:
    return hashlib.sha256(browser.encode()).hexdigest()


def _owner(session, browser: str, extension: str) -> None:
    about = session.access.about(browser)
    if (not browser or extension or people.device() or
            (people.enabled() and people.current() != people.OWNER) or
            not about or about.get("ext") or about.get("product") or
            "FlashDevice/" in about.get("agent", "")):
        raise ValueError("Remote agent access needs the destination owner's "
                         "signed-in browser.")


def _live(grant: Grant) -> bool:
    now = time.monotonic()
    mode = setting()
    if grant.gui:
        from . import computeruse

        if not computeruse.enabled():
            return False
    return (not grant.revoked and not grant.chat.stop.is_set()
            and grant.revision == _revision()
            and mode != "off" and (grant.read_only or mode == "terminal")
            and now < grant.expires and now - grant.seen < HEARTBEAT_SECONDS)


def _monitor(grant: Grant, browser: str) -> None:
    while True:
        time.sleep(.5)
        with _LOCK:
            if not _live(grant) or not grant.session.access.about(browser):
                _revoke(grant)
                return


def _current(session, browser: str, job: str) -> Grant:
    grant = _GRANTS.get(job)
    if (grant is None or grant.session is not session or
            grant.browser != _hash(browser)):
        raise ValueError("No remote access grant for this agent/browser.")
    if not _live(grant):
        _revoke(grant)
        raise ValueError("Remote agent permission ended; ask for a new grant.")
    grant.seen = time.monotonic()
    return grant


def _checked_args(grant: Grant, name: str, args: Any) -> dict:
    from . import tools, vault

    allowed = READ_TOOLS.get(name)
    if allowed is None and not grant.read_only:
        allowed = WRITE_TOOLS.get(name)
    if name == "computer_use":
        if not grant.gui or grant.read_only:
            raise ValueError("GUI Computer Use is not granted separately.")
        available = gui_status()
        if not available["available"]:
            raise ValueError(available["reason"])
        allowed = set(tools.computer_use_tools()[0]["function"][
            "parameters"]["properties"])
    if name == "shell" and grant.read_only:
        raise ValueError("Shell is not granted in inspection-only access. "
                         "Use remote_list_directory for ls or pwd, or ask "
                         "for a separate terminal grant.")
    if allowed is None or not isinstance(args, dict) or set(args) - allowed:
        raise ValueError("This tool or argument is not granted.")
    if len(json.dumps(args)) > MAX_ARGS or vault.PLACEHOLDER.search(
            json.dumps(args)):
        raise ValueError("Tool calls cannot transfer secrets or "
                         "oversized data.")
    given = dict(args)
    if name == "computer_use" and "steps" in given:
        steps = given["steps"]
        if (not isinstance(steps, list) or any(
                not isinstance(step, dict) or set(step) - (allowed - {"steps"})
                for step in steps)):
            raise ValueError("Invalid remote Computer Use steps.")
    # All filesystem tools stay in the grant's folder, resolving links.
    # A terminal grant is OS-account authority, not a filesystem sandbox.
    if name in ("glob", "grep", "read", "write", "edit", "multi_edit",
                "remote_list_directory"):
        if name not in ("glob", "grep", "remote_list_directory") \
                and "path" not in given:
            raise ValueError("A file path is required.")
        raw = str(given.get("path", "."))
        path = Path(raw).expanduser()
        if not path.is_absolute():
            path = Path(grant.folder) / path
        if not _inside(Path(grant.folder).resolve(), path):
            raise ValueError("File tools must stay inside the granted folder.")
        given["path"] = str(path.resolve())
    if name == "shell":
        given["timeout"] = min(120, tools._shell_timeout(given.get("timeout")))
    return given


def _list_directory(grant: Grant, args: dict) -> str:
    """Actual directory names only, not shell output or a recursive glob."""
    path = Path(args.get("path") or grant.folder)
    if not file_ok(path):
        raise ValueError("Directory is outside the granted folder.")
    result = {
        "working_directory": grant.folder,
        "directory": str(path),
        "access": "inspection only" if grant.read_only else "terminal",
        "method": "read-only directory listing (no shell)",
    }
    if args.get("cwd_only") is True:
        result["method"] = "working directory (no shell)"
        return json.dumps(result, ensure_ascii=False)
    names = []
    truncated = False
    with os.scandir(path) as entries:
        for index, entry in enumerate(entries):
            if index % 64 == 0 and cancelled():
                raise ValueError("Remote permission ended during listing.")
            if index >= MAX_LIST_SCAN:
                truncated = True
                break
            if (args.get("show_hidden") is True
                    or not entry.name.startswith(".")):
                names.append(entry.name)
    names.sort()
    if len(names) > MAX_LIST_ENTRIES:
        names = names[:MAX_LIST_ENTRIES]
        truncated = True
    # Keep the returned JSON complete even for very long or unusual names.
    while True:
        result.update(entries=names, output="\n".join(names),
                      truncated=truncated)
        encoded = json.dumps(result, ensure_ascii=True)
        if len(encoded) <= MAX_OUTPUT or not names:
            return encoded
        names.pop()
        truncated = True


def _run(grant: Grant, call: Call, name: str, args: dict) -> None:
    from . import ai, delegation, scope, systemone, tools, vault
    from .theme import answer_from, capture_tool_output

    chat, session = grant.chat, grant.session
    chat.busy = True
    session.hub.publish({"type": "status"})
    try:
        with session._turn_slot(chat, grant.folder) as held:
            with _LOCK:
                if not held or not _live(grant):
                    raise ValueError("Permission ended before the call ran.")
            args = _checked_args(grant, name, args)
            mode = delegation.safe_mode(grant.mode, ai.mode())
            systemone.set_request(grant.task)
            scope.set_request(grant.task)

            def audit(kind, text, style):
                if kind == "line":
                    session.emit(chat, {"type": "note",
                                        "text": vault.scrub(str(text))[:2000]})

            # Destination approval/rules, sandbox and System One still
            # apply. An Ask-first target can approve from a remote browser.
            with tools.mode_for_turn(mode), tools.running_as(chat.id), \
                    answer_from(session.answerer(chat)), \
                    capture_tool_output(audit), file_scope(grant, call):
                if cancelled():
                    raise ValueError("Remote permission ended.")
                if name == "remote_list_directory":
                    result = vault.scrub(_list_directory(grant, args))
                elif name == "computer_use":
                    # Retain the actual destination's existing Computer Use
                    # owner and stop callback across this grant's calls.
                    with _GUI_LOCK, tools.computer_user(
                            chat.id, chat.stop.set):
                        if not gui_authorized():
                            raise ValueError("Remote GUI permission ended.")
                        result = tools.run_tool((name, args))
                else:
                    result = tools.run_tool((name, args))
            call.result = str(result)[:MAX_OUTPUT]
    except Exception as exc:  # noqa: BLE001 -- give the remote agent an error
        call.result = vault.scrub(f"Error: {exc}")[:MAX_OUTPUT]
    finally:
        with _LOCK:
            chat.busy = False
            call.done = True
        session.emit(chat, {"type": "note",
                            "text": f"Remote {name} call finished."})
        session.save(chat)
        session.hub.publish({"type": "status"})


def receive(session, name: str, body: dict, browser: str,
            for_extension: str = "") -> dict:
    from . import delegation, web

    _owner(session, browser, for_extension)
    job = str(body.get("job") or "")
    if not _ID.fullmatch(job):
        raise ValueError("Invalid remote agent ID.")
    with _LOCK:
        if name == "remote-agent-grant":
            mode = setting()
            if mode == "off":
                raise ValueError("Remote agent access is disabled on this "
                                 "computer. Enable it in Settings, Security.")
            if job in _GRANTS:
                grant = _current(session, browser, job)
                return {"chat": grant.chat.id, "read_only": grant.read_only,
                        "directory": grant.folder, "gui": grant.gui,
                        "scope": "inspect" if grant.read_only else "terminal"}
            # Keep recent tombstones so a retry cannot resurrect a closed
            # grant. Discard older expired history to keep memory bounded.
            for key, old in list(_GRANTS.items()):
                if (old.revoked and
                        time.monotonic() > old.expires + LEASE_SECONDS):
                    del _GRANTS[key]
            if len(_GRANTS) >= 2048:
                raise ValueError("Too many recent remote grants. Try later.")
            if sum(_live(g) for g in _GRANTS.values()) >= MAX_GRANTS:
                raise ValueError("Too many active remote agent grants.")
            read_only = body.get("read_only") is True
            gui = body.get("gui") is True
            if not read_only and mode != "terminal":
                raise ValueError("This computer permits inspection only.")
            if gui:
                if read_only:
                    raise ValueError("GUI requires a separate terminal and "
                                     "Computer Use grant.")
                available = gui_status()
                if not available["available"]:
                    raise ValueError(available["reason"])
            task = str(body.get("task") or "").strip()
            if not task or len(task) > delegation.MAX_TASK:
                raise ValueError("A bounded task is required.")
            project = str(body.get("project") or "")
            found = next((p for p in web.visible_projects()
                          if p.id == project), None)
            if project and found is None:
                raise ValueError("The destination project is not available.")
            folder = str(Path(found.path if found else Path.home()).resolve())
            if not Path(folder).is_dir():
                raise ValueError("The destination folder does not exist.")
            chat = session.new_chat(project=project)
            chat.title = ("Remote debugging: " + " ".join(task.split()))[
                :web.TITLE_CHARS]
            chat.named = True
            permission = "inspection only" if read_only else "shell and files"
            if gui:
                permission += " and explicit GUI Computer Use"
            session.emit(chat, {"type": "note",
                                "text": f"Remote permission: {permission}"})
            session.save(chat)
            now = time.monotonic()
            grant = Grant(job, _hash(browser), session, chat, folder, task,
                          str(body.get("mode") or "ask"), read_only,
                          now + LEASE_SECONDS, now, _revision(), gui=gui)
            _GRANTS[job] = grant
            threading.Thread(target=_monitor, args=(grant, browser),
                             daemon=True).start()
            return {"chat": chat.id, "read_only": read_only,
                    "directory": folder, "gui": gui,
                    "scope": "inspect" if read_only else "terminal"}
        if name == "remote-agent-revoke":
            grant = _GRANTS.get(job)
            if (grant and grant.session is session
                    and grant.browser == _hash(browser)):
                _revoke(grant)
            return {"revoked": True}
        grant = _current(session, browser, job)
        call_id = str(body.get("call") or "")
        if not call_id:
            # A heartbeat while the source model is reasoning.
            if name == "remote-agent-poll":
                return {"state": "ready"}
            raise ValueError("Missing remote call ID.")
        if not _ID.fullmatch(call_id):
            raise ValueError("Invalid remote call ID.")
        call = grant.calls.get(call_id)
        if name == "remote-agent-call" and call is None:
            if len(grant.calls) >= MAX_CALLS:
                raise ValueError("Remote agent call limit reached.")
            if any(not c.done for c in grant.calls.values()):
                raise ValueError("One remote call may run at a time.")
            tool = str(body.get("tool") or "")
            args = _checked_args(grant, tool, body.get("args"))
            for old in grant.calls.values():
                old.image = ""
            call = Call(call_id)
            grant.calls[call_id] = call
            threading.Thread(target=people.bound(
                lambda: _run(grant, call, tool, args)), daemon=True).start()
        if call is None:
            raise ValueError("No such call on this grant.")
        return {"state": "done" if call.done else "running",
                **({"images": [call.image]} if grant.gui and call.done
                   and call.image else {}),
                "directory": grant.folder,
                "scope": "inspect" if grant.read_only else "terminal",
                "result": call.result if call.done else "",
                "approval": any(a.chat == grant.chat.id
                                for a in list(session.asks.values()))}


def cli(target: str) -> int:
    if target in ("", "status"):
        print("Remote agent access: " + setting())
        return 0
    if target not in MODES:
        print("Use flash remote-agent [status|off|inspect|terminal].")
        return 1
    if target != "off":
        print("Only signed-in owner browsers can connect. Terminal access "
              "can run commands as your OS user; normal permission rules "
              "still apply. Use a trusted private network.")
        try:
            approved = input(f"Enable {target} access? [y/N] ")
        except (EOFError, KeyboardInterrupt):
            print("No change: confirmation required.", file=sys.stderr)
            return 1
        if approved.strip().lower() != "y":
            print("No change.")
            return 0
    set_setting(target)
    print("Remote agent access: " + target)
    return 0
