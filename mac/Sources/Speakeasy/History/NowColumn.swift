import AppKit
import SpeakeasyClient
import SpeakeasyCore
import SwiftUI

/// Home on the Mac (SPK-124 phase 4b): the main window's middle column, between the sidebar and the
/// conversation. The same `GET /voice/now` list as the iPhone and iPad, in the plugin's order, under
/// its header sentence. Clicking a card opens its conversation beside it; a question's choices
/// answer in place. The menu bar glyph gets its dot while a question waits.
@MainActor
final class MacNowModel: ObservableObject {
    static let shared = MacNowModel()

    @Published private(set) var home: NowHome?
    @Published private(set) var failed = false
    /// Answered or set aside here: hidden until the next fetch agrees.
    @Published private(set) var hidden: Set<String> = []
    /// The app's API (nil before pairing); replaced by the demo in screenshots.
    var api: () -> ServerClient? = { nil }
    var demo: NowHome?
    /// The menu bar's dot: a question is waiting.
    var onQuestions: (Int) -> Void = { _ in }
    private var loop: Task<Void, Never>?
    @Published var echo = HomeEcho()
    var displayedStream: NowStream? { echo.display(over: home?.stream) }
    private var eventRefresh: Task<Void, Never>?
    private var refreshAgain = false
    private var generation = 0

    func changed(revision: Int?) {
        guard demo == nil, revision == nil || revision != home?.rev else { return }
        if eventRefresh != nil { refreshAgain = true; return }
        eventRefresh = Task { [weak self] in
            guard let self else { return }
            repeat {
                self.refreshAgain = false
                await self.refresh()
                guard !Task.isCancelled else { return }
            } while self.refreshAgain
            self.eventRefresh = nil
        }
    }

    var visible: [NowItem] { pendingItems + (home?.items ?? []).filter { !hidden.contains($0.id) } }

    // MARK: Started from Home's composer (SPK-198)

    /// Something sent from Home's composer: a working card at once, until Home's own list carries
    /// its task or chat (or a minute passes: then Home's list is the truth).
    struct Pending: Equatable {
        let id: String
        let title: String
        let at: Date
        var runID: String?
        var sessionID: String?
    }
    @Published private(set) var pending: [Pending] = []
    nonisolated static let pendingKeptS: TimeInterval = 60

    func addPending(id: String, title: String, now: Date = Date()) {
        withAnimation(.spring(response: 0.42, dampingFraction: 0.9)) {
            pending.insert(Pending(id: id, title: title, at: now), at: 0)
        }
    }

    func pendingStarted(id: String, runID: String?, sessionID: String?) {
        guard let i = pending.firstIndex(where: { $0.id == id }) else { return }
        pending[i].runID = runID
        pending[i].sessionID = sessionID
        prunePending()
    }

    func dropPending(_ id: String) { withAnimation { pending.removeAll { $0.id == id } } }

    func prunePending(now: Date = Date()) {
        let keep = Self.unmatched(pending, items: home?.items ?? [], now: now, demo: demo != nil)
        if keep != pending { pending = keep }
    }

    nonisolated static func unmatched(_ pending: [Pending], items: [NowItem], now: Date, demo: Bool = false) -> [Pending] {
        pending.filter { p in
            if !demo && now.timeIntervalSince(p.at) > pendingKeptS { return false }
            return !items.contains { item in
                (p.runID != nil && item.runID == p.runID) || (p.sessionID != nil && item.sessionID == p.sessionID)
            }
        }
    }

    private var pendingItems: [NowItem] {
        pending.map { p in
            NowItem(id: "pending:" + p.id, kind: .working, sessionID: p.sessionID, runID: p.runID, title: p.title,
                    line: "Getting started", startedAt: p.at)
        }
    }

    func start() {
        guard loop == nil else { return }
        loop = Task { [weak self] in
            while !Task.isCancelled {
                await self?.refresh()
                try? await Task.sleep(nanoseconds: 20_000_000_000)
            }
        }
    }

    func stop() {
        loop?.cancel(); loop = nil
        eventRefresh?.cancel(); eventRefresh = nil
        generation += 1
        echo = HomeEcho()
    }

