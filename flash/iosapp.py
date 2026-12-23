"""New Apple apps from nothing, and what a Mac needs to make them.

- A project that builds the first time (new_project): a SwiftUI app with
  an icon, unit tests and UI tests. Its folders are read by Xcode as they
  are, so a new Swift file is in the app the moment it is written, and
  what else an app sets (its name, bundle id, version, permissions) is a
  few lines of plain text in App.xcconfig. No project file to edit.
- What is missing (missing): Xcode, its first start, a simulator, disk
  space, each with the one step that fixes it. Nothing here installs
  anything: the xcode tool asks the user first, every time.
- Signing (teams, phone_notes): whose team signs an app for a real
  device, and what a free Apple account can't do, said before the build
  and not after it fails.
"""

from __future__ import annotations

import hashlib
import json
import os
import plistlib
import re
import shutil
import struct
import subprocess  # nosec B404 -- Apple's own tools, fixed argv
import zlib
from pathlib import Path
from typing import Any, Optional

# The start of every new app's bundle id, like com.example (the app's own
# name goes after it), and the team that signs. Both are settings.
PREFIX_SETTING = "APPLE_BUNDLE_PREFIX"
TEAM_SETTING = "APPLE_TEAM_ID"

# The oldest iPhones a new app runs on: SwiftUI's present shape
# (@Observable, SwiftData) and Apple's accessibility check start here.
MIN_IOS = "17.0"

GB = 1024 ** 3
# Room to build at all, and to add a simulator's system (Apple's download
# is several GB, and is unpacked beside itself).
BUILD_GB = 5
SIMULATOR_GB = 25


class AppError(RuntimeError):
    pass


# ----- names -----
def type_name(name: str) -> str:
    """NAME as Swift names an app: "water log" is WaterLog."""

    words = re.findall(r"[A-Za-z0-9]+", str(name or ""))
    made = "".join(w[:1].upper() + w[1:] for w in words)
    if not made:
        raise AppError("Give the app a name with letters in it.")
    return made if made[0].isalpha() else f"App{made}"


def xcode_prefs() -> dict:
    """What Xcode itself remembers (its last organization, its teams), or
    {} when there is nothing."""

    try:
        done = subprocess.run(["defaults", "export", "com.apple.dt.Xcode",
                               "-"], capture_output=True,  # nosec B603 B607
                              timeout=15, check=False)
        kept = plistlib.loads(done.stdout) if done.returncode == 0 else {}
    except (OSError, subprocess.SubprocessError, ValueError,
            plistlib.InvalidFileException):
        return {}
    return kept if isinstance(kept, dict) else {}


def fit_prefix(text: str) -> str:
    """TEXT as the start of a bundle id, or an AppError saying why not.
    "com.me.{app}" is taken as "com.me"."""

    said = re.sub(r"\.?\{app\}.*$", "", str(text or "").strip()).strip(".")
    if not said:
        return ""
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9-]*(?:\.[A-Za-z0-9-]+)+", said):
        raise AppError(f"{text!r} can't start a bundle id: use letters, "
                       "numbers and dashes with dots between, like "
                       "com.yourname.")
    return said


def bundle_prefix(prefs: Optional[dict] = None) -> str:
    """What new apps' bundle ids start with: the user's setting, else what
    they last gave Xcode, else com. and their name on this Mac."""

    try:
        said = fit_prefix(os.environ.get(PREFIX_SETTING, ""))
    except AppError:
        said = ""
    if said:
        return said
    prefs = xcode_prefs() if prefs is None else prefs
    options = prefs.get("IDETemplateOptions") or {}
    for key in ("bundleIdentifierPrefix", "organizationIdentifier"):
        try:
            said = fit_prefix(options.get(key, "")) if isinstance(
                options, dict) else ""
        except AppError:
            said = ""
        if said:
            return said
    who = re.sub(r"[^a-z0-9]", "", Path.home().name.lower()) or "me"
    return f"com.{who if who[0].isalpha() else 'me' + who}"


def bundle_id(name: str, prefix: str = "") -> str:
    return f"{prefix or bundle_prefix()}.{type_name(name).lower()}"


# ----- signing -----
def teams(prefs: Optional[dict] = None) -> list[dict]:
    """The teams Xcode is signed in to: id, name, and whether it is a free
    account's own ("Personal Team")."""

    prefs = xcode_prefs() if prefs is None else prefs
    found: dict[str, dict] = {}
    for key in ("IDEProvisioningTeamByIdentifier", "IDEProvisioningTeams"):
        kept = prefs.get(key)
        for group in (kept.values() if isinstance(kept, dict) else []):
            for team in group if isinstance(group, list) else [group]:
                if not isinstance(team, dict) or not team.get("teamID"):
                    continue
                free = bool(team.get("isFreeProvisioningTeam")) or \
                    "personal" in str(team.get("teamType", "")).lower()
                found.setdefault(str(team["teamID"]), {
                    "id": str(team["teamID"]),
                    "name": str(team.get("teamName") or ""), "free": free})
    # A paid team first: it can do everything a free one can.
    return sorted(found.values(), key=lambda t: (t["free"], t["name"]))


