import AppKit
import SpeakeasyClient
import SpeakeasyCore
import SwiftUI

// SPK-654 (Mac matches iPhone): the top of Home and its widget stack, drawn with the iPhone's shared
// pieces (SpeakeasyClient/HomeWidgets.swift). The top is "Home ⌄" over the quiet profile · model
// line; clicking it opens the model choices (the iPhone's profile view is SPK-662). The stack is the
// plugin's `stack`: two widgets drawn whole, the rest tucked into "N more", which opens as compact
// rows. A numbers result leads with its finding and ONE hero number; an email draft carries
// Send · Edit · Copy. Right-click stands in for the iPhone's long-press.

// MARK: - Top bar

struct MacHomeTopBar: View {
    @ObservedObject var composer: MacHomeComposerModel

    var body: some View {
        let subtitle = HomeTitleLine.subtitle(profile: composer.profileName, model: HomeTitleLine.workModelLine(composer.homeModel))
        Menu {
            if let status = composer.homeModel, let work = status.work {
                MacHomeModelChoices(status: status, work: work) { isWork, id in composer.chooseHomeModel(work: isWork, id) }
            } else {
                Text("Models load once Hermes answers")
            }
        } label: {
            VStack(alignment: .leading, spacing: 1) {
                HStack(alignment: .center, spacing: 6) {
                    Text(HomeTitleLine.title).font(MacHomeTopBar.title).foregroundStyle(.primary)
                    Image(systemName: "chevron.down").font(MacHomeTopBar.chevron).imageScale(.small)
                        .foregroundStyle(.secondary).accessibilityHidden(true)
                }
                Text(subtitle).font(.callout).foregroundStyle(.secondary).lineLimit(1).truncationMode(.tail)
                    .accessibilityIdentifier("mac-home-subtitle")
            }
            .contentShape(Rectangle())
        }
        .menuStyle(.button)
        .buttonStyle(.plain)
        .menuIndicator(.hidden)
        .fixedSize(horizontal: false, vertical: true)
        .help("Change the model Home's jobs run on")
        .accessibilityLabel(HomeTitleLine.spoken(profile: composer.profileName, model: HomeTitleLine.workModelLine(composer.homeModel)))
        .accessibilityHint("Changes profile and model")
        .accessibilityIdentifier("mac-home-title")
    }

    /// The iPhone's title sizes, a step down for a Mac window (title 22, chevron 15).
    static let title: Font = .system(size: 22, weight: .bold)
    static let chevron: Font = .system(size: 15, weight: .semibold)
}

/// Home's model choices (moved out of the composer's chip; the composer has none, like the iPhone).
struct MacHomeModelChoices: View {
    let status: HomeModelStatus
    let work: HomeModelStatus.Work
    let choose: (_ work: Bool, _ id: String?) -> Void

    var body: some View {
        Section("Jobs from Home run on") {
            ForEach(HomeModelStatus.groups(work.options + work.more)) { group in
                Menu(group.label) {
                    ForEach(group.options) { option in
                        let isDefault = option.id == work.defaultModel?.id
                        Button((work.model?.id == option.id ? "✓ " : "") + option.name + (isDefault ? " · Default" : "")) {
                            choose(true, isDefault ? nil : option.id)
                        }
                    }
                }
            }
        }
        Menu("Chat replies: " + (status.chosen ? (status.model?.withProvider ?? "Auto") : status.autoLabel)) {
            Button((status.chosen ? "" : "✓ ") + status.autoLabel) { choose(false, nil) }
            ForEach(HomeModelStatus.groups(status.options)) { group in
                Section(group.label) {
                    ForEach(group.options) { option in
                        Button((status.chosen && status.model?.id == option.id ? "✓ " : "") + option.name) { choose(false, option.id) }
                    }
                }
            }
        }
    }
}

/// Before the first answer from Hermes: the iPhone's quiet "Getting your Home" line, never
/// "All caught up." over an empty page.
struct MacHomeLoadingLine: View {
    var body: some View {
        HStack(spacing: 8) {
            ProgressView().controlSize(.small)
            Text("Getting your Home").font(.callout).foregroundStyle(.secondary)
        }
        .padding(.horizontal, 12).padding(.vertical, 7)
        .background(Capsule().fill(Color.primary.opacity(0.04)))
        .overlay(Capsule().strokeBorder(Color.primary.opacity(0.08), lineWidth: 0.5))
        .frame(maxWidth: .infinity).padding(.vertical, 40)
        .accessibilityElement(children: .combine)
        .accessibilityIdentifier("mac-home-loading")
    }
}

