import Foundation

/// The Mac app's chrome rules (SPK-667): Speakeasy is a regular Mac app by default (Dock icon and
/// a full menu bar). "Menu bar only" is an opt-in in Settings › General, and even then there is no
/// state where Settings can't be reached: the menu bar icon's menu always has Settings, the window
/// and Quit, and while one of the app's ordinary windows is open the app menu bar comes back.
public enum AppChrome {
    /// Dock icon + the app's own menu bar (`.regular`), or menu bar icon only (`.accessory`).
    /// `ordinaryWindowOpen`: a titled window of ours is on screen (Home, Settings, setup, the
    /// expanded call view); the floating call bar and popovers don't count.
    public static func showsDockAndMenuBar(showInDock: Bool, ordinaryWindowOpen: Bool) -> Bool {
        showInDock || ordinaryWindowOpen
    }

    /// The menus of the app's menu bar, in order (the app menu is titled with the app's name).
    public static let mainMenus = ["Speakeasy", "File", "Edit", "View", "Window", "Help"]

    /// What the menu bar icon's menu always offers, in every mode.
    public static let statusMenuEssentials = [settingsTitle, showWindowTitle, quitTitle]
    public static let settingsTitle = "Settings…"
    public static let showWindowTitle = "Open Speakeasy"
    public static let quitTitle = "Quit Speakeasy"

    /// The View menu's places, in the order and with the shortcuts the iPhone's pager uses
    /// (Home in the middle on the phone; first here so ⌘1 is the place the app opens on).
    public enum Place: String, CaseIterable, Sendable {
        case home = "Home", chats = "Chats", work = "Work"
        public var key: String {
            switch self { case .home: return "1"; case .chats: return "2"; case .work: return "3" }
        }
    }
}
