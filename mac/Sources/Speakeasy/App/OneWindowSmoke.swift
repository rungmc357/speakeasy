#if DEBUG
import AppKit
import SpeakeasyCore
import SpeakeasyClient
import SwiftUI

/// `Speakeasy --one-window-smoke <dir>` (SPK-750; Geo 12-02 "it needs to be unified"): the real app
/// delegate, a call with invented words and no server, driven through every size change the way a
/// person would (the bar's Expand button, the call view's Open Speakeasy, View › Collapse to Call
/// Bar, View › Expand Call, the window's close button, hanging up). After each step it counts the
/// app's content windows on screen and checks it's still the SAME window, that it grew out of the
/// bar's top and centre and collapsed back to the bar's spot, and that the call is still on.
///
/// It only uses what any build has (the delegate, the call client, accessibility identifiers and
/// menu titles), so the same file runs on the build before SPK-750 to show it failing there.
/// `SPEAKEASY_FILM=1` also writes a frame every 1/30 s of the desktop (each window drawn at its
/// frame) to `<dir>/film/`, for the recording. Exit 0 = PASS.
extension AppDelegate {
    func runOneWindowSmoke(dir: String) {
        Task { @MainActor in
            try? FileManager.default.createDirectory(atPath: dir, withIntermediateDirectories: true)
            let failures = await OneWindowSmoke(delegate: self, dir: dir).run()
            print(failures.isEmpty ? "one-window-smoke ok" : "one-window-smoke FAILED: \(failures.count)")
            for f in failures { print("  - \(f)") }
            exit(failures.isEmpty ? 0 : 1)
        }
    }
}

@MainActor
final class OneWindowSmoke {
    let delegate: AppDelegate
    let dir: String
    private var failures: [String] = []
    private var film: Film?
    private var shot = 0

    init(delegate: AppDelegate, dir: String) {
        self.delegate = delegate
        self.dir = dir
        if ProcessInfo.processInfo.environment["SPEAKEASY_FILM"] == "1" { film = Film(dir: dir + "/film") }
    }

    private func check(_ ok: Bool, _ what: String) {
        print("\(ok ? "PASS" : "FAIL"): \(what)")
        if !ok { failures.append(what) }
    }

    private func settle(_ seconds: Double = 0.8) async {
        try? await Task.sleep(nanoseconds: UInt64(seconds * 1_000_000_000))
    }

    private var callOpen: Bool { delegate.native.model.state.connection.isOpen }

    /// The app's windows a person sees: everything on screen except the menu bar icon, popovers,
    /// tooltips and Settings.
    static func contentWindows() -> [NSWindow] {
        // `orderedWindows` leaves panels out (the call bar is one), so sort `windows` by on-screen order.
        let order = (CGWindowListCopyWindowInfo([.optionOnScreenOnly], kCGNullWindowID) as? [[String: Any]] ?? [])
            .compactMap { $0[kCGWindowNumber as String] as? Int }
        return NSApp.windows.filter { w in
            guard w.isVisible, !w.isMiniaturized, w.frame.width > 60, w.frame.height > 30, w.alphaValue > 0.05 else { return false }
            let names = [String(describing: type(of: w)), w.identifier?.rawValue ?? "", w.frameAutosaveName, w.title]
            return !names.contains { n in
                ["StatusBar", "Popover", "ToolTip", "Settings", "settings", "_NSPopover", "NSMenu"].contains { n.contains($0) }
            }
        }
        .sorted { (order.firstIndex(of: $0.windowNumber) ?? Int.max) < (order.firstIndex(of: $1.windowNumber) ?? Int.max) }
    }

