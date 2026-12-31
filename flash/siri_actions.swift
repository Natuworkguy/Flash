// What Siri, Shortcuts and Spotlight can ask of Flash, on an iPhone, an iPad, a Mac and an Apple Watch.
//
// The same file is in Flash (flash/siri_actions.swift, built into Flash.app) and in its iPhone and watch apps, so every
// device takes the same words: keep them alike. The app it is in says how Flash is reached (SiriFlash).
//
// From iOS and macOS 27.3, Siri picks these by itself from what somebody says, however they say it (tools, below):
// nobody has to know a phrase, or whether a thing is Siri's to do or Flash's. Before that, and on a watch, they answer
// to the phrases each app lists, and are actions in Shortcuts.

import AppIntents
import CoreTransferable
import Foundation
#if !os(watchOS)
import CoreSpotlight
#endif

// How Flash is reached ------------------------------------------------------------------------------------------------

struct SiriChat: Sendable, Equatable {
    var id: String
    var title: String
    /// The last thing Flash said in it, as words.
    var reply = ""
    var updated = Date.distantPast
    var working = false
    var needsYou = false
}

struct SiriSpark: Sendable, Equatable {
    var id: String
    var name: String
    var title = ""
    var doing = ""
}

/// How a chat stands: at work, done with a reply, or waiting on a yes or no.
struct SiriTurn: Sendable, Equatable {
    var working = false
    var reply = ""
    /// What Flash asks, by its id, and as it is said out loud: "" when it is for the app's own screen.
    var ask = ""
    var asks = ""
    var failed = ""
}

/// The app these actions are in, as they need it.
@MainActor
protocol SiriFlash: AnyObject {
    /// Why Flash can't be asked anything yet ("Open Flash and pair it first."), or nil.
    var siriBlocked: String? { get }
    /// Whether a yes may be given here and now: not while the device is locked.
    var siriMayAnswer: Bool { get }
    /// Sends WORDS, in CHAT or a new one; the chat's id.
    func siriSend(_ words: String, chat: String) async throws -> String
    func siriTurn(_ chat: String) async throws -> SiriTurn
    func siriAnswer(_ ask: String, yes: Bool, chat: String) async throws
    /// Flash goes on after Siri has stopped waiting: the app rings when the reply is there.
    func siriLeave(_ chat: String)
    func siriStop(_ chat: String) async throws
    func siriChats() async throws -> [SiriChat]
    /// The same chats, each with its last reply, for Spotlight: none about the user's health, none private.
    func siriChatsToFind() async throws -> [SiriChat]
    func siriOpen(chat: String)
    func siriSparks() async throws -> [SiriSpark]
    func siriTell(_ spark: String, _ words: String) async throws
    func siriBriefing() async throws -> [String]
    func siriFlows() async throws -> [(id: String, name: String)]
    func siriRun(flow: String) async throws
    /// play, pause, next or previous; what plays then, or "".
    func siriMusic(_ action: String) async throws -> String
}

enum Siri {
    @MainActor static weak var app: (any SiriFlash)?

    /// The app, ready to ask Flash. Opened out of sight by Siri, it may still be setting itself up.
    @MainActor
    static func flash() async throws -> any SiriFlash {
        for _ in 0..<40 where app == nil { try? await Task.sleep(nanoseconds: 100_000_000) }
        guard let app else { throw SiriProblem("Flash is still starting. Try again in a moment.") }
        if let why = app.siriBlocked { throw SiriProblem(why) }
        return app
    }

    /// REPLY as Siri says it: the start of a long one, whole sentences only. The rest is in the app.
    static func spoken(_ reply: String, most: Int = 420) -> String {
        let text = reply.split(whereSeparator: \.isNewline).joined(separator: " ")
            .trimmingCharacters(in: .whitespaces)
        guard text.count > most else { return text }
        let start = String(text.prefix(most))
        let ends = start.lastIndex { ".!?".contains($0) }
        let cut = ends.map { String(start[...$0]) } ?? start + "…"
        return cut + " The rest is in Flash."
    }

