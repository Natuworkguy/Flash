"""Xcode, simulators and devices, on a Mac: what the xcode tool does.

Flash builds and tests an app with xcodebuild, runs it in a simulator
(simctl) or on a phone, watch or tablet plugged in or paired over the
network (devicectl, what Xcode's device window uses), and debugs it the
way a developer would: the app's own console output while it runs, the
system log for its process, a screenshot of the simulator, the newest
crash report with the crashed thread first, and a backtrace of every
thread of a running app (lldb) when it hangs.

Every command's output is cut down to what matters: a build's errors and
warnings with their file and line, a test run's failures, a crash's
reason and frames, never thousands of lines of compiler chatter.

It also makes an app from nothing (iosapp.py), uses one in the simulator
as a person would, by the names of things on screen (simhands.py), and
tries it every way people meet it (ioscheck.py).
"""

from __future__ import annotations

import contextlib
import glob
import json
import os
import re
import shutil
import subprocess  # nosec B404 -- Apple's own developer tools, fixed argv
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, Optional

from . import iosapp, ioscheck, simhands

ACTIONS = ("status", "setup", "new", "icon", "schemes", "build", "test",
           "boot", "run", "use", "check", "stop",
           "logs", "screenshot", "crashes", "backtrace", "open_url",
           "appearance", "devices_window", "show", "open_app",
           "install_simulator")

# The apps every iPhone has, by the names people call them: open_app
# opens one by name on a simulator or a device.
APPS = {
    "wallet": "com.apple.Passbook", "apple pay": "com.apple.Passbook",
    "settings": "com.apple.Preferences", "safari": "com.apple.mobilesafari",
    "photos": "com.apple.mobileslideshow", "camera": "com.apple.camera",
    "maps": "com.apple.Maps", "messages": "com.apple.MobileSMS",
    "phone": "com.apple.mobilephone",
    "contacts": "com.apple.MobileAddressBook",
    "mail": "com.apple.mobilemail", "calendar": "com.apple.mobilecal",
    "notes": "com.apple.mobilenotes", "reminders": "com.apple.reminders",
    "files": "com.apple.DocumentsApp", "app store": "com.apple.AppStore",
    "shortcuts": "com.apple.shortcuts", "clock": "com.apple.mobiletimer",
    "weather": "com.apple.weather", "music": "com.apple.Music",
    "health": "com.apple.Health", "fitness": "com.apple.Fitness",
    "find my": "com.apple.findmy", "home": "com.apple.Home",
    "watch": "com.apple.Bridge", "news": "com.apple.news",
    "podcasts": "com.apple.podcasts", "books": "com.apple.iBooks",
    "translate": "com.apple.Translate", "passwords": "com.apple.Passwords",
}

# Apple Watch has its own builds of these, with ids of their own. On a
# real watch the id is read from the watch itself (installed_apps); these
# are the ones seen on one, for when that list can't be had.
WATCH_APPS = {
    "wallet": "com.apple.NanoPassbook", "apple pay": "com.apple.NanoPassbook",
    "compass": "com.apple.NanoCompass.watchkitapp",
}

# What a person calls a kind of device, to find theirs: "my watch". Said
# alone, it means their real one before a simulator of that name.
GENERIC = {"watch", "apple watch", "iphone", "phone", "ipad", "vision pro"}
FAMILIES = (("watch", "watchOS"), ("ipad", "iPadOS"), ("iphone", "iOS"),
            ("phone", "iOS"), ("vision", "xrOS"), ("tv", "tvOS"))


def is_watch(where: dict) -> bool:
    said = " ".join(str(where.get(k, "")) for k in ("platform", "type", "os",
                                                    "runtime", "model",
                                                    "name"))
    return "watch" in said.lower()


# What Flash may show on a device but never does itself: the user's own
# money and identity. It stops at that step and says what the user does.
HANDS_OFF = ("Never pay, add or remove a card, confirm Apple Pay, send money, "
             "or sign in: at that step, stop and tell the user what to do "
             "themselves (for a payment: the side button twice, Face ID or "
             "the passcode, then the top of the phone held near the reader).")


def plain(text: str) -> str:
    """TEXT as a person would type it, to compare names: Apple writes
    "Nathan’s Apple Watch" with a curly apostrophe and a no-break space."""

    text = str(text or "").replace("\u2019", "'").replace("\u2018", "'")
    return " ".join(text.replace("\u00a0", " ").replace("\u202f",
                                                        " ").lower().split())


def installed_listing(text: str) -> list[dict]:
    """devicectl device info apps, as JSON or its table: name and id."""

    try:
        data = json.loads(text)
        apps = (data.get("result") or {}).get("apps") or []
        return [{"name": a.get("name", ""),
                 "id": a.get("bundleIdentifier", "")}
                for a in apps if a.get("bundleIdentifier")]
    except (ValueError, AttributeError):
        pass
    found = []
    for line in text.splitlines():
        parts = re.split(r"\s{2,}", line.strip())
        if len(parts) >= 2 and re.fullmatch(
            r"[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+", parts[1]
        ):
            found.append({"name": parts[0], "id": parts[1]})
    return found


