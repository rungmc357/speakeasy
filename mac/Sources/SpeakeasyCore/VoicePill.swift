import Foundation

// SPK-773: the small floating pill the hold-to-record shortcut shows (like Wispr Flow). While the
// keys are held it says it's recording and shows the live level and time; when they're let go it
// says what happened ("Sent to Home", or why not) for about a second and fades. The rules live here
// (pure, unit-tested); the app owns the panel and feeds it the shortcut's events and mic levels.

public struct VoicePill: Equatable, Sendable {
    /// How a hold ended, in the pill's last line.
    public enum Outcome: Equatable, Sendable {
        /// The recording reached Hermes.
        case sent
        /// Let go before it was a message (a tap).
        case tooShort
        /// Recorded, but nothing usable came out of the mic.
        case nothingHeard
        /// Recorded, but it didn't reach Hermes (Home keeps it with Retry).
        case notSent
        /// The microphone is off for Speakeasy, or it didn't start.
        case noMic
        /// The press was refused (on a call, not paired, Home busy…).
        case blocked(HoldToRecordBlocker)

        /// One short line for the pill.
        public var text: String {
            switch self {
            case .sent: return "Sent to Home"
            case .tooShort: return "Hold to talk"
            case .nothingHeard: return "Didn't catch anything"
            case .notSent: return "Didn't send. It's on Home"
            case .noMic: return "Microphone is off"
            case .blocked(let why):
                switch why {
                case .onCall: return "You're on a call"
                case .notPaired: return "Pair with your Hermes first"
                case .noVoiceMessages: return "Update the Speakeasy plugin"
                case .busy: return "Home is already recording"
                }
            }
        }

        /// Good news or not (a check vs a warning mark).
        public var ok: Bool { self == .sent }
    }

    public enum Phase: Equatable, Sendable {
        case hidden
        /// Pressed; the mic is still coming on (or macOS is asking for it).
        case starting(since: Date)
        /// The mic is on.
        case recording(since: Date)
        /// Let go; on its way to Hermes.
        case sending(since: Date)
        /// Says how it ended until `until`, then hides.
        case done(Outcome, until: Date)
    }

    /// A level at or above this is a voice (the recorder maps -50…0 dB to 0…1, so 0.2 ≈ -40 dB):
    /// room tone on a working mic stays under it, a muted or wrong input sits at about zero.
    public static let heardLevel: Float = 0.2
    /// Nothing heard since the start for this long: "Can't hear you".
    public static let silentAtStart: TimeInterval = 2
    /// After talking, a pause must be this long before the hint shows (thinking isn't a broken mic).
    public static let silentAfterTalking: TimeInterval = 6
    /// How long the last line stays before the pill fades.
    public static let outcomeShown: TimeInterval = 1.0
    /// A send that hasn't answered by then stops showing (Home shows how it ends).
    public static let sendingShown: TimeInterval = 8

    public private(set) var phase: Phase = .hidden
    /// The last time the mic heard a voice in this recording (nil = not yet).
    public private(set) var lastHeard: Date?

    public init() {}

    public var visible: Bool { phase != .hidden }
    public var recording: Bool { if case .recording = phase { return true }; return false }

    /// The shortcut went down and recording is starting.
    public mutating func pressed(at now: Date = Date()) {
        phase = .starting(since: now)
        lastHeard = nil
    }

    /// The mic came on.
    public mutating func started(at now: Date = Date()) {
        guard case .starting = phase else { return }
        phase = .recording(since: now)
    }

    /// A mic level arrived (0…1).
    public mutating func level(_ value: Float, at now: Date = Date()) {
        guard recording, value >= Self.heardLevel else { return }
        lastHeard = now
    }

    /// True while recording and the mic has been silent long enough to say so.
    public func cantHear(at now: Date = Date()) -> Bool {
        guard case .recording(let since) = phase else { return false }
        if let lastHeard { return now.timeIntervalSince(lastHeard) >= Self.silentAfterTalking }
        return now.timeIntervalSince(since) >= Self.silentAtStart
    }

    /// Let go and the recording is on its way.
    public mutating func sending(at now: Date = Date()) {
        guard visible else { return }
        phase = .sending(since: now)
    }

    /// How it ended: shows for `outcomeShown`, then `tick` hides it. A delivery answer that comes
    /// after the pill already faded (a slow send) brings it back only to say it failed.
    public mutating func finish(_ outcome: Outcome, at now: Date = Date()) {
        lastHeard = nil
        phase = .done(outcome, until: now.addingTimeInterval(Self.outcomeShown))
    }

    /// The delivery answer for a send this pill showed.
    public mutating func delivered(_ ok: Bool, at now: Date = Date()) {
        switch phase {
        case .sending: finish(ok ? .sent : .notSent, at: now)
        case .hidden: if !ok { finish(.notSent, at: now) }
        default: break
        }
    }

    /// Dropped quietly (a Globe key combination, a call took the mic): no last line.
    public mutating func cancel() {
        phase = .hidden
        lastHeard = nil
    }

    /// Time passing: the last line fades, a send that never answered stops showing.
    public mutating func tick(at now: Date = Date()) {
        switch phase {
        case .done(_, let until) where now >= until: phase = .hidden
        case .sending(let since) where now.timeIntervalSince(since) >= Self.sendingShown: phase = .hidden
        default: break
        }
    }
}

// The pill is click-through and never takes focus, so VoiceOver can't read it by moving there:
// what it says has to be announced. `Announcer` decides which lines are spoken, once each.
extension VoicePill {
    public static let cantHearText = "Can't hear you"

    /// With Reduce Motion the level is a row of still bars that light from the left: how many of
    /// `count` are lit for a level (0…1). None at silence, all for a loud voice.
    public static func litBars(_ level: Float, of count: Int) -> Int {
        guard level.isFinite, count > 0 else { return 0 }
        let v = max(0, min(1, level))
        return min(count, Int((v * Float(count)).rounded(.up)))
    }

    /// The lines VoiceOver should hear: "Can't hear you" once per silent stretch (again only after
    /// the mic heard a voice), and how a hold ended once per ending. Nothing while it records
    /// normally (the start sound already says so, and speech then would go into the recording).
    public struct Announcer: Equatable, Sendable {
        private var saidCantHear = false
        private var saidEnding: Phase?

        public init() {}

        /// The line to announce now, if any, for the pill as it is at `now`.
        public mutating func next(_ pill: VoicePill, at now: Date = Date()) -> String? {
            switch pill.phase {
            case .recording:
                saidEnding = nil
                guard pill.cantHear(at: now) else { saidCantHear = false; return nil }
                if saidCantHear { return nil }
                saidCantHear = true
                return VoicePill.cantHearText
            case .done(let outcome, _):
                saidCantHear = false
                if saidEnding == pill.phase { return nil }
                saidEnding = pill.phase
                return outcome.text
            case .starting:
                saidCantHear = false
                saidEnding = nil
                return nil
            case .hidden, .sending:
                saidCantHear = false
                return nil
            }
        }
    }
}
