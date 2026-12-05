import CoreGraphics
import Foundation

/// SPK-750 (Geo 12-02: "if I expand into the full-size app, it should just expand from the call
/// window… it needs to be unified"). On a Home-capable server the Mac has ONE window. It takes three
/// sizes, in place: the slim call bar, the call view (the iPhone's call screen), and the full app.
/// Expanding grows the same window from where the bar sits; collapsing shrinks it back to the bar's
/// last spot. A second call window never sits beside the app.
///
/// These are the window's rules, kept free of AppKit so they're unit-tested.
public enum MacOneWindow {
    public enum Mode: String, CaseIterable, Sendable {
        /// The 320 × 56 call bar: borderless, always on top, over other apps and Spaces.
        case bar
        /// The call view: the iPhone's call screen at Mac size. A normal window.
        case call
        /// The full app (Chats · Home · Work), with the call docked at its bottom while one is on.
        case app

        /// Only the bar floats over other apps; the call view and the app are normal windows.
        public var floats: Bool { self == .bar }
        /// The call view and the app have the window's title bar buttons; the bar has none.
        public var titled: Bool { self != .bar }
    }

    // MARK: What happens to the window

    /// Expand (the bar's button, View › Expand Call, the menu bar icon): one step bigger.
    public static func expanded(from mode: Mode?) -> Mode {
        switch mode {
        case .bar?: return .call
        case .call?, .app?: return .app
        case nil: return .call
        }
    }

    /// Collapse to the call bar: only while a call is on (with no call there's nothing to collapse
    /// into, so the window stays as it is).
    public static func collapsed(from mode: Mode?, callOpen: Bool) -> Mode? {
        callOpen ? .bar : mode
    }

    /// A call opens. A window already showing the app keeps showing it (the call docks at its
    /// bottom). With no window on screen (closed, minimised or hidden), the call shows as the bar.
    public static func onCallOpened(mode: Mode?, windowOnScreen: Bool) -> Mode {
        guard let mode, windowOnScreen else { return .bar }
        return mode
    }

    /// The call ends. The bar and the call view existed only for the call, so the window goes away;
    /// the app stays, its call dock turning back into the composer.
    public static func onCallEnded(mode: Mode?) -> Mode? {
        mode == .app ? .app : nil
    }

    /// The window's close button (or ⌘W), and Minimise: during a call the call keeps going as the
    /// bar; otherwise the window closes (or minimises) normally.
    public static func onClose(mode: Mode?, callOpen: Bool) -> Mode? {
        callOpen ? .bar : nil
    }

    // MARK: Where the window goes

    /// The bar's own size.
    public static let barSize = CGSize(width: MacNowLayout.callBarSize.width, height: MacNowLayout.callBarSize.height)
    /// The call view's first size (it remembers the size you leave it at).
    public static let callSize = CGSize(width: MacNowLayout.callWindowSize.width, height: MacNowLayout.callWindowSize.height)
    /// The app's first size (it remembers the size you leave it at).
    public static let appSize = CGSize(width: 1000, height: 700)

    /// The smallest content size each mode allows.
    public static func minimum(_ mode: Mode) -> CGSize {
        switch mode {
        case .bar: return barSize
        case .call: return CGSize(width: MacNowLayout.callWindowMinimum.width, height: MacNowLayout.callWindowMinimum.height)
        case .app: return CGSize(width: MacNowLayout.windowMinimum.width, height: MacNowLayout.windowMinimum.height)
        }
    }

    /// A remembered size, never under the mode's minimum (a size saved by an older build can be).
    public static func size(_ saved: CGSize?, for mode: Mode) -> CGSize {
        let first: CGSize
        switch mode {
        case .bar: return barSize
        case .call: first = callSize
        case .app: first = appSize
        }
        let s = (saved.map { $0.width > 0 && $0.height > 0 } ?? false) ? saved! : first
        let min = minimum(mode)
        return CGSize(width: max(s.width, min.width), height: max(s.height, min.height))
    }

