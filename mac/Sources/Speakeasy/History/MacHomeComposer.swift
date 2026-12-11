import AppKit
import SpeakeasyClient
import SpeakeasyCore
import SwiftUI
import UniformTypeIdentifiers

// Home's composer on the Mac (SPK-198), matching the iPhone and iPad: the session page's composer at
// the bottom of the Now column, with the round call button beside it. Typing (↩) or a voice message
// starts a NEW chat and task at once; it shows on Home as a working card and Home stays where it is
// (nothing opens beside it). On a call the bar becomes the call's dock.

@MainActor
final class MacHomeComposerModel: ObservableObject {
    static let shared = MacHomeComposerModel(now: .shared)

    /// The words (Geo 11-30, latency): typing changes only this box, which the composer bar alone
    /// observes, so Home's thread and widgets don't redraw per keystroke.
    let words = ComposerText()
    var draft: String {
        get { words.text }
        set { if words.text != newValue { words.text = newValue } }
    }
    private func wireWords() {
        words.changed = { [weak self] text in if self?.keeps == true { Kept.saveDraft(text) } }
    }
    /// Bumped to put the cursor in the field (a "Try asking" chip filled it).
    @Published private(set) var focusToken = 0
    @Published private(set) var sending = false
    /// Counts sends (typed or voice) so Home's thread can bring the newest message into view (SPK-533).
    @Published private(set) var sentCount = 0
    /// Why the last send didn't go (the words are back in the field; a voice message can be retried).
    @Published var notice: String?
    @Published private(set) var failedClip: Clip?
    /// `failedClip` was never sent: the window closed or the app quit while it was recording (SPK-670).
    @Published private(set) var clipHeld = false
    /// Recording a voice message: when it started (nil = not recording). `asking` = waiting on the mic prompt.
    @Published private(set) var recordingSince: Date?
    @Published private(set) var asking = false
    @Published private(set) var level: Float = 0
    /// Servers with `new_voice_notes`: the mic shows.
    @Published var voiceNotesSupported = false
    /// Plugins with `home_chat`: Home is a chat with a coordinator (it replies; jobs only for real work).
    var homeChat = false
    /// Home's model menu (plugins with `work` in `/voice/home/model`): the model jobs from Home run
    /// on, and the chat's own model as a secondary choice.
    @Published var homeModel: HomeModelStatus?

    /// The profile Home's title line names (the iPhone's top line); "Hermes" until the server says.
    @Published var profileName = "Hermes"

    func loadHomeModel() async {
        guard let api = api() else { return }   // older plugins: no route, no menu
        if let roster = try? await api.profiles(), let own = roster.own, !own.name.isEmpty { profileName = own.name }
        if let status = try? await api.homeModel() { homeModel = status }
    }

    /// nil = back to the default (Hermes' default model for jobs; Auto for the chat).
    func chooseHomeModel(work: Bool, _ id: String?) {
        guard let api = api() else { return }
        Task {
            do { homeModel = work ? try await api.setHomeWorkModel(id) : try await api.setHomeModel(id) }
            catch { notice = "Couldn't change the model." }
        }
    }

    struct Pick: Identifiable {
        let id = UUID()
        let url: URL
        var encoded: EncodedAttachment?
        var serverID: String?
        var progress: Double = 0
        var failure: String?
    }
    @Published private(set) var picks: [Pick] = []
    private var sendID: String?
    private var lastSentText: String?
    var canSend: Bool {
        !sending && !recording && (TaskMessageRequest.clean(draft) != nil || !picks.isEmpty)
            && picks.allSatisfy { $0.serverID != nil && $0.failure == nil }
    }

    func chooseFiles() {
        guard !sending, !recording else { return }
        let panel = NSOpenPanel()
        panel.allowsMultipleSelection = true
        panel.canChooseDirectories = false
        let gate = VideoAttachmentGate(status())
        panel.allowedContentTypes = gate.offered([.image, .pdf, .plainText, .json])
        panel.message = gate.offersVideos
            ? "Add a clip, picture or document. Videos: up to 10 MB and 2 minutes."
            : "Add a picture or document."
        panel.begin { [weak self] result in
            guard result == .OK else { return }
            Task { @MainActor in self?.addFiles(panel.urls) }
        }
    }

