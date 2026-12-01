import XCTest
import SpeakeasyCore
@testable import SpeakeasyClient

/// SPK-654: the iPhone's Home widget rules, now shared with the Mac. Invented data only.
final class HomeWidgetsTests: XCTestCase {
    private func stats(_ items: [[String: Any]]) -> ViewCard {
        ViewCard(json: ["kind": "stats", "title": "Backups", "items": items], number: 1)!
    }

    func testFindingLeadsWithOneHeroNumberAndItsShare() throws {
        let card = stats([["label": "nights finished of 7", "value": "5"], ["label": "Failed", "value": "2"],
                          ["label": "Data lost", "value": "None"]])
        XCTAssertTrue(WidgetFinding.applies(card))
        let hero = try XCTUnwrap(WidgetFinding.hero(card))
        XCTAssertEqual(hero.value, "5")
        XCTAssertEqual(try XCTUnwrap(hero.fraction), 5.0 / 7.0, accuracy: 0.0001)
        XCTAssertEqual(WidgetFinding.cells(card).map(\.value), ["2", "None"])
    }

    func testFindingNeedsANumberAndAStatsCard() {
        XCTAssertFalse(WidgetFinding.applies(stats([["label": "Empty", "value": ""]])))
        XCTAssertFalse(WidgetFinding.applies(ViewCard(json: ["kind": "list", "items": [["value": "3"]]], number: 1)))
        XCTAssertEqual(WidgetFinding.fraction(value: "81%", caption: "", total: nil), 0.81)
        XCTAssertNil(WidgetFinding.fraction(value: "12", caption: "builds", total: nil))
    }

    func testGridKeepsAtMostFourCells() {
        let card = stats((0..<8).map { ["label": "L\($0)", "value": "\($0)"] })
        XCTAssertEqual(WidgetFinding.cells(card).count, WidgetFinding.maxCells)
    }

    func testEmailPreviewSkipsAShortGreeting() {
        XCTAssertEqual(WidgetEmailBody.preview("Hi Pat,\n\nThanks for the help.\nSee you soon."), "Thanks for the help. See you soon.")
    }

    func testStackWordsAndTitleLine() {
        let src = HomeStackItem.Source(kind: .job, runID: "r1")
        XCTAssertEqual(WidgetLabel.word(HomeStackItem(id: "w:q:r1:1", kind: .decision, title: "A", source: src)), "Needs you")
        XCTAssertEqual(WidgetLabel.word(HomeStackItem(id: "w:s:r1", kind: .stopped, title: "A", source: src)), "Stopped")
        XCTAssertEqual(WidgetLabel.word(HomeStackItem(id: "w:r:r1", kind: .result, title: "A", source: src)), "Done")
        XCTAssertEqual(HomeTitleLine.title, "Home")
        XCTAssertEqual(HomeTitleLine.subtitle(profile: "Hermes", model: "Model X · Provider"), "Hermes · Model X · Provider")
        XCTAssertEqual(HomeTitleLine.subtitle(profile: "Hermes", model: nil), "Hermes")
    }
}
