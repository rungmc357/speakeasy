import Foundation

// MARK: - Job progress (contract §3)

public enum JobProgress {
    /// "2 min", "45 s", "1 h 05 min": how long a task has run (or ran).
    public static func duration(_ seconds: TimeInterval) -> String {
        let t = max(0, Int(seconds.rounded()))
        if t < 60 { return "\(t) s" }
        if t < 3600 { return "\(t / 60) min" }
        return "\(t / 3600) h \(String(format: "%02d", (t % 3600) / 60)) min"
    }

    /// When it started: the server's `started_at`, else the request event, else the first update.
    public static func start(_ info: WorkInfo) -> Date? {
        info.startedAt ?? info.events.first { $0.kind == "request" }?.at ?? info.events.first?.at ?? info.updated
    }

    /// Elapsed time ("4 min"): live while running, start → finish once finished. nil without a start.
    public static func elapsed(_ info: WorkInfo, now: Date) -> String? {
        guard let start = start(info) else { return nil }
        let end = info.isTerminal ? (info.finishedAt ?? info.updatedAt ?? info.updated ?? now) : now
        guard end >= start else { return nil }
        return duration(end.timeIntervalSince(start))
    }

    /// (step, of): the server's numbers when it sent them, else the plan's.
    public static func step(_ info: WorkInfo) -> (index: Int, count: Int)? {
        if let n = info.stepCount, n > 0 {
            let i = min(max(info.stepIndex ?? 1, 1), n)
            return (i, n)
        }
        guard let p = JobBoard.progress(info) else { return nil }
        return (min(p.done + 1, p.total), p.total)
    }

    /// The plan step it's on now ("Run the checkout tests"), while running. The apps show this line
    /// and the status, never a step count or a bar driven by one.
    public static func currentStep(_ info: WorkInfo) -> String? {
        guard !info.isTerminal, !info.plan.isEmpty, let s = step(info) else { return nil }
        let text = info.plan[min(max(s.index - 1, 0), info.plan.count - 1)].trimmingCharacters(in: .whitespacesAndNewlines)
        return text.isEmpty ? nil : text
    }

    /// "about 3 min left", only when the server gave an ETA.
    public static func eta(_ info: WorkInfo) -> String? {
        guard !info.isTerminal, let s = info.etaSeconds, s > 0 else { return nil }
        if s < 60 { return "under a minute left" }
        return "about \(duration(TimeInterval(s))) left"
    }

    /// One line for a running tile: "4 min · about 2 min left" (no step count).
    public static func line(_ info: WorkInfo, now: Date) -> String? {
        var parts: [String] = []
        if let e = elapsed(info, now: now) { parts.append(e) }
        if let eta = eta(info) { parts.append(eta) }
        return parts.isEmpty ? nil : parts.joined(separator: " · ")
    }

    /// Why a failed task failed, in one plain sentence: `failure_reason`, else the failure text.
    public static func failureReason(_ info: WorkInfo) -> String? {
        guard info.status == "failed" else { return nil }
        if let r = info.failureReason, r.lowercased() != "unknown" { return r }
        return info.failure?.text
    }

    /// A step's time, relative to now ("just now", "3 min ago"), so steps logged in the same minute
    /// don't all read "6:19".
    public static func relative(_ at: Date?, now: Date) -> String? {
        guard let at else { return nil }
        let s = now.timeIntervalSince(at)
        if s < 45 { return "just now" }
        if s < 3600 { return "\(Int((s / 60).rounded())) min ago" }
        if s < 86400 { return "\(Int(s / 3600)) h ago" }
        return nil
    }
}

// MARK: - Card actions (contract §2)

/// A button a card offers (`actions` on any view). The server decides what an id means; unknown
/// ids still render.
public struct CardAction: Equatable, Sendable, Identifiable {
    public enum Style: String, Sendable { case primary, secondary, destructive }
    public var id: String
    public var label: String
    public var style: Style
    /// Ask before running it.
    public var confirm: Bool
    /// What a device action sends with it (e.g. brightness), when the card set one.
    public var value: JSONValue
    /// SPK-686: what became of this button once pressed (the server's `progress`), drawn on the
    /// button itself; nil while it has never been pressed.
    public var progress: CardPress?

