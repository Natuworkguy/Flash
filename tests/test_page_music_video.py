"""The live music video's own reading of a song and its cutting, run in
Node on a song made here: a click and bass at 120 beats a minute, quiet,
then full."""

import shutil
import subprocess
from pathlib import Path

import pytest

FILM = Path(__file__).parent.parent / "flash" / "web" / "film"
NODE = shutil.which("node")

SCRIPT = Path(__file__).with_name("music_video.js")


@pytest.mark.skipif(not NODE, reason="needs Node")
def test_the_film_follows_the_song():
    ran = subprocess.run([NODE, str(SCRIPT), str(FILM)], capture_output=True,
                         text=True, encoding="utf-8", timeout=120)
    assert ran.returncode == 0, ran.stderr[-1500:]
    assert ran.stdout.strip() == "ok"


def test_the_page_loads_every_part_it_ships():
    page = (FILM.parent / "index.html").read_text("utf-8")
    for part in FILM.glob("*.js"):
        assert f'"{part.stem}"' in page or part.stem == "crew"
