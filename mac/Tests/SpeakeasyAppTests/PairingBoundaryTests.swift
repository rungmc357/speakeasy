import XCTest
import SpeakeasyCore
import SpeakeasyClient
@testable import Speakeasy

@MainActor
final class PairingBoundaryTests: XCTestCase {
    func testRotationCancelsPendingWorkAndIsolatesLateCompletion() async throws {
        let window = HistoryWindowController()
        let first = try XCTUnwrap(ServerClient(config: AppConfig(serverURL: AppConfig.localServerURL, deviceToken: "first")))
        let second = try XCTUnwrap(ServerClient(config: AppConfig(serverURL: AppConfig.localServerURL, deviceToken: "second")))
        window.bindHistory(to: first)
        let old = window.store
        old.drafts["new"] = "Orchid"
        old.searchText = "Orchid"
        old.attachments.demoAdd(URL(fileURLWithPath: "/fixture.png"))
        window.bindHistory(to: first)
        XCTAssertTrue(window.store === old)
        XCTAssertTrue(old.attachments.api() === first)
        var resume: CheckedContinuation<Void, Never>?
        let pending = old.sessionTask {
            await withCheckedContinuation { resume = $0 }
            // Simulate an uncooperative completion retaining the retired object.
            old.drafts["new"] = "Late reply"
        }
        for _ in 0..<100 where resume == nil { await Task.yield() }
        let gate = try XCTUnwrap(resume)
        window.bindHistory(to: second)
        XCTAssertTrue(pending.isCancelled)
        XCTAssertNil(old.backend); XCTAssertNil(old.attachments.api())
        XCTAssertTrue(old.attachments.isEmpty); XCTAssertTrue(old.drafts.isEmpty)
        gate.resume(); await pending.value
        XCTAssertFalse(window.store === old)
        XCTAssertTrue(window.store.searchText.isEmpty); XCTAssertTrue(window.store.drafts.isEmpty)
        XCTAssertTrue(window.store.attachments.api() === second)
        XCTAssertTrue((window.store.backend as? LiveHistoryBackend)?.api === second)
        window.bindHistory(to: nil)
        XCTAssertNil(window.store.backend); XCTAssertNil(window.store.attachments.api())
    }
}
