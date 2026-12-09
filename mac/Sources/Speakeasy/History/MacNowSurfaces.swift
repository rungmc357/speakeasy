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
    /// The floating call bar (design §4.3): 344 × 56 with the live orb, the stage word, the caption,
    /// the timer, then Expand · Mute · Pause and, 14 pt further on, End (SPK-734).
    var floating = false
    @ObservedObject private var presentationState = MacNowPresentation.shared

    private var presentation: PillPresentation { present(voice.state) }
    private var paused: Bool { voice.state.connection == .paused }
    private var hearing: Bool { voice.voicePhase == .hearing }
    /// SPK-734: Listening, Thinking…, Speaking, Muted, Paused (the iPhone's call words).
    private var stage: String {
        MacCallBar.stageWord(voice.state, phase: voice.voicePhase, primary: presentation.primary)
    }
    private var caption: String {
        if paused { return "Voice off · not billed" }
        return voice.shownStatus.isEmpty ? "Your work stays here." : voice.shownStatus
    }

    var body: some View {
        HStack(spacing: 6) {
            // SPK-734: the call's own orb, live: blue ring listening, turning arc thinking, swelling
            // while it speaks, dimmed muted. Reduce Motion stills it (JobOrb reads the setting).
            JobOrb(state: voice.orbState, size: MacCallBar.orbSize, level: voice.orbLevel,
                   mark: hearing ? .listening : presentation.mark, placement: floating ? "bar" : "popover",
                   hearing: hearing)
                .frame(width: MacCallBar.orbSize, height: MacCallBar.orbSize)
                .padding(.trailing, 2)
                .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: floating ? 1 : 3) {
                Text(stage)
                    .font(floating ? .subheadline.weight(.semibold) : .headline)
                    .lineLimit(1).minimumScaleFactor(0.85)
                Text(caption)
                    .font(.caption).foregroundStyle(.secondary).lineLimit(1).truncationMode(.tail)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .contentShape(Rectangle())
            // SPK-667/750: the bar grows into the call view (the iPhone's call screen), then the app.
            // In the menu bar icon's popover it opens the call in the window.
            .onTapGesture { if floating { presentationState.expandCall() } else { openHome?() } }
            // SPK-734: the stage is this element's value (and announced when it changes, below).
            .accessibilityElement(children: .ignore)
            .accessibilityLabel(paused ? "Call paused" : "On call")
            .accessibilityValue(stage)
            .accessibilityHint(caption)
            .accessibilityAddTraits([.isStaticText, .updatesFrequently])
            .accessibilityIdentifier("mac-now-call-status")
            if let since = presentationState.callStartedAt {
                TimelineView(.periodic(from: since, by: 1)) { ctx in
                    Text(MacNowLayout.callClock(seconds: ctx.date.timeIntervalSince(since)))
                        .font(.caption.monospacedDigit()).foregroundStyle(.secondary)
                }
                .fixedSize()
                .accessibilityLabel("Call time")
            }
            HStack(spacing: MacCallBar.buttonGap) {
                barButton("arrow.up.left.and.arrow.down.right",
                          label: floating ? "Expand call" : "Show the call",
                          help: floating ? "Expand call (⇧⌘E)" : "Show the call", id: "mac-now-call-expand") {
                    presentationState.expandCall()
                }
                barButton(presentation.micMuted ? "mic.slash.fill" : "mic.fill",
                          label: presentation.micMuted ? "Unmute microphone" : "Mute microphone",
                          help: presentation.micMuted ? "Unmute microphone" : "Mute microphone",
                          id: "mac-now-call-mic",
                          fill: presentation.micMuted ? Color.orange.opacity(0.9) : Color.primary.opacity(0.08),
                          ink: presentation.micMuted ? .white : .primary,
                          enabled: presentation.micEnabled, action: voice.onToggleMic)
                // SPK-734: Pause stays on the floating bar too: it's what stops the call's billing.
                if presentation.pauseLabel != nil || paused {
                    barButton(paused ? "play.fill" : "pause.fill",
                              label: paused ? "Resume call" : "Pause call",
                              help: (paused ? "Resume call" : "Pause call: the voice stops; tasks keep running")
                                + (voice.pauseShortcutHint.isEmpty ? "" : "\n" + voice.pauseShortcutHint),
                              id: "mac-now-call-pause",
                              fill: paused ? JobLook.brass.opacity(0.85) : Color.primary.opacity(0.08),
                              ink: paused ? .white : .primary,
                              enabled: presentation.pauseEnabled || paused, action: voice.onTogglePause)
                }
            }
            // 14 pt from Mute/Pause (6 of it is the row's spacing): a slip doesn't hang up.
            barButton("phone.down.fill", label: "End call", help: "End call", id: "mac-now-call-end",
                      fill: Color.red.opacity(0.9), ink: .white, action: voice.onEnd)
                .padding(.leading, MacCallBar.endClearance - 6)
        }
        .padding(.horizontal, floating ? 12 : 10).padding(.vertical, floating ? 8 : 14)
        // SPK-543: the floating bar takes its full size before the fill and tint are drawn, so they
        // reach the bar's top and bottom edges. Sized after them, the fill stopped 4.5 pt short
        // and the rounded clip cut the 56 pt outline, leaving see-through strips over the desktop.
        .frame(width: floating ? MacNowLayout.callBarSize.width : nil,
               height: floating ? MacNowLayout.callBarSize.height : nil)
        .background(floating ? AnyShapeStyle(.ultraThinMaterial) : AnyShapeStyle(HistoryLook.window))
        .background(JobLook.brass.opacity(floating ? 0.08 : 0))
        .help(floating ? "Expand call" : (openHome == nil ? "" : "Open Speakeasy"))
        // SPK-734: VoiceOver hears the new stage (Listening → Thinking… → Speaking) once. Only the
        // floating bar announces, so the popover's copy of the row doesn't say it twice.
        .onChange(of: stage) { _, word in if floating { MacCallBar.announce(word) } }
        .accessibilityElement(children: .contain)   // its buttons keep their own identifiers
        .accessibilityIdentifier(floating ? "mac-now-call-bar" : "mac-now-call-controls")
    }

    /// A 28 × 28 round button: a real target (not a bare glyph), reachable with Full Keyboard Access.
    private func barButton(_ symbol: String, label: String, help: String, id: String,
                           fill: Color = Color.primary.opacity(0.08), ink: Color = .primary, enabled: Bool = true,
                           action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Image(systemName: symbol).font(.system(size: 12, weight: .semibold))
                .foregroundStyle(ink)
                .frame(width: MacCallBar.buttonSize, height: MacCallBar.buttonSize)
                .background(Circle().fill(fill))
                .contentShape(Circle())
        }
        .buttonStyle(.plain)
        .disabled(!enabled).opacity(enabled ? 1 : 0.45)
        .help(help).accessibilityLabel(label)
        .accessibilityIdentifier(id)
    }
}

extension MacCallBar {
    /// The new stage, once, politely (it never cuts off what VoiceOver is reading).
    @MainActor static func announce(_ word: String) {
        guard !word.isEmpty else { return }
        NSAccessibility.post(element: NSApp as Any, notification: .announcementRequested,
                             userInfo: [.announcement: word,
                                        .priority: NSAccessibilityPriorityLevel.medium.rawValue])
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