    func run() async -> [String] {
        PanelSmoke.setEnhancedAccessibility(true)
        let defaults = UserDefaults.standard
        guard let screen = NSScreen.main?.visibleFrame else { check(false, "a screen"); return failures }
        // The bar's last spot: up near the menu bar, a little left of centre (room to grow both ways).
        let spot = NSPoint(x: round(screen.midX - 260), y: round(screen.maxY - 40))
        defaults.set(NSStringFromPoint(spot), forKey: "Speakeasy.panelTopLeft")
        defaults.removeObject(forKey: "Speakeasy.window.callSize")
        defaults.removeObject(forKey: "Speakeasy.window.appFrame")
        film?.start()

        // 1. A call starts with no window open: the bar.
        delegate.wireNow(true)
        MacNowModel.shared.demo = MacDemoNow.home()
        film?.caption = "A call starts"
        delegate.native.showPreview(Self.liveCall(), workExpanded: false)
        await settle(1.4)
        var windows = Self.contentWindows()
        for w in NSApp.windows {
            print("window \(type(of: w)) #\(w.windowNumber) visible=\(w.isVisible) level=\(w.level.rawValue) \(w.frame) id=\(w.identifier?.rawValue ?? "-")")
        }
        check(windows.count == 1, "on a call: one window, the bar (\(describe(windows)))")
        guard let bar = windows.first else { return finish() }
        let barFrame = bar.frame, number = bar.windowNumber
        check(abs(barFrame.minX - spot.x) <= 1 && abs(barFrame.maxY - spot.y) <= 1, "the bar sits at its last spot (\(barFrame))")
        check(bar.level.rawValue >= NSWindow.Level.floating.rawValue, "the bar floats over other apps")
        barChecks(bar)
        snapshot("1-bar")

        // 2. The bar's Expand button: the same window grows into the call view, out of the bar.
        film?.caption = "Click Expand on the call bar"
        guard let expand = find("mac-now-call-expand", in: bar) else { check(false, "the bar has Expand"); return finish() }
        check(press(expand), "the bar's Expand handles a press")
        await settle(1.4)
        windows = Self.contentWindows()
        check(windows.count == 1, "expanded: still one window (\(describe(windows)))")
        let call = windows.first
        check(call?.windowNumber == number, "expanded: it's the same window that was the bar")
        if let call {
            check(abs(call.frame.maxY - barFrame.maxY) <= 1 && abs(call.frame.midX - barFrame.midX) <= 1,
                  "expanded: grew out of the bar's top and centre (bar \(barFrame), now \(call.frame))")
            check(call.frame.width > barFrame.width * 1.1 && call.frame.height > barFrame.height * 4, "expanded: it's the call view's size")
            check(call.level == .normal, "expanded: a normal window, not floating")
            check(find("mac-call-screen", in: call) != nil, "expanded: shows the call view")
        }
        check(callOpen, "expanded: the call goes on")
        snapshot("2-call-view")
        if let call { await escChecks(call, barWidth: barFrame.width) }

        // 3. The call view's Open Speakeasy: the same window grows into the full app.
        film?.caption = "Click Open Speakeasy"
        if let call, let open = find("mac-call-open-home", in: call) { check(press(open), "Open Speakeasy handles a press") }
        else { check(false, "the call view has Open Speakeasy") }
        await settle(1.6)
        windows = Self.contentWindows()
        check(windows.count == 1, "the app: still one window, no call window floating over it (\(describe(windows)))")
        let app = windows.first
        check(app?.windowNumber == number, "the app: it's the same window that was the bar")
        if let app {
            check(abs(app.frame.maxY - barFrame.maxY) <= 1 && abs(app.frame.midX - barFrame.midX) <= 1,
                  "the app: grew out of the same top and centre (now \(app.frame))")
            check(app.frame.width >= 760 && app.frame.height >= 480, "the app: full size (\(app.frame.size))")
            check(find("mac-call-dock-collapse", in: app) != nil, "the app: the call is docked at its bottom")
            for id in ["mac-call-mute", "mac-call-end", "mac-call-caption"] {
                check(find(id, in: app) != nil, "the app's call dock has \(id)")
            }
        }
        check(callOpen, "the app: the call goes on")
        snapshot("3-app-with-call")

        let controller = delegate.history
        let modes: [MacOneWindow.Mode] = [.app, .call, .bar]
        for origin in modes {
            controller.present(origin, animated: false)
            await settle(0.6)
            guard let window = controller.window, let host = window.contentView else {
                check(false, "missing original window host"); continue
            }
            let minimum = MacOneWindow.minimum(origin), style = window.styleMask, level = window.level
            check(window.contentMinSize == minimum, "settled minimum for \(origin)")
            for target in modes where target != origin {
                for delay in [0.03, 0.10, 0.22] {
                    controller.present(target)
                    await settle(delay)
                    controller.present(origin)
                    await settle(0.6)
                    print("state: \(origin) host=\(window.contentView === host) mode=\(String(describing: controller.mode))/\(window.mode) style=\(window.styleMask.rawValue)/\(style.rawValue) level=\(window.level.rawValue)/\(level.rawValue) minimum=\(window.contentMinSize)/\(minimum) running=\(controller.morph.running) active=\(controller.appSessionActive)")
                    check(window.windowNumber == number && window.contentView === host &&
                          controller.mode == origin && window.mode == origin && window.styleMask == style &&
                          window.level == level && window.contentMinSize == minimum && !controller.morph.running &&
                          controller.appSessionActive == (origin == .app),
                          "reverse \(origin) → \(target) after \(delay)s: host, limits, style and history lifecycle")
                }
            }
        }
        controller.present(.app, animated: false)
        await settle(0.8)

        // 4. View › Collapse to Call Bar: back to the bar's own spot.
        film?.caption = "View › Collapse to Call Bar"
        performMainMenu("Collapse to Call Bar")
        await settle(1.4)
        windows = Self.contentWindows()
        check(windows.count == 1, "collapsed: one window (\(describe(windows)))")
        check(windows.first?.windowNumber == number, "collapsed: the same window")
        if let w = windows.first {
            check(abs(w.frame.minX - barFrame.minX) <= 1 && abs(w.frame.maxY - barFrame.maxY) <= 1 && abs(w.frame.width - barFrame.width) <= 1,
                  "collapsed: back at the bar's spot and size (was \(barFrame), now \(w.frame))")
        }
        check(callOpen, "collapsed: the call goes on")

        // 5. View › Expand Call twice: call view, then the app; still one window.
        film?.caption = "View › Expand Call, twice"
        performMainMenu("Expand Call")
        await settle(1.2)
        performMainMenu("Expand to Speakeasy")
        await settle(1.4)
        windows = Self.contentWindows()
        check(windows.count == 1 && windows.first?.windowNumber == number && (windows.first?.frame.width ?? 0) >= 760,
              "View › Expand Call twice: the same window is the app (\(describe(windows)))")

        // 6. The close button during a call: the call carries on as the bar.
        film?.caption = "Close the window during the call"
        windows.first?.performClose(nil)
        await settle(1.4)
        windows = Self.contentWindows()
        check(windows.count == 1 && windows.first?.windowNumber == number, "closed mid-call: one window left, the same one (\(describe(windows)))")
        if let w = windows.first { check(abs(w.frame.width - barFrame.width) <= 1, "closed mid-call: it's the bar (\(w.frame))") }
        check(callOpen, "closed mid-call: the call goes on")

        // 7. Hang up from the bar: nothing left on screen.
        film?.caption = "Hang up"
        end()
        await settle(1.0)
        windows = Self.contentWindows()
        check(windows.isEmpty, "hung up from the bar: the bar goes away (\(describe(windows)))")

        // 8. The app with no call, then a call from it: the same window, the call docked in it.
        film?.caption = "Open Speakeasy, then start a call in it"
        delegate.showHistory()
        await settle(1.4)
        windows = Self.contentWindows()
        check(windows.count == 1, "no call: the plain app, one window (\(describe(windows)))")
        let plain = windows.first
        if let plain { check(find("mac-call-dock-collapse", in: plain) == nil, "no call: no call dock") }
        let appFrame = plain?.frame
        delegate.native.showPreview(Self.liveCall(), workExpanded: false)
        await settle(1.4)
        windows = Self.contentWindows()
        check(windows.count == 1 && windows.first?.windowNumber == plain?.windowNumber,
              "a call from the app: the same window, no bar or call window beside it (\(describe(windows)))")
        if let w = windows.first {
            check(w.frame == appFrame, "a call from the app: the window stays put")
            check(find("mac-call-dock-collapse", in: w) != nil, "a call from the app: docked at the bottom")
        }
        snapshot("4-call-started-in-app")

        // 9. Hang up from the app: the app stays, the dock goes.
        film?.caption = "Hang up"
        end()
        await settle(1.0)
        windows = Self.contentWindows()
        check(windows.count == 1 && windows.first?.frame.width ?? 0 >= 760, "hung up from the app: the app stays (\(describe(windows)))")
        if let w = windows.first { check(find("mac-call-dock-collapse", in: w) == nil, "hung up from the app: the dock is gone") }

        // 10. Hang up from the call view: nothing left on screen.
        film?.caption = "Close the app; a new call; Expand"
        windows.first?.performClose(nil)
        await settle(0.8)
        delegate.native.showPreview(Self.liveCall(), workExpanded: false)
        await settle(1.2)
        performMainMenu("Expand Call")
        await settle(1.2)
        film?.caption = "Hang up"
        end()
        await settle(1.0)
        windows = Self.contentWindows()
        check(windows.isEmpty, "hung up from the call view: it goes away (\(describe(windows)))")

        // 11. Relaunch: the app comes back where it was.
        check(UserDefaults.standard.string(forKey: "Speakeasy.window.appFrame").map(NSRectFromString) == appFrame,
              "the app's frame is remembered for the next launch")
        return finish()
    }