def team(prefs: Optional[dict] = None) -> Optional[dict]:
    """The team that signs: the user's setting, else the one Xcode has."""

    known = teams(prefs)
    want = os.environ.get(TEAM_SETTING, "").strip()
    if want:
        return next((t for t in known if t["id"] == want),
                    {"id": want, "name": "", "free": False})
    return known[0] if known else None


# What a free Apple account can't sign for, by the entitlement that asks
# for it (Apple's "Supported capabilities (iOS)" table, the Apple
# Developer column). App groups, HealthKit, HomeKit, background modes and
# keychain sharing do work with a free account.
PAID_ONLY = {
    "aps-environment": "push notifications",
    "com.apple.developer.usernotifications": "special notifications",
    "com.apple.developer.icloud": "iCloud",
    "com.apple.developer.ubiquity": "iCloud",
    "com.apple.developer.carplay": "CarPlay",
    "com.apple.developer.siri": "SiriKit",
    "com.apple.developer.applesignin": "Sign in with Apple",
    "com.apple.developer.associated-domains": "links that open the app",
    "com.apple.developer.in-app-payments": "Apple Pay",
    "com.apple.developer.pass-type-identifiers": "Wallet passes",
    "com.apple.developer.nfc": "NFC",
    "com.apple.developer.networking": "VPN, hotspot and network extensions",
    "com.apple.developer.weatherkit": "WeatherKit",
    "com.apple.developer.game-center": "Game Center",
    "com.apple.developer.family-controls": "Screen Time controls",
    "com.apple.developer.group-session": "SharePlay",
}

FREE_NOTE = (
    "This is a free Apple account, so the app opens for 7 days, then has to "
    "be installed again from this Mac. At most 3 such apps fit on a phone at "
    "once, and push notifications, iCloud, CarPlay, SiriKit, Apple Pay, Sign "
    "in with Apple, NFC and WeatherKit need a paid account.")

NO_TEAM = (
    "Xcode isn't signed in to an Apple account, so nothing can go on a real "
    "phone yet. In Xcode, open Settings, Accounts, press + and sign in with "
    "an Apple Account (a free one works). The simulator needs no account.")

FIRST_PHONE = (
    "The first time, the phone needs Developer Mode on (Settings, Privacy & "
    "Security, Developer Mode) and, with a free account, your trust "
    "(Settings, General, VPN & Device Management).")


def paid_things(folder: Path) -> list[str]:
    """What the project in FOLDER asks for that a free account can't sign."""

    asked: list[str] = []
    for path in sorted(folder.rglob("*.entitlements"))[:40]:
        try:
            keys = plistlib.loads(path.read_bytes())
        except (OSError, ValueError, plistlib.InvalidFileException):
            continue
        for key in keys if isinstance(keys, dict) else []:
            for start, name in PAID_ONLY.items():
                if key.startswith(start) and name not in asked:
                    asked.append(name)
    return asked


def has_team(folder: Path) -> bool:
    """Whether the project already says which team signs it."""

    for pattern in ("*.xcodeproj/project.pbxproj", "*.xcconfig",
                    "*/*.xcconfig"):
        for path in sorted(folder.glob(pattern))[:20]:
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if re.search(r"^\s*DEVELOPMENT_TEAM(?:\[[^\]]*\])?\s*=\s*"
                         r"\"?[A-Z0-9]{6,}", text, re.M):
                return True
    return False


def phone_notes(folder: Path, signs: Optional[dict]) -> str:
    """What to know before FOLDER's app goes on a real device, "" when
    there is nothing to say."""

    if signs is None:
        return NO_TEAM
    if not signs["free"]:
        return ""
    said = FREE_NOTE
    asked = paid_things(folder)
    if asked:
        said += (" This project asks for " + ", ".join(asked) + ": take that "
                 "out of its entitlements to install it with this account.")
    return said


