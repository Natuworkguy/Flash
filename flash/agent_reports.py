"""Durable, caller-private reports from a chat's local or remote agents."""

from __future__ import annotations

import re
import socket
import time

from . import access, people, vault

MAX_RESULT = 24000
MAX_TASK = 24000


def _clean(value, limit: int) -> str:
    """Use existing vault rules, plus recognizable credentials not kept yet."""

    text = str(value or "")
    try:
        text = access.display_paths(vault.scrub(text))
    except Exception:  # noqa: BLE001 -- do not persist an unredacted result
        return "(Could not safely display this text.)"
    for pattern, _ in vault._KNOWN:
        text = re.sub(pattern, "[hidden credential]", text)

    def hide_said(match):
        value = match.group(2)
        if vault.PLACEHOLDER.search(value) or not vault._looks_secret(value):
            return match.group(0)
        return match.group(0).replace(value, "[hidden credential]")

    text = vault._SAID.sub(hide_said, text)
    text = re.sub(
        r"-----BEGIN [^-]*PRIVATE KEY-----[\s\S]*?"
        r"(?:-----END [^-]*PRIVATE KEY-----|$)",
        "[hidden private key]",
        text,
    )
    if len(text) > limit:
        text = (
            text[: limit // 2]
            + "\n\n[Result shortened for display.]\n\n"
            + text[-limit // 2 :]
        )
    return text


def snapshot(entry) -> dict:
    """Never include remote route addresses, credentials, tool arguments,
    environment variables, or an agent's internal reasoning."""

    with people.acting(entry.person or people.OWNER):
        return _snapshot_for_caller(entry)


def _snapshot_for_caller(entry) -> dict:
    remote = entry.remote or {}
    source = _clean(socket.gethostname().split(".")[0], 100)
    return {
        "id": entry.id,
        "person": entry.person or people.OWNER,
        "task": _clean(entry.task, MAX_TASK),
        "status": entry.status,
        "activity": _clean(entry.activity, 200),
        "model": _clean(entry.model, 200),
        "computer": _clean(entry.computer, 100),
        "source": source or "This computer",
        "target": _clean(entry.computer, 100) or source or "This computer",
        "execution": (
            "remote_tools"
            if remote.get("execution") == "remote_tools"
            else "destination"
            if entry.computer
            else "local"
        ),
        "started": entry.started,
        "finished": entry.finished,
        "steps": [_clean(step.label, 200) for step in entry.steps[-4:]],
        "result": _clean(entry.result, MAX_RESULT),
    }


def restore(value) -> dict:
    """Keep completed reports; after a process restart the old worker
    cannot be polled from its in-memory grant. Do not imply it stopped."""

    found = {}
    for key, row in value.items() if isinstance(value, dict) else []:
        if not isinstance(row, dict) or row.get("id") != key:
            continue
        if row.get("status") == "running":
            row = {
                **row,
                "status": "unknown",
                "finished": time.time(),
                "activity": "Result not recorded before Flash restarted",
                "result": (
                    "Flash restarted before recording a result. "
                    "Check the destination before retrying."
                ),
            }
        found[key] = row
    return found


def visible(records: dict, person=None) -> list[dict]:
    """Only the caller who started the agent sees its report, even in a
    shared chat. Return copies without the internal caller identity."""

    caller = person if person is not None else people.current()
    caller = caller or people.OWNER
    if people.device():
        return []
    result = []
    for row in records.values():
        if row.get("person") != caller:
            continue
        shown = {k: v for k, v in row.items() if k != "person"}
        for key, value in list(shown.items()):
            if isinstance(value, str):
                shown[key] = access.display_paths(value)
        shown["steps"] = [
            access.display_paths(s) for s in shown.get("steps", [])
        ]
        shown["seconds"] = max(
            0,
            round(
                (row.get("finished") or time.time()) - row.get("started", 0)
            ),
        )
        result.append(shown)
    return result


def counts(records: dict) -> tuple[int, int]:
    caller = people.current() or people.OWNER
    if people.device():
        return 0, 0
    own = [r for r in records.values() if r.get("person") == caller]
    return len(own), sum(r.get("status") == "running" for r in own)
