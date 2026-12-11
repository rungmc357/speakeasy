#if DEBUG
import AppKit
import SpeakeasyClient
import SpeakeasyCore
import SwiftUI

/// Keychain-free rendering and real panel-visibility smoke checks with invented data.
@MainActor
enum NowMacShots {
    private static var kept: [NSWindow] = []
    static func run(dir: String) {
        FilmFrames.stillMotion = true
        Task { @MainActor in
            do {
                try FileManager.default.createDirectory(atPath: dir, withIntermediateDirectories: true)
                let now = MacNowModel.shared
                now.demo = snapshotHome()
                await now.refresh()
                let voice = VoicePanelModel()
                voice.state.connection = .live
                voice.state.mic = .live
                voice.shownStatus = "Looking at desk options."
                let store = HistoryStore()
                store.backend = DemoHistoryBackend()
                store.supported = true
                store.nowSupported = true
                store.recorder = SilentRecorder()
                store.start()
                store.open("s_flaky")
                let homeOnly = HistoryStore()
                homeOnly.backend = DemoHistoryBackend()
                homeOnly.supported = true
                homeOnly.nowSupported = true
                homeOnly.recorder = SilentRecorder()
                let panel = VoicePanelController(model: voice)
                MacNowPresentation.shared.enabled = true
                // SPK-750: on a Home-capable server the call shows in the app's one window (bar, call
                // view or app), never in a panel of its own.
                var asked = 0
                let savedHook = MacNowPresentation.shared.showCallSurface
                MacNowPresentation.shared.showCallSurface = { asked += 1 }
                panel.show()
                precondition(!panel.window.isVisible && asked == 1, "An open call shows in the one window, not a second panel")
                voice.state.connection = .ended(.complete)
                panel.show()
                precondition(!panel.window.isVisible && asked == 1, "A finished call must not leave a floating bar")
                MacNowPresentation.shared.showCallSurface = savedHook
                voice.state.connection = .live
                MacNowPresentation.shared.callStartedAt = Date().addingTimeInterval(-185)
                for appearance in ["light", "dark"] {
                    NSApp.appearance = NSAppearance(named: appearance == "light" ? .aqua : .darkAqua)
                    try await followCheck(now: now, store: store, shot: "\(dir)/home-follow-\(appearance).png")
                    try await shot(MacNowPopover(now: now, voice: voice, open: { _ in }, more: {}),
                                   size: NSSize(width: 360, height: 560), path: "\(dir)/popover-\(appearance).png")
                    let idle = VoicePanelModel()
                    try await shot(MacNowPopover(now: now, voice: idle, open: { _ in }, more: {}),
                                   size: NSSize(width: 360, height: 560), path: "\(dir)/popover-offcall-\(appearance).png")
                    // SPK-543: the real floating surface in a clear window, as the panel floats it.
                    try await callBarCheck(voice: voice, path: "\(dir)/callbar-\(appearance).png")
                    try await shot(HistoryRootView(store: store, voice: voice),
                                   size: NSSize(width: 760, height: 640), path: "\(dir)/home-narrow-\(appearance).png")
                    // SPK-535: nothing open on the right, so Home takes the whole narrow window.
                    try await shot(HistoryRootView(store: homeOnly, voice: voice),
                                   size: NSSize(width: 760, height: 560), path: "\(dir)/home-narrow-only-\(appearance).png")
                    try await shot(HistoryRootView(store: store, voice: voice),
                                   size: NSSize(width: 1400, height: 700), path: "\(dir)/home-wide-\(appearance).png")
                    // Mac matches iPhone: on a call, the call's running jobs are rows in ONE strip (SPK-553 B).
                    now.demo = callWorkHome()
                    await now.refresh()
                    try await shot(MacNowColumn(now: now, store: homeOnly, voice: voice),
                                   size: NSSize(width: 460, height: 900), path: "\(dir)/home-call-work-\(appearance).png")
                    now.demo = snapshotHome()
                    await now.refresh()
                    // SPK-198: off a call, Home's composer with the round call button.
                    let idleVoice = VoicePanelModel()
                    let composer = MacHomeComposerModel.shared
                    composer.demo = true
                    composer.recorder = SilentRecorder()
                    composer.voiceNotesSupported = true
                    try await shot(HistoryRootView(store: store, voice: idleVoice),
                                   size: NSSize(width: 1400, height: 700), path: "\(dir)/home-composer-\(appearance).png")
                    try await shot(VStack(spacing: 0) {
                        MacNowWorkList(now: now, store: store, onClose: {})
                        MacHomeBottomBar(voice: idleVoice, composer: composer)
                    }, size: NSSize(width: 460, height: 600), path: "\(dir)/work-\(appearance).png")
                    // SPK-654: the widget stack: a decision, the finding card (one hero number), the
                    // email widget's Send · Edit · Copy, and the rest under "1 more".
                    now.demo = widgetsHome()
                    now.demoCards = widgetCards()
                    await now.refresh()
                    precondition(now.stackItems.count == 4, "The demo stack must carry four widgets")
                    precondition(MacWidgetStackLayout.split(now.stackItems).tucked.count == 2, "Two widgets tuck under the stack")
                    try await shot(MacNowColumn(now: now, store: homeOnly, voice: idleVoice),
                                   size: NSSize(width: 520, height: 1180), path: "\(dir)/home-widgets-\(appearance).png")
                    try await shot(HistoryRootView(store: homeOnly, voice: idleVoice),
                                   size: NSSize(width: 1400, height: 900), path: "\(dir)/home-widgets-wide-\(appearance).png")
                    try await shot(MacHomeWidgetStackOpenPreview(now: now, store: homeOnly),
                                   size: NSSize(width: 520, height: 900), path: "\(dir)/home-widgets-open-\(appearance).png")
                    try await shot(MacHomeWidgetStackPreview(items: Array(now.stackItems.suffix(2)), now: now, store: homeOnly),
                                   size: NSSize(width: 520, height: 560), path: "\(dir)/home-widgets-email-\(appearance).png")
                    // The Mac's x (the iPhone's swipe-to-dismiss), pressed through the real button.
                    try await shot(MacHomeWidgetStackOpenPreview(now: now, store: homeOnly).environment(\.macDismissShown, true),
                                   size: NSSize(width: 520, height: 900), path: "\(dir)/home-widgets-open-x-\(appearance).png")
                    try await MacCardDismissCheck.run(now: now, store: homeOnly, voice: idleVoice, dir: dir, appearance: appearance)
                    now.resetDismissals()
                    precondition(now.stackItems.count == 4, "The demo stack must be whole again after the dismiss check")
                    now.demoCards = [:]
                    // SPK-654: before Hermes first answers, the quiet "Getting your Home" line.
                    try await shot(MacNowColumn(now: MacNowModel(), store: homeOnly, voice: idleVoice),
                                   size: NSSize(width: 520, height: 560), path: "\(dir)/home-loading-\(appearance).png")
                    now.demo = NowHome(rev: 2, asOf: Date(), sentence: "All quiet.", counts: NowHome.Counts(), items: [],
                                       backgroundRunning: 0)
                    await now.refresh()
                    try await shot(HistoryRootView(store: store, voice: idleVoice),
                                   size: NSSize(width: 1400, height: 700), path: "\(dir)/home-empty-\(appearance).png")
                    let words = "Compare these samples:\n    Indigo\n    Teal"
                    now.echo.begin(id: "sample", text: words)
                    try await shot(MacNowColumn(now: now, store: homeOnly, voice: idleVoice),
                                   size: NSSize(width: 520, height: 560), path: "\(dir)/home-local-\(appearance).png")
                    now.echo.admit(id: "sample", response: HomeChatReply(
                        message: .init(id: "m:sample", kind: .message, at: Date(), text: words, role: .user, clientID: "sample"),
                        reply: .init(id: "m:answer", kind: .message, at: Date(), text: "Indigo is blue-violet. Teal is blue-green.", role: .assistant)), snapshot: nil)
                    try await shot(MacNowColumn(now: now, store: homeOnly, voice: idleVoice),
                                   size: NSSize(width: 520, height: 560), path: "\(dir)/home-admitted-\(appearance).png")
                    now.echo = HomeEcho()
                    composer.fill(HomeSuggestions.today()[0])
                    try await shot(HistoryRootView(store: store, voice: idleVoice),
                                   size: NSSize(width: 760, height: 640), path: "\(dir)/home-typing-\(appearance).png")
                    composer.send()
                    precondition(now.visible.first?.kind == .working, "A sent message must show as a working card")
                    precondition(composer.draft.isEmpty, "Sending must empty the box")
                    try await shot(HistoryRootView(store: store, voice: idleVoice),
                                   size: NSSize(width: 760, height: 640), path: "\(dir)/home-sent-\(appearance).png")
                    #if DEBUG
                    composer.previewRecording(seconds: 7, level: 0.6)
                    try await shot(HistoryRootView(store: store, voice: idleVoice),
                                   size: NSSize(width: 760, height: 640), path: "\(dir)/home-memo-\(appearance).png")
                    composer.cancelRecording()
                    #endif
                    for p in now.pending { now.dropPending(p.id) }
                    now.demo = snapshotHome()
                    await now.refresh()
                }
                store.stop(); now.stop(); panel.hide()
                print("NOW_MAC_SMOKE PASS: floating, Home-frontmost and call-ended visibility; Home composer send; thread follows a send (SPK-533); 24 screenshots; call bar filled edge to edge (SPK-543)")
                NSApp.terminate(nil)
            } catch {
                print("NOW_MAC_SMOKE FAILED: \(error)")
                exit(1)
            }
        }
    }

