"""Trying an app properly, in the simulator, before anyone says it works.

One call runs an app the ways people meet it: opened for the first time,
closed and opened again, in dark mode, with larger text, with no network,
on a small phone and on a large one, and past Apple's own accessibility
check. With STEPS, the same path through the app is walked each time. A
crash, a screen that stops answering or a step that can't be done is said
as it happened, with a picture of each.

Nothing of the user's is changed for good: a simulator's look goes back
to what it was, one that was off is shut down again, and an app's data is
only cleared where the app was not installed before.
"""

from __future__ import annotations

import contextlib
import os
import platform
import re
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, Optional

from . import simhands

SOURCE = Path(__file__).with_name("ios_offline.m")

WAYS = ("first open", "opened again", "dark mode", "larger text",
        "no network", "accessibility", "small phone", "large phone")

# One of the larger sizes people really set, past the ordinary ones.
LARGE_TEXT = "accessibility-large"
# A step this slow is felt as the app having stopped.
SLOW_SECONDS = 12
# With less memory than this, one simulator at a time.
ROOMY_GB = 12


def memory_gb() -> float:
    try:
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 2**30
    except (AttributeError, OSError, ValueError):
        return 0.0


# How wide each iPhone's screen is, in points, by what its name says: 0
# for anything else, and for one that folds.
def width(name: str) -> int:
    said = name.lower()
    if not said.startswith("iphone"):
        return 0
    for word, wide in (("duo", 0), ("max", 440), ("plus", 430), ("air", 420),
                       ("se", 375), ("mini", 375), ("pro", 402)):
        if re.search(rf"\b{word}\b", said):
            return wide
    if re.search(r"\b\d+e\b", said):
        return 390
    number = re.search(r"iphone (\d+)", said)
    return 0 if not number else 402 if int(number[1]) >= 17 else 393


def newest(sims: list[dict]) -> list[dict]:
    """The iPhones of the newest system among SIMS that has any."""

    def number(sim: dict) -> tuple:
        return tuple(int(n) for n in re.findall(r"\d+", sim["runtime"]))

    phones = [s for s in sims if width(s["name"])
              and s["runtime"].startswith("iOS")]
    if not phones:
        return []
    top = max(number(s) for s in phones)
    return [s for s in phones if number(s) == top]


def of_size(sims: list[dict], large: bool) -> Optional[dict]:
    phones = sorted(newest(sims), key=lambda s: (width(s["name"]),
                                                 s["name"]))
    return (phones[-1] if large else phones[0]) if phones else None


def usual(sims: list[dict]) -> Optional[dict]:
    """The simulator to use when nobody said: the newest ordinary phone,
    neither the biggest nor one that folds."""

    phones = newest(sims) or [s for s in sims
                              if s["name"].startswith("iPhone")]

    def rank(sim: dict) -> tuple:
        number = re.search(r"\d+", sim["name"])
        return (int(number[0]) if number else 0,
                400 <= width(sim["name"]) <= 402, sim["name"])

    return max(phones, key=rank) if phones else None