    // The conversation with Flash that goes on through Siri ---------------------------------------------------

    /// Asked again within this long, it is the same chat: "and tomorrow?" means what it did a moment ago.
    static let goesOn: TimeInterval = 5 * 60

    static func lastChat(now: Date = Date(), in store: UserDefaults = .standard) -> String {
        let at = store.double(forKey: "siri.at")
        let ago = now.timeIntervalSince1970 - at
        return ago >= 0 && ago < goesOn ? store.string(forKey: "siri.chat") ?? "" : ""
    }

    static func keep(_ chat: String, now: Date = Date(), in store: UserDefaults = .standard) {
        store.set(chat, forKey: "siri.chat")
        store.set(now.timeIntervalSince1970, forKey: "siri.at")
    }
}

struct SiriProblem: Error, CustomLocalizedStringResourceConvertible {
    let words: String
    init(_ words: String) { self.words = words }
    var localizedStringResource: LocalizedStringResource { "\(words)" }
}

extension AppIntent {
    /// Waits for Flash's reply in CHAT, SECONDS at most: iOS gives an action half a minute. A yes or no Flash needs
    /// on the way is asked here, by Siri, out loud or on screen, and handed back to it.
    @MainActor
    func hearOut(_ chat: String, _ flash: any SiriFlash, seconds: TimeInterval = 24) async throws -> SiriTurn {
        var until = Date().addingTimeInterval(seconds)
        try await Task.sleep(nanoseconds: 700_000_000)
        while true {
            let turn = try await flash.siriTurn(chat)
            if !turn.ask.isEmpty {
                guard !turn.asks.isEmpty, flash.siriMayAnswer, #available(iOS 18.0, macOS 15.0, watchOS 11.0, *) else {
                    return turn
                }
                let asked = Date()
                let yes = await saysYes(to: turn.asks)
                try await flash.siriAnswer(turn.ask, yes: yes, chat: chat)
                // Their thinking it over isn't Flash's time.
                until = until.addingTimeInterval(Date().timeIntervalSince(asked))
                try await Task.sleep(nanoseconds: 700_000_000)
                continue
            }
            if !turn.working || Date() >= until { return turn }
            try await Task.sleep(nanoseconds: 1_000_000_000)
        }
    }

    @available(iOS 18.0, macOS 15.0, watchOS 11.0, *)
    @MainActor
    private func saysYes(to question: String) async -> Bool {
        do {
            // Anything but a clear yes is a no: closing Siri, silence, "wait".
            try await requestConfirmation(actionName: .go, dialog: IntentDialog(stringLiteral: question))
            return true
        } catch { return false }
    }

    /// What Siri says once it has heard Flash out: the reply, or how it stands.
    @MainActor
    func told(_ turn: SiriTurn, _ chat: String, _ flash: any SiriFlash) -> (value: String, said: String) {
        if !turn.ask.isEmpty {
            flash.siriLeave(chat)
            return ("", "Flash needs a yes or no from you first. It's waiting in the app.")
        }
        if turn.working {
            flash.siriLeave(chat)
            return ("", "Flash is still on it. You'll get a notification when it's done.")
        }
        if !turn.failed.isEmpty { return ("", turn.failed) }
        if turn.reply.isEmpty { return ("", "Done.") }
        return (turn.reply, Siri.spoken(turn.reply))
    }
}

// What there is to talk about -----------------------------------------------------------------------------------------

/// One of the chats with Flash. In Spotlight, so "what did Flash say about the budget" finds it.
struct ChatEntity: AppEntity {
    static let typeDisplayRepresentation: TypeDisplayRepresentation = "Flash Chat"
    static let defaultQuery = ChatQuery()

