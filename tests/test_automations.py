"""Automations: triggers start them, ifs, waits and repeats shape their
steps, actions do things, and extensions bring kinds of their own."""

import datetime as dt
import json
import textwrap
import time

import pytest

from flash import automations, extensions, tunnel


@pytest.fixture(autouse=True)
def kept(tmp_path, monkeypatch):
    monkeypatch.setattr(automations.paths, "FLASH_DIR", tmp_path / ".flash")
    monkeypatch.setattr(extensions, "installed", lambda: [])
    monkeypatch.setattr(automations, "_extension_stamp", [None])
    automations.load_extensions(force=True)
    for name in vars(automations.Host):
        if not name.startswith("_"):
            monkeypatch.setattr(automations.host, name, None)
    automations._running.clear()
    yield
    automations._running.clear()


class FakeTunnel:
    def __init__(self):
        self.state = "off"
        self.calls = []

    def set(self, state, service):
        self.calls.append((state, service))
        self.state = "off" if state == "off" else "on"
        return self.state

    def status(self):
        return {"state": self.state}


@pytest.fixture
def tunnel_host():
    fake = FakeTunnel()
    automations.set_host(tunnel_set=fake.set, tunnel_state=fake.status)
    return fake


def settle(timeout=5.0):
    end = time.time() + timeout
    while automations.running() and time.time() < end:
        time.sleep(0.01)
    assert not automations.running()  # nosec B101


def at(hour, minute, day=dt.date(2026, 12, 21)):
    """A Monday's local time, as a timestamp."""

    return dt.datetime.combine(day, dt.time(hour, minute)).timestamp()


def test_there_are_many_kinds_to_build_from():
    found = automations.catalog()
    assert len(found["triggers"]) >= 15  # nosec B101
    assert len(found["conditions"]) >= 10  # nosec B101
    assert len(found["actions"]) >= 10  # nosec B101
    names = {k["name"] for k in found["actions"]}
    assert {"tunnel", "notify", "ask", "command", "web"} <= names  # nosec


def test_saving_cleans_and_checks_what_it_is_given():
    made = automations.save({
        "name": "  Morning   hello ",
        "triggers": [{"kind": "time", "with": {"at": "8:00 am"}}],
        "blocks": [{"kind": "action", "action": "notify",
                    "with": {"title": "Hi"}}]})
    assert made["name"] == "Morning hello"  # nosec B101
    assert made["on"] is True  # nosec B101
    assert automations.find("morning HELLO")["id"] == made["id"]  # nosec
    with pytest.raises(automations.AutomationError):
        automations.save({"name": "x", "triggers": [{"kind": "nope"}]})
    with pytest.raises(automations.AutomationError):
        automations.save({"name": "y", "blocks": [
            {"kind": "action", "action": "nope"}]})
    with pytest.raises(automations.AutomationError, match="already"):
        automations.save({"name": "morning hello"})


def test_the_tunnel_template_turns_it_on_at_8_and_off_at_5(
        tunnel_host, monkeypatch):
    template = next(t for t in automations.templates()
                    if t["title"] == "Tunnel during work hours")
    made = automations.save(template["automation"])
    assert automations.summary(made)["trigger_words"] == [  # nosec B101
        "At 8:00 AM every day", "At 5:00 PM every day"]
    clock = {"now": None}
    real = automations.time_between
    monkeypatch.setattr(automations, "time_between",
                        lambda a, b, now=None: real(a, b, clock["now"]))
    engine = automations.Engine()

    def tick(hour, minute):
        clock["now"] = dt.datetime.fromtimestamp(  # noqa: DTZ006
            at(hour, minute))
        started = engine.tick(at(hour, minute))
        settle()
        return started

    # The first look only learns where the clock is.
    assert tick(7, 59) == []  # nosec B101
    assert tick(7, 59) == []  # nosec B101
    assert tick(8, 0) == ["Tunnel during work hours"]  # nosec B101
    assert tunnel_host.calls == [("on", "")]  # nosec B101
    assert tick(12, 0) == []  # nosec B101
    assert tick(17, 0) == ["Tunnel during work hours"]  # nosec B101
    assert tunnel_host.calls == [("on", ""), ("off", "")]  # nosec B101
    last = automations.find(made["id"])["runs"][0]
    assert last["state"] == "done"  # nosec B101
    assert any("no" in line for line in last["log"])  # nosec B101


