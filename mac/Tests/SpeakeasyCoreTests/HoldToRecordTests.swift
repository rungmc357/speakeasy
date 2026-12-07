import Foundation
import XCTest
@testable import SpeakeasyCore

/// SPK-764: hold the shortcut to record a voice message to Home, let go to send it.
final class HoldToRecordTests: XCTestCase {
    private let t0 = Date(timeIntervalSince1970: 1_000)

    func testHoldThenReleaseSends() {
        var hold = HoldToRecord()
        XCTAssertEqual(hold.press(at: t0, blocker: nil), .start)
        XCTAssertTrue(hold.recording)
        XCTAssertEqual(hold.release(at: t0.addingTimeInterval(3)), .send)
        XCTAssertFalse(hold.recording)
    }

    func testQuickTapIsDiscardedNotSent() {
        var hold = HoldToRecord()
        _ = hold.press(at: t0, blocker: nil)
        XCTAssertEqual(hold.release(at: t0.addingTimeInterval(0.2)), .discard)
        XCTAssertFalse(hold.recording)
    }

    func testMinimumHoldBoundarySends() {
        var hold = HoldToRecord()
        _ = hold.press(at: t0, blocker: nil)
        XCTAssertEqual(hold.release(at: t0.addingTimeInterval(HoldToRecord.minimumHold)), .send)
    }

    func testBlockedPressRecordsNothingAndReleaseIsIgnored() {
        var hold = HoldToRecord()
        XCTAssertEqual(hold.press(at: t0, blocker: .onCall), .ignore(.onCall))
        XCTAssertFalse(hold.recording)
        XCTAssertEqual(hold.release(at: t0.addingTimeInterval(5)), .ignore(nil))
    }

    func testReleaseWithoutPressDoesNothing() {
        var hold = HoldToRecord()
        XCTAssertEqual(hold.release(at: t0), .ignore(nil))
    }

    func testLostReleaseSecondPressEndsTheRecording() {
        // The key-up never arrived (secure input, sleep): the next press must not leave the mic on.
        var hold = HoldToRecord()
        _ = hold.press(at: t0, blocker: nil)
        XCTAssertEqual(hold.press(at: t0.addingTimeInterval(10), blocker: nil), .send)
        XCTAssertFalse(hold.recording)
        // …and the release that follows that press is a no-op, not a second send.
        XCTAssertEqual(hold.release(at: t0.addingTimeInterval(10.3)), .ignore(nil))
    }

    func testOwnRecordingEndsEvenWhenNowBlocked() {
        // A press while our recording runs always ends it, whatever the blocker says (it would say busy).
        var hold = HoldToRecord()
        _ = hold.press(at: t0, blocker: nil)
        XCTAssertEqual(hold.press(at: t0.addingTimeInterval(2), blocker: .busy), .send)
    }

    func testResetForgetsTheRecording() {
        var hold = HoldToRecord()
        _ = hold.press(at: t0, blocker: nil)
        hold.reset()
        XCTAssertFalse(hold.recording)
        XCTAssertEqual(hold.release(at: t0.addingTimeInterval(2)), .ignore(nil))
    }

    func testBlockerOrder() {
        XCTAssertNil(HoldToRecordBlocker.check(paired: true, voiceMessages: true, onCall: false, busy: false))
        XCTAssertEqual(HoldToRecordBlocker.check(paired: false, voiceMessages: true, onCall: true, busy: true), .notPaired)
        XCTAssertEqual(HoldToRecordBlocker.check(paired: true, voiceMessages: false, onCall: true, busy: true), .onCall)
        XCTAssertEqual(HoldToRecordBlocker.check(paired: true, voiceMessages: false, onCall: false, busy: true), .noVoiceMessages)
        XCTAssertEqual(HoldToRecordBlocker.check(paired: true, voiceMessages: true, onCall: false, busy: true), .busy)
        for blocker in [HoldToRecordBlocker.notPaired, .noVoiceMessages, .onCall, .busy] {
            XCTAssertFalse(blocker.text.isEmpty)
        }
    }

    func testDefaultShortcutIsControlOptionVAndClashesWithNoOtherDefault() {
        let v = KeyShortcut.defaultVoiceMessage
        XCTAssertEqual(v.display, "⌃⌥V")
        XCTAssertEqual(v.keyCode, 0x09)   // kVK_ANSI_V
        for other in [KeyShortcut.call, .defaultMute, .defaultPause, .defaultScreen, .suggestedListening] {
            XCTAssertNotEqual(v, other)
        }
        // Stored and read back the way Settings does.
        guard case .success(let parsed) = KeyShortcut.parse(v.storage, reserved: nil) else { return XCTFail("parse") }
        XCTAssertEqual(parsed, v)
        guard case .success(let recorded) = KeyShortcut.recorded(keyCode: 0x09, modifiers: KeyShortcut.control | KeyShortcut.option) else {
            return XCTFail("recorded")
        }
        XCTAssertEqual(recorded, v)
    }
}
