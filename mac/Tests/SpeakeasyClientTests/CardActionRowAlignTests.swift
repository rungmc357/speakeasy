import SwiftUI
import XCTest
@testable import SpeakeasyClient
@testable import SpeakeasyCore
#if canImport(AppKit)
import AppKit
#endif

/// SPK-712: a pressed card button draws a line under itself ("Working on it · Open"). The row of
/// buttons must keep every capsule level, with the line hanging under its own button, instead of
/// centring the row and pushing the plain button beside it down. Rendered through the real
/// `CardActionBar`, invented data. Set SPK712_SHOTS to a folder to keep the renders.
final class CardActionRowAlignTests: XCTestCase {
    private func card(_ pressed: CardPress?) -> ViewCard {
        var second: [String: Any] = ["id": "do_rebase", "label": "Rebase on main"]
        if let pressed {
            var progress: [String: Any] = ["state": pressed.state.rawValue, "label": pressed.label]
            if let run = pressed.runID { progress["run_id"] = run }
            second["progress"] = progress
        }
        return ViewCard(kind: "status", data: [
            "title": "Share sheet fix", "state": "failing", "subtitle": "UI tests fail on the share sheet.",
            "actions": [["id": "do_recut", "label": "Recut leftovers", "style": "primary"], second],
        ])
    }

    #if canImport(AppKit)
    @MainActor
    private func render(_ press: CardPress?, style: CardStyle, scheme: ColorScheme, name: String) throws -> NSBitmapImageRep {
        let model = VoicePanelModel()
        model.capabilities = ServerCapabilities(cardActions: true)
        let view = CardActionBar(taskID: "run_1", card: card(press), model: model)
            .environment(\.cardStyle, style)
            .environment(\.colorScheme, scheme)
            .padding(16).frame(width: style.capsHeaders ? 420 : 640, alignment: .top) // clean: wide enough to stay side by side
            .background(scheme == .dark ? Color.black : Color.white)
        let r = ImageRenderer(content: view)
        r.scale = 2
        guard let tiff = r.nsImage?.tiffRepresentation, let rep = NSBitmapImageRep(data: tiff) else {
            throw XCTSkip("no render")
        }
        if let dir = ProcessInfo.processInfo.environment["SPK712_SHOTS"] {
            try FileManager.default.createDirectory(atPath: dir, withIntermediateDirectories: true)
            try rep.representation(using: .png, properties: [:])?
                .write(to: URL(fileURLWithPath: dir).appendingPathComponent("\(name).png"))
        }
        return rep
    }

    /// The capsule tops (in pixels) of the row's first button and of whatever sits right of it.
    /// The first button is found from the left edge; the second's top is the highest drawn pixel
    /// right of the first button (its line hangs below its capsule, so it never wins).
    private func tops(_ rep: NSBitmapImageRep) -> (left: Int, right: Int)? {
        func ink(_ px: Int, _ py: Int, _ bg: (Double, Double, Double)) -> Bool {
            let c = rep.colorAt(x: px, y: py)?.usingColorSpace(.sRGB) ?? .clear
            return abs(Double(c.redComponent) - bg.0) + abs(Double(c.greenComponent) - bg.1)
                + abs(Double(c.blueComponent) - bg.2) > 0.03
        }
        let corner = rep.colorAt(x: 2, y: 2)?.usingColorSpace(.sRGB) ?? .clear
        let bg = (Double(corner.redComponent), Double(corner.greenComponent), Double(corner.blueComponent))
        func top(_ x: Int) -> Int? { (0..<rep.pixelsHigh).first { ink(x, $0, bg) } }
        guard let start = (0..<rep.pixelsWide).first(where: { top($0) != nil }) else { return nil }
        let probe = start + 44 // past the rounded end, onto the flat top
        guard let left = top(probe) else { return nil }
        let mid = left + 24 // inside the capsule (26 or 40 pt tall: 52 or 80 px at 2x)
        guard let end = (probe..<rep.pixelsWide).first(where: { !ink($0, mid, bg) }) else { return nil }
        let right = ((end + 4)..<rep.pixelsWide).compactMap(top).min()
        return right.map { (left, $0) }
    }

    @MainActor
    func testALineUnderOneButtonDoesNotMoveItsNeighbour() throws {
        let presses: [(String, CardPress?)] = [
            ("1-ready", nil),
            ("2-queued", CardPress(state: .queued, label: "Queued · starts when the current step ends")),
            ("3-started", CardPress(state: .started, label: "Working on it", runID: "run_9")),
            ("4-failed", CardPress(state: .failed, label: "Couldn't reach your Hermes")),
        ]
        var report: [String] = []
        // The Mac's own look (small caps buttons, a left-packed row) and the clean look (the
        // side-by-side row that falls back to a stack).
        for (style, row) in [(CardStyle.classic, "mac"), (.clean, "clean")] {
            for (scheme, appearance) in [(ColorScheme.light, "light"), (.dark, "dark")] {
                let look = "\(row) \(appearance)"
                var resting: Int?
                for (name, press) in presses {
                    let rep = try render(press, style: style, scheme: scheme, name: "\(row)-\(name)-\(appearance)")
                    guard let t = tops(rep) else { XCTFail("\(name) \(look): couldn't find two buttons"); continue }
                    report.append("\(name) \(look): left \(t.left)px right \(t.right)px")
                    // Both capsules level, and the untouched button exactly where it sat before any press.
                    XCTAssertLessThanOrEqual(abs(t.left - t.right), 2, "\(name) \(look): left capsule top \(t.left)px, right \(t.right)px")
                    if let resting { XCTAssertEqual(t.left, resting, "\(name) \(look): the plain button moved") } else { resting = t.left }
                }
            }
        }
        print("SPK712 " + report.joined(separator: " | "))
    }
    #endif
}
