import Foundation

// The Mac history window's pure state, built on the shared history models (SessionHistory.swift,
// VoiceMessage.swift): the sidebar list (paging, search, source filter, groups), who the composer
// sends to, messages on their way, and a session's thread as drawn (tool calls folded under the
// answer they led to; approvals, questions and helpers pulled out of its jobs).

// MARK: - The list

/// One `GET /voice/history` request, tagged with the list state it was asked for.
public struct HistoryQuery: Equatable, Sendable {
    public var cursor: String?
    public var q: String
    public var source: String?
    public var limit: Int
    /// A reply for an older generation (an older search or filter) is dropped.
    public var generation: Int
    /// Only archived conversations (the Archived filter).
    public var archived = false
    /// Which automated work to list (board workers, scheduled jobs, helpers): the filter menu.
    public var shown = HistoryShown.standard

    public init(cursor: String? = nil, q: String = "", source: String? = nil, limit: Int = HistoryList.pageSize, generation: Int = 0) {
        self.cursor = cursor; self.q = q; self.source = source; self.limit = limit; self.generation = generation
    }

    public var path: String {
        HistoryPage.path(query: q, source: source, cursor: cursor, limit: limit, archived: archived, shown: shown)
    }
}

/// The sidebar list: sessions loaded so far, the cursor, the search and the filter. Changing the
/// search or the filter starts over (a new generation), so a slow reply never overwrites a newer search.
public struct HistoryList: Equatable, Sendable {
    public static let pageSize = 40
    public private(set) var sessions: [HistorySession] = []
    public private(set) var nextCursor: String?
    public private(set) var reachedEnd = false
    public private(set) var loading = false
    public private(set) var error: String?
    public private(set) var query = ""
    public private(set) var source: String?
    public private(set) var filters: [HistoryFilter] = []
    /// The server's `sources` facet (nil from older plugins).
    public private(set) var sources: [HistorySourceCount]?
    /// Older plugins: the filter ids of every row loaded so far (any search or filter).
    public private(set) var seenSources: Set<String> = []
    public private(set) var generation = 0
    /// Showing archived conversations (with Unarchive) instead of the live list.
    public private(set) var archived = false
    /// Which automated work is listed (the filter menu, remembered per device by the app).
    public private(set) var shown = HistoryShown.standard
    /// The server's automated-work facet (nil from plugins before 0.3.37: no menu).
    public private(set) var automated: HistoryAutomated?

    public init(shown: HistoryShown = .standard) { self.shown = shown }

    /// Turn one kind on or off in the filter menu: starts over. Nil when nothing changed.
    public mutating func setShown(_ kind: String, _ on: Bool) -> HistoryQuery? {
        var next = shown
        next[kind] = on
        return setShown(next)
    }
    public mutating func setShown(_ next: HistoryShown) -> HistoryQuery? {
        guard next != shown else { return nil }
        shown = next
        // A source filter on a kind just turned off would list nothing new: back to everything.
        if let source, next.hides(filter: source) { self.source = nil }
        return reset()
    }
    /// The filter menu's rows (kinds with sessions, or not at their standard setting).
    public var automatedMenu: [HistoryAutomated.Kind] { archived ? [] : HistoryAutomation.menu(automated, shown: shown) }
    /// Offer the filter icon: the server can filter them and there's something in the menu.
    public var offersAutomatedMenu: Bool { !automatedMenu.isEmpty }

    public mutating func setArchived(_ on: Bool) -> HistoryQuery? {
        guard on != archived else { return nil }
        archived = on
        return reset()
    }

    /// Pinned rows first (as the server lists them), then the rest in their day groups.
    public var pinned: [HistorySession] { archived ? [] : sessions.filter { $0.pinned && !$0.archived } }

    /// Change one row in place (rename, pin, read), at once, before the server confirms.
    public mutating func update(_ id: String, _ change: (inout HistorySession) -> Void) {
        guard let i = sessions.firstIndex(where: { $0.id == id }) else { return }
        change(&sessions[i])
        if sessions[i].pinned {   // a new pin goes to the top of the Pinned section
            let row = sessions.remove(at: i)
            sessions.insert(row, at: 0)
        }
    }