    func addFiles(_ urls: [URL]) {
        guard !sending, !recording else { return }
        let gate = VideoAttachmentGate(status())
        for url in urls {
            // Before the count guard so a refused video takes no slot.
            if let refusal = gate.refusal(for: url, contentType: try? url.resourceValues(forKeys: [.contentTypeKey]).contentType) {
                notice = refusal; continue
            }
            guard picks.count < AttachmentPolicy.maxAttachments else {
                notice = "You can attach up to three items."; break
            }
            let pick = Pick(url: url)
            picks.append(pick)
            retryPick(pick.id)
        }
        sendID = nil
    }

    func removePick(_ id: UUID) {
        guard !sending, let pick = picks.first(where: { $0.id == id }) else { return }
        picks.removeAll { $0.id == id }; sendID = nil
        if let serverID = pick.serverID, let api = api() {
            Task { try? await api.removeStagedAttachment(id: serverID) }
        }
    }

    func retryPick(_ id: UUID) {
        guard let index = picks.firstIndex(where: { $0.id == id }), picks[index].serverID == nil else { return }
        picks[index].failure = nil; picks[index].progress = 0
        let url = picks[index].url
        Task { [weak self] in
            guard let self else { return }
            do {
                // Decode off the UI thread; retain the original video's bytes.
                let encoded = try await Task.detached(priority: .utility) { try AttachmentEncoder.encode(fileAt: url) }.value
                guard let i = self.picks.firstIndex(where: { $0.id == id }) else { return }
                self.picks[i].encoded = encoded
                guard let api = self.api() else { throw URLError(.notConnectedToInternet) }
                let staged = try await api.stageAttachment(encoded, as: encoded.kind == .image ? .picture : .file) { [weak self] value in
                    Task { @MainActor in
                        guard let self, let i = self.picks.firstIndex(where: { $0.id == id }) else { return }
                        self.picks[i].progress = value
                    }
                }
                guard let i = self.picks.firstIndex(where: { $0.id == id }) else {
                    try? await api.removeStagedAttachment(id: staged.id); return
                }
                self.picks[i].serverID = staged.id; self.picks[i].progress = 1
            } catch {
                if let i = self.picks.firstIndex(where: { $0.id == id }) {
                    self.picks[i].failure = HistoryStore.message(error)
                }
            }
        }
    }

    struct Clip: Equatable {
        let id: String
        let audio: Data
        let duration: TimeInterval
        let levels: [Double]
    }

    var api: () -> ServerClient? = { nil }
    /// The paired Hermes's current status, read on each admission; nil until it loads (SPK-230).
    var status: () -> ServerStatus? = { nil }
    var recorder: VoiceMessageRecording = VoiceMessageRecorder()
    let now: MacNowModel
    /// Screenshots: nothing leaves the Mac; sending only adds the working card.
    var demo = false

    init(now: MacNowModel) { self.now = now; wireWords() }
    convenience init() { self.init(now: .shared) }

    var recording: Bool { recordingSince != nil || asking }

    /// A "Try asking" chip: the words go in the field; nothing is sent until Send.
    func fill(_ text: String) {
        draft = text
        if !clipHeld { notice = nil }   // SPK-670: a kept voice message stays offered
        focusToken += 1
    }

