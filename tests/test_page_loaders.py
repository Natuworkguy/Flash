"""The page's loaders: which ones a wait turns into through the year, and
the drawings of the seasons' own."""

# pylint: disable=C0114,C0116

import json
import shutil
import subprocess  # nosec B404
from pathlib import Path

import pytest

from flash import loaders

PAGE = (
    Path(__file__).parent.parent / "flash" / "web" / "index.html"
).read_text(encoding="utf-8")

node = shutil.which("node")
pytestmark = pytest.mark.skipif(node is None, reason="needs node")


def between(start, end):
    first = PAGE.index(start)
    return PAGE[first:PAGE.index(end, first)]


def run(code):
    done = subprocess.run(  # nosec B603
        [node, "-"], input=code, capture_output=True, text=True,
        encoding="utf-8", errors="replace", check=True,
    )
    return json.loads(done.stdout)


def chains(info):
    """The loaders 60 waits of 12 stretches go through."""

    return run(
        f"const info = {json.dumps(info)};"
        "const busySince = new Map();"
        + between("const allLoaders = ", "// A loader to put in the page")
        + """
const chains = [];
for (let n = 0; n < 60; n++) {
  runAt(n, 11);
  chains.push(runs.get(n));
}
console.log(JSON.stringify(chains));
""")


def told(now=("snow", "present")):
    every = [loader.summary() for loader in loaders.all_loaders()]
    for loader in every:
        loader["in_season"] = loader["id"] in now
    return every


SEASONAL = {loader.id for loader in loaders.SEASONAL}


def test_morph_turns_into_the_ones_in_season_first():
    seen = chains({"loader": "dots", "loaders": told(),
                   "loader_eggs": False, "loader_seasonal": True})
    assert {c[0] for c in seen} == {"dots"}
    assert {c[1] for c in seen} == {"snow", "present"}
    every = {one for c in seen for one in c}
    assert every & SEASONAL == {"snow", "present"}
    assert "seasonal" not in every and "wave" in every


def test_switched_off_none_joins_in():
    seen = chains({"loader": "dots", "loaders": told(),
                   "loader_eggs": False, "loader_seasonal": False})
    assert not {one for c in seen for one in c} & SEASONAL


def test_in_season_starts_on_one_of_them():
    seen = chains({"loader": "seasonal", "loaders": told(),
                   "loader_eggs": False, "loader_seasonal": False})
    assert {c[0] for c in seen} == {"snow", "present"}


def test_each_season_has_a_drawing_all_the_way_round():
    drawn = run(
        between("const SKETCH_SWAY", "// Every frame the screen draws, while")
        + """
const said = {};
for (const [id, s] of Object.entries(SKETCHES)) {
  let bad = false;
  for (let k = 0; k < s.frames; k += 0.25) {
    if (/NaN|undefined|Infinity/.test(s.draw(k))) bad = true;
  }
  if (!s.draw(s.rest).length) bad = true;
  said[id] = bad;
}
console.log(JSON.stringify(said));
""")
    assert SEASONAL <= set(drawn)
    assert not [name for name, one in drawn.items() if one]
    listed = between("...Object.fromEntries([", "].map((id)")
    assert all(f'"{name}"' in listed for name in SEASONAL)