// MARK: - Widget stack

/// What the stack shows at rest: the first `maxExpanded` widgets whole, the rest under "N more".
/// Pure, so the rule is tested without a view.
enum MacWidgetStackLayout {
    static let maxExpanded = 2

    /// The stack in its shown order: an item picked from the opened list goes to the top (this Mac only).
    static func ordered(_ items: [HomeStackItem], promoted: String?) -> [HomeStackItem] {
        guard let promoted, let i = items.firstIndex(where: { $0.id == promoted }) else { return items }
        var out = items
        out.insert(out.remove(at: i), at: 0)
        return out
    }

    static func split(_ items: [HomeStackItem], promoted: String? = nil) -> (shown: [HomeStackItem], tucked: [HomeStackItem]) {
        let all = ordered(items, promoted: promoted)
        return (Array(all.prefix(maxExpanded)), Array(all.dropFirst(maxExpanded)))
    }

    /// The tuck's words: "1 more", "3 more".
    static func moreTitle(_ n: Int) -> String { "\(n) more" }
}

struct MacHomeWidgetStack: View {
    let items: [HomeStackItem]
    @ObservedObject var now: MacNowModel
    @ObservedObject var store: HistoryStore
    var composer: MacHomeComposerModel
    @State var open = false
    @State private var promoted: String?
    @Environment(\.cardStyle) private var look

    var body: some View {
        let split = MacWidgetStackLayout.split(items, promoted: promoted)
        VStack(alignment: .leading, spacing: 10) {
            ForEach(split.shown) { item in
                MacHomeWidget(item: item, now: now, store: store, composer: composer).id("w-" + item.id)
            }
            if !split.tucked.isEmpty {
                if open {
                    VStack(spacing: 0) {
                        ForEach(Array(split.tucked.enumerated()), id: \.element.id) { i, item in
                            if i > 0 { Rectangle().fill(look.hairline).frame(height: 0.5).padding(.leading, look.padding) }
                            WidgetRow(item: item) {
                                withAnimation(.spring(response: 0.38, dampingFraction: 0.9)) { promoted = item.id; open = false }
                            }
                            .contextMenu { menu(item) }
                            .macDismissible(id: item.id, placement: .trailing) { now.dismissStack(item) }
                        }
                    }
                    .background(CardSurface(style: look))
                    .accessibilityIdentifier("mac-home-stack-list")
                }
                Button {
                    withAnimation(.spring(response: 0.38, dampingFraction: 0.9)) { open.toggle() }
                } label: {
                    HStack(spacing: 4) {
                        Text(open ? "Show less" : MacWidgetStackLayout.moreTitle(split.tucked.count))
                        Image(systemName: open ? "chevron.up" : "chevron.down").imageScale(.small)
                    }
                    .font(HomeType.secondary.weight(.semibold)).foregroundStyle(look.secondary)
                    .padding(.vertical, 6).frame(maxWidth: .infinity).contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityLabel(open ? "Show less" : "\(split.tucked.count) more waiting. Show all")
                .accessibilityIdentifier("mac-home-stack-more")
            }
            if now.stackUndo != nil { MacStackUndoRow(now: now) }
        }
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("mac-home-stack")
    }

    @ViewBuilder private func menu(_ item: HomeStackItem) -> some View {
        Button("Reply") { composer.fill("About \u{201C}\(item.title)\u{201D}: ") }
        Button("Dismiss") { now.dismissStack(item) }
    }
}

/// One widget: the iPhone's widget form of a Home card. A question keeps its answer pills; a numbers
/// result leads with the finding; an email draft shows who it goes to, its first lines and
/// Send · Edit · Copy; anything else its line and one Open.
struct MacHomeWidget: View {
    let item: HomeStackItem
    @ObservedObject var now: MacNowModel
    @ObservedObject var store: HistoryStore
    var composer: MacHomeComposerModel
    @Environment(\.cardStyle) private var look

    private var homeItem: NowItem? { item.itemID.flatMap { id in now.visible.first { $0.id == id } } }
    private var run: String? { item.runID ?? item.source.runID }
    private var card: ViewCard? { run.flatMap { now.resultCards[$0] } }