    let id: String
    @Property(title: "Title") var title: String
    @Property(title: "Flash's Last Reply") var reply: String
    @Property(title: "Last Used") var updated: Date
    @Property(title: "Flash Is Working on It") var working: Bool
    @Property(title: "Waiting for a Yes or No") var needsYou: Bool

    init(_ chat: SiriChat) {
        id = chat.id
        title = chat.title
        reply = chat.reply
        updated = chat.updated
        working = chat.working
        needsYou = chat.needsYou
    }

    var displayRepresentation: DisplayRepresentation {
        let below = reply.isEmpty ? "Chat with Flash" : String(reply.prefix(140))
        return DisplayRepresentation(title: "\(title)", subtitle: "\(below)")
    }

    /// The chat as another app takes it, for "send this to Sam".
    var words: String { reply.isEmpty ? title : reply }
}

extension ChatEntity: Transferable {
    static var transferRepresentation: some TransferRepresentation {
        ProxyRepresentation(exporting: \ChatEntity.words)
    }
}

struct ChatQuery: EntityStringQuery {
    @MainActor
    func entities(for identifiers: [String]) async throws -> [ChatEntity] {
        try await Siri.flash().siriChats().filter { identifiers.contains($0.id) }.map(ChatEntity.init)
    }

    @MainActor
    func entities(matching string: String) async throws -> [ChatEntity] {
        try await Siri.flash().siriChats().filter {
            $0.title.localizedStandardContains(string) || $0.reply.localizedStandardContains(string)
        }.map(ChatEntity.init)
    }

    @MainActor
    func suggestedEntities() async throws -> [ChatEntity] {
        try await Siri.flash().siriChats().prefix(20).map(ChatEntity.init)
    }
}

#if !os(watchOS)
@available(iOS 18.0, macOS 15.0, *)
extension ChatEntity: IndexedEntity {
    var attributeSet: CSSearchableItemAttributeSet {
        let set = CSSearchableItemAttributeSet(contentType: .text)
        set.displayName = title
        set.contentDescription = reply
        set.contentModificationDate = updated
        set.keywords = ["Flash", "chat"]
        return set
    }
}

/// The chats Spotlight and Siri can find by what was said in them. On the device alone, and only while it is switched on.
enum SiriIndex {
    static let name = "flash.chats"
    static let setting = "siriFindsChats"
    static let most = 200

    static var on: Bool { UserDefaults.standard.object(forKey: setting) as? Bool ?? true }

    @MainActor private static var kept: [SiriChat] = []
    @MainActor private static var busy = false

    /// What changed since last time, put in; what has gone, taken out.
    @MainActor
    static func refresh() async {
        guard #available(iOS 18.0, macOS 15.0, *), !busy else { return }
        busy = true
        defer { busy = false }
        guard on else { await clear(); return }
        guard let app = Siri.app, app.siriBlocked == nil,
              let found = try? await app.siriChatsToFind().prefix(most) else { return }
        let index = CSSearchableIndex(name: name)
        let gone = Set(kept.map(\.id)).subtracting(found.map(\.id))
        if !gone.isEmpty {
            try? await index.deleteAppEntities(identifiedBy: Array(gone), ofType: ChatEntity.self)
        }
        let fresh = found.filter { !kept.contains($0) }
        if !fresh.isEmpty { try? await index.indexAppEntities(fresh.map(ChatEntity.init)) }
        kept = Array(found)
    }

    /// Everything out: switched off, or signed out of that Flash.
    @MainActor
    static func clear() async {
        kept = []
        guard #available(iOS 18.0, macOS 15.0, *) else { return }
        try? await CSSearchableIndex(name: name).deleteAllSearchableItems()
    }
}

#endif

/// One of the user's sparks: the helpers that work for them on Flash, each with a name of its own.
struct SparkEntity: AppEntity {
    static let typeDisplayRepresentation: TypeDisplayRepresentation = "Spark"
    static let defaultQuery = SparkQuery()

    let id: String
    @Property(title: "Name") var name: String
    @Property(title: "Role") var role: String
    @Property(title: "Doing Now") var doing: String