    public init(id: String, label: String, style: Style = .secondary, confirm: Bool = false, value: JSONValue = .null,
                progress: CardPress? = nil) {
        self.id = id; self.label = label; self.style = style; self.confirm = confirm; self.value = value
        self.progress = progress
    }

    public init?(json: JSONValue) {
        guard let id = json["id"].string, let label = json["label"].string else { return nil }
        self.init(id: String(id.prefix(60)), label: String(label.prefix(40)),
                  style: Style(rawValue: json["style"].string ?? "") ?? .secondary,
                  confirm: json["confirm"].bool ?? false, value: json["value"], progress: CardPress(json: json["progress"]))
    }

    /// The key a press is kept under on this device until the server's card carries it.
    public static func pressKey(run: String?, view: Int, action: String) -> String { "\(run ?? "")|\(view)|\(action)" }
}

/// SPK-686 (Geo, Dec 1): the card is the receipt. A pressed button shows where its work is, in
/// place: Sending… while the tap is on its way, then Sent, Queued, Started, Done, or a plain reason
/// it didn't go through with Try again. No pop-up, no toast.
public struct CardPress: Equatable, Sendable {
    public enum State: String, Sendable { case sending, sent, queued, started, done, failed }
    public var state: State
    /// The server's words for the state ("Queued · starts when the current step ends",
    /// "Couldn't reach Hermes").
    public var label: String
    /// The work the press started or joined: Started and Done open it.
    public var runID: String?

    public init(state: State, label: String = "", runID: String? = nil) {
        self.state = state; self.label = label; self.runID = runID
    }

    public init?(json: JSONValue) {
        guard let raw = json["state"].string, let state = State(rawValue: raw) else { return nil }
        self.init(state: state, label: String((json["label"].string ?? "").prefix(80)), runID: json["run_id"].string)
    }

    public static let sending = CardPress(state: .sending)

    /// The button's own words in this state. "Start the fix" becomes "Fix started" once it has;
    /// any other step reads "Started".
    public func title(for label: String) -> String {
        switch state {
        case .sending: return "Sending…"
        case .sent, .queued: return "Sent"
        case .started: return Self.started(label)
        case .done: return "Done · See result"
        case .failed: return "Try again"
        }
    }

    /// The short line under the button, when there's more to say than the button does.
    public var line: String? {
        switch state {
        case .sending, .sent: return nil
        case .queued: return label.isEmpty ? "Queued · starts when the current step ends" : label
        case .started:
            // The task's own live line when the server sent one ("Rebasing on main"), then Open.
            let live = label.isEmpty ? "Working on it" : label
            return runID == nil ? live : "\(live) · Open"
        case .done: return nil
        case .failed: return label.isEmpty || label == "Didn't go through" ? "Didn't go through" : "Didn't go through · \(label)"
        }
    }

    /// What VoiceOver hears when the button moves to this state (the toast that used to say it is gone).
    public func announcement(for label: String) -> String {
        let title = title(for: label)
        switch state {
        case .sending: return "Sending \(label)"
        case .done: return "\(label): done. See result"
        default:
            if let line { return "\(title). \(line)" }
            return title
        }
    }

    /// A tick beside the words once the task has it.
    public var checked: Bool { [.sent, .queued, .started, .done].contains(state) }
    /// Started and Done open the work; a failed press can be sent again; in between, nothing.
    public var opensWork: Bool { (state == .started || state == .done) && runID != nil }
    public var canRetry: Bool { state == .failed }
    public var waiting: Bool { state == .sending || state == .sent || state == .queued }

    /// How far along a press is; a failure ranks lowest, so a later press that went through wins.
    var rank: Int {
        switch state { case .failed: return 0; case .sending: return 1; case .sent, .queued: return 2
        case .started: return 3; case .done: return 4 }
    }

    /// What a button shows when this device and the server's card both know something: the server
    /// once it has caught up (or gone further), this device's newer reply until then.
    public static func newer(local: CardPress?, server: CardPress?) -> CardPress? {
        guard let local else { return server }
        guard let server else { return local }
        return server.rank >= local.rank ? server : local
    }

