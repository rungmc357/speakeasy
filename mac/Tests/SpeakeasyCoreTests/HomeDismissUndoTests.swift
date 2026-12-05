import SpeakeasyCore
import XCTest

/// The Mac's x on a Home widget dismisses exactly like the iPhone's swipe: hidden at once, a local
/// Undo window, the server told only when the window closes, a second dismissal sending the first.
final class HomeDismissUndoTests: XCTestCase {
    private struct Card: Identifiable, Equatable { let id: String }

    func testDismissHidesAtOnceAndWaits() {
        var q = HomeDismissUndo<Card>()
        XCTAssertNil(q.dismiss(Card(id: "a")))
        XCTAssertEqual(q.waiting, Card(id: "a"))
        XCTAssertEqual(q.hidden, ["a"])
    }

    func testUndoBringsItBackAndNothingIsSent() {
        var q = HomeDismissUndo<Card>()
        _ = q.dismiss(Card(id: "a"))
        XCTAssertEqual(q.undo(), Card(id: "a"))
        XCTAssertNil(q.waiting)
        XCTAssertTrue(q.hidden.isEmpty)
        // The window then closes on an undone dismissal: nothing to send.
        XCTAssertNil(q.windowClosed("a"))
        XCTAssertNil(q.undo())
    }

    func testWindowClosingSendsItAndKeepsItHiddenUntilSettled() {
        var q = HomeDismissUndo<Card>()
        _ = q.dismiss(Card(id: "a"))
        XCTAssertEqual(q.windowClosed("a"), Card(id: "a"))
        XCTAssertNil(q.waiting)
        XCTAssertEqual(q.hidden, ["a"], "Hidden until the server's next Home agrees")
        q.settled("a")
        XCTAssertTrue(q.hidden.isEmpty)
    }

    func testSecondDismissalSendsTheFirstAtOnce() {
        var q = HomeDismissUndo<Card>()
        _ = q.dismiss(Card(id: "a"))
        XCTAssertEqual(q.dismiss(Card(id: "b")), Card(id: "a"))
        XCTAssertEqual(q.waiting, Card(id: "b"))
        XCTAssertEqual(q.hidden, ["a", "b"])
        // The first window's timer firing late must not send it twice.
        XCTAssertNil(q.windowClosed("a"))
        // Undo only ever brings back the latest.
        XCTAssertEqual(q.undo(), Card(id: "b"))
        XCTAssertEqual(q.hidden, ["a"])
    }

    func testSameCardTwiceDoesNotSendItEarly() {
        var q = HomeDismissUndo<Card>()
        _ = q.dismiss(Card(id: "a"))
        XCTAssertNil(q.dismiss(Card(id: "a")))
    }

    func testWordsMatchTheIPhone() {
        XCTAssertEqual(HomeDismissUndo<Card>.movedLine, "Moved to Work")
        XCTAssertEqual(HomeDismissUndo<Card>.announcement(seconds: 5), "Moved to Work. Undo available for 5 seconds.")
        XCTAssertEqual(HomeDismissUndo<Card>.announcement(seconds: 1), "Moved to Work. Undo available for 1 second.")
    }
}
