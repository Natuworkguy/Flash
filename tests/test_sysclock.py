"""Flash's timers set in the computer's own clock: which way each system
has, what is asked of it, taking one back, and Flash ringing only what the
computer's clock doesn't."""

import plistlib
import subprocess
from pathlib import Path

import pytest

from flash import clock, paths, sysclock


class FakeSystem:
    """Stands in for the computer: records each command and answers it."""

    def __init__(self):
        self.calls = []
        self.answers = {}           # first word(s) -> (code, out) or callable
        self.kclock_nodes = []

    def __call__(self, args, **kw):
        self.calls.append((list(args), kw))
        key = " ".join(args[:2])
        if args[0] == "gdbus" and args[1] == "introspect":
            return self._done(0, self._kclock())
        if args[0] == "gdbus" and args[1] == "call":
            method = args[args.index("--method") + 1]
            if method.endswith(".addTimer"):
                self.kclock_nodes.append("a" * 32)
            elif method.endswith(".removeTimer"):
                ref = args[-1].strip("'")
                if ref.replace("-", "").strip("{}") == "a" * 32:
                    self.kclock_nodes = []
            return self._done(0, "()")
        answer = self.answers.get(key, (0, ""))
        if callable(answer):
            answer = answer(args, kw)
        return self._done(*answer)

    def _kclock(self):
        kids = "".join(f"  node {n} {{\n  }};\n" for n in self.kclock_nodes)
        return ("node /Timers {\n"
                "  interface org.freedesktop.DBus.Properties {\n"
                "    methods:\n      Get(in  s interface_name,\n"
                "          in  s property_name,\n          out v value);\n"
                "  };\n"
                "  interface org.kde.kclock.TimerModel {\n"
                "    methods:\n"
                "      addTimer(in  i length,\n"
                "               in  s label,\n"
                "               in  s commandTimeout,\n"
                "               in  b running);\n"
                "      removeTimer(in  s uuid);\n"
                "    signals:\n      timerAdded(s uuid);\n"
                "  };\n" + kids + "};\n")

    @staticmethod
    def _done(code, out):
        return subprocess.CompletedProcess([], code, out, "")

    def ran(self, first):
        return [a for a, _ in self.calls if a[0] == first]


@pytest.fixture
def fake(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "FLASH_DIR", tmp_path)
    monkeypatch.setenv(sysclock.SETTING, "on")
    system = FakeSystem()
    monkeypatch.setattr(sysclock, "run", system)
    sysclock.forget()
    monkeypatch.setattr(clock, "_ensure", lambda: None)
    monkeypatch.setattr(clock, "_changed", lambda: None)
    yield system
    sysclock.forget()


def on(monkeypatch, where, have=()):
    monkeypatch.setattr(sysclock, "system", lambda: where)
    monkeypatch.setattr(sysclock.shutil, "which",
                        lambda name: f"/usr/bin/{name}" if name in have
                        else None)


# ---------------------------------------------------------------- which way

def test_off_keeps_them_flashs_own(fake, monkeypatch):
    monkeypatch.setenv(sysclock.SETTING, "off")
    on(monkeypatch, "linux", ("systemd-run", "systemctl", "notify-send"))
    assert sysclock.route()["id"] == "flash"
    assert sysclock.hand("t1", 300, "Pasta") is None
    assert fake.calls == []


def test_mac_needs_the_shortcut(fake, monkeypatch, tmp_path):
    on(monkeypatch, "mac", ("shortcuts",))
    clock_app = tmp_path / "Clock.app"
    clock_app.mkdir()
    monkeypatch.setattr(sysclock, "MAC_CLOCK", clock_app)
    fake.answers["shortcuts list"] = (0, "Something else\n")
    way = sysclock.route()
    assert way["id"] == "mac-clock" and not way["ready"]
    assert "Flash Timer" in way["why"]
    assert sysclock.hand("t1", 300, "Pasta") is None

    sysclock.forget()
    fake.answers["shortcuts list"] = (0, "Something else\nFlash Timer\n")
    given = {}

    def runs(args, kw):
        given["text"] = Path(args[args.index("--input-path") + 1]).read_text()
        return (0, "")

    fake.answers["shortcuts run"] = runs
    handed = sysclock.hand("t1", 299.6, "Pasta")
    assert handed["route"] == "mac-clock" and handed["name"] == "Clock"
    assert given["text"] == "300"
    run = [a for a in fake.ran("shortcuts") if a[1] == "run"][0]
    assert run[2] == "Flash Timer"
    # Clock's timers can't be taken back from outside.
    assert sysclock.take_back(handed) is False


