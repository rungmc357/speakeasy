import AppKit
import SwiftUI
import SpeakeasyCore
import SpeakeasyClient

/// SPK-750: the app's one window. It is the call bar, the call view and the full app at different
/// sizes (`MacOneWindow.Mode`). A panel, so as the bar it floats over other apps without taking the
/// keyboard from them; as the call view and the app it is an ordinary titled window that becomes key
/// and main and brings the app's menu bar.
final class SpeakeasyWindow: NSPanel {
    private(set) var mode: MacOneWindow.Mode = .app
    /// The close button / ⌘W and Minimise. Return false to keep the window (the controller turned it
    /// into the bar instead).
    var shouldClose: () -> Bool = { true }
    var shouldMiniaturize: () -> Bool = { true }
    /// The bar was dragged somewhere new.
    var onBarMoved: () -> Void = {}
    /// ⌘V on the bar: true when it took the pasteboard's pictures or files for the call.
    var onBarPaste: () -> Bool = { false }
    /// Esc that reached the window (nothing focused used it): true when it was handled (SPK-734).
    var onEscape: () -> Bool = { false }

    static let titledMask: NSWindow.StyleMask = [.titled, .closable, .miniaturizable, .resizable, .fullSizeContentView]
    static let barMask: NSWindow.StyleMask = [.borderless, .nonactivatingPanel]

    init() {
        super.init(contentRect: NSRect(origin: .zero, size: MacOneWindow.appSize), styleMask: Self.titledMask,
                   backing: .buffered, defer: false)
        title = "Speakeasy"
        titlebarAppearsTransparent = true
        titleVisibility = .hidden
        isReleasedWhenClosed = false
        hidesOnDeactivate = false
        isOpaque = false
        hasShadow = true
        worksWhenModal = true
        identifier = NSUserInterfaceItemIdentifier("speakeasy-main-window")
        setAccessibilityIdentifier("speakeasy-main-window")
    }

    override var canBecomeKey: Bool { true }

    /// SPK-734: Esc reaches the window only when no view used it (a focused field clears or leaves
    /// first), so this is the call view's last step: collapse to the bar.
    override func cancelOperation(_ sender: Any?) {
        if !onEscape() { super.cancelOperation(sender) }
    }

    override func keyDown(with event: NSEvent) {
        if event.keyCode == 53, event.modifierFlags.intersection(.deviceIndependentFlagsMask).isEmpty, onEscape() { return }
        super.keyDown(with: event)
    }
    override var canBecomeMain: Bool { mode != .bar }

    /// Style, level, Spaces and size limits for a mode. The frame is the controller's job.
    func apply(_ mode: MacOneWindow.Mode, onAllSpaces: Bool) {
        self.mode = mode
        if mode.titled {
            styleMask = Self.titledMask
            titlebarAppearsTransparent = true
            titleVisibility = .hidden
            level = .normal
            isFloatingPanel = false
            becomesKeyOnlyIfNeeded = false
            isMovableByWindowBackground = mode == .call
            // Joins the Space you're on when it opens (and full-screen apps' Spaces), like the
            // call view did; the app can go full screen itself.
            collectionBehavior = mode == .app ? [.moveToActiveSpace, .fullScreenPrimary]
                                              : [.moveToActiveSpace, .fullScreenAuxiliary]
            setAccessibilityRole(.window)
            setAccessibilitySubrole(.standardWindow)
        } else {
            styleMask = Self.barMask
            level = .floating
            isFloatingPanel = true
            becomesKeyOnlyIfNeeded = true
            isMovableByWindowBackground = false
            // The bar follows you across desktops and over full-screen apps (Settings › General can
            // keep it on the Space where the call started).
            collectionBehavior = onAllSpaces ? [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary, .ignoresCycle]
                                             : [.moveToActiveSpace, .fullScreenAuxiliary, .ignoresCycle]
            backgroundColor = .clear
            setAccessibilitySubrole(.floatingWindow)
        }
        let min = MacOneWindow.minimum(mode)
        // The morph passes through every size between two modes: limits go on after it lands.
        contentMinSize = NSSize(width: Swift.min(min.width, MacOneWindow.barSize.width),
                                height: Swift.min(min.height, MacOneWindow.barSize.height))
        invalidateShadow()
    }

    // A hosting view can propose a zero minimum after the window has settled.
    // Keep the mode's floor on actual AppKit writes, not on the value tests read.
    private var settledFloor: NSSize?
    override var contentMinSize: NSSize {
        get { super.contentMinSize }
        set {
            guard let floor = settledFloor else { super.contentMinSize = newValue; return }
            super.contentMinSize = NSSize(width: max(newValue.width, floor.width),
                                          height: max(newValue.height, floor.height))
        }
    }

    func releaseLimits() { settledFloor = nil }

