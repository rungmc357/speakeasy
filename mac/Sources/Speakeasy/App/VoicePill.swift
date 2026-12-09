import AppKit
import Combine
import SpeakeasyCore
import SwiftUI

// SPK-773: the hold-to-record shortcut's floating pill (like Wispr Flow). A small capsule near the
// bottom centre of the screen you're on, above every app and full-screen app, on every Space. It
// never takes the keyboard or a click from the app you're in: a non-activating panel that can't
// become key and lets the mouse through. Its rules are `VoicePill` (SpeakeasyCore).

/// Drives the pill: the shortcut's events and the mic's level go in, the view and panel follow.
@MainActor
final class VoicePillModel: ObservableObject {
    @Published private(set) var pill = VoicePill()
    @Published private(set) var level: Float = 0
    /// Ticks while the pill shows (clock, "Can't hear you", fading).
    @Published private(set) var now = Date()
    /// Visible or not changed.
    var onVisible: ((Bool) -> Void)?
    private var timer: Timer?

    func pressed() { change { $0.pressed(at: Date()) }; level = 0 }
    func started() { change { $0.started(at: Date()) } }
    func sending() { change { $0.sending(at: Date()) } }
    func finish(_ outcome: VoicePill.Outcome) { change { $0.finish(outcome, at: Date()) }; announce(outcome) }
    func delivered(_ ok: Bool) {
        let was = pill.phase
        change { $0.delivered(ok, at: Date()) }
        if case .done(let outcome, _) = pill.phase, pill.phase != was { announce(outcome) }
    }
    func cancel() { change { $0.cancel() } }
    func heard(_ value: Float) {
        guard pill.recording else { return }
        level = value
        pill.level(value, at: Date())
    }

    private func change(_ body: (inout VoicePill) -> Void) {
        let wasVisible = pill.visible
        body(&pill)
        now = Date()
        if pill.visible && timer == nil {
            let t = Timer(timeInterval: 0.1, repeats: true) { [weak self] _ in
                MainActor.assumeIsolated { self?.tick() }
            }
            RunLoop.main.add(t, forMode: .common)
            timer = t
        } else if !pill.visible {
            timer?.invalidate(); timer = nil
        }
        if pill.visible != wasVisible { onVisible?(pill.visible) }
    }

    private func tick() { change { $0.tick(at: Date()) } }

    /// VoiceOver hears how it ended (the pill itself can't take focus to be read).
    private func announce(_ outcome: VoicePill.Outcome) {
        NSAccessibility.post(element: NSApp as Any, notification: .announcementRequested,
                             userInfo: [.announcement: outcome.text, .priority: NSAccessibilityPriorityLevel.high.rawValue])
    }

    #if DEBUG
    /// Screenshots: put the pill in a given state without a shortcut or a mic.
    func preview(_ pill: VoicePill, level: Float = 0) {
        self.level = level
        change { $0 = pill }
    }
    #endif
}

/// A panel that is never the key or main window: typing stays in the app you're in.
final class VoicePillPanel: NSPanel {
    override var canBecomeKey: Bool { false }
    override var canBecomeMain: Bool { false }
}

private extension VoicePill.Phase {
    /// Which line shows (the outcome's words set the capsule's width).
    var kind: String {
        switch self {
        case .hidden: return "hidden"
        case .starting: return "starting"
        case .recording: return "recording"
        case .sending: return "sending"
        case .done(let outcome, _): return "done " + outcome.text
        }
    }
}

@MainActor
final class VoicePillController {
    static let size = NSSize(width: 320, height: 64)
    /// Above the Dock (the visible frame already leaves it out).
    static let bottomGap: CGFloat = 20

    let model = VoicePillModel()
    let panel: VoicePillPanel
    private var bag = Set<AnyCancellable>()