    func refresh() async {
        if let demo { home = demo; return }
        guard let api = api() else { return }
        generation += 1
        let request = generation
        do {
            let fresh = try await api.now()
            guard !Task.isCancelled, request == generation, self.api() === api else { return }
            echo.reconcile(fresh.stream)
            home = fresh; failed = false; hidden = []
            prunePending()
            onQuestions(fresh.counts.needsYou)
        } catch {
            if request == generation && !Task.isCancelled { failed = true }
        }
    }

    @Published var responseError: String?

    private func respond(_ item: NowItem, line: String, _ send: @escaping (ServerClient) async throws -> Void) {
        let original = home?.items.first { $0.id == item.id }
        if let index = home?.items.firstIndex(where: { $0.id == item.id }) {
            home?.items[index].kind = .working
            home?.items[index].line = line
            home?.items[index].question = nil
            if let entry = home?.stream?.entries.firstIndex(where: { $0.itemID == item.id && $0.kind == .card }) {
                home?.stream?.entries[entry].widget = .confirmed
            }
        }
        if demo != nil { demo = home; return }
        Task {
            do {
                guard let api = api() else { throw URLError(.notConnectedToInternet) }
                try await send(api); await refresh()
            } catch {
                if let original, let index = home?.items.firstIndex(where: { $0.id == item.id }) { home?.items[index] = original }
                responseError = "That didn't go through. Try again."
            }
        }
    }
    func retry(_ item: NowItem) {
        respond(item, line: "Trying again…") { try await $0.nowRetry(item) }
    }

    func answer(_ item: NowItem, option: NowQuestion.Option) {
        respond(item, line: "You chose \u{201C}\(option.text)\u{201D}. Continuing…") { try await $0.nowAnswer(item.id, optionID: option.id) }
    }

    func approve(_ item: NowItem, choice: String) {
        respond(item, line: choice == "deny" ? "You didn't allow this." : "Allowed. Continuing…") { try await $0.nowApproval(item.id, choice: choice) }
    }

    // MARK: The widget stack (SPK-654)

    /// Stack items dismissed here (the x, or right-click Dismiss): the waiting one inside its Undo
    /// window, and every one hidden until the server has it. A refresh never brings them back early.
    @Published private(set) var dismissals = HomeDismissUndo<HomeStackItem>()
    /// The Undo window, as on the iPhone (`NowStore.stackUndoSeconds`).
    nonisolated(unsafe) static var stackUndoSeconds: Double = 5
    private var stackUndoTask: Task<Void, Never>?
    /// The dismissal waiting in its Undo window (Home shows "Moved to Work · Undo" under the stack).
    var stackUndo: HomeStackItem? { dismissals.waiting }
    /// Each finished job's result card (the one Home's widget draws), by run.
    @Published private(set) var resultCards: [String: ViewCard] = [:]
    /// Screenshots: the result cards to draw, by run (no server).
    var demoCards: [String: ViewCard] = [:]
    /// Screenshots and smoke checks: each run's whole written answer for its panel (SPK-675; no server).
    var demoFull: [String: String] = [:]
    private var loadingCards: Set<String> = []

    /// Home's stack as shown: the plugin's (or one worked out from an older plugin's items), less
    /// what was dismissed here and what the current exchange already shows in place.
    var stackItems: [HomeStackItem] {
        guard let home, home.stream != nil else { return [] }
        return home.widgetStack().items.filter { !dismissals.hidden.contains($0.id) && !($0.itemID.map(hidden.contains) ?? false) }
    }

    func loadResultCard(_ run: String) async {
        if let card = demoCards[run] { if resultCards[run] == nil { resultCards[run] = card }; return }
        guard demo == nil, resultCards[run] == nil, !loadingCards.contains(run), let api = api() else { return }
        loadingCards.insert(run)
        defer { loadingCards.remove(run) }
        if let info = try? await api.work(runID: run), let card = ResultCardPick.pick(info.views) ?? info.views.first(where: { WidgetFinding.applies($0) }) {
            resultCards[run] = card
        }
    }

