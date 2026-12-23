// Flash's hands and eyes in the iPhone simulator, with Apple's own UI
// testing. Built once as a UI test with no app of its own, it opens any
// app by its bundle id, says what is on screen, and taps, types and
// swipes for Flash. The Mac's mouse and keyboard are never touched.
//
// Flash and this talk through a folder both can read (a simulator's
// programs run on the Mac): ask-1.json, answer-1.json, ask-2.json and so
// on. It ends when a file called "stop" is there, or when nothing has
// been asked for a while. See simhands.py for the other side.

import UIKit
import XCTest

/// What UI testing complained of since the last question: said back
/// rather than ending the test.
final class Heard: @unchecked Sendable {
    static let shared = Heard()
    private let lock = NSLock()
    private var lines: [String] = []

    func add(_ line: String) {
        lock.lock()
        lines.append(line)
        lock.unlock()
    }

    func take() -> [String] {
        lock.lock()
        defer { lines = []; lock.unlock() }
        return lines
    }
}

struct Cannot: Error {
    let why: String
    init(_ why: String) { self.why = why }
}

final class FlashHands: XCTestCase {
    override func record(_ issue: XCTIssue) {
        Heard.shared.add(issue.compactDescription)
    }

    @MainActor
    func testServe() throws {
        continueAfterFailure = true
        let env = ProcessInfo.processInfo.environment
        guard let folder = env["HANDS_DIR"] else {
            throw XCTSkip("Flash starts this itself.")
        }
        Server(folder: URL(fileURLWithPath: folder),
               idle: TimeInterval(env["HANDS_IDLE"] ?? "") ?? 600).serve()
    }
}

/// One thing on screen, as a person would name it.
struct Thing {
    var kind = ""
    var label = ""
    var id = ""
    var value = ""
    var placeholder = ""
    var frame = CGRect.zero
    var enabled = true
    var selected = false
    /// On top of the app: a permission question, say.
    var over = false
    /// Where to touch it, when that is not its middle.
    var touch: CGPoint?

    var middle: CGPoint {
        touch ?? CGPoint(x: frame.midX, y: frame.midY)
    }

    var acts: Bool {
        !["text", "image", "bar", "other", "progress"].contains(kind)
    }

    var takesText: Bool {
        ["field", "secure field", "search field", "text view"].contains(kind)
    }

    func json(in screen: CGRect) -> [String: Any] {
        var out: [String: Any] = [
            "kind": kind,
            "at": [frame.minX, frame.minY, frame.width, frame.height]
                .map { ($0.isFinite ? Double($0) : 0).rounded() },
        ]
        if !label.isEmpty { out["label"] = label }
        if !id.isEmpty && id != label { out["id"] = id }
        if !value.isEmpty && value != label { out["value"] = value }
        if !placeholder.isEmpty && placeholder != label
            && placeholder != value { out["hint"] = placeholder }
        if !enabled { out["off"] = true }
        if selected { out["selected"] = true }
        if over { out["over"] = true }
        if !frame.intersects(screen) { out["away"] = true }
        return out
    }
}

@MainActor
final class Server {
    private let folder: URL
    private let idle: TimeInterval
    private var app: XCUIApplication?
    private let board = XCUIApplication(
        bundleIdentifier: "com.apple.springboard")
    /// What the last look found, by number, so "#4" is what Flash saw.
    private var things: [Thing] = []
    private var screen = CGRect(x: 0, y: 0, width: 390, height: 844)
    private var keyboard = CGRect.null

    init(folder: URL, idle: TimeInterval) {
        self.folder = folder
        self.idle = idle
    }

    // MARK: questions and answers

    func serve() {
        var next = 1
        var last = Date()
        write(["ready": true, "system": UIDevice.current.systemVersion],
              to: "ready.json")
        while !there("stop"), Date().timeIntervalSince(last) < idle {
            let asked = folder.appendingPathComponent("ask-\(next).json")
            guard let data = try? Data(contentsOf: asked),
                  let ask = (try? JSONSerialization.jsonObject(with: data))
                    as? [String: Any]
            else {
                pause(0.05)
                continue
            }
            write(answer(ask), to: "answer-\(next).json")
            try? FileManager.default.removeItem(at: asked)
            next += 1
            last = Date()
        }
    }

    private func there(_ name: String) -> Bool {
        FileManager.default.fileExists(
            atPath: folder.appendingPathComponent(name).path)
    }

