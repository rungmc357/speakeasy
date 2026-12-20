import Foundation
import SpeakeasyCore

// Home (SPK-124): the calls behind the Now screen. Plugins with capability `now`.

extension ServerClient {
    private static func esc(_ s: String) -> String {
        s.addingPercentEncoding(withAllowedCharacters: .alphanumerics.union(CharacterSet(charactersIn: "-_.~"))) ?? s
    }

    /// `GET /voice/now?tz=`: the list, in the plugin's order, for the phone's zone.
    public func now(timeZone: TimeZone = .current) async throws -> NowHome {
        NowHome(json: try await json("/voice/now?tz=" + Self.esc(timeZone.identifier)))
    }

    /// The same reply as `now()`, undecoded: Home keeps the last good one on disk and draws it at the
    /// next launch before the first refresh answers (home-fixes-73).
    public func nowData(timeZone: TimeZone = .current) async throws -> Data {
        try await data("/voice/now?tz=" + Self.esc(timeZone.identifier))
    }

    /// The saved call, not the voice provider's (non-Hermes) session.
    public func savedCall(_ interactionID: String) async throws -> SavedCall {
        SavedCall(json: try await json("/voice/calls/" + Self.esc(interactionID)))
    }

    /// `GET /voice/now/recent`: previous tasks for Home's Recent button (plugin 0.3.46+, `home_stream`).
    public func nowRecent(timeZone: TimeZone = .current) async throws -> [NowRecentItem] {
        let reply = try await json("/voice/now/recent?tz=" + Self.esc(timeZone.identifier))
        return (reply["items"] as? [Any] ?? []).compactMap(NowRecentItem.init(json:))
    }

    /// "Later": off Home until *until*, or until it changes.
    public func nowLater(_ itemID: String, until: Date?, onChange: Bool) async throws {
        var body: [String: Any] = [:]
        if let until { body["until"] = until.timeIntervalSince1970 }
        if onChange { body["on_change"] = true }
        _ = try await post("/voice/now/\(NowItemPath.segment(itemID))/later", body)
    }

    /// Undo a Later.
    public func nowLaterUndo(_ itemID: String) async throws {
        _ = try await json("/voice/now/\(NowItemPath.segment(itemID))/later", method: "DELETE")
    }

    /// One way to answer a question card, on a call or not.
    public func nowAnswer(_ itemID: String, optionID: String? = nil, text: String? = nil) async throws {
        let body: [String: Any] = optionID.map { ["option_id": $0] } ?? ["text": text ?? ""]
        _ = try await post("/voice/now/\(NowItemPath.segment(itemID))/answer", body)
    }

    public func nowApproval(_ itemID: String, choice: String) async throws {
        _ = try await post("/voice/now/\(NowItemPath.segment(itemID))/approval", ["choice": choice])
    }

    @discardableResult
    public func nowClearSeen() async throws -> Int {
        (try await post("/voice/now/clear-seen", [:])["moved"] as? NSNumber)?.intValue ?? 0
    }

    /// Undo the last Clear (plugin 0.3.43+, capability `now_dismiss`).
    public func nowClearSeenUndo() async throws {
        _ = try await json("/voice/now/clear-seen", method: "DELETE")
    }

    /// Swipe-dismiss: the card moves to Earlier on every device (plugin 0.3.43+, `now_dismiss`).
    public func nowDismiss(_ itemID: String) async throws {
        _ = try await post("/voice/now/\(NowItemPath.segment(itemID))/dismiss", [:])
    }

    public func nowRetry(_ item: NowItem) async throws {
        guard item.nowRetry else { throw URLError(.unsupportedURL) }
        _ = try await post("/voice/now/\(NowItemPath.segment(item.id))/retry", [:])
    }

    public func nowDismissUndo(_ itemID: String) async throws {
        _ = try await json("/voice/now/\(NowItemPath.segment(itemID))/dismiss", method: "DELETE")
    }

    // MARK: b73 Home state (capability `home_stack`)

    /// `GET /voice/home/stack?tz=`: the widget stack and what waits on Work.
    public func homeStack(timeZone: TimeZone = .current) async throws -> HomeStack {
        HomeStack(json: try await json("/voice/home/stack?tz=" + Self.esc(timeZone.identifier))) ?? .empty
    }

    /// `POST /voice/home/stack/{id}/dismiss {from}`: from Home it leaves the stack and waits on Work
    /// (`on_work`); from Work it's gone for good. Idempotent.
    @discardableResult
    public func homeStackDismiss(_ stackID: String, from: HomeDismissPlace = .home) async throws -> HomeStackDismissal {
        let reply = try await post(HomeStatePath.stackDismiss(stackID), ["from": from.rawValue])
        return HomeStackDismissal(json: reply, id: stackID, from: from)
    }

    /// Dismiss a stack item wherever it came from: an older plugin's (derived) item has no stack on
    /// the server, so it uses the old swipe route for its Home card (which moves it to Earlier).
    @discardableResult
    public func homeStackDismiss(_ item: HomeStackItem, from: HomeDismissPlace = .home) async throws -> HomeStackDismissal {
        guard item.derived else { return try await homeStackDismiss(item.id, from: from) }
        if let itemID = item.itemID { try await nowDismiss(itemID) }
        return HomeStackDismissal(id: item.id, from: from, state: .gone)
    }

    /// `GET /voice/home/recommendations?tz=`.
    public func homeRecommendations(timeZone: TimeZone = .current) async throws -> HomeRecommendations {
        HomeRecommendations(json: try await json("/voice/home/recommendations?tz=" + Self.esc(timeZone.identifier))) ?? .init()
    }

    /// `POST /voice/home/recommendations/{id}/dismiss`: it never comes back. Idempotent.
    public func dismissRecommendation(_ id: String) async throws {
        _ = try await post(HomeStatePath.recommendationDismiss(id), [:])
    }

    /// Earlier: one page of conversations for the checked kinds, never repeating Home, with the menu.
    public func earlier(kinds: Set<String>, query: String = "", cursor: String? = nil) async throws -> (HistoryPage, [EarlierKind]) {
        var path = "/voice/history?exclude_now=1&kinds=" + EarlierKind.query(kinds)
        if !query.isEmpty { path += "&q=" + Self.esc(query) }
        if let cursor { path += "&cursor=" + Self.esc(cursor) }
        let reply = try await json(path)
        return (HistoryPage(json: reply), EarlierKind.parse(reply["kinds"]))
    }
}
