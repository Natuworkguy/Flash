"""A shortcut to Flash in the browser: the web UI already running, or a
new one started out of sight (flash://open, which web.open_ui answers).

`flash --shortcut` makes it, called "Flash", where each system keeps
such things: the Start menu on Windows (a .lnk that runs pythonw, so no
console window opens), ~/Applications on a Mac, and the applications
menu on Linux (a .desktop entry). `flash --shortcut remove` takes it
away again. The installers do both.

On Windows and Linux the shortcut runs a small script of Flash's own,
~/.flash/open-flash.pyw (ENTRY), not `python -m flash`: Python looks for
Flash in the folder it starts in first, and the shortcut starts in the
home folder, so a flash.py there (or a folder named flash that is a
Python package; Windows matches either whatever its case) was taken for
Flash and nothing opened. The script leaves that folder out, gives Flash
somewhere to read from and write to with no console, and when Flash
can't start it says why on screen instead of nothing.

On a Mac it is a real app, an AppleScript applet, so it can also be what
opens flash:// links: macOS hands an app a link as an Apple event, which
only an app can answer, not a script. Opened, it starts Flash's web UI
(or brings up the one running); a flash://?prompt= link opens the web UI
with the prompt waiting in the message box. Either way Flash runs out of
sight, with no Terminal.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import plistlib
import shutil
import subprocess  # nosec B404
import sys
from pathlib import Path
from typing import Optional

from .paths import FLASH_DIR

NAME = "Flash"
OPEN = ("--uri", "flash://open")
WEB = Path(__file__).resolve().parent / "web"


class ShortcutError(Exception):
    """The shortcut could not be made, and why."""


def _host() -> str:
    if sys.platform == "darwin":
        return "mac"
    return "windows" if os.name == "nt" else "linux"


def command() -> list[str]:
    """What the shortcut runs: this Python (pythonw on Windows, which
    opens no console), this Flash, flash://open. On Windows and Linux,
    Flash through its own script (ENTRY)."""

    if _host() == "mac":
        return [*base_command(), *OPEN]
    return [base_command()[0], str(entry()), *OPEN]


def base_command() -> list[str]:
    """This Python (pythonw on Windows) and this Flash, to give a flag."""

    from . import keepalive  # it knows this Python and a clone's run.py

    python = Path(sys.executable)
    if _host() == "windows":
        quiet = python.with_name("pythonw.exe")
        if quiet.is_file():
            python = quiet
    script = keepalive._checkout_script()  # pylint: disable=W0212
    flash = [str(script)] if script is not None else ["-m", "flash"]
    return [str(python), *flash]


def _known_programs() -> Optional[Path]:
    """The Start menu's Programs folder as Windows itself says it is,
    which follows a profile or Start menu moved elsewhere; None where it
    can't be asked."""

    if os.name != "nt":
        return None
    try:
        import ctypes

        class GUID(ctypes.Structure):  # pylint: disable=R0903
            _fields_ = [("Data1", ctypes.c_uint32), ("Data2", ctypes.c_uint16),
                        ("Data3", ctypes.c_uint16),
                        ("Data4", ctypes.c_ubyte * 8)]

        # FOLDERID_Programs
        programs = GUID(0xA77F5D77, 0x2E2B, 0x44C3, (ctypes.c_ubyte * 8)(
            0xA6, 0xA2, 0xAB, 0xA6, 0x01, 0x05, 0x4A, 0x51))
        found = ctypes.c_wchar_p()
        windll = getattr(ctypes, "windll")
        if windll.shell32.SHGetKnownFolderPath(
                ctypes.byref(programs), 0, None, ctypes.byref(found)) != 0:
            return None
        try:
            return Path(found.value) if found.value else None
        finally:
            windll.ole32.CoTaskMemFree(found)
    except Exception:  # noqa: BLE001 -- the usual place, then
        return None


def place() -> Path:
    """Where the shortcut goes on this system."""

    host = _host()
    if host == "windows":
        known = _known_programs()
        if known is not None:
            return known / f"{NAME}.lnk"
        programs = Path(os.environ.get("APPDATA") or Path.home())
        return programs / "Microsoft" / "Windows" / "Start Menu" \
            / "Programs" / f"{NAME}.lnk"
    if host == "mac":
        return Path.home() / "Applications" / f"{NAME}.app"
    data = Path(os.environ.get("XDG_DATA_HOME")
                or Path.home() / ".local" / "share")
    return data / "applications" / "flash.desktop"


def _icon(name: str) -> Path:
    """The icon, copied beside Flash's settings: it outlives an update
    that moves the installed package."""

    kept = FLASH_DIR / name
    kept.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(WEB / name, kept)
    return kept


ENTRY_NAME = "open-flash.pyw"
SHORTCUT_STAMP = "shortcut.stamp"


def entry() -> Path:
    """The script the Windows and Linux shortcuts run."""

    return FLASH_DIR / ENTRY_NAME


