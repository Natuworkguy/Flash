#!/bin/bash
# Flash.app built with Siri's part, as launcher.py does it on a Mac with Xcode; and the app's own window as before.
xcode-select -p; xcodebuild -version
python3 - <<'P' 2>&1 | tail -60
import pathlib, sys, tempfile, time, subprocess
sys.path.insert(0, ".")
from flash import launcher
print("xcode", launcher._xcode(), "macos", launcher._macos())
work = pathlib.Path(tempfile.mkdtemp())
at = time.time()
try:
    app = launcher._siri_build(work / "siri", launcher._xcode())
except Exception as exc:
    print("FAILED", exc); sys.exit()
print("built in", round(time.time() - at), "s")
print(subprocess.run(["find", str(app)], capture_output=True, text=True).stdout)
P