    /// After a morph lands: the mode's own minimum size.
    func settleLimits() {
        let min = MacOneWindow.minimum(mode)
        settledFloor = min
        if contentMinSize != min { contentMinSize = min }
    }

    override func performClose(_ sender: Any?) {
        if shouldClose() { super.performClose(sender) }
    }

    override func miniaturize(_ sender: Any?) {
        if shouldMiniaturize() { super.miniaturize(sender) }
    }

    /// The bar: ⌘V puts pictures and files on the call (it only reaches the key window).
    override func performKeyEquivalent(with event: NSEvent) -> Bool {
        if mode == .bar, event.type == .keyDown,
           event.modifierFlags.intersection(.deviceIndependentFlagsMask) == .command,
           event.charactersIgnoringModifiers?.lowercased() == "v", onBarPaste() {
            return true
        }
        return super.performKeyEquivalent(with: event)
    }

    // MARK: Moving the bar

    /// The bar is borderless and SwiftUI claims every mouse-down, so a press that travels more than
    /// a few points moves it (as the old floating panel did); shorter presses are clicks.
    private var press: (pointer: NSPoint, origin: NSPoint)?
    private(set) var draggingBar = false

    override func sendEvent(_ event: NSEvent) {
        guard mode == .bar else { super.sendEvent(event); return }
        switch event.type {
        case .leftMouseDown:
            if !isKeyWindow, PanelAttachmentsHint.wantsKeys() { makeKey() }
            draggingBar = false
            press = (convertPoint(toScreen: event.locationInWindow), frame.origin)
        case .leftMouseDragged:
            if let press {
                let p = convertPoint(toScreen: event.locationInWindow)
                let dx = p.x - press.pointer.x, dy = p.y - press.pointer.y
                if !draggingBar, hypot(dx, dy) > VoicePanel.dragSlop { draggingBar = true }
                if draggingBar {
                    setFrameOrigin(NSPoint(x: round(press.origin.x + dx), y: round(press.origin.y + dy)))
                    return
                }
            }
        case .leftMouseUp:
            press = nil
            if draggingBar {
                draggingBar = false
                // Release SwiftUI's press far from every control, so nothing fires at the end of a move.
                if let cancel = NSEvent.mouseEvent(with: .leftMouseUp, location: NSPoint(x: -10_000, y: -10_000),
                                                   modifierFlags: event.modifierFlags, timestamp: event.timestamp,
                                                   windowNumber: windowNumber, context: nil, eventNumber: event.eventNumber,
                                                   clickCount: event.clickCount, pressure: 0) {
                    super.sendEvent(cancel)
                }
                onBarMoved()
                return
            }
        default: break
        }
        super.sendEvent(event)
    }
}

/// Whether a click on the bar should make it key (so ⌘V reaches it): only while the call takes
/// pictures and files. Set by the controller.
@MainActor
enum PanelAttachmentsHint {
    static var wantsKeys: () -> Bool = { false }
}

/// Moves a window from one frame to another over a short ease-in-out, a frame per screen refresh,
/// without blocking the main thread (so the call's audio UI and tests keep running during it).
@MainActor
final class WindowMorph {
    private var timer: Timer?
    private var finish: (() -> Void)?
    /// Every intermediate frame (the film harness records these).
    var onStep: ((NSRect) -> Void)?
    static var durationScale: Double = Double(ProcessInfo.processInfo.environment["SPEAKEASY_MORPH_SCALE"] ?? "") ?? 1

    var running: Bool { timer != nil }

    func run(_ window: NSWindow, from: NSRect, to: NSRect, duration: TimeInterval, done: @escaping () -> Void) {
        cancel()
        let duration = duration * Self.durationScale
        guard duration > 0, from != to else {
            window.setFrame(to, display: true)
            onStep?(to)
            done()
            return
        }
        window.setFrame(from, display: true)
        finish = { [weak window] in
            window?.setFrame(to, display: true)
            done()
        }
        let start = CACurrentMediaTime()
        let t = Timer(timeInterval: 1.0 / 60.0, repeats: true) { [weak self, weak window] tick in
            MainActor.assumeIsolated {
                guard let self, self.timer === tick else { return }
                guard let window else { self.cancel(); return }
                let progress = (CACurrentMediaTime() - start) / duration
                if progress >= 1 { self.onStep?(to); if self.timer === tick { self.complete() }; return }
                let f = MacOneWindow.interpolate(from, to, progress)
                window.setFrame(f, display: true)
                self.onStep?(f)
            }
        }
        RunLoop.main.add(t, forMode: .common)
        timer = t
    }

    /// Superseding a morph keeps the current frame and discards the old destination.
    func cancel() {
        timer?.invalidate()
        timer = nil
        finish = nil
    }

    /// Explicitly finish only the current morph.
    func complete() {
        timer?.invalidate()
        timer = nil
        let f = finish
        finish = nil
        f?()
    }
}
