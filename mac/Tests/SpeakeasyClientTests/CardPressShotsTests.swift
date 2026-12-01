import SwiftUI
import XCTest
@testable import SpeakeasyClient
@testable import SpeakeasyCore
#if canImport(AppKit)
import AppKit
#else
import UIKit
#endif

/// SPK-686: review shots of a pull-request card's "Start the fix" in each state the Mac draws on the
/// button (set SPK686_SHOTS to a folder). Rendered through the real card and pressed-button views,
/// light and dark. Invented data.
final class CardPressShotsTests: XCTestCase {
    @MainActor
    func testRenderEachPressState() throws {
        guard let dir = ProcessInfo.processInfo.environment["SPK686_SHOTS"] else { throw XCTSkip("shots off") }
        try FileManager.default.createDirectory(atPath: dir, withIntermediateDirectories: true)
        let card = ViewCard(kind: "pr", data: [
            "repo": "fieldnote/app", "number": 418, "title": "Share sheet fix", "state": "failing",
            "reason": "UI tests fail on the share sheet.", "checks": [["name": "UI tests", "state": "failed"]],
        ])
        let states: [(String, CardPress?)] = [
            ("1-ready", nil),
            ("2-sending", .sending),
            ("3-queued", CardPress(state: .queued, label: "Queued · starts when the current step ends")),
            ("4-started", CardPress(state: .started, label: "Rebasing on main", runID: "run_9")),
            ("5-done", CardPress(state: .done, label: "Done", runID: "run_9")),
            ("6-failed", CardPress(state: .failed, label: "Couldn't reach your Hermes")),
        ]
        for (scheme, look) in [(ColorScheme.light, "light"), (.dark, "dark")] {
            for (name, press) in states {
                let button: AnyView = press.map { AnyView(PressedCardButton(label: "Start the fix", press: $0, natural: true) {}) }
                    ?? AnyView(CardButton(title: "Start the fix", style: .primary, natural: true) {})
                let view = VStack(alignment: .leading, spacing: 6) {
                    ViewCardView(card)
                    HStack(spacing: 6) { button; Spacer(minLength: 0) }
                }
                .cardSurface(.active)
                .environment(\.colorScheme, scheme)
                .padding(16).frame(width: 380).background(scheme == .dark ? Color.black : Color.white)
                let r = ImageRenderer(content: view)
                r.scale = 2
                #if canImport(AppKit)
                let png = r.nsImage?.tiffRepresentation.flatMap { NSBitmapImageRep(data: $0)?.representation(using: .png, properties: [:]) }
                #else
                let png = r.uiImage?.pngData()
                #endif
                guard let png else { return XCTFail("no render") }
                try png.write(to: URL(fileURLWithPath: dir).appendingPathComponent("mac-\(name)-\(look).png"))
            }
        }
    }
}
