import AppKit
import SwiftUI
import UniformTypeIdentifiers
import SpeakeasyCore
import SpeakeasyClient

// The call view (SPK-667), now one size of the app's one window (SPK-750). The Mac had the 320 × 56
// call bar and the whole Home window, nothing between. This is the iPhone's call screen at Mac size,
// the same parts in the same order: the running work strip at the top, this call's cards, the live
// transcript, and the call panel at the bottom (the orb and the words being said, then the buttons).
//
// The buttons follow the iPhone dock's order, Mute · Pause/Resume · Listen · Type · End, with the
// Mac's own Share screen first (SPK-669). Pictures and files go in from the composer's attach button
// or a drop anywhere on the window; they wait above the composer and go with the next request.
//
// Reached by clicking the bar (or its expand button), View › Expand Call (⇧⌘E) and the menu bar
// icon's menu. The same window grows on into the full app (Open Speakeasy, ⇧⌘E again), where the
// call docks at the bottom (`MacCallDock`). Collapse (⇧⌘M, Esc, or the close button) shrinks it back
// to the bar; the call never ends from closing a window. Each size remembers itself.

/// Sends a typed turn to the live call (`POST /voice/interactions/{id}/input-text`) and shows it in
/// the transcript once the server took it. Mirrors the iPhone's `TypedTurnSender`, minus attachments.
@MainActor
final class MacCallTyping: ObservableObject {
    /// One per app: the call view and the app's call dock share the draft (SPK-750).
    static let shared = MacCallTyping()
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
    @State private var followsTail = true
    @ObservedObject var voice: VoicePanelModel
    @ObservedObject var now: MacNowModel
    @ObservedObject var typing: MacCallTyping
    @ObservedObject private var presentation = MacNowPresentation.shared
    /// The server takes typed turns (`/voice/status` input_text).
    var canType: Bool
    let onCollapse: () -> Void
    let onOpenHome: (String?) -> Void
    @State private var dropTargeted = false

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
                            .onGeometryChange(for: Bool.self) { geometry in
                                guard let bounds = geometry.bounds(of: .scrollView) else { return true }
                                return bounds.maxY >= -28
                            } action: { followsTail = $0 }
                    }
                    .padding(.horizontal, 16).padding(.vertical, 10)
                    .transaction { $0.animation = nil }   // words arriving: no per-word animation
                }
                .accessibilityIdentifier("mac-call-transcript")
                .onAppear { proxy.scrollTo("call-bottom", anchor: .bottom) }
                .onChange(of: turns.last?.text) { _, _ in if followsTail { proxy.scrollTo("call-bottom", anchor: .bottom) } }
                .onChange(of: turns.count) { _, _ in if followsTail { proxy.scrollTo("call-bottom", anchor: .bottom) } }
            }
            MacCallPanel(voice: voice, typing: typing, canType: canType)
                .padding(.horizontal, 12).padding(.bottom, 12)
        }
        .background(HistoryLook.window)
        .overlay {
            if dropTargeted {
                RoundedRectangle(cornerRadius: 12, style: .continuous).strokeBorder(JobLook.brass, lineWidth: 2)
                    .padding(4).allowsHitTesting(false)
            }
        }
        .onDrop(of: [.fileURL], isTargeted: $dropTargeted) { providers in
            guard PanelAttachments.accepting(voice) else { return false }
            MacCallAttachments.load(providers) { urls in PanelAttachments.take(fileURLs: urls, into: voice) }
            return true
        }
        .onAppear { now.start() }
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("mac-call-screen")
    }

    // MARK: Header: who and how long, Open Speakeasy and Collapse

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
            // SPK-750: the same window grows into the whole app, the call docked at its bottom.
            Button { onOpenHome(nil) } label: { Image(systemName: "arrow.up.left.and.arrow.down.right") }
                .help("Open Speakeasy here (⇧⌘E)").accessibilityLabel("Open Speakeasy")
                .accessibilityIdentifier("mac-call-open-home")
            Button(action: onCollapse) { Image(systemName: "arrow.down.right.and.arrow.up.left") }
                .help("Collapse to the call bar (⇧⌘M)").accessibilityLabel("Collapse to call bar")
                .accessibilityIdentifier("mac-call-collapse")
                // SPK-734: no bare Esc shortcut here: it beat the message field, so Esc while typing
                // collapsed the call. The field owns Esc (clear, then leave); Esc that reaches the
                // window after that collapses (SpeakeasyWindow.onEscape). ⇧⌘M still collapses.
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
}

