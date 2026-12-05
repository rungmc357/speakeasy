import AppKit
import SpeakeasyClient
import SpeakeasyCore
import SwiftUI

// SPK-675 (Mac matches the iPhone's SPK-648): card → panel → thread. A click anywhere on a Home card,
// widget, Work card or running row opens that card's panel (never straight to the conversation).
// The panel holds the card with its decision, every card of the answer and the job's whole written
// answer, scrolled to read. Its bottom handle (the Mac's stand-in for the iPhone's swipe up) opens
// the conversation at the top of the latest reply, under a "New" divider. Same look as the iPhone's
// panel today; no restyle.

/// Which card's panel is open over Home (one at a time).
@MainActor
final class MacCardPanelModel: ObservableObject {
    static let shared = MacCardPanelModel()
    @Published var item: NowItem?

    func present(_ item: NowItem) { self.item = item }
    func close() { item = nil }

    /// A widget's panel: the Home item it stands for, or one made from the widget itself.
    static func item(for widget: HomeStackItem, home: NowItem?) -> NowItem {
        if let home { return home }
        let kind: NowItem.Kind = switch widget.kind {
        case .decision: .question
        case .stopped: .stopped
        case .result, .unknown: .newAnswer
        }
        return NowItem(id: widget.itemID ?? widget.id, kind: kind, sessionID: widget.source.sessionID,
                       runID: widget.runID ?? widget.source.runID, title: widget.title, line: widget.line,
                       finishedAt: widget.at ?? widget.addedAt)
    }
}

/// The conversation's landing (step three): the next session page opened from a panel lands on the
/// top of its latest reply, marked New. Kept here, not in the page's own state, because the page can
/// be drawn again while its conversation loads.
@MainActor
final class MacSessionLanding: ObservableObject {
    static let shared = MacSessionLanding()
    private var armed: (session: String, at: Date)?
    /// The session just armed (an already-open page re-lands when its own session is armed).
    @Published private(set) var armedSession: String?
    /// The reply marked New, by session (stays while that page is open).
    @Published private(set) var newReply: [String: String] = [:]
    /// The reply whose soft highlight is on (it fades once read).
    @Published var highlighted: String?

    func arm(_ session: String) { armed = (session, Date()); armedSession = session }

    /// The last landing (smoke checks read it): which session, on which message, and whether as news.
    @Published private(set) var last: (session: String, message: String, new: Bool)?

    /// Whether the page for *session* was opened from a card's panel just now.
    func isArmed(_ session: String) -> Bool {
        guard let armed, armed.session == session else { return false }
        return Date().timeIntervalSince(armed.at) < 10
    }

    func landed(_ session: String, on message: String) {
        last = (session, message, true)
        newReply = [session: message]
    }

    /// Any other page opening clears the New marks (a later open of the same chat isn't news).
    func opened(_ session: String?) {
        guard let session, isArmed(session) else { newReply = [:]; highlighted = nil; return }
        newReply = newReply.filter { $0.key == session }
    }

    /// The message to land on in a drawn thread.
    static func target(_ messages: [HistoryThreadMessage]) -> String? {
        ThreadLanding.reply(messages.map { m in
            (m.id, m.role == .user ? .user : m.role == .assistant ? .assistant : .other)
        })
    }
}

struct MacCardPanel: View {
    let item: NowItem
    @ObservedObject var now: MacNowModel
    @ObservedObject var store: HistoryStore
    var close: () -> Void
    @State private var info: WorkInfo?
    @State private var loaded = false
    @Environment(\.cardStyle) private var look

    /// The item as the latest poll has it (a question answered in the panel turns to working).
    private var live: NowItem { now.visible.first { $0.id == item.id } ?? item }
    private var hasThread: Bool { item.sessionID != nil || info?.sessionID != nil || item.runID != nil }
    private var cards: [ViewCard] {
        let views = info?.views ?? item.runID.flatMap { now.demoCards[$0] }.map { [$0] } ?? []
        return views.filter { $0.kind != "question" }
    }
    private var answer: String? {
        let full = info?.result?.full ?? info?.result?.spoken ?? item.runID.flatMap { now.demoFull[$0] }
        return CardPanelRules.shownAnswer(full: full, line: item.runID == nil ? item.line : "", title: item.title)
    }
    /// SPK-749: the task's earlier results, from its Home stack card (on Home or on Work).
    private var earlier: [HomeStackItem.Earlier] {
        #if DEBUG
        if let demo = MacEarlierResults.demo[item.id] { return demo }
        #endif
        guard let stack = now.home?.widgetStack() else { return [] }
        let mine = (stack.items + stack.onWork).first { $0.itemID == item.id || ($0.runID != nil && $0.runID == item.runID) }
        return (mine?.earlier ?? []).filter { $0.runID != item.runID }
    }

