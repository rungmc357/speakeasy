import XCTest
@testable import SpeakeasyCore

/// SPK-698 fail-before/pass-after probe (old APIs only): the real shape work → in-between reply → more work.
final class SPK698ShapeProbeTests: XCTestCase {
    func testInBetweenReplyNeverMarksTheRunningJobDone() {
        var status = HistoryEntry(id: "n2", kind: .assistant, text: "Comparing the fares")
        status.narration = true
        let entries: [HistoryEntry] = [
            .init(id: "u", kind: .user, text: "Find me a flight"),
            .init(id: "t1", kind: .tools, tools: [.init(id: "1", kind: .run, text: "Ran a command", tool: "terminal")]),
            .init(id: "a1", kind: .assistant, text: "Kicked it off; more in a minute."),
            status,
            .init(id: "t2", kind: .tools, tools: [.init(id: "1", kind: .run, text: "Ran a command", tool: "terminal")])]
        let works = ReplyWorkLayout.rows(entries, running: true).compactMap(\.work)
        XCTAssertEqual(works.count, 1, "one row per job")
        XCTAssertFalse(works.contains { $0.answered && !$0.running }, "no row reads done while the job runs")
    }
    func testWaitingTurnKeepsInBetweenReplyVisible() {
        let entries: [HistoryEntry] = [
            .init(id: "u", kind: .user, text: "Find me a flight"),
            .init(id: "t1", kind: .tools, tools: [.init(id: "1", kind: .run, text: "Ran a command", tool: "terminal")]),
            .init(id: "a1", kind: .assistant, text: "Kicked it off; I'll tell you when it's back.")]
        let rows = ReplyWorkLayout.rows(entries, running: true)
        XCTAssertEqual(rows.compactMap(\.entry).map(\.id), ["u", "a1"])
        XCTAssertEqual(rows.compactMap(\.work).first?.running, true)
    }
}
