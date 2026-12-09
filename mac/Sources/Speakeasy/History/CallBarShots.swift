#if DEBUG
import AppKit
import SpeakeasyClient
import SpeakeasyCore
import SwiftUI

/// `Speakeasy --call-bar-shots <dir>` (SPK-734): the floating call bar and the menu bar popover's
/// call row at every stage (Listening, Thinking…, Speaking, Muted, Paused), light and dark, with
/// invented words. For each it reads the drawn row back through accessibility and checks the stage
/// is the row's value, the buttons are 28 pt targets, End keeps 14 pt from Mute/Pause and nothing
/// runs off the right edge. Prints `CALL_BAR_SHOTS PASS|FAILED` and exits 0 on pass.
@MainActor
enum CallBarShots {
    private static var kept: [NSWindow] = []
    private static var failures: [String] = []

    static func run(dir: String) {
        Task { @MainActor in
            try? FileManager.default.createDirectory(atPath: dir, withIntermediateDirectories: true)
            PanelSmoke.setEnhancedAccessibility(true)
            MacNowPresentation.shared.callStartedAt = Date().addingTimeInterval(-725)   // 12:05
            for appearance in ["light", "dark"] {
                NSApp.appearance = NSAppearance(named: appearance == "light" ? .aqua : .darkAqua)
                for stage in ["listening", "thinking", "speaking", "muted", "paused"] {
                    let voice = VoicePanelModel()
                    voice.state = state(stage)
                    voice.shownStatus = stage == "paused" ? "" : "Comparing two tables for Friday near the park"
                    let bar = MacNowCallControls(voice: voice, openHome: nil, floating: true)
                        .clipShape(RoundedRectangle(cornerRadius: MacNowVoiceSurface.callBarCorner))
                    await check(bar, voice: voice, stage: stage, width: MacNowLayout.callBarSize.width,
                                height: MacNowLayout.callBarSize.height, path: "\(dir)/bar-\(stage)-\(appearance).png")
                    // The popover's row: 360 wide minus its 16 pt padding each side.
                    let row = MacNowCallControls(voice: voice, openHome: {}, floating: false)
                    await check(row, voice: voice, stage: stage, width: MacNowLayout.popoverWidth - 32,
                                height: 72, path: "\(dir)/popover-row-\(stage)-\(appearance).png")
                }
            }
            print(failures.isEmpty ? "CALL_BAR_SHOTS PASS" : "CALL_BAR_SHOTS FAILED: \(failures.count)")
            for f in failures { print("  - \(f)") }
            exit(failures.isEmpty ? 0 : 1)
        }
    }

    static func state(_ stage: String) -> VoiceState {
        var s = VoiceState()
        s.now = Date()
        s.connection = .live
        s.mic = .live
        s.interactionID = "vi_call_bar_shots"
        s.assistantName = "Juniper"
        switch stage {
        case "thinking":
            s.exchange = Exchange(you: "Find a table for four on Friday near the park", assistant: "", replyStarted: false)
            s.lastInputAt = Date().addingTimeInterval(-1)
        case "speaking":
            s.speech = .speaking(lastDelta: Date())
            s.exchange = Exchange(you: "Find a table for four", assistant: "Two places have a 7:30 open.", replyStarted: true)
        case "muted": s.mic = .muted
        case "paused": s.connection = .paused
        default: break
        }
        return s
    }

    private static let expected = ["listening": "Listening", "thinking": "Thinking…", "speaking": "Speaking",
                                   "muted": "Muted", "paused": "Paused"]

    private static func fail(_ what: String) { print("FAIL: \(what)"); failures.append(what) }

    private static func check<V: View>(_ root: V, voice: VoicePanelModel, stage: String, width: Double, height: Double,
                                       path: String) async {
        let view = NSHostingView(rootView: root.frame(width: width, height: height))
        view.sizingOptions = []
        let w = NSWindow(contentRect: NSRect(x: 200, y: 200, width: width, height: height), styleMask: [.borderless],
                         backing: .buffered, defer: false)
        w.isReleasedWhenClosed = false
        w.contentView = view
        kept.append(w)
        w.orderFront(nil)
        try? await Task.sleep(nanoseconds: 700_000_000)
        view.layoutSubtreeIfNeeded()
        if let image = view.bitmapImageRepForCachingDisplay(in: view.bounds) {
            view.cacheDisplay(in: view.bounds, to: image)
            try? image.representation(using: .png, properties: [:])?.write(to: URL(fileURLWithPath: path))
            print("shot: \(path)")
        }
        let name = (path as NSString).lastPathComponent
        let nodes = descendants(w)
        func node(_ id: String) -> NSObject? {
            nodes.first { $0.responds(to: NSSelectorFromString("accessibilityIdentifier"))
                && ($0.value(forKey: "accessibilityIdentifier") as? String) == id }
        }
        func frame(_ n: NSObject?) -> CGRect {
            guard let n else { return .null }
            return (n.value(forKey: "accessibilityFrame") as? NSValue)?.rectValue ?? .null
        }
        let statusNode = node("mac-now-call-status")
        let value = statusNode?.value(forKey: "accessibilityValue") as? String
        if let n = statusNode {
            print("status node \(type(of: n)) label=\(String(describing: n.value(forKey: "accessibilityLabel"))) value=\(String(describing: n.value(forKey: "accessibilityValue"))) role=\(String(describing: n.value(forKey: "accessibilityRole")))")
        } else { print("no status node") }
        if value != expected[stage] { fail("\(name): stage value \(value ?? "nil"), wanted \(expected[stage] ?? "?")") }
        let ids = ["mac-now-call-expand", "mac-now-call-mic", "mac-now-call-pause", "mac-now-call-end"]
        let frames = ids.map { frame(node($0)) }
        for (id, f) in zip(ids, frames) {
            if f.isNull { fail("\(name): no \(id)"); continue }
            if f.width < 27.5 || f.height < 27.5 { fail("\(name): \(id) is \(f.size), not a 28 pt target") }
        }
        let end = frames[3], before = max(frames[1].maxX, frames[2].maxX)
        if !end.isNull, end.minX - before < 13.5 { fail("\(name): End is \(end.minX - before) pt from Mute/Pause") }
        let right = w.frame.maxX
        if !end.isNull, end.maxX > right - 8 { fail("\(name): End runs to \(end.maxX), the row ends at \(right)") }
        let status = frame(node("mac-now-call-status"))
        if !status.isNull, status.width < 48 { fail("\(name): the stage word has only \(status.width) pt") }
        print("\(name): stage=\(value ?? "nil") status=\(Int(status.width))pt gap=\(Int(end.minX - before)) right-margin=\(Int(right - end.maxX))")
        w.orderOut(nil)
    }

    private static func descendants(_ root: Any, depth: Int = 0) -> [NSObject] {
        guard depth < 40, let node = root as? NSObject else { return [] }
        let children = node.responds(to: NSSelectorFromString("accessibilityChildren"))
            ? (node.value(forKey: "accessibilityChildren") as? [Any] ?? []) : []
        return [node] + children.flatMap { descendants($0, depth: depth + 1) }
    }
}
#endif