    var body: some View {
        VStack(spacing: 0) {
            // The card itself carries the title: the top row is where it came from, and Done.
            HStack(alignment: .firstTextBaseline) {
                Text(sourceLine).font(.footnote.weight(.semibold)).foregroundStyle(look.secondary)
                    .accessibilityIdentifier("mac-panel-source")
                Spacer(minLength: 12)
                Button("Done", action: close).keyboardShortcut(.cancelAction)
                    .accessibilityIdentifier("mac-panel-done")
            }
            .padding(.horizontal, 20).padding(.top, 16).padding(.bottom, 10)
            ScrollView {
                VStack(alignment: .leading, spacing: 14) {
                    // The card and its decision (its answer pills answer in place); the whole-card click
                    // is off inside the panel.
                    MacNowCard(item: live, now: now, inPanel: true) {}
                    ForEach(Array(cards.enumerated()), id: \.offset) { _, card in
                        if EmailCardInfo(card) != nil, let run = item.runID {
                            // An email keeps its own Send · Edit · Copy (the same posted result as Home's).
                            MacPostedResult(item: live, runID: run, now: now)
                                .accessibilityIdentifier("mac-panel-card-\(card.kind)")
                        } else {
                            ViewCardView(card).cardSurface(look).modifier(CardCopyMenu(card: card))
                                .accessibilityElement(children: .contain)
                                .accessibilityIdentifier("mac-panel-card-\(card.kind)")
                        }
                    }
                    if let answer {
                        VStack(alignment: .leading, spacing: 8) {
                            Text("Full answer").font(.footnote.weight(.semibold)).foregroundStyle(look.secondary)
                                .accessibilityAddTraits(.isHeader)
                            MacAnswerBlocks(text: answer)
                        }
                        .padding(.top, 6)
                        .accessibilityElement(children: .contain)
                        .accessibilityIdentifier("mac-panel-full-response")
                    } else if !loaded, item.runID != nil, now.demo == nil {
                        ProgressView().controlSize(.small).frame(maxWidth: .infinity)
                    }
                    // SPK-749: what earlier jobs in this conversation brought back, now that a
                    // follow-up's card replaced theirs on Home (SPK-730).
                    if !earlier.isEmpty {
                        MacEarlierResults(earlier: earlier, now: now)
                    }
                }
                .padding(.horizontal, 20).padding(.bottom, 16)
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            .accessibilityIdentifier("mac-panel-scroll")
            if hasThread { MacPanelThreadHandle { openThread() } }
        }
        .frame(minWidth: 520, idealWidth: 560, maxWidth: 720, minHeight: 420, idealHeight: 620, maxHeight: 900)
        .background(HomeCanvasView(strength: HomeCanvas.homeStrength))
        .homeGlassCards()
        .tint(HomeAccent.brass)
        .task(id: item.runID) { await load() }
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("mac-panel")
    }

    /// Where it came from and when its data is from: "Telegram · 1:44 PM".
    private var sourceLine: String {
        let when = item.asOf ?? item.finishedAt ?? item.updatedAt ?? item.startedAt
        let time = when.map { d -> String in
            let f = DateFormatter(); f.locale = Locale(identifier: "en_US")
            f.dateFormat = Calendar.current.isDateInToday(d) ? "h:mm a" : "MMM d, h:mm a"
            return f.string(from: d)
        }
        return [item.sourceLabel ?? "Hermes", time].compactMap { $0 }.joined(separator: " \u{00B7} ")
    }

    private func load() async {
        defer { loaded = true }
        guard now.demo == nil, let run = item.runID, let api = now.api() else { return }
        if let got = try? await api.work(runID: run) { info = got }
    }

    /// Step three: the panel closes and the conversation opens at the top of the latest reply.
    private func openThread() {
        guard let sid = item.sessionID ?? info?.sessionID else { close(); return }
        MacSessionLanding.shared.arm(sid)
        close()
        store.open(sid)
    }
}

/// SPK-749: "Earlier in this conversation": each earlier job's pictures and cards, newest first,
/// with its title and time, under the current answer. Loaded per run, as the panel loads its own.
struct MacEarlierResults: View {
    let earlier: [HomeStackItem.Earlier]
    @ObservedObject var now: MacNowModel
    @Environment(\.cardStyle) private var look
    #if DEBUG
    /// Smoke checks: Home item id -> its earlier results (their cards come from `now.demoCards`).
    @MainActor static var demo: [String: [HomeStackItem.Earlier]] = [:]
    #endif

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text("Earlier in this conversation").font(.footnote.weight(.semibold)).foregroundStyle(look.secondary)
                .accessibilityAddTraits(.isHeader)
            ForEach(earlier) { e in MacEarlierResult(earlier: e, now: now) }
        }
        .padding(.top, 10)
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("mac-panel-earlier")
    }
}