def _entry_text() -> str:
    from . import keepalive

    script = keepalive._checkout_script()  # pylint: disable=W0212
    checkout = repr(str(script.parent)) if script is not None else "None"
    return ENTRY.format(checkout=checkout,
                        log=repr(str(FLASH_DIR / "background.log")))


def _write_entry() -> None:
    path = entry()
    path.parent.mkdir(parents=True, exist_ok=True)
    text = _entry_text()
    try:
        if path.read_text(encoding="utf-8") == text:
            return
    except OSError:
        pass
    path.write_text(text, encoding="utf-8")


def _shortcut_stamp() -> str:
    """What the Windows or Linux shortcut is made of: where it is, what it
    runs, and the script it runs."""

    return hashlib.sha256(json.dumps(
        [str(place()), command(), _entry_text()]).encode()).hexdigest()


# The script the shortcut runs on Windows and Linux: see the module's
# docstring. Its own words, kept to the standard library: it runs before
# Flash is found.
ENTRY = '''"""What the Flash shortcut runs, made by flash --shortcut (made
again when it is out of date). Flash, with nothing in the folder the
shortcut starts in taken for Flash, and a word on screen when it can't
start."""

import os
import sys

CHECKOUT = {checkout}
LOG = {log}


def _paths():
    # Python looks in the folder it starts in, and in this script's, before
    # Flash's own: a flash.py there would be taken for Flash.
    here = set()
    for folder in (os.getcwd, lambda: os.path.dirname(os.path.abspath(
            __file__))):
        try:
            here.add(os.path.normcase(os.path.abspath(folder())))
        except OSError:
            pass
    sys.path[:] = [
        p for p in sys.path
        if os.path.normcase(os.path.abspath(p or os.curdir)) not in here]
    if CHECKOUT:
        sys.path.insert(0, CHECKOUT)


def _quiet():
    # Opened from a menu there is no terminal: what Flash says goes to the
    # log, where it can be shown if Flash stops, and nothing is read.
    if sys.stdin is None:
        try:
            sys.stdin = open(os.devnull, encoding="utf-8")
        except OSError:
            pass
    try:
        if sys.stdout is not None and sys.stdout.isatty():
            return
    except (AttributeError, ValueError, OSError):
        pass
    try:
        os.makedirs(os.path.dirname(LOG), exist_ok=True)
        out = open(LOG, "a", encoding="utf-8", buffering=1)
    except OSError:
        return
    sys.stdout = sys.stderr = out


def _since(start):
    try:
        with open(LOG, "rb") as f:
            f.seek(start)
            said = f.read().decode("utf-8", "replace")
    except OSError:
        return ""
    return "\\n".join(said.strip().splitlines()[-12:])


def _say(title, words):
    if os.name == "nt":
        try:
            import ctypes
            # an error's icon, in front
            ctypes.windll.user32.MessageBoxW(None, words, title, 0x10010)
            return
        except Exception:  # pylint: disable=W0718
            pass
    import shutil
    import subprocess
    for tool in (["zenity", "--error", "--no-markup", "--title", title,
                  "--text", words],
                 ["kdialog", "--title", title, "--error", words],
                 ["notify-send", title, words]):
        if shutil.which(tool[0]):
            try:
                subprocess.run(tool, timeout=900, check=False)
                return
            except Exception:  # pylint: disable=W0718
                pass


def main():
    try:
        _paths()
    except Exception:  # pylint: disable=W0718
        pass
    _quiet()
    sys.argv[0] = "flash"
    try:
        start = os.path.getsize(LOG)
    except OSError:
        start = 0
    try:
        from flash.__main__ import main as flash
    except Exception as exc:  # pylint: disable=W0718
        _say("Flash can't start",
             "This shortcut's Python can't find Flash (%s): Flash was moved "
             "or reinstalled. Open a terminal and run flash --shortcut to "
             "make the shortcut again." % exc)
        return 1
    try:
        flash()
        return 0
    except SystemExit as stop:
        if stop.code in (None, 0):
            return 0
        if not isinstance(stop.code, int):
            print(stop.code, file=sys.stderr)
    except BaseException:  # pylint: disable=W0718
        import traceback
        traceback.print_exc()
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.flush()
        except Exception:  # pylint: disable=W0718
            pass
    said = _since(start) or "It didn't say why."
    _say("Flash stopped as it started",
         said + "\\n\\n(All of it is in " + LOG + ".)")
    return 1


if __name__ == "__main__":
    sys.exit(main())
'''


