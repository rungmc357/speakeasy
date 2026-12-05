import AppKit
import SwiftUI
import SpeakeasyCore
import SpeakeasyClient

/// Only presentation state lives here. Calls and work keep their existing owners.
@MainActor
final class MacNowPresentation: ObservableObject {
    static let shared = MacNowPresentation()
    @Published var enabled = false
    @Published var homeFrontmost = false
    /// When the open call began (set by the app when the call opens), for the call bar's timer.
    @Published var callStartedAt: Date?
    /// SPK-750: the size the app's one window is at (nil = closed). The call bar, the call view and
    /// the app are that one window.
    @Published var windowMode: MacOneWindow.Mode?
    /// The call is showing bigger than the bar (the call view, or the app with the call docked).
    var callExpanded: Bool { windowMode == .call || windowMode == .app }
    /// The server takes typed turns during a call (the call view's and the dock's Type button).
    @Published var canType = false
    var openHome: () -> Void = {}
    /// Bar → call view → app, and straight back to the bar (set by the app delegate).
    var expandCall: () -> Void = {}
    var collapseCall: () -> Void = {}
    /// A call needs to be on screen (the shared call client asked to show its surface).
    var showCallSurface: () -> Void = {}
}

/// The call bar: the one window at its smallest (SPK-750).
struct MacNowCallBar: View {
    @ObservedObject var voice: VoicePanelModel
    var body: some View {
        MacNowCallControls(voice: voice, openHome: MacNowPresentation.shared.openHome, floating: true)
            .clipShape(RoundedRectangle(cornerRadius: MacNowVoiceSurface.callBarCorner))
            .frame(maxWidth: .infinity, maxHeight: .infinity)
    }
}

struct MacNowCallControls: View {
    @ObservedObject var voice: VoicePanelModel
    var openHome: (() -> Void)?
    /// The floating call bar (design §4.3): 320 × 56 with orb, state word, caption, timer, mute and end.
    var floating = false
    @ObservedObject private var presentationState = MacNowPresentation.shared

    private var presentation: PillPresentation { present(voice.state) }
    private var paused: Bool { voice.state.connection == .paused }

    var body: some View {
        HStack(spacing: floating ? 8 : 12) {
            Image(systemName: "waveform.circle.fill")
                .font(.system(size: floating ? 26 : 28)).foregroundStyle(JobLook.brass)
                .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: floating ? 1 : 3) {
                Text(paused ? "Call paused" : "On call")
                    .font(floating ? .subheadline.weight(.semibold) : .headline)
                Text(voice.shownStatus.isEmpty ? "Your work stays here." : voice.shownStatus)
                    .font(.caption).foregroundStyle(.secondary).lineLimit(1).truncationMode(.tail)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .contentShape(Rectangle())
            // SPK-667/750: the bar grows into the call view (the iPhone's call screen), then the app.
            // In the menu bar icon's popover it opens the call in the window.
            .onTapGesture { if floating { presentationState.expandCall() } else { openHome?() } }
            if let since = presentationState.callStartedAt {
                TimelineView(.periodic(from: since, by: 1)) { ctx in
                    Text(MacNowLayout.callClock(seconds: ctx.date.timeIntervalSince(since)))
                        .font(.caption.monospacedDigit()).foregroundStyle(.secondary)
                }
                .accessibilityLabel("Call time")
            }
            Button { presentationState.expandCall() } label: {
                Image(systemName: "arrow.up.left.and.arrow.down.right")
            }
            .help(floating ? "Expand call (⇧⌘E)" : "Show the call")
            .accessibilityLabel(floating ? "Expand call" : "Show the call")
            .accessibilityIdentifier("mac-now-call-expand")
            Button(action: voice.onToggleMic) {
                Image(systemName: presentation.micMuted ? "mic.slash.fill" : "mic.fill")
            }
            .disabled(!presentation.micEnabled)
            .help(presentation.micMuted ? "Unmute microphone" : "Mute microphone")
            .accessibilityLabel(presentation.micMuted ? "Unmute microphone" : "Mute microphone")
            if !floating {
                Button(action: voice.onTogglePause) {
                    Image(systemName: paused ? "play.fill" : "pause.fill")
                }
                .help(paused ? "Resume call" : "Pause call")
                .accessibilityLabel(paused ? "Resume call" : "Pause call")
            }
            Button(action: voice.onEnd) { Image(systemName: "phone.down.fill").foregroundStyle(.red) }
                .help("End call").accessibilityLabel("End call")
        }
        .buttonStyle(.borderless)
        .padding(.horizontal, floating ? 12 : 14).padding(.vertical, floating ? 8 : 14)
        // SPK-543: the floating bar takes its full 320 × 56 before the fill and tint are drawn, so
        // they reach the bar's top and bottom edges. Sized after them, the fill stopped 4.5 pt short
        // and the rounded clip cut the 56 pt outline, leaving see-through strips over the desktop.
        .frame(width: floating ? MacNowLayout.callBarSize.width : nil,
               height: floating ? MacNowLayout.callBarSize.height : nil)
        .background(floating ? AnyShapeStyle(.ultraThinMaterial) : AnyShapeStyle(HistoryLook.window))
        .background(JobLook.brass.opacity(floating ? 0.08 : 0))
        .help(floating ? "Expand call" : (openHome == nil ? "" : "Open Speakeasy"))
        .accessibilityElement(children: .contain)   // its buttons keep their own identifiers
        .accessibilityIdentifier(floating ? "mac-now-call-bar" : "mac-now-call-controls")
    }
}

