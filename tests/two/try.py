"""A Mac app and an iPhone build with one name and one link: which opens."""
import os
import plistlib
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

OUT = Path(sys.argv[1]).resolve()
OUT.mkdir(parents=True, exist_ok=True)
HOME = Path.home()
WORK = HOME / "two-work"
LS = ("/System/Library/Frameworks/CoreServices.framework/Frameworks/"
      "LaunchServices.framework/Support/lsregister")
MAC = HOME / "Applications" / "Flash.app"
LOG = HOME / "two-opened.log"


def run(*argv, show=True, **kw):
    done = subprocess.run([str(a) for a in argv], capture_output=True,
                          text=True, errors="replace", timeout=600, **kw)
    if show:
        print("$", " ".join(str(a) for a in argv)[:300])
        print((done.stdout + done.stderr)[-1500:].rstrip(), flush=True)
    return done


def swift(name, code):
    src = WORK / f"{name}.swift"
    src.write_text(code)
    run("swiftc", "-O", src, "-o", WORK / name)
    return WORK / name


def mac_app():
    c = MAC / "Contents"
    (c / "MacOS").mkdir(parents=True)
    src = WORK / "mac.swift"
    src.write_text('''
import Cocoa
class D: NSObject, NSApplicationDelegate {
  func log(_ s: String) { let p = NSHomeDirectory() + "/two-opened.log"
    let old = (try? String(contentsOfFile: p, encoding: .utf8)) ?? ""
    try? (old + s + "\\n").write(toFile: p, atomically: true, encoding: .utf8) }
  func applicationDidFinishLaunching(_ n: Notification) { log("mac app opened")
    DispatchQueue.main.asyncAfter(deadline: .now() + 6) { exit(0) } }
  func application(_ a: NSApplication, open urls: [URL]) { log("mac app got \\(urls)") }
}
let d = D(); NSApplication.shared.delegate = d; NSApplication.shared.run()
''')
    run("swiftc", src, "-o", c / "MacOS" / "Flash")
    with open(c / "Info.plist", "wb") as f:
        plistlib.dump({
            "CFBundleName": "Flash", "CFBundleDisplayName": "Flash",
            "CFBundleExecutable": "Flash", "CFBundlePackageType": "APPL",
            "CFBundleIdentifier": "app.flash.open", "CFBundleVersion": "1",
            "CFBundleShortVersionString": "1.0",
            "CFBundleURLTypes": [{"CFBundleURLName": "Flash link",
                                  "CFBundleURLSchemes": ["flash"]}]}, f)
    run("codesign", "--force", "--sign", "-", MAC)
    run(LS, "-f", MAC)


PBX = open(Path(__file__).with_name("phone.pbxproj")).read()


def phone(where, sdk="iphoneos", platform="iphoneos", bundle="com.natuworkguy.flash"):
    """An iPhone app as Xcode builds it, in WHERE as its derived data."""
    src = WORK / f"src-{sdk}"
    shutil.rmtree(src, ignore_errors=True)
    (src / "Flash").mkdir(parents=True)
    (src / "Flash" / "App.swift").write_text(
        'import SwiftUI\n@main struct A: App { var body: some Scene '
        '{ WindowGroup { Text("phone") } } }\n')
    (src / "Info.plist").write_bytes(plistlib.dumps({
        "CFBundleURLTypes": [{"CFBundleURLName": "flash.links",
                              "CFBundleURLSchemes": ["flash"]}]}))
    (src / "Flash.xcodeproj").mkdir()
    (src / "Flash.xcodeproj" / "project.pbxproj").write_text(
        PBX.replace("@SDK@", sdk).replace("@BUNDLE@", bundle))
    run("xcodebuild", "-project", src / "Flash.xcodeproj", "-target", "Flash",
        "-configuration", "Debug", "-sdk", sdk, "build",
        f"SYMROOT={where}/Build/Products", f"OBJROOT={where}/Build/Between")
    app = Path(where) / "Build" / "Products" / f"Debug-{platform}" / "Flash.app"
    run("codesign", "--force", "--sign", "-", app)
    print("built:", app, app.exists())
    return app