def _windows(target: Path, argv: list[str]) -> None:
    # The values go in through the environment, so no quoting can break
    # the script.
    script = (
        "$s = (New-Object -ComObject WScript.Shell).CreateShortcut("
        "$env:FLASH_LNK); $s.TargetPath = $env:FLASH_TARGET; "
        "$s.Arguments = $env:FLASH_ARGS; $s.IconLocation = $env:FLASH_ICON; "
        "$s.WorkingDirectory = $env:USERPROFILE; "
        "$s.Description = 'Open Flash'; $s.Save()")
    args = subprocess.list2cmdline(argv[1:])
    env = {**os.environ, "FLASH_LNK": str(target),
           "FLASH_TARGET": argv[0], "FLASH_ARGS": args,
           "FLASH_ICON": str(_icon("flash.ico"))}
    target.parent.mkdir(parents=True, exist_ok=True)
    done = subprocess.run(  # nosec B603 B607 -- a fixed script
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
         "-Command", script], env=env, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=60, check=False)
    if done.returncode or not target.exists():
        raise ShortcutError("Windows would not make the shortcut: "
                            + (done.stderr.strip() or "no reason given"))


LSREGISTER = ("/System/Library/Frameworks/CoreServices.framework/Frameworks/"
              "LaunchServices.framework/Support/lsregister")


def _applescript(base: list[str]) -> str:
    """The applet: opened, the web UI; given a flash:// link, the web UI
    with the link's prompt. Flash starts in the background, with the
    places a Mac keeps its tools (Homebrew's, pipx's) on its PATH, and
    writes what it says to ~/.flash/launcher.log. The applet waits up to
    ten seconds: if Flash stops by then with an error, or the Python it
    runs on is gone (moved, or replaced by an update), it says so in an
    alert rather than doing nothing; a Flash that is still running by
    then is serving, and the applet quits."""

    def shell(parts: list[str]) -> str:
        return " ".join("'" + p.replace("'", "'\\''") + "'" for p in parts)

    def literal(text: str) -> str:
        return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'

    log, status = FLASH_DIR / "launcher.log", FLASH_DIR / "launcher.status"
    opened = literal(shell([*base, *OPEN]))
    linked = literal(shell([*base, "--web", "--uri"]) + " ")
    return APPLET.format(
        opened=opened, linked=linked, log=literal(str(log)),
        status=literal(str(status)), py=literal(base[0]))


# The applet's script: see _applescript. Kept to short lines, the parts of
# its long commands put together a piece at a time.
APPLET = """on run
  launch({opened})
end run
on open location theURL
  launch({linked} & quoted form of theURL)
end open location
on launch(cmd)
  set logPath to {log}
  set statusPath to {status}
  set py to {py}
  try
    do shell script "test -x " & quoted form of py
  on error
    activate
    set why to "The Python it runs on is gone (" & py & "): Flash was "
    set why to why & "moved or updated. Open Terminal and run "
    set why to why & "flash --shortcut to fix this app."
    display alert "Flash can't start" message why as critical
    return
  end try
  set here to do shell script "dirname " & quoted form of logPath
  set job to cmd & " >" & quoted form of logPath & " 2>&1; "
  set job to job & "echo $? >" & quoted form of statusPath
  set todo to "mkdir -p " & quoted form of here & "; "
  set todo to todo & "rm -f " & quoted form of statusPath & "; "
  set todo to todo & "export PATH=/opt/homebrew/bin:/usr/local/bin:"
  set todo to todo & "$HOME/.local/bin:$PATH; "
  set todo to todo & "/bin/sh -c " & quoted form of job
  do shell script todo & " >/dev/null 2>&1 &"
  repeat 40 times
    delay 0.25
    try
      set code to do shell script "cat " & quoted form of statusPath
    on error
      set code to ""
    end try
    if code is not "" then
      if code is not "0" then
        set said to do shell script "tail -n 12 " & quoted form of logPath
        set said to said & linefeed & linefeed & "(All of it is in "
        set said to said & logPath & ".)"
        activate
        set title to "Flash stopped as it started"
        display alert title message said as critical
      end if
      return
    end if
  end repeat
end launch
"""


WINDOW_SOURCE = Path(__file__).with_name("window.swift")
# What window.swift is built with: the window, what it asks macOS for
# itself (Settings, Health check, Request permissions), and the
# notifications Flash's timers and alarms ring with.
WINDOW_FRAMEWORKS = ("Cocoa", "WebKit", "AVFoundation", "Speech",
                     "Contacts", "ApplicationServices", "UserNotifications",
                     "CoreMotion", "CoreAudio", "CoreBluetooth")

