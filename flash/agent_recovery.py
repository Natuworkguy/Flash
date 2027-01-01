"""Crash-safe checkpoints for explicitly read-only, local private agents.

A checkpoint is not an approval. Only the original private owner can explicitly
resume, with current tools and access checks. No remote grants or write actions
are replayed. Records contain historical outputs, not proof of current state.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import time
from pathlib import Path

from . import agent_reports, incognito, people, providers, workspace

SAFE = frozenset({"read", "glob", "grep", "get_os", "get_date"})
MAX_BYTES = 2 * 1024 * 1024
AGENT_ID = re.compile(r"^[0-9a-f]{6}$")


class RecoveryError(ValueError):
    pass


def _folder(chat):
    if not workspace.CHAT_ID_RE.fullmatch(chat or ""):
        raise RecoveryError("Not a private chat id.")
    return workspace.store() / "agent-recovery" / chat


def _path(chat, ident):
    if not AGENT_ID.fullmatch(ident or ""):
        raise RecoveryError("Not an agent id.")
    return _folder(chat) / (ident + ".json")


def _clean_exact(value):
    # Do not recover a transcript if redaction or truncation changed it.
    text = json.dumps(value, ensure_ascii=False, sort_keys=True)
    if agent_reports._clean(text, MAX_BYTES) != text:
        raise RecoveryError("Checkpoint contains protected or oversized text.")
    return value


def _safe_args(name, args):
    if name in ("read", "glob", "grep"):
        # Flash's process cwd can change when another project runs. Require
        # explicit absolute file scope rather than replay a relative path.
        return isinstance(args.get("path"), str) and Path(
            args["path"]).expanduser().is_absolute()
    return name in SAFE and not args


def _solo():
    return (not people.enabled() and not people.device()
            and people.current() in (None, people.OWNER))


def _chat_ok(chat):
    found = workspace.chat_file_text(chat)
    if not found:
        return False
    try:
        data = json.loads(found[1])
    except (ValueError, TypeError):
        return False
    return bool(data.get("id") == chat and
                data.get("owner", people.OWNER) in ("", people.OWNER)
                and not any(data.get(k) for k in
                            ("shared", "project", "also", "worktree",
                             "spark", "delegation_id", "at_device"))
                and not incognito.is_on(chat))


def eligible(chat, entry):
    return bool(_solo() and entry.read_only and not entry.remote
                and entry.person in ("", people.OWNER)
                and entry.model and not providers.routed(entry.model)
                and workspace.host_key(entry.host) ==
                workspace.host_key(workspace.LOCAL_HOST)
                and _chat_ok(chat))


def _save(path, data):
    payload = json.dumps(data, ensure_ascii=False, sort_keys=True).encode()
    content = json.dumps({"payload": data, "sha256":
                          hashlib.sha256(payload).hexdigest()},
                         ensure_ascii=False, sort_keys=True).encode()
    if len(content) > MAX_BYTES:
        raise RecoveryError("Checkpoint is too large to resume safely.")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    name = None
    try:
        fd, name = tempfile.mkstemp(prefix=".checkpoint-", dir=path.parent)
        with os.fdopen(fd, "wb") as out:
            out.write(content)
            out.flush()
            os.fsync(out.fileno())
        os.replace(name, path)
        name = None
        if os.name != "nt":
            directory = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
    finally:
        if name is not None:
            Path(name).unlink(missing_ok=True)


def _read(chat, ident):
    path = _path(chat, ident)
    try:
        with path.open("rb") as source:
            raw = source.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise ValueError("too large")
        envelope = json.loads(raw)
        data = envelope["payload"]
        payload = json.dumps(data, ensure_ascii=False,
                             sort_keys=True).encode()
        if envelope["sha256"] != hashlib.sha256(payload).hexdigest():
            raise ValueError("invalid checksum")
        if (not isinstance(data, dict) or data.get("version") != 1
                or data.get("chat") != chat or data.get("id") != ident
                or not isinstance(data.get("task"), str)
                or not isinstance(data.get("model"), str)
                or not isinstance(data.get("host"), str)
                or not isinstance(data.get("started"), (int, float))
                or not isinstance(data.get("cwd"), str)
                or data.get("state") not in ("running", "blocked", "done")
                or not isinstance(data.get("rounds"), list)):
            raise ValueError("invalid record")
        partial = False
        for rnd in data["rounds"]:
            if (partial or not isinstance(rnd.get("steps"), list)
                    or not rnd["steps"]):
                raise ValueError("invalid round")
            for step in rnd["steps"]:
                if (step.get("name") not in SAFE
                        or not isinstance(step.get("args"), dict)
                        or not _safe_args(step["name"], step["args"])
                        or step.get("state") not in
                        ("pending", "started", "completed")
                        or (step["state"] == "completed" and
                            not isinstance(step.get("result"), str))):
                    raise ValueError("invalid step")
                if partial and step["state"] != "pending":
                    raise ValueError("invalid step order")
                if step["state"] != "completed":
                    partial = True
        return data
    except (OSError, ValueError, TypeError, AttributeError, KeyError):
        return None


def _lock(path):
    # An OS-held lock releases on crash, not merely on timeout. On systems
    # without flock, do not claim a resumable checkpoint.
    if os.name == "nt":
        raise RecoveryError("Agent recovery is not yet enabled on Windows.")
    import fcntl

    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(path.with_suffix(".lock"), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        raise RecoveryError("This agent still has an active worker.") from None
    return fd


class Journal:
    def __init__(self, path, data, lock):
        self.path, self.data, self.lock = path, data, lock
        self.index = 0

    @classmethod
    def begin(cls, chat, entry):
        if not eligible(chat, entry):
            return None
        path = _path(chat, entry.id)
        fd = _lock(path)
        try:
            if path.exists():
                raise RecoveryError("Checkpoint already exists.")
            data = {"version": 1, "chat": chat, "id": entry.id,
                    "task": _clean_exact(entry.task), "model": entry.model,
                    "host": entry.host, "cwd": os.path.realpath(os.getcwd()),
                    "state": "running", "started": entry.started,
                    "rounds": []}
            _save(path, data)
            return cls(path, data, fd)
        except Exception:
            os.close(fd)
            raise

    @classmethod
    def resume(cls, chat, ident):
        if not _solo() or not _chat_ok(chat):
            raise RecoveryError("This chat is no longer eligible.")
        path = _path(chat, ident)
        fd = _lock(path)
        try:
            data = _read(chat, ident)
            if not data or data["state"] != "running":
                raise RecoveryError("No safely resumable checkpoint.")
            journal = cls(path, data, fd)
            if not journal.authorized():
                raise RecoveryError("Model, folder or access changed.")
            return journal
        except Exception:
            os.close(fd)
            raise

    def authorized(self):
        from . import access, agent, tools

        data = self.data
        if (not _solo() or not _chat_ok(data["chat"])
                or providers.routed(data["model"])
                or workspace.host_key(data["host"]) !=
                workspace.host_key(workspace.LOCAL_HOST)
                or workspace.host_key(tools.OLLAMA_HOST or
                                      workspace.LOCAL_HOST) !=
                workspace.host_key(data["host"])
                or os.path.realpath(os.getcwd()) != data["cwd"]):
            return False
        allowed = agent.allowed_tool_names(True)
        return all(step["name"] in allowed and
                   access.refuse_tool(step["name"], step["args"]) is None
                   for rnd in data["rounds"] for step in rnd["steps"])

    def save(self):
        if not _chat_ok(self.data["chat"]):
            raise RecoveryError("Checkpoint chat removed or not private.")
        _save(self.path, self.data)
        if not _chat_ok(self.data["chat"]):
            self.path.unlink(missing_ok=True)
            raise RecoveryError("Checkpoint chat was removed or changed.")

    def block(self, reason):
        self.data.update(state="blocked", reason=reason, rounds=[])
        self.save()

    def new_round(self, reply):
        if self.data["state"] != "running" or not reply.calls:
            return
        try:
            if any(not _safe_args(name, args) for name, args in reply.calls):
                raise RecoveryError("A tool is not safe to replay.")
            if not self.authorized():
                raise RecoveryError("Access or working folder changed.")
            steps = [{"name": name, "args": _clean_exact(args),
                      "state": "pending"} for name, args in reply.calls]
            self.data["rounds"].append({"steps": steps})
            self.index = 0
            self.save()
        except RecoveryError as exc:
            self.block(str(exc))

    def call(self, name, args, execute):
        if self.data["state"] != "running":
            return execute()
        if not self.authorized():
            self.block("Access or working folder changed.")
            raise RecoveryError("Agent paused because its access changed.")
        steps = self.data["rounds"][-1]["steps"]
        step = steps[self.index]
        self.index += 1
        if step["name"] != name or step["args"] != args:
            self.block("Checkpoint step mismatch.")
            raise RecoveryError("Checkpoint step mismatch.")
        if step["state"] == "completed":
            return step["result"]
        step["state"] = "started"
        self.save()
        result = execute()
        try:
            from . import tools
            # Exactly the bounded output the original loop would keep;
            # recovery must not expose more of a file than that turn did.
            text = tools.trim_tool_output(str(result), name)
            step.update(state="completed", result=_clean_exact(text))
            self.save()
        except RecoveryError as exc:
            self.block(str(exc))
        return result

    def history(self):
        """Completed rounds become tool history, partial round is replayed
        with cached results for completed calls (never executed again)."""
        from . import loop

        history = []
        pending = None
        for rnd in self.data["rounds"]:
            steps = rnd["steps"]
            calls = [(s["name"], s["args"]) for s in steps]
            if any(s["state"] != "completed" for s in steps):
                pending = loop.Reply(calls=calls)
                break
            history.append({"role": "assistant", "content": "",
                            "tool_calls": [
                                {"function": {"name": n, "arguments": a}}
                                for n, a in calls]})
            history.extend({"role": "tool", "tool_name": step["name"],
                            "content": step["result"]} for step in steps)
        return history, pending

    def finish(self, entry):
        if entry.status == "done":
            self.data.update(state="done", rounds=[],
                             result=agent_reports._clean(entry.result, 24000),
                             finished=time.time())
            self.save()
        elif self.data["state"] == "running":
            self.block("The worker stopped or reported an error.")

    def close(self):
        os.close(self.lock)


def available(chat, ident):
    if (not _solo() or not workspace.CHAT_ID_RE.fullmatch(chat or "")
            or not AGENT_ID.fullmatch(ident or "")
            or not _chat_ok(chat) or os.name == "nt"):
        return False
    data = _read(chat, ident)
    return bool(data and data["state"] == "running")


def report(chat, ident):
    data = _read(chat, ident)
    if not data:
        return None
    state = data["state"]
    count = sum(s["state"] == "completed" for r in data["rounds"]
                for s in r["steps"])
    result = data.get("result") if state == "done" else (
        "Resume the local read-only agent from its saved tool results."
        if state == "running" else
        "Cannot safely resume. Check the prior actions before retrying.")
    return {"id": ident, "person": people.OWNER, "task": data["task"],
            "model": data["model"], "started": data["started"],
            "finished": data.get("finished"), "status":
            "done" if state == "done" else "unknown",
            "computer": "", "source": "This computer",
            "target": "This computer", "execution": "local",
            "activity": f"{count} checkpointed tools" if state == "running"
            else "Checkpoint closed", "steps": [], "result": result or ""}


def reports(chat):
    if (not _solo() or not workspace.CHAT_ID_RE.fullmatch(chat or "")
            or not _folder(chat).is_dir() or not _chat_ok(chat)):
        return {}
    result = {}
    for path in _folder(chat).glob("*.json"):
        if not AGENT_ID.fullmatch(path.stem):
            continue
        row = report(chat, path.stem)
        if row:
            result[path.stem] = row
    return result


def remove_chat(chat):
    # Called only by workspace's validated chat deletion. Keep lock in place
    # while an old worker might still hold it; no task content in lock files.
    for path in _folder(chat).glob("*.json"):
        if AGENT_ID.fullmatch(path.stem):
            path.unlink(missing_ok=True)