    init(_ spark: SiriSpark) {
        id = spark.id
        name = spark.name
        role = spark.title
        doing = spark.doing
    }

    var displayRepresentation: DisplayRepresentation {
        DisplayRepresentation(title: "\(name)", subtitle: "\(role.isEmpty ? "Spark" : role)")
    }
}

struct SparkQuery: EntityStringQuery {
    @MainActor
    func entities(for identifiers: [String]) async throws -> [SparkEntity] {
        try await Siri.flash().siriSparks().filter { identifiers.contains($0.id) }.map(SparkEntity.init)
    }

    @MainActor
    func entities(matching string: String) async throws -> [SparkEntity] {
        try await Siri.flash().siriSparks().filter {
            $0.name.localizedStandardContains(string) || $0.title.localizedStandardContains(string)
        }.map(SparkEntity.init)
    }

    @MainActor
    func suggestedEntities() async throws -> [SparkEntity] {
        try await Siri.flash().siriSparks().map(SparkEntity.init)
    }
}

/// One of Flash's flows, by its name.
struct FlowEntity: AppEntity {
    let id: String
    let name: String

    static let typeDisplayRepresentation = TypeDisplayRepresentation(name: "Flow")
    static let defaultQuery = FlowQuery()
    var displayRepresentation: DisplayRepresentation { DisplayRepresentation(title: "\(name)") }
}

struct FlowQuery: EntityStringQuery {
    @MainActor
    func all() async throws -> [FlowEntity] {
        try await Siri.flash().siriFlows().map { FlowEntity(id: $0.id, name: $0.name) }
    }

    func entities(for identifiers: [String]) async throws -> [FlowEntity] {
        try await all().filter { identifiers.contains($0.id) }
    }

    func entities(matching string: String) async throws -> [FlowEntity] {
        try await all().filter { $0.name.localizedStandardContains(string) }
    }

    func suggestedEntities() async throws -> [FlowEntity] {
        try await all()
    }
}

// What can be asked ---------------------------------------------------------------------------------------------------

/// Anything at all, asked of Flash.
#if SIRI_TOOLS
@AppIntent(.tool)
#endif
struct AskFlashIntent: AppIntent {
    static let title: LocalizedStringResource = "Ask Flash"
    static let description = IntentDescription("""
        Hands a question or a job to Flash, the person's own assistant that runs on their computer, and gives back its \
        reply. Flash can work with their files, code, projects, email and documents there, search and research the web, \
        write and make things, use the programs on that computer and their home, and remembers earlier chats. Pass on \
        everything they asked for, in their words. Asked again within a few minutes, it goes on in the same chat.
        """)

    @Parameter(title: "Question", description: "The question or the job, whole, in the person's own words.",
               requestValueDialog: "What should I ask Flash?")
    var question: String

    @Parameter(title: "Chat", description: "The earlier chat to go on in, only when they mean one. Leave it out otherwise.")
    var chat: ChatEntity?

    static var parameterSummary: some ParameterSummary {
        Summary("Ask Flash \(\.$question)") { \.$chat }
    }

    @MainActor
    func perform() async throws -> some IntentResult & ReturnsValue<String> & ProvidesDialog {
        let flash = try await Siri.flash()
        let id = try await flash.siriSend(question, chat: chat?.id ?? Siri.lastChat())
        Siri.keep(id)
        let turn = try await hearOut(id, flash)
        let (value, said) = told(turn, id, flash)
        Siri.keep(id)
        return .result(value: value, dialog: IntentDialog(stringLiteral: said))
    }
}

/// "Is Flash done yet?"
#if SIRI_TOOLS
@AppIntent(.tool)
#endif
struct CheckFlashIntent: AppIntent {
    static let title: LocalizedStringResource = "Check on Flash"
    static let description = IntentDescription("""
        Says what Flash is working on now, what waits for the person's yes or no, and, once nothing is left running, the \
        last reply Flash gave to something asked through Siri. For "is it done yet" and "what is Flash doing".
        """)

