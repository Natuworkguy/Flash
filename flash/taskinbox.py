"""One read-only projection of Flash's existing work, with scoped controls.

Agent reports are read through Session.agent_list, not from the shared
transcript. Scheduler definitions, sparks and flows are global, so those
rows are owner-only. A team chat's ordinary shell/wait records have no
per-caller metadata; do not infer ownership from a shared chat.
"""
from __future__ import annotations

from . import (
    agent as subagents,
)
from . import (
    agent_recovery,
    agent_reports,
    bgtasks,
    flows,
    people,
    sparks,
    waits,
    workbench,
)

MAX_ROWS = 180
ATTENTION = {"failed", "unknown"}


def _clean(value, limit=200) -> str:
    return agent_reports._clean(value, limit)


def _stamp(value) -> float:
    try:
        return max(0, float(value or 0))
    except (ValueError, TypeError, OverflowError):
        return 0


def _row(kind, ident, title, status, **more) -> dict:
    return {"key": f"{kind}:{ident}", "id": str(ident), "kind": kind,
            "title": _clean(title, 300), "status": str(status), **more}


def _person() -> str:
    return people.current() or people.OWNER


def _private(chat, caller: str) -> bool:
    return (not chat.incognito and (chat.owner or people.OWNER) == caller
            and (not people.enabled() or not chat.shared))


def _chat_fields(chat) -> dict:
    return {"chat": chat.id, "chat_title": _clean(chat.title, 120)}


def _agent_rows(session, visible, caller):
    scopes = {}
    rows = []
    for chat in visible:
        if (not getattr(chat, "agent_reports", {})
                and not session.owned(chat.id)
                and not agent_recovery.reports(chat.id)):
            continue
        for report in session.agent_list(chat.id):
            ident = report["id"]
            scopes[f"agent:{ident}"] = chat
            live = subagents.status(ident)
            can_stop = (report["status"] == "running" and live is not None
                        and live.status == subagents.RUNNING
                        and (live.person or people.OWNER) == caller)
            can_recover = (report["status"] == "unknown" and live is None
                           and _private(chat, caller)
                           and agent_recovery.available(chat.id, ident))
            result = str(report.get("result") or "")
            # The original full report stays in the agent result panel.
            # A long history should not make the inbox itself enormous.
            preview = result[:3000]
            rows.append(_row(
                "agent", ident, report.get("task") or "Agent task",
                report["status"], **_chat_fields(chat),
                at=_stamp(report.get("finished") or report.get("started")),
                started=_stamp(report.get("started")),
                seconds=report.get("seconds", 0),
                model=report.get("model", ""),
                computer=report.get("target") or report.get("computer")
                or "This computer",
                source=report.get("source", ""),
                execution=report.get("execution", "local"),
                activity=report.get("activity", ""),
                steps=report.get("steps", []), result=preview,
                shortened=len(result) > len(preview),
                action="stop" if can_stop else
                "recover" if can_recover else ""))
    return rows, scopes


def _background_rows(scopes: dict, owner: bool):
    rows = []
    # The terminal has no owning chat. These records are only visible to
    # the machine owner, not any member or admin.
    if owner:
        scopes.update({"terminal": None, "": None})
    for scope, chat in scopes.items():
        for task in bgtasks.for_owner(scope):
            tail = _clean(bgtasks.peek(task.id, most=2000), 2000)
            code = ("Exit code " + str(task.code)
                    if task.code is not None else "")
            result = "\n".join(x for x in (code, tail) if x)
            rows.append(_row(
                "background", task.id,
                task.description or "Background command",
                task.status, **(_chat_fields(chat) if chat else {}),
                at=_stamp(task.ended or task.started),
                started=_stamp(task.started), seconds=round(task.seconds()),
                computer="This computer", result=result,
                action="stop" if task.status == bgtasks.RUNNING else ""))
    return rows


def _scheduled_rows(private):
    rows = []
    for task in workbench.task_list()["tasks"]:
        chat = private.get(task.get("chat"))
        on = bool(task.get("on"))
        rows.append(_row(
            "schedule", task["id"], task.get("name") or "Scheduled task",
            "scheduled" if on else "paused",
            **(_chat_fields(chat) if chat else {}),
            at=_stamp(task.get("last") or task.get("made")),
            computer="This computer", schedule=_clean(task.get("when")),
            next=_stamp(task.get("next")), last=_stamp(task.get("last")),
            activity="Last started" if task.get("last") else "Not run yet",
            action="pause" if on else "resume"))
    return rows


def _spark_rows():
    rows = []
    scopes = {}
    for spark in sparks.all_sparks():
        scopes[f"spark:{spark.id}"] = None
        state = ("running" if spark.status == sparks.WORKING else
                 "waiting" if spark.waiting else
                 "queued" if spark.asked else
                 "failed" if spark.status == sparks.FAILED else
                 "paused" if spark.paused else "scheduled")
        rows.append(_row(
            "spark", spark.id, spark.name, state,
            at=_stamp(spark.last_run or spark.created),
            computer="This computer", model=_clean(spark.model),
            activity=_clean(spark.activity),
            next=0 if spark.paused else _stamp(spark.next_run),
            action="stop" if state in ("running", "waiting") else ""))
    return rows, scopes


