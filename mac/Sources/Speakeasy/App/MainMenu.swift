import AppKit
import SpeakeasyCore
import SwiftUI

/// What the app's menu bar can do, set up by the app delegate (SPK-667). The menus read the
/// published state to name and enable their items; the closures do the work.
@MainActor
final class AppCommands: ObservableObject {
    static let shared = AppCommands()
    @Published var callOpen = false
    @Published var callExpanded = false
    /// A Home-capable server: the call has a slim bar and an expanded view (older ones: one panel).
    @Published var nowSupported = false
    var newChat: () -> Void = {}
    var toggleCall: () -> Void = {}
    var show: (AppChrome.Place) -> Void = { _ in }
    var toggleExpandedCall: () -> Void = {}
    var toggleWorkPanel: () -> Void = {}
    var showWindow: () -> Void = {}
    var checkForUpdates: () -> Void = {}
    var openSettings: () -> Void = { AppModel.shared.showSettings() }

    static let helpURL = URL(string: "https://speakeasyvoice.ai/setup.md")!
}

/// The app's menu bar (SPK-667): Speakeasy · File · Edit · View · Window · Help with real items.
/// Settings… (⌘,) is the app menu's own item (SettingsWindow); everything else is here.
struct SpeakeasyCommands: Commands {
    @ObservedObject var actions: AppCommands

    var body: some Commands {
        CommandGroup(after: .appInfo) {
            Button("Check for Updates…") { actions.checkForUpdates() }
        }
        CommandGroup(replacing: .newItem) {
            Button("New Chat") { actions.newChat() }
                .keyboardShortcut("n", modifiers: .command)
            Button(actions.callOpen ? "End Call" : "Start Call") { actions.toggleCall() }
                .keyboardShortcut("k", modifiers: [.command, .shift])
        }
        CommandGroup(before: .toolbar) {
            ForEach(AppChrome.Place.allCases, id: \.self) { place in
                Button(place.rawValue) { actions.show(place) }
                    .keyboardShortcut(KeyEquivalent(Character(place.key)), modifiers: .command)
            }
            Divider()
            Button(actions.callExpanded ? "Collapse Call" : "Expand Call") { actions.toggleExpandedCall() }
                .keyboardShortcut("e", modifiers: [.command, .shift])
                .disabled(!actions.callOpen || !actions.nowSupported)
            // Geo 11-30: Work as a panel on the right of the main window.
            Button("Show or Hide Work Panel") { actions.toggleWorkPanel() }
                .keyboardShortcut("0", modifiers: [.command, .option])
                .disabled(!actions.nowSupported)
            Divider()
        }
        CommandGroup(before: .windowList) {
            Button("Speakeasy") { actions.showWindow() }
                .keyboardShortcut("0", modifiers: .command)
            Divider()
        }
        CommandGroup(replacing: .help) {
            Button("Speakeasy Help") { NSWorkspace.shared.open(AppCommands.helpURL) }
        }
    }
}
