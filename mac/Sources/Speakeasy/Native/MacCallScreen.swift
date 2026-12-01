import AppKit
import SwiftUI
import SpeakeasyCore
import SpeakeasyClient

// The expanded call view (SPK-667). The Mac had the 320 × 56 call bar and the whole Home window,
// nothing between. This is the iPhone's call screen in its own window, the same parts in the same
// order: the running work strip at the top, this call's cards, the live transcript, and the call panel
// at the bottom (the orb and the words being said, then the clock, Mute, Type, End).
//
// Reached by clicking the slim bar (or its expand button), View › Expand Call (⇧⌘E), the menu bar
// icon's menu, and Home's call dock ("Pop out"). Collapse (or the window's close button) goes back to
// the slim bar; the call never ends from closing a window. It remembers its size and spot.

/// Sends a typed turn to the live call (`POST /voice/interactions/{id}/input-text`) and shows it in
/// the transcript once the server took it. Mirrors the iPhone's `TypedTurnSender`, minus attachments.
@MainActor
final class MacCallTyping: ObservableObject {
    @Published var draft = ""
    @Published var notice: String?
    @Published var sending = false
    /// Posts one normalized turn; true when the server took it. Set by the app delegate.
    var post: (String) async throws -> Bool = { _ in false }
    /// Adds the turn to the call's transcript (the server's echo of it is matched and dropped).
    var show: (String) -> Void = { _ in }

    func send() {
        guard !sending else { return }
        switch TypedText.check(draft) {
        case .empty: return
        case .tooLong(let scalars):
            notice = "That's \(scalars.formatted()) characters; the limit is \(TypedText.maxScalars.formatted()). Shorten it to send."
        case .ok(let text):
            sending = true
            notice = nil
            Task {
                defer { sending = false }
                do {
                    if try await post(text) {
                        show(text)
                        if TypedText.check(draft) == .ok(text) { draft = "" }
                    } else {
                        notice = "Your Hermes didn't take that message. Try again, or say it instead."
                    }
                } catch let http as ServerClient.HTTPError where http.status == 404 {
                    notice = "Your Speakeasy plugin can't take typed messages, so that wasn't sent. Update the plugin, or say it instead."
                } catch let http as ServerClient.HTTPError where http.status == 409 {
                    notice = "The call isn't connected right now, so that wasn't sent. Say it instead, or try again in a moment."
                } catch {
                    notice = "That didn't send. Try again, or say it instead."
                }
            }
        }
    }
}

struct MacCallScreen: View {
    @ObservedObject var voice: VoicePanelModel
    @ObservedObject var now: MacNowModel
    @ObservedObject var typing: MacCallTyping
    @ObservedObject private var presentation = MacNowPresentation.shared
    /// The server takes typed turns (`/voice/status` input_text).
    var canType: Bool
    let onCollapse: () -> Void
    let onOpenHome: (String?) -> Void
    @State private var typingOpen = false
    @FocusState private var fieldFocused: Bool

    private var p: PillPresentation { present(voice.state) }
    private var paused: Bool { voice.state.connection == .paused }
    private var turns: [TranscriptTurn] { voice.state.transcript.filter { !$0.cleanedText.isEmpty } }
    /// This call's cards: what it started or is asking about; the whole Home list on a server that
    /// doesn't mark call work.
    private var callCards: [NowItem] {
        let marked = now.visible.filter(\.onCurrentCall)
        return MacNowLayout.menuItems(now.home?.call == nil ? now.visible : marked, onCall: true)
    }

    var body: some View {
        VStack(spacing: 0) {
            header
            if let strip = workStrip { strip.padding(.horizontal, 14).padding(.bottom, 8) }
            ScrollViewReader { proxy in
                ScrollView {
                    VStack(alignment: .leading, spacing: 10) {
                        ForEach(callCards) { item in
                            MacNowCard(item: item, now: now, focused: now.home?.call?.focus == item.id) { onOpenHome(item.sessionID) }
                        }
                        if turns.isEmpty {
                            Text(paused ? "The call is paused." : "Say something. What you and \(voice.state.assistantName) say shows here.")
                                .font(.callout).foregroundStyle(.secondary)
                                .frame(maxWidth: .infinity, alignment: .center).padding(.top, 24)
                        }
                        ForEach(turns) { turn in
                            TranscriptBubble(turn: turn, assistantName: voice.state.assistantName)
                                .id("turn-\(turn.id)")
                        }
                        Color.clear.frame(height: 1).id("call-bottom")
                    }
                    .padding(.horizontal, 16).padding(.vertical, 10)
                    .transaction { $0.animation = nil }   // words arriving: no per-word animation
                }
                .accessibilityIdentifier("mac-call-transcript")
                .onAppear { proxy.scrollTo("call-bottom", anchor: .bottom) }
                .onChange(of: turns.last?.text) { _, _ in proxy.scrollTo("call-bottom", anchor: .bottom) }
                .onChange(of: turns.count) { _, _ in proxy.scrollTo("call-bottom", anchor: .bottom) }
            }
            panel
        }
        .frame(minWidth: MacNowLayout.callWindowMinimum.width, minHeight: MacNowLayout.callWindowMinimum.height)
        .background(HistoryLook.window)
        .onAppear { now.start() }
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("mac-call-screen")
    }

