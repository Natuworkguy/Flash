"""A GitHub repository's files, fetched over Flash's own connection.

Flash updates itself and its GitHub extensions with git. Started by
Flash.app, git can fail to look GitHub up at all ("Could not resolve
host: github.com") while Flash, the browser and a terminal reach it
fine: what macOS lets a program started by an app reach is not always
what it lets the app's own process reach. Flash itself is online (its
chats work), so when git cannot find GitHub, the same files come over
Flash's own HTTPS connection instead: GitHub's archive of one branch or
commit, unpacked where the clone would have been. Nothing else changes:
the same repository, the same branch, checked the same way after.
"""

from __future__ import annotations

import os
import re
import shutil
import socket
import tarfile
import tempfile
import urllib.error
import urllib.request
from pathlib import Path, PurePosixPath

API = "https://api.github.com/repos"
# Hosts an archive may come from: GitHub's API answers with a redirect to
# its download host.
HOSTS = {"api.github.com", "codeload.github.com", "github.com"}
REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
REF_RE = re.compile(r"^[A-Za-z0-9._/-]+$")
# Larger than any repository Flash fetches; a stop for a runaway answer.
MAX_BYTES = 400 * 1024 * 1024
TIMEOUT_SECONDS = 60
USER_AGENT = "flash-updater"


class DownloadError(Exception):
    """GitHub's archive could not be had, and why, in words."""


def git_lookup_failed(output: str) -> bool:
    """Git said it could not look GitHub up: not a proxy, a certificate,
    a sign-in or another host."""

    return bool(re.search(
        r"Could not resolve host: (?:api\.|codeload\.)?github\.com(?![\w.-])",
        output or "", re.IGNORECASE,
    ))


def lookup_works(host: str = "github.com") -> bool:
    """Whether Flash's own process can look HOST up right now."""

    try:
        return bool(socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM))
    except (OSError, UnicodeError):
        return False


class _GitHubOnly(urllib.request.HTTPRedirectHandler):
    """Redirects followed only to GitHub's own https hosts."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urllib.request.urlparse(newurl)
        if target.scheme != "https" or target.hostname not in HOSTS:
            raise urllib.error.HTTPError(
                newurl, code, "redirected away from GitHub", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open(url: str, accept: str):
    request = urllib.request.Request(  # nosec B310 -- https to GitHub only
        url, headers={"Accept": accept, "User-Agent": USER_AGENT})
    from . import netenv

    # The proxies a terminal would use (Flash's own, the login shell's,
    # else the Mac's), since Flash.app has none of the shell's.
    found = netenv.proxies()
    handlers = [_GitHubOnly()]
    if found:
        handlers.append(urllib.request.ProxyHandler(found))
    opener = urllib.request.build_opener(*handlers)
    return opener.open(request, timeout=TIMEOUT_SECONDS)


def _why(exc: BaseException) -> str:
    if isinstance(exc, urllib.error.HTTPError):
        if exc.code == 404:
            return ("GitHub has no such repository or branch, or it is "
                    "private")
        return f"GitHub answered {exc.code}"
    if isinstance(exc, urllib.error.URLError):
        reason = exc.reason
        if isinstance(reason, socket.gaierror):
            return "Flash could not look GitHub up either"
        return str(reason)
    return str(exc) or type(exc).__name__


def commit(repo: str, ref: str = "") -> str:
    """The commit REF (a branch, or the default one when empty) is at."""

    _check(repo, ref)
    url = f"{API}/{repo}/commits/{ref or 'HEAD'}"
    try:
        with _open(url, "application/vnd.github.sha") as answer:
            body = answer.read(200).decode("ascii", "replace").strip()
    except (OSError, ValueError) as exc:
        raise DownloadError(_why(exc)) from None
    if not re.fullmatch(r"[0-9a-f]{40}", body):
        raise DownloadError("GitHub did not say which commit that is")
    return body


def _check(repo: str, ref: str) -> None:
    if not REPO_RE.match(repo or "") or ".." in repo:
        raise DownloadError(f"{repo!r} is not a GitHub repository")
    if ref and (not REF_RE.match(ref) or ".." in ref
                or ref.startswith(("-", "/"))):
        raise DownloadError(f"{ref!r} is not a branch or commit")


def _members(archive: tarfile.TarFile, dest: Path):
    """The archive's files, each with its top folder taken off, refused
    if any would land outside DEST or is not a plain file, folder or a
    link that stays inside."""

    root = dest.resolve()
    for member in archive.getmembers():
        parts = PurePosixPath(member.name).parts[1:]
        if not parts:
            continue
        if any(p in ("..", "") for p in parts) or member.name.startswith("/"):
            raise DownloadError(f"the archive has a bad path: {member.name}")
        if not (member.isfile() or member.isdir() or member.issym()):
            continue
        if member.issym():
            link = PurePosixPath(member.linkname)
            if link.is_absolute():
                raise DownloadError(
                    f"the archive has a bad link: {member.name}")
            where = (root / Path(*parts)).parent / Path(link)
            if root not in (where.resolve(), *where.resolve().parents):
                raise DownloadError(
                    f"the archive has a bad link: {member.name}")
        member.name = str(PurePosixPath(*parts))
        member.mode = (member.mode or 0o644) & 0o755
        member.uid = member.gid = 0
        member.uname = member.gname = ""
        yield member


def download(repo: str, ref: str, dest: Path) -> None:
    """Put REPO's files at REF (a branch, a commit, or the default branch
    when empty) in DEST, an empty or missing folder, with no .git: what
    a clone would have checked out."""

    _check(repo, ref)
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    if any(dest.iterdir()):
        raise DownloadError(f"{dest} is not empty")
    url = f"{API}/{repo}/tarball" + (f"/{ref}" if ref else "")
    fd, held = tempfile.mkstemp(prefix="flash-archive-", suffix=".tar.gz")
    try:
        with os.fdopen(fd, "wb") as out:
            try:
                with _open(url, "application/vnd.github+json") as answer:
                    got = 0
                    while True:
                        chunk = answer.read(1024 * 1024)
                        if not chunk:
                            break
                        got += len(chunk)
                        if got > MAX_BYTES:
                            raise DownloadError(
                                "GitHub's archive was larger than expected")
                        out.write(chunk)
            except DownloadError:
                raise
            except (OSError, ValueError) as exc:
                raise DownloadError(_why(exc)) from None
        try:
            with tarfile.open(held, "r:gz") as archive:
                members = list(_members(archive, dest))
                if not members:
                    raise DownloadError("GitHub's archive was empty")
                # Every member was checked above; the data filter, where
                # this Python has it, checks them again.
                kwargs = ({"filter": "data"}
                          if hasattr(tarfile, "data_filter") else {})
                archive.extractall(dest, members=members,  # nosec B202
                                   **kwargs)
        except (tarfile.TarError, OSError, EOFError) as exc:
            for left in list(dest.iterdir()):
                if left.is_dir() and not left.is_symlink():
                    shutil.rmtree(left, ignore_errors=True)
                else:
                    left.unlink(missing_ok=True)
            raise DownloadError(f"GitHub's archive could not be opened: "
                                f"{exc}") from None
    finally:
        Path(held).unlink(missing_ok=True)