def _flow_rows():
    rows = []
    for flow in flows.all_flows():
        run = (flow.get("runs") or [{}])[-1]
        status = run.get("state") or (
            "paused" if flow.get("paused") else
            "scheduled" if flow.get("next") else "ready")
        if status == "running" and any(
            step.get("state") == "asking"
            for step in (run.get("steps") or {}).values()
        ):
            status = "waiting"
        run_id = str(run.get("id") or "")
        rows.append(_row(
            "flow", flow["id"], flow.get("name") or "Flow", status,
            at=_stamp(run.get("ended") or run.get("started")
                      or flow.get("created")),
            started=_stamp(run.get("started")), run_id=run_id,
            computer="This computer",
            next=0 if flow.get("paused") else _stamp(flow.get("next")),
            activity="Latest run" if run_id else "Not run yet",
            action="stop" if run_id and status in ("running", "waiting")
            else ""))
    return rows


def _collect(session):
    from .web import turn_person

    caller = _person()
    owner = caller == people.OWNER
    visible = [chat for chat in list(session.chats.values())
               if not chat.incognito and session.visible(chat)]
    private = {chat.id: chat for chat in visible if _private(chat, caller)}
    rows, scopes = _agent_rows(session, visible, caller)
    scopes.update(private)
    if owner:
        shifted, spark_scopes = _spark_rows()
        rows.extend(shifted)
        scopes.update(spark_scopes)
        rows.extend(_scheduled_rows(private))
        rows.extend(_flow_rows())
    rows.extend(_background_rows(scopes, owner))
    for chat in private.values():
        if (chat.busy or chat.queued) and (
                (turn_person(chat) or people.OWNER) == caller):
            rows.append(_row(
                "chat", chat.id, chat.title,
                "running" if chat.busy else "queued",
                **_chat_fields(chat), at=_stamp(chat.updated),
                computer="This computer", model=_clean(chat.model),
                action="stop"))
        for wait in waits.for_chat(chat.id):
            rows.append(_row(
                "wait", wait.id, wait.what, wait.status,
                **_chat_fields(chat),
                at=_stamp(wait.ended or wait.created),
                next=_stamp(wait.next) if wait.status == waits.WAITING else 0,
                computer="This computer",
                activity=_clean(waits.when(wait)),
                action="stop" if wait.status == waits.WAITING else ""))
    rows.sort(key=lambda row: (
        0 if row["status"] in ("running", "queued", "waiting") else
        1 if row["status"] in ATTENTION else
        2 if row["status"] == "scheduled" else 3,
        -row.get("at", 0), row["key"]))
    return rows


def listing(session) -> dict:
    rows = _collect(session)
    return {"tasks": rows[:MAX_ROWS], "total": len(rows),
            "active": sum(r["status"] in ("running", "queued", "waiting")
                          for r in rows)}


def _now_private(session, ident, running=False):
    from .web import turn_person

    chat = session.chats.get(ident)
    if (chat is None or not session.visible(chat)
            or not _private(chat, _person())):
        return None
    if running and ((turn_person(chat) or people.OWNER) != _person()
                    or not (chat.busy or chat.queued)):
        return None
    return chat


def action(session, key: str, asked: str) -> dict:
    """Re-read authorized rows before applying a real, explicit action."""
    row = next((r for r in _collect(session) if r["key"] == key), None)
    if not row or not asked or row.get("action") != asked:
        raise ValueError("That task is unavailable or has already changed.")
    kind, ident = row["kind"], row["id"]
    changed = False
    if kind == "agent":
        entry = subagents.status(ident)
        if asked == "recover":
            chat = _now_private(session, row.get("chat"))
            if chat is not None and entry is None:
                changed = subagents.recover(chat.id, ident)
                if changed:
                    session.adopt(chat, {ident})
        elif (entry is not None and (entry.person or people.OWNER) == _person()
                and entry.status == subagents.RUNNING):
            changed = subagents.stop(ident)
    elif kind == "chat":
        chat = _now_private(session, ident, running=True)
        if chat is not None:
            session.halt(chat)
            changed = True
    elif kind == "background":
        task = bgtasks.get(ident)
        if task is not None and task.status == bgtasks.RUNNING:
            # IDs are immutable; check the same currently authorized scope.
            again = next((r for r in _collect(session) if r["key"] == key
                          and r.get("action") == asked), None)
            if again:
                bgtasks.stop(ident, told=False)
                changed = task.status == bgtasks.STOPPED
    elif kind == "wait":
        chat = _now_private(session, row.get("chat"))
        if chat is not None:
            wait = waits.cancel(ident, chat.id)
            if wait:
                session.wait_changed(wait)
                changed = True
    elif _person() == people.OWNER:
        if kind == "schedule":
            changed = workbench.task_set_enabled(ident, asked == "resume")
        elif kind == "spark":
            spark = sparks.find(ident)
            if spark and (spark.status == sparks.WORKING or spark.waiting):
                sparks.stop(ident)
                changed = True
                session.sparks_changed()
        elif kind == "flow":
            changed = flows.stop(ident, run_id=row.get("run_id", ""))
    if changed:
        session.hub.publish({"type": "status"})
    return {"changed": bool(changed), **listing(session)}
