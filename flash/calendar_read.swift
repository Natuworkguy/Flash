// The events on a Mac's calendars, read for Flash without opening the Calendar app. Built by calendars.py and run
// as Flash's own child, so what macOS lets it see is Flash.app's (Calendars, in Privacy & Security).
//
//     calendar-read START END   ->  {"events": [{"calendar", "uid", "title", "start", "end", "all_day", ...}]}
//     calendar-read calendars   ->  {"calendars": [{"name", "writable"}]}
//
// START and END are seconds since 1970. Without access it says {"error": "...", "denied": true}, and Flash reads
// the calendars another way.
import EventKit
import Foundation

func say(_ value: [String: Any]) {
    if let data = try? JSONSerialization.data(withJSONObject: value), let text = String(data: data, encoding: .utf8) {
        print(text)
    }
    fflush(stdout)
}

// Whether it may read events: asked once, the first time, as Flash.app.
func access(_ store: EKEventStore) async -> Bool {
    let status = EKEventStore.authorizationStatus(for: .event)
    if #available(macOS 14.0, *) {
        if status == .fullAccess { return true }
        // A prior write-only grant is not enough to list events. Ask to
        // upgrade it instead of treating the existing grant as final.
        if status != .notDetermined && status != .writeOnly { return false }
        return (try? await store.requestFullAccessToEvents()) ?? false
    }
    if status == .authorized { return true }
    if status != .notDetermined { return false }
    return (try? await store.requestAccess(to: .event)) ?? false
}

@main
struct CalendarRead {
    static func main() async {
        let args = CommandLine.arguments
        let listing = args.count == 2 && args[1] == "calendars"
        var from = 0.0, to = 0.0
        if !listing {
            guard args.count >= 3, let start = Double(args[1]), let end = Double(args[2]), end >= start else {
                say(["error": "Give the start and the end, as seconds since 1970."])
                exit(2)
            }
            from = start
            to = end
        }
        let store = EKEventStore()
        guard await access(store) else {
            say(["error": "Flash may not read your calendars: System Settings > Privacy & Security > Calendars.",
                 "denied": true])
            exit(3)
        }
        if listing {
            let calendars = store.calendars(for: .event).map {
                ["name": $0.title, "writable": $0.allowsContentModifications] as [String: Any]
            }
            say(["calendars": calendars])
            return
        }
        let predicate = store.predicateForEvents(
            withStart: Date(timeIntervalSince1970: from), end: Date(timeIntervalSince1970: to), calendars: nil)
        var found: [[String: Any]] = []
        for event in store.events(matching: predicate) {
            found.append([
                "calendar": event.calendar?.title ?? "",
                // The uid the Calendar app knows it by, so it can be changed there too.
                "uid": event.calendarItemExternalIdentifier ?? event.eventIdentifier ?? "",
                "title": event.title ?? "",
                "start": event.startDate.timeIntervalSince1970,
                "end": (event.endDate ?? event.startDate).timeIntervalSince1970,
                "all_day": event.isAllDay,
                "location": event.location ?? "",
                "notes": event.notes ?? "",
                "attendees": (event.attendees ?? []).map { person -> [String: Any] in
                    let address = person.url.absoluteString
                    let email = address.hasPrefix("mailto:") ? String(address.dropFirst(7)) : ""
                    let status: String
                    switch person.participantStatus {
                    case .accepted: status = "accepted"
                    case .declined: status = "declined"
                    case .tentative: status = "tentative"
                    case .pending: status = "pending"
                    default: status = ""
                    }
                    return ["name": person.name ?? "", "email": email, "status": status]
                },
            ])
        }
        say(["events": found])
    }
}
