#if DEBUG
import AppKit
import SpeakeasyClient
import SpeakeasyCore

/// `--card-panel-smoke <dir>` (SPK-675, the Mac's SPK-648): card → panel → thread in the real Home
/// window, light and dark, with invented data and no server.
/// 1. A mouse click anywhere on a Home card opens that card's panel, not the conversation.
/// 2. The panel shows the job's whole written answer.
/// 3. The panel's bottom handle closes it and opens the conversation at the top of the latest reply,
///    under the "New" divider, with "Latest" offered because the reply runs past the window.
/// Prints PASS/FAIL lines, saves PNGs, exits 1 on any failure.
@MainActor
enum CardPanelSmoke {
    private static var controller: HistoryWindowController?
    private static var failures = 0
    static let session = "s_spk675_trip"
    static let run = "run_spk675_trip"
    static let item = "s:s_spk675_trip"
    static let earlierRun = "run_spk749_cabins"

    private static func check(_ ok: Bool, _ what: String) {
        print((ok ? "PASS " : "FAIL ") + what)
        if !ok { failures += 1 }
    }

    static let reply = [
        "Here's the plan for the lake weekend, start to finish.",
        "**Getting there.** Leave by 8 AM Saturday to beat the bridge traffic; the drive is about 2 hours 40 minutes with one stop at the farm stand on Route 9.",
        "**Where you're staying.** The cabin on Pine Hollow Road sleeps six, has a fire pit and a dock, and check-in opens at 3 PM. The code arrives by text the morning of.",
        "**Saturday.** Swim and paddle in the afternoon; the rental shack has two canoes held under your name until 4 PM. Dinner at the Lakeside Grill at 7, a table for five on the deck.",
        "**Sunday.** Sunrise hike on the Ridge Loop (3.2 miles, about 2 hours), then pancakes at the cabin. Checkout is at 11 AM.",
        "**What to pack.** Rain jackets (showers possible Sunday after 3 PM), bug spray, a cooler, and cash for the farm stand.",
        "**Costs so far.** Cabin $420 for two nights, canoes $60, dinner deposit $25. About $505 in all, $101 each for five.",
        "Want me to send the plan to the group chat?",
    ].joined(separator: "\n\n")

    static func addSession(_ backend: DemoHistoryBackend, now: Date) {
        func ago(_ m: Double) -> Double { now.timeIntervalSince1970 - m * 60 }
        let row: [String: Any] = ["id": session, "title": "Lake weekend plan", "source": "speakeasy", "source_label": "Speakeasy",
                                  "last_activity": ago(4), "preview": "Here's the plan for the lake weekend.", "state": "idle",
                                  "pinned": false, "unread": true, "run_ids": [run]]
        var full = row
        full["entries"] = [
            ["kind": "user", "id": "u1", "at": ago(60), "text": "Find a cabin by the lake for next weekend, five of us."],
            ["kind": "assistant", "id": "a1", "at": ago(52), "text": "The Pine Hollow cabin sleeps six and is free both nights. Want me to plan the weekend around it?"],
            ["kind": "user", "id": "u2", "at": ago(12), "text": "Yes, plan the whole weekend."],
            ["kind": "assistant", "id": "a2", "at": ago(4), "text": reply],
        ] as [[String: Any]]
        full["jobs"] = [["run_id": run, "title": "Plan the lake weekend", "status": "completed",
                         "started_at": ago(12), "finished_at": ago(4)]] as [[String: Any]]
        full["approvals"] = [] as [[String: Any]]
        full["has_more"] = false
        full["send_via"] = "task"
        backend.sessions.insert(HistorySession(json: row)!, at: 0)
        backend.conversations[session] = HistoryConversation(json: ["session": full])
    }

    static func home(now: Date) -> NowHome {
        let items = [NowItem(id: item, kind: .newAnswer, sessionID: session, runID: run, title: "Lake weekend plan",
                             line: "Leave by 8 AM Saturday; cabin check-in at 3 PM; about $101 each.",
                             sourceLabel: "Speakeasy", finishedAt: now.addingTimeInterval(-240), unread: true)]
        var c = NowHome.Counts(); c.finishedUnread = 1
        return NowHome(rev: 1, asOf: now, sentence: "One new answer.", counts: c, items: items)
    }

