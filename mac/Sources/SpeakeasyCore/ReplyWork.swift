import Foundation

/// A reply's work is a presentation of recorded activity, never a second conversation.
public struct ReplyWork: Equatable, Sendable, Identifiable {
    public struct Section: Equatable, Sendable, Identifiable {
        public var id: String
        public var heading: String
        public var detail: String? = nil
        public var calls: [JobActivityItem]
    }
    public var id: String
    public var sections: [Section]
    public var running: Bool
    public var failed: Bool
    public var summary: String? = nil
    /// The job's final answer follows this work and the job has finished. Work whose job is still going
    /// (even with one of Todd's in-between replies after it), or that stopped before answering, is not
    /// answered and never reads as done (Geo, 11-30 and 12-01).
    public var answered: Bool = true
    /// When the job's work began and (finished) when its answer came: the row's "· 2 min".
    public var startedAt: Date? = nil
    public var endedAt: Date? = nil
    /// The task's own past-tense label for what it did (its answer's `DONE:` line, e.g. "Flights compared").
    public var doneLabel: String? = nil
    /// Why it stopped, in plain words, when the job says (a failed task's reason).
    public var stopReason: String? = nil
    /// Still going, but its turn ended with a reply ("I'll tell you when it's back"): it waits on a
    /// background step it started, so its last STATUS line no longer says what's happening.
    public var waiting = false
    public static let waitingLine = "Waiting for a background step to finish"
    public var calls: [JobActivityItem] { sections.flatMap(\.calls) }

    /// The live line: what it is doing now, in the job's own words (its newest STATUS line).
    public var line: String {
        if running && waiting { return Self.waitingLine }
        if running, let heading = sections.last(where: { !$0.heading.isEmpty })?.heading { return Self.sentence(heading) }
        let plain = ToolCallLog.plainSummary(calls)
        return plain.isEmpty ? (summary ?? (running ? "Working on your request" : "Looked into it")) : plain
    }

    /// The row's words (SPK-698: no fixed "How I did it"). Running: what it's doing now. Finished with
    /// an answer: what it did (the task's DONE label, else what its steps add up to). Stopped: why, or
    /// that it stopped, with what it got through.
    public var headline: String {
        if running { return line }
        if failed { return stopReason.map(Self.sentence) ?? "Stopped before it finished" }
        if answered, let label = doneLabel?.trimmingCharacters(in: .whitespacesAndNewlines), !label.isEmpty {
            return label.prefix(1).uppercased() + label.dropFirst()
        }
        // No answer after it (a new message took over, or it ended quietly): what it got through.
        let plain = ToolCallLog.plainSummary(calls)
        return plain.isEmpty ? (summary ?? "Looked into it") : plain
    }

    /// How long the job took (finished) or has been going (running), e.g. "40 s", "2 min", "1 h 5 min";
    /// nil when its times aren't known.
    public func duration(now: Date = Date()) -> String? {
        guard let start = startedAt ?? calls.compactMap({ $0.startedAt ?? $0.at }).min() else { return nil }
        let end = running ? now : (endedAt ?? calls.compactMap { $0.endedAt ?? $0.at }.max())
        guard let end, end >= start else { return nil }
        return Self.durationText(end.timeIntervalSince(start))
    }
    /// Whole units, the way a person says it: "8 s", "40 s", "2 min", "1 h 5 min".
    public static func durationText(_ seconds: TimeInterval) -> String {
        let s = max(0, Int(seconds.rounded()))
        if s < 60 { return "\(max(1, s)) s" }
        let minutes = Int((Double(s) / 60).rounded())
        if minutes < 60 { return "\(minutes) min" }
        return minutes % 60 == 0 ? "\(minutes / 60) h" : "\(minutes / 60) h \(minutes % 60) min"
    }

    public static func sentence(_ text: String) -> String {
        let first = text.components(separatedBy: " — ").first ?? text
        return first.trimmingCharacters(in: .whitespacesAndNewlines)
    }
}

