import XCTest
import SpeakeasyCore

final class HomeEchoTests: XCTestCase {
    func testPostAndEventsInEitherOrder() throws {
        let response = try XCTUnwrap(HomeChatReply(json: ["ok": true, "action": "pending",
            "message": ["id": "m:first", "kind": "message", "role": "user", "text": "Check\n  layout", "client_id": "first", "at": 10],
            "reply": ["id": "m:ack", "kind": "message", "role": "assistant", "text": "Checking the layout.", "at": 11]]))
        XCTAssertEqual(response.action, .pending)
        let snapshot = NowStream(entries: [try XCTUnwrap(response.message), try XCTUnwrap(response.reply)])
        for eventFirst in [true, false] {
            var local = HomeEcho()
            local.begin(id: "first", text: "Check\n  layout")
            XCTAssertEqual(local.display(over: nil)?.entries.map(\.text), ["Check\n  layout"])
            let early = eventFirst ? snapshot : NowStream()
            local.reconcile(early)
            local.admit(id: "first", response: response, snapshot: early)
            XCTAssertEqual(local.display(over: early), snapshot)
            local.begin(id: "next", text: "Check spacing too")
            local.reconcile(snapshot)
            XCTAssertEqual(local.display(over: snapshot)?.entries.map(\.id), ["m:first", "m:ack", "local:next"])
            local.remove(id: "next")
            XCTAssertEqual(local.display(over: snapshot), snapshot)
            XCTAssertNil(local.display(over: nil))
        }
    }
}
