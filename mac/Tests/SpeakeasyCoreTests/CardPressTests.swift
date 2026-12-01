import XCTest
@testable import SpeakeasyCore

/// SPK-686: a pressed card button says where its work is, on the button.
final class CardPressTests: XCTestCase {
    func testTheServersProgressIsReadOffTheButton() {
        let json = JSONValue(any: ["id": "do_0", "label": "Start the fix", "style": "secondary", "confirm": false,
                                   "progress": ["state": "started", "label": "Working on it", "run_id": "run_9"]])
        let action = CardAction(json: json)
        XCTAssertEqual(action?.progress, CardPress(state: .started, label: "Working on it", runID: "run_9"))
        XCTAssertNil(CardAction(json: JSONValue(any: ["id": "do_0", "label": "Start the fix"]))?.progress)
        XCTAssertNil(CardPress(json: JSONValue(any: ["state": "exploded"])))
    }

    func testEachStateHasItsOwnWords() {
        XCTAssertEqual(CardPress.sending.title(for: "Start the fix"), "Sending…")
        XCTAssertEqual(CardPress(state: .sent).title(for: "Start the fix"), "Sent")
        XCTAssertEqual(CardPress(state: .started).title(for: "Start the fix"), "Fix started")
        XCTAssertEqual(CardPress(state: .started).title(for: "Rebase on main"), "Started")
        XCTAssertEqual(CardPress(state: .started).title(for: "Start fixing"), "Started")
        XCTAssertEqual(CardPress(state: .done).title(for: "Start the fix"), "Done · See result")
        XCTAssertEqual(CardPress(state: .failed, label: "Couldn't reach Hermes").title(for: "Start the fix"), "Try again")
        XCTAssertEqual(CardPress(state: .queued, label: "").line, "Queued · starts when the current step ends")
        XCTAssertEqual(CardPress(state: .started, runID: "run_9").line, "Working on it · Open")
        XCTAssertEqual(CardPress(state: .started, label: "Rebasing on main", runID: "run_9").line, "Rebasing on main · Open")
        XCTAssertEqual(CardPress(state: .started, label: "Rebasing on main").line, "Rebasing on main")
        XCTAssertEqual(CardPress(state: .sending).announcement(for: "Start the fix"), "Sending Start the fix")
        XCTAssertEqual(CardPress(state: .queued).announcement(for: "Start the fix"), "Sent. Queued · starts when the current step ends")
        XCTAssertEqual(CardPress(state: .done, runID: "r").announcement(for: "Start the fix"), "Start the fix: done. See result")
        XCTAssertEqual(CardPress(state: .failed, label: "Couldn't reach Hermes").line, "Didn't go through · Couldn't reach Hermes")
        XCTAssertNil(CardPress(state: .sent).line)
    }

    func testOnlyStartedAndDoneOpenAndOnlyAFailureSendsAgain() {
        XCTAssertTrue(CardPress(state: .started, runID: "r").opensWork)
        XCTAssertFalse(CardPress(state: .started).opensWork)
        XCTAssertTrue(CardPress(state: .failed).canRetry)
        for state: CardPress.State in [.sending, .sent, .queued] { XCTAssertTrue(CardPress(state: state).waiting) }
    }

    func testTheServerWinsOnceItHasCaughtUp() {
        let failed = CardPress(state: .failed, label: "x"), started = CardPress(state: .started, runID: "r")
        // A retry this phone made wins over the server's older failure until the card catches up…
        XCTAssertEqual(CardPress.newer(local: started, server: failed), started)
        // …and the server's further state wins over what this phone heard first.
        XCTAssertEqual(CardPress.newer(local: CardPress(state: .sent), server: started), started)
        XCTAssertEqual(CardPress.newer(local: nil, server: started), started)
        XCTAssertEqual(CardPress.newer(local: .sending, server: nil), .sending)
    }
}