# What macOS shows when it asks whether Flash may do something. Everything
# Flash runs is started by Flash.app, so macOS asks for Flash.app and keeps
# the answer with it: these have to be in Flash.app, whichever part of Flash
# (its Python, a helper it built) does the thing. Without the Apple events
# one, macOS turns down Flash's scripts of other apps without asking.
USAGE = {
    "NSMicrophoneUsageDescription": "Flash listens when you talk to it in "
                                    "voice mode and on calls.",
    "NSCameraUsageDescription": "Flash sees what you show it when you turn "
                                "the camera on.",
    "NSSpeechRecognitionUsageDescription": "Flash hears what you say to it "
                                           "with this Mac's own speech "
                                           "recognition.",
    "NSAppleEventsUsageDescription": "Flash works other apps for you when "
                                     "you ask: Music, Messages, Calendar, "
                                     "Reminders, Contacts and the like.",
    "NSContactsUsageDescription": "Flash finds the people you name in your "
                                  "contacts.",
    "NSCalendarsUsageDescription": "Flash reads and adds events when you "
                                   "ask.",
    "NSCalendarsFullAccessUsageDescription": "Flash reads and adds events "
                                             "when you ask.",
    "NSRemindersUsageDescription": "Flash reads and adds reminders when you "
                                   "ask.",
    "NSRemindersFullAccessUsageDescription": "Flash reads and adds "
                                             "reminders when you ask.",
    "NSAudioCaptureUsageDescription": "Flash hears the other side of a call "
                                      "it is on for you.",
    "NSDesktopFolderUsageDescription": "Flash works with files on your "
                                       "Desktop when you ask.",
    "NSDocumentsFolderUsageDescription": "Flash works with files in "
                                         "Documents when you ask.",
    "NSDownloadsFolderUsageDescription": "Flash works with files in "
                                         "Downloads when you ask.",
    "NSRemovableVolumesUsageDescription": "Flash works with files on drives "
                                          "you plug in when you ask.",
    "NSNetworkVolumesUsageDescription": "Flash works with files on network "
                                        "drives when you ask.",
    "NSLocalNetworkUsageDescription": "Flash's web UI can be opened from "
                                      "your other devices.",
    "NSMotionUsageDescription": "Flash waits while your headphones are out, "
                                "and keeps voices in their place in the "
                                "room as you turn your head, and shows head "
                                "direction in Connectors.",
    "NSBluetoothAlwaysUsageDescription": "Flash connects your headphones, "
                                         "changes their listening mode when "
                                         "you ask, and sees their case open "
                                         "and close if you turn that on.",
}

# Flash.app's own signature. macOS keeps what Flash.app was allowed (Full
# Disk Access, Accessibility and the rest) against its signature; a plain ad
# hoc one is new each time the app is made again, so an update would lose
# them all. So it is signed with a certificate made on this Mac for this
# alone, kept in a keychain of Flash's own (never the login keychain), and
# the same one every time: what was allowed stays allowed. Ad hoc when that
# cannot be made.
SIGNER = "Flash on this Mac"
OPENSSL = "/usr/bin/openssl"
SECURITY = "/usr/bin/security"