    private func finish() -> [String] {
        film?.stop()
        return failures
    }

    // MARK: SPK-734: the bar's stage, Pause and End clearance; Esc in the call view

    private func frame(_ node: NSObject) -> CGRect {
        guard node.responds(to: NSSelectorFromString("accessibilityFrame")) else { return .null }
        return (node.value(forKey: "accessibilityFrame") as? NSValue)?.rectValue ?? .null
    }

    private func barChecks(_ bar: NSWindow) {
        for id in ["mac-now-call-expand", "mac-now-call-mic", "mac-now-call-pause", "mac-now-call-end"] {
            check(find(id, in: bar) != nil, "SPK-734: the floating bar has \(id)")
        }
        if let status = find("mac-now-call-status", in: bar) {
            let value = status.value(forKey: "accessibilityValue") as? String
            check(value == "Listening", "SPK-734: the bar's stage is its accessibility value (\(value ?? "nil"))")
        } else { check(false, "SPK-734: the bar has its stage (mac-now-call-status)") }
        guard let end = find("mac-now-call-end", in: bar), let pause = find("mac-now-call-pause", in: bar),
              let mic = find("mac-now-call-mic", in: bar) else { return }
        let e = frame(end), p = frame(pause), m = frame(mic)
        print("bar \(bar.frame) mic \(m) pause \(p) end \(e)")
        check(e.width >= 27.5 && e.height >= 27.5 && m.width >= 27.5 && p.width >= 27.5,
              "SPK-734: the bar's buttons are 28 pt targets (mic \(m.size), pause \(p.size), end \(e.size))")
        check(e.minX - max(m.maxX, p.maxX) >= 13.5, "SPK-734: End keeps 14 pt from Mute/Pause (\(e.minX - max(m.maxX, p.maxX)))")
        check(e.maxX <= bar.frame.maxX - 8 && m.minX >= bar.frame.minX, "SPK-734: nothing clips off the bar's right edge")
    }

