"""Video calls: Flash has no engine of its own, so an extension brings
one, and the video_call tool is there only while one is installed."""

import json
import textwrap

import pytest

from flash import extensions, tools

PROGRAM = textwrap.dedent('''
    import json, os, sys
    from pathlib import Path

    state_path = Path(os.environ["FLASH_EXTENSION_DIR"]) / "state.json"
    state = json.loads(state_path.read_text()) if state_path.exists() else {}
    request = json.loads(sys.stdin.read())
    state.setdefault("calls", []).append(request)

    def answer(found):
        state_path.write_text(json.dumps(state))
        print("starting the camera")
        print(json.dumps(found))
        sys.exit(0)

    action = request["action"]
    if action == "call":
        answer({"ok": True, "call": "c-1", "status": "ringing"})
    if request.get("call") != "c-1":
        answer({"ok": False, "error": "No such call."})
    if action == "say":
        answer({"ok": True, "status": "connected"})
    if action == "listen":
        answer({"ok": True, "heard": "  Sure,  Friday works. ",
                "status": "connected"})
    if action == "status":
        answer({"ok": True, "status": "connected"})
    if action == "hang_up":
        answer({"ok": True, "status": "ended"})
''')


@pytest.fixture
def engine(tmp_path, monkeypatch):
    root = tmp_path / "studio"
    root.mkdir()
    (root / "engine.py").write_text(PROGRAM)
    (root / extensions.MANIFEST).write_text(json.dumps({
        "name": "studio",
        "video_calls": [{"name": "studio", "label": "Studio",
                         "run": ["python", "./engine.py"], "timeout": 30}],
    }))
    found = extensions.load(root)
    monkeypatch.setattr(extensions, "installed", lambda: [found])
    monkeypatch.setattr(tools, "_video_calls", {})
    return root


def sent(root):
    return json.loads((root / "state.json").read_text())["calls"]


def test_a_manifest_can_bring_only_a_video_call_engine(engine):
    [ext] = extensions.installed()
    assert [v.name for v in ext.video_calls] == ["studio"]  # nosec B101
    assert "video calls: Studio" in ext.contents()  # nosec B101
    assert "video call:studio" in extensions.asks(ext)  # nosec B101


def test_an_engine_needs_a_program(tmp_path):
    root = tmp_path / "bad"
    root.mkdir()
    (root / extensions.MANIFEST).write_text(json.dumps({
        "name": "bad", "video_calls": [{"name": "x"}]}))
    with pytest.raises(extensions.ExtensionError):
        extensions.load(root)


def test_no_engine_no_tool(monkeypatch):
    monkeypatch.setattr(extensions, "installed", lambda: [])
    names = [t["function"]["name"] for t in tools.VIDEO_CALL_TOOLS]
    assert names == ["video_call"]  # nosec B101
    assert "No video call engine" in tools.video_call("call", to="Sam")  # nosec B101


def test_a_call_asks_first_then_runs_through_the_engine(engine, monkeypatch):
    asked = []
    monkeypatch.setattr(tools, "ultra_auto", lambda: False)
    monkeypatch.setattr(tools, "_user_allows",
                        lambda q, ask_why=False: asked.append(q) or True)

    said = tools.video_call("call", to="Sam", text="Hi Sam")
    assert "c-1" in said and "ringing" in said  # nosec B101
    assert "Sam" in asked[0] and "Studio" in asked[0]  # nosec B101

    assert tools.video_call("say", call="c-1", text="Friday?") == \
        "Said. The call is connected."  # nosec B101
    heard = tools.video_call("listen", call="c-1", wait=500)
    assert heard.startswith("They said: Sure, Friday works.")  # nosec B101
    assert tools.video_call("hang_up", call="c-1").startswith("Hung up")  # nosec B101
    assert "c-1" not in tools._video_calls  # nosec B101

    steps = sent(engine)
    assert [s["action"] for s in steps] == [
        "call", "say", "listen", "hang_up"]  # nosec B101
    assert steps[0] == {"action": "call", "to": "Sam", "say": "Hi Sam",
                        "video": True}  # nosec B101
    assert steps[2]["wait"] == 60.0  # nosec B101


def test_a_no_places_no_call(engine, monkeypatch):
    monkeypatch.setattr(tools, "ultra_auto", lambda: False)
    monkeypatch.setattr(tools, "_user_allows", lambda q, ask_why=False: False)

    assert tools.video_call("call", to="Sam").startswith("Not called")  # nosec B101
    assert not (engine / "state.json").exists()  # nosec B101


def test_the_engine_error_comes_back(engine):
    said = tools.video_call("status", call="nope")
    assert said == "Error: No such call."  # nosec B101
