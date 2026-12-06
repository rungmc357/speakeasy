#if DEBUG
import AppKit
import ApplicationServices
import SpeakeasyClient
import SpeakeasyCore
import SwiftUI

/// `--now-mac-shots`: the hover x on Home's widgets, pressed through the real button in a real
/// window, does what the iPhone's swipe does: the widget leaves at once, "Moved to Work · Undo"
/// shows under the stack, Undo brings it back, and once the window closes it stays gone.
@MainActor
enum MacCardDismissCheck {
    static func run(now: MacNowModel, store: HistoryStore, voice: VoicePanelModel, dir: String, appearance: String) async throws {
        let before = now.stackItems
        guard let first = before.first else { throw failure("No widgets to dismiss") }
        let saved = MacNowModel.stackUndoSeconds
        MacNowModel.stackUndoSeconds = 30
        defer { MacNowModel.stackUndoSeconds = saved }

        // SwiftUI builds its accessibility tree only once something asks for it.
        let application = AXUIElementCreateApplication(getpid())
        AXUIElementSetAttributeValue(application, "AXManualAccessibility" as CFString, kCFBooleanTrue)
        AXUIElementSetAttributeValue(application, "AXEnhancedUserInterface" as CFString, kCFBooleanTrue)
        let view = NSHostingView(rootView: MacNowColumn(now: now, store: store, voice: voice)
            .environment(\.macDismissShown, true))
        view.sizingOptions = []
        let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 520, height: 1180), styleMask: [.borderless],
                              backing: .buffered, defer: false)
        window.isReleasedWhenClosed = false
        window.contentView = view
        window.center(); window.makeKeyAndOrderFront(nil)
        defer { window.orderOut(nil) }
        try await Task.sleep(nanoseconds: 700_000_000)

        func find(_ id: String) -> NSObject? { descendants(window).first { string($0, "accessibilityIdentifier") == id } }

        // Every widget whole on Home carries its own x, named for VoiceOver.
        let shown = MacWidgetStackLayout.split(before).shown
        for item in shown {
            guard let x = find("mac-card-dismiss-\(item.id)") else {
                let ids = descendants(window).compactMap { string($0, "accessibilityIdentifier") }.filter { !$0.isEmpty }
                throw failure("No x on widget \(item.id); ids: \(ids.joined(separator: ", "))")
            }
            guard string(x, "accessibilityLabel") == "Dismiss" else { throw failure("The x is not labelled Dismiss") }
        }
        try snapshot(view, to: "\(dir)/home-widgets-x-\(appearance).png")

        // Click it: gone at once, Undo under the stack, nothing sent yet.
        guard let x = find("mac-card-dismiss-\(first.id)"), press(x) else { throw failure("The x did not press") }
        try await Task.sleep(nanoseconds: 500_000_000)
        guard !now.stackItems.contains(where: { $0.id == first.id }) else { throw failure("The widget did not leave Home") }
        guard now.stackUndo?.id == first.id else { throw failure("No Undo window after the x") }
        guard find("mac-home-stack-undo-row") != nil else { throw failure("No \"Moved to Work · Undo\" row") }
        try snapshot(view, to: "\(dir)/home-widgets-x-undo-\(appearance).png")

        // Undo: back where it was.
        guard let undo = find("mac-home-stack-undo"), press(undo) else { throw failure("Undo did not press") }
        try await Task.sleep(nanoseconds: 500_000_000)
        guard now.stackItems.map(\.id) == before.map(\.id), now.stackUndo == nil else { throw failure("Undo did not restore the stack") }

        // Again, and let the window close: it stays gone and the Undo row leaves.
        MacNowModel.stackUndoSeconds = 0.4
        guard let again = find("mac-card-dismiss-\(first.id)"), press(again) else { throw failure("The x did not press twice") }
        try await Task.sleep(nanoseconds: 1_200_000_000)
        guard !now.stackItems.contains(where: { $0.id == first.id }), now.stackUndo == nil else {
            throw failure("After the Undo window the widget came back or the Undo row stayed")
        }
        print("MAC_CARD_DISMISS PASS (\(appearance)): \(shown.count) widgets each show a labelled x; the x hides the widget at once with Undo; Undo restores it; after the window it stays gone")
    }

    private static func snapshot(_ view: NSView, to path: String) throws {
        view.layoutSubtreeIfNeeded()
        guard let image = view.bitmapImageRepForCachingDisplay(in: view.bounds) else { throw CocoaError(.fileWriteUnknown) }
        view.cacheDisplay(in: view.bounds, to: image)
        guard let data = image.representation(using: .png, properties: [:]) else { throw CocoaError(.fileWriteUnknown) }
        try data.write(to: URL(fileURLWithPath: path))
        print("shot: \(path)")
    }

    private static func failure(_ message: String) -> NSError {
        NSError(domain: "MacCardDismissCheck", code: 1, userInfo: [NSLocalizedDescriptionKey: message])
    }
    // SwiftUI accessibility proxies expose selectors without declaring NSAccessibilityProtocol.
    private static func string(_ node: NSObject, _ key: String) -> String? {
        guard node.responds(to: NSSelectorFromString(key)) else { return nil }
        return node.value(forKey: key) as? String
    }
    private static func press(_ node: NSObject) -> Bool {
        let selector = NSSelectorFromString("accessibilityPerformPress")
        guard node.responds(to: selector), let implementation = node.method(for: selector) else { return false }
        typealias Action = @convention(c) (AnyObject, Selector) -> Bool
        return unsafeBitCast(implementation, to: Action.self)(node, selector)
    }
    private static func descendants(_ root: Any, depth: Int = 0) -> [NSObject] {
        guard depth < 40, let node = root as? NSObject else { return [] }
        let children = node.responds(to: NSSelectorFromString("accessibilityChildren"))
            ? (node.value(forKey: "accessibilityChildren") as? [Any] ?? []) : []
        return [node] + children.flatMap { descendants($0, depth: depth + 1) }
    }
}
#endif