    private func write(_ what: [String: Any], to name: String) {
        guard let data = try? JSONSerialization.data(withJSONObject: what)
        else { return }
        try? data.write(to: folder.appendingPathComponent(name),
                        options: .atomic)
    }

    private func pause(_ seconds: TimeInterval) {
        Thread.sleep(forTimeInterval: seconds)
    }

    private func answer(_ ask: [String: Any]) -> [String: Any] {
        let started = Date()
        _ = Heard.shared.take()
        var out: [String: Any] = [:]
        let what = ask["do"] as? String ?? "look"
        do {
            if let said = try act(what, ask) {
                out.merge(said) { _, new in new }
            }
        } catch let cannot as Cannot {
            out["error"] = cannot.why
        } catch {
            out["error"] = "\(error)"
        }
        if !["look", "wait", "audit"].contains(what) { settle() }
        out.merge(look()) { _, new in new }
        if let path = ask["shot"] as? String {
            let wide = (ask["wide"] as? NSNumber)?.doubleValue ?? 1.5
            out["shot"] = shoot(path, scale: CGFloat(wide))
        }
        let heard = Heard.shared.take()
        if !heard.isEmpty { out["heard"] = Array(heard.prefix(6)) }
        out["seconds"] = Date().timeIntervalSince(started)
        return out
    }

    // MARK: looking

    private func current() throws -> XCUIApplication {
        guard let app else { throw Cannot("No app is open yet.") }
        return app
    }

    private static let states: [XCUIApplication.State: String] = [
        .notRunning: "not running", .runningForeground: "open",
        .runningBackground: "in the background",
        .runningBackgroundSuspended: "in the background",
    ]

    private func look() -> [String: Any] {
        guard let app else { return ["state": "not opened"] }
        let state = app.state
        var out: [String: Any] = ["state": Self.states[state] ?? "unknown"]
        read(state == .runningForeground)
        out["things"] = things.prefix(220).map { $0.json(in: screen) }
        out["screen"] = [Double(screen.width), Double(screen.height)]
        if !keyboard.isNull { out["keyboard"] = Double(keyboard.minY) }
        return out
    }

    /// Read what is on screen now into `things`.
    private func read(_ inFront: Bool = true) {
        things = []
        keyboard = .null
        let alert = board.alerts.firstMatch
        if alert.exists, let snap = try? alert.snapshot() {
            screen = board.frame
            walk(snap, inside: nil, over: true)
        }
        guard inFront, let app, let snap = try? app.snapshot() else { return }
        if snap.frame.width > 0 { screen = snap.frame }
        walk(snap, inside: nil, over: false)
    }

    private static let kinds: [XCUIElement.ElementType: String] = [
        .button: "button", .textField: "field",
        .secureTextField: "secure field", .searchField: "search field",
        .textView: "text view", .switch: "switch", .toggle: "switch",
        .checkBox: "switch", .slider: "slider", .stepper: "stepper",
        .picker: "picker", .pickerWheel: "wheel", .datePicker: "date picker",
        .segmentedControl: "segments", .link: "link", .image: "image",
        .staticText: "text", .cell: "row", .navigationBar: "bar",
        .alert: "alert", .sheet: "sheet", .menuItem: "menu item",
        .tab: "tab", .map: "map", .progressIndicator: "progress",
        .activityIndicator: "progress", .popUpButton: "button",
        .menuButton: "button", .radioButton: "button",
        .comboBox: "field", .icon: "icon",
    ]

    private func walk(_ snap: XCUIElementSnapshot, inside: Thing?,
                      over: Bool) {
        if snap.elementType == .keyboard {
            keyboard = snap.frame
            return
        }
        var here = inside
        let label = snap.label.trimmingCharacters(in: .whitespacesAndNewlines)
        var kind = Self.kinds[snap.elementType] ?? ""
        if kind.isEmpty, snap.children.isEmpty,
           !label.isEmpty || !snap.identifier.isEmpty { kind = "other" }
        if !kind.isEmpty, snap.frame.width > 0, snap.frame.height > 0 {
            var thing = Thing()
            thing.kind = kind
            thing.label = label
            thing.id = snap.identifier
            if let value = snap.value { thing.value = "\(value)" }
            thing.placeholder = snap.placeholderValue ?? ""
            thing.frame = snap.frame
            thing.enabled = snap.isEnabled
            thing.selected = snap.isSelected
            thing.over = over
            if kind == "switch" { thing.touch = knob(snap) }
            if worth(thing, inside: inside, snap) {
                things.append(thing)
                if thing.acts { here = thing }
            }
            // The knob inside a switch's row is the same switch.
            if kind == "switch" { return }
        }
        for child in snap.children { walk(child, inside: here, over: over) }
    }

