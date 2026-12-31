#!/bin/bash
# The Siri actions, checked against Apple's own frameworks.
xcodebuild -version; xcrun swiftc --version 2>&1 | head -2
try() { # name, sdk, target, files and flags
  echo "== $1"; xcrun --sdk "$2" swiftc -typecheck -swift-version 5 -target "$3" "${@:4}" 2>&1 | grep -E 'error|warning|note' | sort -u | head -40; echo "exit ${PIPESTATUS[0]}"
}
f=flash/siri_actions.swift
try "phone" iphonesimulator arm64-apple-ios17.0-simulator -parse-as-library $f tests/siri/probe_ios.swift
try "phone tools" iphonesimulator arm64-apple-ios17.0-simulator -parse-as-library -D SIRI_TOOLS $f tests/siri/probe_ios.swift
bash tests/siri/app.sh
exit 0