    /// A widget's x (or right-click Dismiss), the iPhone's swipe-left: off Home's stack at once with
    /// a local Undo; when the window closes it goes to the server (`from: home`) and then waits on
    /// Work until dealt with. A second dismissal sends the first at once.
    func dismissStack(_ item: HomeStackItem) {
        stackUndoTask?.cancel()
        var next = dismissals
        let earlier = next.dismiss(item)
        withAnimation(.spring(response: 0.38, dampingFraction: 0.9)) { dismissals = next }
        if let earlier { commitStackDismiss(earlier) }
        NSAccessibility.post(element: NSApp as Any, notification: .announcementRequested,
                             userInfo: [.announcement: HomeDismissUndo<HomeStackItem>.announcement(seconds: Self.stackUndoSeconds),
                                        .priority: NSAccessibilityPriorityLevel.high.rawValue])
        let seconds = Self.stackUndoSeconds
        stackUndoTask = Task { [weak self] in
            try? await Task.sleep(for: .seconds(seconds))
            guard !Task.isCancelled, let self else { return }
            var next = self.dismissals
            guard let send = next.windowClosed(item.id) else { return }
            withAnimation(.easeOut(duration: 0.2)) { self.dismissals = next }
            self.commitStackDismiss(send)
        }
    }

    /// Undo inside the window: the widget comes back where it was and the server never hears.
    func undoStackDismiss() {
        stackUndoTask?.cancel(); stackUndoTask = nil
        var next = dismissals
        guard next.undo() != nil else { return }
        withAnimation(.spring(response: 0.38, dampingFraction: 0.9)) { dismissals = next }
    }

    #if DEBUG
    /// Screenshots: forget this Home's demo dismissals (nothing was sent).
    func resetDismissals() {
        stackUndoTask?.cancel(); stackUndoTask = nil
        dismissals = HomeDismissUndo()
    }
    #endif

    /// The window closed (or another dismissal came): tell the server; on failure the widget comes
    /// back, saying so. Screenshots send nothing and keep it off this Home.
    private func commitStackDismiss(_ item: HomeStackItem) {
        guard demo == nil else { return }
        Task {
            do {
                guard let api = api() else { throw URLError(.notConnectedToInternet) }
                _ = try await api.homeStackDismiss(item, from: .home)
                await refresh()
                dismissals.settled(item.id)
            } catch {
                withAnimation { dismissals.settled(item.id) }
                responseError = "Couldn't dismiss that. Try again."
            }
        }
    }

    /// A card's Dismiss (its menu): off Home to Earlier. There is no Clear-all (b72).
    func dismiss(_ item: NowItem) {
        hidden.insert(item.id)
        guard demo == nil, let api = api() else { return }
        Task { try? await api.nowDismiss(item.id); await refresh() }
    }
}

struct MacNowColumn: View {
    @ObservedObject var now: MacNowModel
    @ObservedObject var store: HistoryStore
    var voice: VoicePanelModel? = nil
    /// Narrow window (no sidebar): the Earlier toggle's popover state; nil when the sidebar shows.
    var earlier: Binding<Bool>? = nil
    @ObservedObject var composer = MacHomeComposerModel.shared
    /// SPK-675: the open card's panel (card → panel → thread).
    @ObservedObject var panel = MacCardPanelModel.shared
    @State private var workOpen = false
    @State private var focusID: String?
    /// SPK-533: Home's chat follows its newest message unless you've scrolled up to read.
    @State private var follow = ThreadFollow()
    @State private var scrollingUntil = Date.distantPast