public struct ReplyWorkRow: Equatable, Sendable, Identifiable {
    public var id: String
    public var entry: HistoryEntry?
    public var work: ReplyWork?
}

public enum ReplyWorkLayout {
    public static func fallback(_ job: WorkInfo) -> ReplyWork {
        let running = !["completed", "failed", "cancelled"].contains(job.status)
        let line = running ? (job.nowLine ?? job.shortStatus ?? "Working on your request") : (job.failureReason ?? "")
        let id = job.runID ?? job.sessionID ?? "work"
        var work = ReplyWork(id: id, sections: [.init(id: id, heading: ReplyWork.sentence(line),
            detail: job.soFar, calls: job.activity.filter(\.isToolCall))], running: running,
            failed: job.status == "failed", summary: job.title)
        work.startedAt = job.startedAt
        work.endedAt = job.finishedAt
        work.stopReason = job.failureReason
        work.answered = job.status == "completed"
        return work
    }

    /// A running reply with no words of its own yet still says what it's doing now: the task's live
    /// line (else the running step), never a past-tense list of finished steps (SPK-197). A finished
    /// task's reason fills a stop's words. Shared so iPhone and Mac rows say the same thing.
    public static func live(_ work: ReplyWork, job: WorkInfo?) -> ReplyWork {
        var copy = work
        if let job {
            if copy.startedAt == nil || (job.startedAt.map { $0 < copy.startedAt! } ?? false) { copy.startedAt = job.startedAt ?? copy.startedAt }
            if copy.failed, copy.stopReason == nil { copy.stopReason = job.failureReason }
        }
        guard work.running, !work.sections.isEmpty,
              work.sections.allSatisfy({ $0.heading.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty }) else { return copy }
        let jobLine = job.flatMap { ["completed", "failed", "cancelled"].contains($0.status) ? nil : ($0.nowLine ?? $0.shortStatus) }
        let runningCall = work.calls.last { $0.status == .running }?.text
        guard let line = [jobLine, runningCall].compactMap({ $0?.trimmingCharacters(in: .whitespacesAndNewlines) })
            .first(where: { !$0.isEmpty }) else { return copy }
        copy.sections[copy.sections.count - 1].heading = line
        return copy
    }

    /// A separate task summary is needed only when its work is absent from the visible thread.
    /// Older calls in a long conversation must not hide a newly started task.
    public static func represents(_ job: WorkInfo, in conversation: HistoryConversation) -> Bool {
        let calls = conversation.entries.filter { $0.kind == .tools }.flatMap(\.tools)
        guard !calls.isEmpty else { return false }
        if let start = job.startedAt {
            return calls.contains { call in
                guard let at = call.startedAt ?? call.at else { return false }
                return at >= start && (job.finishedAt == nil || at <= job.finishedAt!)
            }
        }
        return conversation.jobs.count == 1 && (job.sessionID == nil || job.sessionID == conversation.id)
    }

    public static func job(for work: ReplyWork, in conversation: HistoryConversation) -> WorkInfo? {
        let times = work.calls.compactMap { $0.startedAt ?? $0.at }
        if let at = times.max(), let match = conversation.jobs.filter({
            guard let start = $0.startedAt else { return false }
            return at >= start && ($0.finishedAt == nil || at <= $0.finishedAt!)
        }).max(by: { ($0.startedAt ?? .distantPast) < ($1.startedAt ?? .distantPast) }) { return match }
        guard conversation.jobs.count == 1, let job = conversation.jobs.first else { return nil }
        return job.startedAt == nil || times.isEmpty ? job : nil
    }

