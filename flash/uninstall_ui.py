"""Local owner's deliberate uninstall, after the standalone host exits.

No chat/tool command invokes this. The browser receives a one-time,
short-lived challenge bound to its signed-in cookie and data choice.
The actual worker uses only the detected user-owned installation.
"""
from __future__ import annotations

import json
import os
import secrets
import subprocess  # nosec B404
import sys
import threading
import time
from dataclasses import dataclass
from typing import Optional

from . import maintenance, quiet, uninstall, updater

PHRASES = {False: "UNINSTALL FLASH", True: "UNINSTALL FLASH AND DELETE DATA"}
TTL = 120


@dataclass(frozen=True)
class Plan:
    target: updater.InstallTarget
    purge: bool


def package_plan() -> tuple[Optional[updater.InstallTarget], str]:
    target = updater.current_installation()
    if target is None or target.kind not in (
            "pipx", "virtual environment", "pip --user"):
        return None, ("This installation cannot safely uninstall itself "
                      "from the page. Use its original installer or "
                      "the terminal's flash uninstall command.")
    if target.kind == "pipx":
        home = target.prefix.parent.parent
        bin_dir = os.environ.get("PIPX_BIN_DIR", "")
        if (target.prefix.name != "flash"
                or not updater._owned_writable(home)
                or not updater._owned_writable(target.prefix.parent)
                or (bin_dir and not updater._user_destination(bin_dir))
                or not updater.pipx_command()):
            return None, "The current pipx installation cannot be resolved."
    elif not updater._pip_available() or updater.installation_reason(target):
        return None, "This installation needs its original package manager."
    return target, ""


class Confirmation:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.pending: Optional[tuple[str, str, float, Plan]] = None

    def prepare(self, browser: str, plan: Plan) -> dict:
        token = secrets.token_urlsafe(32)
        with self.lock:
            self.pending = (browser, token, time.monotonic() + TTL, plan)
        return {"token": token, "phrase": PHRASES[plan.purge]}

    def take(self, browser: str, body: dict) -> Plan:
        given = body.get("token")
        with self.lock:
            pending = self.pending
            if (pending is None or pending[0] != browser
                    or not isinstance(given, str) or len(given) > 64
                    or not secrets.compare_digest(
                        pending[1].encode(), given.encode("utf-8"))):
                raise ValueError("Open the uninstall confirmation again.")
            self.pending = None
        if (time.monotonic() >= pending[2]
                or body.get("phrase") != PHRASES[pending[3].purge]):
            raise ValueError("Confirmation expired or did not match. "
                             "Open it again.")
        return pending[3]


def _blockers(session) -> list[str]:
    # An update can have been explicitly started by another page.
    if (session.updates.state in ("updating", "restarting", "updated")
            or session.updates.when_done):
        return ["A Flash update"]
    return session.auto_update_blockers()


def request(session, browser: str, body: dict) -> dict:
    """Only called by the dedicated, local cookie-authenticated POST."""
    target, reason = package_plan()
    if not session.ui_uninstall_standalone:
        target, reason = None, "Quit the terminal session and uninstall there."
    what = body.get("do")
    if what == "status":
        return {"available": target is not None, "reason": reason}
    if target is None:
        raise ValueError(reason)
    if what == "prepare":
        if type(body.get("purge", False)) is not bool:
            raise ValueError("Choose whether to keep your data.")
        return session.uninstall_confirmation.prepare(
            browser, Plan(target, body.get("purge", False)))
    if what != "confirm":
        raise ValueError("Unknown uninstall request.")
    plan = session.uninstall_confirmation.take(browser, body)
    if plan.target != target:
        raise ValueError("The installation changed. Open confirmation again.")
    if not maintenance.reserve_if_idle(lambda: _blockers(session)):
        raise ValueError("Flash is still working or updating. Finish the "
                         "work first; nothing was removed.")
    keeper = session.spark_keeper
    try:
        if keeper is not None:
            if not keeper.drain():
                if keeper.thread is not None:
                    keeper.thread.join(timeout=2)
                if not keeper.drain():
                    raise ValueError("The Spark keeper is still working. "
                                     "Try again when it is idle.")
        if _blockers(session):
            raise ValueError("Flash is still working. Nothing was removed.")
        # Only serve() consumes this one plan, after closing the host.
        session.pending_uninstall = plan
        session.hub.publish({"type": "server-uninstalling"})
        threading.Timer(0.5, session.stop_server).start()
    except Exception:  # release the admission gate on failure
        session.pending_uninstall = None
        maintenance.release()
        if keeper is not None:
            keeper.resume()
        raise
    return {"scheduled": True}


def command_for(target: updater.InstallTarget) -> list[str]:
    if target.kind == "pipx":
        command = updater.pipx_command()
        if command:
            return [*command, "uninstall", "flash"]
        raise ValueError("pipx was not found.")
    if target.kind in ("virtual environment", "pip --user"):
        return [target.python, "-m", "pip", "uninstall", "--yes", "flash"]
    raise ValueError("Unsupported installation.")


def launch_after_close(plan: Plan) -> None:
    """Start the current Python outside the source directory. It waits
    for this exact parent to exit before touching the installation."""
    subprocess.Popen(  # nosec B603 -- fixed worker, never a browser command
        [plan.target.python, "-m", "flash.uninstall_ui", str(os.getpid()),
         plan.target.kind, str(plan.target.package),
         "purge" if plan.purge else "keep"],
        cwd=plan.target.package.parent, env=updater._direct_env(),
        stdin=subprocess.DEVNULL, close_fds=True, **quiet.apart())


def finish(plan: Plan) -> bool:
    """The worker's exact package removal, using the existing CLI cleanup."""
    target, _ = package_plan()
    if target != plan.target:
        return False
    command = command_for(target)
    env = updater._direct_env()
    if target.kind == "pipx":
        env["PIPX_HOME"] = str(target.prefix.parent.parent)
    uninstall.run(purge=plan.purge, say=print, ask=lambda _: False,
                  package=False)
    result = subprocess.run(  # nosec B603 -- validated package manager
        command, env=env, cwd=target.package.parent, check=False)
    return result.returncode == 0


def _another_host() -> bool:
    """A newly opened Flash must not be removed by an old pending request."""
    from . import sparks, workspace

    try:
        saved = json.loads((workspace.store() / "running.json").read_text(
            encoding="utf-8"))
    except FileNotFoundError:
        return False
    except (OSError, ValueError):
        # Cannot establish that no host is running.
        return True
    if not isinstance(saved, dict) or type(saved.get("pid")) is not int:
        return True
    return saved["pid"] <= 0 or sparks.alive(saved["pid"])


def _worker(args: list[str]) -> int:
    if len(args) != 4 or args[3] not in ("keep", "purge"):
        return 1
    parent = int(args[0])
    until = time.monotonic() + 60
    while os.getppid() == parent:
        if time.monotonic() >= until:
            return 1
        time.sleep(0.1)
    if _another_host():
        return 1
    target, _ = package_plan()
    if (target is None or target.kind != args[1]
            or str(target.package) != args[2]):
        return 1
    return 0 if finish(Plan(target, args[3] == "purge")) else 1


if __name__ == "__main__":
    sys.exit(_worker(sys.argv[1:]))