# What Apple's tools say when signing or installing goes wrong, and what
# it means.
HINTS = (
    (r"requires a development team|No Account for Team|No Accounts?:",
     NO_TEAM),
    (r"[Pp]ersonal development teams?.*do(?:es)? not support",
     "A free Apple account can't sign for that ability. Take it out of the "
     "project's entitlements, or use a paid account."),
    (r"cannot be registered to your development team|"
     r"[Ff]ailed [Rr]egistering [Bb]undle [Ii]dentifier",
     "Somebody else has that bundle id. Give the app another one (App."
     "xcconfig, or Signing & Capabilities)."),
    (r"[Mm]aximum (?:App ID limit|number of (?:apps|App IDs))|"
     r"maximum number of installed apps",
     "A free account allows 3 apps on a phone at once and 10 new bundle ids "
     "a week. Delete one from the phone, or wait."),
    (r"Developer Mode (?:is )?disabled|enable Developer Mode",
     "Turn on Developer Mode on the phone: Settings, Privacy & Security, "
     "Developer Mode. It restarts once."),
    (r"has not been explicitly trusted|"
     r"[Dd]eveloper .{0,40}not (?:been )?trusted",
     "The phone doesn't trust this developer yet: on it, open Settings, "
     "General, VPN & Device Management, and trust the Apple account."),
    (r"device was not, or could not be, unlocked|device is locked|"
     r"passcode protected|because the device was locked",
     "The phone is locked. Unlock it and try again."),
    (r"Unable to find a (?:device|destination) matching|"
     r"is not installed\. Please download and install the platform|"
     r"No simulator runtime version|"
     r"iOS [\d.]+ (?:Platform|is) not installed",
     "The simulator or system it needs isn't installed: action setup says "
     "what is missing."),
    (r"agree(?:d)? to the Xcode license|license agreements?",
     "Xcode's license hasn't been agreed to. Open Xcode once: agreeing is "
     "the user's to do."),
    (r"No space left on device|not enough (?:disk )?space",
     "The disk is full. action setup says how much is free."),
    (r"database is locked|build\.db",
     "Another build of this project is running. Wait for it, or close it in "
     "Xcode."),
)


def hints(log: str) -> list[str]:
    """What LOG's failures mean, in plain words, each once."""

    said = [meaning for pattern, meaning in HINTS if re.search(pattern, log)]
    return list(dict.fromkeys(said))[:3]


# ----- the settings -----
def settings() -> dict:
    """What Settings, General, Apple apps shows: "mac" is whether there is
    anything to set here."""

    from . import xcode

    if not xcode.available():
        return {"mac": False}
    prefs = xcode_prefs()
    known, signs = teams(prefs), team(prefs)
    try:
        own = fit_prefix(os.environ.get(PREFIX_SETTING, ""))
    except AppError:
        own = ""
    return {"mac": True, "prefix": bundle_prefix(prefs), "own": bool(own),
            "teams": known, "team": signs["id"] if signs else ""}


def choose(what: str, value: str) -> dict:
    """Keep a setting: "prefix" or "team", blank for Flash's own pick."""

    from . import ai

    value = str(value or "").strip()
    if what == "prefix":
        ai.set_config_var(PREFIX_SETTING, fit_prefix(value))
    elif what == "team":
        if value and not re.fullmatch(r"[A-Z0-9]{10}", value):
            raise AppError("A team is 10 letters and numbers, as Xcode "
                           "shows it.")
        ai.set_config_var(TEAM_SETTING, value)
    else:
        raise AppError("Set prefix or team.")
    return settings()


# ----- what is missing -----
def free_gb(where: Optional[Path] = None) -> float:
    try:
        return shutil.disk_usage(where or Path.home()).free / GB
    except OSError:
        return float("inf")


def xcode_apps() -> list[Path]:
    """Every Xcode on this Mac, the newest looking last."""

    found = []
    for root in (Path("/Applications"), Path.home() / "Applications"):
        found += [p for p in root.glob("Xcode*.app")
                  if (p / "Contents" / "Developer").is_dir()]
    return sorted(found, key=lambda p: (p.name == "Xcode.app", p.name))


def ios_runtimes(listing: str) -> list[str]:
    """simctl list runtimes available -j: the iPhone systems that run."""

    try:
        data = json.loads(listing or "{}")
    except ValueError:
        return []
    return [str(r.get("name") or r.get("version") or "")
            for r in data.get("runtimes") or []
            if r.get("isAvailable", True)
            and ("iOS" in str(r.get("platform", ""))
                 or "SimRuntime.iOS" in str(r.get("identifier", "")))]


def missing(system: str, run: Any = None, room: Optional[float] = None,
            apps: Optional[list] = None) -> list[dict]:
    """What this computer lacks to make and try iPhone apps, the first
    thing first: "what" is missing, the "step" that fixes it, and whose
    step it is ("flash" with a yes, or "user")."""

    if system != "mac":
        return [{"what": "a Mac", "whose": "user",
                 "step": "Apple's tools only run on a Mac. Open Flash on "
                         "one to build iPhone apps; here Flash can write "
                         "the code, not build or try it."}]
    room = free_gb() if room is None else room
    apps = xcode_apps() if apps is None else apps
    if not apps:
        short = (f" This Mac has {room:.0f} GB free, which may be too little."
                 if room < SIMULATOR_GB + 15 else "")
        return [{"what": "Xcode", "whose": "user",
                 "step": "Get Xcode from the App Store (free, a large "
                         "download), then open it once to agree to its "
                         "license." + short}]
    found = []
    if run is not None:
        out, err, code = run(["xcodebuild", "-version"], 60)
        if code and re.search(r"licen[sc]e", out + err, re.I):
            return [{"what": "a yes to Xcode's license", "whose": "user",
                     "step": "Open Xcode once and agree to its license: "
                             "that is yours to do."}]
        out, err, code = run(["xcodebuild", "-checkFirstLaunchStatus"], 60)
        if code:
            found.append({"what": "Xcode's own extra parts", "whose": "user",
                          "step": "Open Xcode once: it finishes setting "
                                  "itself up and may ask for this Mac's "
                                  "password."})
        out, err, code = run(["xcrun", "simctl", "list", "runtimes",
                              "available", "-j"], 90)
        if not code and not ios_runtimes(out):
            found.append({"what": "an iPhone simulator", "whose": "flash",
                          "step": "Download Apple's iPhone simulator "
                                  "(several GB; "
                                  f"{room:.0f} GB free on this Mac)."
                                  + ("" if room >= SIMULATOR_GB else
                                     " Free some space first: about "
                                     f"{SIMULATOR_GB} GB is safe.")})
    if room < BUILD_GB:
        found.append({"what": "disk space", "whose": "user",
                      "step": f"Only {room:.1f} GB is free on this Mac, and "
                              "builds need about "
                              f"{BUILD_GB} GB. Free some first."})
    return found