    /// SPK-533: Home's thread, longer than its window, follows a sent message and what arrives under
    /// it while you're at the bottom; scrolled up, it stays put until you send.
    private static func followCheck(now: MacNowModel, store: HistoryStore, shot path: String) async throws {
        let composer = MacHomeComposerModel.shared
        let wasDemo = composer.demo
        composer.demo = true
        defer { composer.demo = wasDemo }
        // Like a real launch: Home's list isn't fetched yet when the window first lays out.
        let full = now.demo
        now.demo = NowHome(rev: 1, asOf: Date(), sentence: "", counts: NowHome.Counts(), items: [], backgroundRunning: 0)
        await now.refresh()
        let view = NSHostingView(rootView: MacNowColumn(now: now, store: store).background(HistoryLook.window))
        view.sizingOptions = []
        let w = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 460, height: 380), styleMask: [.borderless],
                         backing: .buffered, defer: false)
        w.isReleasedWhenClosed = false
        w.contentView = view
        kept.append(w)
        w.makeKeyAndOrderFront(nil)
        func settle() async throws {
            for _ in 0..<8 { view.layoutSubtreeIfNeeded(); try await Task.sleep(nanoseconds: 120_000_000) }
        }
        func thread() throws -> NSScrollView {
            var found: [NSScrollView] = []
            func walk(_ v: NSView) { if let s = v as? NSScrollView { found.append(s) }; v.subviews.forEach(walk) }
            walk(view)
            guard let s = found.max(by: { ($0.documentView?.frame.height ?? 0) < ($1.documentView?.frame.height ?? 0) })
            else { throw CocoaError(.featureUnsupported) }
            return s
        }
        /// Points of thread below the visible bottom.
        func below() -> CGFloat {
            guard let s = try? thread(), let doc = s.documentView else { return 0 }
            let clip = s.contentView.bounds
            return doc.isFlipped ? doc.frame.height - clip.maxY : clip.minY
        }
        /// A real scroll-wheel gesture, the way a person scrolls (lines; positive = up).
        func wheel(_ lines: Int32) throws {
            let s = try thread()
            for _ in 0..<12 {
                guard let cg = CGEvent(scrollWheelEvent2Source: nil, units: .line, wheelCount: 1, wheel1: lines, wheel2: 0, wheel3: 0),
                      let e = NSEvent(cgEvent: cg) else { throw CocoaError(.featureUnsupported) }
                s.scrollWheel(with: e)
            }
        }
        try await settle()
        now.demo = full
        await now.refresh()
        try await settle()
        try wheel(-300)   // the person scrolls to the newest message
        try await settle()
        let s0 = try thread()
        precondition((s0.documentView?.frame.height ?? 0) > s0.contentView.bounds.height + 100,
                     "SPK-533 check needs a thread longer than the window")
        precondition(below() < 4, "Scrolled to the newest message")
        // 1. Send at the bottom: the sent message and its working card come into view.
        composer.fill("Find a quieter desk lamp under $60")
        composer.send()
        try await settle()
        precondition(below() < 4, "SPK-533: a sent message must be visible, \(below()) pt below")
        // 2. The next Home refresh carries your words and the reply (no send): still following.
        let long = String(repeating: "It should fit a narrow desk, take a warm bulb and not hum. ", count: 10)
        try await append([("user", long), ("assistant", "Three lamps under $60 fit that. The quietest uses a plain LED and has a dimmer.")], now: now)
        try await settle()
        precondition(below() < 4, "SPK-533: what arrives after a send must stay in view, \(below()) pt below")
        if let image = view.bitmapImageRepForCachingDisplay(in: view.bounds) {
            view.cacheDisplay(in: view.bounds, to: image)
            try image.representation(using: .png, properties: [:])?.write(to: URL(fileURLWithPath: path))
            print("shot: \(path)")
        }
        // 3. Scrolled up to read: something new arrives, the thread stays where you put it.
        try wheel(30)
        try await settle()
        let up = below()
        precondition(up > 100, "Scrolling up must move off the bottom")
        try await append([("assistant", "A job finished while you read: the lamp comparison is ready.")], now: now)
        try await settle()
        precondition(below() > up, "SPK-533: scrolled up, new rows must not pull the thread down")
        // 4. Sending again brings the newest message back.
        composer.fill("And one for the bedroom")
        composer.send()
        try await settle()
        precondition(below() < 4, "SPK-533: sending from a scrolled-up thread must show the new message")
        // 5. Scrolled up, then back down by hand: a reply arriving is followed again.
        try wheel(30)
        try await settle()
        try wheel(-300)
        try await settle()
        precondition(below() < 4, "Scrolling back down must reach the bottom")
        try await append([("assistant", "The bedroom lamp is ordered for Friday.")], now: now)
        try await settle()
        precondition(below() < 4, "SPK-533: back at the bottom, a new reply must stay in view, \(below()) pt below")
        for p in now.pending { now.dropPending(p.id) }
        now.demo = snapshotHome()
        await now.refresh()
        w.orderOut(nil)
        print("NOW_MAC_FOLLOW PASS: sent message, arriving reply, scrolled-up hold, send re-follows, back-at-bottom follows")
    }

    /// A Home refresh that adds chat messages at the bottom of the thread.
    private static func append(_ messages: [(String, String)], now: MacNowModel) async throws {
        guard var home = now.demo, var stream = home.stream else { throw CocoaError(.featureUnsupported) }
        for (role, text) in messages {
            stream.entries.append(NowStream.Entry(id: "spk533-\(stream.entries.count)", kind: .message, at: Date(), text: text,
                                                  role: role == "user" ? .user : .assistant))
        }
        home.stream = stream
        now.demo = home
        await now.refresh()
    }

    /// SPK-654: Home with a widget stack (invented): a choice, a numbers result, an email draft and a
    /// stopped job, so two show whole and two tuck under "2 more".
    private static func widgetsHome() -> NowHome {
        let now = Date()
        func ago(_ m: Double) -> Date { now.addingTimeInterval(-m * 60) }
        var home = MacDemoNow.home(now: now)
        let backup = NowItem(id: "s:s_backup", kind: .newAnswer, sessionID: "s_backup", runID: "run_backup", title: "Backup check",
                             line: "2 of 7 nights failed, both on photos.", finishedAt: ago(5), unread: true)
        let note = NowItem(id: "s:s_note", kind: .newAnswer, sessionID: "s_note", runID: "run_note", title: "Thank-you note to the neighbors",
                           line: "Drafted. Read it before it goes.", finishedAt: ago(7), unread: true)
        home.items = [home.items[0], backup, note] + home.items.dropFirst()
        home.stream = NowStream(entries: home.items.reversed().flatMap { item in
            let at = item.startedAt ?? item.finishedAt ?? item.updatedAt ?? home.asOf
            return [NowStream.Entry(id: "a:" + item.id, kind: .ask, at: at, text: item.title, itemID: item.id),
                    NowStream.Entry(id: "c:" + item.id, kind: .card, at: at, itemID: item.id)]
        }, needsYou: home.items.filter { $0.kind == .question }.map(\.id))
        func stack(_ id: String, _ kind: HomeStackItem.Kind, _ item: NowItem, run: String?) -> HomeStackItem {
            HomeStackItem(id: id, kind: kind, itemID: item.id, title: item.title, line: item.line,
                          source: .init(kind: .job, runID: run, sessionID: item.sessionID), runID: run,
                          at: item.finishedAt ?? item.updatedAt ?? item.startedAt)
        }
        let cabin = home.items.first { $0.id == "s:s_cabin" }!
        home.stack = HomeStack(items: [stack("w:q:run_desk:1", .decision, home.items[0], run: "run_desk"),
                                       stack("w:r:run_backup", .result, backup, run: "run_backup"),
                                       stack("w:r:run_note", .result, note, run: "run_note"),
                                       stack("w:s:run_cabin", .stopped, cabin, run: "run_cabin")])
        return home
    }

    /// The demo stack's result cards: the backup check's numbers and the thank-you email.
    static func widgetCards() -> [String: ViewCard] {
        let stats: [String: Any] = ["kind": "stats", "title": "Backups, last 7 nights", "items": [
            ["label": "nights finished of 7", "value": "5"], ["label": "Failed", "value": "2"],
            ["label": "Data lost", "value": "None"], ["label": "Longest run", "value": "41 min"]]]
        let email: [String: Any] = [
            "kind": "draft", "channel": "email", "to": "Pat Doe", "draft_id": "ed_" + String(repeating: "d", count: 24),
            "sha256": String(repeating: "e", count: 64), "status": "pending", "send_as": "sam@example.com",
            "recipients": ["to": [["name": "Pat Doe", "address": "pat@example.org"]]],
            "subject": "Thank you", "body": "Hi Pat,\n\nThank you for watering the garden while we were away. The tomatoes made it, and so did the basil. Dinner on us next week?\n\nSam"]
        return ["run_backup": ViewCard(json: stats, number: 1)!, "run_note": ViewCard(json: email, number: 1)!]
    }

    /// A call that started three jobs (one gone quiet) and asked one question; invented data.
    private static func callWorkHome() -> NowHome {
        var home = snapshotHome()
        let now = Date()
        func ago(_ m: Double) -> Date { now.addingTimeInterval(-m * 60) }
        var extra = [
            NowItem(id: "s:s_city", kind: .working, sessionID: "s_city", title: "Saturday in the city",
                    line: "Finding lunch within a short walk", startedAt: ago(4)),
            NowItem(id: "s:s_bed", kind: .working, sessionID: "s_bed", title: "Raised-bed plan",
                    line: "No new steps · 7 min", startedAt: ago(22), idleSeconds: 7 * 60),
        ]
        extra[1].steps = [NowStep(text: "Drawing the layout", kind: "tool")]
        home.items += extra
        home.items = home.items.map { var i = $0; i.onCurrentCall = true; return i }
        home.call = NowCall(interactionID: "demo-call", startedAt: ago(3))
        var entries = home.stream?.entries ?? []
        for item in extra {
            entries.append(NowStream.Entry(id: "a:" + item.id, kind: .ask, at: item.startedAt ?? now, text: item.title, itemID: item.id))
            entries.append(NowStream.Entry(id: "c:" + item.id, kind: .card, at: item.startedAt ?? now, itemID: item.id))
        }
        home.stream = NowStream(entries: entries, needsYou: home.stream?.needsYou ?? [])
        return home
    }

    private static func snapshotHome() -> NowHome {
        if let path = ProcessInfo.processInfo.environment["SPEAKEASY_NOW_FIXTURE"],
           let data = try? Data(contentsOf: URL(fileURLWithPath: path)),
           let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any] {
            return NowHome(json: object)
        }
        var home = MacDemoNow.home()
        home.stream = NowStream(entries: home.items.reversed().flatMap { item in
            let at = item.startedAt ?? item.finishedAt ?? item.updatedAt ?? home.asOf
            return [NowStream.Entry(id: "a:" + item.id, kind: .ask, at: at, text: item.title, itemID: item.id),
                    NowStream.Entry(id: "c:" + item.id, kind: .card, at: at, itemID: item.id)]
        }, needsYou: home.items.filter { $0.kind == .question }.map(\.id))
        return home
    }

    /// SPK-543: the floating call bar is filled edge to edge. Shoots `MacNowVoiceSurface` (what the
    /// panel hosts) on a clear window and reads back its alpha: the top and bottom rows of the centre
    /// column must be filled (they were see-through when the fill stopped 4.5 pt short), and the
    /// corner pixel must stay clear (the rounded clip is on the bar's own outline).
    private static func callBarCheck(voice: VoicePanelModel, path: String) async throws {
        let size = NSSize(width: MacNowLayout.callBarSize.width, height: MacNowLayout.callBarSize.height)
        let rep = try await shot(MacNowVoiceSurface(voice: voice), size: size, path: path, clear: true)
        let mid = rep.pixelsWide / 2, last = rep.pixelsHigh - 1
        func alpha(_ x: Int, _ y: Int) -> CGFloat { rep.colorAt(x: x, y: y)?.alphaComponent ?? 0 }
        for y in [0, 1, last - 1, last] {
            precondition(alpha(mid, y) > 0.5, "SPK-543: the call bar must be filled at row \(y) of its centre column (alpha \(alpha(mid, y)))")
        }
        precondition(alpha(0, 0) < 0.1 && alpha(rep.pixelsWide - 1, last) < 0.1,
                     "SPK-543: the call bar's corners must be rounded off its own outline")
        print("callbar fill: \(rep.pixelsWide)x\(rep.pixelsHigh) px, centre column filled top to bottom, corners clear")
    }

    @discardableResult
    private static func shot<V: View>(_ root: V, size: NSSize, path: String, clear: Bool = false) async throws -> NSBitmapImageRep {
        let view = NSHostingView(rootView: root)
        view.sizingOptions = []
        let w = NSWindow(contentRect: NSRect(origin: .zero, size: size), styleMask: [.borderless], backing: .buffered, defer: false)
        w.isReleasedWhenClosed = false
        if clear {
            w.isOpaque = false
            w.backgroundColor = .clear
            view.wantsLayer = true
            view.layer?.backgroundColor = .clear
        }
        w.contentView = view
        kept.append(w)
        w.center(); w.makeKeyAndOrderFront(nil)
        try await Task.sleep(nanoseconds: 650_000_000)
        view.layoutSubtreeIfNeeded()
        guard let image = view.bitmapImageRepForCachingDisplay(in: view.bounds) else { throw CocoaError(.fileWriteUnknown) }
        view.cacheDisplay(in: view.bounds, to: image)
        guard let data = image.representation(using: .png, properties: [:]) else { throw CocoaError(.fileWriteUnknown) }
        try data.write(to: URL(fileURLWithPath: path))
        w.orderOut(nil)
        print("shot: \(path)")
        return image
    }
}
#endif