    /// Take a row out (archived, or unarchived from the Archived list); returns it and where it was, for Undo.
    @discardableResult
    public mutating func remove(_ id: String) -> (HistorySession, Int)? {
        guard let i = sessions.firstIndex(where: { $0.id == id }) else { return nil }
        return (sessions.remove(at: i), i)
    }

    public mutating func restore(_ row: HistorySession, at index: Int) {
        guard !sessions.contains(where: { $0.id == row.id }) else { return }
        sessions.insert(row, at: min(index, sessions.count))
    }

    /// The trimmed search, empty for none.
    public var activeQuery: String { String(query.trimmingCharacters(in: .whitespacesAndNewlines).prefix(200)) }
    public var isFiltered: Bool { !activeQuery.isEmpty || source != nil }
    public var canLoadMore: Bool { !reachedEnd && !loading && error == nil }

    /// Type into the search: starts over. Nil when the effective search didn't change.
    public mutating func setQuery(_ text: String) -> HistoryQuery? {
        let before = activeQuery
        query = text
        return activeQuery == before ? nil : reset()
    }

    public mutating func setSource(_ id: String?) -> HistoryQuery? {
        guard id != source else { return nil }
        source = id
        return reset()
    }

    /// Start over (refresh, a new search or filter).
    public mutating func reset() -> HistoryQuery {
        generation += 1
        sessions = []; nextCursor = nil; reachedEnd = false; error = nil; loading = false
        return begin()!
    }

    /// The next page, or nil while one loads, after an error, or at the end.
    public mutating func loadMore() -> HistoryQuery? { canLoadMore ? begin() : nil }

    public mutating func retry() -> HistoryQuery? {
        error = nil
        return begin()
    }

    private mutating func begin() -> HistoryQuery? {
        guard !loading, !reachedEnd else { return nil }
        loading = true
        var q = HistoryQuery(cursor: nextCursor, q: activeQuery, source: source, limit: Self.pageSize, generation: generation)
        q.archived = archived
        q.shown = shown
        return q
    }

    /// A page arrived: sessions already shown are updated in place, never repeated; no cursor ends
    /// the list. False when it was for an older search and was dropped.
    @discardableResult
    public mutating func apply(_ page: HistoryPage, for request: HistoryQuery) -> Bool {
        guard request.generation == generation else { return false }
        loading = false; error = nil
        // Never `uniqueKeysWithValues`: a row listed twice (a page that repeats a session) would trap.
        var index = Dictionary(sessions.enumerated().map { ($1.id, $0) }, uniquingKeysWith: { first, _ in first })
        for s in page.sessions {
            if let i = index[s.id] { sessions[i] = s } else { index[s.id] = sessions.count; sessions.append(s) }
        }
        nextCursor = page.nextCursor
        reachedEnd = page.nextCursor == nil || page.sessions.isEmpty
        if !page.filters.isEmpty { filters = page.filters }
        if let facet = page.sources { sources = facet }
        if let facet = page.automated { automated = facet }
        seenSources.formUnion(HistorySources.seen(in: page.sessions))
        return true
    }

    /// A fresh first page while rows are showing (the live feed): the first page's rows replace what
    /// they cover, in the server's order, and rows from later pages stay below. Archived/vanished rows
    /// inside the first page's span drop out.
    public mutating func merge(_ page: HistoryPage, for request: HistoryQuery) {
        guard request.generation == generation, request.cursor == nil else { return }
        let fresh = Set(page.sessions.map(\.id))
        let covered = sessions.prefix(max(page.sessions.count, 0))
        let rest = sessions.dropFirst(covered.count).filter { !fresh.contains($0.id) }
        var seen = Set<String>()
        sessions = (page.sessions + rest).filter { seen.insert($0.id).inserted }   // each session once
        if let facet = page.sources { sources = facet }
        if let facet = page.automated { automated = facet }
    }

    @discardableResult
    public mutating func fail(_ message: String, for request: HistoryQuery) -> Bool {
        guard request.generation == generation else { return false }
        loading = false; error = message
        return true
    }

    /// A session just changed (a message sent, a new chat): to the top.
    public mutating func upsert(_ session: HistorySession) {
        sessions.removeAll { $0.id == session.id }
        sessions.insert(session, at: 0)
    }