# A command that would install Xcode, its parts or a simulator: asked
# about every time, whatever mode Flash is in.
_INSTALLS = re.compile(
    r"-downloadPlatform\b|-downloadAllPlatforms\b|-downloadComponent\b|"
    r"-importPlatform\b|-runFirstLaunch\b|-license\s+accept\b|"
    r"\bsimctl\s+runtime\s+add\b|\bxcodes\s+(?:install|runtimes\s+install)\b|"
    r"\bmas\s+(?:install|get|purchase|lucky)\b.*(?:497799835|[Xx]code)|"
    r"\bxcode-select\s+--install\b")


def installs(command: str) -> bool:
    return bool(_INSTALLS.search(str(command or "")))


# ----- the project -----
def _id(*parts: str) -> str:
    """The 24 letters Xcode names each piece of a project by, always the
    same for the same piece."""

    text = "/".join(parts)
    return hashlib.sha256(text.encode()).hexdigest()[:24].upper()


def _quoted(value: Any) -> str:
    text = str(value)
    if re.fullmatch(r"[A-Za-z0-9_./]+", text):
        return text
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _plist(value: Any, depth: int = 0) -> str:
    """VALUE as the text a project file is written in."""

    pad, inner = "\t" * depth, "\t" * (depth + 1)
    if isinstance(value, dict):
        lines = [f"{inner}{_quoted(k)} = {_plist(v, depth + 1)};\n"
                 for k, v in value.items()]
        return "{\n" + "".join(lines) + pad + "}"
    if isinstance(value, (list, tuple)):
        lines = [f"{inner}{_plist(v, depth + 1)},\n" for v in value]
        return "(\n" + "".join(lines) + pad + ")"
    return _quoted(value)


KINDS = {
    "app": ("com.apple.product-type.application", "wrapper.application",
            ".app"),
    "tests": ("com.apple.product-type.bundle.unit-test", "wrapper.cfbundle",
              ".xctest"),
    "uitests": ("com.apple.product-type.bundle.ui-testing",
                "wrapper.cfbundle", ".xctest"),
}


