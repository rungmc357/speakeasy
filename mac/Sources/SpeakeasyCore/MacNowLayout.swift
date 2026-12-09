import Foundation

/// Layout and admission rules shared by the Mac Home, menu bar and floating call surface.
public enum MacNowLayout {
    public static func showsSidebar(width: Double, nowSupported: Bool) -> Bool {
        !nowSupported || width >= 1000
    }

    /// SPK-535: never under 340, so the composer (attach, field, mic, call) fits with its
    /// placeholder on one line beside an open conversation.
    public static func nowWidth(windowWidth: Double) -> Double {
        min(420, max(340, windowWidth * 0.44))
    }

    /// SPK-535: under 1,000 wide with nothing open on the right (no session, New chat, Scheduled,
    /// Board or Files), Home takes the whole window instead of sharing it with an empty
    /// "Pick a session" pane.
    public static func homeFillsWindow(sidebar: Bool, nowSupported: Bool, detailOpen: Bool) -> Bool {
        nowSupported && !sidebar && !detailOpen
    }

    /// Geo 11-30: the Work panel on the right, beside whatever is in the middle.
    public static let workPanelWidth: Double = 340
    /// The middle keeps at least a readable column (a chat's 480 pt) beside the panel; a narrower
    /// window hides the panel until it's wide enough again (the choice is kept).
    public static func workPanelFits(windowWidth: Double, sidebar: Bool) -> Bool {
        windowWidth - (sidebar ? 261 : 0) - workPanelWidth - 1 >= 480
    }

    /// SPK-535: the narrow window's top row (Earlier and the work pill) starts after the window's
    /// close, minimise and zoom buttons, so neither sits under them.
    public static let trafficLightInset: Double = 78

    /// The Home window's smallest content size. A frame saved by an older build (or restored from
    /// another display) can come back smaller than the window allows; clamp it before showing.
    public static let windowMinimum = (width: 760.0, height: 480.0)
    public static func clampedWindowSize(width: Double, height: Double) -> (width: Double, height: Double) {
        (max(width, windowMinimum.width), max(height, windowMinimum.height))
    }

    /// The slim call bar floats while a call is open and neither Home nor the expanded call view
    /// is showing it already.
    public static func floats(nowSupported: Bool, callOpen: Bool, homeFrontmost: Bool, expanded: Bool = false) -> Bool {
        nowSupported && callOpen && !homeFrontmost && !expanded
    }

    /// Where an open call shows on a Home-capable Mac (SPK-667): the slim bar, the expanded call
    /// view (the iPhone's call screen, in its own window), or nothing extra (Home is in front and its
    /// bottom bar is the call's dock). The expanded view stays up when Home comes forward: it's a
    /// window you chose to open, closed only by Collapse, its close button or the call ending.
    public enum CallSurface: Equatable, Sendable { case none, bar, expanded }
    public static func callSurface(nowSupported: Bool, callOpen: Bool, homeFrontmost: Bool, expanded: Bool) -> CallSurface {
        guard nowSupported, callOpen else { return .none }
        if expanded { return .expanded }
        return homeFrontmost ? .none : .bar
    }

    /// The expanded call view's window (SPK-667): a phone-shaped column, wider than the iPhone so
    /// cards and transcript lines read at a Mac distance. It remembers the size and spot you leave it at.
    public static let callWindowSize = (width: 420.0, height: 680.0)
    public static let callWindowMinimum = (width: 360.0, height: 480.0)

    /// Menu-bar popover width (design §4.3: 360 wide, auto height up to 560).
    public static let popoverWidth: Double = 360
    /// The floating call bar (design §4.3).
    public static let callBarSize = (width: 344.0, height: 56.0)

    /// Keep server order within each group. A compact menu must not become a second board:
    /// up to 2 questions and 2 working rows, plus (off a call only) 2 new answers and one stopped
    /// row, so stopped work is never invisible here (no counting header: one card, its own line).
    public static func menuItems(_ items: [NowItem], onCall: Bool = false) -> [NowItem] {
        Array(items.filter { $0.kind == .question }.prefix(2))
            + Array(items.filter { $0.kind == .working || $0.kind == .waiting }.prefix(2))
            + (onCall ? [] : Array(items.filter { $0.kind == .newAnswer }.prefix(2))
                + Array(items.filter { $0.kind == .stopped }.prefix(1)))
    }

    /// The call bar's timer: "0:42", "12:05", "1:02:09".
    public static func callClock(seconds: Double) -> String {
        let t = max(0, Int(seconds))
        let h = t / 3600, m = (t % 3600) / 60, s = t % 60
        return h > 0 ? String(format: "%d:%02d:%02d", h, m, s) : String(format: "%d:%02d", m, s)
    }
}