    public func grouped(now: Date, calendar: Calendar = .current, pins: Bool = true) -> [(HistoryGroup, [HistorySession])] {
        // `pins: false` (SPK-124: Home has no pins): a pinned session sorts with the rest by time.
        HistoryGroup.grouped(archived ? sessions : sessions.filter { !(pins && $0.pinned) && !$0.archived }, now: now, calendar: calendar)
    }

    /// A search's archived matches (the server includes them when searching): listed below the rest,
    /// under "Archived". None outside a search, and none in the Archived filter (everything is).
    public var archivedMatches: [HistorySession] { archived ? [] : sessions.filter(\.archived) }

    /// The filter's choices: what the server listed, else the usual ones.
    public var filterChoices: [HistoryFilter] { filters.isEmpty ? Self.defaultFilters : filters }
    /// The filters to offer: only sources the person has sessions from (`HistorySources.shown`).
    public var shownFilters: [HistoryFilter] {
        HistorySources.shown(choices: filterChoices, sources: sources, seen: seenSources, selected: source)
    }
    /// Show the source picker at all (two or more sources, or a filter on).
    public var showsSourcePicker: Bool { HistorySources.showsPicker(shownFilters, selected: source) }
    public static let defaultFilters: [HistoryFilter] = [
        HistoryFilter(id: "speakeasy", label: "Speakeasy"), HistoryFilter(id: "discord", label: "Discord"),
        HistoryFilter(id: "telegram", label: "Telegram"), HistoryFilter(id: "slack", label: "Slack"),
        HistoryFilter(id: "terminal", label: "Terminal"), HistoryFilter(id: "desktop", label: "Desktop"),
        HistoryFilter(id: "scheduled", label: "Scheduled"), HistoryFilter(id: "kanban", label: "Kanban"),
        HistoryFilter(id: "helpers", label: "Helpers"),
    ]

    /// The SF Symbol for where a session came from.
    public static func symbol(for source: String?) -> String {
        switch source?.lowercased() ?? "" {
        case "speakeasy", "voice": return "waveform"
        // SPK-642: the platform's own mark, as on the phone (Discord-style channels "#", Telegram's plane).
        case "discord", "slack", "matrix": return "number"
        case "telegram", "whatsapp", "signal": return "paperplane"
        case "cli", "terminal": return "terminal"
        case "cron", "scheduled": return "clock.arrow.circlepath"
        case "kanban": return "rectangle.split.3x1"   // Board's symbol, as on the phone
        case "subagent", "helpers": return "person.2"
        case "email": return "envelope"
        case "gui", "desktop": return "macwindow"
        default: return "circle.grid.2x2"
        }
    }
}

// MARK: - Who the composer sends to

/// A session page sends to that session by id (`POST /voice/history/{id}/message`); only New chat
/// starts something new (`POST /voice/work`). Neither goes through the voice's router.
public enum HistoryTarget: Equatable, Sendable {
    case session(String)
    case newChat

    public enum Outgoing: Equatable, Sendable {
        case message(HistoryMessageRequest)
        case newChat(text: String, clientID: String)
    }

    /// What Send does with these words; nil when there's nothing to send. `attachments` (staged ids)
    /// ride on a session message; a New chat's caller passes the same ids to `startJob` (with any,
    /// the words may be empty).
    public func outgoing(_ text: String, source: HistoryMessageRequest.Source,
                         clientID: String = UUID().uuidString, attachments: [String] = [],
                         answers: String? = nil) -> Outgoing? {
        switch self {
        case .session(let id):
            return HistoryMessageRequest(sessionID: id, text: text, source: source, clientID: clientID,
                                         attachments: attachments, answers: answers).map(Outgoing.message)
        case .newChat:
            if let clean = TaskMessageRequest.clean(text) { return .newChat(text: clean, clientID: clientID) }
            return attachments.isEmpty ? nil : .newChat(text: "", clientID: clientID)
        }
    }

    public var sessionID: String? { if case .session(let id) = self { return id }; return nil }
}

// MARK: - A session's thread, as drawn

