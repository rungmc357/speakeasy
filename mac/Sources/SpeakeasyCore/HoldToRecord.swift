import Foundation

// SPK-764: a global shortcut for voice messages to Home, walkie-talkie style. Hold the keys and
// Speakeasy records; let go and the recording goes to Home. The rules live here (pure, unit-tested);
// the app delegate owns the hot key and the Home composer does the recording and sending.

/// Why a press of the hold-to-record shortcut can't record right now (nil = it can).
public enum HoldToRecordBlocker: Equatable, Sendable {
    /// Not paired with a Hermes yet.
    case notPaired
    /// This Hermes has no Home, or doesn't take voice messages there.
    case noVoiceMessages
    /// A call is open: the call owns the microphone (its own mute shortcut is the push-to-talk there).
    case onCall
    /// Home's composer is already recording (its mic button) or still sending the last message.
    case busy

    /// One plain line for the menu's tooltip / a notice.
    public var text: String {
        switch self {
        case .notPaired: return "Pair Speakeasy with your Hermes first."
        case .noVoiceMessages: return "Your Hermes doesn't take voice messages on Home yet. Update the Speakeasy plugin."
        case .onCall: return "You're on a call: talk to it, or use the mute shortcut."
        case .busy: return "Home is already recording or sending a voice message."
        }
    }

    public static func check(paired: Bool, voiceMessages: Bool, onCall: Bool, busy: Bool) -> HoldToRecordBlocker? {
        if !paired { return .notPaired }
        if onCall { return .onCall }
        if !voiceMessages { return .noVoiceMessages }
        if busy { return .busy }
        return nil
    }
}

/// The press/release gesture. Only a recording this shortcut started is ever stopped by it, so the
/// shortcut never sends something you started with Home's mic button.
public struct HoldToRecord: Equatable, Sendable {
    public enum Action: Equatable, Sendable {
        /// Start recording.
        case start
        /// Stop and send to Home.
        case send
        /// Stop and throw away (a tap too short to be a message).
        case discard
        /// Nothing to do (with the reason when a press was refused).
        case ignore(HoldToRecordBlocker?)
    }

    /// Shorter than this is a tap, not a message (Home's composer already refuses clips under 0.4 s).
    public static let minimumHold: TimeInterval = 0.4

    /// When this shortcut's recording started (nil = it isn't recording).
    public private(set) var since: Date?

    public init() {}

    public var recording: Bool { since != nil }

    /// Key down. A press while our own recording is still going means the release got lost (secure
    /// input, a sleeping Mac): treat it as the release so the mic never stays on.
    public mutating func press(at now: Date = Date(), blocker: HoldToRecordBlocker?) -> Action {
        if since != nil { return release(at: now) }
        if let blocker { return .ignore(blocker) }
        since = now
        return .start
    }

    /// Key up.
    public mutating func release(at now: Date = Date()) -> Action {
        guard let started = since else { return .ignore(nil) }
        since = nil
        return now.timeIntervalSince(started) + 0.000_1 < Self.minimumHold ? .discard : .send   // dates aren't exact
    }

    /// The recording ended some other way (a call started, the mic failed, the app quit): forget it.
    public mutating func reset() { since = nil }
}
