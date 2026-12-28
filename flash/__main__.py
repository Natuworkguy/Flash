# PYTHON_ARGCOMPLETE_OK
# pylint: disable=C0114

import os
import subprocess  # nosec B404
import sys

# Set for a Flash started again after installing what it needs, so a
# package that still will not import is said, not installed forever.
REPAIRED = "FLASH_REPAIRED"


def _repair(error: ModuleNotFoundError) -> None:
    """A package Flash needs is missing: install what Flash needs into
    this Python, and start Flash again the same way. Anything else, or a
    second time, is raised as it was."""

    from . import installer, quiet

    if os.environ.get(REPAIRED) or not installer.repair(error):
        raise error
    again = {**os.environ, REPAIRED: "1"}
    # -P where Python has it: not the folder it runs in first, where a
    # flash.py would be taken for Flash.
    safe = ["-P"] if sys.version_info >= (3, 11) else []
    sys.exit(subprocess.call(  # nosec B603  (this Python, Flash, its args)
        [quiet.same_python(), *safe, "-m", "flash", *sys.argv[1:]], env=again))


def _no_console() -> None:
    """Started with no console (pythonw, from a shortcut or a login task),
    Python has nowhere to print, and printing would fail: what Flash says
    goes to ~/.flash/background.log instead."""

    if sys.stdin is None:
        # nothing to read: what asks reads nothing, rather than failing
        sys.stdin = open(os.devnull, encoding="utf-8")
    if sys.stdout is not None and sys.stderr is not None:
        return
    from pathlib import Path

    log = Path.home() / ".flash" / "background.log"
    try:
        log.parent.mkdir(parents=True, exist_ok=True)
        out = open(log, "a", encoding="utf-8", buffering=1)
    except OSError:
        out = open(os.devnull, "w", encoding="utf-8")
    sys.stdout = sys.stdout or out
    sys.stderr = sys.stderr or out


def main() -> None:
    _no_console()
    # Tab completion, and the shell hook for it, before the rest of
    # Flash loads: a Tab has to answer at once.
    from . import cli

    cli.complete()
    argv = sys.argv[1:]
    # Help is pure parsing, with no model, profile, welcome screen or
    # startup animation. This also gives remote access its own errors.
    remote_argv = cli.remote_agent_invocation(argv)
    remote_args = (cli.build_remote_agent_parser().parse_args(remote_argv)
                   if remote_argv is not None else None)
    if remote_args is None and any(flag in argv for flag in (
            "-h", "--help", "-V", "--version")):
        cli.parse_args(argv)
    # Migration precedes real profile reads. Backup restore and listing
    # must stay offline without creating an active profile.
    if remote_args is not None or argv[:1] not in (["backup"], ["completion"]):
        from .paths import ProfileMigrationError, migrate_profile

        try:
            for conflict in migrate_profile():
                print(f"Older Flash data kept separately in {conflict}.",
                      file=sys.stderr)
        except ProfileMigrationError as exc:
            print(f"Flash: {exc}", file=sys.stderr)
            sys.exit(1)
    if remote_args is not None:
        try:
            from . import remoteagent

            sys.exit(remoteagent.cli(remote_args.target))
        except ModuleNotFoundError as error:
            _repair(error)
            return
    if argv[:1] == ["auto-update"]:
        from . import updater

        args = cli.parse_args(argv)
        sys.exit(updater.auto_cli(args.target or "status"))
    # Started by Flash.app: its window is Flash's page, and nothing else
    # inherits a browser that opens nothing (sign-in links open).
    from . import macapp

    macapp.free_browser()
    # Restore must run before imports that may create Flash's profile.
    if sys.argv[1:2] == ["backup"]:
        from . import backupcli

        sys.exit(backupcli.run(cli.parse_args()))
    if sys.argv[1:2] == ["completion"]:
        args = cli.parse_args()
        print(cli.completion_script(args.target or ""))
        return
    # The robot's face, full screen, while the rest of Flash loads: started
    # before the imports that take the time.
    from . import startup

    startup.start(sys.argv[1:])
    try:
        try:
            from .ai import main as flash
        except ModuleNotFoundError as error:
            startup.stop()
            _repair(error)
            return
        try:
            flash()
        except ModuleNotFoundError as error:
            startup.stop()
            _repair(error)
    except BaseException:
        # Whatever is said on the way out is said on the first screen.
        startup.stop()
        raise


if __name__ == "__main__":
    main()
