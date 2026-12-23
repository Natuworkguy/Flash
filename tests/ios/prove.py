"""What Apple's tools say on a real Mac, kept as samples."""

import subprocess
import sys
from pathlib import Path

out = Path(sys.argv[1])
out.mkdir(exist_ok=True)
for name, cmd in {
    "version": "xcodebuild -version",
    "select": "xcode-select -p",
    "sims": "xcrun simctl list -j",
    "ui": "xcrun simctl help ui",
    "xcresult": "xcrun xcresulttool help get test-results summary",
    "first": "xcodebuild -checkFirstLaunchStatus; echo $?",
    "prefs": "defaults export com.apple.dt.Xcode -",
    "man": "man xcodebuild | col -b",
    "devicectl": "xcrun devicectl list devices",
    "mcp": "xcrun --find mcpbridge; xcrun --find xcodeproj",
}.items():
    done = subprocess.run(cmd, shell=True, capture_output=True, text=True,
                          timeout=300, check=False)
    (out / f"{name}.txt").write_text(done.stdout + done.stderr)
    print("=====", name, done.returncode)
    print((done.stdout + done.stderr)[:3000])
