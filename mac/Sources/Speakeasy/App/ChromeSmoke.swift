#if DEBUG
import AppKit
import SpeakeasyCore
import SpeakeasyClient
import SwiftUI

/// `Speakeasy --chrome-smoke <dir>` (SPK-667): the real app delegate with its menu bar, menu bar
/// icon menu, Home window, call bar and expanded call view, with invented data and no server. Checks:
/// 1. the app menu bar is there by default (Dock + Speakeasy/File/Edit/View/Window/Help, real items);
/// 2. Settings opens from every mode: default, menu bar only with no window, on a call (slim bar),
///    and with the expanded call view open; menu bar only gets its menu bar back while a window is up;
/// 3. the slim bar expands into the call screen and collapses back, by its button, View › Expand Call
///    and the window's close button, and the call screen has the iPhone call screen's parts.
/// Saves PNGs of the call bar and the call screen. Exit 0 = PASS.
extension AppDelegate {
    func runChromeSmoke(dir: String) {
        Task { @MainActor in
            do { try FileManager.default.createDirectory(atPath: dir, withIntermediateDirectories: true) }
            catch { print(error); exit(1) }
            let failures = await ChromeSmoke(delegate: self, dir: dir).run()
            print(failures.isEmpty ? "chrome-smoke ok" : "chrome-smoke FAILED: \(failures.count)")
            for f in failures { print("  - \(f)") }
            exit(failures.isEmpty ? 0 : 1)
        }
    }
}

@MainActor
struct ChromeSmoke {
    let delegate: AppDelegate
    let dir: String
    private static var failures: [String] = []

    private func check(_ ok: Bool, _ what: String) {
        print("\(ok ? "PASS" : "FAIL"): \(what)")
        if !ok { Self.failures.append(what) }
    }

    private func settle(_ seconds: Double = 0.6) async {
        try? await Task.sleep(nanoseconds: UInt64(seconds * 1_000_000_000))
    }