def test_missed_times_never_fire_and_off_never_starts(tunnel_host):
    made = automations.save({"name": "t", "triggers": [
        {"kind": "time", "with": {"at": "08:00"}}], "blocks": [
        {"kind": "action", "action": "tunnel", "with": {"state": "on"}}]})
    engine = automations.Engine()
    # Flash starts after 8: the 8:00 it missed doesn't run.
    assert engine.tick(at(9, 0)) == []  # nosec B101
    automations.set_on(made["id"], False)
    assert engine.tick(at(8, 0, dt.date(2026, 12, 22))) == []  # nosec B101
    assert tunnel_host.calls == []  # nosec B101


def test_days_pick_which_days_a_time_fires():
    automations.save({"name": "weekend", "triggers": [
        {"kind": "time", "with": {"at": "10:00", "days": ["sat", "sun"]}}]})
    engine = automations.Engine()
    monday = dt.date(2026, 12, 21)
    saturday = dt.date(2026, 12, 26)
    engine.tick(at(9, 0, monday))
    assert engine.tick(at(10, 1, monday)) == []  # nosec B101
    engine.tick(at(9, 0, saturday))
    assert engine.tick(at(10, 1, saturday)) == ["weekend"]  # nosec B101
    settle()


def test_ifs_waits_repeats_stops_and_filled_text():
    said = []
    automations.set_host(note=lambda title, text: said.append((title, text)))
    made = automations.save({"name": "Steps", "blocks": [
        {"kind": "repeat", "times": 3, "blocks": [
            {"kind": "action", "action": "notify",
             "with": {"title": "{automation} {repeat}",
                      "text": "{trigger.who}"}}]},
        {"kind": "wait", "amount": 0, "unit": "seconds"},
        {"kind": "if", "match": "any", "conditions": [
            {"kind": "trigger", "with": {"key": "who", "contains": "sam"}},
            {"kind": "compare", "with": {"left": "1", "op": "gt",
                                         "right": "5"}}],
         "then": [{"kind": "stop"}],
         "else": [{"kind": "action", "action": "notify",
                   "with": {"title": "not stopped"}}]},
        {"kind": "action", "action": "notify", "with": {"title": "after"}},
    ]})
    run = automations.start(made["id"], data={"who": "Sam"}, wait=True)
    assert run["state"] == "done"  # nosec B101
    assert said == [("Steps 1", "Sam"), ("Steps 2", "Sam"),  # nosec B101
                    ("Steps 3", "Sam")]
    said.clear()
    automations.start(made["id"], data={"who": "Ana"}, wait=True)
    assert [t for t, _ in said][-2:] == ["not stopped", "after"]  # nosec


def test_a_failing_step_stops_the_run_and_says_why():
    notes = []
    made = automations.save({"name": "Bad", "blocks": [
        {"kind": "action", "action": "tunnel", "with": {"state": "on"}}]})
    automations.set_host(note=lambda title, text: notes.append(title))
    run = automations.start(made["id"], wait=True)
    assert run["state"] == "failed"  # nosec B101
    assert notes == ["Bad stopped short"]  # nosec B101


def test_a_long_wait_stops_when_asked():
    made = automations.save({"name": "Slow", "blocks": [
        {"kind": "wait", "amount": 1, "unit": "hours"}]})
    automations.start(made["id"])
    time.sleep(0.05)
    assert automations.running() == [made["id"]]  # nosec B101
    with pytest.raises(automations.AutomationError, match="already"):
        automations.start(made["id"])
    assert automations.stop("slow")  # nosec B101
    settle()
    assert automations.find(made["id"])["runs"][0]["state"] == "stopped"


def test_events_start_the_ones_whose_trigger_fits():
    automations.save({"name": "Deploys", "triggers": [
        {"kind": "signal", "with": {"name": "deploy"}}]})
    automations.save({"name": "Tunnel down", "triggers": [
        {"kind": "tunnel", "with": {"state": "failed"}}]})
    assert automations.emit("signal", {"name": "deploy"}) == ["Deploys"]
    settle()
    assert automations.emit("signal", {"name": "other"}) == []  # nosec B101
    assert automations.emit("tunnel", {"state": "on"}) == []  # nosec B101
    assert automations.emit("tunnel", {"state": "failed"}) == [  # nosec
        "Tunnel down"]
    settle()


def test_a_message_starts_it_but_not_flashs_own_asking():
    automations.save({"name": "Heard", "triggers": [
        {"kind": "message", "with": {"contains": "good night"}}]})
    assert automations.heard("ok, good night!") == ["Heard"]  # nosec B101
    settle()
    automations._asking.on = True
    try:
        assert automations.heard("good night") == []  # nosec B101
    finally:
        automations._asking.on = False


