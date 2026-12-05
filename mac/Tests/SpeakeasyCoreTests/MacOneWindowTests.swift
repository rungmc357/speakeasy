import CoreGraphics
import XCTest
@testable import SpeakeasyCore

/// SPK-750: one window that is the call bar, the call view and the app, in place.
final class MacOneWindowTests: XCTestCase {
    typealias M = MacOneWindow
    let screen = CGRect(x: 0, y: 0, width: 1512, height: 944)   // a laptop's visible frame

    func testOnlyTheBarFloats() {
        XCTAssertTrue(M.Mode.bar.floats)
        XCTAssertFalse(M.Mode.call.floats)
        XCTAssertFalse(M.Mode.app.floats)
        XCTAssertFalse(M.Mode.bar.titled)
        XCTAssertTrue(M.Mode.call.titled && M.Mode.app.titled)
    }

    func testExpandStepsUpAndCollapseGoesStraightToTheBar() {
        XCTAssertEqual(M.expanded(from: .bar), .call)
        XCTAssertEqual(M.expanded(from: .call), .app)
        XCTAssertEqual(M.expanded(from: .app), .app)
        XCTAssertEqual(M.collapsed(from: .app, callOpen: true), .bar)
        XCTAssertEqual(M.collapsed(from: .call, callOpen: true), .bar)
        // No call: nothing to collapse into; the app stays.
        XCTAssertEqual(M.collapsed(from: .app, callOpen: false), .app)
    }

    /// A call started from the app keeps the same window; with nothing on screen it's the bar.
    func testCallOpensInTheWindowThatIsThere() {
        XCTAssertEqual(M.onCallOpened(mode: .app, windowOnScreen: true), .app)
        XCTAssertEqual(M.onCallOpened(mode: nil, windowOnScreen: false), .bar)
        XCTAssertEqual(M.onCallOpened(mode: .app, windowOnScreen: false), .bar)   // minimised or closed
    }

    func testHangingUpClosesOnlyTheCallSizes() {
        XCTAssertNil(M.onCallEnded(mode: .bar))
        XCTAssertNil(M.onCallEnded(mode: .call))
        XCTAssertEqual(M.onCallEnded(mode: .app), .app)
    }

    /// Closing the window during a call never ends it: the call carries on as the bar.
    func testClosingDuringACallLeavesTheBar() {
        XCTAssertEqual(M.onClose(mode: .app, callOpen: true), .bar)
        XCTAssertEqual(M.onClose(mode: .call, callOpen: true), .bar)
        XCTAssertNil(M.onClose(mode: .app, callOpen: false))
    }

    /// Expanding grows out of the bar: same top edge, same centre, on the same screen.
    func testGrowingKeepsTheBarsTopAndCentre() {
        let bar = M.barFrame(topLeft: CGPoint(x: 600, y: 900), screens: [screen], fallback: screen)
        XCTAssertEqual(bar, CGRect(x: 600, y: 844, width: 320, height: 56))
        let call = M.grown(from: bar, to: M.callSize, within: screen)
        XCTAssertEqual(call.maxY, bar.maxY)
        XCTAssertEqual(call.midX, bar.midX)
        XCTAssertEqual(call.size, M.callSize)
        // Call view → app: again from the same top and centre, clamped onto the screen.
        let app = M.grown(from: call, to: M.appSize, within: screen)
        XCTAssertEqual(app.maxY, bar.maxY)
        XCTAssertEqual(app.midX, bar.midX)
        XCTAssertTrue(screen.contains(app))
    }

    func testGrowingNearAnEdgeStaysOnThatScreen() {
        let bar = M.barFrame(topLeft: CGPoint(x: 1180, y: 120), screens: [screen], fallback: screen)
        let app = M.grown(from: bar, to: M.appSize, within: screen)
        XCTAssertTrue(screen.contains(app), "\(app)")
        XCTAssertEqual(app.maxX, screen.maxX)        // slid left, not off the right edge
        XCTAssertEqual(app.minY, screen.minY)        // pushed up, not under the Dock
        // A second display to the right: the window opens on the bar's display, not across both.
        let right = CGRect(x: 1512, y: 0, width: 1920, height: 1050)
        let barOnRight = M.barFrame(topLeft: CGPoint(x: 2400, y: 1040), screens: [screen, right], fallback: screen)
        XCTAssertTrue(right.contains(barOnRight))
        XCTAssertTrue(right.contains(M.grown(from: barOnRight, to: M.appSize, within: right)))
    }

    /// Collapsing goes back to the bar's own spot, whatever the big window did meanwhile.
    func testCollapseReturnsToTheBarsLastSpot() {
        let spot = CGPoint(x: 333, y: 701)
        let first = M.barFrame(topLeft: spot, screens: [screen], fallback: screen)
        let again = M.barFrame(topLeft: spot, screens: [screen], fallback: screen)
        XCTAssertEqual(first, again)
        // Never placed: top-centre under the menu bar.
        let fresh = M.barFrame(topLeft: nil, screens: [screen], fallback: screen)
        XCTAssertEqual(fresh.midX, screen.midX)
        XCTAssertEqual(fresh.maxY, screen.maxY - 8)
        // A spot left on a display that's gone: back onto one that's there.
        let lost = M.barFrame(topLeft: CGPoint(x: 4000, y: 300), screens: [screen], fallback: screen)
        XCTAssertTrue(screen.contains(lost))
    }

    func testSizesAreRememberedPerModeButNeverUnderTheMinimum() {
        XCTAssertEqual(M.size(nil, for: .call), M.callSize)
        XCTAssertEqual(M.size(CGSize(width: 500, height: 800), for: .call), CGSize(width: 500, height: 800))
        XCTAssertEqual(M.size(CGSize(width: 200, height: 200), for: .call), M.minimum(.call))
        XCTAssertEqual(M.size(CGSize(width: 1300, height: 820), for: .app), CGSize(width: 1300, height: 820))
        XCTAssertEqual(M.size(CGSize(width: 620, height: 400), for: .app), CGSize(width: 760, height: 480))
        XCTAssertEqual(M.size(CGSize(width: 900, height: 900), for: .bar), M.barSize)
    }

    /// Relaunch: the app comes back where it was (an older build's saved frame counts too).
    func testAppFrameRestoresOnRelaunch() {
        let old = M.parseSavedFrame("212 118 1100 760 0 0 1512 944 ")
        XCTAssertEqual(old, CGRect(x: 212, y: 118, width: 1100, height: 760))
        XCTAssertEqual(M.restoredAppFrame(old, screens: [screen], fallback: screen), old)
        XCTAssertNil(M.parseSavedFrame("garbage"))
        // Saved on a display that's no longer attached: centred on this one.
        let gone = M.restoredAppFrame(CGRect(x: 5000, y: 0, width: 1000, height: 700), screens: [screen], fallback: screen)
        XCTAssertTrue(screen.contains(gone))
        XCTAssertEqual(gone.midX, screen.midX)
    }

    func testMorphStartsAndEndsExactly() {
        let a = CGRect(x: 600, y: 844, width: 320, height: 56), b = CGRect(x: 260, y: 200, width: 1000, height: 700)
        XCTAssertEqual(M.interpolate(a, b, 0), a)
        XCTAssertEqual(M.interpolate(a, b, 1), b)
        let mid = M.interpolate(a, b, 0.5)
        XCTAssertTrue(mid.width > a.width && mid.width < b.width)
    }
}