    /// ↩ / Send: the words start a new chat + task, no call, no navigation.
    func send() {
        guard canSend else { return }
        let clean = TaskMessageRequest.clean(draft) ?? ""
        let clientID = (lastSentText == clean ? sendID : nil) ?? UUID().uuidString
        sendID = clientID; lastSentText = clean
        let attachments = picks.compactMap(\.serverID)
        let title = clean.isEmpty ? "Review attached media" : String(clean.split(whereSeparator: \.isWhitespace).joined(separator: " ").prefix(80))
        if !clipHeld { notice = nil }   // SPK-670: a kept voice message stays offered
        if homeChat && !demo { now.echo.begin(id: clientID, text: clean.isEmpty ? title : clean) }
        draft = ""
        sentCount += 1
        if homeChat && !demo {
            sendToChat(clean, attachments: attachments, clientID: clientID)
            return
        }
        now.addPending(id: clientID, title: title)
        if demo { return }
        sending = true
        Task { [weak self] in
            guard let self else { return }
            defer { self.sending = false }
            do {
                guard let api = self.api() else { throw URLError(.notConnectedToInternet) }
                let started = try await api.startChatSession(text: clean, attachments: attachments, clientID: clientID)
                self.picks.removeAll(); self.sendID = nil
                self.now.pendingStarted(id: clientID, runID: started.runID, sessionID: started.sessionID)
                await self.now.refresh()
            } catch {
                self.now.dropPending(clientID)
                if self.draft.isEmpty { self.draft = clean }
                self.notice = HistoryStore.message(error)
            }
        }
    }

    // MARK: Voice message (stop = sent)

    /// Admission returns the first words. The next snapshot reconciles them and adds job cards.
    private func sendToChat(_ clean: String, attachments: [String], clientID: String) {
        sending = true
        let target = api()
        Task { [weak self] in
            guard let self else { return }
            defer { self.sending = false }
            do {
                guard let api = target else { throw URLError(.notConnectedToInternet) }
                let response = try await api.homeMessage(text: clean, attachments: attachments, clientID: clientID)
                guard self.api() === api else { self.now.echo.remove(id: clientID); return }
                self.now.echo.admit(id: clientID, response: response, snapshot: self.now.home?.stream)
                self.picks.removeAll(); self.sendID = nil
                self.now.changed(revision: nil)
            } catch {
                self.now.echo.remove(id: clientID)
                guard self.api() === target else { return }
                if self.draft.isEmpty { self.draft = clean }
                self.notice = HistoryStore.message(error)
            }
        }
    }

    func tapMic() { startVoiceMessage() }

    /// The mic button and the hold-to-record shortcut (SPK-764): ask for the mic once, then record.
    /// `started` says whether the mic really came on (false: no permission, or it failed to start).
    private let deadline = NoteDeadline()
    static weak var chatOwner: HistoryStore?

    func startVoiceMessage(_ started: @escaping @MainActor (Bool) -> Void = { _ in }) {
        guard Self.chatOwner == nil, voiceNotesSupported, !recording, !sending, !clipHeld else { started(false); return }
        if !clipHeld { notice = nil }   // SPK-670: a kept voice message stays offered
        asking = true
        let generation = deadline.reset()
        recorder.authorizeMic { [weak self] granted in
            guard let self, self.deadline.generation == generation, self.asking else { started(false); return }   // let go before the prompt was answered
            self.asking = false
            guard granted else {
                self.notice = "Speakeasy can't use the microphone. Turn it on in System Settings › Privacy & Security › Microphone."
                started(false)
                return
            }
            guard self.recorder.startClip(level: { [weak self] in self?.level = $0 }) else {
                self.notice = "The microphone didn't start. Try again."
                started(false)
                return
            }
            self.recordingSince = Date()
            self.deadline.arm { [weak self] in self?.holdRecording() }
            started(true)
        }
    }

    func cancelRecording() {
        asking = false
        guard recordingSince != nil else { return }
        deadline.reset()
        recordingSince = nil
        level = 0
        recorder.cancel()
    }

    /// Stop = sent: the whole recording starts the new chat, like a Telegram voice note; Hermes writes
    /// it down and the task works from its words.
    func finishRecording() {
        guard recordingSince != nil else { return }
        deadline.reset()
        recordingSince = nil
        level = 0
        guard let clip = recorder.finishClip(), clip.duration >= 0.4 else {
            notice = VoiceMessageFlow.nothingHeardText
            return
        }
        sendVoiceNote(Clip(id: UUID().uuidString, audio: clip.audio, duration: clip.duration, levels: clip.levels))
    }