    @MainActor
    func perform() async throws -> some IntentResult & ReturnsValue<String> & ProvidesDialog {
        let flash = try await Siri.flash()
        let chats = try await flash.siriChats()
        let waits = chats.filter(\.needsYou), works = chats.filter { $0.working && !$0.needsYou }
        var said: [String] = []
        if !waits.isEmpty { said.append("Waiting for your yes or no: \(Self.list(waits)).") }
        if !works.isEmpty { said.append("Working on \(Self.list(works)).") }
        var value = said.joined(separator: " ")
        let last = Siri.lastChat()
        if !last.isEmpty, !chats.contains(where: { $0.id == last && ($0.working || $0.needsYou) }),
           let turn = try? await flash.siriTurn(last) {
            // Not among the chats, or it has moved on since they were listed.
            let how = !turn.ask.isEmpty ? "Flash needs a yes or no from you. It's waiting in the app."
                : turn.working ? "Flash is still on what you asked." : Siri.spoken(turn.reply)
            if !how.isEmpty {
                said.append(how)
                value += (value.isEmpty ? "" : "\n") + (turn.ask.isEmpty && !turn.working ? turn.reply : how)
            }
        }
        if said.isEmpty { said = ["Flash isn't working on anything."]; value = said[0] }
        return .result(value: value, dialog: IntentDialog(stringLiteral: said.joined(separator: " ")))
    }

    static func list(_ chats: [SiriChat]) -> String {
        let named = chats.prefix(3).map(\.title)
        let more = chats.count - named.count
        return named.joined(separator: ", ") + (more > 0 ? " and \(more) more" : "")
    }
}

/// Stops what Flash is doing in a chat.
#if SIRI_TOOLS
@AppIntent(.tool)
#endif
struct StopFlashIntent: AppIntent {
    static let title: LocalizedStringResource = "Stop Flash"
    static let description = IntentDescription("""
        Stops the work Flash is doing in a chat. Without a chat: the one asked through Siri a moment ago, or the only one \
        at work.
        """)

    @Parameter(title: "Chat", description: "The chat to stop, when they name one.")
    var chat: ChatEntity?

    @MainActor
    func perform() async throws -> some IntentResult & ProvidesDialog {
        let flash = try await Siri.flash()
        let works = try await flash.siriChats().filter { $0.working || $0.needsYou }
        let last = Siri.lastChat()
        let which: SiriChat?
        if let chat {
            which = works.first { $0.id == chat.id }
        } else {
            which = works.first { $0.id == last } ?? (works.count == 1 ? works[0] : nil)
            if which?.id != last, !last.isEmpty, let turn = try? await flash.siriTurn(last), turn.working {
                try await flash.siriStop(last)
                return .result(dialog: "Stopped.")
            }
        }
        guard let which else {
            let said = works.isEmpty ? "Flash isn't working on anything."
                : "Flash is working on \(CheckFlashIntent.list(works)). Say which one to stop."
            return .result(dialog: IntentDialog(stringLiteral: said))
        }
        try await flash.siriStop(which.id)
        return .result(dialog: "Stopped \(which.title).")
    }
}

/// Opens a chat: what tapping one in Spotlight does, and "open that chat in Flash".
struct OpenChatIntent: OpenIntent {
    static let title: LocalizedStringResource = "Open Flash Chat"
    static let description = IntentDescription("Opens one of the person's chats with Flash in the app.")
    static let openAppWhenRun = true

    @Parameter(title: "Chat", requestValueDialog: "Which chat?")
    var target: ChatEntity

    @MainActor
    func perform() async throws -> some IntentResult {
        try await Siri.flash().siriOpen(chat: target.id)
        return .result()
    }
}