private struct MacEarlierResult: View {
    let earlier: HomeStackItem.Earlier
    @ObservedObject var now: MacNowModel
    @State private var info: WorkInfo?
    @State private var failed = false
    @Environment(\.cardStyle) private var look

    private var cards: [ViewCard] {
        let views = info?.views ?? now.demoCards[earlier.runID].map { [$0] } ?? []
        return views.filter { $0.kind != "question" }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                Text(AgentMarkdown.attributed(earlier.title)).font(.subheadline.weight(.medium)).foregroundStyle(look.ink)
                    .lineLimit(2)
                Spacer(minLength: 6)
                if let when = EarlierResultTime.text(earlier.at) {
                    Text(when).font(.footnote).foregroundStyle(look.faint).lineLimit(1).fixedSize()
                }
            }
            if let info, !info.images.isEmpty {
                PictureGallery(images: info.images, identity: earlier.runID) { number in
                    try? await now.api()?.image(runID: earlier.runID, index: number)
                }
            }
            ForEach(Array(cards.enumerated()), id: \.offset) { _, card in
                // The card draws its own surface (a second `.cardSurface` boxed it twice).
                ViewCardView(card).modifier(CardCopyMenu(card: card))
                    .accessibilityElement(children: .contain)
                    .accessibilityIdentifier("mac-panel-earlier-card-\(card.kind)")
            }
            if failed {
                Button("Couldn't load this one. Try again") { Task { await load() } }.buttonStyle(.link)
            }
        }
        .task(id: earlier.runID) { await load() }
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("mac-panel-earlier-\(earlier.runID)")
    }

    private func load() async {
        guard now.demo == nil, info == nil, let api = now.api() else { return }
        failed = false
        do { info = try await api.work(runID: earlier.runID) } catch { failed = true }
    }
}

/// The panel's bottom handle into the conversation (the iPhone's swipe up; a click on the Mac, or ⌘↑).
struct MacPanelThreadHandle: View {
    let open: () -> Void
    @Environment(\.cardStyle) private var look
    var body: some View {
        Button(action: open) {
            VStack(spacing: 5) {
                Capsule().fill(Color.primary.opacity(0.25)).frame(width: 36, height: 5)
                Label("Open the conversation", systemImage: "chevron.up")
                    .font(.footnote.weight(.semibold)).foregroundStyle(look.secondary)
            }
            .frame(maxWidth: .infinity, minHeight: 50)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .keyboardShortcut(.upArrow, modifiers: .command)
        .background(.bar)
        .overlay(alignment: .top) { Rectangle().fill(look.hairline).frame(height: 0.5) }
        .help("Open the conversation at the latest reply (⌘↑)")
        .accessibilityLabel("Open the conversation")
        .accessibilityIdentifier("mac-panel-thread-handle")
    }
}

/// The job's whole written answer: paragraphs through the one agent renderer, code in its box.
struct MacAnswerBlocks: View {
    let text: String
    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            ForEach(Array(MessageBlock.split(text).enumerated()), id: \.offset) { _, block in
                switch block {
                case .text(let s):
                    Text(AgentMarkdown.attributed(s)).font(.body).textSelection(.enabled)
                        .fixedSize(horizontal: false, vertical: true)
                case .code(let code, let language):
                    HistoryCodeBlock(code: code, language: language)
                }
            }
        }
    }
}

// MARK: - The landed thread's marks

/// "New" over the reply you haven't read yet.
struct MacSessionNewDivider: View {
    var body: some View {
        HStack(spacing: 8) {
            Rectangle().fill(HomeAccent.brass.opacity(0.55)).frame(height: 1)
            Text("New").font(.caption2.weight(.bold)).foregroundStyle(HomeAccent.brass)
            Rectangle().fill(HomeAccent.brass.opacity(0.55)).frame(height: 1).frame(width: 24)
        }
        .frame(maxWidth: .infinity)
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("New messages")
        .accessibilityIdentifier("session-new-divider")
    }
}

/// A soft wash behind the new reply that fades once it has been read.
struct MacSessionReplyHighlight: ViewModifier {
    let on: Bool
    func body(content: Content) -> some View {
        content.background(
            RoundedRectangle(cornerRadius: 14, style: .continuous)
                .fill(HomeAccent.brass.opacity(on ? 0.12 : 0))
                .padding(.horizontal, -8).padding(.vertical, -4)
                .allowsHitTesting(false)
        )
    }
}
