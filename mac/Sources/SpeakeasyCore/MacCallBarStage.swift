import Foundation

/// SPK-734: what the Mac call bar (the floating bar and the menu bar popover's call row) shows and
/// how Esc behaves in the call view's message field. Pure, so it's tested without a window.
public enum MacCallBar {
    /// The bar's stage word: the iPhone's `CallStage.label` wording (Listening, Thinking…, Speaking,
    /// Muted, Paused), so a call reads the same on both. "Hearing you" stays on the orb's ring and
    /// reads as Listening here: the word is the bar's accessibility value and is announced when it
    /// changes, and announcing every breath between words would talk over the call.
    /// `primary` is `present(state).primary`, used for the in-between states (mic trouble, ending).
    public static func stageWord(_ s: VoiceState, phase: VoicePhase, primary: String) -> String {
        switch s.connection {
        case .connecting: return primary == "Listening" ? "Listening" : "Connecting…"
        case .paused: return "Paused"
        case .live:
            switch phase {
            case .speaking: return "Speaking"
            case .muted: return "Muted"
            case .thinking: return "Thinking…"
            case .listening, .hearing: return "Listening"
            case .off: return primary
            }
        default: return primary
        }
    }

    // MARK: The row's geometry (design §4.3, SPK-734)

    /// Every button on the bar is a 28 × 28 circle, so a slip lands on a target, not between them.
    public static let buttonSize = 28.0
    /// Between the bar's own buttons.
    public static let buttonGap = 4.0
    /// End sits this far from Mute: one slight slip must not hang up.
    public static let endClearance = 14.0
    public static let orbSize = 26.0

    /// The narrowest the row can be with `buttons` round buttons before End (Expand, Mute, Pause),
    /// End itself, the orb, a timer of `timerWidth` and at least `textWidth` for the stage word.
    public static func minimumRowWidth(buttons: Int, timerWidth: Double, textWidth: Double, spacing: Double,
                                       padding: Double) -> Double {
        let buttonsWidth = Double(buttons + 1) * buttonSize + Double(max(0, buttons - 1)) * buttonGap + endClearance
        return 2 * padding + orbSize + 2 + spacing + textWidth + spacing + timerWidth + spacing + buttonsWidth
    }

    // MARK: Esc in the call view

    public enum EscStep: Equatable, Sendable {
        /// The field has words: Esc clears them (the field keeps focus).
        case clearDraft
        /// The field is empty but focused: Esc leaves it.
        case leaveField
        /// Nothing to clear or leave: Esc collapses the call view to the bar.
        case collapse
    }

    /// Esc in the call view, in order: clear a draft, then leave the field, then collapse. The field
    /// owns Esc while it's focused (like the Home composer), so typing is never thrown away by a
    /// collapse.
    public static func escStep(draft: String, fieldFocused: Bool) -> EscStep {
        guard fieldFocused else { return .collapse }
        return draft.isEmpty ? .leaveField : .clearDraft
    }
}