/// A message to one of the sparks.
#if SIRI_TOOLS
@AppIntent(.tool)
#endif
struct TellSparkIntent: AppIntent {
    static let title: LocalizedStringResource = "Tell a Spark"
    static let description = IntentDescription("""
        Sends a message to one of the person's sparks: the named helpers that work for them on Flash. The spark answers \
        later, in the app. Only for a spark, never for a person.
        """)

    @Parameter(title: "Spark", description: "The spark, by its name.", requestValueDialog: "Which spark?")
    var spark: SparkEntity

    @Parameter(title: "Message", description: "What to tell it, in the person's own words.",
               requestValueDialog: "What should I tell it?")
    var message: String

    static var parameterSummary: some ParameterSummary { Summary("Tell \(\.$spark) \(\.$message)") }

    @MainActor
    func perform() async throws -> some IntentResult & ProvidesDialog {
        try await Siri.flash().siriTell(spark.id, message)
        return .result(dialog: "Told \(spark.name).")
    }
}

/// Flash's briefing as text: what came in and what's coming up.
#if SIRI_TOOLS
@AppIntent(.tool)
#endif
struct GetBriefingIntent: AppIntent {
    static let title: LocalizedStringResource = "Get Flash's Briefing"
    static let description = IntentDescription("""
        Gives back Flash's briefing as text, one line for each card: what came in, what Flash and its sparks did, and \
        what waits for the person.
        """)

    @MainActor
    func perform() async throws -> some IntentResult & ReturnsValue<String> & ProvidesDialog {
        let lines = try await Siri.flash().siriBriefing()
        let text = lines.isEmpty ? "Nothing new in the briefing." : lines.joined(separator: "\n")
        return .result(value: text, dialog: IntentDialog(stringLiteral: Siri.spoken(
            lines.isEmpty ? text : lines.map { $0.hasSuffix(".") ? $0 : $0 + "." }.joined(separator: " "))))
    }
}

/// A flow started on Flash.
#if SIRI_TOOLS
@AppIntent(.tool)
#endif
struct RunFlowIntent: AppIntent {
    static let title: LocalizedStringResource = "Run a Flash Flow"
    static let description = IntentDescription("""
        Starts one of the person's Flash flows now, by its name. It runs on their computer; this doesn't wait for it to \
        finish.
        """)

    @Parameter(title: "Flow", description: "The flow, by its name.")
    var flow: FlowEntity

    static var parameterSummary: some ParameterSummary { Summary("Run \(\.$flow)") }

    @MainActor
    func perform() async throws -> some IntentResult & ProvidesDialog {
        try await Siri.flash().siriRun(flow: flow.id)
        return .result(dialog: "Started \(flow.name).")
    }
}

enum FlashMusicAction: String, AppEnum {
    case play, pause, next, previous

    static let typeDisplayRepresentation = TypeDisplayRepresentation(name: "Music Action")
    static let caseDisplayRepresentations: [FlashMusicAction: DisplayRepresentation] = [
        .play: "Play", .pause: "Pause", .next: "Skip to the next", .previous: "Go back to the last",
    ]
}

/// What plays on the computer Flash runs on.
#if SIRI_TOOLS
@AppIntent(.tool)
#endif
struct FlashMusicIntent: AppIntent {
    static let title: LocalizedStringResource = "Control What Flash Plays"
    static let description = IntentDescription("""
        Plays, pauses or skips the music Flash plays on the person's computer. Only for what plays there, never for music \
        on this device.
        """)

    @Parameter(title: "Action", description: "What to do with it.", default: .pause)
    var action: FlashMusicAction

    static var parameterSummary: some ParameterSummary { Summary("\(\.$action) what Flash plays") }

    @MainActor
    func perform() async throws -> some IntentResult & ProvidesDialog {
        let now = try await Siri.flash().siriMusic(action.rawValue)
        if now.isEmpty { return .result(dialog: "Nothing is playing on your computer.") }
        return .result(dialog: IntentDialog(stringLiteral: action == .pause ? "Paused." : "Playing \(now)."))
    }
}
