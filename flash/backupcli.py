"""The offline CLI for backing up and restoring a Flash profile."""
import datetime as dt
import sys

from . import backups
from .paths import ProfileMigrationError, migrate_profile


def run(args) -> int:
    action = args.target or "list"
    try:
        if action in ("now", "on", "off"):
            for conflict in migrate_profile():
                print(f"Older Flash data kept separately in {conflict}.",
                      file=sys.stderr)
        if action == "now":
            made = backups.create()
            print(f"Saved {made['id']} ({made['files']} files).")
        elif action in ("on", "off"):
            backups.enable(action == "on")
            print(f"Automatic backups {action}.")
        elif action == "list":
            state = backups.status()
            print(f"Backups: {state['folder']}")
            print("Automatic backups: " +
                  ("on" if state["enabled"] else "off"))
            for entry in state["snapshots"]:
                date = dt.datetime.fromtimestamp(
                    entry["created"], dt.timezone.utc).astimezone().isoformat(
                        timespec="minutes")
                print(f"{entry['id']}  {date}  {entry['bytes']:,} bytes")
            if state["last_error"]:
                print("Last backup failed: " + state["last_error"])
        elif action in ("restore", "delete"):
            print("Close Flash, including its background host and services, "
                  "before restoring." if action == "restore" else
                  "This permanently deletes the selected backup.")
            if not args.yes:
                answer = input(
                    f"{action.capitalize()} {args.snapshot}? [y/N] ")
                if answer.strip().lower() not in ("y", "yes"):
                    print("Nothing changed.")
                    return 0
            if action == "restore":
                backups.restore(args.snapshot)
                print("Restored Flash data. Start Flash again.")
            else:
                backups.delete(args.snapshot)
                print("Backup deleted.")
        return 0
    except (OSError, backups.BackupError, ProfileMigrationError,
            EOFError) as exc:
        print(f"Backup: {exc}")
        return 1