/// The call in the full app (SPK-750; Geo 12-02 "the call lives in it"): the app's call surface,
/// docked at the bottom of whatever is in the middle, like the iPhone's call panel at the bottom of
/// Home. Who and how long, the transcript one click away, then the same panel as the call view
/// (the words being said, Share screen · Mute · Pause · Listen · Type · End, pictures waiting).
/// Collapse to Call Bar shrinks this same window back into the bar.
struct MacCallDock: View {
    @State private var followsTail = true
    @ObservedObject var voice: VoicePanelModel
    @ObservedObject var typing: MacCallTyping
    var canType: Bool
    @ObservedObject private var presentation = MacNowPresentation.shared
    @AppStorage("speakeasy.callDockTranscript") private var transcriptOpen = false
    private var paused: Bool { voice.state.connection == .paused }
    private var turns: [TranscriptTurn] { voice.state.transcript.filter { !$0.cleanedText.isEmpty } }

    var body: some View {
        VStack(spacing: 8) {
            HStack(spacing: 10) {
                Text(paused ? "Call paused" : "On call with \(voice.state.assistantName)")
                    .font(.system(size: 12.5, weight: .semibold)).lineLimit(1)
                if let since = presentation.callStartedAt {
                    TimelineView(.periodic(from: since, by: 1)) { ctx in
                        Text(MacNowLayout.callClock(seconds: ctx.date.timeIntervalSince(since)))
                            .font(.caption.monospacedDigit()).foregroundStyle(.secondary)
                    }
                    .accessibilityLabel("Call time")
                }
                Spacer(minLength: 0)
                Button { withAnimation(.easeInOut(duration: 0.18)) { transcriptOpen.toggle() } } label: {
                    Label(transcriptOpen ? "Hide transcript" : "Transcript",
                          systemImage: transcriptOpen ? "chevron.down" : "text.bubble")
                        .font(.system(size: 11.5, weight: .medium))
                }
                .help(transcriptOpen ? "Hide what's been said" : "Show what's been said on this call")
                .accessibilityIdentifier("mac-call-dock-transcript")
                Button { presentation.collapseCall() } label: { Image(systemName: "arrow.down.right.and.arrow.up.left") }
                    .help("Collapse to the call bar (⇧⌘M)").accessibilityLabel("Collapse to call bar")
                    .accessibilityIdentifier("mac-call-dock-collapse")
            }
            .buttonStyle(.borderless)
            .padding(.horizontal, 6)
            if transcriptOpen {
                ScrollViewReader { proxy in
                    ScrollView {
                        VStack(alignment: .leading, spacing: 8) {
                            if turns.isEmpty {
                                Text("What you and \(voice.state.assistantName) say shows here.")
                                    .font(.callout).foregroundStyle(.secondary)
                            }
                            ForEach(turns) { turn in
                                TranscriptBubble(turn: turn, assistantName: voice.state.assistantName).id("dock-\(turn.id)")
                            }
                            Color.clear.frame(height: 1).id("dock-bottom")
                            .onGeometryChange(for: Bool.self) { geometry in
                                guard let bounds = geometry.bounds(of: .scrollView) else { return true }
                                return bounds.maxY >= -28
                            } action: { followsTail = $0 }
                        }
                        .padding(.horizontal, 6)
                        .transaction { $0.animation = nil }
                    }
                    .frame(maxHeight: 200)
                    .accessibilityIdentifier("mac-call-dock-transcript-list")
                    .onAppear { proxy.scrollTo("dock-bottom", anchor: .bottom) }
                    .onChange(of: turns.last?.text) { _, _ in if followsTail { proxy.scrollTo("dock-bottom", anchor: .bottom) } }
                }
                .transition(.opacity)
            }
            MacCallPanel(voice: voice, typing: typing, canType: canType)
        }
        .padding(.horizontal, 12).padding(.top, 8).padding(.bottom, 12)
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("mac-home-call-dock")
    }
}