def pbxproj(name: str, targets: list[dict], shared: dict,
            config_file: str = "") -> str:
    """A whole project file: TARGETS are {"name", "kind", "settings",
    "tests" (the target it tests)}, each with a folder of its own name
    whose files are all in it. SHARED settings are every target's.
    CONFIG_FILE holds the rest of them in plain text."""

    root = _id(name, "project")
    objects: dict[str, dict] = {}
    products, folders = [], []

    def configurations(owner: str, settings: dict,
                       base: Optional[str] = None) -> str:
        made = []
        for kind in ("Debug", "Release"):
            one = _id(name, owner, kind)
            mine = dict(settings)
            if owner == "project":
                mine.update({
                    "Debug": {
                        "DEBUG_INFORMATION_FORMAT": "dwarf",
                        "ENABLE_TESTABILITY": "YES",
                        "GCC_OPTIMIZATION_LEVEL": "0",
                        "ONLY_ACTIVE_ARCH": "YES",
                        "SWIFT_ACTIVE_COMPILATION_CONDITIONS":
                            "DEBUG $(inherited)",
                        "SWIFT_OPTIMIZATION_LEVEL": "-Onone",
                    },
                    "Release": {
                        "DEBUG_INFORMATION_FORMAT": "dwarf-with-dsym",
                        "SWIFT_COMPILATION_MODE": "wholemodule",
                        "VALIDATE_PRODUCT": "YES",
                    }}[kind])
            objects[one] = {"isa": "XCBuildConfiguration",
                            **({"baseConfigurationReference": base}
                               if base else {}),
                            "buildSettings": dict(sorted(mine.items())),
                            "name": kind}
            made.append(one)
        both = _id(name, owner, "configurations")
        objects[both] = {"isa": "XCConfigurationList",
                         "buildConfigurations": made,
                         "defaultConfigurationIsVisible": "0",
                         "defaultConfigurationName": "Release"}
        return both

    ids = {t["name"]: _id(name, t["name"], "target") for t in targets}
    for t in targets:
        kind, file_type, ending = KINDS[t["kind"]]
        mine = t["name"]
        product = _id(name, mine, "product")
        objects[product] = {"isa": "PBXFileReference",
                            "explicitFileType": file_type,
                            "includeInIndex": "0", "path": mine + ending,
                            "sourceTree": "BUILT_PRODUCTS_DIR"}
        products.append(product)
        folder = _id(name, mine, "folder")
        objects[folder] = {"isa": "PBXFileSystemSynchronizedRootGroup",
                           "path": mine, "sourceTree": "<group>"}
        folders.append(folder)
        phases = []
        for phase in ("Sources", "Frameworks", "Resources"):
            one = _id(name, mine, phase)
            objects[one] = {"isa": f"PBX{phase}BuildPhase",
                            "buildActionMask": "2147483647", "files": [],
                            "runOnlyForDeploymentPostprocessing": "0"}
            phases.append(one)
        waits = []
        if t.get("tests"):
            proxy = _id(name, mine, "proxy")
            wait = _id(name, mine, "dependency")
            objects[proxy] = {"isa": "PBXContainerItemProxy",
                              "containerPortal": root, "proxyType": "1",
                              "remoteGlobalIDString": ids[t["tests"]],
                              "remoteInfo": t["tests"]}
            objects[wait] = {"isa": "PBXTargetDependency",
                             "target": ids[t["tests"]],
                             "targetProxy": proxy}
            waits.append(wait)
        objects[ids[mine]] = {
            "isa": "PBXNativeTarget",
            "buildConfigurationList": configurations(mine, t["settings"]),
            "buildPhases": phases, "buildRules": [], "dependencies": waits,
            "fileSystemSynchronizedGroups": [folder],
            "name": mine, "packageProductDependencies": [],
            "productName": mine, "productReference": product,
            "productType": kind}
    base = None
    if config_file:
        base = _id(name, "config file")
        objects[base] = {"isa": "PBXFileReference",
                         "lastKnownFileType": "text.xcconfig",
                         "path": config_file, "sourceTree": "<group>"}
    made = _id(name, "products")
    objects[made] = {"isa": "PBXGroup", "children": products,
                     "name": "Products", "sourceTree": "<group>"}
    main = _id(name, "main group")
    objects[main] = {"isa": "PBXGroup",
                     "children": ([base] if base else []) + folders + [made],
                     "sourceTree": "<group>"}
    objects[root] = {
        "isa": "PBXProject",
        "attributes": {
            "BuildIndependentTargetsInParallel": "1",
            "LastSwiftUpdateCheck": "1600", "LastUpgradeCheck": "1600",
            "TargetAttributes": {
                ids[t["name"]]: {
                    "CreatedOnToolsVersion": "16.0",
                    **({"TestTargetID": ids[t["tests"]]}
                       if t.get("tests") else {})}
                for t in targets}},
        "buildConfigurationList": configurations("project", shared, base),
        "developmentRegion": "en", "hasScannedForEncodings": "0",
        "knownRegions": ["en", "Base"], "mainGroup": main,
        "minimizedProjectReferenceProxies": "1",
        "preferredProjectObjectVersion": "77",
        "productRefGroup": made, "projectDirPath": "", "projectRoot": "",
        "targets": [ids[t["name"]] for t in targets]}
    # Grouped by kind, as Xcode writes them.
    ordered = dict(sorted(objects.items(),
                          key=lambda item: (item[1]["isa"], item[0])))
    return "// !$*UTF8*$!\n" + _plist({
        "archiveVersion": "1", "classes": {}, "objectVersion": "77",
        "objects": ordered, "rootObject": root}) + "\n"