    func run() async -> [String] {
        PanelSmoke.setEnhancedAccessibility(true)
        let defaults = UserDefaults.standard
        let savedDock = defaults.object(forKey: Prefs.showInDock)
        defer { if let savedDock { defaults.set(savedDock, forKey: Prefs.showInDock) } else { defaults.removeObject(forKey: Prefs.showInDock) } }

        // 1. Default: Dock + menu bar.
        defaults.removeObject(forKey: Prefs.showInDock)
        await settle()
        check(NSApp.activationPolicy() == .regular, "default: a regular app (Dock icon and its menu bar), policy \(NSApp.activationPolicy().rawValue)")
        checkMainMenu()

        // 2a. Settings from the app menu (⌘,) in the default mode.
        await settingsOpens(from: "app menu Settings… (default)") { self.performMainMenu("Settings…") }
        // 2b. Settings from the menu bar icon's menu, default mode.
        checkStatusMenuEssentials("default")
        await settingsOpens(from: "menu bar icon › Settings… (default)") { self.performStatusMenu(AppChrome.settingsTitle) }

        // 2c. Menu bar only, nothing open: no Dock and no menu bar, but the icon's menu has Settings,
        // the window and Quit, and opening a window brings the menu bar back.
        defaults.set(false, forKey: Prefs.showInDock)
        await settle()
        check(NSApp.activationPolicy() == .accessory, "menu bar only, no window: lives in the menu bar icon (policy \(NSApp.activationPolicy().rawValue))")
        checkStatusMenuEssentials("menu bar only")
        await settingsOpens(from: "menu bar icon › Settings… (menu bar only)") {
            self.performStatusMenu(AppChrome.settingsTitle)
        } whileOpen: {
            check(NSApp.activationPolicy() == .regular, "menu bar only: the menu bar is back while Settings is open")
            check(self.menuItem(AppChrome.mainMenus[0], "Settings…") != nil, "menu bar only: the app menu has Settings… while a window is open")
        }
        await settle()
        check(NSApp.activationPolicy() == .accessory, "menu bar only: back to the menu bar icon after Settings closes")
        defaults.removeObject(forKey: Prefs.showInDock)
        await settle()

        // 3. A call: the slim bar, then the expanded call view.
        delegate.wireNow(true)
        MacNowModel.shared.demo = ChromeSmoke.demoHome
        delegate.native.showPreview(ChromeSmoke.liveCall(), workExpanded: false)
        await settle(1.0)
        let bar = delegate.native.panel.window
        check(bar.isVisible, "on a call: the slim call bar shows")
        check(AppCommands.shared.callOpen, "on a call: the menu bar knows a call is open")
        try? snapshot(bar, to: "call-bar.png")
        checkStatusMenuEssentials("on a call")
        check(statusItem("Expand call").map { !$0.isHidden } ?? false, "on a call: the menu bar icon's menu offers Expand call")
        await settingsOpens(from: "menu bar icon › Settings… (on a call)") { self.performStatusMenu(AppChrome.settingsTitle) }

        // Expand by the bar's own button.
        guard let expand = find("mac-now-call-expand", in: bar) else {
            check(false, "slim bar: has an Expand button (mac-now-call-expand)")
            dump(bar, "bar-accessibility.txt")
            return Self.failures
        }
        check(press(expand), "slim bar: Expand button handles a press")
        await settle(1.0)
        let callWindow = delegate.callWindow.window
        check(callWindow?.isVisible == true, "expand: the call screen window opens")
        check(!bar.isVisible, "expand: the slim bar steps aside for it")
        check(MacNowPresentation.shared.callExpanded && AppCommands.shared.callExpanded, "expand: the app and its menus know it's expanded")
        check(NSApp.activationPolicy() == .regular, "expand: the menu bar is there with the call screen")
        check(delegate.callSurfaceVisible, "expand: the call shortcut sees the call on screen (it ends the call, not a no-op)")
        if let w = callWindow {
            for id in ["mac-call-panel", "mac-call-transcript", "mac-call-caption", "mac-call-mute", "mac-call-end", "mac-call-collapse",
                       "mac-call-open-home"] {
                check(find(id, in: w) != nil, "call screen has \(id)")
            }
            check(find("mac-call-keyboard", in: w) == nil, "call screen: no Type button on a server without typed turns")
            check(w.frame.width >= MacNowLayout.callWindowMinimum.width && w.frame.height >= MacNowLayout.callWindowMinimum.height,
                  "call screen: at least its minimum size (\(Int(w.frame.width))×\(Int(w.frame.height)))")
            try? snapshot(w, to: "call-screen.png")
            NSApp.appearance = NSAppearance(named: .aqua)
            await settle(0.5)
            try? snapshot(w, to: "call-screen-light.png")
            NSApp.appearance = nil
        }
        check(menuItem("View", "Collapse Call") != nil, "expanded: View menu says Collapse Call")
        print("View menu: \(NSApp.mainMenu?.items.first { $0.title == "View" }?.submenu.map { Self.open($0); return $0 }?.items.map { "\($0.title)\($0.isEnabled ? "" : " (off)")" } ?? [])")
        await settingsOpens(from: "app menu Settings… (expanded call)") { self.performMainMenu("Settings…") }

        // Collapse by the call screen's own button.
        if let w = delegate.callWindow.window, let collapse = find("mac-call-collapse", in: w) {
            check(press(collapse), "call screen: Collapse handles a press")
            await settle(0.8)
            check(delegate.callWindow.window?.isVisible != true, "collapse: the call screen closes")
            check(bar.isVisible, "collapse: the slim bar is back")
            try? snapshot(bar, to: "call-bar-collapsed-again.png")
            check(!MacNowPresentation.shared.callExpanded, "collapse: no longer expanded")
        } else {
            check(false, "call screen: has Collapse")
        }

        // View › Expand Call, then the window's close button: back to the bar, the call goes on.
        performMainMenu("Expand Call")
        await settle(0.8)
        check(delegate.callWindow.window?.isVisible == true, "View › Expand Call opens the call screen")
        await callButtonsPress()
        delegate.callWindow.window?.performClose(nil)
        await settle(0.8)
        check(delegate.callWindow.window?.isVisible != true && bar.isVisible, "closing the call screen goes back to the slim bar")
        check(delegate.native.model.state.connection.isOpen, "closing the call screen doesn't end the call")

        // The menu bar icon's Expand call, then the call ends: the call screen closes with it.
        performStatusMenu("Expand call")
        await settle(0.8)
        check(delegate.callWindow.window?.isVisible == true, "menu bar icon › Expand call opens the call screen")
        var ended = delegate.native.model.state
        ended.connection = .idle
        delegate.native.model.state = ended
        await settle(0.8)
        check(delegate.callWindow.window?.isVisible != true, "the call ends: the call screen closes")
        check(!AppCommands.shared.callOpen, "the call ends: the menus know")

        return Self.failures
    }

