import ActivityKit
import SwiftUI
import WidgetKit
struct Hand: ActivityAttributes { struct ContentState: Codable, Hashable {}; var server: String }
struct HandActivity: Widget {
    var body: some WidgetConfiguration {
        ActivityConfiguration(for: Hand.self) { context in
            HStack { Text("Just ask Siri"); Text(context.attributes.server).lineLimit(1) }
                .activityBackgroundTint(nil).widgetURL(URL(string: "flash://talk"))
        } dynamicIsland: { context in
            DynamicIsland {
                DynamicIslandExpandedRegion(.leading) { Text("F") }
                DynamicIslandExpandedRegion(.center) { Text("Flash on \(context.attributes.server)") }
            } compactLeading: { Text("F") } compactTrailing: { EmptyView() } minimal: { Text("F") }
                .widgetURL(URL(string: "flash://talk")).keylineTint(Color(red: 1, green: 0.48, blue: 0))
        }
    }
}
@MainActor func sync(_ server: String) {
    let up = Activity<Hand>.activities.filter { $0.activityState == .active }
    for old in up where old.attributes.server != server { Task { await old.end(nil, dismissalPolicy: .immediate) } }
    _ = try? Activity.request(attributes: Hand(server: server), content: ActivityContent(state: .init(), staleDate: nil))
}