    static func started(_ label: String) -> String {
        let words = label.split(separator: " ").map(String.init)
        // "Start the fix" -> "Fix started"; "Start fixing" -> "Started".
        if words.count >= 2, words[0].lowercased() == "start" {
            let rest = words.dropFirst().drop { ["the", "a", "an"].contains($0.lowercased()) }
            if rest.count == 1, let noun = rest.first, !noun.lowercased().hasSuffix("ing") {
                return noun.prefix(1).uppercased() + noun.dropFirst() + " started"
            }
        }
        return "Started"
    }
}

public extension ViewCard {
    /// The card's buttons (at most four).
    var actions: [CardAction] { Array(self["actions"].array.compactMap(CardAction.init(json:)).prefix(4)) }
    /// Its index in `result.views`, which the card-action route addresses.
    var viewIndex: Int { number - 1 }
}

/// Plain-text form of a card for Copy.
public enum CardText {
    public static func plain(_ c: ViewCard) -> String {
        var lines: [String] = []
        if let t = c["title"].string ?? c["name"].string ?? c["place"].string { lines.append(t) }
        switch c.kind {
        case "chart":
            // Title, what's plotted and its order, every value in drawn order, then freshness.
            return ChartFacts(c).plainText
        case "stats", "nutrition":
            for i in c["items"].array { lines.append("\(i["label"].string ?? ""): \(i["value"].string ?? "")") }
        case "draft", "message_draft":
            return [c["subject"].string, c["body"].string].compactMap { $0 }.joined(separator: "\n\n")
        case "translation":
            // What gets pasted is the translation itself (the phonetic line is for saying it, not sending).
            return c["text"].string ?? c["translation"].string ?? c.summary
        case "comparison":
            // Tab-separated, so it pastes into Sheets or Notes as a table (SPK-677: it was the title only).
            let columns = c["columns"].strings
            if !columns.isEmpty { lines.append(([""] + columns).joined(separator: "\t")) }
            for r in c["rows"].array { lines.append(([r["label"].string ?? ""] + r["values"].strings).joined(separator: "\t")) }
            if let w = c["winner"].string { lines.append("\(w) comes out ahead") }
        case "conversion":
            let from = [c["from_value"].string, c["from_unit"].string].compactMap { $0 }.joined(separator: " ")
            let to = [c["to_value"].string, c["to_unit"].string].compactMap { $0 }.joined(separator: " ")
            lines.append([from, to].filter { !$0.isEmpty }.joined(separator: " = "))
            if let n = c["note"].string { lines.append(n) }
        case "math":
            lines.append([c["expression"].string, c["result"].string].compactMap { $0 }.joined(separator: " = "))
        case "definition":
            lines.append([c["word"].string, c["part"].string].compactMap { $0 }.joined(separator: ", "))
            for (n, m) in c["meanings"].strings.enumerated() { lines.append("\(n + 1). \(m)") }
            if let ex = c["example"].string { lines.append("“\(ex)”") }
        case "fact":
            lines.append([c["value"].string, c["unit"].string].compactMap { $0 }.joined(separator: " "))
            if let s = c["subtitle"].string { lines.append(s) }
        case "timeline":
            for d in c["days"].array {
                lines.append(d["label"].string ?? "")
                for i in d["items"].array { lines.append("  " + [i["when"].string, i["what"].string, i["where"].string].compactMap { $0 }.joined(separator: " · ")) }
            }
        case "rows":
            for i in c["items"].array { lines.append("• " + [i["ref"].string, i["name"].string, i["state"].string, i["amount"].string].compactMap { $0 }.joined(separator: " ")) }
        case "metric":
            return [c["label"].string, [c["value"].string, c["unit"].string, c["delta"].string].compactMap { $0 }.joined(separator: " ")]
                .compactMap { $0 }.joined(separator: ": ")
        case "preview":
            if let s = c["creator"].string { lines.append(s) }
            if let s = c["summary"].string { lines.append(s) }
            for (n, l) in c["list"].strings.enumerated() { lines.append("\(n + 1). \(l)") }
            for f in c["flags"].strings { lines.append("! " + f) }
            if let u = c["url"].string { lines.append(u) }
        case "list", "steps":
            for i in c["items"].array { lines.append("• " + (i.string ?? i["text"].string ?? i["title"].string ?? "")) }
        default:
            if lines.isEmpty || lines == [c.summary] { return c.summary }
            lines.append(c.summary)
        }
        return lines.filter { !$0.isEmpty }.joined(separator: "\n")
    }