def scheme(name: str, targets: list[dict]) -> str:
    """The scheme that builds, runs and tests them all."""

    def reference(t: dict, pad: str) -> str:
        return (f'{pad}<BuildableReference\n'
                f'{pad}   BuildableIdentifier = "primary"\n'
                f'{pad}   BlueprintIdentifier = '
                f'"{_id(name, t["name"], "target")}"\n'
                f'{pad}   BuildableName = "{t["name"]}{KINDS[t["kind"]][2]}"\n'
                f'{pad}   BlueprintName = "{t["name"]}"\n'
                f'{pad}   ReferencedContainer = '
                f'"container:{name}.xcodeproj">\n'
                f'{pad}</BuildableReference>\n')

    app = next((t for t in targets if t["kind"] == "app"), None)
    built = "".join(
        '         <BuildActionEntry\n'
        '            buildForTesting = "YES"\n'
        f'            buildForRunning = "{"YES" if t is app else "NO"}"\n'
        f'            buildForProfiling = "{"YES" if t is app else "NO"}"\n'
        f'            buildForArchiving = "{"YES" if t is app else "NO"}"\n'
        '            buildForAnalyzing = "YES">\n'
        + reference(t, "            ") + '         </BuildActionEntry>\n'
        for t in targets)
    tested = "".join(
        '         <TestableReference\n            skipped = "NO"\n'
        '            parallelizable = "NO">\n'
        + reference(t, "            ") + '         </TestableReference>\n'
        for t in targets if t["kind"] != "app")
    runs = ('      <BuildableProductRunnable\n'
            '         runnableDebuggingMode = "0">\n'
            + reference(app, "         ")
            + '      </BuildableProductRunnable>\n') if app else ""
    debugger = (
        '      selectedDebuggerIdentifier = '
        '"Xcode.DebuggerFoundation.Debugger.LLDB"\n'
        '      selectedLauncherIdentifier = '
        '"Xcode.DebuggerFoundation.Launcher.LLDB"\n')
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<Scheme\n   LastUpgradeVersion = "1600"\n   version = "1.7">\n'
        '   <BuildAction\n      parallelizeBuildables = "YES"\n'
        '      buildImplicitDependencies = "YES">\n'
        f'      <BuildActionEntries>\n{built}      </BuildActionEntries>\n'
        '   </BuildAction>\n'
        '   <TestAction\n      buildConfiguration = "Debug"\n' + debugger +
        '      shouldUseLaunchSchemeArgsEnv = "YES">\n'
        f'      <Testables>\n{tested}      </Testables>\n'
        '   </TestAction>\n'
        '   <LaunchAction\n      buildConfiguration = "Debug"\n' + debugger +
        '      launchStyle = "0"\n      useCustomWorkingDirectory = "NO"\n'
        '      ignoresPersistentStateOnLaunch = "NO"\n'
        '      debugDocumentVersioning = "YES"\n'
        '      debugServiceExtension = "internal"\n'
        f'      allowLocationSimulation = "YES">\n{runs}'
        '   </LaunchAction>\n'
        '   <ProfileAction\n      buildConfiguration = "Release"\n'
        '      shouldUseLaunchSchemeArgsEnv = "YES"\n'
        '      savedToolIdentifier = ""\n'
        '      useCustomWorkingDirectory = "NO"\n'
        f'      debugDocumentVersioning = "YES">\n{runs}'
        '   </ProfileAction>\n'
        '   <AnalyzeAction\n      buildConfiguration = "Debug">\n'
        '   </AnalyzeAction>\n'
        '   <ArchiveAction\n      buildConfiguration = "Release"\n'
        '      revealArchiveInOrganizer = "YES">\n'
        '   </ArchiveAction>\n</Scheme>\n')


def write_project(folder: Path, name: str, targets: list[dict],
                  shared: dict, config_file: str = "") -> Path:
    """NAME.xcodeproj in FOLDER, with its shared scheme."""

    project = folder / f"{name}.xcodeproj"
    schemes = project / "xcshareddata" / "xcschemes"
    schemes.mkdir(parents=True, exist_ok=True)
    (project / "project.pbxproj").write_text(
        pbxproj(name, targets, shared, config_file), encoding="utf-8")
    (schemes / f"{name}.xcscheme").write_text(scheme(name, targets),
                                              encoding="utf-8")
    return project


# Swift's and Xcode's usual checks, on for every target.
SHARED = {
    "ALWAYS_SEARCH_USER_PATHS": "NO", "CLANG_ENABLE_MODULES": "YES",
    "CLANG_ENABLE_OBJC_ARC": "YES", "COPY_PHASE_STRIP": "NO",
    "ENABLE_STRICT_OBJC_MSGSEND": "YES",
    "ENABLE_USER_SCRIPT_SANDBOXING": "YES",
    "GCC_NO_COMMON_BLOCKS": "YES", "SDKROOT": "iphoneos",
    "LOCALIZATION_PREFERS_STRING_CATALOGS": "YES",
}

CONFIG = """\
// What the app is called, what it may ask for, and who signs it. Every
// target reads this file: change a line here, not in Xcode's settings.

INFOPLIST_KEY_CFBundleDisplayName = {title}
APP_BUNDLE_ID = {bundle}
MARKETING_VERSION = 1.0
CURRENT_PROJECT_VERSION = 1
IPHONEOS_DEPLOYMENT_TARGET = {ios}
// 1 is iPhone, 2 is iPad.
TARGETED_DEVICE_FAMILY = 1,2
SWIFT_VERSION = 5.0

// The team that signs it for a real phone. The simulator needs none.
DEVELOPMENT_TEAM = {team}

// What it asks permission for, each with the reason the person reads:
// INFOPLIST_KEY_NSCameraUsageDescription = Take a picture of your plant.
// INFOPLIST_KEY_NSLocationWhenInUseUsageDescription = Show what is nearby.
"""

APP_SWIFT = """\
import SwiftUI

@main
struct {type}App: App {{
    var body: some Scene {{
        WindowGroup {{
            ContentView()
        }}
    }}
}}
"""

CONTENT_SWIFT = """\
import SwiftUI

struct ContentView: View {{
    var body: some View {{
        NavigationStack {{
            ContentUnavailableView(
                "Nothing here yet",
                systemImage: "square.dashed",
                description: Text("{title} starts on this screen.")
            )
            .navigationTitle("{title}")
        }}
    }}
}}

#Preview {{
    ContentView()
}}
"""

