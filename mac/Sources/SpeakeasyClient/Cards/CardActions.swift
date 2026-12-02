import SwiftUI
import SpeakeasyCore
#if os(macOS)
import AppKit
#else
import UIKit
#endif

/// The buttons under a card (contract §2): the server's own actions (only on servers with
/// `card_actions`), then what the app can do by itself: open a place or route in Maps, copy.
/// A tap runs the action and the result comes back as a toast.
public struct CardActionBar: View {
    var taskID: String
    var card: ViewCard
    @ObservedObject var model: VoicePanelModel
    @State private var confirming: CardAction?
    @State private var copied = false
    @Environment(\.openURL) private var openURL
    @Environment(\.cardStyle) private var style

    public init(taskID: String, card: ViewCard, model: VoicePanelModel) {
        self.taskID = taskID; self.card = card; self.model = model
    }

    /// Whether this card shows any buttons at all.
    @MainActor public static func hasActions(_ card: ViewCard, model: VoicePanelModel) -> Bool {
        !serverActions(card, model: model).isEmpty || MapsLink.url(card) != nil && mapsKinds.contains(card.kind)
            || copies(card) || !CardLinks.links(card).isEmpty
    }
    /// The server's buttons the row draws (a card that places its own, like a day's Move, keeps them).
    @MainActor static func serverActions(_ card: ViewCard, model: VoicePanelModel) -> [CardAction] {
        model.capabilities?.cardActions == true && !CardLinks.drawsOwnActions(card) ? card.actions : []
    }
    /// A Copy button sits only under cards whose content is meant to be pasted somewhere: a message
    /// draft, a translation (SPK-677, Geo 11-30: "there wouldn't be much demand or desire to actually
    /// copy a comparison card"). Every other card's text stays copyable from its menu (`CardCopyMenu`).
    /// DEBUG `-demoNoCardCopy`: none, for website films that frame a chart on its own.
    public static func copies(_ card: ViewCard) -> Bool {
        #if DEBUG
        if ProcessInfo.processInfo.arguments.contains("-demoNoCardCopy") { return false }
        #endif
        return copyKinds.contains(card.kind) && !CardLinks.drawsOwnActions(card)
    }
    static let mapsKinds: Set<String> = ["place", "route", "transit"]
    public static let copyKinds: Set<String> = ["message_draft", "draft", "translation"]

    public var body: some View {
        Group {
            if style.capsHeaders {
                // SPK-712: top-aligned (both rows), so a pressed button's line hangs under its own
                // capsule instead of pushing the plain button beside it down.
                HStack(alignment: .top, spacing: 6) { buttons(natural: false); Spacer(minLength: 0) }
            } else {
                // Side by side while every label fits whole with its padding; otherwise one under
                // another at full width (two labels squeezed edge to edge read as cramped).
                ViewThatFits(in: .horizontal) {
                    HStack(alignment: .top, spacing: 8) { buttons(natural: true) }
                    VStack(spacing: 8) { buttons(natural: true) }
                }
            }
        }
        .confirmationDialog(confirming.map { Self.confirmTitle($0, card) } ?? "", isPresented: Binding(get: { confirming != nil }, set: { if !$0 { confirming = nil } }), titleVisibility: .visible) {
            if let action = confirming {
                Button(action.label, role: action.style == .destructive ? .destructive : nil) {
                    model.runCardAction(taskID: taskID, card: card, action: action)
                }
            }
            Button("Cancel", role: .cancel) {}
        }
    }

