import XCTest
@testable import SpeakeasyCore

/// SPK-642: Telegram/Discord chats lead with where they live; the session title is the smaller line.
/// Invented servers, channels and topics.
final class ChatPlaceTests: XCTestCase {
    func testAChatsRowLeadsWithItsPlaceAndKeepsTheTitleAsTheTopic() throws {
        let row = try XCTUnwrap(HistorySession(json: [
            "id": "tg1", "title": "Freezer life of lemon curd", "source": "telegram", "source_label": "Telegram · Errands",
            "place_name": "Errands", "place_detail": "Telegram", "platform": "telegram"]))
        XCTAssertEqual(row.rowTitle, "Errands")
        XCTAssertEqual(row.topicLine, "Freezer life of lemon curd")
        XCTAssertEqual(row.whereLabel, "Telegram")
        XCTAssertEqual(row.place?.symbol, "paperplane.fill")
        XCTAssertEqual(row.place?.spoken, "Errands on Telegram")
    }

    func testADiscordThreadNamesItsChannelAndServer() throws {
        let row = try XCTUnwrap(HistorySession(json: [
            "id": "d1", "title": "Kiln temps", "source": "discord", "source_label": "Discord · #research › Q3 kiln plan",
            "place_name": "#research › Q3 kiln plan", "place_detail": "Discord · Lantern Works", "platform": "discord"]))
        XCTAssertEqual(row.rowTitle, "#research › Q3 kiln plan")
        XCTAssertEqual(row.whereLabel, "Discord · Lantern Works")
        XCTAssertEqual(row.place?.symbol, "number")
        XCTAssertEqual(HistoryList.symbol(for: "discord"), "number")      // the Mac list's mark, as on the phone
        XCTAssertEqual(HistoryList.symbol(for: "telegram"), "paperplane")
    }

    func testOlderPluginsAndUnnamedChatsKeepTodaysTitle() throws {
        let old = try XCTUnwrap(HistorySession(json: [
            "id": "tg2", "title": "Teapot descaling", "source": "telegram", "source_label": "Telegram"]))
        XCTAssertNil(old.place)
        XCTAssertEqual(old.rowTitle, "Teapot descaling")
        XCTAssertNil(old.topicLine)
        XCTAssertEqual(old.whereLabel, "Telegram")
        // A plugin that knows the platform but no name (a topic Hermes names after its session).
        let unnamed = try XCTUnwrap(HistorySession(json: [
            "id": "tg3", "title": "Teapot descaling", "source": "telegram", "source_label": "Telegram",
            "place_detail": "Telegram", "platform": "telegram"]))
        XCTAssertNil(unnamed.place)
        XCTAssertEqual(unnamed.rowTitle, "Teapot descaling")
    }

    func testATopicThatOnlyRepeatsThePlaceIsNotShownTwice() {
        let place = ChatPlace(name: "Weekly menu", detail: "Telegram", platform: "telegram")
        XCTAssertNil(place.topic("Weekly Menu"))
        XCTAssertNil(place.topic("Untitled conversation"))
        XCTAssertEqual(place.topic("Soup for twelve"), "Soup for twelve")
    }

    func testTheChatPageCarriesItsPlace() throws {
        let c = try XCTUnwrap(HistoryConversation(json: ["session": [
            "id": "tg1", "title": "Freezer life of lemon curd", "source": "telegram", "source_label": "Telegram · Errands",
            "place_name": "Errands", "place_detail": "Telegram", "platform": "telegram", "entries": []]]))
        XCTAssertEqual(c.place?.name, "Errands")
        XCTAssertEqual(c.place?.topic(c.title), "Freezer life of lemon curd")
    }
}