    var body: some View {
        VStack(spacing: 0) {
            topRow
            ScrollViewReader { proxy in
            ScrollView {
                // SPK-533: measured, with an end marker under the padding, so the thread can follow.
                VStack(spacing: 0) {
                VStack(spacing: 12) {
                VStack(alignment: .leading, spacing: 10) {
                    // No counting header (build 69): only "can't reach", or (SPK-198) a small, quiet
                    // "All caught up." with a few things to try that fill the composer.
                    if now.displayedStream?.hasMessages == true {
                        EmptyView()
                    } else if now.failed && now.home == nil {
                        Text("Can't reach Hermes right now.").font(.title3.weight(.semibold)).padding(.bottom, 4)
                    } else if now.home == nil && now.pending.isEmpty {
                        // SPK-654: nothing heard yet: the iPhone's quiet line, never "All caught up".
                        MacHomeLoadingLine()
                    } else if now.home?.caughtUp ?? false, now.visible.isEmpty {
                        MacNowEmpty { composer.fill($0) }
                    }
                    if let summary = now.home?.callSummary {
                        callSummary(summary)
                    }
                    if let stream = now.displayedStream {
                        let stack = now.stackItems
                        MacNowThread(stream: stream, now: now, store: store,
                                     onJump: { id in scroll(proxy, to: id, anchor: .center) },
                                     inStack: Set(stack.compactMap(\.itemID)))
                        // SPK-654: the widget stack under the thread, above the composer (as on the iPhone).
                        if !stack.isEmpty || now.stackUndo != nil {
                            MacHomeWidgetStack(items: stack, now: now, store: store, composer: composer)
                                .padding(.top, 6)
                        }
                    } else {
                        ForEach(now.visible) { item in
                            MacNowCard(item: item, now: now, selected: isOpen(item), focused: now.home?.call?.focus == item.id,
                                       dismissible: true) {
                                panel.present(item)
                            }
                        }
                    }
                    if now.home?.stream == nil, let n = now.home?.backgroundRunning, n > 0 {
                        Label("\(n) running on \(n == 1 ? "its" : "their") own", systemImage: "gearshape.2")
                            .font(.callout).foregroundStyle(.secondary).padding(.top, 4)
                    }
                }
                    // SPK-654: no Recent link on Home (the iPhone has none); past work is in the sidebar.
                }
                // SPK-535: the gutter belongs to the whole thread, not only the Recent link.
                .padding(.horizontal, 18).padding(.top, 12).padding(.bottom, 18)
                    Color.clear.frame(height: 1).id(Self.endID)
                }
                .background(GeometryReader { g in
                    Color.clear.preference(key: NowThreadFrameKey.self, value: g.frame(in: .named(Self.scrollSpace)))
                })
            }
            .coordinateSpace(name: Self.scrollSpace)
            .background(GeometryReader { g in
                Color.clear.preference(key: NowViewportHeightKey.self, value: g.size.height)
            })
            .defaultScrollAnchor(now.displayedStream != nil ? .bottom : .top)
            .onChange(of: focusID) { _, id in
                if let id { scroll(proxy, to: id, anchor: .center) }
            }
            .onPreferenceChange(NowThreadFrameKey.self) { frame in
                followLayout(proxy, content: frame, viewport: viewportHeight)
            }
            .onPreferenceChange(NowViewportHeightKey.self) { height in
                viewportHeight = height
                followLayout(proxy, content: contentFrame, viewport: height)
            }
            .onChange(of: composer.sentCount) { _, _ in
                // A send always brings the newest message (and then its reply) into view.
                guard now.displayedStream != nil, follow.sent() == .scrollToEnd else { return }
                scroll(proxy, to: Self.endID, anchor: .bottom)
            }
            }
            .overlay {
                if workOpen {
                    MacNowWorkList(now: now, store: store, onClose: { workOpen = false })
                        .background(HistoryLook.window)
                }
            }
            // Home's bottom bar (SPK-198): the composer with the round call button beside it; on a
            // call it becomes the call's dock.
            MacHomeBottomBar(voice: voice, composer: composer)
        }
        .onAppear { now.start() }
        // SPK-675: a card's panel over Home: the card, its decision and the whole answer; its handle
        // opens the conversation at the latest reply.
        .sheet(item: $panel.item) { item in
            MacCardPanel(item: item, now: now, store: store) { panel.close() }
        }
        // Mac matches iPhone (phase 1): Home draws the iPhone's page gradient at Home's strength,
        // its cards are the see-through direction-B cards, and the accent is brass, not system blue.
        .background(HomeCanvasView(strength: HomeCanvas.homeStrength))
        .homeGlassCards()
        .tint(HomeAccent.brass)
        .alert("Couldn't send", isPresented: Binding(get: { now.responseError != nil }, set: { if !$0 { now.responseError = nil } })) {
            Button("Close") { now.responseError = nil }
        } message: { Text(now.responseError ?? "Try again.") }
        .accessibilityIdentifier("mac-now")
    }

