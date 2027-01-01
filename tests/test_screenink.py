# pylint: disable=C0114,C0115,C0116
import json
import threading
import time

import pytest

from flash import computeruse, screenglow, screenink


def test_shapes_are_normalized_and_bounded():
    for shape in screenink.SHAPES:
        mark = screenink.mark_for(
            {"shape": shape, "x": 10, "y": 20, "to_x": 100, "to_y": 200},
            (1280, 720))
        assert mark["width"] == 4 / 1280
        assert all(0 <= x <= 1 and 0 <= y <= 1 for x, y in mark["points"])
    for args in ({"x": -1}, {"width": float("nan")}, {"color": "anything"},
                 {"points": [{"x": 1, "y": 1}]*65}):
        with pytest.raises(ValueError):
            screenink.mark_for(
                {"x": 1, "y": 1, "to_x": 10, "to_y": 10, **args},
                (1280, 720))


class Native:
    """An acknowledging renderer process for testing the IPC protocol."""
    stopped = False

    def poll(self):
        return 0 if self.stopped else None

    def kill(self):
        self.stopped = True


def test_ink_appends_clears_and_removes_on_release(monkeypatch):
    monkeypatch.setattr(screenglow, "_launch", lambda *_: Native())
    screenglow.show("mac")
    folder = screenglow._glow["folder"]
    received = []

    def render():
        last = 0
        while folder.exists():
            try:
                data = json.loads((folder / "ink.json").read_text())
                if data["serial"] > last:
                    last = data["serial"]
                    received.append(data)
                    (folder / "ink.ack").write_text(str(last))
            except (OSError, ValueError):
                pass
            time.sleep(.005)

    worker = threading.Thread(target=render, daemon=True)
    worker.start()
    a = screenink.mark_for({"x": 1, "y": 1, "to_x": 50, "to_y": 40},
                           (128, 72))
    try:
        assert screenglow.ink(a)
        assert screenglow.ink(a)
        assert screenglow.ink()
        assert [len(row["marks"]) for row in received] == [1, 2, 0]
    finally:
        screenglow.hide()
        worker.join(timeout=1)
    assert not folder.exists()
    assert not screenglow.ink(a)


def test_hide_waits_for_renderer_and_retries_temporary_lock(monkeypatch):
    """Reproduce the Windows sharing violation without a Windows GUI."""
    real_rmtree = screenglow.shutil.rmtree
    clock = [0.]
    events = []

    class ClosingRenderer:
        def __init__(self):
            self.closing = False

        def poll(self):
            if self.closing and clock[0] >= .04:
                return 0
            return None

        def kill(self):
            self.closing = True

    renderer = ClosingRenderer()

    def sleep(delay):
        clock[0] += delay

    def temporarily_locked(folder, **kwargs):
        assert renderer.poll() == 0
        events.append(folder)
        if len(events) < 3:
            raise PermissionError("renderer is closing a handle")
        real_rmtree(folder)

    monkeypatch.setattr(screenglow, "_launch", lambda *_: renderer)
    screenglow.show("mac")
    folder = screenglow._glow["folder"]
    (folder / "ink.json").write_text('{"marks": []}')
    with monkeypatch.context() as m:
        m.setattr(screenglow.time, "monotonic", lambda: clock[0])
        m.setattr(screenglow.time, "sleep", sleep)
        m.setattr(screenglow.shutil, "rmtree", temporarily_locked)
        screenglow.hide()
    assert renderer.closing and clock[0] >= .08
    assert events == [folder] * 3
    assert not folder.exists()
    assert not screenglow.shown()