    public static func number(_ v: Double) -> String { v.rounded() == v ? String(Int(v)) : String(format: "%.2f", v) }
}

/// Maps for a place or route card: its own https `url` when it's a maps link, else an Apple Maps
/// search for the address or name, else nil.
public enum MapsLink {
    public static func url(_ c: ViewCard) -> URL? {
        if let u = c["maps_url"].url { return u }
        if let lat = c["lat"].double, let lon = c["lon"].double {
            let q = (c["name"].string ?? c["title"].string ?? "Place").addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed) ?? ""
            return URL(string: "https://maps.apple.com/?ll=\(lat),\(lon)&q=\(q)")
        }
        let query = c["address"].string ?? c["to"].string ?? c["destination"].string ?? c["name"].string
        guard let query, let q = query.addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed) else { return nil }
        if c.kind == "route" { return URL(string: "https://maps.apple.com/?daddr=\(q)") }
        return URL(string: "https://maps.apple.com/?q=\(q)")
    }
}

// MARK: - Saying it once (contract §5)

public enum TextEcho {
    static func norm(_ s: String) -> String { s.lowercased().filter { $0.isLetter || $0.isNumber } }

    /// `line` is already shown by `shown` (equal, or contained in it).
    public static func repeats(_ line: String?, in shown: String?) -> Bool {
        guard let line, let shown else { return false }
        let a = norm(line), b = norm(shown)
        return !a.isEmpty && b.contains(a)
    }

    /// Two short lines that say nearly the same thing ("Run it 50 times" / "Running it 50 times to
    /// be sure"): one contains the other, or most of the shorter one's words (ignoring little words,
    /// matching "run"/"running") are in the longer one.
    public static func nearDuplicate(_ a: String?, _ b: String?) -> Bool {
        guard let a, let b else { return false }
        if repeats(a, in: b) || repeats(b, in: a) { return true }
        let little: Set<String> = ["a", "an", "the", "it", "its", "to", "be", "of", "and", "or", "for", "in", "on",
                                   "at", "is", "are", "so", "that", "this", "your", "you", "my", "i", "we", "with", "now", "up"]
        func words(_ s: String) -> [String] {
            s.lowercased().split { !$0.isLetter && !$0.isNumber }.map(String.init).filter { !little.contains($0) }
        }
        let wa = words(a), wb = words(b)
        let (short, long) = wa.count <= wb.count ? (wa, wb) : (wb, wa)
        guard !short.isEmpty else { return false }
        func same(_ x: String, _ y: String) -> Bool {
            x == y || (min(x.count, y.count) >= 3 && (x.hasPrefix(y) || y.hasPrefix(x)))
        }
        let hits = short.filter { w in long.contains { same(w, $0) } }.count
        return hits >= min(2, short.count) && Double(hits) / Double(short.count) >= 0.75
    }

    /// `text` with a leading `headline` taken off, so a page that leads with the headline doesn't
    /// say it again underneath. nil when nothing is left.
    public static func remainder(_ text: String, after headline: String?) -> String? {
        let t = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let headline, !norm(headline).isEmpty else { return t.isEmpty ? nil : t }
        let h = headline.trimmingCharacters(in: .whitespacesAndNewlines)
        if norm(t) == norm(h) { return nil }
        if t.hasPrefix(h) {
            let rest = t.dropFirst(h.count).trimmingCharacters(in: .whitespacesAndNewlines.union(.punctuationCharacters))
            return rest.isEmpty ? nil : String(t.dropFirst(h.count)).trimmingCharacters(in: .whitespacesAndNewlines)
        }
        return t
    }
}