    /// Home's top row (SPK-654): the iPhone's "Home ⌄" over the profile · model line. In a narrow
    /// window (no sidebar) a sidebar button sits before it, after the window buttons; it stands in
    /// for the iPhone's Chats tab. No running pill: running work is in the thread and on Board.
    private var topRow: some View {
        HStack(alignment: .center, spacing: 10) {
            if let earlier {
                Button { earlier.wrappedValue.toggle() } label: {
                    Image(systemName: "sidebar.left").font(.system(size: 14, weight: .medium))
                        .frame(width: 30, height: 30).contentShape(Rectangle())
                }
                .buttonStyle(.borderless)
                .help("Chats")
                .accessibilityLabel("Chats")
                .accessibilityIdentifier("mac-now-earlier")
                .popover(isPresented: earlier, arrowEdge: .bottom) {
                    HistorySidebar(store: store).frame(width: 288, height: 560)
                        .background(HistoryLook.sidebar)
                }
            }
            MacHomeTopBar(composer: composer)
            Spacer(minLength: 0)
        }
        .padding(.leading, earlier != nil ? MacNowLayout.trafficLightInset : 18)
        .padding(.trailing, 18)
        .padding(.top, earlier != nil ? 6 : 12)
        .padding(.bottom, 4)
    }

    static let endID = "mac-now-end"
    static let scrollSpace = "mac-now-scroll"
    @State private var viewportHeight: CGFloat = 0
    @State private var contentFrame: CGRect = .zero

    /// SPK-533: on every layout, keep following the newest message while you're at the bottom (a sent
    /// message, the working card and the reply arrive below the fold otherwise).
    private func followLayout(_ proxy: ScrollViewProxy, content frame: CGRect, viewport: CGFloat) {
        contentFrame = frame
        guard now.home?.stream != nil, viewport > 0, frame.height > 0 else { return }
        let action = follow.report(content: frame.height, viewport: viewport, distance: frame.maxY - viewport,
                                   programmatic: Date() < scrollingUntil)
        if action == .scrollToEnd {
            DispatchQueue.main.async { proxy.scrollTo(Self.endID, anchor: .bottom) }
        }
    }

    private func scroll(_ proxy: ScrollViewProxy, to id: String, anchor: UnitPoint) {
        scrollingUntil = Date().addingTimeInterval(0.6)
        withAnimation { proxy.scrollTo(id, anchor: anchor) }
    }

    private func isOpen(_ item: NowItem) -> Bool {
        guard let sid = item.sessionID, case .session(let open) = store.target else { return false }
        return sid == open
    }

    private func callSummary(_ s: NowCallSummary) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            HStack {
                Label("Your call", systemImage: "phone.fill").font(.headline)
                Spacer()
                Text("\(s.minutes) min").font(.callout).foregroundStyle(.secondary)
            }
            Text(s.summaryLine).foregroundStyle(.secondary)
                .font(.callout).fixedSize(horizontal: false, vertical: true)
        }
        .padding(12)
        .background(RoundedRectangle(cornerRadius: 12, style: .continuous).fill(Color.primary.opacity(0.05)))
        .onTapGesture { if let sid = s.sessionID { store.open(sid) } }
    }
}

struct MacNowCard: View {
    let item: NowItem
    @ObservedObject var now: MacNowModel
    var selected = false
    var focused = false
    /// SPK-675: drawn inside its own panel: the whole-card click is off (the pills still answer).
    var inPanel = false
    /// Home's own list (an older plugin, no stream): the hover x moves it to Earlier, as the
    /// iPhone's swipe does. Off where a widget around it already carries one.
    var dismissible = false
    let onOpen: () -> Void

    @Environment(\.cardStyle) private var look

