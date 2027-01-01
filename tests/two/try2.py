"""A Mac app and an iPhone build with one name and one link: which opens."""
import os
import plistlib
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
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
        print((done.stdout + done.stderr)[-1200:].rstrip(), flush=True)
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



FIND = "mdfind \"kMDItemFSName == 'Flash.app'\""
ONE = "L=" + LS + "\n" + FIND + """ | grep -E -- '-(iphone|watch)(os|simulator)/Flash.app$' | while read -r a; do "$L" -u "$a"; mv -v "$a" "${a%.app}.old"; done"""


def found(note, want=None):
    done = run("sh", "-c", FIND, show=False).stdout.split("\n")
    done = sorted(d for d in done if d)
    print(f"[{note}] Spotlight:", *(done or ["nothing"]), sep="\n    ", flush=True)
    registered(note)
    return done


def settle(count, seconds=100):
    for _ in range(seconds // 5):
        time.sleep(5)
        if len([d for d in run("sh", "-c", FIND, show=False).stdout.split("\n") if d]) >= count:
            break


def hide():
    """Old builds, hidden by the command he runs."""
    mac_app()
    phone(HOME / "flash-ios/ios/build")
    phone(HOME / "Library/Developer/Xcode/DerivedData/Flash-abc")
    phone(HOME / "my repos/flash-watch/watch/build", "watchos", "watchos")
    phone(HOME / "flash-ios/ios/build", "iphonesimulator", "iphonesimulator")
    settle(5)
    found("before")
    named("by name, before")
    if sys.argv[2] == "mv":
        print("$", ONE)
        print(run("sh", "-c", ONE, show=False).stdout)
    else:
        for old in run("sh", "-c", FIND + " | grep -v Applications/", show=False).stdout.splitlines():
            shutil.rmtree(old)
    named("by name, straight after")
    time.sleep(20)
    found("after")
    named("by name, 20 s later")
    print(run("sh", "-c", ONE, show=False).stdout or "(nothing the second time)")


def named(note):
    LOG.unlink(missing_ok=True)
    run("killall", "Flash", show=False)
    time.sleep(1)
    print("==", note)
    run("open", "-a", "Flash")
    time.sleep(4)
    print("->", LOG.read_text().strip() if LOG.exists() else "the Mac app did NOT open", flush=True)


def build():
    """The real watch project and a stand-in phone one, with the setting."""
    mac_app()
    if not shutil.which("xcodegen"):
        run("brew", "install", "xcodegen")
    watch = WORK / "flash-watch"
    run("git", "clone", "-q", "--depth", "1",
        "https://github.com/Natuworkguy/flash-watch", watch)
    run("git", "apply", ROOT / "tests/two/watch.patch", cwd=watch)
    old = watch / "watch/build/Build/Products/Debug-watchos/Flash.app"
    old.mkdir(parents=True)
    done = run("bash", "scripts/watch.sh", "check", cwd=watch)
    print("exit", done.returncode, "old build gone:", not old.exists())
    run("xcodebuild", "build", "-project", "FlashWatch.xcodeproj", "-scheme",
        "FlashWatch", "-configuration", "Debug", "-derivedDataPath", "build",
        "-quiet", "-destination", "generic/platform=watchOS",
        "CODE_SIGNING_ALLOWED=NO", cwd=watch / "watch")
    p = WORK / "phone"
    for name, code in (("App", 'import SwiftUI\n@main struct A: App { var body: some Scene { WindowGroup { Text("x") } } }'),
                       ("Wid", 'import WidgetKit\nimport SwiftUI\nstruct E: TimelineEntry { let date = Date() }\nstruct P: TimelineProvider { func placeholder(in c: Context) -> E { E() }\n func getSnapshot(in c: Context, completion: @escaping (E) -> Void) { completion(E()) }\n func getTimeline(in c: Context, completion: @escaping (Timeline<E>) -> Void) { completion(Timeline(entries: [E()], policy: .never)) } }\n@main struct W: Widget { var body: some WidgetConfiguration { StaticConfiguration(kind: "x", provider: P()) { _ in Text("x") } } }')):
        (p / name).mkdir(parents=True)
        (p / name / "Main.swift").write_text(code)
    (p / "Signing.xcconfig").write_text(
        "CONFIGURATION_BUILD_DIR = $(BUILD_DIR).noindex/$(CONFIGURATION)$(EFFECTIVE_PLATFORM_NAME)\n")
    (p / "project.yml").write_text(YML)
    run("xcodegen", "generate", "--quiet", cwd=p)
    derived = HOME / "Library/Developer/Xcode/DerivedData/Flash-abc"
    for dest in ("iOS", "iOS Simulator"):
        done = run("xcodebuild", "build", "-project", "Flash.xcodeproj", "-scheme", "Flash",
                   "-configuration", "Debug", "-derivedDataPath", derived, "-quiet",
                   "-destination", f"generic/platform={dest}", "CODE_SIGNING_ALLOWED=NO", cwd=p)
        print("exit", done.returncode)
    done = run("xcodebuild", "archive", "-project", "Flash.xcodeproj", "-scheme", "Flash",
               "-archivePath", WORK / "a.xcarchive", "-derivedDataPath", WORK / "arch", "-quiet",
               "-destination", "generic/platform=iOS", "CODE_SIGNING_ALLOWED=NO", cwd=p)
    print("archive exit", done.returncode)
    run("sh", "-c", f"find {WORK} {derived} -name '*.app' -o -name '*.appex' | grep -v Intermediates")
    time.sleep(75)
    found("75 s after the builds")


YML = """name: Flash
configFiles: {Debug: Signing.xcconfig, Release: Signing.xcconfig}
options: {deploymentTarget: {iOS: "17.0"}}
settings: {base: {SWIFT_VERSION: "5.0", GENERATE_INFOPLIST_FILE: "YES", ENABLE_PREVIEWS: "YES"}}
targets:
  Flash:
    type: application
    platform: iOS
    sources: [App]
    dependencies: [{target: FlashWidgets}]
    settings: {base: {PRODUCT_NAME: Flash, PRODUCT_BUNDLE_IDENTIFIER: com.natuworkguy.flash}}
    scheme: {}
  FlashWidgets:
    type: app-extension
    platform: iOS
    sources: [Wid]
    settings: {base: {PRODUCT_NAME: FlashWidgets, PRODUCT_BUNDLE_IDENTIFIER: com.natuworkguy.flash.widgets, SKIP_INSTALL: "YES"}}
    info: {path: Wid/Info.plist, properties: {NSExtension: {NSExtensionPointIdentifier: com.apple.widgetkit-extension}}}
"""


def links():
    """Another app has taken flash:// links: Flash.app takes them back."""
    who = swift("who", '''
import Cocoa
print("flash:// goes to:", NSWorkspace.shared.urlForApplication(toOpen: URL(string: "flash://open")!)?.path ?? "none")
''')
    take = swift("take", '''
import Cocoa
NSWorkspace.shared.setDefaultApplication(at: URL(fileURLWithPath: CommandLine.arguments[1]), toOpenURLsWithScheme: "flash") { e in print("taken", e as Any); exit(0) }
RunLoop.main.run(until: Date().addingTimeInterval(20)); print("no answer")
''')
    mac_app()
    rival = HOME / "Applications/Rival.app"
    shutil.copytree(MAC, rival)
    plist = rival / "Contents/Info.plist"
    info = plistlib.loads(plist.read_bytes())
    info.update({"CFBundleIdentifier": "test.rival", "CFBundleName": "Rival", "CFBundleDisplayName": "Rival"})
    plist.write_bytes(plistlib.dumps(info))
    run("codesign", "--force", "--sign", "-", rival)
    run(LS, "-f", rival)
    run(take, rival)
    run(who)
    # the real window, from this branch's window.swift
    sys.path.insert(0, str(ROOT))
    source = (ROOT / "flash/launcher.py").read_text()
    frameworks = re.search(r"WINDOW_FRAMEWORKS = \((.*?)\)", source, re.S).group(1)
    names = re.findall(r'"(\w+)"', frameworks)
    done = run("swiftc", "-O", "-target", "arm64-apple-macos12.0",
               *[a for f in names for a in ("-framework", f)],
               ROOT / "flash/window.swift", "-o", MAC / "Contents/MacOS/Flash")
    print("window.swift builds:", done.returncode == 0)
    (MAC / "Contents/Resources").mkdir(exist_ok=True)
    import json
    (MAC / "Contents/Resources/launch.json").write_text(json.dumps({
        "command": ["/bin/sleep", "60"], "log": str(WORK / "l.log"),
        "status": str(WORK / "l.status"), "running": str(WORK / "running.json")}))
    run("codesign", "--force", "--sign", "-", MAC)
    run(LS, "-f", MAC)
    run(who)
    run("open", MAC)
    time.sleep(8)
    run("pgrep", "-fl", "Applications/Flash.app")
    run(who)


WORK.mkdir()
run("sw_vers", "-productVersion")
{"hide": hide, "build": build, "links": links}[sys.argv[1]]()