def test_polled_triggers_learn_first_then_fire_on_change(monkeypatch):
    states = iter([(80, True), (80, False), (80, False)])
    monkeypatch.setattr(automations, "power_state", lambda: next(states))
    automations.save({"name": "Unplugged", "triggers": [
        {"kind": "power", "with": {"what": "unplugged"}}]})
    engine = automations.Engine()
    now = time.time()
    assert engine.tick(now) == []  # nosec B101
    assert engine.tick(now + 120) == ["Unplugged"]  # nosec B101
    settle()
    assert engine.tick(now + 240) == []  # nosec B101


def test_any_part_of_flash_can_register_a_kind():
    seen = []
    automations.register_action(automations.Kind(
        "beep", "Beep", "Device", "A beep.",
        [automations.Field("times", "Times", "number", default=1)],
        run=lambda v, r: seen.append(v["times"]) or "beeped"))
    try:
        made = automations.save({"name": "b", "blocks": [
            {"kind": "action", "action": "beep", "with": {"times": "3"}}]})
        automations.start(made["id"], wait=True)
        assert seen == [3]  # nosec B101
    finally:
        automations.unregister("beep")
    assert "beep" not in automations.ACTIONS  # nosec B101


PROGRAM = textwrap.dedent('''
    import json, sys
    asked = json.loads(sys.stdin.read())
    if "colour" in asked["with"]:
        said = "lit " + asked["with"]["colour"]
        print(json.dumps({"ok": True, "said": said}))
    else:
        print(json.dumps({"ok": True, "result": asked["with"]["n"] == "2"}))
''')


def test_an_extension_brings_its_own_triggers_conditions_and_actions(
        tmp_path, monkeypatch):
    root = tmp_path / "lamp"
    root.mkdir()
    (root / "lamp.py").write_text(PROGRAM)
    (root / extensions.MANIFEST).write_text(json.dumps({
        "name": "lamp",
        "automations": {
            "triggers": [{"name": "pressed", "title": "Button pressed",
                          "fields": [{"id": "button", "type": "select",
                                      "options": ["a", {"value": "b",
                                                        "label": "Bee"}]}]}],
            "conditions": [{"name": "two", "run": ["python", "./lamp.py"],
                            "fields": [{"id": "n"}]}],
            "actions": [{"name": "light", "title": "Light up",
                         "run": ["python", "./lamp.py"],
                         "fields": [{"id": "colour"}]}]}}))
    found = extensions.load(root)
    assert "automation actions: Light up" in found.contents()  # nosec B101
    monkeypatch.setattr(extensions, "installed", lambda: [found])
    automations.load_extensions(force=True)
    trigger = automations.TRIGGERS["lamp.pressed"]
    assert trigger.mode == "event"  # nosec B101
    assert trigger.fields[0].choices() == [("a", "a"), ("b", "Bee")]  # nosec
    made = automations.save({
        "name": "Lamp",
        "triggers": [{"kind": "lamp.pressed", "with": {"button": "b"}}],
        "blocks": [{"kind": "if", "conditions": [
            {"kind": "lamp.two", "with": {"n": "{trigger.n}"}}],
            "then": [{"kind": "action", "action": "lamp.light",
                      "with": {"colour": "red"}}]}]})
    assert automations.emit("lamp.pressed", {"button": "a"}) == []  # nosec
    assert automations.emit("lamp.pressed", {"button": "b", "n": "2"}) == [
        "Lamp"]
    settle(30)
    log = automations.find(made["id"])["runs"][0]["log"]
    assert "Light up: lit red" in log  # nosec B101
    monkeypatch.setattr(extensions, "installed", lambda: [])
    automations.load_extensions(force=True)
    assert "lamp.light" not in automations.ACTIONS  # nosec B101


def test_a_bad_automations_section_is_refused(tmp_path):
    root = tmp_path / "bad"
    root.mkdir()
    (root / extensions.MANIFEST).write_text(json.dumps({
        "name": "bad", "automations": {"actions": [{"name": "x"}]}}))
    with pytest.raises(extensions.ExtensionError, match="run"):
        extensions.load(root)


def test_the_tunnel_tells_when_it_changes():
    told = []
    t = tunnel.Tunnel()
    t.changed = told.append
    for state in (tunnel.STARTING, tunnel.ON, tunnel.ON, tunnel.FAILED):
        t.state = state
        t._tell()
    assert [s["state"] for s in told] == [tunnel.ON, tunnel.FAILED]  # nosec
