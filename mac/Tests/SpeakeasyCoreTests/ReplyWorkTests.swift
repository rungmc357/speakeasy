import XCTest
@testable import SpeakeasyCore

final class ReplyWorkTests: XCTestCase {
    private func tool(_ id: String, failed: Bool = false, at: Double = 10) -> JobActivityItem {
        .init(id: id, at: Date(timeIntervalSince1970: at), kind: .run, text: "Ran a command",
              status: failed ? .failed : .done, tool: "terminal", args: "printf sample", result: "sample")
    }
    private var exchange: [HistoryEntry] {
        [.init(id: "u", kind: .user, text: "Check the build"),
         .init(id: "n1", kind: .assistant, text: "Checking the test report"),
         .init(id: "t1", kind: .tools, tools: [tool("1", failed: true)]),
         .init(id: "n2", kind: .assistant, text: "Reading the saved result"),
         .init(id: "t2", kind: .tools, tools: [tool("1")]),
         .init(id: "a", kind: .assistant, text: "The build passed.\n```sh\nprintf sample\n```")]
    }
    func testNarrationAndBatchesBecomeOneCardAboveUnchangedAnswer() throws {
        let rows = ReplyWorkLayout.rows(exchange)
        XCTAssertEqual(rows.map(\.id), ["u", "work-n1", "a"])
        let work = try XCTUnwrap(rows[1].work)
        XCTAssertEqual(work.sections.map(\.heading), ["Checking the test report", "Reading the saved result"])
        XCTAssertEqual(work.calls.count, 2)
        XCTAssertEqual(Set(work.calls.map(\.id)).count, 2)
        XCTAssertEqual(rows.last?.entry?.text, exchange.last?.text)
        XCTAssertFalse(work.running)
        XCTAssertFalse(work.failed, "A recovered lookup must not warn on the collapsed card")
        XCTAssertEqual(work.calls.first?.status, .failed)
        XCTAssertEqual(work.calls.last?.args, "printf sample")
        XCTAssertEqual(work.calls.last?.result, "sample")
    }
    func testDistinctRepliesAndUserTurnsNeverMerge() {
        let rows = ReplyWorkLayout.rows(exchange + exchange.map { var e = $0; e.id += "-2"; return e })
        XCTAssertEqual(rows.filter { $0.work != nil }.count, 2)
        XCTAssertEqual(rows.filter { $0.entry?.kind == .assistant }.count, 2)
    }
    func testAnswerWithoutToolsRemainsAnAnswer() {
        let e = HistoryEntry(id: "a", kind: .assistant, text: "Checking is complete.")
        XCTAssertEqual(ReplyWorkLayout.rows([e]).first?.entry, e)
    }
    func testPartialPageWithoutNarrationStillHasOneCard() throws {
        let rows = ReplyWorkLayout.rows(Array(exchange.dropFirst(2)))
        XCTAssertEqual(rows.filter { $0.work != nil }.count, 1)
        XCTAssertEqual(try XCTUnwrap(rows.first?.work).calls.count, 2)
    }
    func testLiveIdentitySurvivesAnswerArrivalAndUsesOnlyNewestHeading() throws {
        let live = ReplyWorkLayout.rows(Array(exchange.dropLast()), running: true)
        let done = ReplyWorkLayout.rows(exchange)
        let work = try XCTUnwrap(live.last?.work)
        XCTAssertTrue(work.running)
        XCTAssertEqual(work.id, done[1].work?.id)
        XCTAssertEqual(work.line, "Reading the saved result")
        XCTAssertFalse(try XCTUnwrap(done[1].work).running)
    }
    func testOnlyWorkFollowedByAnAnswerIsAnswered() throws {
        // Geo, 11-30: "How I did it" showed before any response. Work with no answer after it (the
        // turn still going, a task still running, or a new ask that interrupted it) is not answered.
        let done = ReplyWorkLayout.rows(exchange)
        XCTAssertTrue(try XCTUnwrap(done[1].work).answered)
        let pending = ReplyWorkLayout.rows(Array(exchange.dropLast()))
        XCTAssertFalse(try XCTUnwrap(pending.last?.work).answered)
        let interrupted = ReplyWorkLayout.rows(Array(exchange.dropLast()) + [.init(id: "u2", kind: .user, text: "Stop")])
        XCTAssertFalse(try XCTUnwrap(interrupted.first { $0.work != nil }?.work).answered)
    }
    func testRunningTaskKeepsTheChatsWorkLive() throws {
        var job = try XCTUnwrap(WorkInfo(json: ["run_id": "r", "status": "running"]))
        var c = HistoryConversation(id: "s", title: "Build report", source: "speakeasy", sourceLabel: "Speakeasy",
                                    entries: Array(exchange.dropLast()), jobs: [job])
        XCTAssertFalse(c.isWorking)
        XCTAssertTrue(c.workInFlight)
        XCTAssertTrue(try XCTUnwrap(ReplyWorkLayout.rows(c.entries, running: c.workInFlight).last?.work).running)
        job.status = "completed"; c.jobs = [job]
        XCTAssertFalse(c.workInFlight)
    }
    func testFailedReplyNotRecoveredToolControlsWarning() throws {
        let rows = ReplyWorkLayout.rows(Array(exchange.dropLast()), failed: true)
        XCTAssertTrue(try XCTUnwrap(rows.last?.work).failed)
    }
    func testNewTaskIsNotHiddenByOldRecordedWork() throws {
        var job = try XCTUnwrap(WorkInfo(json: ["run_id": "new", "status": "running", "started_at": 20]))
        job.sessionID = "s"
        let c = HistoryConversation(id: "s", title: "Build report", source: "discord", sourceLabel: "Discord", entries: exchange, jobs: [job])
        XCTAssertFalse(ReplyWorkLayout.represents(job, in: c))
        job.startedAt = Date(timeIntervalSince1970: 5)
        XCTAssertTrue(ReplyWorkLayout.represents(job, in: c))
    }
    func testStatusOnlyNotesFoldEvenWithoutAdjacentToolRows() throws {
        let note = try XCTUnwrap(HistoryEntry(json: ["id": "s", "kind": "assistant", "text": "Checking the report",
                                                   "narration": true, "work_detail": "Reading the saved log"]))
        let answer = HistoryEntry(id: "a", kind: .assistant, text: "The report passed.")
        let rows = ReplyWorkLayout.rows([note, answer])
        XCTAssertEqual(rows.count, 2)
        let work = try XCTUnwrap(rows.first?.work)
        XCTAssertEqual(work.sections.first?.detail, "Reading the saved log")
        XCTAssertEqual(rows.last?.entry, answer)
    }
    func testModelLabelStaysOnAnswerNotFoldedNarration() {
        let author = ReplyAttribution(model: ModelBadge(id: "sample-fast", name: "Sample Fast", providerName: "Sample"))
        var entries = exchange
        entries[1].attribution = author; entries[3].attribution = author; entries[5].attribution = author
        let c = HistoryConversation(id: "s", title: "Build report", source: "discord", sourceLabel: "Discord", entries: entries)
        XCTAssertEqual(c.replyModelLabels, ["a"])
    }
    func testOneSentenceDoesNotGlueDetail() {
        XCTAssertEqual(ReplyWork.sentence("Checking the report — reading its log"), "Checking the report")
    }
    func testCurrentThreadProjectionPreservesAnswersAndAnchorsOneCard() {
        let p = ReplyWorkThread(entries: exchange)
        XCTAssertEqual(p.entries.map(\.id), ["u", "a"])
        XCTAssertEqual(p.before["a"]?.count, 1)
        XCTAssertTrue(p.tail.isEmpty)
        XCTAssertEqual(p.entries.last?.text, exchange.last?.text)
        let live = ReplyWorkThread(entries: Array(exchange.dropLast()), running: true)
        XCTAssertEqual(live.tail.count, 1)
        XCTAssertTrue(live.tail.first?.running == true)
    }
    func testWorkerUpdateRemainsAnActualMessage() {
        var entry = HistoryEntry(id: "update", kind: .assistant, text: "The checks finished.")
        entry.update = true
        let p = ReplyWorkThread(entries: [entry], running: true)
        XCTAssertEqual(p.entries, [entry])
        XCTAssertTrue(p.tail.isEmpty)
    }