    private func escape(_ w: NSWindow) {
        guard let ev = NSEvent.keyEvent(with: .keyDown, location: .zero, modifierFlags: [], timestamp: ProcessInfo.processInfo.systemUptime,
                                        windowNumber: w.windowNumber, context: nil, characters: "\u{1b}",
                                        charactersIgnoringModifiers: "\u{1b}", isARepeat: false, keyCode: 53),
              let up = NSEvent.keyEvent(with: .keyUp, location: .zero, modifierFlags: [], timestamp: ProcessInfo.processInfo.systemUptime,
                                        windowNumber: w.windowNumber, context: nil, characters: "\u{1b}",
                                        charactersIgnoringModifiers: "\u{1b}", isARepeat: false, keyCode: 53) else { return }
        w.sendEvent(ev); w.sendEvent(up)
    }

    /// Esc while typing clears the words, Esc again leaves the field, Esc again collapses; then the
    /// call view comes back for the rest of the run.
    private func escChecks(_ call: NSWindow, barWidth: CGFloat) async {
        let saved = MacNowPresentation.shared.canType
        MacNowPresentation.shared.canType = true
        performMainMenu("Collapse to Call Bar"); await settle(1.0)
        performMainMenu("Expand Call"); await settle(1.2)   // the call view again, now with Type
        NSApp.activate(ignoringOtherApps: true)
        call.makeKeyAndOrderFront(nil)
        guard let key = find("mac-call-keyboard", in: call) else {
            check(false, "SPK-734: the call view has Type (mac-call-keyboard)")
            MacNowPresentation.shared.canType = saved; return
        }
        check(press(key), "SPK-734: Type opens the message field")
        await settle(0.6)
        MacCallTyping.shared.draft = "Draft that Esc must not lose to a collapse"
        await settle(0.3)
        let editing = call.firstResponder is NSTextView
        check(editing, "SPK-734: the message field has the keyboard (\(String(describing: call.firstResponder)))")
        escape(call); await settle(0.5)
        check(MacCallTyping.shared.draft.isEmpty, "SPK-734: Esc with words typed clears them")
        check(call.frame.width > barWidth * 1.1, "SPK-734: ... and the call view stays open")
        escape(call); await settle(0.5)
        check(!(call.firstResponder is NSTextView), "SPK-734: Esc again leaves the field")
        check(call.frame.width > barWidth * 1.1, "SPK-734: ... and the call view stays open")
        escape(call); await settle(1.4)
        check(abs(call.frame.width - barWidth) <= 1, "SPK-734: Esc a third time collapses to the bar (\(call.frame.size))")
        check(callOpen, "SPK-734: the call goes on after Esc")
        MacNowPresentation.shared.canType = saved
        performMainMenu("Expand Call"); await settle(1.4)
    }

