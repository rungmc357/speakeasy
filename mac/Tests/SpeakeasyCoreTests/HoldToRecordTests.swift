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

    // MARK: Globe key

    func testGlobeShortcutStoresAndReadsBack() {
        let g = KeyShortcut.globe
        XCTAssertTrue(g.isGlobe)
        XCTAssertEqual(g.storage, "globe")
        XCTAssertEqual(g.display, "🌐 Globe")
        for raw in ["globe", "fn", "Globe", " FN ", "🌐"] {
            guard case .success(let parsed) = KeyShortcut.parse(raw, reserved: nil) else { return XCTFail(raw) }
            XCTAssertEqual(parsed, g, raw)
        }
        XCTAssertFalse(KeyShortcut.defaultVoiceMessage.isGlobe)
        for other in [KeyShortcut.call, .defaultMute, .defaultPause, .defaultScreen, .suggestedListening, .defaultVoiceMessage] {
            XCTAssertNotEqual(g, other)
        }
        // A combination that includes fn is still a normal parse (fn isn't a modifier token there).
        if case .success = KeyShortcut.parse("fn+v", reserved: nil) { XCTFail("fn+v isn't a shortcut") }
    }

    func testGlobeHoldGivesOnePressAndOneRelease() {
        var k = GlobeKeyState()
        XCTAssertEqual(k.flagsChanged(keyCode: 0x3F, fnDown: true), .pressed)
        XCTAssertEqual(k.flagsChanged(keyCode: 0x3F, fnDown: true), nil)          // the same change from a second source
        XCTAssertEqual(k.flagsChanged(keyCode: 0x38, fnDown: true), nil)          // Shift while Globe is held
        XCTAssertEqual(k.flagsChanged(keyCode: 0x3F, fnDown: false), .released)
        XCTAssertEqual(k.flagsChanged(keyCode: 0x3F, fnDown: false), nil)
        XCTAssertEqual(k.flagsChanged(keyCode: 0xB3, fnDown: true), .pressed)     // newer keyboards' Globe code
        XCTAssertEqual(k.flagsChanged(keyCode: 0xB3, fnDown: false), .released)
    }

    func testOtherModifiersNeverPressGlobe() {
        var k = GlobeKeyState()
        XCTAssertNil(k.flagsChanged(keyCode: 0x3B, fnDown: false))   // Control
        XCTAssertNil(k.flagsChanged(keyCode: 0x3A, fnDown: true))    // Option with a stale fn flag
        XCTAssertFalse(k.down)
    }

    func testLostGlobeReleaseIsRecoveredFromTheNextModifierChange() {
        var k = GlobeKeyState()
        XCTAssertEqual(k.flagsChanged(keyCode: 0x3F, fnDown: true), .pressed)
        XCTAssertEqual(k.flagsChanged(keyCode: 0x38, fnDown: false), .released)   // fn already up
        XCTAssertFalse(k.down)
    }

    func testAKeyPressedWhileGlobeIsHeldIsACombinationOnce() {
        var k = GlobeKeyState()
        XCTAssertFalse(k.otherKeyDown())                     // typing without Globe
        _ = k.flagsChanged(keyCode: 0x3F, fnDown: true)
        XCTAssertTrue(k.otherKeyDown())                      // fn-arrow
        XCTAssertFalse(k.otherKeyDown())                     // reported once per hold
        XCTAssertEqual(k.flagsChanged(keyCode: 0x3F, fnDown: false), .released)
        _ = k.flagsChanged(keyCode: 0x3F, fnDown: true)
        XCTAssertTrue(k.otherKeyDown())                      // a new hold starts clean
    }

    func testGlobeHoldDrivesTheRecordGesture() {
        var k = GlobeKeyState()
        var hold = HoldToRecord()
        let t0 = Date(timeIntervalSinceReferenceDate: 1000)
        XCTAssertEqual(k.flagsChanged(keyCode: 0x3F, fnDown: true), .pressed)
        XCTAssertEqual(hold.press(at: t0, blocker: nil), .start)
        XCTAssertEqual(k.flagsChanged(keyCode: 0x3F, fnDown: false), .released)
        XCTAssertEqual(hold.release(at: t0.addingTimeInterval(2)), .send)
    }
}