    var body: some View {
        Group {
            if let home = homeItem, home.question != nil || home.nowRetry {
                MacNowCard(item: home, now: now) { openJob() }
            } else {
                widget
            }
        }
        .contextMenu {
            Button("Reply") { composer.fill("About \u{201C}\(item.title)\u{201D}: ") }
            Button("Open") { openJob() }
            Button("Dismiss") { now.dismissStack(item) }
        }
        .task(id: run) { if let run { await now.loadResultCard(run) } }
        .accessibilityIdentifier("mac-home-widget-\(item.id)")
        // The iPhone's swipe-left, as a hover x at the corner (same dismissal, same Undo). Outside
        // the widget's identifier, which would otherwise mask the x's own.
        .macDismissible(id: item.id) { now.dismissStack(item) }
    }

    private var widget: some View {
        VStack(alignment: .leading, spacing: 10) {
            label
            Text(AgentMarkdown.attributed(item.title)).font(.title3.weight(.medium)).foregroundStyle(look.ink)
                .lineLimit(2).fixedSize(horizontal: false, vertical: true)
                .accessibilityIdentifier("mac-home-widget-title")
            if let card, WidgetFinding.applies(card) {
                WidgetFindingBody(card: card)
                WidgetFindingButtons(openReport: openJob, ask: { composer.fill("About \u{201C}\(item.title)\u{201D}: ") })
            } else if let card, let info = EmailCardInfo(card) {
                WidgetEmailBody(info: info, runID: run, lines: 3) { openJob() }
            } else {
                if !item.line.isEmpty, !(item.kind == .stopped && WidgetLabel.vagueStop(item.line)) {
                    Text(AgentMarkdown.attributed(item.line)).font(.callout).foregroundStyle(look.secondary)
                        .lineLimit(item.kind == .stopped ? nil : 3).fixedSize(horizontal: false, vertical: true)
                }
                HStack {
                    HomePill(item.kind == .stopped ? "Open the job" : "Open", prominent: item.needsYou) { openJob() }
                        .accessibilityIdentifier("mac-home-widget-open")
                    Spacer(minLength: 0)
                }
            }
        }
        .padding(look.padding)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(CardSurface(style: look))
        .contentShape(Rectangle())
        // SPK-675: a click anywhere on the widget opens its panel (its buttons keep their own action).
        .onTapGesture { openJob() }
        .accessibilityAction { openJob() }
    }

    @ViewBuilder private var label: some View {
        if let home = homeItem {
            HomeCardLabelRow(item: home, trailing: MacHomeWidget.when(item.at ?? item.addedAt))
        } else {
            HStack(spacing: 8) {
                Text(WidgetLabel.word(item)).font(.footnote.weight(.medium))
                    .foregroundStyle(item.needsYou ? HomeAccent.brass : look.secondary)
                Spacer(minLength: 6)
                if let when = MacHomeWidget.when(item.at ?? item.addedAt) {
                    Text(when).font(.footnote).foregroundStyle(look.faint).lineLimit(1).fixedSize()
                }
            }
        }
    }

    /// The label row's time, as Home's cards say it ("now", "12 min ago", "3 hr ago").
    static func when(_ date: Date?, now: Date = Date()) -> String? {
        guard let date else { return nil }
        let mins = Int(now.timeIntervalSince(date) / 60)
        return mins < 1 ? "now" : mins < 60 ? "\(mins) min ago" : mins < 24 * 60 ? "\(mins / 60) hr ago" : nil
    }

    /// SPK-675: a widget opens its card's panel (the whole answer); the panel's handle opens the thread.
    private func openJob() {
        MacCardPanelModel.shared.present(MacCardPanelModel.item(for: item, home: homeItem))
    }
}

/// Screenshots: the stack with its tucked widgets opened as compact rows.
struct MacHomeWidgetStackOpenPreview: View {
    @ObservedObject var now: MacNowModel
    @ObservedObject var store: HistoryStore
    var body: some View { MacHomeWidgetStackPreview(items: now.stackItems, now: now, store: store, open: true) }
}

/// Screenshots: a given set of widgets as Home stacks them.
struct MacHomeWidgetStackPreview: View {
    let items: [HomeStackItem]
    @ObservedObject var now: MacNowModel
    @ObservedObject var store: HistoryStore
    var open = false
    var body: some View {
        ScrollView {
            MacHomeWidgetStack(items: items, now: now, store: store, composer: .shared, open: open)
                .padding(18)
        }
        .background(HomeCanvasView(strength: HomeCanvas.homeStrength))
        .homeGlassCards()
        .tint(HomeAccent.brass)
    }
}