    func sendVoiceNote(_ clip: Clip) {
        guard !sending else { return }
        // A new recording sent while an older one is kept leaves the kept one offered (SPK-670).
        if !clipHeld || failedClip?.id == clip.id {
            failedClip = nil
            notice = nil
            if clipHeld { clipHeld = false; if keeps { Kept.saveClip(nil) } }
        }
        VoiceClipStore.save(clip.id, audio: clip.audio,
                            meta: .init(duration: clip.duration, levels: VoiceClipStore.bars(clip.levels)))
        // SPK-764: on a Home with a chat (home_chat) the recording goes into Home's conversation, like
        // the iPhone's Home composer: the coordinator answers or starts a job. Older servers: a new job.
        let chat = homeChat && !demo
        if !chat { now.addPending(id: clip.id, title: "Voice message") }
        sentCount += 1
        if demo { return }
        sending = true
        Task { [weak self] in
            guard let self else { return }
            defer { self.sending = false }
            do {
                guard let api = self.api() else { throw URLError(.notConnectedToInternet) }
                let reply = try await api.sendVoiceNote(VoiceNoteRequest(
                    target: chat ? .home : .newJob, audio: clip.audio, mimeType: VoiceMemoAudio.mimeType, clientID: clip.id,
                    duration: clip.duration))
                if !chat { self.now.pendingStarted(id: clip.id, runID: reply.runID, sessionID: reply.sessionID) }
                self.voiceNoteDelivered?(true)
                await self.now.refresh()
            } catch {
                if !chat { self.now.dropPending(clip.id) }
                self.failedClip = clip
                self.notice = "Your voice message didn't send. " + HistoryStore.message(error)
                self.voiceNoteDelivered?(false)
            }
        }
    }

    /// Told whether each voice message reached Hermes (the hold-to-record shortcut's sounds, SPK-764).
    var voiceNoteDelivered: ((Bool) -> Void)?

    func retryVoiceNote() { if let clip = failedClip { sendVoiceNote(clip) } }
    func clearNotice() {
        if clipHeld, let id = failedClip?.id { VoiceClipStore.discardDraft(id) }
        notice = nil; failedClip = nil
        if clipHeld { clipHeld = false; if keeps { Kept.saveClip(nil) } }
    }

    // MARK: Keeping what you haven't sent (SPK-670)

    static let heldText = "Voice message saved. Not sent."

    /// The window closed (⌘W, the red button) or the app quit while recording: stop the mic and keep
    /// the clip, unsent, with Play, Send and ✕. Nothing is thrown away and nothing goes out unasked
    /// (the iPhone keeps an unsent draft the same way). Typed words simply stay in the field.
    func holdRecording() {
        asking = false
        guard recordingSince != nil else { return }
        deadline.reset()
        recordingSince = nil
        level = 0
        guard let clip = recorder.finishClip(), clip.duration >= 0.4 else { return }
        hold(Clip(id: UUID().uuidString, audio: clip.audio, duration: clip.duration, levels: clip.levels))
    }

    private func hold(_ clip: Clip) {
        VoiceClipStore.save(clip.id, audio: clip.audio,
                            meta: .init(duration: clip.duration, levels: VoiceClipStore.bars(clip.levels)))
        failedClip = clip
        clipHeld = true
        notice = Self.heldText
        if keeps { Kept.saveClip(clip) }
    }

    /// The app's own composer remembers its draft and a held clip across quitting; screenshots and
    /// smokes never touch this Mac's saved draft.
    private(set) var keeps = false
    func keepAcrossLaunches(_ defaults: UserDefaults = .standard) {
        Kept.defaults = defaults
        keeps = true
        if draft.isEmpty, let saved = Kept.draft() { draft = saved }
        if failedClip == nil, let clip = Kept.clip() { failedClip = clip; clipHeld = true; notice = Self.heldText }
    }

    enum Kept {
        static var defaults = UserDefaults.standard
        static let draftKey = "SpeakeasyHomeDraft"
        static let clipKey = "SpeakeasyHomeHeldClip"
        static func saveDraft(_ text: String) {
            if text.isEmpty { defaults.removeObject(forKey: draftKey) } else { defaults.set(text, forKey: draftKey) }
        }
        static func draft() -> String? { defaults.string(forKey: draftKey).flatMap { $0.isEmpty ? nil : $0 } }
        static func saveClip(_ clip: Clip?) {
            guard let clip else { defaults.removeObject(forKey: clipKey); return }
            defaults.set(["id": clip.id, "duration": clip.duration] as [String: Any], forKey: clipKey)
        }
        /// The held clip, if its recording is still on disk.
        static func clip() -> Clip? {
            guard let d = defaults.dictionary(forKey: clipKey), let id = d["id"] as? String,
                  let duration = d["duration"] as? Double, let audio = VoiceClipStore.audio(id) else { return nil }
            return Clip(id: id, audio: audio, duration: duration, levels: VoiceClipStore.meta(id)?.levels ?? [])
        }
    }