    static func run(dir: String) {
        try? FileManager.default.createDirectory(atPath: dir, withIntermediateDirectories: true)
        let application = AXUIElementCreateApplication(getpid())
        AXUIElementSetAttributeValue(application, "AXManualAccessibility" as CFString, kCFBooleanTrue)
        AXUIElementSetAttributeValue(application, "AXEnhancedUserInterface" as CFString, kCFBooleanTrue)
        let now = Date()
        let c = HistoryWindowController()
        controller = c
        let backend = DemoHistoryBackend()
        addSession(backend, now: now)
        c.store.backend = backend
        c.store.recorder = SilentRecorder()
        c.store.scheduleDictation.recorder = SilentRecorder()
        c.store.nowSupported = true
        let model = MacNowModel.shared
        model.demo = home(now: now)
        model.demoFull[run] = reply
        // SPK-749: the trip's first job (the cabin shortlist) had its own card until this answer
        // replaced it; the panel shows it under "Earlier in this conversation".
        MacEarlierResults.demo[item] = [HomeStackItem.Earlier(runID: earlierRun, title: "Cabins by the lake",
                                                              at: now.addingTimeInterval(-52 * 60))]
        model.demoCards[earlierRun] = ViewCard(json: ["kind": "list", "title": "Cabins free next weekend",
                                                      "items": [["text": "Pine Hollow cabin", "detail": "Sleeps 6 · dock · $210/night"],
                                                                ["text": "Birch Point cottage", "detail": "Sleeps 5 · $185/night"]]], number: 1)
        MacHomeComposerModel.shared.demo = true
        c.show()
        c.window?.setContentSize(NSSize(width: 1000, height: 640))

        Task { @MainActor in
            @MainActor func pause(_ s: Double) async { try? await Task.sleep(nanoseconds: UInt64(s * 1_000_000_000)) }
            await model.refresh()
            await pause(1.0)
            for look in ["light", "dark"] {
                NSApp.appearance = NSAppearance(named: look == "light" ? .aqua : .darkAqua)
                c.store.goHome()
                await pause(0.8)
                guard let window = c.window else { check(false, "\(look): Home window"); break }

                // 1. A real mouse click on the card (its middle, away from any button).
                let card = AX.find(["mac-now-\(item)", "mac-home-widget-\(item)"], in: window)
                check(card != nil, "\(look): the card is on Home")
                if let card, let frame = AX.frame(card) {
                    NSApp.setActivationPolicy(.regular)
                    NSApp.activate(ignoringOtherApps: true)
                    window.makeKeyAndOrderFront(nil)
                    await pause(0.5)
                    let hit = window.contentView?.hitTest(window.convertPoint(fromScreen: CGPoint(x: frame.minX + 40, y: frame.midY)))
                    print("card \(AX.string(card, "accessibilityIdentifier") ?? "") frame \(frame) key \(window.isKeyWindow) locked \(ChromeSmoke.locked) hit \(hit.map { String(describing: type(of: $0)) } ?? "nil")")
                    if window.isKeyWindow {
                        AX.click(at: CGPoint(x: frame.minX + 40, y: frame.midY), in: window)
                    } else {
                        // A locked screen never makes the window key, so a click can't land: press it
                        // through accessibility instead (the same action a click runs).
                        print("NOTE \(look): window can't become key (screen locked?); pressing the card through accessibility")
                        check(AX.press(card), "\(look): the card answers a press")
                    }
                }
                await pause(0.9)
                check(MacCardPanelModel.shared.item?.id == item, "\(look): a click on the card opens its panel")
                check(c.store.target != .session(session), "\(look): the click did not open the conversation")
                let sheet = window.attachedSheet
                check(sheet != nil, "\(look): the panel is up over Home")
                if let sheet {
                    check(AX.find(["mac-panel-full-response"], in: sheet) != nil, "\(look): the panel shows the full answer")
                    let text = AX.texts(in: sheet)
                    check(text.contains { $0.contains("Sunrise hike on the Ridge Loop") }, "\(look): the panel's answer has a later paragraph")
                    check(AX.find(["mac-panel-thread-handle"], in: sheet) != nil, "\(look): the panel has its handle into the conversation")
                    check(AX.find(["mac-panel-earlier"], in: sheet) != nil, "\(look): the panel shows the task's earlier results")
                    check(AX.find(["mac-panel-earlier-card-list"], in: sheet) != nil, "\(look): with the earlier job's card")
                    check(text.contains { $0.contains("Earlier in this conversation") }, "\(look): the earlier section is named")
                    shot(sheet, "\(dir)/panel-\(look).png")
                    if let earlier = AX.find(["mac-panel-earlier"], in: sheet), let scroll = sheet.contentView?.firstScroll {
                        _ = earlier
                        scroll.contentView.scroll(to: NSPoint(x: 0, y: max(0, (scroll.documentView?.frame.height ?? 0) - scroll.contentSize.height)))
                        await pause(0.4)
                        shot(sheet, "\(dir)/panel-earlier-\(look).png")
                    }

                    // 2. The handle opens the conversation at the reply's top.
                    if let handle = AX.find(["mac-panel-thread-handle"], in: sheet) { _ = AX.press(handle) }
                }
                await pause(1.6)
                check(window.attachedSheet == nil && MacCardPanelModel.shared.item == nil, "\(look): the handle closes the panel")
                check(c.store.target == .session(session), "\(look): the handle opens the conversation")
                let landing = MacSessionLanding.shared.last
                check(landing?.session == session && landing?.message == "a2", "\(look): landed on the latest reply (\(landing?.message ?? "none"))")
                check(landing?.new == true, "\(look): the reply is marked new")
                check(AX.find(["session-new-divider"], in: window) != nil, "\(look): the New divider shows above it")
                check(AX.find(["session-latest"], in: window) != nil, "\(look): Latest is offered while the reply's end is below")
                if let divider = AX.find(["session-new-divider"], in: window), let f = AX.frame(divider), let content = window.contentView {
                    // Accessibility frames are AppKit screen coordinates (origin bottom-left).
                    let page = window.convertToScreen(content.convert(content.bounds, to: nil))
                    let topInset = page.maxY - f.maxY
                    check(topInset < page.height * 0.5, "\(look): the reply's top is at the top of the page (\(Int(topInset)) pt down)")
                }
                shot(window, "\(dir)/thread-\(look).png")
                await pause(3.2)
                shot(window, "\(dir)/thread-faded-\(look).png")
                if let latest = AX.find(["session-latest"], in: window) {
                    check(AX.press(latest), "\(look): Latest answers a press")
                    await pause(0.8)
                    check(AX.find(["session-latest"], in: window) == nil, "\(look): at the end, Latest steps aside")
                    shot(window, "\(dir)/thread-latest-\(look).png")
                }
            }
            print(failures == 0 ? "card-panel smoke: ALL PASS" : "card-panel smoke: \(failures) FAILED")
            exit(failures == 0 ? 0 : 1)
        }
    }

