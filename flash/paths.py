"""Shared filesystem paths for Flash CLI."""

import contextlib
import errno
import os
import shutil
import stat
import tempfile
import time
from pathlib import Path

# Everything Flash keeps between sessions, including settings and memory.
FLASH_DIR = Path.home() / ".flash"
ENV_PATH = str(FLASH_DIR / "settings.env")
MEMORY_PATH = FLASH_DIR / "memory.md"
LEGACY_PROFILE = ((".flash.env", "settings.env"),
                  (".flash_memory.md", "memory.md"),
                  (".flash_memory.md.meta.json", "memory.md.meta.json"))
CONFLICTS = "profile-migration-conflicts"


class ProfileMigrationError(RuntimeError):
    """An old profile could not be moved without risking existing data."""


def _present(path: Path) -> bool:
    return os.path.lexists(path)


def _private_dir(path: Path) -> None:
    path.mkdir(mode=0o700, exist_ok=True)
    if path.is_symlink() or not path.is_dir():
        raise ProfileMigrationError(
            f"{path} must be a real directory before Flash can migrate.")


def _regular(path: Path) -> None:
    if not stat.S_ISREG(path.lstat().st_mode):
        raise ProfileMigrationError(
            f"{path} is not a regular file; Flash left it untouched.")


@contextlib.contextmanager
def _migration_lock(folder: Path):
    # OS release on process exit: a crashed migration cannot leave a
    # stale lock. All new Flash processes serialize here before reading.
    lock = folder / ".profile-migration.lock"
    if _present(lock):
        _regular(lock)
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(lock, flags, 0o600)
    with os.fdopen(fd, "r+b") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ProfileMigrationError("Invalid profile migration lock.")
        if os.name == "nt":
            import msvcrt

            # Windows locks a byte; the lock file contains no profile data.
            if os.fstat(stream.fileno()).st_size == 0:
                stream.write(b"0")
                stream.flush()
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def _move_private(source: Path, target: Path) -> None:
    """Move one regular file without ever replacing an existing file."""
    _regular(source)
    if _present(target):
        raise FileExistsError(str(target))
    source.chmod(0o600)
    try:
        # Hard link is an atomic no-clobber publication on a shared
        # filesystem; after publication, only remove the original link.
        os.link(source, target)
    except OSError as error:
        # A separately mounted profile, or a filesystem without hard
        # links. Copy to a private temporary file before publishing.
        if error.errno not in (errno.EXDEV, errno.EPERM, errno.ENOSYS,
                               errno.EOPNOTSUPP, errno.EMLINK):
            raise
        fd, name = tempfile.mkstemp(prefix=".migrate-", dir=target.parent)
        stage = Path(name)
        try:
            with os.fdopen(fd, "wb") as out, source.open("rb") as old:
                shutil.copyfileobj(old, out)
                out.flush()
                os.fsync(out.fileno())
            try:
                os.link(stage, target)
            except OSError as fallback:
                if fallback.errno not in (errno.EPERM, errno.ENOSYS,
                                          errno.EOPNOTSUPP, errno.EMLINK):
                    raise
                # No hard links on this volume. Exclusive creation avoids
                # clobbering a destination even on that filesystem.
                fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                             0o600)
                try:
                    with os.fdopen(fd, "wb") as out, stage.open("rb") as old:
                        shutil.copyfileobj(old, out)
                        out.flush()
                        os.fsync(out.fileno())
                except BaseException:
                    target.unlink(missing_ok=True)
                    raise
        finally:
            stage.unlink(missing_ok=True)
    source.unlink()


def _conflict(folder: Path) -> Path:
    root = folder / CONFLICTS
    _private_dir(root)
    return Path(tempfile.mkdtemp(prefix="legacy-", dir=root))


def _same(first: Path, second: Path) -> bool:
    _regular(first)
    _regular(second)
    # These are small settings and memory files, not model weights.
    if first.stat().st_size != second.stat().st_size:
        return False
    with first.open("rb") as old, second.open("rb") as new:
        while True:
            a, b = old.read(65536), new.read(65536)
            if a != b:
                return False
            if not a:
                return True


def migrate_profile(home: Path | None = None) -> list[Path]:
    """Move old settings and memory into .flash; keep conflicting copies.

    Never read a different path through a symlink. A conflict keeps the
    current profile active and archives the older files inside .flash;
    it is not on the normal dotenv/memory read path. No legacy root
    remains on success, so deleting .flash cannot resurrect old settings.
    """
    home = home or Path.home()
    folder = home / ".flash"
    if not any(_present(home / old) for old, _ in LEGACY_PROFILE):
        return []
    conflicts = []
    try:
        _private_dir(folder)
        with _migration_lock(folder):
            # Memory and its recall metadata must stay paired. Archive
            # both together if either differs from the canonical copy.
            groups = (LEGACY_PROFILE[:1], LEGACY_PROFILE[1:])
            for group in groups:
                paths = [(home / old, folder / new) for old, new in group
                         if _present(home / old)]
                if not paths:
                    continue
                for source, _ in paths:
                    _regular(source)
                differs = any(_present(target) and not _same(source, target)
                              for source, target in paths)
                if differs:
                    archived = _conflict(folder)
                    for source, _ in paths:
                        _move_private(source, archived / source.name)
                    conflicts.append(archived)
                else:
                    # Move metadata first, preserving the pair on retries.
                    for source, target in reversed(paths):
                        if _present(target):
                            # Exact duplicates from an interrupted migration
                            # need not stay outside the new profile.
                            target.chmod(0o600)
                            source.unlink()
                        else:
                            _move_private(source, target)
    except OSError as error:
        raise ProfileMigrationError(
            "Flash could not move its old settings or memory. Quit other "
            "Flash processes, check the permissions on the profile, "
            "and start Flash again.") from error
    return conflicts


# Voice mode's speech models are tens of megabytes each, so they live in
# a directory of their own rather than beside the dotfiles.
MODELS_DIR = FLASH_DIR / "models"


def replace(source, target) -> None:
    """os.replace, made to land on Windows too: there a file another
    thread has open for a moment (reading the chat being saved) refuses
    to be replaced, so it is tried again for up to about a second."""

    for _ in range(40):
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if os.name != "nt":
                raise
            time.sleep(0.025)
    os.replace(source, target)
