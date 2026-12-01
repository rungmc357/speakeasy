import XCTest
@testable import SpeakeasyClient
@testable import SpeakeasyCore

/// Mac matches iPhone (phase 1): Home's label, answers, accent and gradient come from one shared
/// place, with the iPhone's values (`WidgetIdentity`/`WidgetLabel`, `NowCard.approvalPills`,
/// `Theme.accent`, `Theme.canvasBlobs`, `HomeGlass`). The Mac's own Home card said "Deny", led
/// with a bare title and used `BrandPalette.brass`'s older light brass; these pin the iPhone's.
final class HomeLookParityTests: XCTestCase {
    private func item(_ kind: NowItem.Kind, question: NowQuestion? = nil, source: String? = nil) -> NowItem {
        var i = NowItem(id: "x", kind: kind, title: "Desk hunt", line: "Three desks fit")
        i.question = question
        i.sourceLabel = source
        return i
    }

    func testLabelsSayWhatTheCardIsThenWhetherItNeedsYou() {
        let things = NowQuestion(shape: .things, prompt: "Which?", options: [
            .init(id: "a", text: "Oakline", image: "https://example.invalid/a.jpg")])
        XCTAssertEqual(HomeCardLabel.text(item(.question, question: things)), "Choice · Needs you")
        XCTAssertEqual(HomeCardLabel.text(item(.question, question: NowQuestion(shape: .words, prompt: "?"))), "Question · Needs you")
        XCTAssertEqual(HomeCardLabel.text(item(.question, question: NowQuestion(shape: .approval, prompt: "Run?"))), "Approval · Needs your OK")
        XCTAssertEqual(HomeCardLabel.text(item(.stopped)), "Job · Stopped")
        XCTAssertEqual(HomeCardLabel.text(item(.working)), "Job · Working")
        XCTAssertEqual(HomeCardLabel.text(item(.newAnswer)), "Answer · Done")
        XCTAssertEqual(HomeCardLabel.text(item(.seenAnswer, source: "Discord")), "Discord · Done")
        XCTAssertEqual(HomeCardLabel.text(item(.newAnswer, source: "Speakeasy")), "Answer · Done")
        XCTAssertTrue(HomeCardLabel.identity(item(.question, question: things)).brass)
        XCTAssertFalse(HomeCardLabel.identity(item(.stopped)).brass)
    }

    func testApprovalAnswersUseTheIPhoneWordsAndOrder() {
        let plain = NowQuestion(shape: .approval, prompt: "Run rsync?", approvalChoices: ["once", "session", "deny"])
        XCTAssertEqual(HomeApproval.answers(plain).map(\.title), ["Allow once", "Allow for this chat", "Don't allow"])
        XCTAssertEqual(HomeApproval.answers(plain).map(\.choice), ["once", "session", "deny"])
        XCTAssertEqual(HomeApproval.answers(plain).map(\.prominent), [true, false, false])
        let task = NowQuestion(shape: .approval, prompt: "Send it?", options: [.init(id: "send", text: "Send the email")],
                               approvalChoices: ["once", "deny"], approveOptionID: "send")
        XCTAssertEqual(HomeApproval.answers(task).map(\.title), ["Send the email", "Don't"])
    }

    func testRunningRowsShowOneTimeAndTheStep() {
        let start = Date(timeIntervalSince1970: 1_000_000)
        var a = NowItem(id: "a", kind: .working, title: "Sort this week's photos", line: "Grouping 214 photos by place · 12 min", startedAt: start)
        a.idleSeconds = 10
        var b = NowItem(id: "b", kind: .working, title: "Desk hunt", line: "No new steps · 7 min", startedAt: start, idleSeconds: 7 * 60)
        b.steps = [NowStep(text: "Compared three desks", kind: "tool")]
        let rows = HomeRunning.rows([a, b], now: start.addingTimeInterval(12 * 60))
        XCTAssertEqual(rows[0].time, "12 min")
        XCTAssertEqual(rows[0].step, "Grouping 214 photos by place", "no second time in the step")
        XCTAssertFalse(rows[0].quiet)
        XCTAssertEqual(rows[1].time, "Quiet 7 min")
        XCTAssertEqual(rows[1].step, "Compared three desks", "an idle line gives way to the last real step")
        XCTAssertTrue(rows[1].quiet)
        XCTAssertTrue(HomeRunning.showsRows(count: 3, expanded: false))
        XCTAssertFalse(HomeRunning.showsRows(count: 4, expanded: false))
        XCTAssertEqual(HomeRunning.collapsedTitle(4), "4 running")
    }

    func testAccentAndGradientAreTheIPhones() {
        XCTAssertEqual(HomeAccent.lightHex, 0x6b430b, "iPhone Theme.accent, light (B73-25)")
        XCTAssertEqual(HomeAccent.darkHex, 0xd4a24c, "iPhone Theme.accent, dark")
        XCTAssertEqual(HomeCanvas.homeStrength, 0.7)
        XCTAssertEqual(HomeCanvas.otherPagesStrength, 0.55)
        XCTAssertEqual(HomeCanvas.blobs(dark: false).map(\.name), ["blue", "sage", "peach"])
        XCTAssertEqual(HomeCanvas.blobs(dark: false)[0], .init(name: "blue", r: 0.76, g: 0.83, b: 0.92, a: 0.95))
        XCTAssertEqual(HomeCanvas.blobs(dark: true)[2], .init(name: "peach", r: 0.27, g: 0.19, b: 0.12, a: 0.50))
        XCTAssertEqual(HomeGlass.style.name, "homeGlass")
        XCTAssertEqual(HomeGlass.look(reduceTransparency: true, increaseContrast: false).name, "clean")
        XCTAssertEqual(HomeGlass.look(reduceTransparency: false, increaseContrast: false).name, "homeGlass")
    }
}