def test_hide_does_not_wait_forever_for_a_locked_file(monkeypatch):
    real_rmtree = screenglow.shutil.rmtree
    clock = [0.]

    def locked(folder, **kwargs):
        raise PermissionError("another process holds a handle")

    monkeypatch.setattr(screenglow, "_launch", lambda *_: Native())
    screenglow.show("mac")
    folder = screenglow._glow["folder"]
    try:
        with monkeypatch.context() as m:
            m.setattr(screenglow.time, "monotonic", lambda: clock[0])
            m.setattr(screenglow.time, "sleep",
                      lambda delay: clock.__setitem__(0, clock[0] + delay))
            m.setattr(screenglow.shutil, "rmtree", locked)
            screenglow.hide()
        assert .5 <= clock[0] < .6
        assert not screenglow.shown()
    finally:
        real_rmtree(folder)


def test_dead_or_unsupported_renderer_never_claims_success(monkeypatch):
    monkeypatch.setattr(screenglow, "_launch", lambda *_: Native())
    monkeypatch.setattr(screenglow, "INK_WAIT", .01)
    screenglow.show("mac")
    try:
        assert not screenglow.ink({"points": []})
    finally:
        screenglow.hide()
    screenglow.show("linux")
    try:
        assert not screenglow.ink({"points": []})
    finally:
        screenglow.hide()


@pytest.fixture
def mock_screen(monkeypatch):
    computeruse.end()
    monkeypatch.setattr(computeruse, "system", lambda: "mac")
    monkeypatch.setattr(computeruse, "missing", lambda: "")
    monkeypatch.setattr(computeruse, "_watch", lambda: None)
    monkeypatch.setattr(computeruse, "when_locked", lambda: False)
    monkeypatch.setattr(computeruse, "wake", lambda **kw: False)
    monkeypatch.setattr(computeruse, "screen_locked", lambda: False)
    monkeypatch.setattr(computeruse, "_check_window", lambda *_: None)
    monkeypatch.setattr(computeruse, "_check_pointer", lambda *_: None)
    monkeypatch.setattr(computeruse, "FAST_SETTLE", 0)
    monkeypatch.setattr(computeruse, "SETTLE", 0)

    def shot():
        computeruse._shot.update(size=(1280, 720), scale=2)
        return b"png", (1280, 720)

    monkeypatch.setattr(computeruse, "screenshot", shot)
    computeruse.take("test")
    computeruse.do("screenshot", {}, "test")
    yield
    computeruse.end()
    computeruse._shot.clear()


def test_draw_and_app_stroke_are_different(mock_screen, monkeypatch):
    ink, sent = [], []
    monkeypatch.setattr(screenglow, "ink",
                        lambda mark=None: ink.append(mark) or True)
    monkeypatch.setattr(computeruse, "_send",
                        lambda kind, command: sent.append(command))
    points = [{"x": 100, "y": 25}, {"x": 150, "y": 90},
              {"x": 180, "y": 25}]
    assert "temporary screen ink" in computeruse.do(
        "draw", {"points": points}, "test")[0]
    assert len(ink) == 1 and not sent
    assert "continuous app stroke" in computeruse.do(
        "stroke", {"points": points}, "test")[0]
    assert sent == [{"do": "steps", "steps": [
        {"m": (200, 50)}, {"d": "left"}, {"m": (300, 180)},
        {"m": (360, 50)}, {"u": "left"}]}]
    assert "Cleared" in computeruse.do("clear_drawing", {}, "test")[0]
    assert ink[-1] is None
    computeruse.end()
    with pytest.raises(computeruse.TakenBack):
        computeruse.do("draw", {"points": points}, "test")


def test_locked_and_blocked_batches_do_not_draw(mock_screen, monkeypatch):
    monkeypatch.setattr(screenglow, "ink",
                        lambda *_: pytest.fail("ink while locked"))
    monkeypatch.setattr(computeruse, "screen_locked", lambda: True)
    with pytest.raises(computeruse.UseError, match="locked"):
        computeruse.do("draw", {"x": 1, "y": 1}, "test")
    said, _ = computeruse.do_steps([{"action": "clear_drawing"}], "test")
    assert "locked" in said and "Did 0" in said
