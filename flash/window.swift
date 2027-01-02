// Flash in a window of its own on a Mac: the web UI Flash serves, in a native window, not a browser tab.
//
// launcher.py compiles this into ~/Applications/Flash.app (swiftc, from Apple's Command Line Tools) and puts
// launch.json beside it in Resources: the command that starts Flash's web UI out of sight, and where it logs. The
// app starts it (or finds the one already running), waits for ~/.flash/web/running.json to name a link that
// answers, and opens it. A flash:// link opens the window with the link's prompt waiting in the message box.
// Closing the window hides it; the Dock icon brings it back. The page gets the microphone (voice mode), file
// pickers (uploads) and downloads (to Downloads); links to other sites open in the browser. Flash's timers and alarms
// ring as the Mac's own: a notification at the second each comes due, with Stop and Snooze, and a running timer
// counting down in the menu bar (Ringer, below). What macOS tells an app of the headphones in use goes to the page
// (HeadLink, below).

import Cocoa
import WebKit
import AVFoundation
import Speech
import Contacts
import ApplicationServices
import UserNotifications
import PDFKit
import CoreAudio
import CoreBluetooth
import CoreMotion

struct Launch: Decodable { let command: [String]; let log: String; let status: String; let running: String }

// What macOS lets Flash do, each kept with Flash.app: everything Flash runs (its Python, the helpers it builds, the
// scripts it sends other apps) is started by this app, so macOS asks for Flash.app and keeps the answer here. The
// health check in Settings shows them and asks for the missing ones (Permissions, below).
struct Permission { let id: String; let name: String; let why: String; let pane: String }
let permissions: [Permission] = [
    Permission(id: "accessibility", name: "Accessibility", why: "Computer Use, media keys and pressing Call.",
               pane: "Privacy_Accessibility"),
    Permission(id: "screen", name: "Screen Recording", why: "Computer Use's screenshots and watching the screen.",
               pane: "Privacy_ScreenCapture"),
    Permission(id: "fullDisk", name: "Full Disk Access", why: "Reading Messages and your contacts' files.",
               pane: "Privacy_AllFiles"),
    Permission(id: "automation", name: "Automation", why: "Working Music, Messages, Calendar, Reminders and the rest.",
               pane: "Privacy_Automation"),
    Permission(id: "microphone", name: "Microphone", why: "Voice mode and calls.", pane: "Privacy_Microphone"),
    Permission(id: "camera", name: "Camera", why: "Showing Flash something.", pane: "Privacy_Camera"),
    Permission(id: "speech", name: "Speech Recognition", why: "Hearing you with this Mac's own recognition.",
               pane: "Privacy_SpeechRecognition"),
    Permission(id: "contacts", name: "Contacts", why: "Finding the people you name.", pane: "Privacy_Contacts"),
    Permission(id: "audio", name: "System Audio Recording", why: "Hearing the other side of a call. macOS asks the "
               + "first time a call needs it.", pane: "Privacy_ScreenCapture"),
]
// The apps Flash's scripts work, asked for one by one (System Events first: it is behind most of them).
let scripted = ["com.apple.systemevents", "com.apple.Music", "com.apple.MobileSMS", "com.apple.iCal",
                "com.apple.reminders", "com.apple.AddressBook"]