    // MARK: Header: who and how long, Collapse and Open Speakeasy

    private var header: some View {
        HStack(spacing: 10) {
            VStack(alignment: .leading, spacing: 1) {
                Text(paused ? "Call paused" : "On call with \(voice.state.assistantName)")
                    .font(.headline).lineLimit(1)
                if let since = presentation.callStartedAt {
                    TimelineView(.periodic(from: since, by: 1)) { ctx in
                        Text(MacNowLayout.callClock(seconds: ctx.date.timeIntervalSince(since)))
                            .font(.caption.monospacedDigit()).foregroundStyle(.secondary)
                    }
                    .accessibilityLabel("Call time")
                }
            }
            Spacer()
            Button { onOpenHome(nil) } label: { Image(systemName: "rectangle.on.rectangle") }
                .help("Open Speakeasy").accessibilityLabel("Open Speakeasy")
                .accessibilityIdentifier("mac-call-open-home")
            Button(action: onCollapse) { Image(systemName: "arrow.down.right.and.arrow.up.left") }
                .help("Collapse to the call bar (⇧⌘E)").accessibilityLabel("Collapse call")
                .accessibilityIdentifier("mac-call-collapse")
                .keyboardShortcut(.escape, modifiers: [])
        }
        .buttonStyle(.borderless)
        // Clear of the window's close, minimise and zoom buttons (the title bar is transparent).
        .padding(.leading, MacNowLayout.trafficLightInset).padding(.trailing, 14)
        .frame(height: 44)
    }

    private var workStrip: AnyView? {
        let items = now.visible
        let background = now.home?.background ?? []
        guard !items.isEmpty || !background.isEmpty else { return nil }
        return AnyView(NowWorkStrip(items: items, background: background,
                                    onOpen: { onOpenHome($0.sessionID) },
                                    onBackground: { _ in onOpenHome(nil) },
                                    onBoard: { onOpenHome(nil) },
                                    pill: now.home?.pill))
    }

    // MARK: The call panel: the orb and the words, then the buttons

    private var panel: some View {
        VStack(spacing: 10) {
            captionRow
            if typingOpen && canType { composer }
            HStack(spacing: 14) {
                Spacer(minLength: 0)
                round(p.micMuted ? "mic.slash.fill" : "mic.fill", label: p.micMuted ? "Unmute" : "Mute",
                      fill: p.micMuted ? Color.orange.opacity(0.9) : Color.primary.opacity(0.1),
                      enabled: p.micEnabled, id: "mac-call-mute", action: voice.onToggleMic)
                if paused, let label = p.pauseLabel {
                    round("play.fill", label: label, fill: JobLook.brass.opacity(0.85), enabled: p.pauseEnabled,
                          id: "mac-call-resume", action: voice.onTogglePause)
                }
                if canType {
                    round(typingOpen ? "keyboard.chevron.compact.down" : "keyboard", label: "Type a message",
                          fill: typingOpen ? JobLook.brass.opacity(0.85) : Color.primary.opacity(0.1), enabled: true,
                          id: "mac-call-keyboard") {
                        typingOpen.toggle()
                        fieldFocused = typingOpen
                    }
                }
                round("phone.down.fill", label: "End", fill: Color.red.opacity(0.9), ink: .white, enabled: true,
                      id: "mac-call-end", action: voice.onEnd)
                Spacer(minLength: 0)
            }
        }
        .padding(.horizontal, 14).padding(.top, 10).padding(.bottom, 14)
        .background(RoundedRectangle(cornerRadius: 22, style: .continuous).fill(Color.primary.opacity(0.05)))
        .overlay(RoundedRectangle(cornerRadius: 22, style: .continuous).strokeBorder(Color.primary.opacity(0.08)))
        .padding(.horizontal, 12).padding(.bottom, 12)
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("mac-call-panel")
    }

    private var captionRow: some View {
        let line = LiveCaption.current(CaptionView.desktopWording(voice.state.exchange), phase: voice.voicePhase)
        return HStack(spacing: 12) {
            JobOrb(state: voice.orbState, size: 40, level: voice.orbLevel,
                   mark: voice.voicePhase == .hearing ? .listening : p.mark,
                   placement: "expanded", hearing: voice.voicePhase == .hearing)
                .frame(width: 40, height: 40)
            Group {
                if let line {
                    Text(line.text)
                        .font(.body.weight(line.you ? .regular : .medium))
                        .foregroundStyle(line.you ? Color.primary.opacity(0.62) : Color.primary)
                } else {
                    Text(paused ? "Paused" : (voice.shownStatus.isEmpty ? voice.voicePhase.label : voice.shownStatus))
                        .font(.body).foregroundStyle(.secondary)
                }
            }
            .lineLimit(2).truncationMode(.head)
            .frame(maxWidth: .infinity, minHeight: 44, alignment: .leading)
            .transaction { $0.animation = nil }
        }
        .accessibilityElement(children: .combine)
        .accessibilityIdentifier("mac-call-caption")
    }

