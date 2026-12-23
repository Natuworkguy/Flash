"""The jingle timers play: Flash's own, a sound you add, and what the
watch gets."""

import base64
import wave

import pytest

from flash import clock, jingles, page_prefs


def test_each_built_in_jingle_is_a_short_wav():
    for name in jingles.BUILT_IN:
        with wave.open(str(jingles.make(name))) as f:
            seconds = f.getnframes() / f.getframerate()
        assert 0.5 < seconds < 4


def test_the_chime_plays_unless_another_is_chosen():
    assert jingles.chosen() == "chime"
    page_prefs.put("timer-jingle", "bells")
    assert jingles.chosen() == "bells"
    assert jingles.path().name == "bells.wav"


def test_a_sound_of_your_own_stays_in_its_folder(monkeypatch):
    monkeypatch.setattr(jingles.shutil, "which", lambda _n: None)
    value = jingles.add("../../Kitchen Bell.wav", b"RIFF....WAVE")
    assert value == "own:Kitchen Bell.wav"
    assert jingles.path(value).parent == jingles.FLASH_DIR / "jingles"
    assert {"id": value, "title": "Kitchen Bell", "from": "own"} \
        in jingles.choices()
    jingles.remove(value)
    assert jingles.path(value).name == "chime.wav"


def test_only_sound_files_are_taken():
    for bad in ("own:notes.txt", "own:", "trumpet", "own:../../etc/passwd"):
        with pytest.raises(ValueError):
            jingles.check(bad)
    with pytest.raises(page_prefs.PrefError):
        page_prefs.put("timer-jingle", "own:x.exe")


def test_the_watch_gets_the_audio_and_a_tag_that_changes():
    got = jingles.for_device()
    assert base64.b64decode(got["audio"])[:4] == b"RIFF"
    assert got["kind"] == "wav" and got["tag"]
    page_prefs.put("timer-jingle", "pop")
    assert jingles.for_device()["tag"] != got["tag"]


def test_a_ringing_timer_plays_the_jingle_not_a_phone_ring(monkeypatch):
    played = []
    monkeypatch.setattr(jingles, "play_once",
                        lambda value="", going=None: played.append(value)
                        or False)
    monkeypatch.setattr(clock, "_rings_here", lambda: not played)
    clock._sound = None
    clock._ring_sound()
    clock._sound.join(2)
    assert played == [""]


def _bring(name: str, manifest_jingles, files: dict[str, bytes]):
    """Installs extension NAME bringing MANIFEST_JINGLES, with FILES."""

    import json

    from flash import extensions

    root = extensions.extensions_dir() / name
    for rel, data in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(data)
    root.mkdir(parents=True, exist_ok=True)
    (root / extensions.MANIFEST).write_text(json.dumps(
        {"name": name, "jingles": manifest_jingles}), encoding="utf-8")
    extensions.reload()
    return root


def test_an_extension_brings_jingles_you_can_pick():
    from flash import extensions

    root = _bring("chimes", [{"name": "harp", "label": "Harp",
                              "file": "sounds/harp.wav"}],
                  {"sounds/harp.wav": b"RIFF....WAVEharp"})
    assert extensions.problems() == []
    assert {"id": "ext:chimes/harp", "title": "Harp", "from": "chimes"} \
        in jingles.choices()
    page_prefs.put("timer-jingle", "ext:chimes/harp")
    assert jingles.chosen() == "ext:chimes/harp"
    assert jingles.path() == (root / "sounds/harp.wav").resolve()
    got = jingles.for_device()
    assert base64.b64decode(got["audio"]).endswith(b"harp")
    assert got["kind"] == "wav" and got["jingle"] == "ext:chimes/harp"
    found = extensions.find("chimes")
    assert any("Harp" in line for line in found.contents())


def test_a_jingle_from_a_removed_extension_plays_the_chime():
    import shutil

    from flash import extensions

    root = _bring("chimes", [{"name": "harp", "file": "harp.wav"}],
                  {"harp.wav": b"RIFF....WAVE"})
    page_prefs.put("timer-jingle", "ext:chimes/harp")
    shutil.rmtree(root)
    extensions.reload()
    assert jingles.chosen() == "chime"
    assert jingles.path().name == "chime.wav"
    assert not any(j["id"].startswith("ext:") for j in jingles.choices())


def test_an_extensions_jingle_has_to_be_a_sound_inside_it():
    from flash import extensions

    bad = [
        ([{"name": "x", "file": "../../secret.wav"}], {}),
        ([{"name": "x", "file": "notes.txt"}], {"notes.txt": b"hi"}),
        ([{"name": "x", "file": "gone.wav"}], {}),
        ([{"name": "x", "file": "big.wav"}],
         {"big.wav": b"0" * (4 * 1024 * 1024 + 1)}),
        ([{"name": "x", "file": "a.wav"}, {"name": "x", "file": "a.wav"}],
         {"a.wav": b"RIFF"}),
        ([{"name": "Bad Name", "file": "a.wav"}], {"a.wav": b"RIFF"}),
    ]
    for index, (entries, files) in enumerate(bad):
        _bring(f"bad{index}", entries, files)
        assert any(f"bad{index}" in p for p in extensions.problems()), \
            entries
    assert not any(j["id"].startswith("ext:") for j in jingles.choices())


def test_only_a_well_formed_extension_jingle_is_taken():
    assert jingles.check("ext:chimes/harp") == "ext:chimes/harp"
    for bad in ("ext:chimes", "ext:../x/y", "ext:Chimes/harp",
                "ext:chimes/harp/more"):
        with pytest.raises(ValueError):
            jingles.check(bad)
    with pytest.raises(ValueError):
        jingles.remove("ext:chimes/harp")
