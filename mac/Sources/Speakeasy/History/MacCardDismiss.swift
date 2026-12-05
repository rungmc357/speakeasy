import AppKit
import SpeakeasyClient
import SpeakeasyCore
import SwiftUI

// The Mac's stand-in for the iPhone's swipe-to-dismiss on Home: a small x at a card's top-right
// corner. It stays out of the way until the pointer is over the card (or keyboard focus reaches it),
// then fades in, hanging just off the corner like a Notification Center banner's close button so it
// never covers the card's time. Clicking it does exactly what the swipe does (`MacNowModel.dismissStack`
// for a widget: hidden at once, "Moved to Work · Undo" under the stack, sent when the window closes).
// VoiceOver gets a named Dismiss action on the card itself, so the x is never the only way in.

/// Screenshots: draw every x as if hovered.
private struct DismissShownKey: EnvironmentKey { static let defaultValue = false }
extension EnvironmentValues {
    var macDismissShown: Bool {
        get { self[DismissShownKey.self] }
        set { self[DismissShownKey.self] = newValue }
    }
}

/// The x itself: an 18 pt disc with a 26 pt click target.
struct MacCardDismissButton: View {
    var label = "Dismiss"
    var help = "Dismiss · moves it to Work"
    let action: () -> Void
    @Environment(\.colorScheme) private var scheme

    static let disc: CGFloat = 18
    static let target: CGFloat = 26

    var body: some View {
        Button(action: action) {
            Image(systemName: "xmark")
                .font(.system(size: 8.5, weight: .bold))
                .foregroundStyle(.secondary)
                .frame(width: Self.disc, height: Self.disc)
                .background(Circle().fill(.regularMaterial))
                .overlay(Circle().strokeBorder(Color.primary.opacity(scheme == .dark ? 0.22 : 0.14), lineWidth: 0.5))
                .shadow(color: .black.opacity(scheme == .dark ? 0.35 : 0.12), radius: 2, y: 1)
                .frame(width: Self.target, height: Self.target)
                .contentShape(Circle())
        }
        .buttonStyle(.plain)
        .help(help)
        .accessibilityLabel(label)
    }
}

/// A card with the x at its top-right corner (`inset` keeps it inside the edge, for rows).
struct MacCardDismissible: ViewModifier {
    let id: String
    var label = "Dismiss"
    var help = "Dismiss · moves it to Work"
    var placement: Placement = .corner
    let action: () -> Void

    enum Placement { case corner, trailing }

    @Environment(\.macDismissShown) private var forced
    @State private var overCard = false
    @State private var overButton = false
    @FocusState private var focused: Bool

    private var shown: Bool { forced || overCard || overButton || focused }

    func body(content: Content) -> some View {
        content
            .overlay(alignment: .topTrailing) {
                MacCardDismissButton(label: label, help: help, action: action)
                    .focused($focused)
                    .onHover { overButton = $0 }
                    .opacity(shown ? 1 : 0)
                    .scaleEffect(shown ? 1 : 0.85)
                    .allowsHitTesting(shown)
                    // Corner: the disc's centre sits ~3 pt in from the corner, mostly off the card.
                    // Trailing (a compact row): level with the row's status word, just past its end.
                    .offset(x: placement == .corner ? 10 : 7, y: placement == .corner ? -10 : 8)
                    .animation(.easeOut(duration: 0.12), value: shown)
                    .accessibilityIdentifier("mac-card-dismiss-\(id)")
            }
            .onHover { overCard = $0 }
            .accessibilityAction(named: Text(label)) { action() }
    }
}

extension View {
    /// The Mac's x for a Home card (the iPhone's swipe-to-dismiss).
    func macDismissible(id: String, label: String = "Dismiss", help: String = "Dismiss · moves it to Work",
                        placement: MacCardDismissible.Placement = .corner, action: @escaping () -> Void) -> some View {
        modifier(MacCardDismissible(id: id, label: label, help: help, placement: placement, action: action))
    }
}

/// The x only where `on` (fixed for a card's life, so the identity never flips).
struct OptionalDismiss: ViewModifier {
    let on: Bool
    let id: String
    var help = "Dismiss · moves it to Work"
    let action: () -> Void
    @ViewBuilder func body(content: Content) -> some View {
        if on { content.macDismissible(id: id, help: help, action: action) } else { content }
    }
}

/// Under the stack while a dismissal's Undo window is open: the iPhone's "Moved to Work · Undo" row.
struct MacStackUndoRow: View {
    @ObservedObject var now: MacNowModel
    @Environment(\.cardStyle) private var look

    var body: some View {
        HStack(spacing: 8) {
            Image(systemName: "tray.and.arrow.down").font(.system(size: 12, weight: .medium)).accessibilityHidden(true)
            Text(HomeDismissUndo<HomeStackItem>.movedLine).font(HomeType.secondary)
            Spacer(minLength: 4)
            Button { now.undoStackDismiss() } label: {
                Text("Undo").font(HomeType.secondary.weight(.semibold)).foregroundStyle(look.ink)
                    .padding(.horizontal, 6).frame(minHeight: 26).contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .help("Put it back on Home")
            .accessibilityIdentifier("mac-home-stack-undo")
        }
        .foregroundStyle(look.secondary)
        .padding(.horizontal, 4)
        .transition(.opacity)
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("mac-home-stack-undo-row")
    }
}