/// The call's own panel (the iPhone's call panel): the orb and the words being said, then the
/// buttons. Shared by the call view and the app's call dock.
struct MacCallPanel: View {
    @ObservedObject var voice: VoicePanelModel
    @ObservedObject var typing: MacCallTyping
    var canType: Bool
    @State private var typingOpen = false
    @FocusState private var fieldFocused: Bool

    private var p: PillPresentation { present(voice.state) }
    private var paused: Bool { voice.state.connection == .paused }

    var body: some View { panel }

    // MARK: The call panel: the orb and the words, then the buttons

    private var panel: some View {
        VStack(spacing: 10) {
            captionRow
            if let notice = voice.shareNotice {
                Button { if notice.action == .openScreenSettings { voice.onOpenScreenSettings() } } label: {
                    Text(notice.text).font(.caption).foregroundStyle(.secondary)
                }
                .buttonStyle(.plain).disabled(notice.action != .openScreenSettings)
                .frame(maxWidth: .infinity, alignment: .leading)
                .accessibilityIdentifier("mac-call-share-notice")
            }
            if !voice.pendingAttachments.isEmpty {
                PendingAttachmentsRow(items: voice.pendingAttachments, onRemove: voice.onRemoveAttachment,
                                      onRetry: voice.onRetryAttachment)
                    .accessibilityIdentifier("mac-call-attachments")
            }
            if typingOpen && canType { composer }
            HStack(spacing: 14) {
                Spacer(minLength: 0)
                // Mac only: show the assistant your screen. Hidden while paused (nothing looks), like Mute.
                if !paused && voice.screenState != .unavailable {
                    screenButton
                }
                if !paused {
                    round(p.micMuted ? "mic.slash.fill" : "mic.fill", label: p.micMuted ? "Unmute" : "Mute",
                          fill: p.micMuted ? Color.orange.opacity(0.9) : Color.primary.opacity(0.1),
                          enabled: p.micEnabled, id: "mac-call-mute", action: voice.onToggleMic)
                }
                if let label = p.pauseLabel {
                    round(paused ? "play.fill" : "pause.fill", label: paused ? label : "Pause call",
                          fill: paused ? JobLook.brass.opacity(0.85) : Color.primary.opacity(0.1), enabled: p.pauseEnabled,
                          id: paused ? "mac-call-resume" : "mac-call-pause", action: voice.onTogglePause,
                          help: (paused ? "Resume the call where you left off."
                                        : "Pause the call: the voice stops listening and answering; tasks keep running.")
                              + (voice.pauseShortcutHint.isEmpty ? "" : "\n" + voice.pauseShortcutHint))
                }
                // Listening mode (Settings › Beta): pauses the call and hears the room; again turns it off.
                if voice.roomOffered && (voice.state.connection == .live || paused) {
                    let on = voice.room?.isOn == true
                    round(on ? "ear.fill" : "ear", label: on ? "Stop listening" : "Listen to the room",
                          fill: on ? JobLook.brass.opacity(0.85) : Color.primary.opacity(0.1),
                          enabled: on || voice.roomBlocked == nil, id: "mac-call-listen", action: voice.onToggleRoom,
                          help: on ? "Stop listening and ask about what was heard."
                                   : (voice.roomBlocked ?? "Listening mode: pause the call and hear the room without answering."))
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
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("mac-call-panel")
    }

    private var screenButton: some View {
        let state = voice.screenState
        let on = state == .on
        let label = on ? "Stop sharing screen" : (state == .needsPermission ? "Share screen (needs Screen Recording)" : "Share screen")
        let help = on ? "Stop sharing your screen."
            : state == .needsPermission ? "Share your screen. Screen Recording is off for Speakeasy; allow it in Settings."
            : "Share your screen: new requests carry a picture of the window you're in."
        return round(on ? "eye.fill" : "eye", label: label,
                     fill: on ? Tokens.screen.opacity(0.85) : Color.primary.opacity(0.1), ink: on ? .white : .primary,
                     enabled: true, id: "mac-call-screen-share",
                     action: state == .needsPermission ? voice.onOpenScreenSettings : voice.onToggleScreen,
                     help: help + (voice.screenShortcutHint.isEmpty ? "" : "\n" + voice.screenShortcutHint))
            .overlay(alignment: .topTrailing) {
                if state == .needsPermission {
                    Circle().fill(Color.orange).frame(width: 9, height: 9).offset(x: -3, y: 3).allowsHitTesting(false)
                }
            }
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
                if voice.attachmentsSupported {
                    Button { MacCallAttachments.choose(into: voice) } label: {
                        Image(systemName: "plus.circle.fill").font(.title2).foregroundStyle(.secondary)
                    }
                    .buttonStyle(.borderless)
                    .disabled(voice.pendingAttachments.count >= AttachmentPolicy.maxAttachments)
                    .help("Add a picture or file. It goes with your next request, typed or said.")
                    .accessibilityLabel("Add a picture or file")
                    .accessibilityIdentifier("mac-call-attach")
                }
                TextField("Message \(voice.state.assistantName)", text: $typing.draft)
                    .textFieldStyle(.plain).focused($fieldFocused)
                    .onSubmit { typing.send() }
                    // SPK-734: Esc clears what's typed, then leaves the field (then the call view's
                    // window's Esc collapses it), the way Home's composer does.
                    .onExitCommand {
                        switch MacCallBar.escStep(draft: typing.draft, fieldFocused: true) {
                        case .clearDraft: typing.draft = ""
                        case .leaveField, .collapse: fieldFocused = false
                        }
                    }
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
                       id: String, action: @escaping () -> Void, help: String? = nil) -> some View {
        Button(action: action) {
            Image(systemName: symbol).font(.system(size: 17, weight: .semibold))
                .foregroundStyle(ink)
                .frame(width: 48, height: 48)
                .background(Circle().fill(fill))
                .contentShape(Circle())
        }
        .buttonStyle(.plain)
        .disabled(!enabled).opacity(enabled ? 1 : 0.45)
        .help(help ?? label).accessibilityLabel(label)
        .accessibilityIdentifier(id)
    }
}

/// Pictures and files for the call from the expanded view (SPK-669): the composer's attach button
/// (an open panel) and drops on the window. Both end in `PanelAttachments.take(fileURLs:)`, the same
/// encoding and limits as a drop on the call bar.
@MainActor
enum MacCallAttachments {
    static func choose(into voice: VoicePanelModel) {
        guard PanelAttachments.accepting(voice) else { return }
        let panel = NSOpenPanel()
        panel.allowsMultipleSelection = true
        panel.canChooseDirectories = false
        panel.allowedContentTypes = [.image, .pdf, .plainText, .json, .movie]
        panel.message = "Add a picture or file. It goes with your next request."
        panel.begin { result in
            guard result == .OK else { return }
            let urls = panel.urls
            Task { @MainActor in PanelAttachments.take(fileURLs: urls, into: voice) }
        }
    }

    /// File URLs from a drop, in drop order, handed over on the main actor.
    static func load(_ providers: [NSItemProvider], _ done: @escaping @MainActor ([URL]) -> Void) {
        let group = DispatchGroup()
        let box = DroppedURLs(count: providers.count)
        for (i, provider) in providers.enumerated() where provider.canLoadObject(ofClass: URL.self) {
            group.enter()
            _ = provider.loadObject(ofClass: URL.self) { url, _ in
                if let url, url.isFileURL { box.set(i, url) }
                group.leave()
            }
        }
        group.notify(queue: .main) { MainActor.assumeIsolated { done(box.urls) } }
    }
}

/// Collects a drop's URLs as they load (the loads call back on any queue).
private final class DroppedURLs: @unchecked Sendable {
    private let lock = NSLock()
    private var slots: [URL?]
    init(count: Int) { slots = Array(repeating: nil, count: count) }
    func set(_ i: Int, _ url: URL) { lock.lock(); slots[i] = url; lock.unlock() }
    var urls: [URL] { lock.lock(); defer { lock.unlock() }; return slots.compactMap { $0 } }
}