    /// Whether THING says something its container has not.
    private func worth(_ thing: Thing, inside: Thing?,
                       _ snap: XCUIElementSnapshot) -> Bool {
        switch thing.kind {
        case "text", "image", "other":
            let said = thing.label.isEmpty ? thing.id : thing.label
            if said.isEmpty { return false }
            if let inside, !inside.label.isEmpty,
               inside.label.contains(thing.label), thing.id.isEmpty {
                return false
            }
            return true
        case "row":
            return !thing.label.isEmpty || !thing.id.isEmpty
                || snap.children.isEmpty
        case "bar":
            return !(thing.label.isEmpty && thing.id.isEmpty)
        default:
            return true
        }
    }

    /// A switch is worked at its knob, on the far side of its row: the
    /// middle of the row does nothing.
    private func knob(_ snap: XCUIElementSnapshot) -> CGPoint? {
        var queue = snap.children
        while !queue.isEmpty {
            let one = queue.removeFirst()
            if [.switch, .toggle].contains(one.elementType),
               one.frame.width < snap.frame.width {
                return CGPoint(x: one.frame.midX, y: one.frame.midY)
            }
            queue += one.children
        }
        if snap.frame.width < 90 { return nil }
        return CGPoint(x: snap.frame.maxX - 32, y: snap.frame.midY)
    }

    private func digest() -> String {
        things.map {
            "\($0.kind)|\($0.label)|\($0.value)|\($0.frame)|\($0.selected)"
        }.joined(separator: "\n") + "|\(keyboard)"
    }

    /// Wait for the screen to stop moving: two looks the same.
    private func settle() {
        guard let app, app.state == .runningForeground else {
            pause(0.4)
            return
        }
        var before = ""
        for _ in 0..<10 {
            pause(0.2)
            guard app.state == .runningForeground else { return }
            read()
            let now = digest()
            if now == before { return }
            before = now
        }
    }

    private func shoot(_ path: String, scale: CGFloat) -> Bool {
        let image = XCUIScreen.main.screenshot().image
        let points = CGSize(width: image.size.width, height: image.size.height)
        // The picture's own size may be in pixels or in points: bring it
        // to SCALE pixels a point of the screen.
        let wide = max(screen.width, 1) * scale
        let size = CGSize(width: wide,
                          height: wide * points.height / max(points.width, 1))
        let format = UIGraphicsImageRendererFormat()
        format.scale = 1
        format.opaque = true
        let data = UIGraphicsImageRenderer(size: size, format: format)
            .pngData { _ in
                image.draw(in: CGRect(origin: .zero, size: size))
            }
        return (try? data.write(to: URL(fileURLWithPath: path),
                                options: .atomic)) != nil
    }

    // MARK: finding

    private func plain(_ text: String) -> String {
        text.replacingOccurrences(of: "\u{2019}", with: "'")
            .replacingOccurrences(of: "\u{00a0}", with: " ")
            .trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
    }

    /// Everything on screen that goes by NAME, the best match first.
    private func matches(_ name: String, texts: Bool = false) -> [Thing] {
        if name.hasPrefix("#"), let n = Int(name.dropFirst()) {
            return things.indices.contains(n - 1) ? [things[n - 1]] : []
        }
        let want = plain(name)
        if want.isEmpty { return [] }
        let same: [(Thing) -> Bool] = [
            { self.plain($0.id) == want || self.plain($0.label) == want },
            { self.plain($0.placeholder) == want
                || self.plain($0.value) == want },
            { self.plain($0.label).hasPrefix(want) },
            { self.plain($0.label).contains(want)
                || self.plain($0.value).contains(want)
                || self.plain($0.placeholder).contains(want) },
        ]
        for test in same {
            let hits = things.filter(test)
            if hits.isEmpty { continue }
            func rank(_ thing: Thing) -> Int {
                (thing.over ? 0 : 8)
                    + (thing.frame.intersects(screen) ? 0 : 4)
                    + (texts ? (thing.takesText ? 0 : 2)
                        : (thing.acts ? 0 : 2))
                    + (thing.enabled ? 0 : 1)
            }
            return hits.enumerated().sorted {
                (rank($0.element), $0.offset) < (rank($1.element), $1.offset)
            }.map(\.element)
        }
        return []
    }