    private static func shot(_ window: NSWindow, _ path: String) {
        guard let view = window.contentView else { return }
        view.layoutSubtreeIfNeeded()
        guard let rep = view.bitmapImageRepForCachingDisplay(in: view.bounds) else { return }
        view.cacheDisplay(in: view.bounds, to: rep)
        try? rep.representation(using: .png, properties: [:])?.write(to: URL(fileURLWithPath: path))
        print("shot \(path)")
    }
}

extension NSView {
    /// The first scroll view in this view's tree (the panel's), for scrolling a shot to its end.
    var firstScroll: NSScrollView? {
        if let s = self as? NSScrollView { return s }
        for v in subviews { if let s = v.firstScroll { return s } }
        return nil
    }
}

/// Accessibility helpers for smoke checks (SwiftUI proxies expose selectors without declaring
/// NSAccessibilityProtocol, so these go through the selectors).
@MainActor
enum AX {
    static func find(_ ids: [String], in window: NSWindow) -> NSObject? {
        descendants(window).first { node in string(node, "accessibilityIdentifier").map(ids.contains) ?? false }
    }

    static func texts(in window: NSWindow) -> [String] {
        descendants(window).flatMap { [string($0, "accessibilityLabel"), string($0, "accessibilityValue")].compactMap { $0 } }
    }

    static func string(_ node: NSObject, _ key: String) -> String? {
        guard node.responds(to: NSSelectorFromString(key)) else { return nil }
        return node.value(forKey: key) as? String
    }

    static func frame(_ node: NSObject) -> CGRect? {
        guard node.responds(to: NSSelectorFromString("accessibilityFrame")) else { return nil }
        return (node.value(forKey: "accessibilityFrame") as? NSValue)?.rectValue
    }

    static func press(_ node: NSObject) -> Bool {
        let selector = NSSelectorFromString("accessibilityPerformPress")
        guard node.responds(to: selector), let implementation = node.method(for: selector) else { return false }
        typealias Action = @convention(c) (AnyObject, Selector) -> Bool
        return unsafeBitCast(implementation, to: Action.self)(node, selector)
    }

    /// A left click at a screen point (AppKit's bottom-left screen coordinates), sent to the window.
    static func click(at screenPoint: CGPoint, in window: NSWindow) {
        let p = window.convertPoint(fromScreen: screenPoint)
        let start = ProcessInfo.processInfo.systemUptime
        for (n, type) in [NSEvent.EventType.leftMouseDown, .leftMouseUp].enumerated() {
            if let e = NSEvent.mouseEvent(with: type, location: p, modifierFlags: [], timestamp: start + Double(n) * 0.05,
                                          windowNumber: window.windowNumber, context: nil, eventNumber: 1, clickCount: 1, pressure: n == 0 ? 1 : 0) {
                window.sendEvent(e)
            }
        }
    }

    static func descendants(_ root: Any, depth: Int = 0) -> [NSObject] {
        guard depth < 40, let node = root as? NSObject else { return [] }
        let children = node.responds(to: NSSelectorFromString("accessibilityChildren"))
            ? (node.value(forKey: "accessibilityChildren") as? [Any] ?? []) : []
        return [node] + children.flatMap { descendants($0, depth: depth + 1) }
    }
}
#endif
