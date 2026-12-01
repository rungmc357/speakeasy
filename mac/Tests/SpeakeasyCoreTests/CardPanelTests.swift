import XCTest
@testable import SpeakeasyCore

/// SPK-675: card → panel → thread on the Mac (the iPhone's SPK-648 rules).
final class CardPanelTests: XCTestCase {
    func testPanelShowsTheWholeWrittenAnswer() {
        let full = "Here is the whole answer.\n\nPoint 1: the shop on Elm Street opens at 7 AM."
        XCTAssertEqual(CardPanelRules.shownAnswer(full: full, line: "", title: "Coffee near the office"), full)
        XCTAssertEqual(CardPanelRules.shownAnswer(full: "  \(full)\n", line: "Short", title: "T"), full)
    }

    func testPanelFallsBackToTheCardLineOnlyWhenItSaysMore() {
        XCTAssertEqual(CardPanelRules.shownAnswer(full: nil, line: "Sunny Saturday, 72°F.", title: "Weekend weather"),
                       "Sunny Saturday, 72°F.")
        XCTAssertNil(CardPanelRules.shownAnswer(full: nil, line: "Weekend weather", title: "Weekend weather"))
        XCTAssertNil(CardPanelRules.shownAnswer(full: "   ", line: "", title: "Weekend weather"))
    }

    func testThreadLandsOnTheFirstMessageOfTheLatestReply() {
        let thread: [(id: String, speaker: ThreadLanding.Speaker)] = [
            ("m1", .user), ("m2", .assistant), ("m3", .user), ("m4", .assistant), ("n1", .other), ("m5", .assistant),
        ]
        XCTAssertEqual(ThreadLanding.reply(thread), "m4")
    }

    func testThreadKeepsItsEndWhenYourMessageIsNewest() {
        XCTAssertNil(ThreadLanding.reply([("m1", .user), ("m2", .assistant), ("m3", .user)]))
        XCTAssertNil(ThreadLanding.reply([("m1", .user)]))
        XCTAssertNil(ThreadLanding.reply([]))
    }

    func testAReplyWithNoQuestionBeforeItLandsOnItsFirstMessage() {
        XCTAssertEqual(ThreadLanding.reply([("n1", .other), ("m1", .assistant), ("m2", .assistant)]), "m1")
    }
}