    // MARK: SPK-698 — one row per job, never done before the job is done (Geo, 12-01)

    private func at(_ s: Double) -> Date { Date(timeIntervalSince1970: 1_000 + s) }
    private func step(_ id: String, _ text: String, tool: String, start: Double, end: Double) -> JobActivityItem {
        .init(id: id, at: at(start), kind: .run, text: text, status: .done, tool: tool, startedAt: at(start), endedAt: at(end))
    }
    /// The real shape: work → Todd's in-between reply (its turn ended) → a background report resumes
    /// the same job → more work → the answer.
    private var job: [HistoryEntry] {
        var resumed = HistoryEntry(id: "t2", kind: .tools, tools: [step("1", "Read a file", tool: "read_file", start: 70, end: 72)])
        resumed.resumed = true
        var answer = HistoryEntry(id: "a2", kind: .assistant, at: at(130), text: "All 6 flights compared; the 9:05 is cheapest.")
        answer.doneLabel = "Compared 6 flights"
        return [.init(id: "u", kind: .user, at: at(0), text: "Find me a flight to Denver"),
                .init(id: "n1", kind: .assistant, at: at(2), text: "Searching three airline sites"),
                .init(id: "t1", kind: .tools, tools: [step("1", "Searched the web", tool: "web_search", start: 3, end: 9),
                                                      step("2", "Ran a command", tool: "terminal", start: 10, end: 40)]),
                .init(id: "a1", kind: .assistant, at: at(41), text: "I started the fare check; I'll tell you when it's back."),
                resumed,
                .init(id: "n2", kind: .assistant, at: at(80), text: "Comparing the fares"),
                .init(id: "t3", kind: .tools, tools: [step("1", "Read a page", tool: "web_extract", start: 81, end: 120)]),
                answer]
    }
    private func works(_ rows: [ReplyWorkRow]) -> [ReplyWork] { rows.compactMap(\.work) }