def bundle_for(app: str, watch: bool = False) -> str:
    """The bundle id APP means: a name from APPS (WATCH_APPS for an Apple
    Watch), or a bundle id as is."""

    name = plain(app).removesuffix(" app")
    if watch and name in WATCH_APPS:
        return WATCH_APPS[name]
    if name in APPS:
        return APPS[name]
    if "." in str(app):
        return str(app).strip()
    raise XcodeError(f"No built-in app called {app!r}: give its bundle id. "
                     f"Known: {', '.join(sorted(set(APPS) - {'apple pay'}))}.")


def device_hub() -> str:
    """Where Device Hub is (Xcode 27 and later), or "": the app that shows
    simulators and plugged-in devices, which replaced Simulator."""

    dev = os.environ.get("DEVELOPER_DIR", "") or other_xcode()
    if not dev:
        try:
            dev = subprocess.run(["xcode-select", "-p"],
                                 capture_output=True,  # nosec B603 B607
                                 text=True,
                                 encoding="utf-8", errors="replace",
                                 timeout=10,
                                 check=False).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            dev = ""
    if dev:
        app = (
            Path(dev.removesuffix("/Contents/Developer"))
            / "Contents"
            / "Applications"
            / "DeviceHub.app"
        )
        if app.is_dir():
            return str(app)
    try:
        found = subprocess.run(["mdfind",
                                "kMDItemFSName == 'DeviceHub.app'"],  # nosec B603 B607
                               capture_output=True, text=True,
                               encoding="utf-8", errors="replace",
                               timeout=10,
                               check=False).stdout
    except (OSError, subprocess.SubprocessError):
        found = ""
    return next((ln for ln in found.splitlines() if ln.strip()), "")


# What UI testing says when the simulator was too slow to open the app.
SLOW_OPEN = "Timed out while launching application"
BUILD_SECONDS = 1200
QUICK_SECONDS = 60
DERIVED = Path.home() / ".flash" / "xcode" / "DerivedData"
MAX_ISSUES = 40


class XcodeError(RuntimeError):
    pass


# ----- running Apple's tools -----
# One place runs every command, so tests can stand in for it, and the
# agent's Stop can end a long build (the caller passes its own runner).
Runner = Callable[[list[str], int], tuple[str, str, int]]


TIMED_OUT = 124


def _plain_run(argv: list[str], seconds: int) -> tuple[str, str, int]:
    """Run ARGV for at most SECONDS. Past that it is ended and what it
    printed so far is kept (exit TIMED_OUT): how an app's console is
    watched for a while."""

    proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE,  # nosec B603
                            stderr=subprocess.PIPE, text=True,
                            encoding="utf-8",
                            errors="replace", env=tool_env(),
                            start_new_session=True)
    try:
        out, err = proc.communicate(timeout=seconds)
        return out or "", err or "", proc.returncode
    except subprocess.TimeoutExpired:
        proc.terminate()
        try:
            out, err = proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            out, err = proc.communicate()
        return out or "", err or "", TIMED_OUT