    @ViewBuilder private func buttons(natural: Bool) -> some View {
        let server = Self.serverActions(card, model: model)
            ForEach(server) { action in
                let busy = model.cardActionBusy.contains("\(taskID)|\(card.viewIndex)|\(action.id)")
                if let press = model.press(taskID: taskID, card: card, action: action) {
                    // SPK-686: the card is the receipt. The button says where its work is, with a
                    // short line under it; Started and Done open the work, a failure tries again.
                    PressedCardButton(label: action.label, press: press, natural: natural) {
                        if press.opensWork, let run = press.runID { model.openRun(run) }
                        else if press.canRetry { model.runCardAction(taskID: taskID, card: card, action: action) }
                    }
                } else {
                    CardButton(title: action.label, style: action.style, busy: busy, natural: natural) {
                        if action.confirm { confirming = action } else { model.runCardAction(taskID: taskID, card: card, action: action) }
                    }
                    .disabled(busy)
                }
            }
            ForEach(CardLinks.links(card)) { link in
                CardButton(title: link.label, icon: link.symbol, style: .secondary, natural: natural) { openURL(link.url) }
            }
            if Self.mapsKinds.contains(card.kind), let url = MapsLink.url(card) {
                CardButton(title: card.kind == "place" ? "Open in Maps" : "Directions", icon: "map", style: .secondary, natural: natural) {
                    openURL(url)
                }
            }
            if Self.copies(card) {
                CardButton(title: copied ? "Copied" : "Copy", icon: copied ? "checkmark" : "doc.on.doc", style: .secondary, natural: natural) {
                    Self.copy(CardText.plain(card))
                    copied = true
                    model.showToast("Copied")
                    DispatchQueue.main.asyncAfter(deadline: .now() + 1.5) { copied = false }
                }
            }
    }

    /// The question a confirming button asks: what will happen, in plain words.
    public static func confirmTitle(_ action: CardAction, _ card: ViewCard) -> String {
        confirmTitle(id: action.id, label: action.label, card)
    }
    public static func confirmTitle(id: String, label: String, _ card: ViewCard) -> String {
        if card.kind == "draft", id == "send" {
            return "Send this \(card["channel"].string == "email" ? "email" : "message") to \(card["to"].string ?? "them")?"
        }
        if card.kind == "compare", id == "go" { return label + "?" }
        return label
    }

    public static func copy(_ text: String) {
        #if os(macOS)
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(text, forType: .string)
        #else
        UIPasteboard.general.string = text
        #endif
    }
}

struct CardButton: View {
    var title: String
    var icon: String? = nil
    var style: CardAction.Style
    var busy = false
    /// The label keeps its whole width (the bar stacks the buttons instead of squeezing a label).
    var natural = false
    var action: () -> Void
    @State private var hover = false
    @Environment(\.cardStyle) private var look

    var body: some View {
        Button(action: action) {
            HStack(spacing: 4) {
                if busy { ProgressView().controlSize(.mini) }
                else if let icon { Image(systemName: icon).font(.system(size: look.capsHeaders ? 10.5 : 13, weight: .semibold)) }
                Text(title).cardFont(look.capsHeaders ? 11.5 : 15, weight: .semibold).lineLimit(1)
                    .fixedSize(horizontal: natural, vertical: false)
            }
            .padding(.horizontal, look.capsHeaders ? 10 : 16).frame(height: look.capsHeaders ? 26 : 40)
            .frame(maxWidth: look.capsHeaders ? nil : .infinity)
            .foregroundStyle(fg)
            .background(Capsule().fill(bg.opacity(hover ? 1 : 0.85)))
            .contentShape(Capsule())
        }
        .buttonStyle(.plain)
        .onHover { hover = $0 }
        .accessibilityLabel(title)
    }
    private var fg: Color {
        switch style {
        case .primary: return look.onAction
        case .destructive: return look.capsHeaders ? JobStyle.stopInk : look.bad
        case .secondary: return look.quietInk
        }
    }
    private var bg: Color {
        switch style {
        case .primary: return look.action
        case .destructive: return look.capsHeaders ? JobStyle.stopRed.opacity(0.3) : look.bad.opacity(0.16)
        case .secondary: return look.quietFill
        }
    }
}

/// SPK-686: a card button after its press: "Sending…", "✓ Sent", "✓ Fix started", "✓ Done · See
/// result" or "Try again", in the quiet fill (the gold is for what's still to do), with the line
/// under it that says more ("Queued · starts when the current step ends", "Working on it · Open",
/// "Didn't go through · Couldn't reach Hermes").
struct PressedCardButton: View {
    var label: String
    var press: CardPress
    var natural = false
    var action: () -> Void
    @Environment(\.cardStyle) private var look

