#!/bin/bash
# The shared Siri actions, checked against Apple's own frameworks.
xcodebuild -version; xcrun swiftc --version 2>&1 | head -2
f=flash/siri_actions.swift
try() { # name, sdk, target, flags
  echo "== $1"; xcrun --sdk "$2" swiftc -typecheck -parse-as-library -swift-version 5 -target "$3" "${@:4}" $f 2>&1 | grep -vE '^\s*$' | head -60; echo "exit ${PIPESTATUS[0]}"
}
try "mac" macosx arm64-apple-macos13.0
try "phone" iphonesimulator arm64-apple-ios17.0-simulator
try "mac tools" macosx arm64-apple-macos13.0 -D SIRI_TOOLS
try "phone tools" iphonesimulator arm64-apple-ios17.0-simulator -D SIRI_TOOLS
exit 0