    init() {
        panel = VoicePillPanel(contentRect: NSRect(origin: .zero, size: Self.size),
                               styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: true)
        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.hasShadow = true    // shaped by the capsule (the rest of the panel is clear)
        panel.level = .statusBar  // over full-screen apps and ordinary floating windows
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary, .ignoresCycle, .transient]
        panel.hidesOnDeactivate = false
        panel.ignoresMouseEvents = true   // clicks go through to whatever is under it
        panel.becomesKeyOnlyIfNeeded = true
        panel.isReleasedWhenClosed = false
        panel.animationBehavior = .none
        panel.setAccessibilityLabel("Speakeasy voice message")
        let hosting = NSHostingView(rootView: VoicePillView(model: model))
        hosting.sizingOptions = []
        hosting.frame = NSRect(origin: .zero, size: Self.size)
        hosting.wantsLayer = true
        hosting.layer?.backgroundColor = .clear
        panel.contentView = hosting
        model.onVisible = { [weak self] visible in self?.setVisible(visible) }
        // The capsule changes width between lines: re-shape the window's shadow once it settles.
        model.$pill.map(\.phase.kind).removeDuplicates().receive(on: DispatchQueue.main)
            .sink { [weak self] _ in
                self?.panel.invalidateShadow()
                DispatchQueue.main.asyncAfter(deadline: .now() + 0.25) { self?.panel.invalidateShadow() }
            }
            .store(in: &shape)
    }
    private var shape = Set<AnyCancellable>()

    /// Follow Home's composer: its mic level, and a recording it ended some other way (a call took
    /// the mic, the window closed) drops the pill quietly.
    func watch(_ composer: MacHomeComposerModel) {
        bag.removeAll()
        composer.$level.sink { [weak self] value in self?.model.heard(value) }.store(in: &bag)
        composer.$recordingSince.dropFirst().receive(on: DispatchQueue.main)
            .sink { [weak self] since in
                guard let self, since == nil, self.model.pill.recording else { return }
                self.model.cancel()
            }
            .store(in: &bag)
    }

    /// Bottom centre of the screen the pointer is on (the one you're working on).
    static func frame(on screen: NSScreen?) -> NSRect {
        let area = (screen ?? NSScreen.main)?.visibleFrame ?? NSRect(x: 0, y: 0, width: 1440, height: 900)
        return NSRect(x: (area.midX - size.width / 2).rounded(), y: area.minY + bottomGap,
                      width: size.width, height: size.height)
    }

    static var pointerScreen: NSScreen? {
        let mouse = NSEvent.mouseLocation
        return NSScreen.screens.first { NSMouseInRect(mouse, $0.frame, false) } ?? NSScreen.main
    }

    private func setVisible(_ visible: Bool) {
        if visible {
            panel.setFrame(Self.frame(on: Self.pointerScreen), display: false)
            panel.alphaValue = 0
            panel.orderFrontRegardless()   // shown, never made key: the frontmost app keeps typing
            NSAnimationContext.runAnimationGroup { ctx in
                ctx.duration = 0.12
                panel.animator().alphaValue = 1
            }
        } else {
            NSAnimationContext.runAnimationGroup({ ctx in
                ctx.duration = 0.22
                panel.animator().alphaValue = 0
            }, completionHandler: { [weak self] in
                MainActor.assumeIsolated {
                    guard let self, !self.model.pill.visible else { return }
                    self.panel.orderOut(nil)
                }
            })
        }
    }
}

/// The capsule: a red dot, the time and the live level while recording; how it ended afterwards.
struct VoicePillView: View {
    @ObservedObject var model: VoicePillModel
    /// Screenshots: the level bars already moving (the live pill fills them as you talk).
    var seedBars: [Float]? = nil
    @Environment(\.colorScheme) private var scheme

    var body: some View {
        content
            .font(.system(size: 12.5, weight: .medium))
            .lineLimit(1)
            .padding(.horizontal, 14)
            .frame(height: 36)
            .background {
                // Near-solid, like a HUD: readable over any wallpaper or app (no live blur, so the
                // capsule's edge is exact on every display). The window server draws its shadow
                // from the capsule's shape (the panel has a shadow).
                Capsule().fill(scheme == .dark ? Color(white: 0.13).opacity(0.97) : Color(white: 0.985).opacity(0.98))
            }
            .overlay(Capsule().strokeBorder(scheme == .dark ? Color.white.opacity(0.12) : Color.black.opacity(0.10),
                                            lineWidth: 0.75))
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            .animation(Live.reduceMotion ? nil : .snappy(duration: 0.18), value: key)
            .accessibilityElement(children: .combine)
            .accessibilityIdentifier("voice-pill")
    }

    /// Which line shows (animates the swap between them).
    private var key: String {
        switch model.pill.phase {
        case .hidden: return "hidden"
        case .starting: return "starting"
        case .recording: return model.pill.cantHear(at: model.now) ? "cant-hear" : "recording"
        case .sending: return "sending"
        case .done(let outcome, _): return "done-\(outcome.text)"
        }
    }

    @ViewBuilder private var content: some View {
        switch model.pill.phase {
        case .hidden:
            EmptyView()
        case .starting:
            HStack(spacing: 8) {
                LiveSpinner(size: 10)
                Text("Starting the mic").foregroundStyle(.secondary)
            }
        case .recording(let since):
            HStack(spacing: 9) {
                LiveDot(color: Live.red, size: 7)
                Text(VoiceMessageFlow.clock(model.now.timeIntervalSince(since)))
                    .font(.system(size: 12.5, weight: .semibold).monospacedDigit())
                    .foregroundStyle(Live.red).fixedSize()
                if model.pill.cantHear(at: model.now) {
                    HStack(spacing: 5) {
                        Image(systemName: "mic.slash").font(.system(size: 11, weight: .semibold))
                        Text("Can't hear you")
                    }
                    .foregroundStyle(.secondary)
                    .frame(width: 112, alignment: .leading)
                    .accessibilityIdentifier("voice-pill-cant-hear")
                } else {
                    TimelineView(.periodic(from: .now, by: 0.08)) { ctx in
                        LevelBars(level: model.level, active: true, now: ctx.date, seed: seedBars)
                    }
                    .frame(width: 112, height: 18, alignment: .trailing)
                    .clipped()
                    .accessibilityLabel("Recording")
                }
            }
        case .sending:
            HStack(spacing: 7) {
                Image(systemName: "arrow.up.circle.fill").foregroundStyle(Live.brass)
                Text("Sending to Home")
            }
        case .done(let outcome, _):
            HStack(spacing: 7) {
                Image(systemName: outcome.ok ? "checkmark.circle.fill" : "exclamationmark.circle.fill")
                    .foregroundStyle(outcome.ok ? Live.green : Live.amber)
                Text(outcome.text)
            }
            .accessibilityIdentifier("voice-pill-done")
        }
    }
}
