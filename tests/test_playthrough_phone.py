"""A playthrough comes as an MP4 when ffmpeg is here, so a phone plays it."""

import shutil
import subprocess
from pathlib import Path

from flash import tools


def test_a_playthrough_stays_webm_without_ffmpeg(tmp_path, monkeypatch):
    film = tmp_path / "playthrough-1.webm"
    film.write_bytes(b"webm")
    monkeypatch.setattr(shutil, "which", lambda name: None)
    assert tools._for_phones(str(film)) == str(film)


def test_a_playthrough_becomes_mp4_with_ffmpeg(tmp_path, monkeypatch):
    film = tmp_path / "playthrough-2.webm"
    film.write_bytes(b"webm")
    monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/ffmpeg")
    ran = []

    def run(args, **_):
        ran.append(args)
        Path(args[-1]).write_bytes(b"mp4")

    monkeypatch.setattr(subprocess, "run", run)
    made = tools._for_phones(str(film))
    assert made.endswith(".mp4") and Path(made).read_bytes() == b"mp4"
    assert "libx264" in ran[0]


def test_a_failed_conversion_keeps_the_webm(tmp_path, monkeypatch):
    film = tmp_path / "playthrough-3.webm"
    film.write_bytes(b"webm")
    monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/ffmpeg")

    def run(args, **_):
        raise subprocess.CalledProcessError(1, args)

    monkeypatch.setattr(subprocess, "run", run)
    assert tools._for_phones(str(film)) == str(film)
