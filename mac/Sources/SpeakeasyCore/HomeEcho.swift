import Foundation

/// Only the gap between pressing Send and seeing the same entries in a Home snapshot.
public struct HomeEcho: Sendable {
    private var entries: [NowStream.Entry] = []
    public init() {}

    public mutating func begin(id: String, text: String) {
        remove(id: id)
        entries.append(.init(id: "local:" + id, kind: .message, at: Date(),
                             text: text, role: .user, clientID: id))
    }

    public mutating func remove(id: String) {
        entries.removeAll { $0.clientID == id }
    }

    public mutating func admit(id: String, response: HomeChatReply, snapshot: NowStream?) {
        if let message = response.message {
            remove(id: id)
            entries.append(message)
        }
        if let reply = response.reply { entries.append(reply) }
        reconcile(snapshot)
    }

    public mutating func reconcile(_ snapshot: NowStream?) {
        let known = snapshot?.entries ?? []
        let ids = Set(known.map(\.id))
        let clients = Set(known.compactMap(\.clientID))
        var retained = Set<String>()
        entries.removeAll { entry in
            ids.contains(entry.id) || entry.clientID.map(clients.contains) == true || !retained.insert(entry.id).inserted
        }
        entries = Array(entries.suffix(32))
    }

    public func display(over snapshot: NowStream?) -> NowStream? {
        guard !entries.isEmpty else { return snapshot }
        var stream = snapshot ?? NowStream()
        stream.entries += entries
        return stream
    }
}