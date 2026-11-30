import SwiftUI
import XCTest
@testable import SpeakeasyClient
@testable import SpeakeasyCore
#if canImport(AppKit)
import AppKit
#else
import UIKit
#endif

/// SPK-637: a rows card row with a short ref ("SUN-29") leads its name in one text. SPK-498 turned the
/// name into the view-returning `cardFont`, and a view interpolated into a `Text` prints its type, so
/// the row read "SUN-29 ModifiedContent<Text, CardFontModifier> SwiftUI.Text(storage: …" instead of
/// its name. These check what the row's first line actually holds, at the default and largest sizes.
final class RowsCardTitleTests: XCTestCase {
    private func drawn(_ text: Text) -> String {
        var out = ""
        dump(text, to: &out)
        return out
    }

    func testShortRefRowCarriesTheNameNotAViewDescription() {
        for type in [DynamicTypeSize.large, .accessibility5] {
            let line = drawn(ActionRow.title(name: "Recruiting approval", ref: "SUN-29", at: type))
            XCTAssertTrue(line.contains("Recruiting approval"), "\(type): name missing")
            XCTAssertTrue(line.contains("SUN-29"), "\(type): ref missing")
            XCTAssertFalse(line.contains("ModifiedContent"), "\(type): a view's type was printed")
            XCTAssertFalse(line.contains("CardFontModifier"), "\(type): a view's type was printed")
        }
        let plain = drawn(ActionRow.title(name: "Recruiting approval", ref: nil, at: .large))
        XCTAssertTrue(plain.contains("Recruiting approval"))
        XCTAssertFalse(plain.contains("ModifiedContent"))
    }

    /// The oracle above catches the bug: the old construction (view-returning `cardFont` interpolated
    /// into the one text) shows up in the same check.
    func testTheCheckSeesTheOldConstruction() {
        let name = Text("Recruiting approval").cardFont(15, weight: .semibold)
        let old = Text("\(Text("SUN-29"))\u{2002}\(name)")
        XCTAssertTrue(drawn(old).contains("ModifiedContent"))
    }

    /// The name still grows with the text size (SPK-498), capped like every card body.
    func testTheTextFontFollowsTheTextSize() {
        XCTAssertEqual(CardType.size(15, at: .large), 15)
        XCTAssertEqual(CardType.font(15, weight: .semibold, at: .large), Font.system(size: 15, weight: .semibold))
        XCTAssertEqual(CardType.font(15, weight: .semibold, at: .accessibility1),
                       Font.system(size: CardType.size(15, at: .accessibility1), weight: .semibold))
        XCTAssertEqual(CardType.font(15, weight: .semibold, at: .accessibility5),
                       CardType.font(15, weight: .semibold, at: .accessibility1))
        XCTAssertGreaterThan(CardType.size(15, at: .accessibility1), 15)
    }

    /// Review shots of a real rows card (set SPK_ROWS_SHOTS to a folder): default and largest text,
    /// light and dark, rendered through the card view itself. Invented data.
    @MainActor
    func testRenderRowsCardShots() throws {
        guard let dir = ProcessInfo.processInfo.environment["SPK_ROWS_SHOTS"] else { throw XCTSkip("shots off") }
        try FileManager.default.createDirectory(atPath: dir, withIntermediateDirectories: true)
        let card = ViewCard(kind: "rows", data: [
            "entity": "issue", "source": "Linear", "scope": "Harbor · waiting on you",
            "items": [
                ["ref": "HAR-29", "name": "Recruiting approval", "state": "Blocked", "tone": "bad", "who": "Unassigned", "when": "since Nov 2"],
                ["ref": "HAR-114", "name": "Vendor contract renewal for the spring pilot", "state": "In review", "tone": "warn", "who": "Dana", "when": "2d"],
                ["ref": "OPS-2048-B", "name": "Quarterly budget review", "state": "Todo", "who": "Sam", "when": "Fri"],
                ["name": "Draft the launch note", "state": "Todo", "who": "You"],
            ],
        ])
        for (type, tag) in [(DynamicTypeSize.large, "default"), (.accessibility5, "largest")] {
            for (scheme, look) in [(ColorScheme.light, "light"), (.dark, "dark")] {
                let view = ViewCardView(card).environment(\.dynamicTypeSize, type).environment(\.colorScheme, scheme)
                    .padding(16).frame(width: 380).background(scheme == .dark ? Color.black : Color.white)
                let r = ImageRenderer(content: view)
                r.scale = 2
                #if canImport(AppKit)
                let png = r.nsImage?.tiffRepresentation.flatMap { NSBitmapImageRep(data: $0)?.representation(using: .png, properties: [:]) }
                let platform = "mac"
                #else
                let png = r.uiImage?.pngData()
                let platform = "iphone"
                #endif
                guard let png else { return XCTFail("no render") }
                try png.write(to: URL(fileURLWithPath: dir).appendingPathComponent("rows-\(platform)-\(tag)-\(look).png"))
            }
        }
    }
}