    // MARK: The call screen's buttons (SPK-669)

    /// A server that takes typed turns and pictures, a call that can share its screen, and listening
    /// mode on in Settings › Beta: every button shows, in the iPhone dock's order with Share screen
    /// first, and each one reaches the call it controls. Then paused: Mute and Share step aside, Resume
    /// takes Pause's place.
    private func callButtonsPress() async {
        let model = delegate.native.model
        let app = delegate
        var s = ChromeSmoke.liveCall()
        s.sharing.declared = .ready
        s.sharing.apply(.added(PendingAttachment(id: "smoke-pic", kind: .picture, name: "Floor plan.png", byteCount: 48_000)),
                        now: Date(), admitted: nil, live: true)
        model.state = s
        model.attachmentsSupported = true
        model.roomOffered = true
        model.roomBlocked = nil
        // Record each press instead of acting on it (no server here); restored afterwards.
        let saved = (model.onToggleScreen, model.onToggleMic, model.onTogglePause, model.onToggleRoom, model.onEnd)
        var pressed: [String] = []
        model.onToggleScreen = { pressed.append("screen") }
        model.onToggleMic = { pressed.append("mute") }
        model.onTogglePause = { pressed.append("pause") }
        model.onToggleRoom = { pressed.append("listen") }
        model.onEnd = { pressed.append("end") }
        defer {
            (model.onToggleScreen, model.onToggleMic, model.onTogglePause, model.onToggleRoom, model.onEnd) = saved
            model.roomOffered = false
            model.attachmentsSupported = false
        }
        delegate.callWindow.show(voice: model, canType: true, onCollapse: { [weak app] in app?.collapseCall() },
                                 onOpenHome: { _ in })
        await settle(1.0)
        guard let w = delegate.callWindow.window else { check(false, "buttons: the call screen is open"); return }

        let order = ["mac-call-screen-share", "mac-call-mute", "mac-call-pause", "mac-call-listen", "mac-call-keyboard", "mac-call-end"]
        let frames = order.map { id in find(id, in: w).flatMap(frame) }
        for (id, f) in zip(order, frames) { check(f != nil, "call screen has \(id)") }
        let xs = frames.compactMap { $0?.midX }
        check(xs.count == order.count && xs == xs.sorted(),
              "buttons in the iPhone dock's order, Share screen first: \(zip(order, xs).map { "\($0.0)@\(Int($0.1))" })")
        check(find("mac-call-attachments", in: w) != nil, "a pending picture waits above the composer")

        for (id, expected) in [("mac-call-screen-share", "screen"), ("mac-call-mute", "mute"), ("mac-call-pause", "pause"),
                               ("mac-call-listen", "listen")] {
            pressed.removeAll()
            check(find(id, in: w).map(press) == true && pressed == [expected], "\(id) press reaches the call (\(pressed))")
        }
        // Type opens the composer, which has the attach button.
        if let keyboard = find("mac-call-keyboard", in: w) {
            check(press(keyboard), "Type handles a press")
            await settle(0.6)
            check(find("mac-call-field", in: w) != nil, "Type opens the message box")
            check(find("mac-call-attach", in: w) != nil, "the message box has the attach button")
        }
        try? snapshot(w, to: "call-screen-buttons.png")
        NSApp.appearance = NSAppearance(named: .aqua)
        await settle(0.5)
        try? snapshot(w, to: "call-screen-buttons-light.png")
        NSApp.appearance = nil
        pressed.removeAll()
        check(find("mac-call-end", in: w).map(press) == true && pressed == ["end"], "End press reaches the call (\(pressed))")

        // Screen Recording off: the share button leads to Settings instead.
        var noPermission = model.state
        noPermission.sharing.declared = .noPermission
        model.state = noPermission
        let savedSettings = model.onOpenScreenSettings
        model.onOpenScreenSettings = { pressed.append("screen-settings") }
        await settle(0.4)
        pressed.removeAll()
        check(find("mac-call-screen-share", in: w).map(press) == true && pressed == ["screen-settings"],
              "Share screen without Screen Recording opens Settings (\(pressed))")
        model.onOpenScreenSettings = savedSettings

        // Paused: Resume in Pause's place, no Mute or Share screen, Listen and Type stay.
        var paused = model.state
        paused.connection = .paused
        model.state = paused
        await settle(0.6)
        check(find("mac-call-resume", in: w) != nil && find("mac-call-pause", in: w) == nil, "paused: Resume replaces Pause")
        check(find("mac-call-mute", in: w) == nil && find("mac-call-screen-share", in: w) == nil, "paused: no Mute or Share screen")
        check(find("mac-call-listen", in: w) != nil && find("mac-call-keyboard", in: w) != nil, "paused: Listen and Type stay")
        pressed.removeAll()
        check(find("mac-call-resume", in: w).map(press) == true && pressed == ["pause"], "Resume press reaches the call (\(pressed))")
        try? snapshot(w, to: "call-screen-paused.png")

        model.state = ChromeSmoke.liveCall()
        delegate.callWindow.show(voice: model, canType: false, onCollapse: { [weak app] in app?.collapseCall() },
                                 onOpenHome: { _ in })
        await settle(0.4)
    }

