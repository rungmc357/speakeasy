import Foundation

/// What a click on one of the Mac's notifications does (SPK-649). Kept free of UserNotifications so
/// it can be tested: a paused-call notice resumes the call only from its explicit "Resume call"
/// action; a click on its body opens the window at Home and leaves the call paused.
public enum NoticeClick: Equatable, Sendable {
    case openSettingsAbout
    case resumeCall
    case openHome

    public static let pausedCategory = "speakeasy-paused"
    public static let pluginUpdateCategory = "speakeasy-plugin-update"
    public static let resumeAction = "speakeasy-resume"

    public static func route(category: String, action: String) -> NoticeClick {
        if category == pluginUpdateCategory { return .openSettingsAbout }
        if category == pausedCategory && action == resumeAction { return .resumeCall }
        return .openHome
    }
}
