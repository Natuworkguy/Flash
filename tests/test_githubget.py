# pylint: disable=C0114,C0115,C0116
"""When git cannot look GitHub up (as when Flash.app starts it), Flash's
updates of itself and of GitHub extensions come over Flash's own
connection instead."""

import io
import subprocess
import tarfile
import urllib.error

import pytest

from flash import extensions, githubget, updater
from flash.extensions import ExtensionError

LOOKUP = ("Cloning into '/var/folders/x/T/flash-update-abc'...\n"
          "fatal: unable to access 'https://github.com/Natuworkguy/Flash/': "
          "Could not resolve host: github.com")


def archive(files, top="Owner-repo-1a2b3c4", links=()):
    """A GitHub-style .tar.gz: every file under one top folder."""

    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w:gz") as tar:
        folder = tarfile.TarInfo(top)
        folder.type = tarfile.DIRTYPE
        tar.addfile(folder)
        for name, body in files.items():
            info = tarfile.TarInfo(f"{top}/{name}")
            data = body.encode()
            info.size = len(data)
            info.mode = 0o755 if name.endswith(".sh") else 0o644
            tar.addfile(info, io.BytesIO(data))
        for name, target in links:
            info = tarfile.TarInfo(f"{top}/{name}")
            info.type = tarfile.SYMTYPE
            info.linkname = target
            tar.addfile(info)
    return raw.getvalue()


