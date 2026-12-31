#!/bin/bash
# The iPhone's side in an app of its own, built as Xcode builds one.
command -v xcodegen >/dev/null || brew install -q xcodegen >/dev/null 2>&1
cd tests/siri/phone; xcodegen generate --quiet
xcodebuild -showBuildSettings -project Probe.xcodeproj -target Probe 2>/dev/null | grep -E 'XCODE_VERSION|COMPILATION_CONDITIONS|SDK_VERSION'
xcodebuild build -project Probe.xcodeproj -scheme Probe -configuration Debug -derivedDataPath build -destination 'generic/platform=iOS Simulator' CODE_SIGNING_ALLOWED=NO 2>&1 | grep -E 'error|warning:|BUILD' | sort -u | cut -c1-400 | head -60
app=build/Build/Products/Debug-iphonesimulator/Probe.app
find $app | head -40
python3 - "$app" <<'P'
import json, sys
d = json.load(open(sys.argv[1] + "/Metadata.appintents/extract.actionsdata"))
for name, a in sorted(d["actions"].items()):
    print(name, {k: v for k, v in a.items() if "ool" in k or "rait" in k or "rotocol" in k})
print(json.dumps(d.get("autoShortcuts"))[:1500])
P
