import Foundation
import XCTest
@testable import SpeakeasyCore

/// SPK-773: the floating pill the hold-to-record shortcut shows while recording and after.
final class VoicePillTests: XCTestCase {
    private let t0 = Date(timeIntervalSince1970: 2_000)
    private func at(_ s: TimeInterval) -> Date { t0.addingTimeInterval(s) }

    func testStartsHidden() {
        let pill = VoicePill()
        XCTAssertFalse(pill.visible)
        XCTAssertEqual(pill.phase, .hidden)
    }

    func testRecordingThenSentFadesAfterAboutASecond() {
        var pill = VoicePill()
        pill.pressed(at: t0)
        XCTAssertEqual(pill.phase, .starting(since: t0))
        XCTAssertTrue(pill.visible)
        pill.started(at: at(0.1))
        XCTAssertTrue(pill.recording)
        pill.sending(at: at(3))
        XCTAssertEqual(pill.phase, .sending(since: at(3)))
        pill.delivered(true, at: at(3.3))
        XCTAssertEqual(pill.phase, .done(.sent, until: at(3.3 + VoicePill.outcomeShown)))
        XCTAssertEqual(VoicePill.Outcome.sent.text, "Sent to Home")
        pill.tick(at: at(3.9))
        XCTAssertTrue(pill.visible, "still saying Sent")
        pill.tick(at: at(4.3))
        XCTAssertFalse(pill.visible, "faded within about a second")
    }

    func testTooShortSaysHoldToTalkAndFades() {
        var pill = VoicePill()
        pill.pressed(at: t0); pill.started(at: t0)
        pill.finish(.tooShort, at: at(0.2))
        XCTAssertEqual(pill.phase, .done(.tooShort, until: at(1.2)))
        XCTAssertFalse(VoicePill.Outcome.tooShort.ok)
        pill.tick(at: at(1.2))
        XCTAssertFalse(pill.visible)
    }

    func testCancelledHidesAtOnceWithNoLastLine() {
        var pill = VoicePill()
        pill.pressed(at: t0); pill.started(at: t0)
        pill.cancel()
        XCTAssertEqual(pill.phase, .hidden)
    }

    func testFailedDeliverySaysSoAndKeepsItOnHome() {
        var pill = VoicePill()
        pill.pressed(at: t0); pill.started(at: t0); pill.sending(at: at(2))
        pill.delivered(false, at: at(2.5))
        XCTAssertEqual(pill.phase, .done(.notSent, until: at(3.5)))
    }

    func testSlowFailureAfterThePillFadedComesBackToSaySo() {
        var pill = VoicePill()
        pill.pressed(at: t0); pill.started(at: t0); pill.sending(at: at(2))
        pill.tick(at: at(2 + VoicePill.sendingShown))
        XCTAssertFalse(pill.visible, "a send that never answers stops showing")
        pill.delivered(true, at: at(11))
        XCTAssertFalse(pill.visible, "a late success stays quiet")
        pill.delivered(false, at: at(12))
        XCTAssertEqual(pill.phase, .done(.notSent, until: at(13)))
    }

    func testLateDeliveryDoesNotReplaceANewRecording() {
        var pill = VoicePill()
        pill.pressed(at: t0); pill.started(at: at(0.1))
        pill.delivered(false, at: at(1))
        XCTAssertTrue(pill.recording)
    }

    func testRefusedPressSaysWhy() {
        var pill = VoicePill()
        pill.finish(.blocked(.onCall), at: t0)
        XCTAssertEqual(pill.phase, .done(.blocked(.onCall), until: at(1)))
        XCTAssertEqual(VoicePill.Outcome.blocked(.onCall).text, "You're on a call")
        XCTAssertEqual(VoicePill.Outcome.noMic.text, "Microphone is off")
    }

    func testCantHearAfterTwoSilentSecondsAtStart() {
        var pill = VoicePill()
        pill.pressed(at: t0); pill.started(at: t0)
        pill.level(0.02, at: at(0.5))   // room tone / muted
        XCTAssertFalse(pill.cantHear(at: at(1.9)))
        XCTAssertTrue(pill.cantHear(at: at(2)))
        pill.level(0.5, at: at(2.4))    // a voice
        XCTAssertFalse(pill.cantHear(at: at(2.5)), "the hint clears as soon as it hears you")
    }

    func testAPauseAfterTalkingIsNotABrokenMic() {
        var pill = VoicePill()
        pill.pressed(at: t0); pill.started(at: t0)
        pill.level(0.6, at: at(0.5))
        XCTAssertFalse(pill.cantHear(at: at(4)), "a thinking pause")
        XCTAssertTrue(pill.cantHear(at: at(0.5 + VoicePill.silentAfterTalking)))
    }

    func testNoHintBeforeTheMicIsOnOrAfterLettingGo() {
        var pill = VoicePill()
        pill.pressed(at: t0)
        XCTAssertFalse(pill.cantHear(at: at(5)), "still waiting on the mic")
        pill.started(at: at(5)); pill.sending(at: at(9))
        XCTAssertFalse(pill.cantHear(at: at(10)))
    }

    func testLevelsBeforeRecordingDoNotCount() {
        var pill = VoicePill()
        pill.level(0.9, at: t0)
        XCTAssertNil(pill.lastHeard)
        pill.pressed(at: t0)
        pill.level(0.9, at: t0)
        XCTAssertNil(pill.lastHeard)
    }

    func testANewPressResetsTheLastRecordingsHearing() {
        var pill = VoicePill()
        pill.pressed(at: t0); pill.started(at: t0); pill.level(0.8, at: at(1))
        pill.finish(.nothingHeard, at: at(2))
        pill.pressed(at: at(3)); pill.started(at: at(3))
        XCTAssertNil(pill.lastHeard)
        XCTAssertTrue(pill.cantHear(at: at(5)))
    }

    func testStartedOnlyAfterAPress() {
        var pill = VoicePill()
        pill.started(at: t0)
        XCTAssertFalse(pill.visible)
        pill.sending(at: t0)
        XCTAssertFalse(pill.visible)
    }
}