class Answer(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


def serve(monkeypatch, body, sha="a" * 40):
    asked = []

    def opened(url, accept):
        asked.append(url)
        if "/commits/" in url:
            return Answer(sha.encode())
        return Answer(body)

    monkeypatch.setattr(githubget, "_open", opened)
    return asked


@pytest.mark.parametrize("said,lookup", [
    (LOOKUP, True),
    ("Could not resolve host: api.github.com", True),
    ("Could not resolve host: github.com.example", False),
    ("Could not resolve proxy: proxy.example", False),
    ("SSL certificate problem: unable to get local issuer", False),
    ("Authentication failed for 'https://github.com/a/b/'", False),
    ("Repository not found.", False),
])
def test_only_a_github_lookup_failure_counts(said, lookup):
    assert githubget.git_lookup_failed(said) is lookup


def test_download_unpacks_without_the_top_folder(monkeypatch, tmp_path):
    asked = serve(monkeypatch, archive({
        "flash/version.py": '__version__ = "9.9.9"\n',
        "run.sh": "#!/bin/sh\n",
    }, links=[("docs/latest", "../flash/version.py")]))
    dest = tmp_path / "out"
    githubget.download("Natuworkguy/Flash", "dev", dest)

    assert asked == ["https://api.github.com/repos/Natuworkguy/Flash/"
                     "tarball/dev"]
    assert (dest / "flash" / "version.py").read_text().startswith("__")
    assert (dest / "run.sh").stat().st_mode & 0o100
    assert not (dest / "Owner-repo-1a2b3c4").exists()
    assert not (dest / ".git").exists()


@pytest.mark.parametrize("files,links", [
    ({"../escape.txt": "x"}, ()),
    ({}, [("out", "/etc/passwd")]),
    ({}, [("out", "../../elsewhere")]),
])
def test_download_refuses_what_lands_outside(monkeypatch, tmp_path,
                                             files, links):
    serve(monkeypatch, archive({"ok.txt": "ok", **files}, links=links))
    dest = tmp_path / "out"
    with pytest.raises(githubget.DownloadError, match="bad"):
        githubget.download("o/r", "main", dest)
    assert not (tmp_path / "escape.txt").exists()
    assert not list(dest.iterdir())


@pytest.mark.parametrize("repo,ref", [
    ("o/r/../x", "main"), ("o", "main"), ("o/r", "--upload-pack=x"),
    ("o/r", "a/../b"),
])
def test_download_takes_only_a_repository_and_a_ref(tmp_path, repo, ref):
    with pytest.raises(githubget.DownloadError, match="not a"):
        githubget.download(repo, ref, tmp_path / "out")


def test_redirects_stay_on_github():
    handler = githubget._GitHubOnly()  # pylint: disable=protected-access
    request = githubget.urllib.request.Request(
        "https://api.github.com/repos/o/r/tarball/main")
    handler.redirect_request(request, None, 302, "Found", {},
                             "https://codeload.github.com/o/r/tar.gz/main")
    for away in ("https://example.com/x.tar.gz",
                 "http://codeload.github.com/o/r/tar.gz/main"):
        with pytest.raises(urllib.error.HTTPError):
            handler.redirect_request(request, None, 302, "Found", {}, away)


@pytest.fixture(autouse=True)
def _installed_here(monkeypatch, tmp_path):
    monkeypatch.setattr(updater, "INSTALLED", tmp_path / "install.json")


def _fake_update(monkeypatch, said):
    monkeypatch.setattr(updater, "_which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(updater, "pipx_command", lambda: ["pipx"])
    monkeypatch.setattr(updater.os, "name", "posix")
    monkeypatch.setattr(updater, "_remake_app", lambda *_a: False)
    monkeypatch.setattr(updater, "_install_voice", lambda *_a: True)
    monkeypatch.setattr(updater.macapp, "alternate_git", lambda _: iter(()))
    installed = []

    def stream(cmd, _output=None):
        if cmd[1] == "clone":
            return 128, said
        # What pipx is handed, read while it is still there.
        installed.append((cmd, updater._cloned_version(cmd[-1])))  # pylint: disable=protected-access
        return 0, ""

    monkeypatch.setattr(updater, "_stream", stream)
    return installed


@pytest.mark.parametrize("inside", [True, False])
def test_flash_updates_itself_over_its_own_connection(monkeypatch, inside):
    monkeypatch.setattr(updater.macapp, "inside", lambda: inside)
    installed = _fake_update(monkeypatch, LOOKUP)
    sha = "b" * 40
    asked = serve(monkeypatch, archive(
        {"flash/version.py": '__version__ = "9.9.9"\n',
         "pyproject.toml": "[project]\n"}), sha=sha)
    progress = []
    ok, message = updater.perform_update(branch="dev",
                                         on_output=progress.append)

    assert ok, message
    assert "dev bbbbbbb" in message
    assert asked[0].endswith("/commits/dev")
    assert asked[1].endswith(f"/tarball/{sha}")
    (command, version), = installed
    assert command[:3] == ["pipx", "install", "--force"]
    assert version == "9.9.9"
    assert any("Flash's own connection" in line for line in progress)
    assert updater.installed()["commit"] == sha


def test_other_git_failures_never_download(monkeypatch):
    monkeypatch.setattr(updater.macapp, "inside", lambda: True)
    _fake_update(monkeypatch, "fatal: Authentication failed")
    asked = serve(monkeypatch, archive({"x": "y"}))
    ok, message = updater.perform_update(branch="dev")
    assert not ok and "Authentication failed" in message
    assert not asked


def test_both_failing_says_so(monkeypatch):
    monkeypatch.setattr(updater.macapp, "inside", lambda: True)
    _fake_update(monkeypatch, LOOKUP)
    ok, message = updater.perform_update(branch="dev")
    assert not ok
    assert "Could not resolve host: github.com" in message
    assert "Flash's own download failed too" in message
    assert "Terminal" in message


def _git_cannot_look_up(monkeypatch):
    calls = []

    def run(args, **kwargs):
        calls.append(args)
        if "init" in args:
            return subprocess.CompletedProcess(args, 0, "", "")
        return subprocess.CompletedProcess(
            args, 128, "", "fatal: unable to access 'https://github.com/o/"
            "r.git/': Could not resolve host: github.com")

    monkeypatch.setattr(extensions.subprocess, "run", run)
    return calls


@pytest.mark.parametrize("spec,ref", [
    ("github@o/r", ""),
    ("github@o/r#dev", "dev"),
    ("github@o/r#" + "c" * 40, "c" * 40),
])
def test_github_extensions_come_over_flashs_own_connection(
        monkeypatch, spec, ref):
    from flash import macapp

    monkeypatch.setattr(macapp, "inside", lambda: True)
    monkeypatch.setattr(macapp, "alternate_git", lambda _: iter(()))
    _git_cannot_look_up(monkeypatch)
    asked = serve(monkeypatch, archive({
        "flash-extension.json": '{"name": "x"}', "prompt.md": "hi"}))
    checkout = extensions.fetch(spec)
    try:
        assert (checkout / "prompt.md").read_text() == "hi"
        assert not (checkout / ".git").exists()
        assert asked == ["https://api.github.com/repos/o/r/tarball"
                         + (f"/{ref}" if ref else "")]
    finally:
        extensions.discard(checkout)


def test_other_git_hosts_never_download(monkeypatch):
    _git_cannot_look_up(monkeypatch)
    asked = serve(monkeypatch, archive({"x": "y"}))
    with pytest.raises(ExtensionError, match="Could not download"):
        extensions.fetch("git@https://example.com/o/r.git")
    assert not asked


def test_an_extension_failing_both_ways_says_both(monkeypatch):
    _git_cannot_look_up(monkeypatch)
    with pytest.raises(ExtensionError) as failed:
        extensions.fetch("github@o/r")
    # The last line said is Flash's own download's.
    assert "Flash's own download failed too" in str(failed.value)
