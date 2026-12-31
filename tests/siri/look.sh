#!/bin/bash
# What this Mac's Xcode knows of App Intents, and whether a plain swiftc
# build can carry them.
sw_vers; ls -d /Applications/Xcode*; xcodebuild -version; swift --version 2>&1
SDK=$(xcrun --sdk macosx --show-sdk-path); echo "$SDK"
IFACE=$(find "$SDK/System/Library/Frameworks/AppIntents.framework" -name 'arm64*-apple-macos.swiftinterface' | head -1); echo "$IFACE"
for w in ToolIntent "macro AppIntent" "macro AppEntity" LongRunningIntent IntentVisibility CancellableIntent SnippetRepresentableEntity searchInApp "requestChoice" "requestConfirmation" "supportedModes" "struct IntentModes" "indexAppEntities" "protocol IndexedEntity" "protocol EntityStringQuery" "allowedExecutionTargets" "protocol URLRepresentableEntity" "CardSnippet"; do echo "== $w"; grep -n -B3 -A4 "$w" "$IFACE" | head -30; done
ls "$SDK/System/Library/Frameworks" | grep -iE 'intent|siri|spotlight'
find "$(xcode-select -p)" -maxdepth 6 -iname '*AppIntentsTesting*' -o -maxdepth 6 -iname '*SiriEvaluations*' | head
P=$(xcrun --find appintentsmetadataprocessor); echo "$P"; "$P" --help 2>&1 | head -80
W=$(mktemp -d); cd "$W"
cat > a.swift <<'S'
import AppIntents
import Cocoa
struct Hello: AppIntent {
    static let title: LocalizedStringResource = "Say Hello"
    static let description = IntentDescription("Says hello.")
    @Parameter(title: "Name") var name: String
    func perform() async throws -> some IntentResult & ReturnsValue<String> { .result(value: "Hello " + name) }
}
struct Keys: AppShortcutsProvider {
    static var appShortcuts: [AppShortcut] {
        AppShortcut(intent: Hello(), phrases: ["Hello \(.applicationName)"], shortTitle: "Hello", systemImageName: "bolt")
    }
}
@main struct M { static func main() { NSApplication.shared.run() } }
S
TC=$(xcode-select -p)/Toolchains/XcodeDefault.xctoolchain
find "$TC" -name '*const_extract*' -o -name '*ConstValue*' | head
echo '["AnyResolverProviding","AppEntity","AppEnum","AppExtension","AppIntent","AppIntentsPackage","AppShortcutProviding","AppShortcutsProvider","DynamicOptionsProvider","EntityQuery","ExtensionPointDefining","IntentValueQuery","Resolver","TransientEntity","_AssistantIntentsProvider","_GenerativeFunctionExtractable","_IntentValueRepresentable"]' > protos.json
xcrun swiftc -parse-as-library -O -wmo -module-name Hello -target arm64-apple-macos13.0 -sdk "$SDK" -emit-const-values-path a.swiftconstvalues -Xfrontend -const-gather-protocols-file -Xfrontend protos.json a.swift -o Hello 2>&1 | tail -20
ls -la; head -c 1500 a.swiftconstvalues; echo
echo "$W/a.swift" > files.txt; echo "$W/a.swiftconstvalues" > consts.txt; mkdir -p out
"$P" --toolchain-dir "$TC" --module-name Hello --sdk-root "$SDK" --xcode-version "$(xcodebuild -version | awk '/Build version/{print $3}')" --platform-family macOS --deployment-target 13.0 --bundle-identifier app.flash.hello --output "$W/out" --target-triple arm64-apple-macos13.0 --binary-file "$W/Hello" --source-file-list "$W/files.txt" --swift-const-vals-list "$W/consts.txt" --force --compile-time-extraction --deployment-aware-processing 2>&1 | tail -20
find out -type f | head; head -c 3000 out/Metadata.appintents/extract.actionsdata; echo