def registered(note):
    dump = run(LS, "-dump", show=False).stdout
    paths = sorted(set(re.findall(r"^path:\s+(.*Flash\.app)\b.*$", dump, re.M)))
    print(f"[{note}] registered:", *(paths or ["none"]), sep="\n    ", flush=True)
    return dump


def alerts(name):
    time.sleep(4)
    run("screencapture", "-x", OUT / f"{name}.png", show=False)
    run("osascript", "-e", 'tell application "System Events" to tell process '
        '"CoreServicesUIAgent" to get value of every static text of every window')
    run("killall", "CoreServicesUIAgent", show=False)


def attempt(name, *argv):
    LOG.unlink(missing_ok=True)
    print(f"\n=== {name}")
    run("killall", "Flash", show=False)
    run(*argv)
    alerts(name)
    print("->", LOG.read_text().strip() if LOG.exists() else "the Mac app did NOT open",
          flush=True)
    time.sleep(3)


def derived():
    """The same build where Xcode itself keeps it."""
    place = HOME / "Library/Developer/Xcode/DerivedData/Flash-abc"
    phone(place)
    time.sleep(45)
    registered("in Xcode's own DerivedData, 45 s later")
    run("mdfind", "kMDItemFSName == 'Flash.app'")
    noindex = HOME / "fresh" / "build.noindex"
    phone(noindex)
    time.sleep(45)
    registered("built in build.noindex, 45 s later")


def main():
    WORK.mkdir()
    run("sw_vers")
    run("mdutil", "-s", "/", "/System/Volumes/Data")
    who = swift("who", '''
import Cocoa
let u = URL(string: "flash://open")!
print("default:", NSWorkspace.shared.urlForApplication(toOpen: u)?.path ?? "none")
print("all:", NSWorkspace.shared.urlsForApplications(toOpen: u).map(\\.path))
print("by phone id:", NSWorkspace.shared.urlForApplication(withBundleIdentifier: "com.natuworkguy.flash")?.path ?? "none")
''')
    claim = swift("claim", '''
import Cocoa
let app = URL(fileURLWithPath: CommandLine.arguments[1])
NSWorkspace.shared.setDefaultApplication(at: app, toOpenURLsWithScheme: "flash") { e in print("claimed", e as Any); exit(0) }
RunLoop.main.run(until: Date().addingTimeInterval(20)); print("no answer")
''')
    mac_app()
    registered("Mac app alone")
    attempt("1-mac-alone-link", "open", "flash://open")
    built = HOME / "flash-ios" / "ios" / "build"
    app = phone(built)
    registered("right after xcodebuild")
    run("otool", "-l", app / "Flash", show=False)
    run("plutil", "-p", app / "Info.plist")
    time.sleep(45)
    registered("45 s later")
    run("mdfind", "kMDItemFSName == 'Flash.app'")
    run(who)
    attempt("2-link", "open", "flash://open")
    attempt("3-name", "open", "-a", "Flash")
    attempt("4-phone-by-path", "open", app)
    registered("after opening the phone build by path")
    run(LS, "-f", app)
    registered("after registering the phone build")
    run(who)
    attempt("5-link-both", "open", "flash://open")
    attempt("6-name-both", "open", "-a", "Flash")
    run(LS, "-f", MAC)
    attempt("7-name-mac-registered-last", "open", "-a", "Flash")
    run(LS, "-f", app)
    run(claim, MAC)
    run(who)
    attempt("8-link-claimed", "open", "flash://open")
    attempt("9-name-claimed", "open", "-a", "Flash")
    run(LS, "-u", app)
    registered("phone build unregistered")
    time.sleep(30)
    registered("30 s later")
    attempt("10-name-unregistered", "open", "-a", "Flash")
    hidden = built.with_name("build.noindex")
    built.rename(hidden)
    time.sleep(30)
    registered("moved to build.noindex")
    run("mdfind", "kMDItemFSName == 'Flash.app'")
    attempt("11-link-noindex", "open", "flash://open")
    attempt("12-name-noindex", "open", "-a", "Flash")
    derived()
    for sdk in ("iphonesimulator", "watchos"):
        try:
            other = phone(HOME / f"other-{sdk}", sdk, sdk)
            attempt(f"13-{sdk}-by-path", "open", other)
        except Exception as exc:  # noqa: BLE001
            print(sdk, exc)


main()