    func testInterimReplyNeverMarksARunningJobDone() throws {
        // Before: the work above an in-between reply was "answered" (read "How I did it") while the job ran.
        var entries = job.prefix(3).map { $0 }
        entries.append(.init(id: "a1", kind: .assistant, text: "Kicked it off; more in a minute."))
        var status = HistoryEntry(id: "n2", kind: .assistant, text: "Comparing the fares")
        status.narration = true
        entries.append(status)
        entries.append(job[6])
        let rows = ReplyWorkLayout.rows(entries, running: true)
        XCTAssertEqual(works(rows).count, 1, "one row per job, not one per batch of steps")
        let work = try XCTUnwrap(works(rows).first)
        XCTAssertTrue(work.running)
        XCTAssertFalse(work.answered)
        XCTAssertEqual(work.headline, "Comparing the fares")
        XCTAssertEqual(rows.map(\.id), ["u", "a1", "work-n1"], "the in-between reply stays visible above the live row")
    }
    func testWaitingOnABackgroundStepKeepsTheReplyVisibleAndTheRowLive() throws {
        // The turn ended with "I'll tell you when it's back"; the server says the chat still works.
        let rows = ReplyWorkLayout.rows(Array(job.prefix(4)), running: true)
        XCTAssertEqual(rows.map(\.id), ["u", "a1", "work-n1"])
        let work = try XCTUnwrap(works(rows).first)
        XCTAssertTrue(work.running)
        XCTAssertTrue(work.waiting)
        XCTAssertEqual(work.headline, ReplyWork.waitingLine, "not its stale STATUS line")
    }
    func testResumedJobIsOneRowAfterTheInBetweenReplyThenARecap() throws {
        let live = ReplyWorkLayout.rows(Array(job.dropLast()), running: true)
        XCTAssertEqual(live.map(\.id), ["u", "a1", "work-n1"])
        let running = try XCTUnwrap(works(live).first)
        XCTAssertTrue(running.running)
        XCTAssertEqual(running.headline, "Comparing the fares")
        XCTAssertEqual(running.duration(now: at(242)), "4 min", "elapsed since the job's first step")

        let done = ReplyWorkLayout.rows(job)
        XCTAssertEqual(done.map(\.id), ["u", "a1", "work-n1", "a2"], "one row, before the final answer")
        let work = try XCTUnwrap(works(done).first)
        XCTAssertFalse(work.running)
        XCTAssertTrue(work.answered)
        XCTAssertEqual(work.calls.count, 4)
        XCTAssertEqual(work.headline, "Compared 6 flights", "the task's own DONE label, not a fixed title")
        XCTAssertEqual(work.duration(), "2 min")
        XCTAssertNotEqual(work.headline, "How I did it")
    }
    func testPersonsOwnMessageSplitsAJobsRows() {
        let entries: [HistoryEntry] = [job[0], job[1], job[2],
            .init(id: "u2", kind: .user, text: "Only nonstop flights"), job[5], job[6], job[7]]
        let rows = ReplyWorkLayout.rows(entries)
        XCTAssertEqual(rows.map(\.id), ["u", "work-n1", "u2", "work-n2", "a2"])
        XCTAssertFalse(works(rows)[0].answered, "the work before the person's message has no answer of its own")
        XCTAssertTrue(works(rows)[1].answered)
    }
    func testRecapWithoutALabelSaysWhatTheStepsAddUpTo() throws {
        var entries = job
        entries[7].doneLabel = nil
        let work = try XCTUnwrap(works(ReplyWorkLayout.rows(entries)).first)
        XCTAssertEqual(work.headline, "Searched the web, ran a command, read a file…")
    }
    func testStopSaysWhyAndUnansweredSaysWhatItDid() throws {
        var failed = try XCTUnwrap(works(ReplyWorkLayout.rows(Array(job.prefix(3)), failed: true)).first)
        XCTAssertTrue(failed.failed)
        XCTAssertEqual(failed.headline, "Stopped before it finished")
        var info = try XCTUnwrap(WorkInfo(json: ["run_id": "r", "status": "failed"]))
        info.failureReason = "The airline site wouldn't load"
        failed = ReplyWorkLayout.live(failed, job: info)
        XCTAssertEqual(failed.headline, "The airline site wouldn't load")
        let quiet = try XCTUnwrap(works(ReplyWorkLayout.rows(Array(job.prefix(3)))).first)
        XCTAssertFalse(quiet.answered)
        XCTAssertEqual(quiet.headline, "Searched the web, ran a command")
    }
    func testDurationReadsTheWayAPersonSaysIt() {
        XCTAssertEqual(ReplyWork.durationText(0.4), "1 s")
        XCTAssertEqual(ReplyWork.durationText(40), "40 s")
        XCTAssertEqual(ReplyWork.durationText(125), "2 min")
        XCTAssertEqual(ReplyWork.durationText(474), "8 min", "7.9 minutes reads as 8")
        XCTAssertEqual(ReplyWork.durationText(3_900), "1 h 5 min")
        XCTAssertEqual(ReplyWork.durationText(7_200), "2 h")
    }
    func testServerFieldsDecode() throws {
        let tools = try XCTUnwrap(HistoryEntry(json: ["id": "t", "kind": "tools", "resumed": true,
                                                      "items": [["id": "1", "kind": "run", "text": "Ran a command", "status": "done"]]]))
        XCTAssertTrue(tools.resumed)
        let answer = try XCTUnwrap(HistoryEntry(json: ["id": "a", "kind": "assistant", "text": "Done.", "done_label": "Weather checked"]))
        XCTAssertEqual(answer.doneLabel, "Weather checked")
        let old = try XCTUnwrap(HistoryEntry(json: ["id": "a", "kind": "assistant", "text": "Done."]))
        XCTAssertNil(old.doneLabel)
    }
}