    #if DEBUG
    /// Screenshots: a voice message recording for `seconds`.
    func previewRecording(seconds: TimeInterval, level: Float) {
        recordingSince = Date().addingTimeInterval(-seconds); self.level = level
    }
    #endif
}

/// The bottom of Home: the composer, or the call's dock while a call is on.
struct MacHomeBottomBar: View {
    var voice: VoicePanelModel?
    @ObservedObject var composer: MacHomeComposerModel

    var body: some View {
        Group {
            if let voice {
                MacHomeBottomBarLive(voice: voice, composer: composer)
            } else {
                MacHomeComposerBar(model: composer, onCall: nil)
            }
        }
        .overlay(alignment: .top) { Rectangle().fill(Live.hairline).frame(height: 1) }
    }
}

private struct MacHomeBottomBarLive: View {
    @ObservedObject var voice: VoicePanelModel
    @ObservedObject var composer: MacHomeComposerModel
    @ObservedObject private var presentation = MacNowPresentation.shared
    var body: some View {
        if voice.state.connection.isOpen && !voice.state.workOnly {
            // SPK-750: the call lives in the app, docked where the composer was (iPhone parity).
            MacCallDock(voice: voice, typing: MacCallTyping.shared, canType: presentation.canType)
        } else {
            MacHomeComposerBar(model: composer, onCall: voice.onStart)
                .onChange(of: voice.state.connection.isOpen) { _, open in if open { composer.holdRecording() } }
        }
    }
}

/// SPK-750: under a chat (or Scheduled, Board, Files) in the middle, the call stays docked at the
/// bottom of the app while one is on, so it's never off screen in the full app.
struct MacCallDockIfLive: View {
    @ObservedObject var voice: VoicePanelModel
    @ObservedObject private var presentation = MacNowPresentation.shared
    var body: some View {
        if presentation.enabled && voice.state.connection.isOpen && !voice.state.workOnly {
            // A chat has its own message box: the dock's Type stays with Home.
            MacCallDock(voice: voice, typing: MacCallTyping.shared, canType: false)
                .background(HistoryLook.window)
                .overlay(alignment: .top) { Rectangle().fill(Live.hairline).frame(height: 1) }
        }
    }
}

/// The session page's composer look (rounded field, round buttons), plus the brass call button.
struct MacHomeComposerBar: View {
    @ObservedObject var model: MacHomeComposerModel
    var onCall: (() -> Void)?
    /// The words only (Geo 11-30, latency).
    @ObservedObject private var words: ComposerText
    @State private var focused = false