    /// Assistant rows immediately preceding recorded tool use are narration. Do not guess from
    /// phrases: a plain answer with no subsequent tool use stays a message.
    ///
    /// SPK-698: one row per job. A job is everything between two of the person's own messages: its
    /// steps, Todd's in-between replies (a "kicked it off, I'll report back" that ended a turn, a
    /// worker's update) and the turns a background report resumed. All of its work folds into ONE row,
    /// placed after the job's last step: before the answer that follows it (done) or at the end while
    /// the job still runs (live). In-between replies stay visible messages above that row, and the row
    /// never reads as done while the job is going.
    public static func rows(_ entries: [HistoryEntry], running: Bool = false, failed: Bool = false) -> [ReplyWorkRow] {
        var out: [ReplyWorkRow] = []
        var shown: [HistoryEntry] = []          // this job's visible rows, in order
        var sections: [ReplyWork.Section] = []
        var firstID: String?
        var lastWorkPosition = 0                // shown.count right after the job's newest step
        var startedAt: Date?, lastStepAt: Date?

        func closeJob(open: Bool) {
            defer { shown = []; sections = []; firstID = nil; lastWorkPosition = 0; startedAt = nil; lastStepAt = nil }
            guard let id = firstID else {
                out += shown.map { ReplyWorkRow(id: $0.id, entry: $0) }
                return
            }
            var work = ReplyWork(id: "work-" + id, sections: sections, running: open && running, failed: false)
            work.startedAt = startedAt
            var position = shown.count
            if !work.running {
                // The row goes after the job's last step: before the first message that follows it.
                position = shown[lastWorkPosition...].firstIndex { $0.kind != .note } ?? shown.count
                let answer = position < shown.count && shown[position].kind == .assistant ? shown[position] : nil
                work.answered = answer != nil
                work.failed = open && failed && answer == nil
                work.doneLabel = answer?.doneLabel
                work.endedAt = answer?.at ?? lastStepAt
            } else {
                work.answered = false
                work.waiting = shown[lastWorkPosition...].contains { $0.kind == .assistant }
            }
            for (i, entry) in shown.enumerated() {
                if i == position { out.append(ReplyWorkRow(id: work.id, work: work)) }
                out.append(ReplyWorkRow(id: entry.id, entry: entry))
            }
            if position >= shown.count { out.append(ReplyWorkRow(id: work.id, work: work)) }
        }

        for (index, entry) in entries.enumerated() {
            let next = index + 1 < entries.count ? entries[index + 1] : nil
            // A reply right before steps is their narration, unless those steps are a new turn a
            // background report resumed (`resumed`): then the reply ended a turn and stays a message.
            let beforeTools = next.map { $0.kind == .tools && !$0.resumed } ?? false
            let narration = entry.kind == .assistant && entry.files.isEmpty && !entry.update
                && (entry.narration || beforeTools)
            if narration || entry.kind == .tools {
                firstID = firstID ?? entry.id
                let stepTimes = entry.tools.compactMap { $0.startedAt ?? $0.at } + [entry.at].compactMap { $0 }
                if let first = stepTimes.min() { startedAt = min(startedAt ?? first, first) }
                if let last = (entry.tools.compactMap { $0.endedAt ?? $0.at } + [entry.at].compactMap { $0 }).max() {
                    lastStepAt = max(lastStepAt ?? last, last)
                }
                if narration {
                    sections.append(.init(id: entry.id, heading: entry.text, detail: entry.workDetail, calls: []))
                } else {
                    if sections.isEmpty { sections.append(.init(id: entry.id, heading: "", calls: [])) }
                    // Tool ids may restart for each recorded batch; qualify by the entry to preserve every call.
                    let calls = entry.tools.filter(\.isToolCall).map { item in
                        var item = item; item.id = entry.id + "|" + item.id; return item
                    }
                    sections[sections.count - 1].calls.append(contentsOf: calls)
                }
                lastWorkPosition = shown.count
            } else if entry.kind == .user {
                closeJob(open: false)
                out.append(ReplyWorkRow(id: entry.id, entry: entry))
            } else {
                shown.append(entry)
            }
        }
        closeJob(open: true)
        return out
    }
}