public struct HistoryThreadMessage: Equatable, Sendable, Identifiable {
    public enum Role: Equatable, Sendable { case user, assistant, note }
    /// `pending`: the server took it, no turn has read it yet (not "Sent"; SPK-80).
    public enum Delivery: Equatable, Sendable { case sending, pending, sent, failed(String) }
    public var id: String
    public var role: Role
    public var text: String
    public var at: Date?
    public var voice: Bool
    /// The tool calls behind this answer (assistant), oldest first.
    public var tools: [JobActivityItem]
    /// The request came from a call: what was said on it.
    public var call: [HistoryCallLine]? = nil
    /// A message this app sent that's still on its way (or failed).
    public var delivery: Delivery?
    /// Set on a local message: retry with the same client id.
    public var clientID: String?
    /// `note`: a board worker's card, drawn as a compact header (the instructions folded away).
    public var card: HistoryWorkerTask? = nil
    /// A voice note: its clip on this device (play it from `VoiceClipStore`) and its length. Its
    /// `text` is what Hermes heard ("" while sending, or when it couldn't write it down).
    public var voiceClip: String? = nil
    public var voiceDuration: TimeInterval? = nil
    /// A voice note is drawn as one (play, waveform, length, the words under it).
    public var isVoiceNote: Bool { voice && (voiceClip != nil || voiceDuration != nil || text.isEmpty) }
    /// `assistant`: the pictures and files this answer handed over (SPK-214), drawn under it.
    public var files: [AgentFile] = []
    public var attribution: ReplyAttribution? = nil
    public var showsModel: Bool = false
    public var automaticEvent: HistoryAutomaticEvent? = nil

    public init(id: String, role: Role, text: String, at: Date? = nil, voice: Bool = false, tools: [JobActivityItem] = [],
                delivery: Delivery? = nil, clientID: String? = nil, call: [HistoryCallLine]? = nil) {
        self.id = id; self.role = role; self.text = text; self.at = at; self.voice = voice; self.tools = tools
        self.delivery = delivery; self.clientID = clientID; self.call = call
    }
}

/// Something the session waits on: one of its Speakeasy tasks' approvals or questions.
public struct HistoryWaiting: Equatable, Sendable, Identifiable {
    public enum Kind: Equatable, Sendable { case approval, question }
    public var id: String
    public var kind: Kind
    public var text: String
    public var command: String?
    /// Buttons (never "always"): an approval's choices; a question's "yes"/"no" or its options.
    public var choices: [String]
    /// Set: a task's approval, answered with `POST …/approval` (`run_id`, `choice`).
    /// Neither: a task's question, answered by a message to the session (the server hands it to the
    /// waiting task as the answer).
    public var runID: String?
    /// A task's question: the task that asked (its buttons and "Reply…" answer that task, ✕ dismisses it).
    public var questionRunID: String?
    /// A task's question read as a decision brief (context, why, affects, option details, the
    /// recommended one), when the task sent one.
    public var decision: Decision? = nil

    public init(id: String, kind: Kind, text: String, command: String? = nil, choices: [String],
                runID: String? = nil, questionRunID: String? = nil) {
        self.id = id; self.kind = kind; self.text = text; self.command = command; self.choices = choices
        self.runID = runID; self.questionRunID = questionRunID
    }
}

/// `HistoryConversation` turned into what the session page draws.
public struct HistoryThread: Equatable, Sendable {
    public var messages: [HistoryThreadMessage]
    public var waiting: [HistoryWaiting]
    /// Approval cards (`confirm` views) its tasks sent, placed under their replies (SPK-540).
    public var confirms = SessionConfirms.Placement()
    public var helpers: [JobSubagent]
    public var toolCallCount: Int