    init(model: MacHomeComposerModel, onCall: (() -> Void)?) {
        self.model = model; self.onCall = onCall
        _words = ObservedObject(wrappedValue: model.words)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            if let notice = model.notice {
                HStack(alignment: .firstTextBaseline, spacing: 8) {
                    Text(notice).font(.system(size: 11.5)).foregroundStyle(Color.primary.opacity(0.85))
                        .fixedSize(horizontal: false, vertical: true)
                    Spacer(minLength: 0)
                    if let clip = model.failedClip {
                        // SPK-670: a clip kept unsent can be heard before it's sent.
                        if model.clipHeld { MacHeldClipPlay(id: clip.id) }
                        Button(model.clipHeld ? "Send" : "Retry") { model.retryVoiceNote() }
                            .buttonStyle(.plain).font(.system(size: 11.5, weight: .semibold)).foregroundStyle(Live.brassText)
                            .accessibilityIdentifier(model.clipHeld ? "mac-home-held-send" : "mac-home-retry")
                    }
                    Button { model.clearNotice() } label: { Image(systemName: "xmark").font(.system(size: 9.5, weight: .bold)) }
                        .buttonStyle(.plain).foregroundStyle(.secondary).accessibilityLabel("Dismiss")
                }
                .padding(.horizontal, 6)
                .accessibilityIdentifier("mac-home-notice")
            }
            if !model.picks.isEmpty {
                ForEach(model.picks) { pick in
                    HStack(spacing: 8) {
                        if let data = pick.encoded?.videoPoster, let image = NSImage(data: data) {
                            Image(nsImage: image).resizable().scaledToFit().frame(width: 52, height: 36)
                        } else if let image = NSImage(contentsOf: pick.url) {
                            Image(nsImage: image).resizable().scaledToFill().frame(width: 52, height: 36)
                                .clipShape(RoundedRectangle(cornerRadius: 6, style: .continuous))
                        } else { Image(systemName: "doc").frame(width: 52, height: 36) }
                        VStack(alignment: .leading, spacing: 3) {
                            Text(pick.url.lastPathComponent).font(.caption).lineLimit(1)
                            if let duration = pick.encoded?.videoDuration {
                                Text(VoiceMessageFlow.clock(duration)).font(.caption2).foregroundStyle(.secondary)
                            }
                            if let failure = pick.failure {
                                Text(failure).font(.caption2).foregroundStyle(.secondary).lineLimit(2)
                            } else if pick.serverID == nil {
                                ProgressView(value: pick.progress).frame(maxWidth: 160)
                                    .accessibilityLabel("Uploading attachment")
                            }
                        }
                        Spacer(minLength: 0)
                        if pick.failure != nil { Button("Retry") { model.retryPick(pick.id) } }
                        Button { model.removePick(pick.id) } label: { Image(systemName: "xmark") }
                            .accessibilityLabel("Remove " + pick.url.lastPathComponent)
                    }
                    .disabled(model.sending)
                }
            }
            // SPK-654: no chips over the field (the iPhone has none): the model is chosen from Home's
            // title at the top.
            // SPK-654: the iPhone's bar: one box ("Ask Hermes" with + and the mic inside), then ONE
            // round brass slot: Call, which turns into Send while there's something to send.
            HStack(alignment: .bottom, spacing: 10) {
                if model.recording { recording } else { typing }
                if !model.recording {
                    if let onCall {
                        MacHomeCallButton(action: onCall, sends: composing, sendEnabled: model.canSend) { model.send() }
                    } else if composing {
                        MacHomeCallButton(action: {}, sends: true, sendEnabled: model.canSend) { model.send() }
                    }
                }
            }
            .animation(.easeInOut(duration: 0.18), value: composing)
        }
        .padding(.horizontal, 14).padding(.top, 10).padding(.bottom, 12)
        .task { await model.loadHomeModel() }
        .onChange(of: model.focusToken) { _, _ in focusToken += 1 }
        .composerDrop(enabled: !model.sending) { model.addFiles($0) }
    }
    @State private var focusToken = 0

    /// Something to send: words or a picked file.
    private var composing: Bool { !words.isBlank || !model.picks.isEmpty }

    private var typing: some View {
        HStack(alignment: .bottom, spacing: 4) {
            inner("plus", help: "Attach a clip, picture or document") { model.chooseFiles() }
                .disabled(model.sending).accessibilityIdentifier("mac-home-attach")
            MacComposerField(text: words, placeholder: model.picks.isEmpty ? "Ask Hermes" : "Add a caption or ask about the clip",
                             font: .systemFont(ofSize: 14), maxLines: 6, enabled: true, focusToken: focusToken,
                             identifier: "mac-home-composer", onSubmit: { model.send() },
                             onFiles: { model.addFiles($0) }, onFocus: { focused = $0 })
                .padding(.vertical, 13)
                .frame(minHeight: 44)
            if model.voiceNotesSupported && !composing && !model.clipHeld && MacHomeComposerModel.chatOwner == nil {
                inner("mic", help: "Record a voice message") { model.tapMic() }
                    .accessibilityIdentifier("mac-home-mic")
            }
        }
        .padding(.horizontal, 6)
        .background(RoundedRectangle(cornerRadius: 22, style: .continuous).fill(HistoryLook.field))
        .overlay(RoundedRectangle(cornerRadius: 22, style: .continuous)
            .strokeBorder(focused ? Live.brass.opacity(0.5) : Live.hairline, lineWidth: focused ? 1 : 0.5))
    }

    /// A glyph inside the box (+, mic): no circle of its own, like the iPhone's field.
    private func inner(_ symbol: String, help: String, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Image(systemName: symbol).font(.system(size: 15, weight: .medium)).foregroundStyle(.secondary)
                .frame(width: 32, height: 44).contentShape(Rectangle())
        }
        .buttonStyle(.plain).help(help).accessibilityLabel(help)
    }

    private var recording: some View {
        HStack(spacing: 10) {
            HStack(spacing: 6) {
                if model.asking { LiveSpinner(size: 10) } else { LiveDot(color: Live.brass, size: 7) }
                if let since = model.recordingSince {
                    TimelineView(.periodic(from: since, by: 1)) { ctx in
                        Text(VoiceMessageFlow.clock(ctx.date.timeIntervalSince(since)))
                            .font(.system(size: 11.5, weight: .semibold).monospacedDigit()).foregroundStyle(Live.brassText)
                            .lineLimit(1).fixedSize()
                    }
                } else {
                    Text("Waiting").font(.system(size: 11.5, weight: .semibold)).foregroundStyle(.secondary)
                }
            }
            TimelineView(.periodic(from: .now, by: 0.1)) { ctx in
                LevelBars(level: model.level, active: model.recordingSince != nil, now: ctx.date)
            }
            .frame(minWidth: 0, maxWidth: .infinity, alignment: .trailing)
            .frame(height: 18)
            .clipped()
            .layoutPriority(-1)
            circle("xmark", help: "Discard (esc)", fill: Color.primary.opacity(0.08), ink: .secondary) { model.cancelRecording() }
                .keyboardShortcut(.cancelAction)
            circle("arrow.up", help: "Send voice message (↩)", fill: Live.brass, ink: JobLook.brassInk) { model.finishRecording() }
                .keyboardShortcut(.defaultAction)
                .disabled(model.recordingSince == nil)
                .accessibilityIdentifier("mac-home-stop")
        }
        .padding(.horizontal, 14).padding(.vertical, 8)
        .frame(minHeight: 40)
        .background(RoundedRectangle(cornerRadius: 20, style: .circular).fill(Live.brass.opacity(0.06)))
        .overlay(RoundedRectangle(cornerRadius: 20, style: .circular).strokeBorder(Live.brass.opacity(0.35), lineWidth: 0.75))
        .accessibilityIdentifier("mac-home-recording")
    }

    private func circle(_ symbol: String, help: String, fill: Color, ink: Color, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Image(systemName: symbol).font(.system(size: 13, weight: .bold)).foregroundStyle(ink)
                .frame(width: 34, height: 34).background(Circle().fill(fill))
        }
        .buttonStyle(.plain).help(help).accessibilityLabel(help)
    }
}