    /// Grow (or shrink) from a frame to a new size, in place: the new frame keeps the old frame's
    /// top edge and horizontal centre, so it opens out of the bar instead of jumping somewhere else,
    /// then is clamped fully onto the screen it was on (`visible`, the screen minus menu bar and Dock).
    /// Frames are in screen coordinates (y grows upward, like AppKit).
    public static func grown(from current: CGRect, to size: CGSize, within visible: CGRect) -> CGRect {
        let w = min(size.width, visible.width), h = min(size.height, visible.height)
        var x = current.midX - w / 2
        var top = current.maxY
        x = min(max(x, visible.minX), visible.maxX - w)
        top = min(max(top, visible.minY + h), visible.maxY)
        return CGRect(x: x.rounded(), y: (top - h).rounded(), width: w, height: h)
    }

    /// The bar's frame: its last spot (top-left corner, clamped onto the screen that holds most of
    /// it), or top-centre of `fallback` (just under the menu bar) when it has never been placed.
    public static func barFrame(topLeft: CGPoint?, screens: [CGRect], fallback: CGRect) -> CGRect {
        let size = barSize
        guard let topLeft else {
            return CGRect(x: (fallback.midX - size.width / 2).rounded(), y: (fallback.maxY - size.height - 8).rounded(),
                          width: size.width, height: size.height)
        }
        let wanted = CGRect(x: topLeft.x, y: topLeft.y - size.height, width: size.width, height: size.height)
        let visible = screens.max { area($0.intersection(wanted)) < area($1.intersection(wanted)) }
            .flatMap { area($0.intersection(wanted)) > 0 ? $0 : nil }
            ?? screens.min { distance($0, topLeft) < distance($1, topLeft) }
            ?? fallback
        let x = min(max(wanted.minX, visible.minX + 4), visible.maxX - size.width - 4)
        let top = min(max(topLeft.y, visible.minY + size.height + 4), visible.maxY - 4)
        return CGRect(x: x.rounded(), y: (top - size.height).rounded(), width: size.width, height: size.height)
    }

    /// An app frame restored on relaunch: kept when it still lands on a screen, otherwise centred
    /// on `fallback` at the remembered size.
    public static func restoredAppFrame(_ saved: CGRect?, screens: [CGRect], fallback: CGRect) -> CGRect {
        let s = size(saved?.size, for: .app)
        if let saved, screens.contains(where: { area($0.intersection(saved)) >= 0.25 * area(saved) }) {
            return CGRect(origin: saved.origin, size: s)
        }
        let w = min(s.width, fallback.width), h = min(s.height, fallback.height)
        return CGRect(x: (fallback.midX - w / 2).rounded(), y: (fallback.midY - h / 2).rounded(), width: w, height: h)
    }

    /// Reads the `NSWindow Frame <name>` string an older build saved ("x y w h sx sy sw sh").
    public static func parseSavedFrame(_ string: String?) -> CGRect? {
        guard let parts = string?.split(separator: " ").compactMap({ Double($0) }), parts.count >= 4,
              parts[2] > 0, parts[3] > 0 else { return nil }
        return CGRect(x: parts[0], y: parts[1], width: parts[2], height: parts[3])
    }

    /// Ease in and out over the morph (0…1 → 0…1).
    public static func ease(_ t: Double) -> Double {
        let t = min(max(t, 0), 1)
        return t < 0.5 ? 2 * t * t : 1 - pow(-2 * t + 2, 2) / 2
    }

    /// The frame at `t` (0…1) of a morph from one frame to another.
    public static func interpolate(_ a: CGRect, _ b: CGRect, _ t: Double) -> CGRect {
        let e = CGFloat(ease(t))
        func mix(_ p: CGFloat, _ q: CGFloat) -> CGFloat { (p + (q - p) * e).rounded() }
        return CGRect(x: mix(a.minX, b.minX), y: mix(a.minY, b.minY), width: mix(a.width, b.width), height: mix(a.height, b.height))
    }

    private static func area(_ r: CGRect) -> CGFloat { r.isNull || r.isEmpty ? 0 : r.width * r.height }
    private static func distance(_ r: CGRect, _ p: CGPoint) -> CGFloat {
        let dx = max(r.minX - p.x, 0, p.x - r.maxX), dy = max(r.minY - p.y, 0, p.y - r.maxY)
        return (dx * dx + dy * dy).squareRoot()
    }
}
