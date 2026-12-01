import SwiftUI
import SpeakeasyCore
import SpeakeasyClient

// Geo (11-30, the Mac window "go back to the drawing board"): Chats on the left, ONE thing in the
// middle (Home or the chat you clicked), and Work as an optional panel on the right.

/// "‹ Home": closes the chat (or Board, Scheduled, Files) in the middle and brings Home back.
struct HistoryBackButton: View {
    var action: () -> Void
    @State private var hover = false
    var body: some View {
        Button(action: action) {
            HStack(spacing: 4) {
                Image(systemName: "chevron.left").font(.system(size: 11.5, weight: .semibold))
                Text("Home").font(.system(size: 12.5, weight: .medium))
            }
            .foregroundStyle(hover ? Color.primary : Color.secondary)
            .padding(.horizontal, 8).frame(height: 24)
            .background(RoundedRectangle(cornerRadius: 7, style: .continuous).fill(hover ? Color.primary.opacity(0.07) : .clear))
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .onHover { hover = $0 }
        .help("Back to Home (esc or ⌘1)")
        .accessibilityLabel("Back to Home")
        .accessibilityIdentifier("history-back-home")
    }
}

/// The sidebar's first row: Home, selected while nothing else is open in the middle.
struct HomeSidebarRow: View {
    @ObservedObject var store: HistoryStore
    @ObservedObject var now: MacNowModel
    @State private var hover = false

    private var on: Bool {
        store.target == nil && !store.showingBoard && !store.showingSchedules && !store.showingFiles
    }
    private var needsYou: Int { now.visible.filter { $0.kind == .question || $0.kind == .stopped }.count }

    var body: some View {
        Button { store.goHome() } label: {
            HStack(spacing: 10) {
                SidebarGlyph(symbol: "house", tint: on ? .primary : nil)
                Text("Home").font(.system(size: 12.5, weight: .semibold))
                Spacer(minLength: 4)
                if needsYou > 0 {
                    Text("\(needsYou)").font(.system(size: 10.5, weight: .bold).monospacedDigit())
                        .foregroundStyle(BrandPalette.onBrass)
                        .padding(.horizontal, 6).frame(height: 17)
                        .background(Capsule().fill(BrandPalette.brass))
                        .accessibilityLabel("\(needsYou) need you")
                }
                Text("⌘1").font(.system(size: 10, weight: .medium)).foregroundStyle(.tertiary)
            }
            .padding(.horizontal, 10).padding(.vertical, 7)
            .sidebarRowBackground(selected: on, hover: hover)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .onHover { hover = $0 }
        .accessibilityElement(children: .combine)
        .accessibilityLabel("Home")
        .accessibilityAddTraits(on ? [.isButton, .isSelected] : .isButton)
        .accessibilityIdentifier("history-home")
    }
}

/// The Work panel on the right: what needs you, what's running, what finished today. A card opens
/// its chat in the middle; the panel stays.
struct MacWorkPanel: View {
    @ObservedObject var now: MacNowModel
    @ObservedObject var store: HistoryStore
    var onClose: () -> Void

    private func items(_ kinds: Set<NowItem.Kind>) -> [NowItem] { now.visible.filter { kinds.contains($0.kind) } }

    var body: some View {
        let needs = items([.question, .stopped])
        let running = items([.working, .waiting])
        let done = items([.newAnswer])
        let background = now.home?.background ?? []
        VStack(alignment: .leading, spacing: 0) {
            HStack {
                Text("Work").font(.system(size: 15, weight: .bold))
                Spacer()
            }
            .padding(.horizontal, 16).padding(.top, 34).padding(.bottom, 10)
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 10) {
                    if needs.isEmpty && running.isEmpty && done.isEmpty && background.isEmpty {
                        VStack(spacing: 6) {
                            Image(systemName: "checkmark.circle").font(.system(size: 22, weight: .light)).foregroundStyle(.secondary)
                            Text("All caught up").font(.system(size: 12.5, weight: .semibold))
                            Text("Running work and anything waiting on you shows here.")
                                .font(.system(size: 11.5)).foregroundStyle(.secondary).multilineTextAlignment(.center)
                        }
                        .frame(maxWidth: .infinity).padding(.top, 60).padding(.horizontal, 20)
                    }
                    section("Needs you", needs)
                    section("Running", running)
                    if !background.isEmpty {
                        if running.isEmpty { title("Running") }
                        ForEach(background) { item in
                            Button { store.open(item.sessionID) } label: {
                                VStack(alignment: .leading, spacing: 3) {
                                    Text(AgentMarkdown.attributed(item.title)).font(.system(size: 12.5, weight: .semibold)).lineLimit(2)
                                    Text(AgentMarkdown.attributed(item.line)).font(.system(size: 11.5)).foregroundStyle(.secondary).lineLimit(2)
                                }
                                .frame(maxWidth: .infinity, alignment: .leading)
                                .padding(10)
                                .background(RoundedRectangle(cornerRadius: 10, style: .continuous).fill(HistoryLook.field))
                                .contentShape(Rectangle())
                            }
                            .buttonStyle(.plain)
                        }
                    }
                    section("Done today", done)
                }
                .padding(.horizontal, 12).padding(.bottom, 16)
            }
        }
        .frame(maxHeight: .infinity, alignment: .top)
        .background(HomeCanvasView(strength: 0.55))   // the iPhone's other-pages strength
        .homeGlassCards()
        .tint(HomeAccent.brass)
        .accessibilityIdentifier("mac-work-panel")
    }

    private func title(_ name: String) -> some View {
        Text(name.uppercased()).font(.system(size: 10.5, weight: .bold)).tracking(0.8).foregroundStyle(.secondary)
            .padding(.top, 8).padding(.leading, 4)
    }

    @ViewBuilder private func section(_ name: String, _ list: [NowItem]) -> some View {
        if !list.isEmpty {
            title(name)
            ForEach(list) { item in
                MacNowCard(item: item, now: now, selected: isOpen(item)) { open(item) }
            }
        }
    }

    private func isOpen(_ item: NowItem) -> Bool {
        guard let sid = item.sessionID, case .session(let open) = store.target else { return false }
        return sid == open
    }

    /// Its chat in the middle; one with no chat opens its card panel over Home.
    private func open(_ item: NowItem) {
        if let sid = item.sessionID { store.open(sid); return }
        store.goHome()
        MacCardPanelModel.shared.present(item)
    }
}