/// Starts a call: the iPhone's flat brass circle (one solid brass, no glow) with the call's waveform,
/// the one coloured control on the bar. The same circle is Send while there's something to send.
struct MacHomeCallButton: View {
    let action: () -> Void
    var sends = false
    var sendEnabled = true
    var onSend: () -> Void = {}
    static let size: CGFloat = 44
    @State private var hover = false
    var body: some View {
        Button(action: sends ? onSend : action) {
            ZStack {
                Image(systemName: "waveform").opacity(sends ? 0 : 1).scaleEffect(sends ? 0.5 : 1)
                Image(systemName: "arrow.up").opacity(sends ? 1 : 0).scaleEffect(sends ? 1 : 0.5)
            }
            .font(.system(size: 17, weight: .bold)).foregroundStyle(JobLook.brassInk)
            .frame(width: Self.size, height: Self.size)
            .background(Circle().fill(HomeAccent.brass.opacity(hover ? 1 : 0.96)))
            .shadow(color: .black.opacity(0.12), radius: 6, y: 2)
            .contentShape(Circle())
            .animation(.spring(response: 0.28, dampingFraction: 0.8), value: sends)
        }
        .buttonStyle(.plain)
        .disabled(sends && !sendEnabled)
        .onHover { hover = $0 }
        .help(sends ? "Send (↩)" : "Start a call")
        .accessibilityLabel(sends ? "Send" : "Start a call")
        .accessibilityIdentifier(sends ? "mac-home-send" : "mac-home-call")
    }
}