    private var composer: some View {
        VStack(spacing: 4) {
            if let notice = typing.notice {
                Text(notice).font(.caption).foregroundStyle(.orange).fixedSize(horizontal: false, vertical: true)
            }
            HStack(spacing: 8) {
                TextField("Message \(voice.state.assistantName)", text: $typing.draft)
                    .textFieldStyle(.plain).focused($fieldFocused)
                    .onSubmit { typing.send() }
                    .accessibilityIdentifier("mac-call-field")
                if typing.sending { ProgressView().controlSize(.small) }
                Button { typing.send() } label: { Image(systemName: "arrow.up.circle.fill").font(.title2) }
                    .buttonStyle(.borderless).foregroundStyle(JobLook.brass)
                    .disabled(TypedText.check(typing.draft) == .empty || typing.sending)
                    .accessibilityLabel("Send")
            }
            .padding(.horizontal, 12).padding(.vertical, 8)
            .background(Capsule().fill(Color.primary.opacity(0.07)))
        }
    }

    private func round(_ symbol: String, label: String, fill: Color, ink: Color = .primary, enabled: Bool,
                       id: String, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Image(systemName: symbol).font(.system(size: 17, weight: .semibold))
                .foregroundStyle(ink)
                .frame(width: 48, height: 48)
                .background(Circle().fill(fill))
                .contentShape(Circle())
        }
        .buttonStyle(.plain)
        .disabled(!enabled).opacity(enabled ? 1 : 0.45)
        .help(label).accessibilityLabel(label)
        .accessibilityIdentifier(id)
    }
}

/// The expanded call view's window: an ordinary titled window (so it brings the app's menu bar with
/// it), on the same Space as the work, remembering its frame.
@MainActor
final class CallWindowController: NSObject, NSWindowDelegate {
    static let autosaveName = "SpeakeasyCallWindow"
    let typing = MacCallTyping()
    private(set) var window: NSWindow?
    /// The window closed (its close button, Collapse, ⌘W): the app shows the slim bar again.
    var onClosed: () -> Void = {}
    private var closingFromCode = false

    var isOpen: Bool { window?.isVisible == true }

    func show(voice: VoicePanelModel, canType: Bool, onCollapse: @escaping () -> Void,
              onOpenHome: @escaping (String?) -> Void) {
        let root = MacCallScreen(voice: voice, now: MacNowModel.shared, typing: typing, canType: canType,
                                 onCollapse: onCollapse, onOpenHome: onOpenHome)
        let w = window ?? makeWindow()
        window = w
        if let host = w.contentView as? NSHostingView<MacCallScreen> { host.rootView = root }
        else {
            let host = NSHostingView(rootView: root)
            host.sizingOptions = []
            w.contentView = host
        }
        NSApp.activate(ignoringOtherApps: true)
        if w.isMiniaturized { w.deminiaturize(nil) }
        w.makeKeyAndOrderFront(nil)
        // Activation is cooperative since macOS 14: opened from the menu bar icon or the floating
        // bar, never leave the window behind the app the user was in.
        w.orderFrontRegardless()
    }

    /// Close without telling the app to collapse (the call ended, or Collapse already did).
    func close() {
        guard let window, window.isVisible else { return }
        closingFromCode = true
        window.close()
        closingFromCode = false
    }

    private func makeWindow() -> NSWindow {
        let size = NSSize(width: MacNowLayout.callWindowSize.width, height: MacNowLayout.callWindowSize.height)
        let w = NSWindow(contentRect: NSRect(origin: .zero, size: size),
                         styleMask: [.titled, .closable, .miniaturizable, .resizable, .fullSizeContentView],
                         backing: .buffered, defer: false)
        w.title = "Call"
        w.titlebarAppearsTransparent = true
        w.titleVisibility = .hidden
        w.isMovableByWindowBackground = true
        w.isReleasedWhenClosed = false
        w.contentMinSize = NSSize(width: MacNowLayout.callWindowMinimum.width, height: MacNowLayout.callWindowMinimum.height)
        w.collectionBehavior = [.moveToActiveSpace, .fullScreenAuxiliary]
        w.center()
        w.setFrameAutosaveName(Self.autosaveName)
        w.delegate = self
        w.identifier = NSUserInterfaceItemIdentifier("speakeasy-call-window")
        return w
    }

    func windowWillClose(_ notification: Notification) {
        if !closingFromCode { DispatchQueue.main.async { [weak self] in self?.onClosed() } }
    }
}