def _signing() -> Optional[Path]:
    """The keychain holding Flash's own signing certificate, made the
    first time; None when this Mac would not make it."""

    home = FLASH_DIR / "signing"
    keychain = home / "flash.keychain-db"
    secret = home / "password"
    if keychain.exists() and secret.exists():
        password = secret.read_text(encoding="utf-8").strip()
        subprocess.run([SECURITY, "unlock-keychain", "-p", password,
                        str(keychain)],  # nosec B603
                       capture_output=True, timeout=30, check=False)
        return keychain
    if not (Path(OPENSSL).exists() and Path(SECURITY).exists()):
        return None
    import secrets

    shutil.rmtree(home, ignore_errors=True)
    home.mkdir(parents=True)
    home.chmod(0o700)
    password = secrets.token_hex(24)
    fd = os.open(secret, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as out:
        out.write(password)
    (home / "cert.cnf").write_text(
        "[req]\ndistinguished_name = dn\nprompt = no\n"
        f"[dn]\nCN = {SIGNER}\n"
        "[ext]\nbasicConstraints = critical,CA:false\n"
        "keyUsage = critical,digitalSignature\n"
        "extendedKeyUsage = critical,codeSigning\n", encoding="utf-8")
    steps = [
        [OPENSSL, "req", "-x509", "-newkey", "rsa:2048", "-nodes",
         "-days", "7300", "-config", str(home / "cert.cnf"),
         "-extensions", "ext", "-keyout", str(home / "key.pem"),
         "-out", str(home / "cert.pem")],
        [OPENSSL, "pkcs12", "-export", "-inkey", str(home / "key.pem"),
         "-in", str(home / "cert.pem"), "-name", SIGNER,
         "-out", str(home / "cert.p12"), "-passout", f"pass:{password}"],
        [SECURITY, "create-keychain", "-p", password, str(keychain)],
        # no locking after a while: the app is made again by updates
        [SECURITY, "set-keychain-settings", str(keychain)],
        [SECURITY, "unlock-keychain", "-p", password, str(keychain)],
        [SECURITY, "import", str(home / "cert.p12"), "-k", str(keychain),
         "-P", password, "-T", "/usr/bin/codesign"],
        # codesign uses the key without asking each time
        [SECURITY, "set-key-partition-list", "-S",
         "apple-tool:,apple:,codesign:", "-s", "-k", password,
         str(keychain)],
    ]
    for step in steps:
        try:
            done = subprocess.run(step, capture_output=True,  # nosec B603
                                  timeout=60, check=False)
        except (OSError, subprocess.SubprocessError):
            done = None
        if done is None or done.returncode:
            shutil.rmtree(home, ignore_errors=True)
            return None
    for left in ("key.pem", "cert.p12", "cert.cnf"):
        (home / left).unlink(missing_ok=True)
    return keychain


def _sign(app: Path) -> None:
    """Sign APP with Flash's own certificate, so macOS keeps what it
    allowed it across updates; ad hoc when that cannot be done."""

    keychain = None
    try:
        keychain = _signing()
    except OSError:
        keychain = None
    if keychain is not None:
        done = subprocess.run(  # nosec B603 B607 -- a fixed tool
            ["codesign", "--force", "--deep", "--keychain", str(keychain),
             "--sign", SIGNER, str(app)],
            capture_output=True, timeout=120, check=False)
        if not done.returncode:
            return
    subprocess.run(["codesign", "--force", "--deep", "--sign", "-",
                    str(app)],  # nosec B603 B607
                   capture_output=True, timeout=120, check=False)


def _swiftc() -> Optional[str]:
    """Apple's Swift compiler, from the Command Line Tools or Xcode, or
    None."""

    found = shutil.which("swiftc")
    if found:
        return found
    if _host() != "mac":
        return None
    try:
        done = subprocess.run(["xcrun", "--find", "swiftc"],  # nosec B603 B607
                              capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=30,
                              check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return (done.stdout.strip() or None) if done.returncode == 0 else None


# Siri, Shortcuts and Spotlight know an app by a list of its actions that
# only Xcode makes, as it builds the app. So where there is an Xcode, Flash.app
# is built by it, from the window and these; elsewhere it is the window alone.
SIRI_SOURCES = (Path(__file__).with_name("siri_actions.swift"),
                Path(__file__).with_name("siri_mac.swift"))
SIRI_MACOS = 14
ACTIONS = "Metadata.appintents"


def _macos() -> int:
    """This Mac's macOS, by its first number; 0 when it can't be told."""

    first = platform.mac_ver()[0].split(".")[0]
    return int(first) if first.isdigit() else 0


def _xcode() -> Optional[Path]:
    """The developer folder of an Xcode (not the Command Line Tools), the
    one chosen on this Mac first."""

    if _host() != "mac":
        return None
    chosen = ""
    try:
        chosen = subprocess.run(  # nosec B603 B607 -- a fixed tool
            ["xcode-select", "-p"], capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=30,
            check=False).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    apps = sorted(Path("/Applications").glob("Xcode*.app"), reverse=True)
    for folder in (*([Path(chosen)] if chosen else []),
                   *(a / "Contents" / "Developer" for a in apps)):
        if (folder / "usr" / "bin" / "xcodebuild").exists():
            return folder
    return None


def _xcode_project() -> str:
    """Flash.app as Xcode reads it: one app, of every Swift file in the
    folder Flash beside the project."""

    ids = {k: f"F1A5{n:020X}" for n, k in enumerate((
        "project", "target", "main", "products", "files", "app",
        "sources", "frameworks", "configs", "release", "app_configs",
        "app_release"), 1)}
    arch = "arm64" if platform.machine() == "arm64" else "x86_64"
    text = """// !$*UTF8*$!
{
  archiveVersion = 1;
  objectVersion = 77;
  rootObject = @project@;
  objects = {
    @project@ = {isa = PBXProject; buildConfigurationList = @configs@;
      compatibilityVersion = "Xcode 16.0"; mainGroup = @main@;
      productRefGroup = @products@; targets = (@target@);
      developmentRegion = en; knownRegions = (en, Base); };
    @main@ = {isa = PBXGroup; children = (@files@, @products@);
      sourceTree = "<group>"; };
    @products@ = {isa = PBXGroup; children = (@app@); name = Products;
      sourceTree = "<group>"; };
    @files@ = {isa = PBXFileSystemSynchronizedRootGroup; path = Flash;
      sourceTree = "<group>"; };
    @app@ = {isa = PBXFileReference; path = Flash.app;
      explicitFileType = wrapper.application; includeInIndex = 0;
      sourceTree = BUILT_PRODUCTS_DIR; };
    @target@ = {isa = PBXNativeTarget; name = Flash; productName = Flash;
      buildConfigurationList = @app_configs@;
      buildPhases = (@sources@, @frameworks@); buildRules = ();
      dependencies = (); fileSystemSynchronizedGroups = (@files@);
      productReference = @app@;
      productType = "com.apple.product-type.application"; };
    @sources@ = {isa = PBXSourcesBuildPhase; files = ();
      buildActionMask = 2147483647; runOnlyForDeploymentPostprocessing = 0; };
    @frameworks@ = {isa = PBXFrameworksBuildPhase; files = ();
      buildActionMask = 2147483647; runOnlyForDeploymentPostprocessing = 0; };
    @configs@ = {isa = XCConfigurationList; defaultConfigurationName = Release;
      buildConfigurations = (@release@); };
    @app_configs@ = {isa = XCConfigurationList;
      defaultConfigurationName = Release;
      buildConfigurations = (@app_release@); };
    @release@ = {isa = XCBuildConfiguration; name = Release;
      buildSettings = {SDKROOT = macosx; }; };
    @app_release@ = {isa = XCBuildConfiguration; name = Release;
      buildSettings = {
        PRODUCT_NAME = Flash;
        PRODUCT_BUNDLE_IDENTIFIER = app.flash.open;
        GENERATE_INFOPLIST_FILE = YES;
        INFOPLIST_KEY_CFBundleDisplayName = Flash;
        MACOSX_DEPLOYMENT_TARGET = 14.0;
        SUPPORTED_PLATFORMS = macosx;
        SUPPORTS_MACCATALYST = NO;
        ARCHS = @ARCH@;
        SWIFT_VERSION = 5.0;
        SWIFT_COMPILATION_MODE = wholemodule;
        SWIFT_OPTIMIZATION_LEVEL = "-O";
        SWIFT_ACTIVE_COMPILATION_CONDITIONS = FLASH_SIRI;
        CODE_SIGNING_ALLOWED = NO;
        ENABLE_HARDENED_RUNTIME = NO;
        ENABLE_APP_SANDBOX = NO;
      }; };
  };
}
"""
    for name, put in (*ids.items(), ("ARCH", arch)):
        text = text.replace(f"@{name}@", put)
    return text


def _siri_build(work: Path, xcode: Path) -> Path:
    """Flash.app built by XCODE in WORK, with its list of actions for Siri.
    Only its program and that list are used."""

    source = work / "Flash"
    source.mkdir(parents=True)
    shutil.copyfile(WINDOW_SOURCE, source / "main.swift")
    for one in SIRI_SOURCES:
        shutil.copyfile(one, source / one.name)
    project = work / "Flash.xcodeproj"
    project.mkdir()
    (project / "project.pbxproj").write_text(_xcode_project(),
                                             encoding="utf-8")
    built = work / "built"
    done = subprocess.run(  # nosec B603 -- Apple's tool, Flash's own source
        [str(xcode / "usr" / "bin" / "xcodebuild"), "-project", str(project),
         "-target", NAME, "-sdk", "macosx", "-configuration", "Release",
         "build",
         f"SYMROOT={built}", f"OBJROOT={work / 'between'}"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=900, check=False,
        env={**os.environ, "DEVELOPER_DIR": str(xcode)})
    app = built / "Release" / f"{NAME}.app" / "Contents"
    if done.returncode or not (app / "Resources" / ACTIONS).is_dir():
        said = [line for line in (done.stdout + done.stderr).splitlines()
                if "error" in line.lower()]
        raise ShortcutError("Xcode would not build Flash.app for Siri: "
                            + ("\n".join(said)[-1500:] or "no reason given"))
    return app


def siri_status() -> dict:
    """Whether Siri, Shortcuts and Spotlight know Flash.app on this Mac,
    and what is missing when they don't, for Settings."""

    app = place()
    ready = (app / "Contents" / "Resources" / ACTIONS).is_dir()
    if ready:
        why = ""
    elif _macos() < SIRI_MACOS:
        why = f"It takes macOS {SIRI_MACOS} or later."
    elif _xcode() is None:
        why = ("It takes Xcode, free in the App Store: only Xcode can tell "
               "Siri what an app does. Install it, open it once, then "
               "start Flash again.")
    elif not app.exists():
        why = "Flash.app isn't made yet: run flash --shortcut."
    else:
        why = ("Xcode didn't build it. Open Xcode once so it can finish "
               "setting up, then press Build again.")
    return {"on": ready, "why": why, "can_build": not ready
            and app.exists() and _macos() >= SIRI_MACOS
            and _xcode() is not None}


def _window_stamp(base: list[str]) -> str:
    """What the window app is made from: its source and the command it runs."""

    # What macOS is told Flash asks for is in it too: a new one makes the
    # app again, or macOS ends the part of Flash that asks.
    return hashlib.sha256(
        WINDOW_SOURCE.read_bytes() + json.dumps(base).encode()
        + json.dumps(USAGE, sort_keys=True).encode()
        # Siri's part, and whether there is an Xcode to build it with: one
        # that is put in later makes the app again too.
        + (b"".join(f.read_bytes() for f in SIRI_SOURCES)
           if _macos() >= SIRI_MACOS and _xcode() is not None else b"")
    ).hexdigest()


def _with_siri(work: Path, contents: Path) -> bool:
    """The window with Siri's part, built by Xcode into CONTENTS. False
    where that can't be, with why kept in ~/.flash/siri-build.log: the
    window is then built without it, as ever."""

    log = FLASH_DIR / "siri-build.log"
    xcode = _xcode() if _macos() >= SIRI_MACOS else None
    if xcode is None:
        return False
    try:
        built = _siri_build(work, xcode)
        shutil.copytree(built / "Resources" / ACTIONS,
                        contents / "Resources" / ACTIONS)
        shutil.copyfile(built / "MacOS" / NAME, contents / "MacOS" / NAME)
        (contents / "MacOS" / NAME).chmod(0o755)
    except (ShortcutError, OSError, subprocess.SubprocessError) as exc:
        shutil.rmtree(contents / "Resources" / ACTIONS, ignore_errors=True)
        (contents / "MacOS" / NAME).unlink(missing_ok=True)
        log.write_text(str(exc), encoding="utf-8")
        return False
    log.unlink(missing_ok=True)
    return True


def _window_app(target: Path, base: list[str], swiftc: str) -> None:
    """Flash.app as a window of its own (window.swift): Flash's web UI in a
    native window, not a browser tab."""

    from . import workspace
    from .web import RUNNING_FILE

    work = FLASH_DIR / "window-build"
    shutil.rmtree(work, ignore_errors=True)
    contents = work / f"{NAME}.app" / "Contents"
    (contents / "MacOS").mkdir(parents=True)
    (contents / "Resources").mkdir()
    if not _with_siri(work / "siri", contents):
        arch = "arm64" if platform.machine() == "arm64" else "x86_64"
        done = subprocess.run(  # nosec B603 -- a fixed tool, Flash's source
            [swiftc, "-O", "-target", f"{arch}-apple-macos12.0",
             *[a for f in WINDOW_FRAMEWORKS for a in ("-framework", f)],
             str(WINDOW_SOURCE), "-o", str(contents / "MacOS" / NAME)],
            capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=600, check=False)
        if done.returncode:
            raise ShortcutError(
                "Swift would not build Flash's window: "
                + (done.stderr.strip()[-600:] or "no reason given")
            )
    (contents / "Resources" / "launch.json").write_text(json.dumps({
        "command": [*base, *OPEN], "log": str(FLASH_DIR / "launcher.log"),
        "status": str(FLASH_DIR / "launcher.status"),
        "running": str(workspace.store() / RUNNING_FILE),
    }), encoding="utf-8")
    shutil.copyfile(WEB / "flash.icns", contents / "Resources" / "Flash.icns")
    with open(contents / "Info.plist", "wb") as f:
        plistlib.dump({
            "CFBundleName": NAME, "CFBundleDisplayName": NAME,
            "CFBundleExecutable": NAME,
            "CFBundleIdentifier": "app.flash.open",
            "CFBundleIconFile": "Flash", "CFBundlePackageType": "APPL",
            "CFBundleSupportedPlatforms": ["MacOSX"],
            "CFBundleShortVersionString": "1.0", "CFBundleVersion": "1",
            "LSMinimumSystemVersion": f"{SIRI_MACOS}.0" if (
                contents / "Resources" / ACTIONS).is_dir() else "12.0",
            "NSHighResolutionCapable": True,
            **USAGE,
            "CFBundleURLTypes": [{"CFBundleURLName": "Flash link",
                                  "CFBundleURLSchemes": ["flash"]}],
        }, f)
    _sign(work / f"{NAME}.app")
    if target.exists():
        shutil.rmtree(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(work / f"{NAME}.app"), str(target))
    shutil.rmtree(work, ignore_errors=True)
    (FLASH_DIR / "window.stamp").write_text(
        _window_stamp(base), encoding="utf-8"
    )
    if Path(LSREGISTER).exists():
        subprocess.run([LSREGISTER, "-f", str(target)],  # nosec B603
                       capture_output=True, timeout=60, check=False)


def _mac(target: Path, argv: list[str]) -> None:
    base = argv[:-len(OPEN)] if argv[-len(OPEN):] == list(OPEN) else argv
    # A window of its own where Swift is there to build it (Apple's Command
    # Line Tools), else the applet that opens Flash in the browser.
    # FLASH_WINDOW=0 asks for the browser.
    swiftc = _swiftc() if os.environ.get("FLASH_WINDOW", "1") != "0" else None
    if swiftc:
        try:
            _window_app(target, base, swiftc)
            return
        except (ShortcutError, OSError, subprocess.SubprocessError):
            pass
    (FLASH_DIR / "window.stamp").unlink(missing_ok=True)
    if target.exists():
        shutil.rmtree(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    source = FLASH_DIR / "launcher.applescript"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text(_applescript(base), encoding="utf-8")
    done = subprocess.run(  # nosec B603 B607 -- a fixed tool
        ["osacompile", "-o", str(target), str(source)],
        capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=60, check=False)
    if done.returncode or not target.exists():
        raise ShortcutError("macOS would not make the Flash app: "
                            + (done.stderr.strip() or "no reason given"))
    contents = target / "Contents"
    # its own name, Flash's icon, no Dock icon while it runs, and flash://
    shutil.copyfile(WEB / "flash.icns", contents / "Resources" / "applet.icns")
    with open(contents / "Info.plist", "rb") as f:
        info = plistlib.load(f)
    info.update({
        "CFBundleName": NAME, "CFBundleDisplayName": NAME,
        "CFBundleIdentifier": "app.flash.open", "CFBundleIconFile": "applet",
        "CFBundlePackageType": "APPL",
        "CFBundleSupportedPlatforms": ["MacOSX"],
        "LSUIElement": True,
        "CFBundleURLTypes": [{"CFBundleURLName": "Flash link",
                              "CFBundleURLSchemes": ["flash"]}],
    })
    with open(contents / "Info.plist", "wb") as f:
        plistlib.dump(info, f)
    # The plist changed after osacompile signed it: sign it again (ad hoc,
    # as osacompile does), or Apple silicon will not open it. Then tell
    # Launch Services, so links find it now rather than at the next login.
    subprocess.run(["codesign", "--force", "--sign", "-",
                    str(target)],  # nosec B603 B607
                   capture_output=True, timeout=60, check=False)
    if Path(LSREGISTER).exists():
        subprocess.run([LSREGISTER, "-f", str(target)],  # nosec B603
                       capture_output=True, timeout=60, check=False)


def refresh() -> bool:
    """Make the shortcut again when what it would run has changed (a
    newer applet or script, or Flash moved), so a fix to it reaches it
    without anyone running --shortcut. Quiet, and never in the way: True
    when it was made again."""

    if not place().exists():
        return False
    if _host() != "mac":
        try:
            stamp = (FLASH_DIR / SHORTCUT_STAMP).read_text(encoding="utf-8")
        except OSError:
            stamp = ""
        try:
            if stamp == _shortcut_stamp() and entry().exists():
                return False
            install()
        # a shortcut is never worth failing over
        except Exception:  # noqa: BLE001
            return False
        return True
    source = FLASH_DIR / "launcher.applescript"
    base = base_command()
    try:
        stamp = (FLASH_DIR / "window.stamp").read_text(encoding="utf-8")
    except OSError:
        stamp = ""
    wants_window = os.environ.get("FLASH_WINDOW", "1") != "0"
    try:
        if stamp and stamp == _window_stamp(base) and wants_window:
            return False
        if (
            not stamp
            and source.read_text(encoding="utf-8") == _applescript(base)
            and (not wants_window or not _swiftc())
        ):
            return False
    except OSError:
        pass
    try:
        _mac(place(), [*base, *OPEN])
    # a shortcut is never worth failing over
    except Exception:  # noqa: BLE001
        return False
    return True


def _desktop_arg(arg: str) -> str:
    """ARG as a .desktop file's Exec line takes it: quoted when it has to
    be, with what is special inside quotes escaped, and % doubled."""

    arg = arg.replace("%", "%%")
    if arg and not any(c in arg for c in ' \t\n"\'\\><~|&;$*?#()`'):
        return arg
    for special in ("\\", '"', "`", "$"):
        arg = arg.replace(special, "\\" + special)
    # The file's own escapes come first: a backslash is written twice again.
    return '"' + arg.replace("\\", "\\\\") + '"'


def _linux(target: Path, argv: list[str]) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    quoted = " ".join(_desktop_arg(a) for a in argv)
    target.write_text(
        "[Desktop Entry]\nType=Application\n"
        f"Name={NAME}\nComment=Open Flash\n"
        f"Exec={quoted}\nIcon={_icon('flash-256.png')}\n"
        "Terminal=false\nCategories=Utility;Development;\n",
        encoding="utf-8")
    target.chmod(0o755)


def install() -> str:
    """Make the shortcut, or make it again. What was done, said."""

    target, argv = place(), command()
    if _host() != "mac":
        _write_entry()
    {"windows": _windows, "mac": _mac, "linux": _linux}[_host()](
        target, argv)
    if _host() != "mac":
        FLASH_DIR.mkdir(parents=True, exist_ok=True)
        (FLASH_DIR / SHORTCUT_STAMP).write_text(_shortcut_stamp(),
                                                encoding="utf-8")
    where = {"windows": "in the Start menu", "mac": "in ~/Applications",
             "linux": "in your applications menu"}[_host()]
    links = " It also opens flash:// links." if _host() == "mac" else ""
    from .web import opens_in_window
    if _host() == "mac":
        how = ("in a window of its own"
               if (FLASH_DIR / "window.stamp").exists() else "in your browser")
    else:
        how = (
            "in a window of its own"
            if opens_in_window()
            else "in your browser"
        )
    return f"Added {NAME} {where}: it opens Flash {how}.{links}"


def remove() -> str:
    target = place()
    if not target.exists():
        return f"There was no {NAME} shortcut to remove."
    if target.is_dir():
        if _host() == "mac" and Path(LSREGISTER).exists():
            subprocess.run([LSREGISTER, "-u", str(target)],  # nosec B603
                           capture_output=True, timeout=60, check=False)
        shutil.rmtree(target)
    else:
        target.unlink()
    for left in (entry(), FLASH_DIR / SHORTCUT_STAMP):
        left.unlink(missing_ok=True)
    return f"Removed the {NAME} shortcut."
