import XCTest
@testable import SpeakeasyCore

/// SPK-649: a paused-call notice resumes the call only from its explicit "Resume call" action.
final class NoticeClickTests: XCTestCase {
    private let defaultAction = "com.apple.UNNotificationDefaultActionIdentifier"

    func testClickingAPausedNoticeBodyOpensHomeAndDoesNotResume() {
        XCTAssertEqual(NoticeClick.route(category: NoticeClick.pausedCategory, action: defaultAction), .openHome)
    }

    func testTheResumeCallActionResumes() {
        XCTAssertEqual(NoticeClick.route(category: NoticeClick.pausedCategory, action: NoticeClick.resumeAction), .resumeCall)
    }

    func testOtherNoticesNeverResume() {
        XCTAssertEqual(NoticeClick.route(category: "", action: defaultAction), .openHome)
        XCTAssertEqual(NoticeClick.route(category: NoticeClick.pluginUpdateCategory, action: defaultAction), .openSettingsAbout)
        // A stray Resume id on a non-paused notice is still not a call.
        XCTAssertEqual(NoticeClick.route(category: "", action: NoticeClick.resumeAction), .openHome)
    }
}
