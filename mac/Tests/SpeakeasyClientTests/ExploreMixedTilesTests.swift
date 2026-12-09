import SwiftUI
import XCTest
@testable import SpeakeasyClient
@testable import SpeakeasyCore
#if canImport(AppKit)
import AppKit
#endif

/// SPK-693: a carousel section that mixes a pictured thing with text-only ones drew ragged tiles.
/// The row centred its tiles vertically, so a text-only tile floated between empty bands beside
/// the taller pictured one. Every tile in a section now shares one top edge and one height, with
/// its facts and buttons on the same bottom line. Rendered through the real `EntityTile` and
/// `ExploreTileRow` the carousel uses, invented data. Set SPK693_SHOTS to a folder to keep the renders.
final class ExploreMixedTilesTests: XCTestCase {
    private func item(_ name: String, pictured: Bool, facts: [String]) -> [String: Any] {
        var o: [String: Any] = ["name": name, "sub": "Strength guide", "facts": facts,
                                "url": "https://example.com/\(name.lowercased().replacingOccurrences(of: " ", with: "-"))"]
        // A picture that never loads in a test still draws its 138 pt block (the icon tile), which
        // is what makes a pictured tile taller.
        if pictured { o["photo_url"] = "https://example.com/photo.jpg" }
        return o
    }

    private var section: JSONValue {
        JSONValue(any: [
            "label": "", "entity": "article",
            "items": [
                item("Goblet squat basics", pictured: true, facts: ["6 min read"]),
                item("Ladder swings", pictured: false, facts: ["4 min read", "Beginner"]),
                item("Turkish get-up", pictured: false, facts: ["8 min read"]),
            ],
        ])
    }

    #if canImport(AppKit)
    /// A loud backdrop no tile pixel can match, so a tile's extent is plain in the render.
    private let backdrop = Color(red: 1, green: 0, blue: 1)

    @MainActor
    private func render<V: View>(_ view: V, scheme: ColorScheme, name: String) throws -> NSBitmapImageRep {
        let r = ImageRenderer(content: view.environment(\.colorScheme, scheme).background(backdrop))
        r.scale = 2
        guard let tiff = r.nsImage?.tiffRepresentation, let rep = NSBitmapImageRep(data: tiff) else {
            throw XCTSkip("no render")
        }
        if let dir = ProcessInfo.processInfo.environment["SPK693_SHOTS"] {
            try FileManager.default.createDirectory(atPath: dir, withIntermediateDirectories: true)
            try rep.representation(using: .png, properties: [:])?
                .write(to: URL(fileURLWithPath: dir).appendingPathComponent("\(name).png"))
        }
        return rep
    }

    /// The first and last pixel rows (2x) in column `x` that aren't the backdrop. The tile's well is
    /// translucent, so its fill is only a shade off the backdrop: the threshold is low on purpose.
    private func extent(_ rep: NSBitmapImageRep, x: Int) -> (top: Int, bottom: Int)? {
        // The backdrop as rendered (colour-space conversion moves it off pure magenta).
        let corner = rep.colorAt(x: 2, y: 2)?.usingColorSpace(.sRGB) ?? .clear
        func tile(_ y: Int) -> Bool {
            let c = rep.colorAt(x: x, y: y)?.usingColorSpace(.sRGB) ?? .clear
            return abs(c.redComponent - corner.redComponent) + abs(c.greenComponent - corner.greenComponent)
                + abs(c.blueComponent - corner.blueComponent) > 0.04
        }
        guard let top = (0..<rep.pixelsHigh).first(where: tile),
              let bottom = (0..<rep.pixelsHigh).reversed().first(where: tile) else { return nil }
        return (top, bottom)
    }

    /// The row on its own: three tiles side by side at a fixed width, nothing else in the frame.
    @MainActor
    func testMixedRowSharesTopAndHeight() throws {
        let items = section["items"].array
        for scheme in [ColorScheme.light, .dark] {
            let row = ExploreTileRow {
                ForEach(Array(items.enumerated()), id: \.offset) { _, item in
                    EntityTile(item: item, entity: "article").frame(width: 240)
                }
            }
            .padding(16)
            let rep = try render(row, scheme: scheme, name: "row-\(scheme)")
            // Probe 40 pt into each tile (clear of the rounded corners).
            let ext = (0..<3).map { i in extent(rep, x: (16 + i * (240 + 12) + 40) * 2) }
            let found = ext.compactMap { $0 }
            XCTAssertEqual(found.count, 3, "\(scheme): every tile drew (\(ext))")
            XCTAssertGreaterThan(found[0].top, 0, "\(scheme): the backdrop shows above the tiles (\(ext))")
            guard found.count == 3 else { continue }
            for i in 1..<3 {
                XCTAssertEqual(found[i].top, found[0].top, accuracy: 2, "\(scheme): tile \(i + 1) top \(found[i].top) vs pictured tile \(found[0].top)")
                XCTAssertEqual(found[i].bottom, found[0].bottom, accuracy: 2, "\(scheme): tile \(i + 1) bottom \(found[i].bottom) vs pictured tile \(found[0].bottom)")
            }
            // The pictured tile is the tall one (138 pt photo + panel); a text-only tile stretched
            // to it, it didn't shrink the pictured one.
            XCTAssertGreaterThan(found[0].bottom - found[0].top, 2 * 190, "\(scheme): the pictured tile kept its photo")
        }
    }

    // The whole section (ScrollView carousel) draws nothing in an offscreen render on the Mac, so
    // the section as the cards show it is checked on iPhone (`ExploreCarouselUITests`).
    #endif
}