    var body: some View {
        VStack(alignment: look.capsHeaders ? .leading : .center, spacing: 4) {
            CardButton(title: press.title(for: label), icon: press.checked ? "checkmark" : press.canRetry ? "arrow.clockwise" : nil,
                       style: press.canRetry ? .destructive : .secondary, busy: press.state == .sending, natural: natural,
                       action: action)
                .disabled(press.waiting)
                .accessibilityIdentifier("card-press-\(press.state.rawValue)")
            if let line = press.line {
                Text(line).cardFont(look.capsHeaders ? 10.5 : 12.5, weight: .regular)
                    .foregroundStyle(press.canRetry ? look.bad : look.quietInk.opacity(0.8))
                    .lineLimit(2).multilineTextAlignment(look.capsHeaders ? .leading : .center)
                    .accessibilityIdentifier("card-press-line")
            }
        }
        .accessibilityElement(children: .combine)
        .onChange(of: press.state) { _, _ in
            // SPK-686: the toast that used to say this is gone, so VoiceOver hears each change.
            AccessibilityNotification.Announcement(press.announcement(for: label)).post()
        }
    }
}

/// A card with its buttons under it.
public struct ActionableCard: View {
    var taskID: String
    var card: ViewCard
    @ObservedObject var model: VoicePanelModel
    public init(taskID: String, card: ViewCard, model: VoicePanelModel) { self.taskID = taskID; self.card = card; self.model = model }
    @Environment(\.cardStyle) private var style
    public var body: some View {
        // Glass looks: the card and its buttons share one surface. Flat (the Mac): buttons under it.
        let hosted = style.surface == .glass && card.kind != "question"
        VStack(alignment: .leading, spacing: hosted ? 14 : 6) {
            ViewCardView(card)
                .environment(\.questionActions, model.questionActions(for: taskID))
                .environment(\.cardHosted, hosted)
                .environment(\.cardRunAction, model.capabilities?.cardActions == true ? { id in
                    if let action = card.actions.first(where: { $0.id == id }) { model.runCardAction(taskID: taskID, card: card, action: action) }
                } : nil)
                .environment(\.cardSend, model.capabilities?.cardActions == true ? { action in
                    await withCheckedContinuation { took in
                        model.runCardAction(taskID: taskID, card: card, action: action) { took.resume(returning: $0) }
                    }
                } : nil)
            if card.kind == "confirm", model.capabilities?.cardActions == true {
                ConfirmActionBar(taskID: taskID, card: card, model: model)
            } else if card.kind != "question", CardActionBar.hasActions(card, model: model) {
                CardActionBar(taskID: taskID, card: card, model: model)
            }
        }
        .cardSurface(style, hosted: !hosted)
        .modifier(CardCopyMenu(card: card))
    }
}

/// Every card's text stays copyable without a Copy button (SPK-677): "Copy text" in its long-press
/// (iPhone) or right-click (Mac) menu copies `CardText.plain`. Questions answer, they don't copy.
public struct CardCopyMenu: ViewModifier {
    var card: ViewCard
    var enabled: Bool
    public init(card: ViewCard, enabled: Bool = true) { self.card = card; self.enabled = enabled }
    public static let title = "Copy text"
    /// Whether the card's menu offers "Copy text".
    public static func offers(_ card: ViewCard) -> Bool {
        card.kind != "question" && !CardText.plain(card).trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
    }
    public func body(content: Content) -> some View {
        if enabled, Self.offers(card) {
            content.contextMenu { CardCopyMenuItem(card: card) }
        } else {
            content
        }
    }
}

/// The "Copy text" item, for a menu a card's host already draws (Home's Reply / Dismiss menu).
public struct CardCopyMenuItem: View {
    var card: ViewCard
    public init(card: ViewCard) { self.card = card }
    public var body: some View {
        Button { CardActionBar.copy(CardText.plain(card)) } label: { Label(CardCopyMenu.title, systemImage: "doc.on.doc") }
            .accessibilityIdentifier("card-copy-text")
    }
}

/// "rain until 3 PM" → "Rain until 3 PM": only the first letter changes (`.capitalized` gave "3 Pm").
public func sentenceCase(_ text: String) -> String {
    guard let first = text.first else { return text }
    return first.uppercased() + text.dropFirst()
}
