import AppKit
import CoreGraphics
import SpeakeasyCore

/// Hold-to-record on the Globe (fn) key (SPK-764). Carbon hot keys can't register Globe: macOS sends
/// it only as a modifier change. This watches modifier changes from every app through a listen-only
/// event tap (it never blocks or changes a key; needs Privacy & Security › Input Monitoring), with
/// AppKit monitors alongside for when the tap isn't allowed yet. `GlobeKeyState` turns the events into
/// one press and one release, so the duplicate reports from the two sources don't matter.
final class GlobeKeyMonitor {
    private var state = GlobeKeyState()
    private let onPress: () -> Void
    private let onRelease: () -> Void
    /// Another key went down while Globe was held: the hold is a key combination, not a message.
    private let onChord: () -> Void
    private var tap: CFMachPort?
    private var source: CFRunLoopSource?
    private var monitors: [Any] = []

    /// True when the event tap is running (Input Monitoring allowed).
    var tapRunning: Bool { tap != nil }

    init(onPress: @escaping () -> Void, onRelease: @escaping () -> Void, onChord: @escaping () -> Void) {
        self.onPress = onPress
        self.onRelease = onRelease
        self.onChord = onChord
        startTap()
        let mask: NSEvent.EventTypeMask = [.flagsChanged, .keyDown]
        if let global = NSEvent.addGlobalMonitorForEvents(matching: mask, handler: { [weak self] in self?.handle($0) }) {
            monitors.append(global)
        }
        if let local = NSEvent.addLocalMonitorForEvents(matching: mask, handler: { [weak self] event in
            self?.handle(event)
            return event
        }) {
            monitors.append(local)
        }
    }

    /// Whether Speakeasy may watch keys from other apps (Input Monitoring).
    static var allowed: Bool { CGPreflightListenEventAccess() }

    /// Ask macOS once; it adds Speakeasy to Privacy & Security › Input Monitoring for the user to switch on.
    static func requestAccess() { _ = CGRequestListenEventAccess() }

    /// Start the tap if it isn't running (e.g. after Input Monitoring was just allowed).
    func retryTap() { if tap == nil { startTap() } }

    private func startTap() {
        guard Self.allowed else { return }
        let events = (1 << CGEventType.flagsChanged.rawValue) | (1 << CGEventType.keyDown.rawValue)
        let me = Unmanaged.passUnretained(self).toOpaque()
        guard let port = CGEvent.tapCreate(tap: .cgSessionEventTap, place: .tailAppendEventTap, options: .listenOnly,
                                           eventsOfInterest: CGEventMask(events),
                                           callback: { _, type, event, info in
            guard let info else { return Unmanaged.passUnretained(event) }
            let owner = Unmanaged<GlobeKeyMonitor>.fromOpaque(info).takeUnretainedValue()
            owner.tapEvent(type: type, event: event)
            return Unmanaged.passUnretained(event)
        }, userInfo: me) else { return }
        let src = CFMachPortCreateRunLoopSource(kCFAllocatorDefault, port, 0)
        CFRunLoopAddSource(CFRunLoopGetMain(), src, .commonModes)
        CGEvent.tapEnable(tap: port, enable: true)
        tap = port
        source = src
    }

    private func tapEvent(type: CGEventType, event: CGEvent) {
        switch type {
        case .tapDisabledByTimeout, .tapDisabledByUserInput:
            if let tap { CGEvent.tapEnable(tap: tap, enable: true) }
        case .flagsChanged:
            let code = UInt32(event.getIntegerValueField(.keyboardEventKeycode))
            flags(code: code, fnDown: event.flags.contains(.maskSecondaryFn))
        case .keyDown:
            otherKey()
        default:
            break
        }
    }

    private func handle(_ event: NSEvent) {
        switch event.type {
        case .flagsChanged: flags(code: UInt32(event.keyCode), fnDown: event.modifierFlags.contains(.function))
        case .keyDown: otherKey()
        default: break
        }
    }

    private func flags(code: UInt32, fnDown: Bool) {
        switch state.flagsChanged(keyCode: code, fnDown: fnDown) {
        case .pressed: onPress()
        case .released: onRelease()
        case nil: break
        }
    }

    private func otherKey() {
        if state.otherKeyDown() { onChord() }
    }

    deinit {
        monitors.forEach(NSEvent.removeMonitor)
        if let tap { CGEvent.tapEnable(tap: tap, enable: false); CFMachPortInvalidate(tap) }
        if let source { CFRunLoopRemoveSource(CFRunLoopGetMain(), source, .commonModes) }
    }
}

/// What macOS does with the Globe key on its own (System Settings › Keyboard › "Press 🌐 key to").
enum GlobeKeySystemUse {
    /// nil = Do Nothing (no clash); otherwise the action's name as System Settings shows it.
    static var clash: String? {
        let raw = CFPreferencesCopyAppValue("AppleFnUsageType" as CFString, "com.apple.HIToolbox" as CFString)
        // Unset = the macOS default, which shows Emoji & Symbols (or changes input source with several).
        switch (raw as? NSNumber)?.intValue {
        case 0: return nil
        case 1: return "Change Input Source"
        case 3: return "Start Dictation"
        default: return "Show Emoji & Symbols"
        }
    }

    static var note: String? {
        guard let clash else { return nil }
        return "macOS also uses 🌐 to \(clash). Set System Settings › Keyboard › “Press 🌐 key to” to Do Nothing."
    }
}
