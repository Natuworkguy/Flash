# ruff: noqa: E501 -- the page's own JavaScript, on lines as it has them
# pylint: disable=C0114,C0116
"""How a spark looks (its body, eyes and what it wears), and the colour a
team wears, any the user picks."""

import json
import re
import shutil
import subprocess  # nosec B404
from pathlib import Path

import pytest

from flash import sparks, web

WEB = Path(web.__file__).parent / "web"
PAGE = WEB / "index.html"

node = shutil.which("node")


def page_code(start, end):
    page = PAGE.read_text(encoding="utf-8")
    return page[page.index(start):page.index(end)]


def run(script):
    done = subprocess.run(  # nosec B603
        [node, "-"], input=page_code("const SPARK_SHAPES = [", "// NODE and all in it wear")
        + page_code("function sparkWorn(", "function sparkAvatar(") + script,
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        check=True)
    return json.loads(done.stdout)


def test_the_page_and_flash_have_the_same_looks():
    page = PAGE.read_text(encoding="utf-8")
    for name, choices in (("SPARK_SHAPES", sparks.SHAPES),
                          ("SPARK_EYES", sparks.EYES),
                          ("SPARK_WEAR", sparks.WEAR)):
        found = re.search(rf"const {name} = (\[[^\]]*\]);", page)
        assert tuple(json.loads(found.group(1))) == choices


def test_every_look_has_its_drawing_and_is_served():
    for shape in sparks.SHAPES:
        for size in ("", "-s"):
            assert f"sparks/{shape}{size}.webp" in web.STATIC
    for wear in sparks.WEAR[1:]:
        assert f"sparks/{wear}.webp" in web.STATIC
    # And installed with Flash.
    setup = (WEB.parent.parent / "pyproject.toml").read_text(encoding="utf-8")
    assert '"web/sparks/*.webp"' in setup


@pytest.mark.skipif(node is None, reason="needs node")
def test_a_spark_given_no_look_gets_the_same_one_everywhere():
    made = [sparks.Spark(id=f"{n * 7919:08x}", name=f"S{n}", goal="g")
            for n in range(60)]
    ids = json.dumps([s.id for s in made])
    drawn = run(f"""console.log(JSON.stringify({ids}.map((id) =>
        ({{ shape: sparkShape({{ id }}), eyes: sparkEyes({{ id }}), wear: sparkWear({{ id }}) }}))));""")
    assert drawn == [sparks.look_of(s) for s in made]
    # A good spread: all but a few of the bodies, and plenty wear nothing.
    assert len({look["shape"] for look in drawn}) >= 12
    assert 15 <= sum(look["wear"] == "none" for look in drawn) <= 45


@pytest.mark.skipif(node is None, reason="needs node")
def test_all_a_spark_can_wear_stays_by_its_face():
    worn = run("""console.log(JSON.stringify(SPARK_SHAPES.flatMap((s) =>
        SPARK_WEAR.slice(1).map((w) => sparkWorn(s, w)))));""")
    assert len(worn) == len(sparks.SHAPES) * (len(sparks.WEAR) - 1)
    for left, top, wide, high, _ in worn:
        assert left > -0.1 and left + wide < 1.1
        assert top > -0.3 and top + high < 1.05


@pytest.mark.skipif(node is None, reason="needs node")
def test_what_is_written_on_any_team_colour_reads():
    # Whichever of the two inks teamColour picks, contrast stays over 3.
    worst = run("""let worst = 99;
        for (let r = 0; r < 256; r += 15) for (let g = 0; g < 256; g += 15) for (let b = 0; b < 256; b += 15) {
          const c = "#" + [r, g, b].map((v) => v.toString(16).padStart(2, "0")).join(""), l = colourLight(c);
          const ink = l > 0.3 ? colourLight("#1b1a19") : 1;
          worst = Math.min(worst, (Math.max(l, ink) + 0.05) / (Math.min(l, ink) + 0.05));
        }
        console.log(JSON.stringify(worst));""")
    assert worst >= 3
    assert 'colourLight(colour) > 0.3 ? "#1b1a19" : "#fff"' in PAGE.read_text(encoding="utf-8")


def test_a_look_is_given_and_checked(tmp_path, monkeypatch):
    monkeypatch.setattr(sparks, "sparks_dir", lambda: tmp_path)
    spark = sparks.create("Scout", "Look.")
    spark = sparks.update(spark.id, shape="cat", eyes="tall", wear="crown")
    assert sparks.look_of(spark) == {"shape": "cat", "eyes": "tall",
                                     "wear": "crown"}
    assert spark.to_dict()["look"]["wear"] == "crown"
    with pytest.raises(sparks.SparkError, match="eyes"):
        sparks.update(spark.id, eyes="laser")


def test_a_team_wears_any_colour(tmp_path, monkeypatch):
    monkeypatch.setattr(sparks, "sparks_dir", lambda: tmp_path)
    team = sparks.create_team("House", "#5B1FA8")
    assert team.colour == "#5b1fa8"
    assert sparks.update_team(team.id, colour="mint").colour == \
        sparks.COLOUR_NAMES["mint"]
    # Left alone, it stays; one that is no colour is told, not kept.
    assert sparks.update_team(team.id, name="Home").colour == \
        sparks.COLOUR_NAMES["mint"]
    with pytest.raises(sparks.SparkError):
        sparks.update_team(team.id, colour="url(x)")
    said = web.command(None, {"name": "team-update", "arg": team.id,
                              "colour": "#123456"})
    assert said["team"]["colour"] == "#123456"
    # Shared, it keeps its colour, and a bad one in a code is let go.
    sparks.create("Scout", "Look.")
    sparks.set_team("scout", "home")
    assert sparks.read_team_code(
        sparks.share_team_code("home"))["colour"] == "#123456"
    assert sparks.read_team({"name": "X", "colour": "javascript:1",
                             "sparks": [{"goal": "g"}]})["colour"] == ""
