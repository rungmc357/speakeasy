import Foundation

/// Dismissing a Home widget: the iPhone's swipe-left and the Mac's x (and its right-click Dismiss)
/// do the same thing. The card hides at once with a local Undo; there is no un-dismiss route, so the
/// server hears (`POST /voice/home/stack/{id}/dismiss {from: home}`, the item then waits on Work)
/// only when the Undo window closes. A second dismissal sends the first at once. Pure, so the rules
/// are tested without a view or a server.
public struct HomeDismissUndo<Item: Identifiable & Equatable>: Equatable where Item.ID == String {
    /// The dismissal still inside its Undo window.
    public private(set) var waiting: Item?
    /// Every dismissed id not yet confirmed gone by the server: hidden from the stack.
    public private(set) var hidden: Set<String> = []

    public init() {}

    /// Hide `item` and open its Undo window. Returns the earlier waiting dismissal, which must be
    /// sent now (its window is cut short), or nil.
    public mutating func dismiss(_ item: Item) -> Item? {
        let earlier = waiting.flatMap { $0.id == item.id ? nil : $0 }
        hidden.insert(item.id)
        waiting = item
        return earlier
    }

    /// Undo the waiting dismissal: it shows again and the server never hears. Returns it, or nil.
    @discardableResult
    public mutating func undo() -> Item? {
        guard let item = waiting else { return nil }
        waiting = nil
        hidden.remove(item.id)
        return item
    }

    /// `id`'s Undo window closed: returns the item to send now, or nil when it was undone or cut
    /// short by a later dismissal (already sent).
    public mutating func windowClosed(_ id: String) -> Item? {
        guard let item = waiting, item.id == id else { return nil }
        waiting = nil
        return item
    }

    /// The server took it (and Home's next fetch no longer carries it), or it failed: either way
    /// the local hide ends. On failure the card comes back.
    public mutating func settled(_ id: String) {
        hidden.remove(id)
    }

    /// The line under the stack while the window is open (the iPhone's words).
    public static var movedLine: String { "Moved to Work" }

    /// What VoiceOver hears when the window opens (the dismissal is silent otherwise).
    public static func announcement(seconds: Double) -> String {
        let n = max(1, Int(seconds.rounded()))
        return "Moved to Work. Undo available for \(n) second\(n == 1 ? "" : "s")."
    }
}