def test_mac_without_clock_rings_itself(fake, monkeypatch, tmp_path):
    on(monkeypatch, "mac", ("shortcuts",))
    monkeypatch.setattr(sysclock, "MAC_CLOCK", tmp_path / "nothing")
    assert sysclock.route()["id"] == "flash"


def test_the_shortcut_is_clocks_start_timer_in_seconds():
    made = plistlib.loads(plistlib.dumps(sysclock.shortcut_plist(),
                                         fmt=plistlib.FMT_BINARY))
    action = made["WFWorkflowActions"][0]
    assert action["WFWorkflowActionIdentifier"] == \
        "is.workflow.actions.timer.start"
    length = action["WFWorkflowActionParameters"]["WFDuration"]["Value"]
    assert length["Unit"] == "sec"
    assert length["Magnitude"]["Value"]["attachmentsByRange"]["{0, 1}"][
        "Type"] == "ExtensionInput"


def test_making_the_shortcut_signs_and_opens_it(fake, monkeypatch):
    on(monkeypatch, "mac", ("shortcuts",))

    def signs(args, kw):
        Path(args[args.index("--output") + 1]).write_bytes(b"signed")
        return (0, "")

    fake.answers["shortcuts sign"] = signs
    done = sysclock.make_mac_shortcut()
    assert done["opened"] is True
    opened = [a for a, _ in fake.calls if a[0] == "/usr/bin/open"]
    assert opened and opened[0][1].endswith("Flash Timer.shortcut")


def test_making_the_shortcut_falls_back_to_steps(fake, monkeypatch):
    on(monkeypatch, "mac", ("shortcuts",))
    fake.answers["shortcuts sign"] = (1, "")
    done = sysclock.make_mac_shortcut()
    assert done["opened"] is False and len(done["steps"]) == 4


def test_kde_clock_takes_and_gives_back(fake, monkeypatch):
    on(monkeypatch, "linux", ("gdbus", "systemd-run", "systemctl",
                              "notify-send"))
    assert sysclock.route()["id"] == "kde-clock"
    handed = sysclock.hand("t1", 600, "Pasta's sauce")
    assert handed == {"route": "kde-clock", "name": "Clock",
                      "ref": "a" * 32, "at": handed["at"]}
    add = [a for a in fake.ran("gdbus") if a[1] == "call"][0]
    assert add[add.index("--method") + 1] == \
        "org.kde.kclock.TimerModel.addTimer"
    assert add[-4:] == ["600", "'Pasta\\'s sauce'", "''", "true"]
    assert sysclock.take_back(handed) is True
    assert fake.kclock_nodes == []


def test_linux_system_timer(fake, monkeypatch):
    on(monkeypatch, "linux", ("systemd-run", "systemctl", "notify-send"))
    assert sysclock.route()["id"] == "linux-timer"
    handed = sysclock.hand("t-1!", 90, "Tea; rm -rf ~")
    run = fake.ran("systemd-run")[0]
    assert "--on-active=90s" in run and "--user" in run
    # The title goes in as a value, never as part of the command.
    assert "--setenv=FLASH_CLOCK_TITLE=Tea; rm -rf ~" in run
    assert run[-3:-1] == ["/bin/sh", "-c"]
    assert "Tea" not in run[-1]
    assert handed["ref"].startswith("flash-clock-t1-")
    assert sysclock.take_back(handed) is True
    stopped = [a for a in fake.ran("systemctl") if "stop" in a][0]
    assert stopped[-2:] == [handed["ref"] + ".timer",
                            handed["ref"] + ".service"]


def test_linux_with_nothing(fake, monkeypatch):
    on(monkeypatch, "linux", ())
    assert sysclock.route()["id"] == "flash"