/// The legacy panel remains available to old servers. Home-capable servers get only the call bar.
struct MacNowVoiceSurface: View {
    static let callBarCorner: CGFloat = 14
    @ObservedObject var voice: VoicePanelModel
    @ObservedObject var presentation = MacNowPresentation.shared
    var body: some View {
        if presentation.enabled && voice.state.connection.isOpen && !voice.state.workOnly {
            MacNowCallControls(voice: voice, openHome: presentation.openHome, floating: true)
                .clipShape(RoundedRectangle(cornerRadius: MacNowVoiceSurface.callBarCorner))
        } else {
            VoicePanelView(model: voice)
        }
    }
}

struct MacNowPopover: View {
    @ObservedObject var now: MacNowModel
    @ObservedObject var voice: VoicePanelModel
    let open: (String?) -> Void
    let more: () -> Void
    private var onCall: Bool { voice.state.connection.isOpen && !voice.state.workOnly }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack {
                Text("Speakeasy").font(.headline)
                Spacer()
                // SPK-667: Settings one click away, like the iPhone's top line (not only under More).
                Button { AppCommands.shared.openSettings() } label: { Image(systemName: "gearshape") }
                    .help("Settings").accessibilityLabel("Settings").accessibilityIdentifier("mac-now-popover-settings")
                Button(action: more) { Image(systemName: "ellipsis") }
                    .help("More options").accessibilityLabel("More options")
            }
            if onCall {
                MacNowCallControls(voice: voice)
                    .clipShape(RoundedRectangle(cornerRadius: 12))
            } else {
                Button(action: voice.onStart) { Label("Start a call", systemImage: "phone.fill") }
                    .buttonStyle(.borderedProminent).tint(JobLook.brass)
            }
            ScrollView {
                VStack(alignment: .leading, spacing: 10) {
                    if !onCall {
                        if now.failed && now.home == nil {
                            Text("Can't reach Hermes right now.").font(.callout).foregroundStyle(.secondary)
                        } else if now.visible.isEmpty {
                            Text(NowHome.caughtUpLine).font(.callout).foregroundStyle(.secondary)
                        }
                    }
                    ForEach(MacNowLayout.menuItems(now.visible, onCall: onCall)) { item in
                        MacNowCard(item: item, now: now, focused: now.home?.call?.focus == item.id) {
                            open(item.sessionID)
                        }
                    }
                }.frame(maxWidth: .infinity, alignment: .leading)
            }
            .frame(maxHeight: 400)
            Button("Open Speakeasy") { open(nil) }
                .buttonStyle(.bordered).frame(maxWidth: .infinity, alignment: .trailing)
        }
        .padding(16).frame(width: MacNowLayout.popoverWidth)
        .background(HistoryLook.window)
        .onAppear { now.start() }
        .accessibilityIdentifier("mac-now-popover")
    }
}
