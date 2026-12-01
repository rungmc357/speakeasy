import Foundation

/// SPK-675 (Mac matches the iPhone's SPK-648): card → panel → thread. A click anywhere on a Home
/// card opens its panel, which holds the job's whole answer; the panel's handle opens the
/// conversation at the top of the latest reply. The rules both steps share, kept pure for tests.
public enum CardPanelRules {
    /// What the panel shows as the answer: the run's written answer, else the card's own line when it
    /// says more than the headline already does. Nil when it would only repeat the card.
    public static func shownAnswer(full: String?, line: String, title: String) -> String? {
        let clean = { (s: String) in s.trimmingCharacters(in: .whitespacesAndNewlines) }
        if let full = full.map(clean), !full.isEmpty { return full }
        let l = clean(line)
        return l.isEmpty || l == clean(title) ? nil : l
    }
}

/// Where an opened conversation lands: the first message of the latest reply (its consecutive
/// messages after your last one). Nil when your own message is the newest or no reply exists yet:
/// the page then keeps its end.
public enum ThreadLanding {
    public enum Speaker: Equatable, Sendable { case user, assistant, other }

    public static func reply(_ messages: [(id: String, speaker: Speaker)]) -> String? {
        guard let last = messages.lastIndex(where: { $0.speaker == .assistant }) else { return nil }
        if messages[last...].contains(where: { $0.speaker == .user }) { return nil }
        var first = last
        // Back over the reply's earlier messages (notes and work folded between them are part of it).
        var i = last - 1
        while i >= 0, messages[i].speaker != .user {
            if messages[i].speaker == .assistant { first = i }
            i -= 1
        }
        return messages[first].id
    }
}