def test_windows_alarm(fake, monkeypatch):
    on(monkeypatch, "windows", ("powershell",))
    assert sysclock.route()["id"] == "windows-alarm"
    handed = sysclock.hand("t9", 120, "Pizza <large> & hot")
    (args, kw), = fake.calls
    assert args[0].endswith("powershell")
    env = kw["env"]
    assert "AddToSchedule" in args[-1]
    assert "Pizza &lt;large&gt; &amp; hot" in env["FLASH_CLOCK_XML"]
    assert 'scenario="alarm"' in env["FLASH_CLOCK_XML"]
    assert env["FLASH_CLOCK_TAG"] == "t9"
    assert handed["ref"] == "t9"
    assert sysclock.take_back(handed) is True
    assert "RemoveFromSchedule" in fake.calls[-1][0][-1]


def test_a_failed_hand_stays_flashs(fake, monkeypatch):
    on(monkeypatch, "linux", ("systemd-run", "systemctl", "notify-send"))
    fake.answers["systemd-run --user"] = (1, "")
    assert sysclock.hand("t1", 60, "x") is None


# ---------------------------------------------------------------- with
# Flash's clock

def test_a_timer_goes_to_the_system_and_rings_only_there(fake, monkeypatch):
    on(monkeypatch, "linux", ("systemd-run", "systemctl", "notify-send"))
    told, played = [], []
    monkeypatch.setattr(clock, "_announce", lambda it: told.append(it))
    monkeypatch.setattr(clock, "_ring_sound", lambda: played.append(1))
    made = clock.add_timer("5m", "Pasta")
    assert made["system"]["route"] == "linux-timer"
    assert clock.state()["items"][0]["system"]["name"] == "System timers"
    rang = clock.tick(now=made["ends"] + 1)
    assert [r["id"] for r in rang] == [made["id"]]
    assert told == [] and played == []
    assert clock._rings_here() is False and clock.ringing_now() is True


def test_one_flash_rings_still_rings_here(fake, monkeypatch):
    monkeypatch.setenv(sysclock.SETTING, "off")
    told, played = [], []
    monkeypatch.setattr(clock, "_announce", lambda it: told.append(it))
    monkeypatch.setattr(clock, "_ring_sound", lambda: played.append(1))
    made = clock.add_timer("5m", "Pasta")
    assert "system" not in made
    clock.tick(now=made["ends"] + 1)
    assert len(told) == 1 and played == [1]


def test_cancel_pause_resume_follow(fake, monkeypatch):
    on(monkeypatch, "linux", ("systemd-run", "systemctl", "notify-send"))
    made = clock.add_timer("5m", "Pasta")
    first = made["system"]["ref"]
    paused = clock.pause(made["id"])
    assert "system" not in paused and not paused.get("system_kept")
    assert any(first + ".timer" in a for a in fake.ran("systemctl"))
    resumed = clock.resume(made["id"])
    assert resumed["system"]["route"] == "linux-timer"
    assert len(fake.ran("systemd-run")) == 2
    gone = clock.cancel(made["id"])
    assert not gone.get("system_kept")
    assert sum("stop" in a for a in fake.ran("systemctl")) == 2


def test_the_macs_clock_says_to_change_it_there(fake, monkeypatch,
                                                tmp_path):
    on(monkeypatch, "mac", ("shortcuts",))
    clock_app = tmp_path / "Clock.app"
    clock_app.mkdir()
    monkeypatch.setattr(sysclock, "MAC_CLOCK", clock_app)
    fake.answers["shortcuts list"] = (0, "Flash Timer\n")
    said = clock.tool("timer", length="10m", label="Tea")
    assert said.startswith("Timer set, in Clock too.")
    tid = clock.state()["items"][0]["id"]
    said = clock.tool("pause", id=tid)
    assert "change it there too" in said
    # Still Clock's to ring, so Flash doesn't ring it a second time here.
    assert clock.state()["items"][0]["system"]["route"] == "mac-clock"
    said = clock.tool("cancel", id=tid)
    assert "Clock can't be changed from outside" in said


def test_snooze_sets_it_again(fake, monkeypatch):
    on(monkeypatch, "linux", ("systemd-run", "systemctl", "notify-send"))
    monkeypatch.setattr(clock, "_announce", lambda it: None)
    monkeypatch.setattr(clock, "_ring_sound", lambda: None)
    made = clock.add_timer("1m", "Eggs")
    clock.tick(now=made["ends"] + 1)
    snoozed = clock.snooze(made["id"])
    assert snoozed["system"]["ref"] != made["system"]["ref"] or \
        len(fake.ran("systemd-run")) == 2
    assert len(fake.ran("systemd-run")) == 2