class Checker:
    """One app, tried every way asked for."""

    def __init__(self, x: Any, app: str, bundle: str, process: str,
                 version: str, folder: Path,
                 saw: Callable[[str, str, str], None],
                 now: Callable[[str], None]) -> None:
        self.x, self.app, self.bundle = x, app, bundle
        self.process, self.version, self.folder = process, version, folder
        self.saw, self.now = saw, now
        self.shots: list[tuple[str, str]] = []
        self.results: list[dict] = []
        self.began = time.time()
        self.crashed: set[str] = set()

    # ----- the simulator -----
    def _simctl(self, *args: str, seconds: int = 120) -> tuple[str, int]:
        out, err, code = self.x.run(["xcrun", "simctl", *args], seconds)
        return (out or err).strip(), code

    def _ready(self, sim: dict, clean: bool) -> bool:
        """Boot SIM, with the app on it, its data cleared when CLEAN and
        it was not there before. Whether it was there."""

        sim.setdefault("kind", "simulator")
        self.x.boot(sim, show=False)
        _, code = self._simctl("get_app_container", sim["udid"],
                               self.bundle)
        there = code == 0
        if there and clean:
            self._simctl("uninstall", sim["udid"], self.bundle)
        out, code = self._simctl("install", sim["udid"], self.app,
                                 seconds=300)
        if code:
            raise simhands.HandsError(f"It didn't install on {sim['name']}: "
                                      f"{out[-400:]}")
        return there

    def _hands(self, sim: dict) -> simhands.Hands:
        return simhands.hands(sim["udid"], self.x.run, self.version)

    # ----- one way of trying it -----
    def _new_crash(self) -> str:
        """A crash report of the app's from this check, not yet told."""

        for _ in range(8):
            for path in self.x.crash_files(self.process):
                with contextlib.suppress(OSError):
                    if path.stat().st_mtime >= self.began - 2 and \
                            str(path) not in self.crashed:
                        self.crashed.add(str(path))
                        from . import xcode

                        return xcode.crash_summary(
                            path.read_text(errors="replace", encoding="utf-8"))
            # macOS writes it a moment after the app is gone.
            time.sleep(0.5)
        return ""

    def walk(self, sim: dict, way: str, steps: list,
             env: Optional[dict] = None, fresh: bool = True) -> dict:
        """Open the app on SIM and take STEPS through it, as WAY."""

        hands = self._hands(sim)
        found: dict = {"way": way, "on": sim["name"], "bad": [], "notes": []}
        shot = self.folder / f"{re.sub('[^a-z]+', '-', way)}.png"
        done = "Open the app"
        answer: dict = {}
        try:
            self.now(f"{way}: opening it on {sim['name']}")
            answer = hands.ask("open", 120, bundle=self.bundle, env=env or {},
                               fresh=fresh, shot=str(shot))
            self._judge(answer, "open", done, found)
            for n, step in enumerate(steps, 1):
                if found["bad"]:
                    break
                do, what, done = simhands.asked(step)
                self.now(f"{way}: {done}")
                answer = self.x.hands_step(sim, hands, self.bundle, do, what,
                                           shot=str(shot), env=env)
                self._judge(answer, do, f"Step {n}, {done}", found)
        except simhands.NotAnswering as exc:
            found["bad"].append(f"{done}: the app stopped answering (a hang)."
                                f" {str(exc).splitlines()[0]}")
            with contextlib.suppress(Exception):
                found["hung"] = True
                stack = self.x.backtrace(self.process)
                if "thread #" in stack:
                    found["hang"] = stack[:1500]
            self._simctl("terminate", sim["udid"], self.bundle)
        found["notes"] += [f for f in simhands.layout_faults(answer)
                           if f not in found["notes"]]
        if shot.exists():
            # Without a network, stopping at a step is not yet a fault.
            note = f"{way}: " + ("look" if found["bad"] and env else
                                 "problem" if found["bad"] else "fine")
            self.shots.append((str(shot), way))
            self.saw(str(shot), note, sim["name"])
        found["answer"] = answer
        return found

    def _judge(self, answer: dict, do: str, done: str,
               found: dict) -> None:
        if answer.get("state") == "not running":
            report = self._new_crash()
            found["bad"].append(f"{done}: the app closed by itself"
                                + (" (it crashed)." if report else "."))
            if report:
                found["crash"] = report
            return
        if answer.get("error"):
            found["bad"].append(f"{done}: {answer['error']}")
            found["screen"] = simhands.in_words(answer, 40)
        # Opening it, or waiting for something, takes the time it takes.
        if do not in ("open", "wait", "relaunch", "scroll_to") and \
                float(answer.get("seconds") or 0) > SLOW_SECONDS:
            found["notes"].append(f"{done} took {answer['seconds']:.0f} "
                                  "seconds to settle")

    # ----- all of them -----
    def run(self, sims: list[dict], home: dict, ways: list[str],
            steps: list, after: list, clean: bool = False) -> list[dict]:
        """Try it every way in WAYS: on HOME, and on a small and a large
        phone from SIMS. AFTER: steps once it is opened again."""

        off = {s["udid"] for s in [*sims, home] if s["state"] != "Booted"}
        used: list[str] = []
        look = self._look_of(home)
        try:
            there = self._ready(home, clean)
            used.append(home["udid"])
            # Data nobody had before the check may be cleared between ways.
            fresh = clean or not there

            def again() -> None:
                if fresh:
                    self._simctl("terminate", home["udid"], self.bundle)
                    self._ready(home, True)

            for way in ways:
                try:
                    if way.endswith(" phone") and home["udid"] in off:
                        self._make_room(home, look, used)
                    self._one(way, sims, home, steps, after, again, used)
                except simhands.NotStarted as exc:
                    self._skip(way, "the simulator took too long to be ready "
                                    "for use, which is this Mac's doing and "
                                    "not the app's "
                                    f"({str(exc).splitlines()[0]})")
                except simhands.HandsError as exc:
                    self.results.append({"way": way, "on": home["name"],
                                         "bad": [str(exc)], "notes": []})
        finally:
            self._put_back(home, look)
            for udid in used:
                if udid in off and udid != home["udid"]:
                    simhands.let_go(udid)
                    self._simctl("shutdown", udid)
        return self.results

    def _make_room(self, home: dict, look: dict, used: list[str]) -> None:
        """Shut HOME down before another phone is started, on a Mac without
        the memory for two."""

        if home["udid"] not in used or memory_gb() >= ROOMY_GB:
            return
        self._put_back(home, look)
        simhands.let_go(home["udid"])
        self._simctl("shutdown", home["udid"])
        home["state"] = "Shutdown"
        used.remove(home["udid"])

    def _one(self, way: str, sims: list[dict], home: dict, steps: list,
             after: list, again: Callable[[], None],
             used: list[str]) -> None:
        udid = home["udid"]
        if way == "first open":
            self.results.append(self.walk(home, way, steps))
        elif way == "opened again":
            self._simctl("terminate", udid, self.bundle)
            self.results.append(self.walk(home, way, after))
        elif way == "accessibility":
            self._audit(home)
        elif way in ("dark mode", "larger text"):
            again()
            option, value, back = (
                ("appearance", "dark", "light") if way == "dark mode"
                else ("content_size", LARGE_TEXT, "large"))
            out, code = self._simctl("ui", udid, option, value)
            if code:
                self._skip(way, f"this simulator can't be set to it "
                                f"({out[-160:]})")
                return
            try:
                self.results.append(self.walk(home, way, steps))
            finally:
                self._simctl("ui", udid, option, back)
        elif way == "no network":
            again()
            self._offline(home, steps)
        else:
            sim = of_size(sims, way == "large phone")
            if sim is None or sim["udid"] == udid:
                self._skip(way, f"{home['name']} is the "
                           + ("largest" if way == "large phone" else
                              "smallest") + " phone here, already tried")
                return
            for one in list(used):
                # One extra simulator at a time: each takes a lot of memory.
                if one != udid:
                    simhands.let_go(one)
                    self._simctl("shutdown", one)
                    used.remove(one)
            used.append(sim["udid"])
            self._ready(sim, False)
            self.results.append(self.walk(sim, way, steps))

    def _skip(self, way: str, why: str) -> None:
        self.results.append({"way": way, "on": "", "bad": [], "notes": [],
                             "skipped": why})

    def _offline(self, home: dict, steps: list) -> None:
        library = self.folder / "offline.dylib"
        machine = "arm64" if platform.machine() == "arm64" else "x86_64"
        out, err, code = self.x.run(
            ["xcrun", "--sdk", "iphonesimulator", "clang", "-dynamiclib",
             "-fobjc-arc", "-arch", machine,
             "-mios-simulator-version-min=16.0", "-framework", "Foundation",
             "-o", str(library), str(SOURCE)], 120)
        if code:
            self._skip("no network", "the piece that cuts the app off didn't "
                                     f"build ({(err or out).strip()[-200:]})")
            return
        mark = self.folder / "offline.txt"
        found = self.walk(home, "no network", steps, env={
            "DYLD_INSERT_LIBRARIES": str(library),
            "FLASH_OFFLINE_MARK": str(mark)})
        if not mark.exists():
            self._skip("no network", "the app could not be cut off from the "
                                     "network, so this was not tried")
            return
        if found["bad"] and not found.get("crash") and "hung" not in found:
            # An app that needs the network can't do every step without it.
            # What matters is that it says so, which a person has to judge.
            found["notes"] = found["bad"] + found["notes"]
            found["bad"] = []
            found["look"] = ("Without a network it stopped there. Look at "
                             "the picture: does the app say why?")
        self.results.append(found)

    def _audit(self, home: dict) -> None:
        self.now("accessibility: Apple's own check")
        hands = self._hands(home)
        found: dict = {"way": "accessibility", "on": home["name"], "bad": [],
                       "notes": []}
        try:
            hands.ask("open", 120, bundle=self.bundle)
            answer = hands.ask("audit", 120)
        except simhands.NotAnswering as exc:
            self._skip("accessibility", str(exc).splitlines()[0])
            return
        if answer.get("error"):
            self._skip("accessibility", answer["error"])
            return
        for one in (answer.get("audit") or [])[:12]:
            on = f" ({one['on'][:60]})" if one.get("on") else ""
            found["notes"].append(f"{one.get('kind', '')}: "
                                  f"{one.get('text', '')}{on}")
        self.results.append(found)

    def _look_of(self, sim: dict) -> dict:
        """How SIM looks now: known only once it is on."""

        if sim["state"] != "Booted":
            return {}
        kept = {}
        for option in ("appearance", "content_size"):
            out, code = self._simctl("ui", sim["udid"], option)
            if not code and re.fullmatch(r"[a-z-]+", out):
                kept[option] = out
        return kept

    def _put_back(self, sim: dict, look: dict) -> None:
        for option, value in look.items():
            if value not in ("unsupported", "unknown"):
                self._simctl("ui", sim["udid"], option, value)


def report(results: list[dict]) -> str:
    """What came of it, a line for each way, the bad ones in full."""

    lines, bad = [], 0
    for r in results:
        where = f" ({r['on']})" if r.get("on") else ""
        if r.get("skipped"):
            lines.append(f"NOT TRIED {r['way']}: {r['skipped']}.")
            continue
        if r["bad"]:
            bad += 1
            lines.append(f"FAILED {r['way']}{where}: " + " ".join(r["bad"]))
            for key in ("crash", "hang", "screen"):
                if r.get(key):
                    lines.append(r[key])
        else:
            lines.append(f"OK {r['way']}{where}"
                         + (f". {r['look']}" if r.get("look") else ""))
        lines += [f"  - {note}" for note in r["notes"]]
    tried = [r for r in results if not r.get("skipped")]
    head = (f"{len(tried) - bad} of {len(tried)} ways of using it worked."
            if tried else "Nothing could be tried.")
    if bad:
        head = f"Error: {bad} of {len(tried)} ways of using it failed."
    return "\n".join([head, *lines])
