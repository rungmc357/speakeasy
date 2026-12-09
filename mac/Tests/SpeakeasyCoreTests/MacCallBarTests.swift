import XCTest
@testable import SpeakeasyCore

/// SPK-734: the Mac call bar's stage word, its row geometry and Esc in the call view.
final class MacCallBarTests: XCTestCase {
    private func live(_ change: (inout VoiceState) -> Void = { _ in }) -> VoiceState {
        var s = VoiceState()
        s.now = Date()
        s.connection = .live
        s.mic = .live
        change(&s)
        return s
    }

    private func word(_ s: VoiceState, talking: Bool = false) -> String {
        MacCallBar.stageWord(s, phase: s.voicePhase(userTalking: talking), primary: present(s).primary)
    }

    /// The iPhone's CallStage words, from the call's own state.
    func testStageWordsMatchThePhone() {
        XCTAssertEqual(word(live()), "Listening")
        XCTAssertEqual(word(live(), talking: true), "Listening", "hearing you stays Listening on the bar (the orb shows it)")
        XCTAssertEqual(word(live { $0.speech = .speaking(lastDelta: Date()) }), "Speaking")
        XCTAssertEqual(word(live { $0.mic = .muted }), "Muted")
        XCTAssertEqual(word(live { $0.connection = .paused }), "Paused")
        XCTAssertEqual(word(live {
            $0.exchange = Exchange(you: "Find a table for four on Friday", assistant: "", replyStarted: false)
            $0.lastInputAt = $0.now.addingTimeInterval(-1)
        }), "Thinking…")
        XCTAssertEqual(word(live { $0.connection = .connecting }), "Connecting…")
    }

    /// Speaking wins over muted (the voice is still talking), as on the phone.
    func testSpeakingWhileMutedSaysSpeaking() {
        XCTAssertEqual(word(live { $0.mic = .muted; $0.speech = .speaking(lastDelta: Date()) }), "Speaking")
    }

    /// Mic trouble keeps the presentation's own words rather than a cheerful Listening.
    func testMicTroubleKeepsItsOwnWords() {
        XCTAssertEqual(word(live { $0.micHealth = .broken }), "Mic isn't working")
    }

    /// Thinking that never gets a reply goes back to Listening (no forever-spinning word).
    func testStaleThinkingFallsBackToListening() {
        XCTAssertEqual(word(live {
            $0.exchange = Exchange(you: "Find a table", assistant: "", replyStarted: false)
            $0.lastInputAt = $0.now.addingTimeInterval(-60)
        }), "Listening")
    }

    /// The floating bar and the popover's row both fit Expand · Mute · Pause, 14 pt, End, the orb,
    /// a timer and room for the stage word.
    func testRowFitsTheBarAndThePopover() {
        XCTAssertEqual(MacCallBar.buttonSize, 28)
        XCTAssertEqual(MacCallBar.endClearance, 14)
        let timer = 38.0   // "12:05" in caption digits, with room for "1:02:09" shrinking the caption
        let bar = MacCallBar.minimumRowWidth(buttons: 3, timerWidth: timer, textWidth: 96, spacing: 6, padding: 12)
        XCTAssertLessThanOrEqual(bar, MacNowLayout.callBarSize.width)
        let popoverRow = MacNowLayout.popoverWidth - 32
        let row = MacCallBar.minimumRowWidth(buttons: 3, timerWidth: timer, textWidth: 86, spacing: 6, padding: 10)
        XCTAssertLessThanOrEqual(row, popoverRow)
        // The old 320 pt bar left too little for the stage word once Pause joined.
        XCTAssertGreaterThan(MacCallBar.minimumRowWidth(buttons: 3, timerWidth: timer, textWidth: 90, spacing: 6, padding: 12), 320)
    }

    /// Esc in the call view: clear the words, then leave the field, then collapse.
    func testEscClearsThenLeavesThenCollapses() {
        XCTAssertEqual(MacCallBar.escStep(draft: "Draft words", fieldFocused: true), .clearDraft)
        XCTAssertEqual(MacCallBar.escStep(draft: "", fieldFocused: true), .leaveField)
        XCTAssertEqual(MacCallBar.escStep(draft: "", fieldFocused: false), .collapse)
        XCTAssertEqual(MacCallBar.escStep(draft: "Draft words", fieldFocused: false), .collapse,
                       "a draft left in an unfocused field is kept (the shared draft), and Esc collapses")
    }
}