    public init(_ c: HistoryConversation, outbox: HistoryOutbox = HistoryOutbox()) {
        // Tools rows fold into the answer that follows (notes don't split them).
        var out: [HistoryThreadMessage] = []
        var pending: [JobActivityItem] = []
        var pendingAt: Date?
        let modelLabels = c.replyModelLabels
        for e in c.entries {
            switch e.kind {
            case .tools:
                pending += e.tools; pendingAt = pendingAt ?? e.at
            case .note:
                var note = HistoryThreadMessage(id: e.id, role: .note, text: e.text, at: e.at)
                note.card = e.card
                note.automaticEvent = e.automaticEvent
                out.append(note)
            case .assistant:
                var answer = HistoryThreadMessage(id: e.id, role: .assistant, text: e.text, at: e.at, tools: pending)
                answer.files = e.files
                answer.attribution = e.attribution
                answer.showsModel = modelLabels.contains(e.id)
                out.append(answer)
                pending = []; pendingAt = nil
            case .user:
                if !pending.isEmpty {
                    out.append(HistoryThreadMessage(id: "tools-\(e.id)", role: .assistant, text: "", at: pendingAt, tools: pending))
                    pending = []; pendingAt = nil
                }
                var m = HistoryThreadMessage(id: e.id, role: .user, text: e.text, at: e.at, voice: e.voice, call: e.call)
                m.voiceClip = e.voiceClip; m.voiceDuration = e.voiceDuration
                m.clientID = e.clientID
                out.append(m)
            }
        }
        if !pending.isEmpty { out.append(HistoryThreadMessage(id: "tools-end", role: .assistant, text: "", at: pendingAt, tools: pending)) }

        var waiting: [HistoryWaiting] = []
        // Its Speakeasy tasks waiting on the user: approvals (their own route), then questions.
        for a in c.approvals {
            waiting.append(HistoryWaiting(id: "approval-\(a.runID)", kind: .approval, text: a.description,
                                          choices: a.choices, runID: a.runID))
        }
        for job in c.waitingQuestions {
            guard let d = job.decision else { continue }
            var w = HistoryWaiting(id: "job-\(job.runID ?? d.question)", kind: .question, text: d.question,
                                   choices: d.options.map(\.text), questionRunID: job.runID)
            w.decision = d   // SPK-540: the page draws its context, why, recommendation and option details
            waiting.append(w)
        }
        var seen = Set<String>()
        self.helpers = c.jobs.flatMap(\.subagents).filter { seen.insert($0.id).inserted }
        self.messages = outbox.merged(into: out, session: c.id)
        self.waiting = waiting
        // SPK-540: the approval cards its tasks sent (Post, Send, Buy…), under the reply that sent each.
        self.confirms = SessionConfirms.place(messages: out, jobs: c.jobs)
        self.toolCallCount = out.reduce(0) { $0 + $1.tools.count }
    }
}

// MARK: - Messages on their way

/// Messages this app sent to a session, shown at the end of its thread until the server's copy
/// arrives (a user row with our client id: never matched by words, SPK-80), each with how it's
/// going. A failed one retries with the same client id (the server never sends it twice).
/// Storage and lifecycle are the shared `OutboxLedger`.
public struct HistoryOutbox: Equatable, Sendable {
    public struct Item: Equatable, Sendable, Identifiable, OutboxItem {
        public var id: String { request.clientID }
        public var request: HistoryMessageRequest
        public var at: Date
        public var phase: OutboxPhase
        public var delivery: HistoryThreadMessage.Delivery {
            switch phase {
            case .queued, .sending: return .sending
            case .pending: return .pending
            case .sent: return .sent
            case .failed(let why), .unused(let why): return .failed(why)
            }
        }
        /// A voice note: the recording that is the message (Retry sends the same clip and id).
        public var voiceNote: VoiceNoteRequest? = nil
        /// What Hermes heard, once it answered.
        public var transcript: String? = nil
    }
    private var ledger = OutboxLedger<Item>()
    public var items: [Item] { ledger.items }
    public init() {}

    public mutating func add(_ request: HistoryMessageRequest, at: Date) {
        ledger.add(Item(request: request, at: at, phase: .sending))
    }
    /// A voice note on its way (the recording itself is the message).
    public mutating func add(voiceNote: VoiceNoteRequest, session: String, at: Date) {
        guard let placeholder = HistoryMessageRequest(sessionID: session, text: "Voice message", source: .voiceMessage,
                                                      clientID: voiceNote.clientID) else { return }
        ledger.add(Item(request: placeholder, at: at, phase: .sending, voiceNote: voiceNote))
    }
    public mutating func heard(_ clientID: String, _ transcript: String?) {
        ledger.update(clientID) { $0.transcript = transcript ?? "" }
    }
    public mutating func mark(_ clientID: String, _ delivery: HistoryThreadMessage.Delivery) {
        switch delivery {
        case .sending: ledger.set(clientID, .sending)
        case .pending: ledger.set(clientID, .pending)
        case .sent: ledger.set(clientID, .sent(.unknown))
        case .failed(let why): ledger.set(clientID, .failed(why))
        }
    }
    /// Settle from a send's reply: `pending` is not "Sent" (SPK-80).
    public mutating func settle(_ clientID: String, _ reply: TaskMessageDelivery) { ledger.set(clientID, .settled(reply)) }
    public func item(_ clientID: String) -> Item? { ledger.item(clientID) }
    /// A message the server now holds for later (`delivered_as: queued`): the page's `queued` list
    /// shows it from here on, not the outbox.
    public mutating func remove(_ clientID: String) { ledger.remove(clientID) }
    /// Something still on its way in this session (sending, or taken but unread): poll fast. A sent
    /// or failed message alone doesn't keep the page polling.
    public func pending(in session: String) -> Bool {
        ledger.items.contains { $0.request.sessionID == session && $0.phase.isInFlight }
    }