    private func spot(_ point: CGPoint) throws -> XCUICoordinate {
        let on = app?.state == .runningForeground ? try current() : board
        return on.coordinate(withNormalizedOffset: .zero)
            .withOffset(CGVector(dx: point.x - screen.minX,
                                 dy: point.y - screen.minY))
    }

    /// The thing or the place a question names, where it can be touched.
    private func touchable(_ ask: [String: Any],
                           texts: Bool = false) throws -> (CGPoint, String) {
        if let x = ask["x"] as? NSNumber, let y = ask["y"] as? NSNumber {
            return (CGPoint(x: x.doubleValue, y: y.doubleValue),
                    "\(x), \(y)")
        }
        guard let name = ask["what"] as? String, !name.isEmpty else {
            throw Cannot("Say what to touch: its label, its #number, or x "
                         + "and y.")
        }
        if things.isEmpty || !name.hasPrefix("#") { read() }
        // Something about to appear gets a moment.
        for _ in 0..<6 where matches(name, texts: texts).isEmpty {
            pause(0.4)
            read()
        }
        guard var thing = matches(name, texts: texts).first else {
            throw Cannot("Nothing on screen goes by \"\(name)\".")
        }
        if !reachable(thing) {
            guard let there = try seek(name, texts: texts) else {
                throw Cannot("\"\(name)\" is in the app but can't be "
                             + "scrolled into view.")
            }
            thing = there
        }
        if !thing.enabled {
            throw Cannot("\"\(name)\" is there but switched off (disabled).")
        }
        return (thing.middle, said(thing, or: name))
    }

    private func said(_ thing: Thing, or name: String) -> String {
        let word = thing.label.isEmpty
            ? (thing.placeholder.isEmpty ? name : thing.placeholder)
            : thing.label
        return "\(thing.kind) \"\(word.prefix(80))\""
    }

    private func reachable(_ thing: Thing) -> Bool {
        if thing.over { return true }
        let at = thing.middle
        var clear = screen
        if !keyboard.isNull, keyboard.minY > screen.minY,
           keyboard.minY < screen.maxY {
            clear.size.height = keyboard.minY - screen.minY
        }
        return clear.insetBy(dx: 0, dy: 1).contains(at)
    }

    /// Scroll until NAME can be touched: towards it when it is known to
    /// be off one edge, else down to the end and then back up.
    private func seek(_ name: String, texts: Bool = false) throws -> Thing? {
        var up = true
        var turned = false
        for _ in 0..<24 {
            read()
            if let thing = matches(name, texts: texts).first {
                if reachable(thing) { return thing }
                let edge = keyboard.isNull ? screen.maxY : keyboard.minY
                up = thing.middle.y > edge - 1
            }
            let before = digest()
            try drag(up ? "up" : "down", in: screen, far: 0.45)
            pause(0.3)
            read()
            if digest() == before {
                if turned { return nil }
                turned = true
                up.toggle()
            }
        }
        return nil
    }

    /// A finger moved over AREA: "up" moves what is there up, as a swipe
    /// up does.
    private func drag(_ way: String, in area: CGRect, far: CGFloat) throws {
        var clear = area.intersection(screen)
        if !keyboard.isNull, keyboard.minY > clear.minY {
            clear.size.height = min(clear.height, keyboard.minY - clear.minY)
        }
        if clear.isNull || clear.width < 4 || clear.height < 4 {
            throw Cannot("There is no room on screen to swipe there.")
        }
        let middle = CGPoint(x: clear.midX, y: clear.midY)
        let across = clear.width * far / 2, along = clear.height * far / 2
        let step: [String: (CGFloat, CGFloat)] = [
            "up": (0, along), "down": (0, -along),
            "left": (across, 0), "right": (-across, 0),
        ]
        guard let (dx, dy) = step[way] else {
            throw Cannot("Swipe up, down, left or right.")
        }
        let from = try spot(CGPoint(x: middle.x + dx, y: middle.y + dy))
        let to = try spot(CGPoint(x: middle.x - dx, y: middle.y - dy))
        from.press(forDuration: 0.04, thenDragTo: to)
    }

    // MARK: doing