    private func frame(_ node: NSObject) -> CGRect? {
        guard node.responds(to: NSSelectorFromString("accessibilityFrame")) else { return nil }
        return (node.value(forKey: "accessibilityFrame") as? NSValue)?.rectValue
    }

    // MARK: Menus

    private func checkMainMenu() {
        let titles = NSApp.mainMenu?.items.map(\.title) ?? []
        print("main menu: \(titles)")
        for name in AppChrome.mainMenus.dropFirst() {
            check(titles.contains(name), "menu bar has \(name)")
        }
        check(menuItem(AppChrome.mainMenus[0], "Settings…")?.keyEquivalent == ",", "app menu: Settings… ⌘,")
        check(menuItem(AppChrome.mainMenus[0], "Check for Updates…") != nil, "app menu: Check for Updates…")
        check(menuItem("File", "New Chat")?.keyEquivalent == "n", "File: New Chat ⌘N")
        check(menuItem("File", "Start Call") != nil, "File: Start Call")
        for place in AppChrome.Place.allCases {
            check(menuItem("View", place.rawValue)?.keyEquivalent == place.key, "View: \(place.rawValue) ⌘\(place.key)")
        }
        check(menuItem("View", "Expand Call") != nil, "View: Expand Call")
        check(menuItem("Window", "Speakeasy")?.keyEquivalent == "0", "Window: Speakeasy ⌘0")
        check(menuItem("Help", "Speakeasy Help") != nil, "Help: Speakeasy Help")
    }

    /// An item of the app's menu bar. The first menu is the app menu, whatever its title.
    private func menuItem(_ menu: String, _ title: String) -> NSMenuItem? {
        guard let items = NSApp.mainMenu?.items else { return nil }
        let top = menu == AppChrome.mainMenus[0] ? items.first : items.first { $0.title == menu }
        guard let sub = top?.submenu else { return nil }
        Self.open(sub)
        return sub.items.first { $0.title == title }
    }

    /// What opening a menu does before it draws: its delegate (SwiftUI's) refreshes the items.
    private static func open(_ menu: NSMenu) {
        menu.delegate?.menuNeedsUpdate?(menu)
        menu.delegate?.menuWillOpen?(menu)
        menu.update()
        menu.delegate?.menuDidClose?(menu)
    }

    private func performMainMenu(_ title: String) {
        guard let items = NSApp.mainMenu?.items else { return }
        for top in items {
            guard let sub = top.submenu else { continue }
            Self.open(sub)
            if let i = sub.items.firstIndex(where: { $0.title == title }) { sub.performActionForItem(at: i); return }
        }
        print("no menu item \(title)")
    }

    private func statusItem(_ title: String) -> NSMenuItem? {
        delegate.statusMenu.map { menu in menu.delegate?.menuWillOpen?(menu); return menu.items.first { $0.title == title } } ?? nil
    }

    private func checkStatusMenuEssentials(_ mode: String) {
        for title in AppChrome.statusMenuEssentials {
            let item = statusItem(title)
            check(item != nil && item?.isHidden == false && item?.isEnabled == true, "\(mode): the menu bar icon's menu has \(title)")
        }
    }

    private func performStatusMenu(_ title: String) {
        guard let menu = delegate.statusMenu, let i = menu.items.firstIndex(where: { $0.title == title }) else {
            print("no status item \(title)"); return
        }
        menu.performActionForItem(at: i)
    }

    // MARK: Settings

    private static func settingsWindow() -> NSWindow? {
        NSApp.windows.first { w in
            guard w.isVisible else { return false }
            let names = [w.identifier?.rawValue ?? "", w.frameAutosaveName, String(describing: type(of: w)),
                         String(describing: type(of: w.windowController as Any))]
            return names.contains { $0.localizedCaseInsensitiveContains("settings") }
        }
    }