    public func merged(into messages: [HistoryThreadMessage], session: String) -> [HistoryThreadMessage] {
        var shown = messages
        for item in ledger.items where item.request.sessionID == session {
            if Self.echo(of: item, in: messages) != nil { continue }
            var m = HistoryThreadMessage(id: "local-\(item.id)", role: .user,
                                         text: item.voiceNote == nil ? item.request.text : item.transcript ?? "", at: item.at,
                                         voice: item.request.source == .voiceMessage, delivery: item.delivery,
                                         clientID: item.id)
            if let note = item.voiceNote { m.voiceClip = note.clientID; m.voiceDuration = note.duration }
            shown.append(m)
        }
        return shown
    }

    /// Forget messages the server now shows (by client id), and settle the rest from its receipts.
    public mutating func prune(_ messages: [HistoryThreadMessage], session: String) {
        ledger.removeAll { $0.request.sessionID == session && Self.echo(of: $0, in: messages) != nil }
    }

    /// Settle in-flight messages from the server's page: a held one leaves (its queued list shows
    /// it), a stopped task's ones turn unused (Retry), a receipt confirms a pending one.
    public mutating func reconcile(_ c: HistoryConversation) {
        ledger.reconcile(c) { $0.request.sessionID == c.id && $0.phase.isInFlight }
    }

    /// The server's copy of a message: a user row with its client id (or its voice clip). Words never match.
    static func echo(of item: Item, in messages: [HistoryThreadMessage]) -> String? {
        messages.first { m in
            m.role == .user && m.delivery == nil && (m.clientID == item.id || m.voiceClip == item.id)
        }?.id
    }
}

// MARK: - Voice messages on the Mac

/// The shared `VoiceMessageFlow` plus the Mac's one extra rule: a live call takes the mic, so the
/// mic button hides and a recording in progress is dropped (a transcript under review stays: it's
/// just text in the field).
public struct MacVoiceMessage: Equatable, Sendable {
    public private(set) var flow = VoiceMessageFlow()
    public private(set) var callLive = false
    public init() {}

    public var micVisible: Bool { !callLive }

    /// Voice notes (servers with `voice_notes`, an open session): stop sends the recording itself.
    public var sendsOnStop: Bool { flow.sendsOnStop }
    public mutating func setVoiceNotes(_ on: Bool, wholeClip: Bool) {
        flow.setSendsOnStop(on)
        flow.setWholeClip(on || wholeClip)
    }
    /// The words go out as a voice message (they came from the mic and are being reviewed).
    public var reviewing: Bool { flow.phase == .reviewing }

    @discardableResult
    public mutating func handle(_ event: VoiceMessageFlow.Event, draft: String = "") -> VoiceMessageFlow.Effect {
        if callLive, case .micTapped = event { return .none }
        return flow.handle(event, draft: draft)
    }

    /// Returns the effect to apply (cancel the recorder when a call took the mic).
    @discardableResult
    public mutating func setCallLive(_ live: Bool) -> VoiceMessageFlow.Effect {
        callLive = live
        guard live, flow.isBusy else { return .none }
        return flow.handle(.cancel)
    }

    /// The message to show when voice messages can't run, in the Mac's words.
    public var problem: String? {
        guard let m = flow.unavailableMessage else { return nil }
        if m == VoiceMessageFlow.noOnDeviceText {
            return "This Mac can't turn speech into text on the device for your language, so voice messages are off. You can still type."
        }
        if m == VoiceMessageFlow.deniedText {
            return "Speakeasy needs the microphone and speech recognition for voice messages. Turn them on in System Settings › Privacy & Security."
        }
        return m
    }
}