final class App: NSObject, NSApplicationDelegate, NSWindowDelegate, WKNavigationDelegate, WKUIDelegate, WKDownloadDelegate,
                 WKScriptMessageHandler, UNUserNotificationCenterDelegate {
    var window: NSWindow!
    var web: WKWebView!
    var base: URL?
    var pendingPrompt: String?
    var linkClaimInFlight = false
    var linkClaimAttemptedHandler: String?
    var ran: [String] = []                              // the command that started Flash, for what a failure says
    var starting = false                                // waiting for a Flash this app has just started
    var misses = 0                                      // looks in a row that the open page's Flash didn't answer
    var gaveUp = false                                  // Flash couldn't be started: said once, not tried again
    var full = false                                    // in full screen, or on the way in
    var servers: Set<Int> = []                          // ports of other Flash servers opened in this window (isServer)
    var lights: (right: CGFloat, mid: CGFloat)?         // where the window's own buttons are (measureLights)
    let launch: Launch = {
        let url = Bundle.main.url(forResource: "launch", withExtension: "json")!
        return try! JSONDecoder().decode(Launch.self, from: Data(contentsOf: url))
    }()
    lazy var ringer = Ringer(home: URL(fileURLWithPath: launch.status).deletingLastPathComponent()) { [weak self] action, id in
        self?.clockAct(action, id)
    }

    lazy var head = HeadLink { [weak self] told in
        guard let self, let data = try? JSONSerialization.data(withJSONObject: told),
              let text = String(data: data, encoding: .utf8) else { return }
        self.web.evaluateJavaScript("window.flashHead && window.flashHead(\(text))", completionHandler: nil)
    }

    // The headphones' case, on the same way to the page.
    lazy var lid = CaseWatch { [weak self] told in
        guard let self, let data = try? JSONSerialization.data(withJSONObject: told),
              let text = String(data: data, encoding: .utf8) else { return }
        self.web.evaluateJavaScript("window.flashHead && window.flashHead(\(text))", completionHandler: nil)
    }

    // Set before launch is over, so a press on a notification that opened the app reaches it.
    func applicationWillFinishLaunching(_ note: Notification) {
        UNUserNotificationCenter.current().delegate = self
        ringer.setUp()
    }

    func applicationWillTerminate(_ note: Notification) { ringer.quit() }

    // A newly built iPhone app can claim flash:// while this Mac app stays
    // open. Recheck on foreground activation, not from a background timer.
    func applicationDidBecomeActive(_ note: Notification) {
        if window != nil { claimLinks() }
    }

    func applicationDidFinishLaunching(_ note: Notification) {
        menus()
        let config = WKWebViewConfiguration()
        config.preferences.setValue(true, forKey: "developerExtrasEnabled")
        config.websiteDataStore = .default()   // the page's own storage (its token, its preferences) kept between runs
        // The page's top rows are the window's title bar: it tells the app when one is pressed (titleBarPress).
        config.userContentController.add(self, name: "flashWindow")
        // Settings, Health check: what macOS lets Flash.app do, and asking for the rest (Permissions, below).
        config.userContentController.add(self, name: "flashPermissions")
        // A link the page hands over to open in the Mac's default browser (an extension's sign-in page, say), since
        // a page cannot open one on its own except when it is pressed.
        config.userContentController.add(self, name: "flashOpen")
        // Flash's timers and alarms, each time they change (index.html, clockTellApp): rung as the Mac's own (Ringer).
        config.userContentController.add(self, name: "flashClock")
        // A whiteboard's sheets, for the Mac's own print window: a page in this app has none (printSheets, below).
        config.userContentController.add(self, name: "flashPrint")
        // Headphones taken out, pressed, or turned with the head (HeadLink, below).
        config.userContentController.add(self, name: "flashHead")
        web = WKWebView(frame: .zero, configuration: config)
        web.navigationDelegate = self
        web.uiDelegate = self
        web.allowsMagnification = false
        window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1180, height: 820),
                          styleMask: [.titled, .closable, .miniaturizable, .resizable, .fullSizeContentView],
                          backing: .buffered, defer: false)
        window.title = "Flash"
        window.titlebarAppearsTransparent = true
        window.titleVisibility = .hidden        // the page says "Flash" itself; no title over it
        // An empty unified toolbar makes the title bar 52 points tall, with the close, minimise and zoom buttons at
        // its middle. The page is told where they are (tellPage), and puts its top rows on their line, clear of them.
        let bar = NSToolbar(identifier: "FlashBar")
        bar.showsBaselineSeparator = false
        window.toolbar = bar
        window.toolbarStyle = .unified
        window.isReleasedWhenClosed = false
        window.delegate = self
        window.contentView = web
        window.center()
        window.setFrameAutosaveName("FlashWindow")
        // Zooms open like a document window, and again when it comes back from the Dock; with Reduce motion on,
        // it just appears.
        window.animationBehavior = NSWorkspace.shared.accessibilityDisplayShouldReduceMotion ? .none : .documentWindow
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
        tellPage()
        #if FLASH_SIRI
        // Siri, Shortcuts and Spotlight ask Flash through this app (siri_mac.swift).
        siri = MacSiri(running: launch.running) { [weak self] in self?.showChat($0) }
        Siri.app = siri
        SiriIndex.keepFresh()
        #endif
        claimLinks()
        start()
        Timer.scheduledTimer(withTimeInterval: 5, repeats: true) { [weak self] _ in self?.look() }
    }

    // ----- the window's own buttons, over the page's top left corner -----
    // Where they are, in points from the window's top left: the right edge of the three, and the line through their
    // middles. Measured rather than assumed, as each version of macOS puts them a little differently. Not in full
    // screen, where they are gone; the last place they were is kept for when the window comes back out.
    func measureLights() {
        guard !full, !window.styleMask.contains(.fullScreen) else { return }
        var box = NSRect.null
        for kind in [NSWindow.ButtonType.closeButton, .miniaturizeButton, .zoomButton] {
            guard let b = window.standardWindowButton(kind), !b.isHidden, let up = b.superview else { continue }
            box = box.union(web.convert(up.convert(b.frame, to: nil), from: nil))
        }
        guard !box.isNull else { return }
        let mid = web.isFlipped ? box.midY : web.bounds.height - box.midY
        if box.maxX > 20, box.maxX < 240, mid > 4, mid < 80 { lights = (box.maxX, mid) }
    }

    // What the page is told about them, before it draws and again whenever it changes: that it is in this app
    // ("mac-app"), whether the window is in full screen ("mac-full"), and where the buttons are (--lights-right,
    // --lights-mid). index.html, "Flash's own window on a Mac", keeps its top rows clear of them and on their line.
    func tellPage() {
        measureLights()
        var js = "(() => { const h = document.documentElement; if (!h) return; h.classList.add('mac-app'); "
            + "h.classList.toggle('mac-full', \(full)); "
        if let l = lights {
            js += String(format: "h.style.setProperty('--lights-right', '%.1fpx'); h.style.setProperty('--lights-mid', '%.1fpx'); ",
                         Double(l.right), Double(l.mid))
        }
        js += "})();"
        let scripts = web.configuration.userContentController
        scripts.removeAllUserScripts()
        scripts.addUserScript(WKUserScript(source: js, injectionTime: .atDocumentStart, forMainFrameOnly: true))
        web.evaluateJavaScript(js, completionHandler: nil)
    }

    // In full screen the buttons are gone, and so is the room the page keeps for them; it comes back as the window
    // does, and is measured again once it is back. The empty toolbar is put away too: in full screen macOS draws a
    // toolbar as a solid bar across the top of the screen, above the page, in the system's colours rather than the
    // page's. Without it the page reaches the top edge, and the window's buttons only slide down over it with the
    // menu bar, in the page's own light or dark (pageLook).
    func toolbarShown(_ shown: Bool) {
        guard let bar = window.toolbar, bar.isVisible != shown else { return }
        bar.isVisible = shown
    }
    func windowWillEnterFullScreen(_ note: Notification) { full = true; toolbarShown(false); tellPage() }
    func windowDidEnterFullScreen(_ note: Notification) { toolbarShown(false) }
    func windowDidFailToEnterFullScreen(_ window: NSWindow) { full = false; toolbarShown(true); tellPage() }
    func windowWillExitFullScreen(_ note: Notification) { full = false; toolbarShown(true); tellPage() }
    func windowDidExitFullScreen(_ note: Notification) { toolbarShown(true); tellPage() }
    func windowDidFailToExitFullScreen(_ window: NSWindow) { full = true; toolbarShown(false); tellPage() }
    func windowWillClose(_ note: Notification) { head.stopPreview() }
    func windowDidMiniaturize(_ note: Notification) { head.stopPreview() }
    func applicationDidHide(_ note: Notification) { head.stopPreview() }
    // The menu bar and the window's buttons come and go together at the top of the screen; the page has the rest.
    func window(_ window: NSWindow, willUseFullScreenPresentationOptions proposed: NSApplication.PresentationOptions)
        -> NSApplication.PresentationOptions {
        proposed.union([.fullScreen, .autoHideMenuBar, .autoHideToolbar])
    }

    // The page's light or dark, and its background, so what macOS draws around it matches: the window's buttons and
    // the bar they slide down in at the top of a full screen, and the window itself wherever the page doesn't cover
    // it (on the way into full screen, or past the page's edge when it is pulled). index.html says, each time its
    // look changes. When the page follows the computer ("system"), so does the window, so the page keeps hearing
    // when the computer changes.
    func pageLook(_ look: [String: Any]) {
        let choice = look["choice"] as? String ?? "system"
        let theme = look["theme"] as? String
        if choice == "system" || (theme != "light" && theme != "dark") {
            window.appearance = nil
        } else {
            window.appearance = NSAppearance(named: theme == "light" ? .aqua : .darkAqua)
        }
        if let text = look["bg"] as? String, let color = cssColor(text) {
            window.backgroundColor = color
            if #available(macOS 12.0, *) { web.underPageBackgroundColor = color }
        }
    }

    // A colour as CSS writes it: #rgb, #rrggbb, or rgb()/rgba() with numbers. Nil for anything else.
    func cssColor(_ text: String) -> NSColor? {
        let t = text.trimmingCharacters(in: .whitespaces).lowercased()
        if t.hasPrefix("#") {
            var hex = String(t.dropFirst())
            if hex.count == 3 { hex = hex.map { "\($0)\($0)" }.joined() }
            guard hex.count == 6, let n = UInt32(hex, radix: 16) else { return nil }
            return NSColor(srgbRed: CGFloat((n >> 16) & 255) / 255, green: CGFloat((n >> 8) & 255) / 255,
                           blue: CGFloat(n & 255) / 255, alpha: 1)
        }
        guard t.hasPrefix("rgb"), let open = t.firstIndex(of: "("), let close = t.lastIndex(of: ")") else { return nil }
        let parts = t[t.index(after: open)..<close]
            .split(whereSeparator: { $0 == "," || $0 == " " || $0 == "/" }).compactMap { Double($0) }
        guard parts.count >= 3 else { return nil }
        return NSColor(srgbRed: CGFloat(parts[0] / 255), green: CGFloat(parts[1] / 255), blue: CGFloat(parts[2] / 255),
                       alpha: 1)
    }

    // A press on an empty part of the page's top rows moves the window, as a title bar does, and a double press does
    // what the Mac is set to do with one (System Settings, Desktop & Dock: zoom, minimise or nothing). The page
    // cannot move its window, so it says when (index.html); the press itself is still the event being handled.
    func userContentController(_ scripts: WKUserContentController, didReceive message: WKScriptMessage) {
        if message.name == "flashPermissions", message.frameInfo.isMainFrame, isFlash(message.frameInfo.securityOrigin) {
            permissionsAsked(message.body); return
        }
        // Another Flash server's page, opened from this one, may open a link, print (macOS shows its print window),
        // be told of the headphones and match the window to its look; what macOS allows and this Mac's timers stay this
        // Flash's own.
        let shown = isFlash(message.frameInfo.securityOrigin) || isServer(message.frameInfo.securityOrigin)
        if message.name == "flashOpen", message.frameInfo.isMainFrame, shown,
           let text = message.body as? String, let url = URL(string: text),
           ["http", "https"].contains(url.scheme?.lowercased() ?? "") {
            NSWorkspace.shared.open(url); return
        }
        if message.name == "flashClock", message.frameInfo.isMainFrame, isFlash(message.frameInfo.securityOrigin),
           let told = message.body as? [String: Any] {
            ringer.take(told); return
        }
        if message.name == "flashPrint", message.frameInfo.isMainFrame, shown,
           let sheets = message.body as? [String: Any] {
            printSheets(sheets); return
        }
        if message.name == "flashWindow", message.frameInfo.isMainFrame, shown,
           let look = message.body as? [String: Any] {
            pageLook(look); return
        }
        if message.name == "flashHead", message.frameInfo.isMainFrame, shown, let asked = message.body as? [String: Any] {
            // Orientation preview is local to this app, not a remote Flash server.
            if asked["do"] as? String == "preview" {
                guard isFlash(message.frameInfo.securityOrigin) else { return }
                guard window.isVisible, !window.isMiniaturized, !NSApp.isHidden else {
                    head.stopPreview(); return
                }
            }
            // The case is watched for this computer's own Flash alone.
            if asked["do"] as? String == "case" {
                if isFlash(message.frameInfo.securityOrigin) { lid.take(asked) }
                return
            }
            if asked["do"] as? String == "show" {
                window.makeKeyAndOrderFront(nil); NSApp.activate(ignoringOtherApps: true); return
            }
            head.take(asked); return
        }
        guard message.name == "flashWindow", message.frameInfo.isMainFrame, !full, let what = message.body as? String else { return }
        if what == "drag" {
            if let press = NSApp.currentEvent, press.window == window, press.type == .leftMouseDown || press.type == .leftMouseDragged {
                window.performDrag(with: press)
            }
        } else if what == "double" {
            switch UserDefaults.standard.string(forKey: "AppleActionOnDoubleClick") {
            case "Minimize": window.performMiniaturize(nil)
            case "None": break
            default: window.performZoom(nil)
            }
        }
    }

    // ----- Flash's web UI: the one running, or one started now -----
    func runningURL() -> URL? {
        guard let data = FileManager.default.contents(atPath: launch.running),
              let found = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let text = found["url"] as? String else { return nil }
        return URL(string: text)
    }

    func answers(_ url: URL, _ done: @escaping (Bool) -> Void) {
        var ask = URLRequest(url: url); ask.timeoutInterval = 1
        URLSession.shared.dataTask(with: ask) { _, reply, _ in
            done((reply as? HTTPURLResponse) != nil)
        }.resume()
    }

    func start() {
        if let url = runningURL() {
            answers(url) { ok in DispatchQueue.main.async { ok ? self.open(url) : self.startFlash() } }
        } else { startFlash() }
    }

    // What starts Flash: the command launch.json names, while its Python (and a clone's run.py) is still there. If Flash
    // was moved or updated since, the flash command in the places a Mac keeps its tools, looked for by name, since an
    // app opened from the Finder has next to nothing on its PATH. Nil when there is neither.
    func runnable() -> [String]? {
        let fm = FileManager.default
        let cmd = launch.command
        if let python = cmd.first, fm.isExecutableFile(atPath: python),
           cmd.count < 2 || !cmd[1].hasSuffix(".py") || fm.fileExists(atPath: cmd[1]) {
            return cmd
        }
        let home = NSHomeDirectory()
        var places = ["\(home)/.local/bin/flash", "/opt/homebrew/bin/flash", "/usr/local/bin/flash"]
        if let pipx = ProcessInfo.processInfo.environment["PIPX_BIN_DIR"] { places.insert("\(pipx)/flash", at: 0) }
        for place in places where fm.isExecutableFile(atPath: place) {
            return [place] + Array(cmd.drop(while: { $0 != "--uri" }))
        }
        return nil
    }

    // ----- Flash gone quiet: found again, or started again -----
    // Every few seconds, whether the open page's Flash still answers. A restart is over in seconds, so a Flash
    // silent for 20 is gone. The window then opens the one running.json names, if that answers (it came back on
    // another link), or starts Flash again, so it never sits on "Reconnecting" for good. Not when Flash was stopped
    // on purpose: a clean stop takes running.json with it, and says 0.
    func look() {
        guard let base = base, !starting, !gaveUp else { return }
        answers(base) { ok in DispatchQueue.main.async {
            if ok { self.misses = 0; return }
            self.misses += 1
            if self.misses < 4 { return }
            self.misses = 0
            if let url = self.runningURL(), url != base {
                self.answers(url) { up in DispatchQueue.main.async { up ? self.open(url) : self.relaunch() } }
            } else { self.relaunch() }
        } }
    }

    func relaunch() {
        let code = ((try? String(contentsOfFile: launch.status, encoding: .utf8)) ?? "")
            .trimmingCharacters(in: .whitespacesAndNewlines)
        let gone = FileManager.default.fileExists(atPath: launch.running) || (!code.isEmpty && code != "0")
        if gone { startFlash() }
    }

    func startFlash() {
        let fm = FileManager.default
        starting = true
        guard let command = runnable() else {
            fail("The Python Flash runs on is gone (\(launch.command.first ?? "")), and no flash command is in "
                 + "~/.local/bin, /opt/homebrew/bin or /usr/local/bin: Flash was moved or updated. "
                 + "Open Terminal and run flash --shortcut to fix this app.")
            return
        }
        ran = command
        try? fm.removeItem(atPath: launch.status)
        try? fm.removeItem(atPath: launch.running)
        try? fm.createDirectory(atPath: (launch.log as NSString).deletingLastPathComponent, withIntermediateDirectories: true)
        let quoted = command.map { "'" + $0.replacingOccurrences(of: "'", with: "'\\''") + "'" }.joined(separator: " ")
        let job = "\(quoted) >'\(launch.log)' 2>&1; echo $? >'\(launch.status)'"
        let task = Process()
        task.executableURL = URL(fileURLWithPath: "/bin/sh")
        task.arguments = ["-c", job]
        var env = ProcessInfo.processInfo.environment
        env["PATH"] = "/opt/homebrew/bin:/usr/local/bin:\(NSHomeDirectory())/.local/bin:" + (env["PATH"] ?? "/usr/bin:/bin")
        // The window shows Flash's page, and Flash knows from FLASH_MAC_APP (below) to open no tab for it. No BROWSER
        // is set: what Flash and its extensions open (a sign-in page) goes to the Mac's default browser.
        env.removeValue(forKey: "BROWSER")
        // Flash started by this app, so macOS gives what Flash does to Flash.app (its permissions are kept here).
        // Flash says so in running.json, and its health check and messages name Flash.app.
        env["FLASH_MAC_APP"] = Bundle.main.bundlePath
        task.environment = env
        do { try task.run() } catch { fail("Flash could not be started: \(error.localizedDescription)"); return }
        wait(tries: 0)
    }

    func wait(tries: Int) {
        if let code = try? String(contentsOfFile: launch.status, encoding: .utf8).trimmingCharacters(in: .whitespacesAndNewlines),
           !code.isEmpty {
            fail(stopped(code: code, log: (try? String(contentsOfFile: launch.log, encoding: .utf8)) ?? ""))
            return
        }
        if let url = runningURL() {
            answers(url) { ok in DispatchQueue.main.async { ok ? self.open(url) : self.again(tries) } }
        } else { again(tries) }
    }

    // Why Flash stopped, in its own words: the last lines it wrote, without a terminal's colours or blank lines, and
    // the code it stopped with.
    func stopped(code: String, log: String) -> String {
        let plain = log.replacingOccurrences(of: "\u{1B}\\[[0-9;?]*[A-Za-z]", with: "", options: .regularExpression)
        let lines = plain.split(separator: "\n").map { $0.trimmingCharacters(in: .whitespaces) }.filter { !$0.isEmpty }
        let said = lines.suffix(12).joined(separator: "\n")
        var text = "Flash stopped as it started (exit code \(code))."
        text += said.isEmpty ? " It wrote nothing before it stopped." : "\n\nWhat it said:\n\(said)"
        // Which Flash it was, since an update to one copy of Flash does not reach an app made by another.
        text += "\n\nIt ran: " + ran.joined(separator: " ")
        return text + "\n\n(All of it is in \(launch.log).)"
    }

    func again(_ tries: Int) {
        if tries > 160 { fail("Flash did not start in 40 seconds. What it said is in \(launch.log)."); return }
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.25) { self.wait(tries: tries + 1) }
    }

    func open(_ url: URL) {
        starting = false
        gaveUp = false
        misses = 0
        base = url
        var target = url.absoluteString
        if let prompt = pendingPrompt, let enc = prompt.addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed) {
            target += "#prompt=" + enc; pendingPrompt = nil
        }
        web.load(URLRequest(url: URL(string: target)!))
    }

    func fail(_ text: String) {
        starting = false
        gaveUp = true
        let alert = NSAlert(); alert.messageText = "Flash can't start"; alert.informativeText = text
        alert.alertStyle = .critical; alert.runModal()
    }

    #if FLASH_SIRI
    var siri: MacSiri?

    // A chat, picked in Spotlight or by Siri: the page opens it as it does one of its own links to a chat. This app may
    // only just have been opened for it, so the page is given a while to be there.
    func showChat(_ id: String, tries: Int = 40) {
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
        guard let data = try? JSONSerialization.data(withJSONObject: [id]), let ids = String(data: data, encoding: .utf8)
        else { return }
        let js = "(() => { const id = \(ids)[0]; if (typeof chats === 'undefined' || !chats.has(id)) return false; "
            + "const a = document.createElement('a'); a.dataset.openChat = id; document.body.appendChild(a); a.click(); "
            + "a.remove(); return true; })()"
        web.evaluateJavaScript(js) { [weak self] done, _ in
            guard done as? Bool != true, tries > 0 else { return }
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) { self?.showChat(id, tries: tries - 1) }
        }
    }
    #endif

    // ----- flash:// links -----
    // Another app on this Mac can say it opens them too, such as a phone app built here, which macOS then refuses to
    // open. On this Mac they are this app's.
    func claimLinks() {
        guard let link = URL(string: "flash://open") else { return }
        let mine = Bundle.main.bundleURL
        let now = NSWorkspace.shared.urlForApplication(toOpen: link)
        let handler = now?.standardizedFileURL.path ?? "<no handler>"
        if handler == mine.standardizedFileURL.path {
            linkClaimAttemptedHandler = nil
            return
        }
        // macOS may request consent. Never keep reopening the same prompt
        // on every focus change if the user declines.
        guard !linkClaimInFlight, linkClaimAttemptedHandler != handler else { return }
        linkClaimInFlight = true
        linkClaimAttemptedHandler = handler
        NSWorkspace.shared.setDefaultApplication(at: mine, toOpenURLsWithScheme: "flash") { [weak self] error in
            DispatchQueue.main.async {
                self?.linkClaimInFlight = false
                if let error { NSLog("Flash link registration: %@", error.localizedDescription) }
                // The next foreground check verifies the actual handler. A
                // successful callback alone is not proof it stayed selected.
            }
        }
    }

    func application(_ app: NSApplication, open urls: [URL]) {
        for url in urls where url.scheme == "flash" {
            let prompt = URLComponents(url: url, resolvingAgainstBaseURL: false)?.queryItems?.first { $0.name == "prompt" }?.value
            if let prompt = prompt, let base = base { pendingPrompt = prompt; open(base) }
            else if let prompt = prompt { pendingPrompt = prompt }
            window?.makeKeyAndOrderFront(nil)
        }
    }

    // ----- Flash's timers and alarms -----
    // Stop, Snooze, Pause, Resume or Cancel, from a notification or the menu bar: the page asks Flash (clockAct), and
    // the change comes back to every device, this one too.
    func clockAct(_ action: String, _ id: String) {
        if action == "open" { window.makeKeyAndOrderFront(nil); NSApp.activate(ignoringOtherApps: true); return }
        guard let data = try? JSONSerialization.data(withJSONObject: [action, id]),
              let args = String(data: data, encoding: .utf8) else { return }
        // With another server's page open, this Flash is asked itself: that page's timers are its own.
        if let open = web.url, let base = base, open.host != base.host || open.port != base.port {
            askFlash(base, ["name": "clock-act", "arg": action, "id": id]); return
        }
        web.evaluateJavaScript("(() => { const [a, i] = \(args); if (typeof clockAct === 'function') "
                               + "clockAct(a, { id: i }).catch(() => {}); })();", completionHandler: nil)
    }

    // One command to the Flash this app shows, with its link's token, for when its page isn't the one open.
    func askFlash(_ base: URL, _ command: [String: String]) {
        guard var parts = URLComponents(url: base, resolvingAgainstBaseURL: false),
              let token = parts.queryItems?.first(where: { $0.name == "token" })?.value,
              let body = try? JSONSerialization.data(withJSONObject: command) else { return }
        parts.path = "/api/command"
        parts.queryItems = nil
        guard let url = parts.url else { return }
        var ask = URLRequest(url: url)
        ask.httpMethod = "POST"
        ask.httpBody = body
        ask.setValue("application/json", forHTTPHeaderField: "Content-Type")
        ask.setValue(token, forHTTPHeaderField: "X-Flash-Token")
        URLSession.shared.dataTask(with: ask).resume()
    }

    func userNotificationCenter(_ center: UNUserNotificationCenter, willPresent notification: UNNotification,
                                withCompletionHandler done: @escaping (UNNotificationPresentationOptions) -> Void) {
        // Up even with Flash in front, as the Clock's are; the jingle Flash plays is the sound.
        if #available(macOS 11.0, *) { done([.banner, .list]) } else { done([.alert]) }
    }

    func userNotificationCenter(_ center: UNUserNotificationCenter, didReceive response: UNNotificationResponse,
                                withCompletionHandler done: @escaping () -> Void) {
        let id = response.notification.request.content.userInfo["clock"] as? String ?? ""
        switch response.actionIdentifier {
        case Ringer.stopAction: if !id.isEmpty { clockAct("stop", id) }
        // Closed while it rings: stopped, as the Clock's alert is. One closed later, after it stopped, is left be.
        case UNNotificationDismissActionIdentifier: if ringer.items.contains(where: { $0.id == id && $0.ringing }) {
            clockAct("stop", id)
        }
        case Ringer.snoozeAction: if !id.isEmpty { clockAct("snooze", id) }
        default: clockAct("open", id)
        }
        done()
    }

    // ----- the window: hidden when closed, back from the Dock -----
    func applicationShouldHandleReopen(_ app: NSApplication, hasVisibleWindows: Bool) -> Bool {
        if !hasVisibleWindows { window.makeKeyAndOrderFront(nil) }
        return true
    }

    // ----- what a browser does for a page -----
    // other sites in the browser; Flash's own pages here
    func webView(_ view: WKWebView, decidePolicyFor action: WKNavigationAction, decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        if let url = action.request.url, let base = base, url.host != base.host || url.port != base.port,
           ["http", "https", "mailto"].contains(url.scheme ?? "") {
            // Another Flash server, opened from the Flash servers page: at a port of its own on this Mac, under
            // "localhost" (servers.py). It opens here, and so do its own pages from then on.
            if url.scheme == "http", url.host == "localhost", let port = url.port {
                if url.path.hasPrefix("/flash-gate/open/"), isFlash(action.sourceFrame.securityOrigin) {
                    servers.insert(port)
                }
                if servers.contains(port) {
                    decisionHandler(action.shouldPerformDownload ? .download : .allow); return
                }
            }
            NSWorkspace.shared.open(url); decisionHandler(.cancel); return
        }
        if action.shouldPerformDownload { decisionHandler(.download); return }
        decisionHandler(.allow)
    }

    func webView(_ view: WKWebView, decidePolicyFor response: WKNavigationResponse, decisionHandler: @escaping (WKNavigationResponsePolicy) -> Void) {
        decisionHandler(response.canShowMIMEType ? .allow : .download)
    }

    // a link that opens a new window (target=_blank)
    func webView(_ view: WKWebView, createWebViewWith config: WKWebViewConfiguration, for action: WKNavigationAction,
                 windowFeatures: WKWindowFeatures) -> WKWebView? {
        if let url = action.request.url { NSWorkspace.shared.open(url) }
        return nil
    }

    // the microphone and camera, for voice mode and calls: macOS asks the user once, for the app
    @available(macOS 12.0, *)
    func webView(_ view: WKWebView, requestMediaCapturePermissionFor origin: WKSecurityOrigin, initiatedByFrame frame: WKFrameInfo,
                 type: WKMediaCaptureType, decisionHandler: @escaping (WKPermissionDecision) -> Void) {
        decisionHandler(origin.host == base?.host ? .grant : .prompt)
    }

    // <input type=file>
    func webView(_ view: WKWebView, runOpenPanelWith params: WKOpenPanelParameters, initiatedByFrame frame: WKFrameInfo,
                 completionHandler: @escaping ([URL]?) -> Void) {
        let panel = NSOpenPanel()
        panel.allowsMultipleSelection = params.allowsMultipleSelection
        panel.canChooseDirectories = params.allowsDirectories
        panel.beginSheetModal(for: window) { done in completionHandler(done == .OK ? panel.urls : nil) }
    }

    // ----- printing: the Mac's print window over this one -----
    // The page posts {id, name, pdf (base64)}, and is told how it went as window.flashPrinted(id, printed): false when
    // Cancel was pressed or nothing could print.
    private var printing = ""

    func printSheets(_ sheets: [String: Any]) {
        guard let id = sheets["id"] as? String, id.allSatisfy({ $0.isASCII && ($0.isLetter || $0.isNumber) }) else { return }
        let info = NSPrintInfo.shared.copy() as! NSPrintInfo
        info.topMargin = 0; info.bottomMargin = 0; info.leftMargin = 0; info.rightMargin = 0
        guard printing.isEmpty, let text = sheets["pdf"] as? String, let data = Data(base64Encoded: text),
              let pages = PDFDocument(data: data),
              let job = pages.printOperation(for: info, scalingMode: .pageScaleToFit, autoRotate: true) else {
            sayPrinted(id, false); return
        }
        printing = id
        job.jobTitle = sheets["name"] as? String ?? "Whiteboard"
        job.showsPrintPanel = true
        job.showsProgressPanel = true
        job.runModal(for: window, delegate: self, didRun: #selector(sheetsRan(_:printed:info:)), contextInfo: nil)
    }

    @objc func sheetsRan(_ job: NSPrintOperation, printed: Bool, info: UnsafeMutableRawPointer?) {
        let id = printing
        printing = ""
        sayPrinted(id, printed)
    }

    private func sayPrinted(_ id: String, _ printed: Bool) {
        web.evaluateJavaScript("window.flashPrinted && window.flashPrinted('\(id)', \(printed))", completionHandler: nil)
    }

    // alert(), confirm(): the page uses its own dialogs, but anything that slips through still shows
    func webView(_ view: WKWebView, runJavaScriptAlertPanelWithMessage message: String, initiatedByFrame frame: WKFrameInfo,
                 completionHandler: @escaping () -> Void) {
        let alert = NSAlert(); alert.messageText = message; alert.beginSheetModal(for: window) { _ in completionHandler() }
    }

    func webView(_ view: WKWebView, runJavaScriptConfirmPanelWithMessage message: String, initiatedByFrame frame: WKFrameInfo,
                 completionHandler: @escaping (Bool) -> Void) {
        let alert = NSAlert(); alert.messageText = message; alert.addButton(withTitle: "OK"); alert.addButton(withTitle: "Cancel")
        alert.beginSheetModal(for: window) { r in completionHandler(r == .alertFirstButtonReturn) }
    }

    // downloads go to Downloads, under the name the page gives
    func webView(_ view: WKWebView, navigationAction: WKNavigationAction, didBecome download: WKDownload) { download.delegate = self }
    func webView(_ view: WKWebView, navigationResponse: WKNavigationResponse, didBecome download: WKDownload) { download.delegate = self }
    func download(_ download: WKDownload, decideDestinationUsing response: URLResponse, suggestedFilename: String,
                  completionHandler: @escaping (URL?) -> Void) {
        let folder = FileManager.default.urls(for: .downloadsDirectory, in: .userDomainMask)[0]
        var dest = folder.appendingPathComponent(suggestedFilename), n = 2
        let stem = (suggestedFilename as NSString).deletingPathExtension, ext = (suggestedFilename as NSString).pathExtension
        while FileManager.default.fileExists(atPath: dest.path) {
            dest = folder.appendingPathComponent(ext.isEmpty ? "\(stem) \(n)" : "\(stem) \(n).\(ext)"); n += 1
        }
        completionHandler(dest)
    }

    // the page gone blank (its process ended): load it again
    func webViewWebContentProcessDidTerminate(_ view: WKWebView) { if let base = base { open(base) } }
    func webView(_ view: WKWebView, didStartProvisionalNavigation navigation: WKNavigation!) {
        head.stopPreview()
    }
    func webView(_ view: WKWebView, didFinish navigation: WKNavigation!) {
        head.stop()             // whatever the last page was waiting for went with it
        tellPage()
        if view.pageZoom != 1 { setZoom(view.pageZoom) }
    }

    // ----- Permissions: what macOS lets Flash.app do, and asking for the rest -----
    // The page (Settings, Health check) posts {do: "status"}, {do: "request", which: ID or "all"}, {do: "settings",
    // which: ID} or {do: "restart"}; each answer is window.flashPermissions({permissions, owner, note}).
    func isFlash(_ origin: WKSecurityOrigin) -> Bool {
        guard let base = base else { return false }
        return origin.host == base.host && origin.port == (base.port ?? 0)
    }

    func isServer(_ origin: WKSecurityOrigin) -> Bool {
        return origin.host == "localhost" && servers.contains(origin.port)
    }

    func permissionsAsked(_ body: Any) {
        guard let ask = body as? [String: Any], let what = ask["do"] as? String else { return }
        let which = ask["which"] as? String ?? ""
        switch what {
        case "request": request(which == "all" ? permissions.map { $0.id } : [which]) { self.report("") }
        case "settings": openPane(which); report("")
        case "restart": restartHere()
        default: report("")
        }
    }

    // granted, denied, ask (macOS has not asked yet), or unknown (only System Settings shows it)
    func state(_ id: String) -> String {
        switch id {
        case "accessibility": return AXIsProcessTrusted() ? "granted" : (UserDefaults.standard.bool(forKey: "asked.accessibility") ? "denied" : "ask")
        case "screen":
            if CGPreflightScreenCaptureAccess() { return "granted" }
            return UserDefaults.standard.bool(forKey: "asked.screen") ? "denied" : "ask"
        case "fullDisk":
            // macOS's own list of what each app may do: only an app with Full Disk Access can open it.
            let tcc = NSHomeDirectory() + "/Library/Application Support/com.apple.TCC/TCC.db"
            let fd = Darwin.open(tcc, O_RDONLY)
            if fd >= 0 { Darwin.close(fd); return "granted" }
            return errno == ENOENT ? "unknown" : "denied"
        case "automation":
            var seen: [String] = []
            for app in scripted { seen.append(automation(app, ask: false)) }
            if seen.contains("denied") { return "denied" }
            if seen.contains("ask") { return "ask" }
            return seen.contains("granted") ? "granted" : "ask"
        case "microphone": return media(AVCaptureDevice.authorizationStatus(for: .audio))
        case "camera": return media(AVCaptureDevice.authorizationStatus(for: .video))
        case "speech":
            switch SFSpeechRecognizer.authorizationStatus() {
            case .authorized: return "granted"
            case .notDetermined: return "ask"
            default: return "denied"
            }
        case "contacts":
            switch CNContactStore.authorizationStatus(for: .contacts) {
            case .authorized: return "granted"
            case .notDetermined: return "ask"
            default: return "denied"
            }
        default: return "unknown"
        }
    }

    func media(_ status: AVAuthorizationStatus) -> String {
        switch status {
        case .authorized: return "granted"
        case .notDetermined: return "ask"
        default: return "denied"
        }
    }

    // Whether this app may send another app Apple events (Automation): asked of macOS, which asks the user when ASK is
    // true and it has not yet. Only for an app that is running; System Events is started for it, out of sight.
    func automation(_ bundle: String, ask: Bool) -> String {
        var running = !NSRunningApplication.runningApplications(withBundleIdentifier: bundle).isEmpty
        if !running && ask && bundle == "com.apple.systemevents",
           let url = NSWorkspace.shared.urlForApplication(withBundleIdentifier: bundle) {
            let config = NSWorkspace.OpenConfiguration(); config.activates = false; config.hides = true
            let started = DispatchSemaphore(value: 0)
            NSWorkspace.shared.openApplication(at: url, configuration: config) { _, _ in started.signal() }
            _ = started.wait(timeout: .now() + 5)
            Thread.sleep(forTimeInterval: 0.5)
            running = true
        }
        guard running else { return "unknown" }
        var target = AEAddressDesc()
        let id = Array(bundle.utf8)
        let made = id.withUnsafeBytes { AECreateDesc(DescType(typeApplicationBundleID), $0.baseAddress, $0.count, &target) }
        guard made == OSErr(noErr) else { return "unknown" }
        defer { AEDisposeDesc(&target) }
        let said = AEDeterminePermissionToAutomateTarget(&target, AEEventClass(typeWildCard), AEEventID(typeWildCard), ask)
        switch said {
        case OSStatus(noErr): return "granted"
        case OSStatus(errAEEventNotPermitted): return "denied"
        case OSStatus(errAEEventWouldRequireUserConsent): return "ask"
        default: return "unknown"
        }
    }

    // Each of IDS in turn: macOS's own question where it still has one to ask, else its list in System Settings,
    // where Flash is turned on by hand. Only one list opens, the first still needed.
    func request(_ ids: [String], done: @escaping () -> Void) {
        var pane: String?
        var left = ids
        func next() {
            guard !left.isEmpty else {
                DispatchQueue.main.async {
                    if let pane = pane { self.openPane(pane) }
                    done()
                }
                return
            }
            let id = left.removeFirst()
            let now = state(id)
            if now == "granted" { next(); return }
            let settings = { if pane == nil { pane = id }; next() }
            switch id {
            case "accessibility":
                if now == "ask" {
                    UserDefaults.standard.set(true, forKey: "asked.accessibility")
                    let prompt = kAXTrustedCheckOptionPrompt.takeUnretainedValue() as String
                    _ = AXIsProcessTrustedWithOptions([prompt: true] as CFDictionary)
                    next()
                } else { settings() }
            case "screen":
                if now == "ask" {
                    UserDefaults.standard.set(true, forKey: "asked.screen")
                    _ = CGRequestScreenCaptureAccess()
                    next()
                } else { settings() }
            case "microphone", "camera":
                if now == "ask" {
                    AVCaptureDevice.requestAccess(for: id == "camera" ? .video : .audio) { _ in next() }
                } else { settings() }
            case "speech":
                if now == "ask" { SFSpeechRecognizer.requestAuthorization { _ in next() } } else { settings() }
            case "contacts":
                if now == "ask" { CNContactStore().requestAccess(for: .contacts) { _, _ in next() } } else { settings() }
            case "automation":
                DispatchQueue.global(qos: .userInitiated).async {
                    var denied = false
                    for app in scripted where self.automation(app, ask: true) == "denied" { denied = true }
                    if denied { settings() } else { next() }
                }
            default: settings()   // Full Disk Access and System Audio Recording: only in System Settings
            }
        }
        DispatchQueue.global(qos: .userInitiated).async { next() }
    }

    // System Settings at Privacy & Security's list for ID. For Full Disk Access, which has no question of its own,
    // Flash.app is shown in the Finder too, to drag into the list.
    func openPane(_ id: String) {
        guard let found = permissions.first(where: { $0.id == id }),
              let url = URL(string: "x-apple.systempreferences:com.apple.preference.security?\(found.pane)") else { return }
        NSWorkspace.shared.open(url)
        if id == "fullDisk" {
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.8) {
                NSWorkspace.shared.activateFileViewerSelecting([Bundle.main.bundleURL])
            }
        }
    }

    // Whether the Flash this window shows was started by this app (its permissions are Flash.app's) or by another
    // (Terminal and the like: its permissions are that app's).
    func owner() -> String {
        guard let data = FileManager.default.contents(atPath: launch.running),
              let found = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { return "app" }
        let app = found["app"] as? String ?? ""
        return app.isEmpty ? "other" : "app"
    }

    func report(_ note: String) {
        DispatchQueue.global(qos: .userInitiated).async {
            let list = permissions.map { p -> [String: String] in
                ["id": p.id, "name": p.name, "why": p.why, "state": self.state(p.id)]
            }
            let answer: [String: Any] = ["permissions": list, "owner": self.owner(), "note": note,
                                         "app": Bundle.main.bundlePath]
            guard let data = try? JSONSerialization.data(withJSONObject: answer),
                  let json = String(data: data, encoding: .utf8) else { return }
            DispatchQueue.main.async {
                self.web.evaluateJavaScript("window.flashPermissions && window.flashPermissions(\(json))", completionHandler: nil)
            }
        }
    }

    // A Flash another app started (Terminal and the like) stopped, and started again by this one, so what macOS lets
    // it do is Flash.app's.
    func restartHere() {
        DispatchQueue.global(qos: .userInitiated).async {
            self.stopOther()
            DispatchQueue.main.async { self.base = nil; self.startFlash() }
        }
    }

    func stopOther() {
        if let data = FileManager.default.contents(atPath: launch.running),
           let found = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
           let pid = found["pid"] as? Int, pid > 0 {
            kill(pid_t(pid), SIGTERM)
            for _ in 0..<40 where kill(pid_t(pid), 0) == 0 { Thread.sleep(forTimeInterval: 0.1) }
        }
        try? FileManager.default.removeItem(atPath: launch.running)
    }

    // ----- the menu bar: Flash, Edit (so copy and paste work), View, Window -----
    func menus() {
        let bar = NSMenu()
        func menu(_ title: String, _ items: [NSMenuItem]) {
            let top = NSMenuItem(); let m = NSMenu(title: title); items.forEach { m.addItem($0) }; top.submenu = m; bar.addItem(top)
        }
        func item(_ t: String, _ a: Selector?, _ k: String, _ mods: NSEvent.ModifierFlags = .command) -> NSMenuItem {
            let i = NSMenuItem(title: t, action: a, keyEquivalent: k); i.keyEquivalentModifierMask = mods; return i
        }
        menu("Flash", [item("About Flash", #selector(NSApplication.orderFrontStandardAboutPanel(_:)), ""), .separator(),
                       item("Hide Flash", #selector(NSApplication.hide(_:)), "h"),
                       item("Quit Flash", #selector(NSApplication.terminate(_:)), "q")])
        menu("Edit", [item("Undo", Selector(("undo:")), "z"), item("Redo", Selector(("redo:")), "Z"), .separator(),
                      item("Cut", #selector(NSText.cut(_:)), "x"), item("Copy", #selector(NSText.copy(_:)), "c"),
                      item("Paste", #selector(NSText.paste(_:)), "v"), item("Select All", #selector(NSText.selectAll(_:)), "a")])
        menu("View", [item("Reload", #selector(reload), "r"), item("Actual Size", #selector(zoomReset), "0"),
                      item("Zoom In", #selector(zoomIn), "+"), item("Zoom Out", #selector(zoomOut), "-"), .separator(),
                      item("Enter Full Screen", #selector(NSWindow.toggleFullScreen(_:)), "f", [.command, .control])])
        menu("Window", [item("Minimize", #selector(NSWindow.performMiniaturize(_:)), "m"),
                        item("Close", #selector(NSWindow.performClose(_:)), "w")])
        NSApp.mainMenu = bar
    }
    @objc func reload() { web.reload() }
    @objc func zoomReset() { setZoom(1) }
    @objc func zoomIn() { setZoom(min(3, web.pageZoom + 0.1)) }
    @objc func zoomOut() { setZoom(max(0.5, web.pageZoom - 0.1)) }
    // The window's buttons do not grow with the page: the page is told, so its title bar stays their size.
    func setZoom(_ z: CGFloat) {
        web.pageZoom = z
        web.evaluateJavaScript("window.flashAppZoom && window.flashAppZoom(\(Double(z)))", completionHandler: nil)
    }
}

// ----- Flash's timers and alarms, rung as the Mac's own -----
// The page hands over Flash's clock each time it changes. Each one that will ring gets a notification at its second,
// set ahead with macOS, so it comes up on time even while Flash is busy; one stopped or snoozed anywhere (the phone,
// the watch, the page) is taken back, and one ringing is cleared once it is stopped. While this app does this it says
// so in clock-mac.json (its process and whether macOS lets it notify), and Flash posts no second notification of its
// own. A running timer counts down in the menu bar, with its buttons in the menu under it.
final class Ringer: NSObject, NSMenuDelegate {
    static let category = "flash.clock"
    static let stopAction = "flash.clock.stop"
    static let snoozeAction = "flash.clock.snooze"
    static let prefix = "flash.clock."
    static let menuBarKey = "FlashClockInMenuBar"

    struct Item {
        let id: String, kind: String, title: String, time: String
        let due: Date?, ends: Date?, remaining: Double, paused: Bool, ringing: Bool
        // Set in the Mac's own Clock too (clock.py, sysclock): Clock rings it, so no second notification here.
        var inSystemClock = false
        var isTimer: Bool { kind == "timer" }
    }

    let home: URL
    let act: (String, String) -> Void
    var items: [Item] = []
    var allowed = false
    var asked = false
    var status: NSStatusItem?
    var ticker: Timer?

    init(home: URL, act: @escaping (String, String) -> Void) {
        self.home = home
        self.act = act
        super.init()
    }

    func setUp() {
        UserDefaults.standard.register(defaults: [Self.menuBarKey: true])
        let center = UNUserNotificationCenter.current()
        let stop = UNNotificationAction(identifier: Self.stopAction, title: "Stop", options: [])
        let snooze = UNNotificationAction(identifier: Self.snoozeAction, title: "Snooze", options: [])
        center.setNotificationCategories([UNNotificationCategory(
            identifier: Self.category, actions: [stop, snooze], intentIdentifiers: [],
            options: [.customDismissAction])])
        center.getNotificationSettings { settings in
            DispatchQueue.main.async {
                self.allowed = settings.authorizationStatus == .authorized || settings.authorizationStatus == .provisional
                self.tellFlash()
            }
        }
    }

    // What clock-mac.json says: this app's process, and whether its notifications can show. Gone when it quits.
    func tellFlash() {
        let told: [String: Any] = ["pid": Int(ProcessInfo.processInfo.processIdentifier), "allowed": allowed,
                                   "at": Date().timeIntervalSince1970]
        guard let data = try? JSONSerialization.data(withJSONObject: told) else { return }
        try? data.write(to: home.appendingPathComponent("clock-mac.json"), options: .atomic)
    }

    func quit() {
        try? FileManager.default.removeItem(at: home.appendingPathComponent("clock-mac.json"))
    }

    // {skew, items}: Flash's own items (clock.py's describe), with times on Flash's clock; SKEW is how far Flash's
    // clock is ahead of this Mac's, so each rings on Flash's second.
    func take(_ told: [String: Any]) {
        let skew = (told["skew"] as? Double) ?? 0
        let at = { (v: Any?) -> Date? in
            guard let secs = v as? Double, secs > 0 else { return nil }
            return Date(timeIntervalSince1970: secs - skew)
        }
        items = ((told["items"] as? [[String: Any]]) ?? []).compactMap { j in
            guard let id = j["id"] as? String, !id.isEmpty else { return nil }
            let kind = j["kind"] as? String ?? "timer"
            let paused = j["paused"] as? Bool ?? false
            var item = Item(id: id, kind: kind, title: (j["title"] as? String) ?? (kind == "timer" ? "Timer" : "Alarm"),
                        time: j["time"] as? String ?? "", due: at(j["due"]),
                        ends: kind == "timer" && !paused ? at(j["ends"]) : nil,
                        remaining: j["remaining"] as? Double ?? 0, paused: paused,
                        ringing: !(j["ringing"] is NSNull) && j["ringing"] != nil)
            item.inSystemClock = j["system"] is [String: Any]
            return item
        }
        schedule()
        drawMenuBar()
    }

    func schedule() {
        let center = UNUserNotificationCenter.current()
        var wanted: [String: UNNotificationRequest] = [:]
        for it in items where !it.ringing && !it.inSystemClock {
            guard let due = it.due, due.timeIntervalSinceNow > 0.5 else { continue }
            let content = UNMutableNotificationContent()
            content.title = it.title
            content.body = it.isTimer ? "Time's up." : "It's \(it.time)."
            content.categoryIdentifier = Self.category
            content.threadIdentifier = Self.category
            content.userInfo = ["clock": it.id]
            if #available(macOS 12.0, *) { content.interruptionLevel = .timeSensitive }
            // No sound of its own: Flash plays the jingle chosen in Settings while it rings.
            let name = Self.prefix + it.id + "." + String(Int(due.timeIntervalSince1970))
            wanted[name] = UNNotificationRequest(
                identifier: name, content: content,
                trigger: UNTimeIntervalNotificationTrigger(timeInterval: due.timeIntervalSinceNow, repeats: false))
        }
        if !wanted.isEmpty && !asked {
            asked = true
            center.requestAuthorization(options: [.alert, .sound]) { yes, _ in
                DispatchQueue.main.async { self.allowed = yes; self.tellFlash() }
            }
        }
        tellFlash()
        let ringing = Set(items.filter(\.ringing).map(\.id))
        center.getPendingNotificationRequests { pending in
            let have = Set(pending.map(\.identifier))
            center.removePendingNotificationRequests(withIdentifiers: Array(have.filter {
                $0.hasPrefix(Self.prefix) && wanted[$0] == nil
            }))
            for (name, request) in wanted where !have.contains(name) { center.add(request) }
        }
        // One rung here and stopped anywhere: off the screen and out of Notification Center.
        center.getDeliveredNotifications { shown in
            let done = shown.map(\.request).filter { r in
                r.identifier.hasPrefix(Self.prefix) && !ringing.contains(r.content.userInfo["clock"] as? String ?? "")
            }
            center.removeDeliveredNotifications(withIdentifiers: done.map(\.identifier))
        }
    }

    // ----- the menu bar: the timer that ends soonest, counting, or what rings -----
    var lead: Item? {
        items.first(where: \.ringing)
            ?? items.filter { $0.isTimer && !$0.paused }.min { ($0.ends ?? .distantFuture) < ($1.ends ?? .distantFuture) }
            ?? items.first { $0.isTimer }
    }

    func drawMenuBar() {
        guard UserDefaults.standard.bool(forKey: Self.menuBarKey), let lead = lead else {
            if let status = status { NSStatusBar.system.removeStatusItem(status); self.status = nil }
            ticker?.invalidate(); ticker = nil
            return
        }
        if status == nil {
            let made = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
            let menu = NSMenu()
            menu.delegate = self
            made.menu = menu
            status = made
        }
        if ticker == nil {
            ticker = Timer.scheduledTimer(withTimeInterval: 1, repeats: true) { [weak self] _ in self?.drawMenuBar() }
        }
        guard let button = status?.button else { return }
        let symbol = lead.ringing ? "alarm.fill" : lead.paused ? "pause.circle" : "timer"
        if #available(macOS 11.0, *) {
            button.image = NSImage(systemSymbolName: symbol, accessibilityDescription: lead.title)
            button.imagePosition = .imageLeading
        }
        let text = lead.ringing ? lead.title : Self.clockText(left(lead))
        button.title = " " + text
        button.font = NSFont.monospacedDigitSystemFont(ofSize: NSFont.systemFontSize, weight: .regular)
        button.toolTip = lead.title
    }

    func left(_ it: Item) -> Double {
        if it.paused { return it.remaining }
        return max(0, (it.ends ?? it.due ?? Date()).timeIntervalSinceNow)
    }

    static func clockText(_ seconds: Double) -> String {
        let s = max(0, Int(seconds.rounded(.up)))
        let h = s / 3600, m = (s % 3600) / 60, sec = s % 60
        return h > 0 ? String(format: "%d:%02d:%02d", h, m, sec) : String(format: "%d:%02d", m, sec)
    }

    // Built each time it opens, so its times are now's.
    func menuNeedsUpdate(_ menu: NSMenu) {
        menu.removeAllItems()
        for it in items where it.isTimer || it.ringing {
            let when = it.ringing ? (it.isTimer ? "Time's up" : "It's \(it.time)")
                : it.paused ? "Paused, \(Self.clockText(it.remaining)) left" : "\(Self.clockText(left(it))) left"
            let head = NSMenuItem(title: "\(it.title)  \(when)", action: nil, keyEquivalent: "")
            head.isEnabled = false
            menu.addItem(head)
            if it.ringing {
                menu.addItem(entry("Stop", "stop", it.id))
                menu.addItem(entry("Snooze", "snooze", it.id))
            } else {
                menu.addItem(entry(it.paused ? "Resume" : "Pause", it.paused ? "resume" : "pause", it.id))
                menu.addItem(entry("Cancel", "cancel", it.id))
            }
            menu.addItem(.separator())
        }
        menu.addItem(entry("Open Flash", "open", ""))
        menu.addItem(entry("Hide timers in the menu bar", "hide", ""))
    }

    func entry(_ title: String, _ action: String, _ id: String) -> NSMenuItem {
        let item = NSMenuItem(title: title, action: #selector(pressed(_:)), keyEquivalent: "")
        item.target = self
        item.representedObject = [action, id]
        item.indentationLevel = id.isEmpty ? 0 : 1
        return item
    }

    @objc func pressed(_ item: NSMenuItem) {
        guard let pair = item.representedObject as? [String], pair.count == 2 else { return }
        if pair[0] == "hide" {
            UserDefaults.standard.set(false, forKey: Self.menuBarKey)
            drawMenuBar()
            return
        }
        act(pair[0], pair[1])
    }
}

// ----- Headphones -----
// What macOS itself tells an app of the headphones in use, for the page: whether they are in the ears and which way the
// head faces (Core Motion's headphone manager, macOS 14), and a press on them while the microphone is in use
// (AVAudioApplication, macOS 14). The page posts {do: "look"} to know whether they are in (answered with a "state";
// ask: macOS may ask to allow it now), "keep" with facing while voices have places around the head, "talk" while the
// microphone is in use, and "muted" as it is turned off on screen. It is told {what: "state" | "worn" | "facing" |
// "muted"} through window.flashHead. The turning is read from Core Motion and the page places the voices itself: the
// system's own head tracking, and somebody's own ear profile, need permissions a free developer account can't have.
final class HeadLink: NSObject {
    private let say: ([String: Any]) -> Void
    private var source: NSObject?
    private var worn = false
    private var facing = 0.0
    private var before = 0.0
    private var facedAt = Date.distantPast
    private var wide = false
    private var measuredAt = Date.distantPast
    private var presses: NSObjectProtocol?
    private var roomWatching = false
    private var roomFollowing = false
    // Read-only Connectors preview. It shares the sensor, not the room's
    // facing events, and has a short lease in case its page disappears.
    private var previewID: String?
    private var previewing = false
    private var previewLease: DispatchWorkItem?
    private var previewReference: NSObject?
    private var previewYaw = 0.0
    private var previewBefore = 0.0
    private var previewAt = Date.distantPast

    init(say: @escaping ([String: Any]) -> Void) { self.say = say }

    func take(_ asked: [String: Any]) {
        switch asked["do"] as? String ?? "" {
        case "look": look(ask: asked["ask"] as? Bool ?? false)
        case "keep": follow(asked["facing"] as? Bool ?? false)
        case "talk": talk(asked["on"] as? Bool ?? false)
        case "muted": mute(asked["on"] as? Bool ?? false)
        case "preview": preview(asked)
        default: break
        }
    }

    func stop() { stopPreview(); follow(false) }

    private func look(ask: Bool) {
        let known = source != nil
        guard start(ask: ask) else { state(); return }
        roomWatching = true
        // Newly asked, macOS takes a moment to say whether any are in.
        DispatchQueue.main.asyncAfter(deadline: .now() + (known || worn ? 0 : 1)) { [weak self] in self?.state() }
    }

    private func state() { say(["what": "state", "worn": worn && Self.soundInEars(), "wide": Self.ears() > 1]) }

    private func start(ask: Bool) -> Bool {
#if compiler(>=5.9)
        guard #available(macOS 14.0, *) else { return false }
        if source != nil { return true }
        let allowed = CMHeadphoneMotionManager.authorizationStatus()
        guard allowed == .authorized || ask && allowed == .notDetermined else { return false }
        let manager = CMHeadphoneMotionManager()
        guard manager.isDeviceMotionAvailable else { return false }
        source = manager
        manager.delegate = self
        manager.startConnectionStatusUpdates()
        return true
#else
        return false
#endif
    }

    fileprivate func wear(_ on: Bool) {
        guard worn != on else { return }
        worn = on
        if roomWatching { say(["what": "worn", "on": on]) }
        if !on && previewing {
            resetPreview()
            previewStatus("waiting")
        }
    }

    // The way the head faces, in degrees to the left of ahead. Ahead is where it mostly faces: somebody who turns their
    // chair has it follow them in half a minute.
    private func follow(_ on: Bool) {
        if on && !roomFollowing {
            facing = 0
            before = 0
        }
        roomFollowing = on
        if on && start(ask: false) { roomWatching = true }
        updateMotion()
    }

    private func preview(_ asked: [String: Any]) {
        guard let id = asked["id"] as? String, !id.isEmpty, id.count <= 64,
              let on = asked["on"] as? Bool else { return }
        guard on else {
            if previewID == id { stopPreview() }
            return
        }
        if previewID != id {
            stopPreview()
            previewID = id
        }
        previewLease?.cancel()
        let expires = DispatchWorkItem { [weak self] in
            if self?.previewID == id { self?.stopPreview() }
        }
        previewLease = expires
        DispatchQueue.main.asyncAfter(deadline: .now() + 5, execute: expires)
        if asked["reset"] as? Bool == true { resetPreview() }
#if compiler(>=5.9)
        guard #available(macOS 14.0, *) else { previewStatus("unsupported"); return }
        let allowed = CMHeadphoneMotionManager.authorizationStatus()
        let ask = asked["ask"] as? Bool == true
        if allowed == .notDetermined && !ask {
            if !previewing { previewStatus("permission") }
            return
        }
        guard allowed == .authorized || allowed == .notDetermined && ask else {
            previewing = false
            resetPreview()
            updateMotion()
            previewStatus("denied"); return
        }
        guard start(ask: ask), let manager = source as? CMHeadphoneMotionManager,
              manager.isDeviceMotionAvailable else {
            previewing = false
            resetPreview()
            updateMotion()
            previewStatus("waiting")
            return
        }
        previewing = true
        updateMotion()
#else
        previewStatus("unsupported")
#endif
    }

    private func previewStatus(_ status: String) {
        if let id = previewID { say(["what": "preview-state", "id": id, "status": status]) }
    }

    private func resetPreview() {
        previewReference = nil
        previewYaw = 0
        previewBefore = 0
        previewAt = .distantPast
    }

    func stopPreview() {
        previewLease?.cancel()
        previewLease = nil
        previewID = nil
        previewing = false
        resetPreview()
        updateMotion()
#if compiler(>=5.9)
        if #available(macOS 14.0, *), !roomWatching && !roomFollowing,
           let manager = source as? CMHeadphoneMotionManager {
            manager.stopConnectionStatusUpdates()
            manager.delegate = nil
            source = nil
            worn = false
        }
#endif
    }

    private func updateMotion() {
#if compiler(>=5.9)
        guard #available(macOS 14.0, *) else { return }
        let on = roomFollowing || previewing
        guard let manager = source as? CMHeadphoneMotionManager, manager.isDeviceMotionActive != on else { return }
        guard on else { manager.stopDeviceMotionUpdates(); return }
        manager.startDeviceMotionUpdates(to: .main) { [weak self, weak manager] motion, _ in
            guard let self, let manager, self.source === manager, let motion else { return }
            let up = motion.gravity, turn = motion.rotationRate
            let speed = -(turn.x * up.x + turn.y * up.y + turn.z * up.z) * 180 / Double.pi
            if self.previewing { self.showPreview(motion, speed: speed) }
            guard self.roomFollowing else { return }
            let passed = min(0.1, max(0, motion.timestamp - self.before))
            self.before = motion.timestamp
            self.facing = (self.facing + speed * passed) * exp(-passed / 25)
            guard Date().timeIntervalSince(self.facedAt) > 0.033 else { return }
            self.facedAt = Date()
            // Headphones can go down to one flat sound as their own microphone opens, and back as it closes.
            if Date().timeIntervalSince(self.measuredAt) > 1 {
                self.measuredAt = Date()
                self.wide = Self.ears() > 1
            }
            self.say(["what": "facing", "left": (self.facing * 10).rounded() / 10, "wide": self.wide])
        }
#endif
    }

#if compiler(>=5.9)
    @available(macOS 14.0, *)
    private func showPreview(_ motion: CMDeviceMotion, speed: Double) {
        guard let id = previewID, speed.isFinite else { return }
        if previewReference == nil {
            previewReference = motion.attitude.copy() as? CMAttitude
            previewBefore = motion.timestamp
        }
        guard let reference = previewReference as? CMAttitude,
              let relative = motion.attitude.copy() as? CMAttitude else { return }
        let passed = min(0.1, max(0, motion.timestamp - previewBefore))
        previewBefore = motion.timestamp
        previewYaw = (previewYaw + speed * passed).truncatingRemainder(dividingBy: 360)
        if previewYaw > 180 { previewYaw -= 360 }
        if previewYaw < -180 { previewYaw += 360 }
        guard Date().timeIntervalSince(previewAt) > 0.05 else { return }
        relative.multiply(byInverseOf: reference)
        let pitch = relative.pitch * 180 / Double.pi, roll = relative.roll * 180 / Double.pi
        guard previewYaw.isFinite, pitch.isFinite, roll.isFinite else { return }
        previewAt = Date()
        say(["what": "preview-pose", "id": id, "left": previewYaw, "pitch": pitch, "roll": roll])
    }
#endif

    // Pressing the headphones turns the microphone off and on, as in a call: macOS says so to the app that listens
    // (macOS 14). The page does the muting, wherever the press reached it from.
    private func talk(_ on: Bool) {
#if compiler(>=5.9)
        guard #available(macOS 14.0, *) else { return }
        let audio = AVAudioApplication.shared
        if let presses { NotificationCenter.default.removeObserver(presses) }
        presses = nil
        guard on else {
            try? audio.setInputMuteStateChangeHandler(nil)
            return
        }
        try? audio.setInputMuted(false)
        try? audio.setInputMuteStateChangeHandler { _ in true }
        presses = NotificationCenter.default.addObserver(forName: AVAudioApplication.inputMuteStateChangeNotification,
                                                         object: nil, queue: .main) { [weak self] note in
            guard let off = note.userInfo?[AVAudioApplication.muteStateKey] as? Bool else { return }
            self?.say(["what": "muted", "on": off])
        }
#endif
    }

    private func mute(_ off: Bool) {
#if compiler(>=5.9)
        guard #available(macOS 14.0, *), presses != nil, AVAudioApplication.shared.isInputMuted != off else { return }
        try? AVAudioApplication.shared.setInputMuted(off)
#endif
    }

    // Whether this Mac's sound goes over Bluetooth now. With headphones in as well, something can be said without the
    // room hearing it.
    static func soundInEars() -> Bool {
        guard let device = output() else { return false }
        var way = UInt32(0)
        var size = UInt32(MemoryLayout<UInt32>.size)
        var which = AudioObjectPropertyAddress(mSelector: kAudioDevicePropertyTransportType,
                                               mScope: kAudioObjectPropertyScopeGlobal,
                                               mElement: kAudioObjectPropertyElementMain)
        guard AudioObjectGetPropertyData(device, &which, 0, nil, &size, &way) == noErr else { return false }
        return way == kAudioDeviceTransportTypeBluetooth || way == kAudioDeviceTransportTypeBluetoothLE
    }

    // How many ears hear a sound of their own: one for headphones whose microphone is in use the old way, where a
    // voice can't be anywhere.
    static func ears() -> Int {
        guard let device = output() else { return 0 }
        var which = AudioObjectPropertyAddress(mSelector: kAudioDevicePropertyStreamConfiguration,
                                               mScope: kAudioDevicePropertyScopeOutput,
                                               mElement: kAudioObjectPropertyElementMain)
        var size = UInt32(0)
        guard AudioObjectGetPropertyDataSize(device, &which, 0, nil, &size) == noErr, size > 0 else { return 0 }
        let room = UnsafeMutableRawPointer.allocate(byteCount: Int(size),
                                                    alignment: MemoryLayout<AudioBufferList>.alignment)
        defer { room.deallocate() }
        guard AudioObjectGetPropertyData(device, &which, 0, nil, &size, room) == noErr else { return 0 }
        let streams = UnsafeMutableAudioBufferListPointer(room.assumingMemoryBound(to: AudioBufferList.self))
        return streams.reduce(0) { $0 + Int($1.mNumberChannels) }
    }

    private static func output() -> AudioDeviceID? {
        var device = AudioDeviceID(0)
        var size = UInt32(MemoryLayout<AudioDeviceID>.size)
        var which = AudioObjectPropertyAddress(mSelector: kAudioHardwarePropertyDefaultOutputDevice,
                                               mScope: kAudioObjectPropertyScopeGlobal,
                                               mElement: kAudioObjectPropertyElementMain)
        guard AudioObjectGetPropertyData(AudioObjectID(kAudioObjectSystemObject), &which, 0, nil, &size, &device) == noErr,
              device != 0 else { return nil }
        return device
    }
}

#if compiler(>=5.9)
@available(macOS 14.0, *)
extension HeadLink: CMHeadphoneMotionManagerDelegate {
    func headphoneMotionManagerDidConnect(_ manager: CMHeadphoneMotionManager) {
        DispatchQueue.main.async {
            if self.source === manager { self.wear(true) }
        }
    }
    func headphoneMotionManagerDidDisconnect(_ manager: CMHeadphoneMotionManager) {
        DispatchQueue.main.async {
            if self.source === manager { self.wear(false) }
        }
    }
}
#endif

// ----- The headphones' case -----
// Neither the button of a case nor its speaker is open to apps, but its lid can be seen: earbuds in an open case say so
// over Bluetooth, to anyone near, which is how a phone shows its card. The page asks for it with {do: "case", on,
// models (the paired earbuds' product numbers), near (the weakest signal that counts, in dBm), ask (macOS may ask to
// allow Bluetooth now)} and is told {what: "case-state", status: "on" | "permission" | "denied" | "off" |
// "unsupported"} and {what: "case", did: "opened" | "closed" | "snapped" | "seen", ...}. Nothing is connected to, and
// nothing is sent.

// case-watch: tests/test_case_lid.py runs from here to its end on its own.
// One broadcast from earbuds: the public part of it. Their address changes and the rest is encrypted, so it can say
// which model it is, not whose.
struct CaseNote: Equatable {
    let model: Int
    let closed: Bool        // the lid
    let opens: Int          // counts how often it was opened, 0 to 7 and round again
    let inside: Bool        // the earbud that says this is in the case: only then does it know the lid
    let both: Bool          // both are in the case
    let left: Int?, right: Int?, battery: Int?      // percent, in tens
    let charging: Bool      // the case

    init?(_ bytes: [UInt8]) {
        // The maker's number, "earbuds nearby", its length, and paired: one that is being paired is laid out otherwise.
        guard bytes.count >= 12, bytes[0] == 0x4C, bytes[1] == 0x00, bytes[2] == 0x07, bytes[3] == 0x19,
              bytes[4] == 0x01 else { return nil }
        func percent(_ tenths: UInt8) -> Int? { tenths > 10 ? nil : Int(tenths) * 10 }
        let state = bytes[7], buds = bytes[8], lid = bytes[10]
        model = Int(bytes[5]) | Int(bytes[6]) << 8
        inside = state & 0x40 != 0
        both = state & 0x04 != 0
        let leftSays = state & 0x20 != 0
        left = percent(leftSays ? buds & 0x0F : buds >> 4)
        right = percent(leftSays ? buds >> 4 : buds & 0x0F)
        battery = percent(bytes[9] & 0x0F)
        charging = bytes[9] & 0x40 != 0
        closed = lid & 0x08 != 0
        opens = Int(lid & 0x07)
    }
}

// What the lid did, from one broadcast after another. A closed case falls silent, and a broadcast can be missed, so the
// count of openings is read as well as the lid.
struct LidSense {
    enum Move: String { case opened, closed, snapped }
    static let snap = 2.0           // shut and open again this fast is done on purpose
    static let quiet = 2.0          // the one heard has gone this long before another is heard instead

    private var who = ""
    private var heardAt = -Double.infinity
    private var closed: Bool?
    private var closedAt = -Double.infinity
    private var opens = 0

    // WHO is where the broadcast came from, AT when in seconds. FIRST: watching has only just begun, so a lid that is
    // open was open before.
    mutating func take(_ note: CaseNote, from sender: String, at: Double, first: Bool = false) -> Move? {
        guard note.inside else { return nil }
        // Two earbuds, or two cases, can disagree for a moment: one is followed at a time.
        if sender != who && at - heardAt < Self.quiet { return nil }
        let same = sender == who
        let gone = at - heardAt
        who = sender
        heardAt = at
        let was = closed, count = opens
        closed = note.closed
        opens = note.opens
        if note.closed {
            guard was == false else { return nil }
            closedAt = at
            return .closed
        }
        switch was {
        case nil: return first ? nil : .opened
        case true?: return at - closedAt <= Self.snap ? .snapped : .opened
        case false?:
            guard count != note.opens else { return nil }
            // It was closed without a word of it.
            return same && gone <= Self.snap ? .snapped : .opened
        }
    }
}
// case-watch ends

final class CaseWatch: NSObject, CBCentralManagerDelegate {
    private let say: ([String: Any]) -> Void
    private let line = DispatchQueue(label: "app.flash.case")
    private var central: CBCentralManager?
    private var awake: NSObjectProtocol?
    private var on = false                  // these on the main queue, the rest on the line
    private var models: Set<Int> = []
    private var near = -65
    private var sense = LidSense()
    private var began = Date()
    private var told = Date.distantPast
    private var last: CaseNote?

    init(say: @escaping ([String: Any]) -> Void) { self.say = say }

    func take(_ asked: [String: Any]) {
        guard asked["on"] as? Bool == true else { stop(); return }
        let models = Set((asked["models"] as? [Int] ?? []).prefix(40))
        let near = min(-30, max(-100, asked["near"] as? Int ?? -65))
        line.async { self.models = models; self.near = near }
        if on, let central {
            tell(central.state)
            return
        }
        switch CBCentralManager.authorization {
        case .denied, .restricted: status("denied"); return
        case .notDetermined where asked["ask"] as? Bool != true: status("permission"); return
        default: break
        }
        on = true
        line.async { self.sense = LidSense(); self.last = nil; self.began = Date() }
        // Behind other windows macOS would slow Flash down, and miss the lid.
        awake = ProcessInfo.processInfo.beginActivity(options: .userInitiatedAllowingIdleSystemSleep,
                                                      reason: "Watching for the headphones' case")
        central = CBCentralManager(delegate: self, queue: line,
                                   options: [CBCentralManagerOptionShowPowerAlertKey: false])
    }

    func stop() {
        guard on else { return }
        on = false
        central?.delegate = nil
        central?.stopScan()
        central = nil
        if let awake { ProcessInfo.processInfo.endActivity(awake) }
        awake = nil
    }

    private func status(_ what: String) { say(["what": "case-state", "status": what]) }

    private func tell(_ state: CBManagerState) {
        switch state {
        case .poweredOn: status("on")
        case .poweredOff: status("off")
        case .unauthorized: status("denied")
        case .unsupported: status("unsupported")
        default: break                      // it says more in a moment
        }
    }

    func centralManagerDidUpdateState(_ central: CBCentralManager) {
        let state = central.state
        if state == .poweredOn {
            began = Date()
            central.scanForPeripherals(withServices: nil, options: [CBCentralManagerScanOptionAllowDuplicatesKey: true])
        }
        DispatchQueue.main.async {
            guard self.central === central else { return }
            // Turned down as macOS asked: asked for again later, it starts afresh.
            if state == .unauthorized { self.stop() }
            self.tell(state)
        }
    }

    func centralManager(_ central: CBCentralManager, didDiscover peripheral: CBPeripheral,
                        advertisementData: [String: Any], rssi: NSNumber) {
        guard let data = advertisementData[CBAdvertisementDataManufacturerDataKey] as? Data,
              let note = CaseNote([UInt8](data)), models.contains(note.model) else { return }
        let signal = rssi.intValue
        guard signal < 0, signal >= near else { return }
        let now = Date()
        let move = sense.take(note, from: peripheral.identifier.uuidString, at: now.timeIntervalSinceReferenceDate,
                              first: now.timeIntervalSince(began) < 3)
        // Its battery and how near it is, now and then as well.
        guard note.inside, move != nil || note != last && now.timeIntervalSince(told) > 5
                || now.timeIntervalSince(told) > 30 else { return }
        last = note
        told = now
        var said: [String: Any] = ["what": "case", "did": move?.rawValue ?? "seen", "lid": note.closed ? "closed" : "open",
                                   "both": note.both, "charging": note.charging, "model": note.model, "signal": signal]
        said["battery"] = note.battery
        said["left"] = note.left
        said["right"] = note.right
        DispatchQueue.main.async {
            guard self.central === central else { return }
            self.say(said)
        }
    }
}

let app = NSApplication.shared
let delegate = App()
app.delegate = delegate
app.setActivationPolicy(.regular)
app.run()