    private func settingsOpens(from entry: String, _ action: () -> Void, whileOpen: () -> Void = {}) async {
        Self.settingsWindow()?.close()
        await settle(0.3)
        action()
        await settle(1.0)
        let window = Self.settingsWindow()
        check(window != nil, "Settings opens from \(entry)")
        if let window {
            // A locked console never makes a window key: then on-screen order only (SettingsOpenSmoke).
            let front = Self.frontmostWindowNumber() == window.windowNumber
            check(Self.locked ? front : (front && window.isKeyWindow),
                  "Settings is in front from \(entry) (front=\(front) key=\(window.isKeyWindow) locked=\(Self.locked))")
            whileOpen()
            window.close()
            await settle(0.4)
        }
    }

    static let locked = (CGSessionCopyCurrentDictionary() as? [String: Any])?["CGSSessionScreenIsLocked"] as? Bool ?? false

    /// The window number of the frontmost normal window on screen, across all apps.
    static func frontmostWindowNumber() -> Int? {
        guard let list = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID)
                as? [[String: Any]] else { return nil }
        return list.first { ($0[kCGWindowLayer as String] as? Int) == 0 }?[kCGWindowNumber as String] as? Int
    }

    // MARK: Accessibility (SwiftUI proxies expose selectors without declaring NSAccessibilityProtocol)

    private func find(_ id: String, in window: NSWindow) -> NSObject? {
        descendants(window).first { string($0, "accessibilityIdentifier") == id }
    }

    private func string(_ node: NSObject, _ key: String) -> String? {
        guard node.responds(to: NSSelectorFromString(key)) else { return nil }
        return node.value(forKey: key) as? String
    }

    private func press(_ node: NSObject) -> Bool {
        let selector = NSSelectorFromString("accessibilityPerformPress")
        guard node.responds(to: selector), let implementation = node.method(for: selector) else { return false }
        typealias Action = @convention(c) (AnyObject, Selector) -> Bool
        return unsafeBitCast(implementation, to: Action.self)(node, selector)
    }

    private func descendants(_ root: Any, depth: Int = 0) -> [NSObject] {
        guard depth < 40, let node = root as? NSObject else { return [] }
        let children = node.responds(to: NSSelectorFromString("accessibilityChildren"))
            ? (node.value(forKey: "accessibilityChildren") as? [Any] ?? []) : []
        return [node] + children.flatMap { descendants($0, depth: depth + 1) }
    }

    private func dump(_ window: NSWindow, _ name: String) {
        let lines = descendants(window).map { "\(type(of: $0)) | \(string($0, "accessibilityIdentifier") ?? "") | \(string($0, "accessibilityLabel") ?? "")" }
        try? lines.joined(separator: "\n").write(toFile: dir + "/" + name, atomically: true, encoding: .utf8)
    }

    private func snapshot(_ window: NSWindow, to name: String) throws {
        guard let view = window.contentView else { return }
        view.layoutSubtreeIfNeeded()
        let bounds = view.bounds
        guard let rep = view.bitmapImageRepForCachingDisplay(in: bounds) else { return }
        view.cacheDisplay(in: bounds, to: rep)
        try rep.representation(using: .png, properties: [:])?.write(to: URL(fileURLWithPath: dir + "/" + name))
        print("snapshot \(dir)/\(name)")
    }

    // MARK: Invented data

    static func liveCall() -> VoiceState {
        var s = VoiceState()
        s.now = Date()
        s.connection = .live
        s.interactionID = "vi_chrome_smoke"
        s.assistantName = "Juniper"
        s.transcript = [
            TranscriptTurn(id: 0, speaker: .you, text: "Can you move my Thursday dentist appointment to next week?"),
            TranscriptTurn(id: 1, speaker: .assistant, text: "Sure. I'll look for an opening next week and draft a note to the office."),
            TranscriptTurn(id: 2, speaker: .you, text: "Mornings are better."),
            TranscriptTurn(id: 3, speaker: .assistant, text: "Got it, mornings only. I'm checking the calendar now."),
        ]
        s.exchange = Exchange(you: "Mornings are better.", assistant: "Got it, mornings only. I'm checking the calendar now.", replyStarted: true)
        return s
    }

    /// Home's invented demo (MacDemoNow): the work strip and this call's cards have something to show.
    static var demoHome: NowHome { MacDemoNow.home() }
}
#endif
