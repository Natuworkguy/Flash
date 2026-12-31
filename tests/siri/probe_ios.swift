// Every iPhone call Siri's part of a phone app makes, alone, to see that Apple's own compiler takes it.
import ActivityKit
import AppIntents
import CoreSpotlight
import EventKit
import SwiftUI
import UIKit

extension AskFlashIntent: LiveActivityIntent {}

enum Wrong: LocalizedError {
    case refused(String)
    var errorDescription: String? { if case .refused(let why) = self { return why }; return nil }
}
extension Wrong: CustomLocalizedStringResourceConvertible {
    var localizedStringResource: LocalizedStringResource { "\(errorDescription ?? "Flash couldn't do that.")" }
}

struct Seen: ViewModifier {
    let id: String
    func body(content: Content) -> some View {
        content.userActivity("com.example.chat", isActive: true) { activity in
            activity.title = "x"
            activity.isEligibleForHandoff = false
            activity.isEligibleForSearch = false
            if #available(iOS 18.2, *) {
                activity.appEntityIdentifier = EntityIdentifier(for: ChatEntity.self, identifier: id)
            }
        }
    }
}

struct AtHandProbe: ActivityAttributes {
    struct ContentState: Codable, Hashable { var on = true }
    var server = ""
}
@MainActor func hand() async {
    guard ActivityAuthorizationInfo().areActivitiesEnabled else { return }
    let end = Date().addingTimeInterval(8 * 3600)
    _ = try? Activity.request(attributes: AtHandProbe(server: "x"), content: .init(state: .init(), staleDate: end))
    for one in Activity<AtHandProbe>.activities { await one.end(nil, dismissalPolicy: .immediate) }
}

enum OnOff: String, AppEnum {
    case on, off
    static let typeDisplayRepresentation = TypeDisplayRepresentation(name: "Switch")
    static let caseDisplayRepresentations: [OnOff: DisplayRepresentation] = [.on: "On", .off: "Off"]
}
#if SIRI_TOOLS
@AppIntent(.tool)
#endif
struct TalkProbe: AppIntent {
    static let title: LocalizedStringResource = "Talk to Flash"
    static let description = IntentDescription("Opens the app and talks.")
    static let openAppWhenRun = true
    @Parameter(title: "Turn", description: "On or off.", default: .on) var state: OnOff
    @MainActor func perform() async throws -> some IntentResult { .result() }
}

struct FlashShortcuts: AppShortcutsProvider {
    static var appShortcuts: [AppShortcut] {
        AppShortcut(intent: AskFlashIntent(), phrases: ["Ask \(.applicationName)", "Tell \(.applicationName) something"],
                    shortTitle: "Ask Flash", systemImageName: "bolt.fill")
        AppShortcut(intent: TellSparkIntent(),
                    phrases: ["Tell \(\.$spark) in \(.applicationName)", "Message \(\.$spark) in \(.applicationName)"],
                    shortTitle: "Tell a spark", systemImageName: "sparkle")
        AppShortcut(intent: RunFlowIntent(), phrases: ["Run \(\.$flow) in \(.applicationName)"],
                    shortTitle: "Run a flow", systemImageName: "arrow.triangle.branch")
        AppShortcut(intent: FlashMusicIntent(), phrases: ["\(\.$action) \(.applicationName) music"],
                    shortTitle: "Flash's music", systemImageName: "playpause.fill")
        AppShortcut(intent: TalkProbe(), phrases: ["Turn \(.applicationName) tunnel \(\.$state)"],
                    shortTitle: "Tunnel", systemImageName: "network")
    }
}

@MainActor final class Reminding {
    let store = EKEventStore()
    var may = EKEventStore.authorizationStatus(for: .reminder) == .fullAccess
    var refused: Bool { [.denied, .restricted, .writeOnly].contains(EKEventStore.authorizationStatus(for: .reminder)) }
    func add() async throws {
        may = (try? await store.requestFullAccessToReminders()) ?? false
        let every: [EKReminder] = await withCheckedContinuation { done in
            store.fetchReminders(matching: store.predicateForReminders(in: nil)) { done.resume(returning: $0 ?? []) }
        }
        for one in every where one.url?.scheme == "flash" && !one.isCompleted { try store.remove(one, commit: true) }
        guard let list = store.defaultCalendarForNewReminders() else { return }
        let reminder = EKReminder(eventStore: store)
        reminder.title = "x"; reminder.calendar = list; reminder.url = URL(string: "flash://reminder/1")
        reminder.dueDateComponents = Calendar.current.dateComponents([.year, .month, .day, .hour, .minute], from: Date())
        reminder.addAlarm(EKAlarm(absoluteDate: Date()))
        try store.save(reminder, commit: true)
    }
}

@main struct ProbeApp: App {
    init() { Task { @MainActor in FlashShortcuts.updateAppShortcutParameters(); await SiriIndex.refresh() } }
    var body: some Scene {
        WindowGroup { VStack { Text("x").modifier(Seen(id: "1")); ShortcutsLink().shortcutsLinkStyle(.automaticOutline) } }
    }
}