TESTS_SWIFT = """\
import Foundation
import Testing
@testable import {type}

struct {type}Tests {{
    @Test func theAppKnowsItsOwnName() {{
        #expect(Bundle.main.bundleIdentifier == "{bundle}")
    }}
}}
"""

UITESTS_SWIFT = """\
import XCTest

final class {type}UITests: XCTestCase {{
    override func setUpWithError() throws {{
        continueAfterFailure = false
    }}

    @MainActor
    func testItOpens() throws {{
        let app = XCUIApplication()
        app.launch()
        XCTAssertTrue(
            app.staticTexts["{title}"].waitForExistence(timeout: 15))
    }}
}}
"""

IGNORED = """\
.DS_Store
DerivedData/
build/
xcuserdata/
*.xcuserstate
"""


def _json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")


_BY_XCODE = {"info": {"author": "xcode", "version": 1}}


def colours(name: str) -> tuple[tuple[int, int, int], tuple[int, int, int]]:
    """Two shades of one colour that NAME always gets, for the icon it has
    until it has a real one."""

    import colorsys

    turn = int(hashlib.sha256(name.encode()).hexdigest()[:4], 16) / 0xFFFF

    def shade(light: float, full: float) -> tuple[int, int, int]:
        r, g, b = colorsys.hls_to_rgb(turn, light, full)
        return round(r * 255), round(g * 255), round(b * 255)

    return shade(0.62, 0.62), shade(0.36, 0.66)


def plain_icon(name: str, side: int = 1024) -> bytes:
    """A simple icon as a PNG, with no transparency (Apple allows none): a
    ring on a colour that is NAME's own. A stand-in, never the design."""

    top, bottom = colours(name)
    middle, outer, inner = (side - 1) / 2, side * 0.29, side * 0.17
    rows = bytearray()
    for y in range(side):
        part = y / (side - 1)
        back = bytes(round(a + (b - a) * part)
                     for a, b in zip(top, bottom))
        row = bytearray(back * side)
        up = abs(y - middle)
        if up < outer:
            reach = round((outer * outer - up * up) ** 0.5)
            a, b = round(middle - reach), round(middle + reach) + 1
            row[a * 3:b * 3] = b"\xff" * ((b - a) * 3)
        if up < inner:
            reach = round((inner * inner - up * up) ** 0.5)
            a, b = round(middle - reach), round(middle + reach) + 1
            row[a * 3:b * 3] = back * (b - a)
        rows += b"\x00" + row

    def chunk(kind: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data)))

    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", side, side, 8, 2, 0, 0,
                                         0))
            + chunk(b"IDAT", zlib.compress(bytes(rows), 9))
            + chunk(b"IEND", b""))


def icon_set(folder: Path) -> Optional[Path]:
    """The app's icon folder in the project at FOLDER, or None."""

    skip = {"DerivedData", "build", "Pods", ".build", "node_modules"}
    found = [p for p in folder.rglob("AppIcon.appiconset")
             if not skip & set(p.relative_to(folder).parts)]
    return min(found, key=lambda p: len(p.parts)) if found else None


def write_icon(where: Path, png: bytes) -> Path:
    """PNG as the one 1024-pixel icon Xcode makes the rest from."""

    where.mkdir(parents=True, exist_ok=True)
    (where / "AppIcon.png").write_bytes(png)
    _json(where / "Contents.json", {
        "images": [{"filename": "AppIcon.png", "idiom": "universal",
                    "platform": "ios", "size": "1024x1024"}], **_BY_XCODE})
    return where / "AppIcon.png"


def use_icon(folder: Path, picture: Path, run: Any) -> Path:
    """PICTURE as the icon of the app at FOLDER: made 1024 square with no
    transparency, by the Mac's own sips."""

    where = icon_set(folder)
    if where is None:
        raise AppError(f"No AppIcon in {folder}: is this an app's project?")
    out, err, code = run(["sips", "-g", "pixelWidth", "-g", "pixelHeight",
                          str(picture)], 60)
    sides = [int(n) for n in re.findall(r"pixel(?:Width|Height): (\d+)", out)]
    if code or len(sides) != 2:
        raise AppError(f"{picture} is not a picture this Mac can read. "
                       + (err or out).strip()[-200:])
    if min(sides) < 512:
        raise AppError(f"{picture.name} is {sides[0]} by {sides[1]}: an icon "
                       "needs at least 512 pixels a side, 1024 at best.")
    if abs(sides[0] - sides[1]) > 2:
        raise AppError(f"{picture.name} is {sides[0]} by {sides[1]}: an icon "
                       "is square.")
    where.mkdir(parents=True, exist_ok=True)
    flat, icon = where / "flat.jpg", where / "AppIcon.png"
    try:
        # Through a JPEG, which has no transparency to keep.
        for argv in (["sips", "-s", "format", "jpeg", "-s", "formatOptions",
                      "100", "-z", "1024", "1024", str(picture), "--out",
                      str(flat)],
                     ["sips", "-s", "format", "png", str(flat), "--out",
                      str(icon)]):
            out, err, code = run(argv, 60)
            if code:
                raise AppError((err or out).strip()[-300:])
        png = icon.read_bytes()
    finally:
        flat.unlink(missing_ok=True)
    for old in where.glob("*.png"):
        if old != icon:
            old.unlink()
    return write_icon(where, png)