    private func end() {
        var ended = delegate.native.model.state
        ended.connection = .idle
        delegate.native.model.state = ended
    }

    private func describe(_ windows: [NSWindow]) -> String {
        windows.map { "#\($0.windowNumber) \(Int($0.frame.width))×\(Int($0.frame.height))" }.joined(separator: ", ")
    }

    private func snapshot(_ name: String) {
        shot += 1
        Film.desktop(to: "\(dir)/\(name).png", caption: film?.caption)
    }

    // MARK: Menus and accessibility (as ChromeSmoke)

    private func performMainMenu(_ title: String) {
        guard let items = NSApp.mainMenu?.items else { return }
        for top in items {
            guard let sub = top.submenu else { continue }
            sub.delegate?.menuNeedsUpdate?(sub)
            sub.update()
            if let i = sub.items.firstIndex(where: { $0.title == title }) {
                if sub.items[i].isEnabled { sub.performActionForItem(at: i) } else { print("menu item \(title) is off") }
                return
            }
        }
        print("no menu item \(title)")
    }

    private func find(_ id: String, in window: NSWindow) -> NSObject? {
        descendants(window).first { node in
            node.responds(to: NSSelectorFromString("accessibilityIdentifier"))
                && (node.value(forKey: "accessibilityIdentifier") as? String) == id
        }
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

    static func liveCall() -> VoiceState {
        var s = VoiceState()
        s.now = Date()
        s.connection = .live
        s.interactionID = "vi_one_window_smoke"
        s.assistantName = "Juniper"
        s.transcript = [
            TranscriptTurn(id: 0, speaker: .you, text: "Can you find a table for four on Friday, somewhere near the park?"),
            TranscriptTurn(id: 1, speaker: .assistant, text: "Looking now. Two places have a 7:30 open; I'll put them side by side."),
        ]
        s.exchange = Exchange(you: "Can you find a table for four on Friday, somewhere near the park?",
                              assistant: "Looking now. Two places have a 7:30 open; I'll put them side by side.", replyStarted: true)
        return s
    }

    // MARK: The film: the desktop with each window at its frame, 30 frames a second

    @MainActor
    final class Film {
        let dir: String
        var caption: String?
        private var timer: Timer?
        private var n = 0
        init(dir: String) {
            self.dir = dir
            try? FileManager.default.removeItem(atPath: dir)
            try? FileManager.default.createDirectory(atPath: dir, withIntermediateDirectories: true)
        }
        func start() {
            let t = Timer(timeInterval: 1.0 / 30.0, repeats: true) { [weak self] _ in
                MainActor.assumeIsolated {
                    guard let self else { return }
                    self.n += 1
                    Film.desktop(to: String(format: "%@/%05d.png", self.dir, self.n), caption: self.caption)
                }
            }
            RunLoop.main.add(t, forMode: .common)
            timer = t
        }
        func stop() { timer?.invalidate(); timer = nil }

        /// Draws the main screen at half size: a plain desktop, then the app's windows back to front,
        /// each at its frame, with a caption along the top.
        static func desktop(to path: String, caption: String?) {
            guard let screen = NSScreen.main else { return }
            let full = screen.frame
            let scale: CGFloat = 0.5
            let size = NSSize(width: (full.width * scale).rounded(), height: (full.height * scale).rounded())
            guard let rep = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: Int(size.width), pixelsHigh: Int(size.height),
                                             bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false,
                                             colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0) else { return }
            rep.size = size
            NSGraphicsContext.saveGraphicsState()
            NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)
            NSGradient(starting: NSColor(calibratedRed: 0.36, green: 0.42, blue: 0.52, alpha: 1),
                       ending: NSColor(calibratedRed: 0.62, green: 0.58, blue: 0.66, alpha: 1))?
                .draw(in: NSRect(origin: .zero, size: size), angle: 90)
            // A stand-in for the app you're working in, so the bar visibly floats over something.
            let other = NSRect(x: size.width * 0.08, y: size.height * 0.08, width: size.width * 0.84, height: size.height * 0.78)
            NSColor(calibratedWhite: 0.97, alpha: 1).setFill()
            NSBezierPath(roundedRect: other, xRadius: 8, yRadius: 8).fill()
            NSColor(calibratedWhite: 0.88, alpha: 1).setFill()
            NSBezierPath(rect: NSRect(x: other.minX, y: other.maxY - 14, width: other.width, height: 14)).fill()
            for w in contentWindows().reversed() {
                guard let view = w.contentView?.superview ?? w.contentView else { continue }
                let bounds = view.bounds
                guard bounds.width > 1, bounds.height > 1, let img = view.bitmapImageRepForCachingDisplay(in: bounds) else { continue }
                view.cacheDisplay(in: bounds, to: img)
                let r = NSRect(x: (w.frame.minX - full.minX) * scale, y: (w.frame.minY - full.minY) * scale,
                               width: w.frame.width * scale, height: w.frame.height * scale)
                NSGraphicsContext.saveGraphicsState()
                let shadow = NSShadow()
                shadow.shadowBlurRadius = 10
                shadow.shadowOffset = NSSize(width: 0, height: -3)
                shadow.shadowColor = NSColor.black.withAlphaComponent(0.35)
                shadow.set()
                let radius: CGFloat = w.styleMask.contains(.titled) ? 5 : 7
                NSColor(calibratedWhite: 0.5, alpha: 1).setFill()
                NSBezierPath(roundedRect: r, xRadius: radius, yRadius: radius).fill()
                NSGraphicsContext.restoreGraphicsState()
                NSGraphicsContext.saveGraphicsState()
                NSBezierPath(roundedRect: r, xRadius: radius, yRadius: radius).addClip()
                img.draw(in: r)
                NSGraphicsContext.restoreGraphicsState()
            }
            if let caption {
                let title = ProcessInfo.processInfo.environment["SPEAKEASY_FILM_TITLE"].map { $0 + "  ·  " } ?? ""
                let attrs: [NSAttributedString.Key: Any] = [.font: NSFont.systemFont(ofSize: 15, weight: .semibold),
                                                            .foregroundColor: NSColor.white]
                let text = NSAttributedString(string: title + caption, attributes: attrs)
                let box = NSRect(x: 12, y: size.height - text.size().height - 22, width: text.size().width + 20, height: text.size().height + 10)
                NSColor.black.withAlphaComponent(0.6).setFill()
                NSBezierPath(roundedRect: box, xRadius: 6, yRadius: 6).fill()
                text.draw(at: NSPoint(x: box.minX + 10, y: box.minY + 5))
            }
            NSGraphicsContext.restoreGraphicsState()
            try? rep.representation(using: .png, properties: [:])?.write(to: URL(fileURLWithPath: path))
        }
    }
}
#endif