    private func act(_ what: String,
                     _ ask: [String: Any]) throws -> [String: Any]? {
        switch what {
        case "look":
            return nil
        case "open":
            guard let bundle = ask["bundle"] as? String else {
                throw Cannot("Which app?")
            }
            let one = XCUIApplication(bundleIdentifier: bundle)
            app = one
            if ask["fresh"] as? Bool ?? true {
                one.launchArguments = ask["args"] as? [String] ?? []
                one.launchEnvironment = ask["env"] as? [String: String] ?? [:]
                one.launch()
            } else {
                one.activate()
            }
            return ["note": "Opened"]
        case "close":
            try current().terminate()
            return ["note": "Closed"]
        case "home":
            XCUIDevice.shared.press(.home)
            // Asked about while it is leaving, the app is looked for in
            // vain for a minute and more.
            for _ in 0..<25 where app?.state == .runningForeground {
                pause(0.2)
            }
            return ["note": "Went to the Home Screen"]
        case "tap", "double_tap", "press":
            let (point, name) = try touchable(ask)
            let at = try spot(point)
            if what == "double_tap" {
                at.doubleTap()
                return ["note": "Double-tapped \(name)"]
            }
            if what == "press" {
                at.press(forDuration: (ask["seconds"] as? NSNumber)?
                    .doubleValue ?? 1)
                return ["note": "Held \(name)"]
            }
            at.tap()
            return ["note": "Tapped \(name)"]
        case "type":
            return try enter(ask)
        case "set":
            return try adjust(ask)
        case "key":
            let keys: [String: String] = [
                "return": "\n", "delete": XCUIKeyboardKey.delete.rawValue,
                "tab": "\t", "escape": XCUIKeyboardKey.escape.rawValue,
            ]
            guard let key = keys[ask["what"] as? String ?? ""] else {
                throw Cannot("Keys are return, delete, tab and escape.")
            }
            try current().typeText(key)
            return ["note": "Pressed the key"]
        case "swipe":
            let way = ask["way"] as? String ?? "up"
            var area = screen
            if let name = ask["what"] as? String, !name.isEmpty {
                read()
                guard let on = matches(name).first else {
                    throw Cannot("Nothing on screen goes by \"\(name)\".")
                }
                area = on.frame
            }
            try drag(way, in: area,
                     far: ["left", "right"].contains(way) ? 0.8 : 0.6)
            return ["note": "Swiped \(way)"]
        case "scroll_to":
            let name = ask["what"] as? String ?? ""
            guard let thing = try seek(name) else {
                throw Cannot("Scrolled the whole way and \"\(name)\" is not "
                             + "there.")
            }
            return ["note": "Scrolled to \(said(thing, or: name))"]
        case "back":
            return try back()
        case "turn":
            let way = ask["way"] as? String ?? "portrait"
            XCUIDevice.shared.orientation =
                way == "landscape" ? .landscapeLeft : .portrait
            pause(0.6)
            return ["note": "Turned to \(way)"]
        case "wait":
            return try wait(ask)
        case "audit":
            return try audit()
        default:
            throw Cannot("Flash's hands don't know how to \(what).")
        }
    }

    private func enter(_ ask: [String: Any]) throws -> [String: Any]? {
        let text = ask["text"] as? String ?? ""
        let app = try current()
        var name = ask["what"] as? String ?? ""
        if !name.isEmpty || ask["x"] != nil {
            let (point, _) = try touchable(ask, texts: true)
            var had = matches(name, texts: true).first
            if name.isEmpty { had = nil }
            var at = point
            if let had, had.takesText {
                // At its end, so clearing it takes all of it.
                at = CGPoint(x: max(had.frame.minX + 4, had.frame.maxX - 12),
                             y: had.frame.midY)
                if !had.id.isEmpty { name = had.id }
            }
            try spot(at).tap()
            for _ in 0..<10 {
                pause(0.2)
                if app.keyboards.firstMatch.exists { break }
            }
            if ask["clear"] as? Bool ?? false, let had,
               !had.value.isEmpty, had.value != had.placeholder {
                app.typeText(String(
                    repeating: XCUIKeyboardKey.delete.rawValue,
                    count: min(had.value.count + 2, 400)))
            }
        }
        if !text.isEmpty { app.typeText(text) }
        if ask["submit"] as? Bool ?? false { app.typeText("\n") }
        let heard = Heard.shared.take()
        if let bad = heard.first(where: { $0.contains("keyboard focus") }) {
            throw Cannot("Nothing is ready to be typed into (\(bad)). Tap a "
                         + "field first, or say which with into.")
        }
        heard.forEach { Heard.shared.add($0) }
        read()
        var out: [String: Any] = ["note": "Typed"]
        if !name.isEmpty, !name.hasPrefix("#"),
           let now = matches(name, texts: true).first, now.takesText,
           now.kind != "secure field" {
            out["reads"] = now.value
        }
        return out
    }