    // Mac matches iPhone (phase 1): Home's card is the iPhone's direction-B card (SPK-553): a
    // see-through card over the page gradient, the label row ("Choice · Needs you" on the kind's
    // tile, the time at the right), the title in medium weight, the line under it, and the iPhone's
    // answer pills (solid brass for the recommended answer, quiet neutral for the rest).
    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HomeCardLabelRow(item: item, trailing: meta)
            Text(AgentMarkdown.attributed(item.title)).font(.title3.weight(.medium)).foregroundStyle(look.ink)
                .lineLimit(2).fixedSize(horizontal: false, vertical: true)
                .accessibilityIdentifier("mac-now-card-title")
            if !item.line.isEmpty {
                Text(AgentMarkdown.attributed(item.line)).font(.callout).foregroundStyle(look.secondary).lineLimit(3)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if let q = item.question { choices(q).padding(.top, 2) }
            if item.kind == .stopped && item.nowRetry {
                HomePill("Try again", prominent: true) { now.retry(item) }
            }
        }
        .padding(look.padding)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(CardSurface(style: look))
        .overlay(RoundedRectangle(cornerRadius: look.radius, style: .continuous)
            .strokeBorder(focused ? HomeAccent.brass : selected ? HomeAccent.brass.opacity(0.5) : .clear,
                          lineWidth: focused ? 1.5 : 1))
        .opacity(item.kind == .seenAnswer && !selected ? 0.85 : 1)
        .contentShape(Rectangle())
        // SPK-675: a click anywhere on the card opens its panel (never straight to the conversation).
        .onTapGesture { if !inPanel { onOpen() } }
        // No Clear on Home (b72): a card leaves from its own menu, to Earlier.
        .contextMenu { if !inPanel { Button("Open") { onOpen() }; Button("Dismiss") { now.dismiss(item) } } }
        .accessibilityElement(children: .contain)
        .accessibilityAction { if !inPanel { onOpen() } }
        .accessibilityIdentifier(inPanel ? "mac-panel-card" : "mac-now-\(item.id)")
        .modifier(OptionalDismiss(on: dismissible && !inPanel, id: item.id, help: "Dismiss · moves it to Earlier") { now.dismiss(item) })
    }

    @ViewBuilder private func choices(_ q: NowQuestion) -> some View {
        if q.shape == .approval {
            // The iPhone's answers, words and order: "Allow once" (or the task's own answer),
            // "Allow for this chat" when offered, "Don't allow".
            HStack(spacing: 8) {
                ForEach(HomeApproval.answers(q), id: \.choice) { a in
                    HomePill(a.title, prominent: a.prominent) { now.approve(item, choice: a.choice) }
                        .accessibilityIdentifier("mac-now-answer-\(a.choice)")
                }
            }
        } else {
            ViewThatFits(in: .horizontal) {
                HStack(spacing: 8) { optionButtons(q) }.fixedSize(horizontal: true, vertical: false)
                VStack(alignment: .leading, spacing: 8) { optionButtons(q) }
            }
            if let lock = item.lockLine {
                Label(lock, systemImage: "lock.fill").font(.caption).foregroundStyle(.secondary)
            }
        }
    }

    @ViewBuilder private func optionButtons(_ q: NowQuestion) -> some View {
        ForEach(Array(q.options.enumerated()), id: \.element.id) { i, option in
            HomePill(option.text, prominent: i == (q.recommended ?? -1)) { now.answer(item, option: option) }
        }
    }

    private var meta: String? {
        if item.onCall == .asking { return "Asking now" }
        if focused { return "Talking about this" }
        guard let d = item.finishedAt ?? item.updatedAt ?? item.startedAt else { return nil }
        let mins = Int(Date().timeIntervalSince(d) / 60)
        return mins < 1 ? "now" : mins < 60 ? "\(mins) min ago" : "\(mins / 60) hr ago"
    }
}

private struct NowThreadFrameKey: PreferenceKey {
    static let defaultValue: CGRect = .zero
    static func reduce(value: inout CGRect, nextValue: () -> CGRect) { value = nextValue() }
}

private struct NowViewportHeightKey: PreferenceKey {
    static let defaultValue: CGFloat = 0
    static func reduce(value: inout CGFloat, nextValue: () -> CGFloat) { value = nextValue() }
}
