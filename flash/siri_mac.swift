// Siri's actions (siri_actions.swift) in Flash.app: how they reach the Flash on this Mac, and the phrases Siri knows
// them by here.
//
// Built into Flash.app, with window.swift, when the Mac has Xcode: only it makes the list of an app's actions that macOS
// reads (launcher.py). "Hey Siri, ask Flash" then works on the Mac, and the same actions are in Shortcuts and Spotlight.

import AppIntents
import AppKit
import Foundation

@MainActor
final class MacSiri: SiriFlash {
    /// ~/.flash/web/running.json: the link of the Flash that runs now, with its key.
    private let running: String
    /// Shows a chat in the window.
    private let show: (String) -> Void

    init(running: String, show: @escaping (String) -> Void) {
        self.running = running
        self.show = show
    }

    // Asking Flash ------------------------------------------------------------------------------------------------

    private func link() -> URLComponents? {
        guard let data = FileManager.default.contents(atPath: running),
              let found = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let text = found["url"] as? String else { return nil }
        return URLComponents(string: text)
    }

    /// BODY to PATH of Flash's own. Opened by Siri, this app may only just be starting Flash: waited for a while.
    private func post(_ path: String, _ body: [String: Any]) async throws -> [String: Any] {
        var refused = ""
        for n in 0..<20 {
            if n > 0 { try await Task.sleep(nanoseconds: 1_000_000_000) }
            guard var parts = link(), let token = parts.queryItems?.first(where: { $0.name == "token" })?.value else { continue }
            parts.path = path
            parts.queryItems = nil
            parts.fragment = nil
            guard let url = parts.url else { continue }
            var ask = URLRequest(url: url)
            ask.httpMethod = "POST"
            ask.timeoutInterval = 25
            ask.httpBody = try JSONSerialization.data(withJSONObject: body)
            ask.setValue("application/json", forHTTPHeaderField: "Content-Type")
            ask.setValue(token, forHTTPHeaderField: "X-Flash-Token")
            let answer: (Data, URLResponse)
            do { answer = try await URLSession.shared.data(for: ask) } catch let error as URLError
                where error.code == .cannotConnectToHost { continue }
            let said = (try? JSONSerialization.jsonObject(with: answer.0)) as? [String: Any] ?? [:]
            let code = (answer.1 as? HTTPURLResponse)?.statusCode ?? 0
            if code == 200 { return said }
            // An old link, from before Flash started again: the new one is on its way.
            if code == 401 || code == 403 { refused = "Flash turned this app away. Open Flash and try again."; continue }
            throw SiriProblem(said["error"] as? String ?? "Flash couldn't do that.")
        }
        throw SiriProblem(refused.isEmpty ? "Flash isn't running. Open Flash and try again." : refused)
    }

    private func command(_ name: String, arg: String = "", chat: String = "", _ more: [String: Any] = [:]) async throws
        -> [String: Any] {
        try await post("/api/command", more.merging(["name": name, "arg": arg, "chat": chat]) { _, new in new })
    }

    // What the actions ask for -----------------------------------------------------------------------------------

    var siriBlocked: String? { nil }

    var siriMayAnswer: Bool {
        let session = CGSessionCopyCurrentDictionary() as? [String: Any]
        return session?["CGSSessionScreenIsLocked"] as? Bool != true
    }

    func siriSend(_ words: String, chat: String) async throws -> String {
        if !chat.isEmpty, let sent = try? await post("/api/send", ["chat": chat, "text": words, "voice": true]) {
            return sent["chat"] as? String ?? chat
        }
        let sent = try await post("/api/send", ["text": words, "voice": true])
        guard let made = sent["chat"] as? String else { throw SiriProblem("Flash didn't start the chat. Try again.") }
        return made
    }

    func siriTurn(_ chat: String) async throws -> SiriTurn {
        let shown = try await command("chat-view", chat: chat)["chat"] as? [String: Any] ?? [:]
        return Self.turn(shown)
    }

    /// How a chat stands, from Flash's own record of it.
    nonisolated static func turn(_ chat: [String: Any]) -> SiriTurn {
        var turn = SiriTurn(working: chat["busy"] as? Bool == true || chat["queued"] as? Bool == true)
        let log = chat["log"] as? [[String: Any]] ?? []
        let answered = Set(log.filter { $0["type"] as? String == "answered" }.compactMap { $0["id"] as? String })
        if let ask = log.last(where: { $0["type"] as? String == "ask" }), let id = ask["id"] as? String,
           !answered.contains(id) {
            turn.ask = id
            if ask["own_screen"] as? Bool != true { turn.asks = ask["say"] as? String ?? "" }
        }
        // Only what came after their last words: never an older answer, when this one went wrong.
        for entry in log.reversed() {
            let text = entry["text"] as? String ?? ""
            switch entry["type"] as? String {
            case "user": return turn
            case "assistant" where !text.isEmpty: turn.reply = plain(text); return turn
            case "error" where turn.failed.isEmpty: turn.failed = plain(text)
            default: break
            }
        }
        return turn
    }

