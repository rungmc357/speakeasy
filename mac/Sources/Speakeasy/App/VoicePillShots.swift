#if DEBUG
import AppKit
import SpeakeasyCore
import SwiftUI

/// `--voice-pill-shots <dir>` (SPK-773): the hold-to-record pill in each state, light and dark, plus
/// focus checks: the pill never becomes the key window, never moves keyboard focus out of the window
/// you're typing in, and never brings Speakeasy to the front over another app. Invented states, no
/// shortcut, no microphone, no server. Prints PASS/FAIL lines and exits 1 on any failure.
@MainActor
enum VoicePillShots {
    private static var failures = 0
    private static var controller: VoicePillController?
    private static var typing: NSWindow?
    private static var said: [String] = []

    private static func check(_ ok: Bool, _ what: String) {
        print((ok ? "PASS " : "FAIL ") + what)
        if !ok { failures += 1 }
    }

    static func run(dir: String) {
        try? FileManager.default.createDirectory(atPath: dir, withIntermediateDirectories: true)
        let c = VoicePillController()
        controller = c
        // What VoiceOver would be told (the pill can't take focus, so it announces instead).
        c.model.announce = { line in said.append(line); print("announce: \(line)") }

        // A window you're typing in, with the caret in its field.
        let w = NSWindow(contentRect: NSRect(x: 200, y: 400, width: 420, height: 120), styleMask: [.titled],
                         backing: .buffered, defer: false)
        w.title = "Typing here"
        let field = NSTextField(frame: NSRect(x: 20, y: 40, width: 380, height: 24))
        field.stringValue = "Draft of an invented note"
        w.contentView?.addSubview(field)
        typing = w
        NSApp.setActivationPolicy(.regular)
        NSApp.activate(ignoringOtherApps: true)
        w.makeKeyAndOrderFront(nil)
        w.makeFirstResponder(field)

        Task { @MainActor in
            @MainActor func pause(_ s: Double) async { try? await Task.sleep(nanoseconds: UInt64(s * 1_000_000_000)) }
            await pause(0.8)
            let editor = w.firstResponder
            // The mini's test runs launch from a background shell, so macOS may not hand this process
            // the keyboard at all; the check is that showing the pill changes nothing about who has it.
            let keyBefore = NSApp.keyWindow
            print("note: app active=\(NSApp.isActive) typing window key=\(keyBefore === w)")

            for look in ["light", "dark"] {
                NSApp.appearance = NSAppearance(named: look == "light" ? .aqua : .darkAqua)
                await pause(0.3)

                // Recording, with a voice moving the bars.
                var p = VoicePill()
                p.pressed(at: Date().addingTimeInterval(-4.2)); p.started(at: Date().addingTimeInterval(-4.2))
                c.model.preview(p)
                var voice: [Float] = []
                for i in 0..<36 {   // about 1.8 s of a speaking voice
                    let v = Float(0.35 + 0.45 * abs(sin(Double(i) * 0.55)) * (i % 5 == 0 ? 0.5 : 1))
                    c.model.heard(v); voice.append(v)
                    await pause(0.05)
                }
                check(c.panel.isVisible, "\(look): pill shows while recording")
                check(!c.panel.isKeyWindow && NSApp.keyWindow === keyBefore, "\(look): the key window doesn't change")
                check(w.firstResponder === editor, "\(look): the caret stays in the field")
                shot(c, look: look, name: "recording", dir: dir, bars: voice)

                // Silent mic: "Can't hear you".
                var q = VoicePill()
                q.pressed(at: Date().addingTimeInterval(-3)); q.started(at: Date().addingTimeInterval(-3))
                c.model.preview(q)
                await pause(0.4)
                check(c.model.pill.cantHear(at: Date()), "\(look): a silent mic says Can't hear you")
                shot(c, look: look, name: "cant-hear", dir: dir)

                // Sending, then how it ended (held on screen for the shot).
                var s = VoicePill(); s.pressed(); s.started(); s.sending()
                c.model.preview(s)
                await pause(0.3)
                shot(c, look: look, name: "sending", dir: dir)
                for (name, outcome) in [("sent", VoicePill.Outcome.sent), ("too-short", .tooShort),
                                        ("on-call", .blocked(.onCall)), ("no-mic", .noMic), ("not-sent", .notSent)] {
                    var d = VoicePill(); d.finish(outcome, at: Date().addingTimeInterval(60))
                    c.model.preview(d)
                    await pause(0.3)
                    shot(c, look: look, name: name, dir: dir)
                }
                c.model.cancel()
                await pause(0.4)
            }

            // VoiceOver: each line the pill shows that matters was announced.
            for line in [VoicePill.cantHearText, "Sent to Home", "Hold to talk", "You're on a call",
                         "Microphone is off", "Didn't send. It's on Home"] {
                check(said.contains(line), "VoiceOver hears \"\(line)\"")
            }

            // Reduce Motion: the level is still bars (only how many are lit changes) and the dot
            // doesn't pulse, so two renders a moment apart match; without it the dot's pulse differs.
            for look in ["light", "dark"] {
                let start = Date().addingTimeInterval(-3.5)
                var r = VoicePill()
                r.pressed(at: start); r.started(at: start)
                c.model.preview(r)
                for _ in 0..<6 { c.model.heard(0.62); await pause(0.05) }
                shot(c, look: look, name: "recording-reduce-motion", dir: dir, still: true)
                var still = false, moving = false
                for _ in 0..<4 {
                    let before = VoiceMessageFlow.clock(c.model.now.timeIntervalSince(start))
                    let a = render(c, look: look, still: true), m1 = render(c, look: look, still: false)
                    await pause(0.35)
                    c.model.heard(0.62)
                    let b = render(c, look: look, still: true), m2 = render(c, look: look, still: false)
                    if VoiceMessageFlow.clock(c.model.now.timeIntervalSince(start)) != before { continue }   // the time ticked over: try again
                    still = a != nil && a == b; moving = m1 != nil && m1 != m2
                    break
                }
                check(still, "\(look): with Reduce Motion the recording pill holds still")
                check(moving, "\(look): without it the same check sees motion (the check works)")
                check(VoicePill.litBars(0.62, of: LevelMeter.count) > 0, "\(look): Reduce Motion still shows it hears you")
                c.model.cancel()
                await pause(0.3)
            }

            // The real flow: press, mic on, voice, let go, delivered → "Sent to Home", gone within ~1.3 s.
            NSApp.appearance = nil
            said.removeAll()
            c.model.pressed(); c.model.started()
            for _ in 0..<10 { c.model.heard(0.6); await pause(0.05) }
            c.model.sending()
            check(c.model.pill.phase.isSending, "flow: let go → sending")
            c.model.delivered(true)
            if case .done(.sent, _) = c.model.pill.phase { check(true, "flow: delivered → Sent to Home") }
            else { check(false, "flow: delivered → Sent to Home") }
            check(c.panel.isVisible && !c.panel.isKeyWindow, "flow: shown, never key")
            check(said == ["Sent to Home"], "flow: VoiceOver hears only \"Sent to Home\" (got \(said))")
            await pause(1.5)
            check(!c.model.pill.visible && !c.panel.isVisible, "flow: faded within about a second and a half")
            check(NSApp.keyWindow === keyBefore && w.firstResponder === editor, "flow: focus never moved")

            // Another app in front: the pill shows over it and Speakeasy stays in the background.
            NSApp.hide(nil)
            await pause(1.0)
            let front = NSWorkspace.shared.frontmostApplication?.processIdentifier
            let mine = ProcessInfo.processInfo.processIdentifier
            if front == mine || front == nil {
                print("SKIP other-app check: no other app came to the front")
            } else {
                c.model.pressed(); c.model.started()
                await pause(0.5)
                check(c.panel.isVisible, "other app: the pill shows")
                check(NSWorkspace.shared.frontmostApplication?.processIdentifier == front,
                      "other app: it stays frontmost (keeps the keyboard)")
                check(!NSApp.isActive, "other app: Speakeasy didn't come to the front")
                c.model.cancel()
            }
            check(c.panel.canBecomeKey == false && c.panel.canBecomeMain == false && c.panel.ignoresMouseEvents,
                  "panel: can't become key or main, clicks go through")
            check(c.panel.collectionBehavior.contains(.canJoinAllSpaces)
                  && c.panel.collectionBehavior.contains(.fullScreenAuxiliary), "panel: every Space and over full-screen apps")
            print(failures == 0 ? "VOICE_PILL_SMOKE PASS" : "VOICE_PILL_SMOKE FAILED (\(failures))")
            exit(failures == 0 ? 0 : 1)
        }
    }

