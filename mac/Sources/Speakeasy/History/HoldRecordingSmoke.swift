#if DEBUG
import AppKit
import SpeakeasyClient
import SpeakeasyCore

/// `--hold-recording-smoke <dir>` (SPK-670): closing the window while a voice message is being
/// recorded keeps it. Starts a (fake-mic) recording on Home, closes the window, reopens it and checks
/// the clip is there unsent; the same for typed words, for a "relaunch" (a fresh composer reading the
/// saved draft) and for a voice note on a session page. Invented data, a scratch defaults suite and
/// clip folder; no server, no microphone. Prints PASS/FAIL lines and exits 1 on any failure.
@MainActor
enum HoldRecordingSmoke {
    private static var controller: HistoryWindowController?
    private static var failures = 0

    private static func check(_ ok: Bool, _ what: String) {
        print((ok ? "PASS " : "FAIL ") + what)
        if !ok { failures += 1 }
    }

    static func run(dir: String) {
        try? FileManager.default.createDirectory(atPath: dir, withIntermediateDirectories: true)
        VoiceClipStore.folder = URL(fileURLWithPath: dir).appendingPathComponent("clips", isDirectory: true)
        let suite = "speakeasy.hold-recording-smoke"
        let defaults = UserDefaults(suiteName: suite)!
        defaults.removePersistentDomain(forName: suite)

        let c = HistoryWindowController()
        controller = c
        let backend = DemoHistoryBackend()
        c.store.backend = backend
        c.store.recorder = FakeClipRecorder()
        c.store.scheduleDictation.recorder = SilentRecorder()
        c.store.nowSupported = true
        c.store.voiceNotesSupported = true
        MacNowModel.shared.demo = MacDemoNow.home()
        let composer = MacHomeComposerModel.shared
        composer.demo = true
        composer.recorder = FakeClipRecorder()
        composer.voiceNotesSupported = true
        composer.keepAcrossLaunches(defaults)
        if let look = ProcessInfo.processInfo.environment["HISTORY_APPEARANCE"] {
            NSApp.appearance = NSAppearance(named: look == "light" ? .aqua : .darkAqua)
        }
        c.show()
        c.window?.setContentSize(NSSize(width: 1040, height: 720))

        Task { @MainActor in
            @MainActor func pause(_ s: Double) async { try? await Task.sleep(nanoseconds: UInt64(s * 1_000_000_000)) }
            @MainActor func close() { if let w = c.window { w.performClose(nil); if w.isVisible { w.close() } } }
            @MainActor func shot(_ name: String) {
                do { try HistoryShots.snapshot(c, to: "\(dir)/\(name).png"); print("shot \(dir)/\(name).png") }
                catch { print("FAIL shot \(name): \(error)"); failures += 1 }
            }
            await pause(0.8)

            // 1. Home: recording → close → reopen: the clip is kept, unsent, with Send.
            c.store.goHome()
            composer.tapMic()
            await pause(1.0)
            check(composer.recording, "Home: recording started")
            c.store.open(backend.sessions.first?.id ?? "sample")
            await pause(0.6)
            check(composer.recording, "Home note stays active in a chat")
            shot("home-note-in-chat")
            c.store.goHome()
            close()
            await pause(0.4)
            check(c.window?.isVisible != true, "Home: window closed")
            check(!composer.recording, "Home: closing stopped the mic")
            check(composer.failedClip != nil && composer.clipHeld, "Home: the clip is kept, unsent")
            check(composer.notice == MacHomeComposerModel.heldText, "Home: the field says it wasn't sent")
            check(composer.failedClip.flatMap { VoiceClipStore.audio($0.id) } != nil, "Home: the recording is on disk")
            check(MacHomeComposerModel.Kept.clip() != nil, "Home: the kept clip is saved for next launch")
            c.show()
            await pause(1.0)
            check(composer.clipHeld, "Home: reopened, the clip is still there")
            shot("home-held-clip")

            // 2. A relaunch: a fresh composer finds the kept clip.
            let relaunched = MacHomeComposerModel(now: MacNowModel.shared)
            relaunched.keepAcrossLaunches(defaults)
            check(relaunched.clipHeld && relaunched.failedClip?.id == composer.failedClip?.id,
                  "Relaunch: the kept clip comes back")

            // 3. Sending it clears it (demo: nothing leaves the Mac).
            composer.retryVoiceNote()
            check(!composer.clipHeld && composer.failedClip == nil && MacHomeComposerModel.Kept.clip() == nil,
                  "Home: Send takes the kept clip and forgets it")

            // 4. Typed words survive close/reopen and a relaunch.
            let words = "Find a quiet cafe near the park with outdoor seats"
            composer.draft = words
            close()
            await pause(0.4)
            c.show()
            await pause(0.8)
            check(composer.draft == words, "Home: typed words survive close/reopen")
            let relaunched2 = MacHomeComposerModel(now: MacNowModel.shared)
            relaunched2.keepAcrossLaunches(defaults)
            check(relaunched2.draft == words, "Relaunch: typed words come back")
            shot("home-typed-draft")
            composer.draft = ""
            check(MacHomeComposerModel.Kept.draft() == nil, "Home: an emptied field forgets the saved words")

            // 5. A session page: a voice note being recorded stays as an unsent bubble with Retry.
            let session = backend.sessions.first?.id ?? ""
            c.store.open(session)
            await pause(1.0)
            c.store.tapMic()
            await pause(1.0)
            check(c.store.voice.flow.isRecording, "Session: recording started")
            c.store.goHome()
            await pause(0.5)
            check(c.store.noteAway && c.store.voice.flow.isRecording, "Home shows the floating chat note")
            shot("away-note")
            c.store.open(session)
            check(!c.store.noteAway && c.store.voice.flow.isRecording, "Return restores the recording")
            c.store.open("another-chat")
            c.store.setCallLive(true)
            check(c.store.outbox.items.contains { $0.voiceNote != nil && $0.request.sessionID == session }, "Call held in original chat")
            c.store.setCallLive(false)
            c.store.open(session)
            c.store.tapMic()
            await pause(0.6)
            close()
            await pause(0.4)
            let held = c.store.outbox.items.first { $0.voiceNote != nil }
            check(held?.phase == .failed(HistoryStore.heldVoiceText), "Session: the voice note is kept unsent")
            check(!c.store.voice.flow.isBusy, "Session: closing stopped the mic")
            c.show()
            await pause(1.2)
            check(c.store.outbox.items.contains { $0.voiceNote != nil }, "Session: reopened, the voice note is still there")
            shot("session-held-voice-note")

            let deadline = NoteDeadline()
            var fired = 0
            deadline.arm(seconds: 0.04) { fired += 10 }
            deadline.arm(seconds: 0.08) { fired += 1 }
            await pause(0.3)
            check(fired == 1, "Only the current recording deadline fires")
            defaults.removePersistentDomain(forName: suite)
            print(failures == 0 ? "hold-recording smoke: ALL PASS" : "hold-recording smoke: \(failures) FAILED")
            exit(failures == 0 ? 0 : 1)
        }
    }
}

/// A microphone that records an invented few-second clip (no audio hardware).
@MainActor
final class FakeClipRecorder: VoiceMessageRecording {
    private var started: Date?
    func authorize(_ done: @escaping @MainActor (Bool, Bool) -> Void) { done(true, true) }
    func authorizeMic(_ done: @escaping @MainActor (Bool) -> Void) { done(true) }
    func start(partial: @escaping @MainActor (String) -> Void, level: @escaping @MainActor (Float) -> Void,
               finished: @escaping @MainActor (String?, String?) -> Void) -> Bool { false }
    func stop() {}
    func cancel() { started = nil }
    func startClip(level: @escaping @MainActor (Float) -> Void) -> Bool { started = Date(); level(0.4); return true }
    func finishClip() -> (audio: Data, duration: TimeInterval, levels: [Double])? {
        guard let started else { return nil }
        self.started = nil
        let duration = max(0.5, Date().timeIntervalSince(started))
        return (Data(repeating: 7, count: 4096), duration, (0..<40).map { Double($0 % 7) / 7 })
    }
}
#endif