    /// Markdown as words, without the cues for Flash's own voice.
    nonisolated static func plain(_ text: String) -> String {
        var out = text
        for (find, put) in [(#"(?s)```.*?```"#, " "), (#"\[ ?[a-z][a-z :]{0,24} ?\](?!\()"#, ""),
                            (#"\[([^\]]+)\]\([^)]+\)"#, "$1"), (#"(?m)^\s*(#+|>|[-*]) +"#, ""),
                            (#"\*\*|__|`"#, "")] {
            out = out.replacingOccurrences(of: find, with: put, options: .regularExpression)
        }
        return out.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    func siriAnswer(_ ask: String, yes: Bool, chat: String) async throws {
        _ = try await post("/api/answer", ["id": ask, "answer": yes ? "y" : "n"])
    }

    /// Flash tells this Mac itself once it is done.
    func siriLeave(_ chat: String) {}

    func siriStop(_ chat: String) async throws { _ = try await command("stop", chat: chat) }

    private func every() async throws -> [[String: Any]] {
        try await command("chats-brief")["chats"] as? [[String: Any]] ?? []
    }

    func siriChats() async throws -> [SiriChat] {
        try await every().map { row in
            SiriChat(id: row["id"] as? String ?? "", title: row["title"] as? String ?? "",
                     reply: Self.plain(row["reply"] as? String ?? ""),
                     updated: Date(timeIntervalSince1970: row["updated"] as? Double ?? 0),
                     working: row["busy"] as? Bool == true, needsYou: row["asks"] as? Bool == true)
        }
    }

    func siriChatsToFind() async throws -> [SiriChat] { try await siriChats() }

    func siriOpen(chat: String) { show(chat) }

    func siriSparks() async throws -> [SiriSpark] {
        let rows = try await command("sparks")["sparks"] as? [[String: Any]] ?? []
        return rows.map { SiriSpark(id: $0["id"] as? String ?? "", name: $0["name"] as? String ?? "",
                                    title: $0["title"] as? String ?? "", doing: $0["activity"] as? String ?? "") }
    }

    func siriTell(_ spark: String, _ words: String) async throws {
        _ = try await command("team-chat-say", arg: "dm-" + spark, ["text": words, "reply_to": 0])
    }

    func siriBriefing() async throws -> [String] {
        let cards = try await command("briefing", arg: "open")["cards"] as? [[String: Any]] ?? []
        return cards.map { card in
            let head = ["label", "who"].compactMap { card[$0] as? String }.filter { !$0.isEmpty }.joined(separator: ", ")
            let title = card["title"] as? String ?? ""
            return head.isEmpty ? title : "\(head): \(title)"
        }
    }

    func siriFlows() async throws -> [(id: String, name: String)] {
        let rows = try await command("flows")["flows"] as? [[String: Any]] ?? []
        return rows.map { ($0["id"] as? String ?? "", $0["name"] as? String ?? "") }
    }

    func siriRun(flow: String) async throws { _ = try await command("flow-run", arg: flow) }

    func siriMusic(_ action: String) async throws -> String {
        let now = try await command("music-now")["now"] as? [String: Any]
        guard let was = now?["title"] as? String, !was.isEmpty else { return "" }
        let after = try await command("music-player", arg: action == "play" ? "resume" : action)["now"] as? [String: Any]
        let title = after?["title"] as? String ?? ""
        return title.isEmpty ? "the next one" : title
    }
}

extension SiriIndex {
    /// The chats in Spotlight, brought up to date now and every few minutes while this app is open.
    @MainActor
    static func keepFresh() {
        Task { @MainActor in
            while true {
                await refresh()
                try? await Task.sleep(nanoseconds: 180_000_000_000)
            }
        }
    }
}

/// The phrases Siri knows on a Mac, and what Spotlight offers for Flash.
struct FlashShortcuts: AppShortcutsProvider {
    static var appShortcuts: [AppShortcut] {
        AppShortcut(intent: AskFlashIntent(),
                    phrases: ["Ask \(.applicationName)", "Ask \(.applicationName) something",
                              "Tell \(.applicationName) something", "Have \(.applicationName) do something"],
                    shortTitle: "Ask Flash", systemImageName: "bolt.fill")
        AppShortcut(intent: CheckFlashIntent(),
                    phrases: ["Is \(.applicationName) done", "What is \(.applicationName) doing",
                              "Check on \(.applicationName)"],
                    shortTitle: "Is it done?", systemImageName: "checkmark.circle")
        AppShortcut(intent: StopFlashIntent(),
                    phrases: ["Stop \(.applicationName)"],
                    shortTitle: "Stop Flash", systemImageName: "stop.circle")
        AppShortcut(intent: TellSparkIntent(),
                    phrases: ["Tell \(\.$spark) in \(.applicationName)", "Message \(\.$spark) in \(.applicationName)"],
                    shortTitle: "Tell a spark", systemImageName: "sparkle")
        AppShortcut(intent: GetBriefingIntent(),
                    phrases: ["Get my \(.applicationName) briefing", "What's new in \(.applicationName)"],
                    shortTitle: "Briefing", systemImageName: "newspaper")
        AppShortcut(intent: RunFlowIntent(),
                    phrases: ["Run \(\.$flow) in \(.applicationName)"],
                    shortTitle: "Run a flow", systemImageName: "arrow.triangle.branch")
        AppShortcut(intent: FlashMusicIntent(),
                    phrases: ["\(\.$action) \(.applicationName) music"],
                    shortTitle: "Flash's music", systemImageName: "playpause.fill")
    }
}