def _selected() -> str:
    """Where this Mac's developer tools are set to, or ""."""

    try:
        done = subprocess.run(["xcode-select", "-p"],
                              capture_output=True,  # nosec B603 B607
                              text=True,
                              encoding="utf-8", errors="replace",
                              timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


_other: dict[str, str] = {}


def other_xcode() -> str:
    """The Xcode to use when it is installed but the Mac is still set to
    the command line tools alone: its developer folder, else "". Setting
    the Mac itself needs a password; pointing Flash's own commands at it
    does not."""

    if sys.platform != "darwin" or os.environ.get("DEVELOPER_DIR"):
        return ""
    if "found" not in _other:
        now = _selected()
        apps = [] if now and "CommandLineTools" not in now \
            else iosapp.xcode_apps()
        said = str(apps[-1] / "Contents" / "Developer") if apps else ""
        if not said:
            return ""
        _other["found"] = said
    return _other["found"]


def tool_env() -> dict:
    """What Apple's tools are run with."""

    other = other_xcode()
    return {**os.environ, **({"DEVELOPER_DIR": other} if other else {})}


def available() -> bool:
    """On a Mac with Xcode (not only the command line tools: xcodebuild
    needs the full Xcode)."""

    if sys.platform != "darwin" or not shutil.which("xcrun"):
        return False
    now = _selected()
    return bool(now and "CommandLineTools" not in now) or bool(other_xcode())


# ----- reading what the tools say -----
ISSUE = re.compile(r"^(?P<file>/[^:\n]+):(?P<line>\d+):(?:(?P<col>\d+):)?\s*"
                   r"(?P<kind>error|warning):\s*(?P<text>.+)$", re.M)
PLAIN_ERROR = re.compile(r"^(?:xcodebuild: )?error:\s*(?P<text>.+)$", re.M)
TEST_FAIL = re.compile(r"^(?P<where>.+?):(?P<line>\d+): error: "
                       r"-?\[?(?P<test>[^\]]+?)\]? : (?P<text>.+)$", re.M)
SWIFT_TEST_FAIL = re.compile(r"^.*Test (?P<test>[^ ]+) .*(?:failed|recorded "
                             r"an issue).*$", re.M)


def issues(log: str) -> dict:
    """A build log's errors and warnings, each once, with file and line;
    and errors xcodebuild gives without a file (a missing scheme, a
    signing problem)."""

    seen, errors, warnings = set(), [], []
    for m in ISSUE.finditer(log):
        key = (m["file"], m["line"], m["text"])
        if key in seen:
            continue
        seen.add(key)
        entry = f"{m['file']}:{m['line']}: {m['text'].strip()}"
        (errors if m["kind"] == "error" else warnings).append(entry)
    for m in PLAIN_ERROR.finditer(log):
        text = m["text"].strip()
        if text not in seen and not any(text in e for e in errors):
            seen.add(text)
            errors.append(text)
    return {"errors": errors[:MAX_ISSUES], "warnings": warnings[:MAX_ISSUES],
            "more_errors": max(0, len(errors) - MAX_ISSUES),
            "more_warnings": max(0, len(warnings) - MAX_ISSUES)}


def test_failures(log: str) -> list[str]:
    out = [f"{m['test'].strip()}: {m['text'].strip()} "
           f"({m['where']}:{m['line']})" for m in TEST_FAIL.finditer(log)]
    out += [m.group(0).strip() for m in SWIFT_TEST_FAIL.finditer(log)]
    return list(dict.fromkeys(out))[:MAX_ISSUES]


# What a line of a build or a test says is going on, in a few words.
_PHASES = (
    (re.compile(r"^(?:SwiftCompile|CompileSwift) .*?/([^/ ]+\.swift)"),
     "Compiling {}"),
    (re.compile(r"^CompileC .*?/([^/ ]+\.(?:mm?|c|cc|cpp))\b"),
     "Compiling {}"),
    (re.compile(r"^(?:SwiftDriver|SwiftEmitModule|CompileSwiftSources)\b"),
     "Compiling"),
    (re.compile(r"^CompileAssetCatalog"), "Making the pictures and icon"),
    (re.compile(r"^(?:Ld|Link\w*) .*?/([^/ ]+)(?: normal|$)"),
     "Putting {} together"),
    (re.compile(r"^CodeSign\b"), "Signing"),
    (re.compile(r"^(?:Resolve Package Graph|Fetching from)"),
     "Getting packages"),
    (re.compile(r"^Test Case '-\[\S+ (\w+)\]' started"), "Testing {}"),
    (re.compile(r"^\W*Test \"?([^\"]+?)\"? started\."), "Testing {}"),
)


def phase(line: str) -> str:
    """What LINE of xcodebuild's output says it is doing, or ""."""

    for pattern, words in _PHASES:
        found = pattern.search(line)
        if found:
            return words.format(*found.groups())
    return ""


def result_summary(text: str) -> dict:
    """xcresulttool get test-results summary: how many ran, passed and
    failed, and each failure in words. {} when it can't be read."""

    try:
        data = json.loads(text)
        total = int(data["totalTestCount"])
    except (ValueError, KeyError, TypeError):
        return {}
    failures = []
    for one in data.get("testFailures") or []:
        said = " ".join(str(one.get("failureText") or "").split())
        failures.append(f"{one.get('targetName', '')} "
                        f"{one.get('testName', '')}: {said}".strip())
    bad, skipped = data.get("failedTests") or 0, data.get("skippedTests") or 0
    return {"tests": f"{total} run, {bad} failed"
                     + (f", {skipped} skipped" if skipped else ""),
            "count": total, "failures": failures[:MAX_ISSUES]}


def simulators(listing: str) -> list[dict]:
    """simctl list devices available -j, flattened: name, udid, state,
    and the runtime ("iOS 26.0")."""

    data = json.loads(listing or "{}")
    out = []
    for runtime, devs in (data.get("devices") or {}).items():
        label = (
            runtime.rsplit(".", 1)[-1].replace("-", " ", 1).replace("-", ".")
        )
        for d in devs:
            if d.get("isAvailable", True):
                out.append({"name": d.get("name", ""),
                            "udid": d.get("udid", ""),
                            "state": d.get("state", ""), "runtime": label})
    return out


def devices(listing: str) -> list[dict]:
    """devicectl list devices --json-output, flattened: name, id, model,
    OS, and how it is connected."""

    data = json.loads(listing or "{}")
    out = []
    for d in ((data.get("result") or {}).get("devices") or []):
        props, hw = (d.get("deviceProperties") or {},
                     d.get("hardwareProperties") or {})
        conn = d.get("connectionProperties") or {}
        out.append({"name": props.get("name", ""),
                    "id": d.get("identifier", ""),
                    "model": hw.get("marketingName") or hw.get("productType",
                                                               ""),
                    "os": f"{hw.get('platform', '')} "
                          f"{props.get('osVersionNumber', '')}".strip(),
                    "platform": hw.get("platform", ""),
                    "type": hw.get("deviceType", ""),
                    "connected": conn.get("tunnelState",
                                          "") or conn.get("transportType",
                                                          "")})
    return out


def crash_summary(text: str) -> str:
    """A crash report (.ips: a JSON header line, then JSON) cut to what
    finds the bug: the app, the exception and its reason, and the
    crashed thread's frames."""

    lines = text.split("\n", 1)
    try:
        head = json.loads(lines[0])
        body = json.loads(lines[1]) if len(lines) > 1 else {}
    except (ValueError, IndexError):
        return text[:3000]
    exc = body.get("exception") or {}
    out = [f"{head.get('app_name') or body.get('procName', '?')} "
           f"{head.get('app_version', '')} "
           f"crashed {head.get('timestamp', '')}",
           f"Exception: {exc.get('type', '')} {exc.get('signal', '')} "
           f"{exc.get('subtype', '')}".strip()]
    term = body.get("termination") or {}
    if term.get("indicator"):
        out.append(f"Termination: {term['indicator']}")
    for k in ("asi", "lastExceptionBacktrace"):
        if k == "asi" and body.get("asi"):
            for who, msgs in body["asi"].items():
                out.append(f"{who}: " + " ".join(msgs)[:600])
    images = body.get("usedImages") or []
    threads = body.get("threads") or []
    crashed = next((t for t in threads if t.get("triggered")),
                   threads[0] if threads else None)
    if crashed:
        out.append(
            f"Crashed thread {threads.index(crashed)}"
            + (f" ({crashed['name']})" if crashed.get("name") else "")
            + ":"
        )
        for i, f in enumerate((crashed.get("frames") or [])[:25]):
            img = (
                images[f["imageIndex"]]
                if 0 <= f.get("imageIndex", -1) < len(images)
                else {}
            )
            where = f.get("symbol") or f"+{f.get('imageOffset', 0)}"
            src = (
                f" ({Path(f['sourceFile']).name}:{f.get('sourceLine', '')})"
                if f.get("sourceFile")
                else ""
            )
            out.append(f"  {i:2} {img.get('name', '?')}  {where}{src}")
    return "\n".join(out)


# ----- the tool -----
class Xcode:
    def __init__(self, run: Optional[Runner] = None):
        self.run = run or _plain_run

    def _out(self, argv: list[str], seconds: int = QUICK_SECONDS) -> str:
        out, err, code = self.run(argv, seconds)
        if code:
            said = (err or out).strip()[-1500:]
            meant = "".join(f"\nWhat that means: {hint}"
                            for hint in iosapp.hints(said))
            raise XcodeError(said + meant
                             or f"{argv[1] if len(argv) > 1 else argv[0]} "
                                f"failed ({code})")
        return out

    # what there is
    def sims(self) -> list[dict]:
        return simulators(self._out(["xcrun", "simctl", "list", "devices",
                                     "available", "-j"]))

    def phones(self) -> list[dict]:
        with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as f:
            path = f.name
        try:
            self.run(["xcrun", "devicectl", "list", "devices", "--json-output",
                      path, "--quiet"], QUICK_SECONDS)
            return devices(Path(path).read_text(encoding="utf-8")
                           if os.path.exists(path) else "{}")
        except (OSError, ValueError, subprocess.TimeoutExpired):
            return []
        finally:
            with contextlib.suppress(OSError):
                os.unlink(path)

    def target(self, name: str = "") -> dict:
        """The simulator or device NAME means (a name, a UDID or id, or
        part of a name); with none, the booted simulator, else the newest
        iPhone one."""

        sims, want = self.sims(), plain(name)
        if want:
            phones = self.phones()
            for d in phones:
                if want == d["id"].lower() or want in plain(d["name"]):
                    return {"kind": "device", **d}
            bare = re.sub(r"^(?:my|the)\s+", "", want)
            hits = [
                s
                for s in sims
                if want in (s["udid"].lower(), plain(s["name"]))
            ] or [s for s in sims if want in plain(s["name"])]
            if not hits or bare in GENERIC:
                mine = self._own(phones, want)
                if mine:
                    return mine
            if not hits:
                raise XcodeError(f"No simulator or device called {name!r}. "
                                 "Ask for status to see them.")
            hits.sort(key=lambda s: (s["state"] != "Booted", s["runtime"]),
                      reverse=False)
            return {"kind": "simulator", **hits[0]}
        booted = [s for s in sims if s["state"] == "Booted"]
        if booted:
            return {"kind": "simulator", **booted[0]}
        phone = ioscheck.usual(sims)
        if phone is None:
            raise XcodeError("No iPhone simulator is installed. Action setup "
                             "says what is missing and how to get it.")
        return {"kind": "simulator", **phone}

    @staticmethod
    def _own(phones: list[dict], want: str) -> Optional[dict]:
        """The user's own device of the kind WANT names ("my apple watch",
        "my phone"), a connected one first, or None."""

        for word, platform in FAMILIES:
            if word not in want:
                continue
            mine = [
                d
                for d in phones
                if platform.lower()
                in (d.get("platform") or d.get("os", "")).lower()
                or (word == "watch" and is_watch(d))
            ]
            if word in ("iphone", "phone"):
                mine = [d for d in mine if not is_watch(d)
                        and "ipad" not in d.get("model", "").lower()]
            mine.sort(
                key=lambda d: (
                    d.get("connected")
                    not in ("connected", "wired", "localNetwork")
                )
            )
            return {"kind": "device", **mine[0]} if mine else None
        return None

    def status(self) -> str:
        path = self._out(["xcode-select", "-p"]).strip()
        version = " ".join(self._out(["xcodebuild", "-version"]).split())
        sims = self.sims()
        booted = [s for s in sims if s["state"] == "Booted"]
        lines = [
            f"{version} at {path}",
            "Booted simulators: "
            + (
                ", ".join(
                    f"{s['name']} ({s['runtime']}, {s['udid']})"
                    for s in booted
                )
                or "none"
            ),
        ]
        names = sorted({f"{s['name']} ({s['runtime']})" for s in sims})
        lines.append(
            f"Simulators ({len(sims)}): "
            + ", ".join(names[:30])
            + (" ..." if len(names) > 30 else "")
        )
        ph = self.phones()
        lines.append(
            "Devices: "
            + (
                ", ".join(
                    f"{d['name']} ({d['model']}, {d['os']}, {d['connected'] or 'not connected'}, id {d['id']})"  # noqa: E501
                    for d in ph
                )
                or "none paired"
            )
        )
        return "\n".join(lines)

    # the project
    @staticmethod
    def _project_args(project: str) -> list[str]:
        p = Path(project).expanduser()
        if p.is_dir() and p.suffix not in (".xcodeproj", ".xcworkspace"):
            found = (sorted(p.glob("*.xcworkspace"))
                     or sorted(p.glob("*.xcodeproj")))
            if not found:
                if (p / "Package.swift").exists():
                    # a Swift package: xcodebuild runs in its folder
                    return []
                raise XcodeError("No .xcodeproj, .xcworkspace or "
                                 f"Package.swift in {p}.")
            p = found[0]
        if p.suffix == ".xcworkspace":
            return ["-workspace", str(p)]
        if p.suffix == ".xcodeproj":
            return ["-project", str(p)]
        raise XcodeError(f"{project} is not an Xcode project, workspace or "
                         "folder holding one.")

    def schemes(self, project: str) -> str:
        data = json.loads(self._out(["xcodebuild", "-list", "-json",
                                     *self._project_args(project)],
                                    120) or "{}")
        info = data.get("workspace") or data.get("project") or {}
        return (f"Schemes: {', '.join(info.get('schemes') or []) or 'none'}\n"
                f"Targets: {', '.join(info.get('targets') or []) or '-'}\n"
                "Configurations: "
                f"{', '.join(info.get('configurations') or []) or '-'}")

    def _destination(self, where: dict) -> str:
        if where["kind"] == "device":
            return f"id={where['id']}"
        os_name = (where.get("runtime") or "iOS").split()[0]
        os_name = {"xrOS": "visionOS"}.get(os_name, os_name)
        return f"platform={os_name} Simulator,id={where['udid']}"

    @staticmethod
    def home_of(project: str) -> Path:
        """The folder PROJECT is in."""

        p = Path(project).expanduser()
        return p.parent if p.suffix in (".xcodeproj", ".xcworkspace") else p

    def signing(self, project: str, where: dict) -> tuple[list, str]:
        """For a real device: what to add to the build so it is signed,
        and what the user should know before it is."""

        if where["kind"] != "device":
            return [], ""
        home, signs = self.home_of(project), iosapp.team()
        args = ["-allowProvisioningUpdates"]
        if signs and not iosapp.has_team(home):
            args.append(f"DEVELOPMENT_TEAM={signs['id']}")
        return args, iosapp.phone_notes(home, signs)

    def version(self) -> str:
        return " ".join(self._out(["xcodebuild", "-version"]).split())

    def summary(self, bundle: Path) -> dict:
        """What a test run's own record says."""

        out, _err, code = self.run(
            ["xcrun", "xcresulttool", "get", "test-results", "summary",
             "--path", str(bundle), "--compact"], 120)
        return {} if code else result_summary(out)

    def build(self, project: str, scheme: str, where: dict,
              configuration: str = "Debug", test: bool = False) -> dict:
        args = ["xcodebuild", *self._project_args(project), "-scheme", scheme,
                "-configuration", configuration,
                "-destination", self._destination(where), "-derivedDataPath",
                str(DERIVED / scheme),
                "test" if test else "build"]
        kept = DERIVED / scheme / f"tests-{int(time.time() * 1000)}.xcresult"
        if test:
            for old in kept.parent.glob("tests-*.xcresult"):
                shutil.rmtree(old, ignore_errors=True)
            args[-1:-1] = ["-resultBundlePath", str(kept),
                           "-parallel-testing-enabled", "NO",
                           "-collect-test-diagnostics", "never"]
            # Its UI tests need the simulator to themselves.
            simhands.let_go(where.get("udid", ""))
            # And up before they start: an app opened while the simulator
            # is still waking fails its test for nothing it did.
            if where["kind"] == "simulator":
                self.boot(where, show=False)
        signs, notes = self.signing(project, where)
        args += signs
        started = time.time()
        out, err, code = self.run(args, BUILD_SECONDS)
        log = out + "\n" + err
        if test and code and SLOW_OPEN in log:
            # The Mac was too busy to open it in time: tried once more.
            shutil.rmtree(kept, ignore_errors=True)
            out, err, code = self.run(args, BUILD_SECONDS)
            log = out + "\n" + err
        found = issues(log)
        result = {"ok": code == 0, "seconds": round(time.time() - started),
                  **found}
        if test:
            result["failures"] = test_failures(log)
            m = re.search(r"Executed (\d+) tests?, with (\d+) failures?", log)
            if m:
                result["tests"] = f"{m[1]} run, {m[2]} failed"
            told = self.summary(kept)
            if told.get("count"):
                result["tests"] = told["tests"]
                # The log's own lines have the file and line: kept when
                # they name as many.
                if len(told["failures"]) > len(result["failures"]):
                    result["failures"] = told["failures"]
            # A failed test is not a line of code that won't build.
            lines = {re.sub(r"\W+", "", f) for f in result["failures"]}
            result["errors"] = [
                e for e in result["errors"]
                if not any(re.sub(r"\W+", "", e.split(": ", 1)[-1])[:60] in f
                           for f in lines)]
        if code == 0 and not test:
            result["app"] = self.app_path(project, scheme, where,
                                          configuration)
        if code and not found["errors"] and not result.get("failures"):
            result["tail"] = "\n".join(log.strip().splitlines()[-25:])
        if code:
            result["hints"] = iosapp.hints(log)
        if notes:
            result["notes"] = notes
        return result

    def app_path(self, project: str, scheme: str, where: dict,
                 configuration: str = "Debug") -> str:
        sdk = "iphoneos" if where["kind"] == "device" else "iphonesimulator"
        hits = glob.glob(
            str(
                DERIVED
                / scheme
                / "Build"
                / "Products"
                / f"{configuration}-{sdk}"
                / "*.app"
            )
        )
        if not hits:
            hits = glob.glob(
                str(
                    DERIVED
                    / scheme
                    / "Build"
                    / "Products"
                    / f"{configuration}-*"
                    / "*.app"
                )
            )
        return max(hits, key=os.path.getmtime) if hits else ""

    @staticmethod
    def bundle_id(app: str) -> str:
        plist = Path(app) / "Info.plist"
        if not plist.exists():
            return ""
        import plistlib
        with plist.open("rb") as f:
            return plistlib.load(f).get("CFBundleIdentifier", "")

    # the simulator
    def boot(self, where: dict, show: bool = True) -> str:
        if where["kind"] != "simulator":
            return f"{where['name']} is a device: nothing to boot."
        if where["state"] != "Booted":
            out, err, code = self.run(["xcrun", "simctl", "boot",
                                       where["udid"]], 180)
            if code and "current state: Booted" not in err:
                raise XcodeError(err.strip()[-800:])
            self.run(["xcrun", "simctl", "bootstatus", where["udid"], "-b"],
                     300)
            where["state"] = "Booted"
        shown = self.show(where) if show else ""
        return f"{where['name']} ({where['runtime']}) is booted. {shown}"

    def install(self, where: dict, app: str) -> None:
        if where["kind"] == "simulator":
            self._out(["xcrun", "simctl", "install", where["udid"], app],
                      300)
        else:
            self._out(["xcrun", "devicectl", "device", "install", "app",
                       "--device", where["id"], app], 600)

    def install_and_launch(self, where: dict, app: str, bundle: str,
                           console_seconds: int = 0,
                           args: Optional[list] = None) -> str:
        args = [str(a) for a in (args or [])]
        if where["kind"] == "simulator":
            self.boot(where)
            if app:
                self.install(where, app)
            if console_seconds:
                # the app's own stdout and stderr (print, NSLog) for a while,
                # then it keeps running
                out, err, _ = self.run(["xcrun", "simctl", "launch",
                                        "--console-pty",
                                        "--terminate-running-process",
                                        where["udid"], bundle, *args],
                                       console_seconds)
                return (out + err).strip()
            return self._out(["xcrun", "simctl", "launch",
                              "--terminate-running-process", where["udid"],
                              bundle, *args]).strip()
        if app:
            self.install(where, app)
        cmd = ["xcrun", "devicectl", "device", "process", "launch", "--device",
               where["id"], "--terminate-existing"]
        if console_seconds:
            out, err, _ = self.run(cmd + ["--console", bundle, *args],
                                   console_seconds)
            return (out + err).strip()
        return self._out(cmd + [bundle, *args], 120).strip()

    def stop(self, where: dict, bundle: str) -> str:
        if where["kind"] == "simulator":
            self.run(["xcrun", "simctl", "terminate", where["udid"], bundle],
                     QUICK_SECONDS)
            return f"Stopped {bundle} on {where['name']}."
        out = self._out(["xcrun", "devicectl", "device", "info", "processes",
                         "--device", where["id"]], QUICK_SECONDS)
        pid = next((ln.split()[0] for ln in out.splitlines()
                    if bundle.split(".")[-1].lower() in ln.lower()
                    and ln.split()[:1] and ln.split()[0].isdigit()), "")
        if not pid:
            return f"{bundle} is not running on {where['name']}."
        self._out(["xcrun", "devicectl", "device", "process", "terminate",
                   "--device", where["id"], "--pid", pid])
        return f"Stopped {bundle} on {where['name']}."

    def logs(self, where: dict, process: str, minutes: float = 2,
             contains: str = "") -> str:
        if where["kind"] != "simulator":
            raise XcodeError("The system log is read from simulators; on a "
                             "device, run the app with console_seconds to see "
                             "its output.")
        pred = f'process == "{process}"' + (
            f' AND eventMessage CONTAINS[c] "{contains}"' if contains else ""
        )
        out = self._out(["xcrun", "simctl", "spawn", where["udid"], "log",
                         "show", "--style", "compact",
                         "--last", f"{max(1, int(minutes * 60))}s",
                         "--predicate", pred], 120)
        lines = [ln for ln in out.splitlines() if ln.strip()
                 and not ln.startswith("Timestamp")]
        return "\n".join(lines[-200:]) or (f"Nothing logged by {process} in "
                                           f"the last {minutes:g} min.")

    def show(self, where: dict) -> str:
        """WHERE on the Mac's screen, to watch and work: in Device Hub,
        else (an older Xcode) Simulator or Xcode's device window."""

        ident = where.get("udid") or where.get("id", "")
        hub = self.hub()
        if hub:
            self.run(["open", hub], QUICK_SECONDS)
            self.run(["open", f"devices://device/open?id={ident}"],
                     QUICK_SECONDS)
            return f"{where['name']} is showing in Device Hub."
        if where["kind"] == "simulator":
            self.run(["open", "-a", "Simulator", "--args",
                      "-CurrentDeviceUDID", ident], QUICK_SECONDS)
            return f"{where['name']} is showing in Simulator."
        self.devices_window()
        return f"{where['name']} is in Xcode's device window."

    hub = staticmethod(device_hub)

    def installed_apps(self, where: dict) -> list[dict]:
        """Every app on a real device, Apple's own too: name and id."""

        with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as f:
            path = f.name
        try:
            out, _err, code = self.run(["xcrun", "devicectl", "device", "info",
                                        "apps", "--device", where["id"],
                                        "--include-all-apps", "--json-output",
                                        path, "--quiet"], 120)
            text = (Path(path).read_text(encoding="utf-8")
                    if os.path.exists(path) and os.path.getsize(path) else out)
            return installed_listing(text) if code == 0 or text else []
        except (OSError, ValueError):
            return []
        finally:
            with contextlib.suppress(OSError):
                os.unlink(path)

    def app_id(self, where: dict, app: str) -> str:
        """The id of the app APP names on WHERE. On a real device, from its
        own list of apps, so a watch's own builds are found by name."""

        if re.fullmatch(r"[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+",
                        str(app).strip()):
            return str(app).strip()
        if where["kind"] == "device":
            apps = self.installed_apps(where)
            want = plain(app).removesuffix(" app")
            for match in (lambda a: plain(a["name"]) == want,
                          lambda a: want in plain(a["name"])):
                hit = next((a for a in apps if match(a)), None)
                if hit:
                    return hit["id"]
            if apps and want not in APPS and want not in WATCH_APPS:
                raise XcodeError(
                    f"{where['name']} has no app called {app!r}. Its apps include: "  # noqa: E501
                    + ", ".join(
                        sorted({a["name"] for a in apps if a["name"]})[:40]
                    )
                    + "."
                )
        return bundle_for(app, watch=is_watch(where))

    def open_app(self, where: dict, app: str) -> str:
        """A built-in app (or any installed one, by bundle id) opened on
        WHERE, as it is, without closing it first."""

        bundle = self.app_id(where, app)
        if where["kind"] == "simulator":
            self.boot(where)
            self._out(["xcrun", "simctl", "launch", where["udid"], bundle])
        else:
            self._out(["xcrun", "devicectl", "device", "process", "launch",
                       "--device", where["id"], bundle], 120)
            self.show(where)
        return f"Opened {app} ({bundle}) on {where['name']}."

    def _window_box(self) -> str:
        """Where Device Hub's front window is on screen, as screencapture's
        -R takes it, or "" when it has none."""

        out, _err, code = self.run(["osascript", "-e",
                                    'tell application "System Events" to tell '
                                    '(first process whose name is '
                                    '"DeviceHub") to get {position, size} of '
                                    'front window'], QUICK_SECONDS)
        nums = re.findall(r"-?\d+", out)
        return ",".join(nums[:4]) if code == 0 and len(nums) >= 4 else ""

    def screenshot(self, where: dict, path: str) -> str:
        if where["kind"] == "simulator":
            self._out(["xcrun", "simctl", "io", where["udid"], "screenshot",
                       path], QUICK_SECONDS)
            return path
        # A device: its screen as Device Hub shows it.
        if not self.hub():
            raise XcodeError("A device's screen is seen through Device Hub "
                             "(Xcode 27 or later); "
                             "with this Xcode, screenshots are of simulators.")
        self.show(where)
        time.sleep(1.0)
        box = self._window_box()
        if not box:
            raise XcodeError("Device Hub has no window to see: give Flash "
                             "Screen Recording and "
                             "Accessibility in System Settings, Privacy and "
                             "Security.")
        self._out(["screencapture", "-x", "-R", box, path], QUICK_SECONDS)
        return path

    def open_url(self, where: dict, url: str) -> str:
        if where["kind"] != "simulator":
            raise XcodeError("Links are opened in simulators.")
        self._out(["xcrun", "simctl", "openurl", where["udid"], url])
        return f"Opened {url} in {where['name']}."

    def appearance(self, where: dict, mode: str) -> str:
        if mode not in ("light", "dark"):
            raise XcodeError("appearance is light or dark.")
        self._out(["xcrun", "simctl", "ui", where["udid"], "appearance", mode])
        return f"{where['name']} is in {mode} mode."

    @staticmethod
    def crash_files(process: str = "") -> list[Path]:
        roots = [Path.home() / "Library/Logs/DiagnosticReports",
                 Path("/Library/Logs/DiagnosticReports")]
        found: list[Path] = []
        for root in roots:
            found += [p for p in root.glob("*.ips") if not process
                      or p.name.lower().startswith(process.lower())]
        return found

    # using it as a person would
    def hands_step(self, where: dict, hands: Any, bundle: str, do: str,
                   what: dict, shot: str = "",
                   env: Optional[dict] = None) -> dict:
        """One step in the simulator, whoever does it: Flash's hands, or
        simctl for a link."""

        more = {"shot": shot} if shot else {}
        where_is = str(what.get("what") or "")
        if do == "open_url":
            self.open_url(where, what["url"])
            time.sleep(1.0)
            return hands.ask("look", **more)
        if do == "relaunch":
            return hands.ask("open", 120, bundle=bundle, env=env or {},
                             **more)
        seconds = simhands.STEP_SECONDS + float(what.get("seconds") or 0)
        said = hands.ask(do, seconds, **what, **more)
        if do == "tap" and str(said.get("error", "")).startswith(
                "Nothing on screen") and not where_is.startswith("#"):
            # A long list only has what is near the screen.
            said["error"] += (" If it is further down, scroll_to it first.")
        return said

    def use(self, where: dict, bundle: str, steps: list, shots: Path,
            saw: Callable[[str, str], None],
            now: Callable[[str], None] = lambda text: None) -> dict:
        """Take STEPS in the app BUNDLE on WHERE, looking after each, and
        stop at the first that can't be done. {"done", "error", "answer",
        "shot"}. SAW gets each picture with its step in words."""

        if where["kind"] != "simulator" or not (
                where.get("runtime") or "iOS").startswith("iOS"):
            raise XcodeError(
                "Using an app by itself works on iPhone and iPad simulators. "
                "On a real device or a watch, show it and use the computer "
                "tool on its screen.")
        planned = [simhands.asked(step) for step in steps]
        self.boot(where, show=False)
        self.run(["xcrun", "simctl", "spawn", where["udid"], "defaults",
                  "write", "com.apple.keyboard.preferences",
                  "DidShowContinuousPathIntroduction", "-bool", "YES"],
                 QUICK_SECONDS)
        now("Getting ready to use the simulator")
        hands = simhands.hands(where["udid"], self.run, self.version())
        done: list[str] = []
        shot = shots / f"step-{int(time.time() * 1000)}.png"
        now("Looking at the app")
        answer = hands.ask("open", 120, bundle=bundle, fresh=False,
                           shot=str(shot))
        told = {"done": done, "error": answer.get("error", ""),
                "answer": answer, "shot": str(shot)}
        if not planned:
            saw(str(shot), "Look")
        for n, (do, what, words) in enumerate(planned):
            if told["error"]:
                break
            now(words)
            shot = shots / f"step-{int(time.time() * 1000)}-{n}.png"
            answer = self.hands_step(where, hands, bundle, do, what,
                                     str(shot))
            told.update(answer=answer, shot=str(shot))
            if shot.exists():
                saw(str(shot), words)
            if answer.get("error") or answer.get("state") == "not running":
                told["error"] = answer.get("error") or (
                    "the app closed by itself")
                told["at"] = words
                break
            done.append(words + (f" (it now reads {answer['reads']!r})"
                                 if answer.get("reads") else ""))
        return told

    @classmethod
    def crashes(cls, process: str = "", newest: int = 1) -> str:
        found = cls.crash_files(process)
        if not found:
            return "No crash reports" + (f" for {process}" if process
                                         else "") + "."
        found.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        return "\n\n".join(
            f"{p}\n" + crash_summary(
                p.read_text(encoding="utf-8", errors="replace"))
            for p in found[: max(1, newest)]
        )

    def backtrace(self, process: str) -> str:
        """Every thread's stack of a running app (a hang, a deadlock), by
        attaching lldb for a moment and letting it go."""

        out, err, code = self.run(["xcrun", "lldb", "--batch", "-o",
                                   f"process attach --name {process}",
                                   "-o", "thread backtrace all", "-o",
                                   "process detach"], 120)
        text = (out + err).strip()
        if code and "error:" in text:
            raise XcodeError(text[-1200:])
        keep = [ln for ln in text.splitlines()
                if ln.lstrip().startswith(("* thread", "thread #", "frame #",
                                           "  * thread"))]
        return "\n".join(keep[:300]) or text[-3000:]

    def devices_window(self) -> str:
        self.run(["open", "-a", "Xcode"], QUICK_SECONDS)
        self.run(["osascript", "-e",
                  'tell application "System Events" to keystroke "2" using '
                  '{command down, shift down}'], QUICK_SECONDS)
        return ("Opened Xcode's device window (Window > Devices and "
                "Simulators).")


def describe(result: dict) -> str:
    """A build or test result, said briefly."""

    out = [("Built" if result.get("ok")
            else "Error: Build failed") + f" in {result.get('seconds', 0)} s."]
    if result.get("tests"):
        out[0] = (
            f"Tests: {result['tests']}."
            if result.get("ok")
            else f"Error: Tests failed: {result['tests']}."
        )
    if result.get("errors"):
        out.append(
            "Errors:\n"
            + "\n".join(f"  {e}" for e in result["errors"])
            + (
                f"\n  ...and {result['more_errors']} more"
                if result.get("more_errors")
                else ""
            )
        )
    if result.get("failures"):
        out.append(
            "Failing tests:\n"
            + "\n".join(f"  {e}" for e in result["failures"])
        )
    if result.get("warnings"):
        out.append(f"{len(result['warnings'])} warning(s), first: "
                   f"{result['warnings'][0]}")
    out += [f"What that means: {hint}" for hint in result.get("hints") or []]
    if result.get("notes"):
        out.append("Tell the user, before it goes on their device: "
                   + result["notes"])
    if result.get("app"):
        out.append(f"App: {result['app']} (built, not opened yet: run it "
                   "and use it before saying it works)")
    if result.get("tail"):
        out.append("Last lines:\n" + result["tail"])
    return "\n".join(out)
