"""Local, bounded backups of Flash's saved data.

Snapshots live outside the active profile. They are private files, not
encrypted exports, and can contain credentials and personal information.
No network access is ever used. Restoration is done with Flash stopped.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import os
import re
import shutil
import stat
import tempfile
import threading
import time
import uuid
import zipfile
from collections.abc import Iterator
from pathlib import Path

ROOTS = (".flash", ".flash.env", ".flash_memory.md",
         ".flash_memory.md.meta.json")
MAX_SOURCE = 2 * 1024**3
MAX_TOTAL = 4 * 1024**3
MAX_FILES = 100_000
KEEP = 7
INTERVAL = 24 * 60 * 60
POLL = 15 * 60
RESERVE = 256 * 1024**2
MANIFEST = "flash-backup.json"
SNAPSHOT = re.compile(r"flash-[0-9]{8}T[0-9]{6}Z-[0-9a-f]{8}\.zip")
SKIP_DIRS = frozenset({
    "cache", "caches", ".cache", "__pycache__", ".git", ".venv",
    "venv", "node_modules",
})
SKIP_PROFILE = frozenset({
    ".flash/models", ".flash/xcode/DerivedData", ".flash/apns",
    # Deleting health data deletes all of it: no copy stays behind.
    ".flash/health",
    ".flash/.profile-migration.lock",
    ".flash/web-browsers.json", ".flash/web/running.json",
})
_worker = threading.Lock()
_started = False


class BackupError(ValueError):
    """A backup was refused or could not be safely completed."""


def folder(home: Path | None = None) -> Path:
    return (home or Path.home()) / ".flash-backups"


def _private(path: Path) -> Path:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.is_symlink() or not path.is_dir():
        raise BackupError("The backup folder must be a real directory.")
    if os.name != "nt":
        if path.stat().st_uid != os.getuid():
            raise BackupError("The backup folder must belong to this user.")
        path.chmod(0o700)
    return path


@contextlib.contextmanager
def _locked(home: Path) -> Iterator[Path]:
    where = _private(folder(home))
    fd = os.open(where / ".lock", os.O_CREAT | os.O_RDWR
                 | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(fd, "r+b") as handle:
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise BackupError("Another backup or restore is working.") from exc
        # A crashed writer can leave a temporary archive. Under the same
        # lock no other copy is using these names.
        for pattern in (".snapshot-*.part", ".state-*"):
            for old in where.glob(pattern):
                if old.is_file() or old.is_symlink():
                    old.unlink()
        yield where


def _write_json(where: Path, name: str, value: dict) -> None:
    fd, temp = tempfile.mkstemp(prefix=".state-", dir=where)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            json.dump(value, out)
        os.replace(temp, where / name)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temp)


def _read_json(path: Path) -> dict:
    try:
        if path.is_symlink() or path.stat().st_size > 64 * 1024:
            return {}
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _snapshots(where: Path) -> list[dict]:
    found = []
    if where.is_symlink():
        raise BackupError("The backup folder must be a real directory.")
    for path in where.glob("flash-*.zip"):
        if not SNAPSHOT.fullmatch(path.name):
            continue
        try:
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode):
                continue
            found.append({"id": path.name, "bytes": info.st_size,
                          "created": info.st_mtime})
        except OSError:
            continue
    return sorted(found, key=lambda x: (x["created"], x["id"]), reverse=True)


def status(home: Path | None = None) -> dict:
    where = folder(home)
    saved = _snapshots(where)
    state = _read_json(where / "status.json")
    return {
        "enabled": _read_json(where / "settings.json").get("enabled", True),
        "folder": str(where), "snapshots": saved,
        "total_bytes": sum(x["bytes"] for x in saved),
        "max_bytes": MAX_TOTAL, "keep": KEEP,
        "last_error": str(state.get("error") or ""),
        "last_skipped": int(state.get("skipped") or 0),
    }


def enable(on: bool, home: Path | None = None) -> dict:
    home = home or Path.home()
    with _locked(home) as where:
        _write_json(where, "settings.json", {"enabled": bool(on)})
    return status(home)


def _excluded(name: str, directory: bool) -> bool:
    path = Path(name)
    return (
        name in SKIP_PROFILE or
        (directory and path.name in SKIP_DIRS) or
        path.name.endswith((".log", ".tmp", ".partial", ".lock")) or
        path.name in (".keeper", ".keeper.json", "keeper.json")
    )


def _files(home: Path, skipped: list[int]) -> Iterator[
        tuple[Path, str, os.stat_result]]:
    def scan(path: Path) -> Iterator[tuple[Path, str, os.stat_result]]:
        try:
            info = path.lstat()
        except FileNotFoundError:
            return
        name = path.relative_to(home).as_posix()
        if _excluded(name, stat.S_ISDIR(info.st_mode)):
            skipped[0] += 1
        elif stat.S_ISDIR(info.st_mode):
            if path.resolve() != path:
                skipped[0] += 1
                return
            for child in sorted(path.iterdir()):
                yield from scan(child)
        elif stat.S_ISREG(info.st_mode):
            if path.resolve() != path:
                skipped[0] += 1
                return
            yield path, name, info
        else:
            skipped[0] += 1
    for root in ROOTS:
        yield from scan(home / root)


def _copy(zipped: zipfile.ZipFile, path: Path, name: str,
          before: os.stat_result, budget: int) -> int:
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(fd, "rb") as source:
        info = os.fstat(source.fileno())
        if (not stat.S_ISREG(info.st_mode) or
                (info.st_dev, info.st_ino) != (before.st_dev, before.st_ino)
                or info.st_size != before.st_size):
            raise BackupError("Flash data changed during backup; retry.")
        member = zipfile.ZipInfo(name)
        member.compress_type = zipfile.ZIP_DEFLATED
        member.external_attr = (0o100600 | (info.st_mode & 0o100)) << 16
        count = 0
        with zipped.open(member, "w", force_zip64=True) as out:
            while chunk := source.read(1024 * 1024):
                count += len(chunk)
                if count > budget or count > before.st_size:
                    raise BackupError("Flash data changed or exceeds "
                                      "the limit.")
                out.write(chunk)
        after = os.fstat(source.fileno())
        if count != before.st_size or after.st_mtime_ns != before.st_mtime_ns:
            raise BackupError("Flash data changed during backup; retry.")
        return count


def _rotate(where: Path, newest: str) -> None:
    saved = _snapshots(where)
    saved.sort(key=lambda item: item["id"] == newest, reverse=True)
    total = sum(x["bytes"] for x in saved)
    while len(saved) > KEEP or total > MAX_TOTAL:
        oldest = saved.pop()
        (where / oldest["id"]).unlink()
        total -= oldest["bytes"]


def _create(home: Path, where: Path) -> dict:
    skipped = [0]
    total = count = 0
    seen = set()
    fd, temp = tempfile.mkstemp(
        prefix=".snapshot-", suffix=".part", dir=where)
    try:
        with os.fdopen(fd, "w+b") as file:
            with zipfile.ZipFile(file, "w", compression=zipfile.ZIP_DEFLATED,
                                 compresslevel=3) as zipped:
                for path, name, info in _files(home, skipped):
                    if not _member(name) or name.casefold() in seen:
                        raise BackupError("A file name cannot be safely "
                                          "restored. No backup was kept.")
                    seen.add(name.casefold())
                    if (count >= MAX_FILES or
                            total + info.st_size > MAX_SOURCE):
                        raise BackupError("Flash data exceeds the 2 GiB "
                                          "backup limit. No partial backup "
                                          "was kept.")
                    if shutil.disk_usage(where).free < info.st_size + RESERVE:
                        raise BackupError("Not enough disk space for backup.")
                    total += _copy(zipped, path, name, info,
                                   MAX_SOURCE - total)
                    count += 1
                if not count:
                    raise BackupError("No saved Flash data to back up yet.")
                zipped.writestr(MANIFEST, json.dumps(
                    {"version": 1, "files": count, "bytes": total,
                     "skipped": skipped[0]}))
            file.flush()
            os.fsync(file.fileno())
        if Path(temp).stat().st_size > MAX_TOTAL:
            raise BackupError("The backup exceeds the storage limit.")
        stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        name = f"flash-{stamp}-{uuid.uuid4().hex[:8]}.zip"
        os.replace(temp, where / name)
        try:
            _rotate(where, name)
        except OSError:
            (where / name).unlink()
            raise
        with contextlib.suppress(OSError):
            _write_json(where, "status.json",
                        {"error": "", "skipped": skipped[0]})
        return {"id": name, "files": count, "bytes": total,
                "skipped": skipped[0]}
    except (OSError, BackupError, zipfile.BadZipFile) as exc:
        # Never remove a valid snapshot after a failed copy.
        with contextlib.suppress(OSError):
            _write_json(where, "status.json", {"error": str(exc)})
        raise BackupError(str(exc)) from exc
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temp)


def create(home: Path | None = None) -> dict:
    home = (home or Path.home()).resolve()
    with _locked(home) as where:
        return _create(home, where)


def run_due(home: Path | None = None, now: float | None = None) -> bool:
    home = (home or Path.home()).resolve()
    now = time.time() if now is None else now
    if not _read_json(folder(home) / "settings.json").get("enabled", True):
        return False
    try:
        with _locked(home) as where:
            if not _read_json(where / "settings.json").get("enabled", True):
                return False
            saved = _snapshots(where)
            if saved and now - saved[0]["created"] < INTERVAL:
                return False
            _create(home, where)
            return True
    except (OSError, BackupError):
        return False


def start() -> None:
    """Run while Flash is open, without slowing startup or duplicating work."""
    global _started
    with _worker:
        if _started:
            return
        _started = True
    home = Path.home()

    def loop() -> None:
        from . import maintenance

        time.sleep(20)
        while True:
            with maintenance.activity() as admitted:
                if admitted:
                    run_due(home)
            time.sleep(POLL)

    threading.Thread(target=loop, daemon=True, name="flash-backup").start()


def _chosen(where: Path, name: str) -> Path:
    if not SNAPSHOT.fullmatch(name):
        raise BackupError("Choose a snapshot listed by Flash.")
    path = where / name
    if path.is_symlink() or not path.is_file():
        raise BackupError("That snapshot does not exist.")
    return path


def delete(name: str, home: Path | None = None) -> dict:
    home = home or Path.home()
    with _locked(home) as where:
        _chosen(where, name).unlink()
    return status(home)


def _member(name: str) -> bool:
    parts = name.split("/")
    reserved = {"con", "prn", "aux", "nul",
                *(f"com{i}" for i in range(1, 10)),
                *(f"lpt{i}" for i in range(1, 10))}
    return bool(
        parts[0] in ROOTS and
        (parts[0] != ".flash" or len(parts) > 1) and
        all(part and part not in (".", "..") and "\\" not in part and
            ":" not in part and not part.endswith((".", " ")) and
            part.split(".", 1)[0].lower() not in reserved and
            not any(ord(char) < 32 or char in '<>"|?*' for char in part)
            for part in parts)
        and (parts[0] == ".flash" or len(parts) == 1)
        and not any(_excluded("/".join(parts[:i]), i < len(parts))
                    for i in range(1, len(parts) + 1))
    )


def _unpack(snapshot: Path, stage: Path) -> None:
    with zipfile.ZipFile(snapshot) as zipped:
        entries = zipped.infolist()
        if len(entries) > MAX_FILES + 1:
            raise BackupError("Too many files in backup.")
        manifest = zipped.getinfo(MANIFEST)
        if manifest.file_size > 4096:
            raise BackupError("Invalid backup manifest.")
        meta = json.loads(zipped.read(manifest))
        if type(meta) is not dict or meta.get("version") != 1:
            raise BackupError("Unsupported backup format.")
        total = count = 0
        seen = set()
        for info in entries:
            name = info.filename
            # ZipInfo normalizes native separators on Windows and truncates
            # at NUL. Reject transformed names before inspecting or opening
            # a member; Flash archives always use literal forward slashes.
            if info.orig_filename != name:
                raise BackupError("Unsafe file in backup.")
            key = name.casefold()
            if key in seen:
                raise BackupError("Duplicate backup file.")
            seen.add(key)
            if name == MANIFEST:
                continue
            if (not _member(name) or info.is_dir() or
                    not stat.S_ISREG(info.external_attr >> 16)):
                raise BackupError("Unsafe file in backup.")
            if total + info.file_size > MAX_SOURCE:
                raise BackupError("Backup exceeds the extraction limit.")
            target = stage.joinpath(*name.split("/"))
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with zipped.open(info) as inp, target.open("xb") as out:
                length = 0
                while chunk := inp.read(1024 * 1024):
                    length += len(chunk)
                    if length > info.file_size:
                        raise BackupError("Invalid backup file size.")
                    out.write(chunk)
            if length != info.file_size:
                raise BackupError("Invalid backup file size.")
            target.chmod(0o600 | ((info.external_attr >> 16) & 0o100))
            total += length
            count += 1
        if (count != meta.get("files") or total != meta.get("bytes") or
                not count):
            raise BackupError("The backup contents do not match its manifest.")


def restore(name: str, home: Path | None = None) -> None:
    """Refuse to replace an existing profile. Extract and validate first."""
    home = (home or Path.home()).resolve()
    with _locked(home) as where:
        snapshot = _chosen(where, name)
        if any(os.path.lexists(home / root) for root in ROOTS):
            raise BackupError("Move existing Flash data aside first. Restore "
                              "never overwrites an existing profile.")
        stage = Path(tempfile.mkdtemp(prefix=".flash-restore-", dir=home))
        moved = []
        try:
            _unpack(snapshot, stage)
            # Restore old v1 archives directly into the current layout,
            # before publishing the staged profile. Never recreate root
            # dotfiles that would survive a later profile reset.
            from .paths import migrate_profile

            migrate_profile(stage)
            for directory, _, _ in os.walk(stage):
                Path(directory).chmod(0o700)
            for root in ROOTS:
                source = stage / root
                if source.exists():
                    if os.path.lexists(home / root):
                        raise BackupError("Flash data appeared during "
                                          "restore.")
                    os.rename(source, home / root)
                    moved.append(root)
        except (OSError, ValueError, KeyError, RuntimeError,
                zipfile.BadZipFile) as exc:
            for root in reversed(moved):
                os.rename(home / root, stage / root)
            raise BackupError(f"Restore failed: {exc}") from exc
        finally:
            shutil.rmtree(stage)