def _swift_text(text: str) -> str:
    return text.replace("\\", "\\\\").replace('"', '\\"')


def new_project(name: str, folder: Path, prefix: str = "",
                signs: Optional[dict] = None) -> dict:
    """A new app called NAME in a folder of its own inside FOLDER: ready to
    build, run and test. {"folder", "project", "scheme", "bundle"}."""

    title = " ".join(str(name or "").split())
    kind = type_name(title)
    bundle = bundle_id(title, fit_prefix(prefix))
    root = folder.expanduser().resolve() / kind
    if root.exists() and any(root.iterdir()):
        raise AppError(f"{root} is already there with files in it. Give "
                       "another name or folder, or work on that project.")
    said = {"type": kind, "title": _swift_text(title), "bundle": bundle}
    words = {"title": title.replace("//", "/"), "bundle": bundle,
             "ios": MIN_IOS, "team": (signs or {}).get("id", "")}
    plist = {"GENERATE_INFOPLIST_FILE": "YES", "CODE_SIGN_STYLE": "Automatic",
             "PRODUCT_NAME": "$(TARGET_NAME)", "SWIFT_EMIT_LOC_STRINGS": "NO"}
    turns = "UIInterfaceOrientationPortrait"
    sides = ("UIInterfaceOrientationLandscapeLeft "
             "UIInterfaceOrientationLandscapeRight")
    targets = [
        {"name": kind, "kind": "app", "settings": {
            **plist,
            "ASSETCATALOG_COMPILER_APPICON_NAME": "AppIcon",
            "ASSETCATALOG_COMPILER_GLOBAL_ACCENT_COLOR_NAME": "AccentColor",
            "ENABLE_PREVIEWS": "YES",
            "INFOPLIST_KEY_UIApplicationSceneManifest_Generation": "YES",
            "INFOPLIST_KEY_UIApplicationSupportsIndirectInputEvents": "YES",
            "INFOPLIST_KEY_UILaunchScreen_Generation": "YES",
            "INFOPLIST_KEY_UISupportedInterfaceOrientations_iPad":
                f"{turns} {turns}UpsideDown {sides}",
            "INFOPLIST_KEY_UISupportedInterfaceOrientations_iPhone":
                f"{turns} {sides}",
            "LD_RUNPATH_SEARCH_PATHS": [
                "$(inherited)", "@executable_path/Frameworks"],
            "PRODUCT_BUNDLE_IDENTIFIER": "$(APP_BUNDLE_ID)",
            "SWIFT_EMIT_LOC_STRINGS": "YES"}},
        {"name": f"{kind}Tests", "kind": "tests", "tests": kind,
         "settings": {
             **plist, "BUNDLE_LOADER": "$(TEST_HOST)",
             "PRODUCT_BUNDLE_IDENTIFIER": "$(APP_BUNDLE_ID).tests",
             "TEST_HOST": f"$(BUILT_PRODUCTS_DIR)/{kind}.app/"
                          f"$(BUNDLE_EXECUTABLE_FOLDER_PATH)/{kind}"}},
        {"name": f"{kind}UITests", "kind": "uitests", "tests": kind,
         "settings": {
             **plist,
             "PRODUCT_BUNDLE_IDENTIFIER": "$(APP_BUNDLE_ID).uitests",
             "TEST_TARGET_NAME": kind}},
    ]
    files = {
        f"{kind}/{kind}App.swift": APP_SWIFT.format(**said),
        f"{kind}/ContentView.swift": CONTENT_SWIFT.format(**said),
        f"{kind}Tests/{kind}Tests.swift": TESTS_SWIFT.format(**said),
        f"{kind}UITests/{kind}UITests.swift": UITESTS_SWIFT.format(**said),
        "App.xcconfig": CONFIG.format(**words),
        ".gitignore": IGNORED,
    }
    for path, text in files.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(text, encoding="utf-8")
    assets = root / kind / "Assets.xcassets"
    _json(assets / "Contents.json", _BY_XCODE)
    r, g, b = colours(title)[1]
    _json(assets / "AccentColor.colorset" / "Contents.json", {
        "colors": [{"idiom": "universal", "color": {
            "color-space": "srgb", "components": {
                "red": f"{r / 255:.3f}", "green": f"{g / 255:.3f}",
                "blue": f"{b / 255:.3f}", "alpha": "1.000"}}}],
        **_BY_XCODE})
    write_icon(assets / "AppIcon.appiconset", plain_icon(title))
    project = write_project(root, kind, targets, SHARED, "App.xcconfig")
    return {"folder": root, "project": project, "scheme": kind,
            "bundle": bundle, "title": title}