    private func adjust(_ ask: [String: Any]) throws -> [String: Any]? {
        let name = ask["what"] as? String ?? ""
        let to = "\(ask["to"] ?? "")"
        let app = try current()
        let (_, said) = try touchable(ask)
        guard let thing = matches(name).first else { return nil }
        let goes = NSPredicate(
            format: "label ==[c] %@ OR identifier ==[c] %@ OR value ==[c] %@",
            name, name, name)
        switch thing.kind {
        case "switch":
            let on = ["on", "1", "true", "yes"].contains(plain(to))
            if (thing.value == "1") != on { try spot(thing.middle).tap() }
        case "slider":
            let number = Double(to.replacingOccurrences(of: "%", with: ""))
            guard let number else { throw Cannot("Set it to 0 to 100%.") }
            let part = to.contains("%") || number > 1 ? number / 100 : number
            let named = app.sliders.matching(goes).firstMatch
            (named.exists ? named : app.sliders.firstMatch)
                .adjust(toNormalizedSliderPosition:
                    CGFloat(min(max(part, 0), 1)))
        case "wheel":
            let named = app.pickerWheels.matching(goes).firstMatch
            (named.exists ? named : app.pickerWheels.firstMatch)
                .adjust(toPickerWheelValue: to)
        default:
            throw Cannot("\(said) is not a switch, a slider or a wheel: tap "
                         + "it, or type into it.")
        }
        return ["note": "Set \(said) to \(to)"]
    }

    private func back() throws -> [String: Any]? {
        let app = try current()
        read()
        if let snap = try? app.snapshot() {
            var queue: [XCUIElementSnapshot] = [snap]
            while !queue.isEmpty {
                let one = queue.removeFirst()
                if one.elementType == .navigationBar {
                    var inner = one.children
                    while !inner.isEmpty {
                        let child = inner.removeFirst()
                        if child.elementType == .button,
                           child.frame.minX - screen.minX < 60 {
                            try spot(CGPoint(x: child.frame.midX,
                                             y: child.frame.midY)).tap()
                            return ["note": "Went back"]
                        }
                        inner += child.children
                    }
                }
                queue += one.children
            }
        }
        let y = screen.midY
        try spot(CGPoint(x: screen.minX + 1, y: y)).press(
            forDuration: 0.05,
            thenDragTo: try spot(CGPoint(x: screen.maxX - 30, y: y)))
        return ["note": "Swiped back from the edge"]
    }

    private func wait(_ ask: [String: Any]) throws -> [String: Any]? {
        let name = ask["what"] as? String ?? ""
        let gone = ask["gone"] as? Bool ?? false
        let most = (ask["seconds"] as? NSNumber)?.doubleValue ?? 10
        let until = Date().addingTimeInterval(most)
        repeat {
            read()
            if matches(name).isEmpty == gone {
                return ["note": gone ? "\"\(name)\" is gone"
                    : "\"\(name)\" is there"]
            }
            if app?.state == .notRunning { break }
            pause(0.3)
        } while Date() < until
        throw Cannot(gone ? "\"\(name)\" is still there."
                     : "\"\(name)\" is not on screen.")
    }

    /// Apple's own accessibility check of the screen as it stands.
    private func audit() throws -> [String: Any]? {
        guard #available(iOS 17.0, *) else {
            throw Cannot("Apple's check needs iOS 17 or later.")
        }
        var found: [[String: Any]] = []
        let names: [(XCUIAccessibilityAuditType, String)] = [
            (.contrast, "contrast"), (.hitRegion, "small target"),
            (.sufficientElementDescription, "no label"),
            (.dynamicType, "text size"), (.textClipped, "cut off text"),
            (.elementDetection, "not reachable"), (.trait, "wrong kind"),
        ]
        try current().performAccessibilityAudit(for: .all) { issue in
            let kind = names.first { $0.0 == issue.auditType }?.1 ?? "other"
            var one: [String: Any] = ["kind": kind,
                                      "text": issue.compactDescription]
            if let element = issue.element, element.exists {
                one["on"] = element.label.isEmpty ? element.identifier
                    : element.label
            }
            found.append(one)
            return true
        }
        return ["audit": found]
    }
}
