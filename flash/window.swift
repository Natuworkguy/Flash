// Flash in a window of its own on a Mac: the web UI Flash serves, in a native window, not a browser tab.
//
// launcher.py compiles this into ~/Applications/Flash.app (swiftc, from Apple's Command Line Tools) and puts
// launch.json beside it in Resources: the command that starts Flash's web UI out of sight, and where it logs. The
// app starts it (or finds the one already running), waits for ~/.flash/web/running.json to name a link that
// answers, and opens it. A flash:// link opens the window with the link's prompt waiting in the message box.
// Closing the window hides it; the Dock icon brings it back. The page gets the microphone (voice mode), file
// pickers (uploads) and downloads (to Downloads); links to other sites open in the browser.

import Cocoa
import WebKit
import AVFoundation
import Speech
import Contacts
import ApplicationServices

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
                 WKScriptMessageHandler {
    var window: NSWindow!
    var web: WKWebView!
    var base: URL?
    var pendingPrompt: String?
    var ran: [String] = []                              // the command that started Flash, for what a failure says
    var starting = false                                // waiting for a Flash this app has just started
    var misses = 0                                      // looks in a row that the open page's Flash didn't answer
    var gaveUp = false                                  // Flash couldn't be started: said once, not tried again
    var full = false                                    // in full screen, or on the way in
    var lights: (right: CGFloat, mid: CGFloat)?         // where the window's own buttons are (measureLights)
    let launch: Launch = {
        let url = Bundle.main.url(forResource: "launch", withExtension: "json")!
        return try! JSONDecoder().decode(Launch.self, from: Data(contentsOf: url))
    }()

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
        if message.name == "flashOpen", message.frameInfo.isMainFrame, isFlash(message.frameInfo.securityOrigin),
           let text = message.body as? String, let url = URL(string: text),
           ["http", "https"].contains(url.scheme?.lowercased() ?? "") {
            NSWorkspace.shared.open(url); return
        }
        if message.name == "flashWindow", message.frameInfo.isMainFrame, isFlash(message.frameInfo.securityOrigin),
           let look = message.body as? [String: Any] {
            pageLook(look); return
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

    // ----- flash:// links -----
    func application(_ app: NSApplication, open urls: [URL]) {
        for url in urls where url.scheme == "flash" {
            let prompt = URLComponents(url: url, resolvingAgainstBaseURL: false)?.queryItems?.first { $0.name == "prompt" }?.value
            if let prompt = prompt, let base = base { pendingPrompt = prompt; open(base) }
            else if let prompt = prompt { pendingPrompt = prompt }
            window?.makeKeyAndOrderFront(nil)
        }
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
    func webView(_ view: WKWebView, didFinish navigation: WKNavigation!) {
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

let app = NSApplication.shared
let delegate = App()
app.delegate = delegate
app.setActivationPolicy(.regular)
app.run()
