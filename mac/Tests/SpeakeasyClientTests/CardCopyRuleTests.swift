import XCTest
@testable import SpeakeasyClient
@testable import SpeakeasyCore

/// SPK-677: a Copy button sits only under cards meant to be pasted (drafts, translations); every
/// other card's text stays copyable from its long-press / right-click "Copy text", and that text is
/// the card's content, not just its title.
final class CardCopyRuleTests: XCTestCase {
    private let comparison = ViewCard(kind: "comparison", data: [
        "title": "Trail shoes", "columns": ["Ridge 4", "Summit X"],
        "rows": [["label": "Weight", "values": ["9.1 oz", "10.4 oz"]],
                 ["label": "Price", "values": ["$140", "$165"]]],
        "winner": "Ridge 4",
    ])

    func testComparisonHasNoCopyButton() {
        XCTAssertFalse(CardActionBar.copies(comparison))
    }

    func testOnlyPasteKindsGetTheButton() {
        XCTAssertEqual(CardActionBar.copyKinds, ["message_draft", "draft", "translation"])
        for kind in ["chart", "list", "steps", "fact", "conversion", "math", "definition", "comparison", "nutrition"] {
            XCTAssertFalse(CardActionBar.copies(ViewCard(kind: kind, data: ["title": "Something"])), kind)
        }
        XCTAssertTrue(CardActionBar.copies(ViewCard(kind: "draft", data: ["channel": "sms", "to": "Sam", "body": "Running late"])))
        XCTAssertTrue(CardActionBar.copies(ViewCard(kind: "message_draft", data: ["subject": "Hi", "body": "Thursday works"])))
        XCTAssertTrue(CardActionBar.copies(ViewCard(kind: "translation", data: ["text": "Où est la gare ?"])))
    }

    func testEveryCardMenuOffersCopyText() {
        XCTAssertEqual(CardCopyMenu.title, "Copy text")
        XCTAssertTrue(CardCopyMenu.offers(comparison))
        XCTAssertTrue(CardCopyMenu.offers(ViewCard(kind: "draft", data: ["body": "Running late"])))
        XCTAssertFalse(CardCopyMenu.offers(ViewCard(kind: "question", data: ["question": "Which one?"])))
    }

    func testComparisonCopiesItsTableNotOnlyTheTitle() {
        XCTAssertEqual(CardText.plain(comparison),
                       "Trail shoes\n\tRidge 4\tSummit X\nWeight\t9.1 oz\t10.4 oz\nPrice\t$140\t$165\nRidge 4 comes out ahead")
    }

    func testOtherKindsCopyTheirContent() {
        XCTAssertEqual(CardText.plain(ViewCard(kind: "message_draft", data: ["subject": "Thursday", "body": "Works for me"])),
                       "Thursday\n\nWorks for me")
        XCTAssertEqual(CardText.plain(ViewCard(kind: "translation", data: ["text": "Où est la gare ?", "phonetic": "oo eh la gar"])),
                       "Où est la gare ?")
        XCTAssertEqual(CardText.plain(ViewCard(kind: "conversion", data: ["from_value": "10", "from_unit": "km", "to_value": "6.21", "to_unit": "mi"])),
                       "10 km = 6.21 mi")
        XCTAssertEqual(CardText.plain(ViewCard(kind: "math", data: ["expression": "12 × 7", "result": "84"])), "12 × 7 = 84")
        XCTAssertEqual(CardText.plain(ViewCard(kind: "definition", data: ["word": "petrichor", "part": "noun", "meanings": ["The smell after rain"]])),
                       "petrichor, noun\n1. The smell after rain")
        XCTAssertEqual(CardText.plain(ViewCard(kind: "fact", data: ["title": "Height of Mont Blanc", "value": "15,774", "unit": "ft"])),
                       "Height of Mont Blanc\n15,774 ft")
    }
}