    /// The pill's own view, drawn by SwiftUI at 2x on a plain backdrop (the on-screen window adds
    /// the system's shadow around it, which a render can't include).
    private static func shot(_ c: VoicePillController, look: String, name: String, dir: String, bars: [Float]? = nil,
                             still: Bool = false) {
        guard let png = render(c, look: look, bars: bars, still: still) else {
            print("FAIL shot \(name): no image"); failures += 1; return
        }
        let path = "\(dir)/pill-\(name)-\(look).png"
        do { try png.write(to: URL(fileURLWithPath: path)); print("shot \(path)") }
        catch { print("FAIL shot \(name): \(error)"); failures += 1 }
    }

    /// One render of the pill as PNG data (`still`: as with Reduce Motion on).
    private static func render(_ c: VoicePillController, look: String, bars: [Float]? = nil, still: Bool) -> Data? {
        let appearance = NSAppearance(named: look == "light" ? .aqua : .darkAqua)!
        var png: Data?
        appearance.performAsCurrentDrawingAppearance {
            let content = VoicePillView(model: c.model, seedBars: bars, forceReduceMotion: still)
                .frame(width: VoicePillController.size.width, height: VoicePillController.size.height)
                .background(look == "light" ? Color(white: 0.88) : Color(white: 0.16))
                .environment(\.colorScheme, look == "light" ? .light : .dark)
            let renderer = ImageRenderer(content: content)
            renderer.scale = 2
            if let cg = renderer.cgImage {
                png = NSBitmapImageRep(cgImage: cg).representation(using: .png, properties: [:])
            }
        }
        return png
    }
}

private extension VoicePill.Phase {
    var isSending: Bool { if case .sending = self { return true }; return false }
}
#endif