/// Empty Home: a small, quiet "All caught up." and a few things to try, which fill the composer.
struct MacNowEmpty: View {
    var onPick: (String) -> Void

    var body: some View {
        VStack(spacing: 12) {
            Text(NowHome.caughtUpLine)
                .font(.callout.weight(.medium)).foregroundStyle(.secondary)
                .accessibilityAddTraits(.isHeader)
                .accessibilityIdentifier("mac-now-caught-up")
            VStack(spacing: 7) {
                Text("Try asking").font(.caption).foregroundStyle(.tertiary)
                ForEach(HomeSuggestions.today(), id: \.self) { line in
                    MacSuggestionChip(text: line) { onPick(line) }
                }
            }
        }
        .frame(maxWidth: .infinity).padding(.vertical, 40)
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("mac-now-empty")
    }
}

private struct MacSuggestionChip: View {
    let text: String
    let action: () -> Void
    @State private var hover = false
    var body: some View {
        Button(action: action) {
            Text(text).font(.callout).foregroundStyle(Color.primary.opacity(0.85))
                .multilineTextAlignment(.center).fixedSize(horizontal: false, vertical: true)
                .padding(.horizontal, 12).padding(.vertical, 7)
                .background(Capsule(style: .circular).fill(Color.primary.opacity(hover ? 0.09 : 0.05)))
                .overlay(Capsule(style: .circular).strokeBorder(Live.hairline))
                .contentShape(Capsule(style: .circular))
        }
        .buttonStyle(.plain)
        .onHover { hover = $0 }
        .help("Puts these words in the box below")
        .accessibilityIdentifier("mac-now-suggestion")
    }
}

/// "Try asking" lines for an empty Home: invented, everyday asks; three a day, the same all day.
enum HomeSuggestions {
    static let all = ["Find me a standing desk under $400", "Plan a Saturday in the city for two",
                      "Compare three tomato seeds for a shady garden", "Draft a thank-you note to my neighbor",
                      "What's on my calendar this week?", "Find a cabin two hours away for next weekend",
                      "Sort this week's photos into albums", "Check if my flight on Friday is on time"]
    static func today(_ date: Date = Date(), count: Int = 3) -> [String] {
        let day = Calendar.current.ordinality(of: .day, in: .era, for: date) ?? 0
        return (0..<count).map { all[(day * count + $0) % all.count] }
    }
}

/// Play / stop for a voice message kept unsent (SPK-670).
private struct MacHeldClipPlay: View {
    let id: String
    @ObservedObject private var player = VoiceClipPlayer.shared
    var body: some View {
        let playing = player.playing == id
        Button { player.toggle(id) } label: {
            Image(systemName: playing ? "stop.fill" : "play.fill").font(.system(size: 10, weight: .bold))
        }
        .buttonStyle(.plain).foregroundStyle(Live.brassText)
        .help(playing ? "Stop" : "Play")
        .accessibilityLabel(playing ? "Stop" : "Play the voice message")
        .accessibilityIdentifier("mac-home-held-play")
    }
}

/// A canceled sleeper must not stop a later recording, even after a quick restart.
@MainActor final class NoteDeadline {
    private(set) var generation = UUID()
    private var timer: Task<Void, Never>?
    @discardableResult func reset() -> UUID {
        timer?.cancel()
        timer = nil
        generation = UUID()
        return generation
    }
    func arm(seconds: TimeInterval = VoiceMessageFlow.voiceNoteLimit, hold: @escaping @MainActor () -> Void) {
        let id = reset()
        timer = Task { [weak self] in
            do { try await Task.sleep(for: .seconds(seconds)) } catch { return }
            guard !Task.isCancelled, self?.generation == id else { return }
            hold()
        }
    }
}
