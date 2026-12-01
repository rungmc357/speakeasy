import AppKit
import Combine
import SpeakeasyClient
import SpeakeasyCore
import SwiftUI

/// The Settings window, owned by the app (SPK-643). Every "Open Settings" (menu bar Settings…, ⌘,,
/// the plugin-update notification, Setup check fixes, a failed call's fix, the panel's screen Set up,
/// the Dock icon) goes through `AppModel.showSettings(_:)` → `open(_:)`.
///
/// Why not SwiftUI's `Settings` scene: macOS 14+ ignores the old `showSettingsWindow:` action for it
/// (it logs "Please use SettingsLink for opening the Settings scene"), and `openSettings` needs a live
/// SwiftUI scene to read it from, which a menu-bar app often doesn't have. Here `open` activates
/// Speakeasy, brings the window to the front on the current Space and selects the tab.
@MainActor
final class SettingsWindowController: NSObject, NSWindowDelegate {
    static let shared = SettingsWindowController()

    private(set) var window: NSWindow?
    private var tabs: SettingsTabsController?
    private var app: AppModel { AppModel.shared }

    /// The tab on screen (nil while the window has never been opened).
    var selectedTab: SettingsTab? { tabs?.selectedTab }

    /// `tab`: the page to show; nil keeps the one it was on.
    func open(_ tab: SettingsTab? = nil) {
        if let tab { app.settingsTab = tab }
        let window = self.window ?? makeWindow()
        tabs?.select(app.settingsTab)
        if NSApp.isHidden { NSApp.unhide(nil) }
        NSApp.activate()
        if window.isMiniaturized { window.deminiaturize(nil) }
        window.makeKeyAndOrderFront(nil)
        // A menu-bar app isn't always made active in time (activation is cooperative since
        // macOS 14): never leave the window behind the app the user was in.
        window.orderFrontRegardless()
        Task { await app.refresh() }
    }

    func close() { window?.close() }

    private func makeWindow() -> NSWindow {
        let tabs = SettingsTabsController(app: app)
        let window = NSWindow(contentViewController: tabs)
        window.styleMask = [.titled, .closable, .miniaturizable]
        window.toolbarStyle = .preference
        window.isReleasedWhenClosed = false
        window.collectionBehavior.insert(.moveToActiveSpace)
        window.identifier = NSUserInterfaceItemIdentifier("speakeasy-settings")
        window.setAccessibilityIdentifier("speakeasy-settings")
        window.delegate = self
        window.center()
        window.setFrameAutosaveName("SpeakeasySettings")
        self.tabs = tabs
        self.window = window
        return window
    }
}

/// System Settings–style toolbar tabs, one SwiftUI page each, kept in step with `AppModel.settingsTab`.
@MainActor
final class SettingsTabsController: NSTabViewController {
    private let app: AppModel
    private(set) var shown: [SettingsTab] = []
    private var syncing = false
    private var bag = Set<AnyCancellable>()

    init(app: AppModel) {
        self.app = app
        super.init(nibName: nil, bundle: nil)
        tabStyle = .toolbar
        canPropagateSelectedChildViewControllerTitle = true
        layout(approvals: app.status?.capabilities?.approvalRules == true)
        app.$status
            .map { $0?.capabilities?.approvalRules == true }
            .removeDuplicates()
            .receive(on: RunLoop.main)
            .sink { [weak self] on in self?.layout(approvals: on) }
            .store(in: &bag)
        app.$settingsTab
            .removeDuplicates()
            .receive(on: RunLoop.main)
            .sink { [weak self] tab in self?.select(tab) }
            .store(in: &bag)
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) { fatalError("init(coder:) is not used") }

    var selectedTab: SettingsTab? {
        shown.indices.contains(selectedTabViewItemIndex) ? shown[selectedTabViewItemIndex] : nil
    }

    func select(_ tab: SettingsTab) {
        // A tab this server doesn't have (Approvals) leaves the window where it is.
        guard let index = shown.firstIndex(of: tab), selectedTabViewItemIndex != index else { return }
        syncing = true
        selectedTabViewItemIndex = index
        syncing = false
    }

    /// Adds or removes tabs to match (only Approvals comes and goes) without rebuilding the others.
    private func layout(approvals: Bool) {
        let want = SettingsPages.tabs(approvals: approvals)
        guard want != shown else { return }
        syncing = true
        for (index, tab) in shown.enumerated().reversed() where !want.contains(tab) {
            removeTabViewItem(tabViewItems[index])
            shown.remove(at: index)
        }
        for (index, tab) in want.enumerated() where !shown.contains(tab) {
            insertTabViewItem(item(tab), at: index)
            shown.insert(tab, at: index)
        }
        syncing = false
        select(app.settingsTab)
    }

    private func item(_ tab: SettingsTab) -> NSTabViewItem {
        let host = NSHostingController(rootView: SettingsPages.page(tab, app: app))
        host.sizingOptions = []
        host.preferredContentSize = SettingsPages.size
        host.title = SettingsPages.title(tab)
        let item = NSTabViewItem(viewController: host)
        item.identifier = tab.rawValue
        item.label = SettingsPages.title(tab)
        item.image = NSImage(systemSymbolName: SettingsPages.symbol(tab), accessibilityDescription: item.label)
        return item
    }

    override func tabView(_ tabView: NSTabView, didSelect tabViewItem: NSTabViewItem?) {
        super.tabView(tabView, didSelect: tabViewItem)
        guard !syncing, let id = tabViewItem?.identifier as? String, let tab = SettingsTab(rawValue: id),
              app.settingsTab != tab else { return }
        app.settingsTab = tab
    }
}

/// The SwiftUI `Settings` scene's content. Nothing in the app opens that scene any more; if the
/// system ever does, its window closes and the real Settings window opens instead.
struct SettingsSceneRedirect: NSViewRepresentable {
    /// How many times the scene came up (the settings smoke reports it).
    @MainActor static var reached = 0
    /// The smoke's legacy probe: leave the scene's window up so it can be measured.
    @MainActor static var passThrough = false

    func makeNSView(context: Context) -> RedirectView { RedirectView(frame: NSRect(x: 0, y: 0, width: 1, height: 1)) }
    func updateNSView(_ nsView: RedirectView, context: Context) {}

    final class RedirectView: NSView {
        override func viewDidMoveToWindow() {
            super.viewDidMoveToWindow()
            guard let window else { return }
            SettingsSceneRedirect.reached += 1
            guard !SettingsSceneRedirect.passThrough else { return }
            DispatchQueue.main.async {
                window.close()
                AppModel.shared.showSettings()
            }
        }
    }
}

/// `--settings-open-smoke <dir>`: opens Settings through every entry point of the running app
/// (no server; invented setup-check rows) and checks each time that the Settings window is visible,
/// key, in front of every other window and on the right tab. Also reports what the old
/// `showSettingsWindow:` action does on this macOS. Writes one PNG per entry point. Development only.
@MainActor
enum SettingsOpenSmoke {
    struct Entry {
        var name: String
        /// The tab it should land on; nil = the one Settings was last on.
        var tab: SettingsTab?
        /// Hide the whole app first (the hardest case for a menu-bar app).
        var hideFirst = false
        var open: @MainActor () async -> Void
    }

    /// Invented: one red row whose fix opens Settings › Delivery.
    static let setupCheck = SetupCheck(ready: false, rows: [
        .init(id: "plugin", ok: true, title: "Speakeasy 0.3.64 is on your Hermes"),
        .init(id: "delivery", ok: false, title: "Choose where results go",
              detail: "Pick a chat for finished work in Settings › Delivery.",
              fix: .init(kind: .openSettings, label: "Open Settings", payload: "delivery")),
    ], version: "0.3.64")

    static func run(dir: String, entries: [Entry]) {
        try? FileManager.default.createDirectory(atPath: dir, withIntermediateDirectories: true)
        let controller = SettingsWindowController.shared
        Task { @MainActor in
            func sleep(_ seconds: Double) async { try? await Task.sleep(nanoseconds: UInt64(seconds * 1_000_000_000)) }
            print("macOS \(ProcessInfo.processInfo.operatingSystemVersionString)")
            // A locked console never makes a window key or unoccluded: then only on-screen order,
            // isVisible and the tab are checked, and the run says so.
            let locked = (CGSessionCopyCurrentDictionary() as? [String: Any])?["CGSSessionScreenIsLocked"] as? Bool ?? false
            if locked { print("SCREEN LOCKED: key window and occlusion can't be checked on this run") }

            // The old way, for the record, from the same state as a real click (accessory app in the
            // background): does the private action bring up a Settings window, and is it usable?
            NSApp.setActivationPolicy(.accessory)
            NSApp.deactivate()
            await sleep(0.8)
            let before = Set(NSApp.windows.filter(\.isVisible).map(\.windowNumber))
            SettingsSceneRedirect.passThrough = true
            NSApp.activate(ignoringOtherApps: true)
            let handled = NSApp.sendAction(Selector(("showSettingsWindow:")), to: nil, from: nil)
            await sleep(1.5)
            let appeared = NSApp.windows.filter { $0.isVisible && !before.contains($0.windowNumber) }
            print("legacy showSettingsWindow: handled=\(handled) newWindows=\(appeared.count) "
                  + "settingsSceneReached=\(SettingsSceneRedirect.reached) appActive=\(NSApp.isActive) "
                  + appeared.map { "[\($0.title) key=\($0.isKeyWindow) front=\(frontmostWindowNumber() == $0.windowNumber)]" }
                    .joined(separator: " "))
            appeared.forEach { $0.close() }
            SettingsSceneRedirect.passThrough = false
            controller.close()
            await sleep(0.5)

            var failures: [String] = []
            for entry in entries {
                controller.close()
                AppModel.shared.settingsTab = .connection
                NSApp.setActivationPolicy(.accessory)
                if entry.hideFirst { NSApp.hide(nil) }
                NSApp.deactivate()
                await sleep(0.8)
                let expected = entry.tab ?? .connection
                await entry.open()
                var report = ""
                var ok = false
                for _ in 0..<40 {
                    await sleep(0.1)
                    let window = controller.window
                    let shown = window?.isVisible == true
                    let unoccluded = window?.occlusionState.contains(.visible) == true
                    let visible = shown && unoccluded
                    let key = window?.isKeyWindow == true
                    let front = window.map { frontmostWindowNumber() == $0.windowNumber } ?? false
                    let tab = controller.selectedTab
                    report = "isVisible=\(shown) unoccluded=\(unoccluded) key=\(key) front=\(front) appActive=\(NSApp.isActive) "
                        + "hidden=\(NSApp.isHidden) tab=\(tab?.rawValue ?? "-") expected=\(expected.rawValue) title=\(window?.title ?? "-")"
                    ok = locked ? (shown && front && tab == expected) : (visible && key && front && tab == expected)
                    if ok { break }
                }
                snapshot(controller.window, to: "\(dir)/\(entry.name).png")
                print("\(ok ? "PASS" : "FAIL") \(entry.name): \(report)")
                if !ok { failures.append(entry.name) }
            }
            controller.close()
            print(failures.isEmpty ? "settings open smoke ok (\(entries.count) entry points)"
                                   : "settings open smoke FAILED: \(failures.joined(separator: ", "))")
            exit(failures.isEmpty ? 0 : 1)
        }
    }

    /// Presses the Setup check's fix button for `row` through accessibility, like a click.
    static func pressSetupFix(_ window: NSWindow?, row: String) -> Bool {
        guard let window else { return false }
        let application = AXUIElementCreateApplication(getpid())
        AXUIElementSetAttributeValue(application, "AXManualAccessibility" as CFString, kCFBooleanTrue)
        AXUIElementSetAttributeValue(application, "AXEnhancedUserInterface" as CFString, kCFBooleanTrue)
        guard let button = descendants(window).first(where: { string($0, "accessibilityIdentifier") == "setup-fix-\(row)" })
        else { return false }
        return press(button)
    }

    /// The window number of the frontmost normal window on screen, across all apps.
    private static func frontmostWindowNumber() -> Int? {
        guard let list = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID)
                as? [[String: Any]] else { return nil }
        return list.first { ($0[kCGWindowLayer as String] as? Int) == 0 }?[kCGWindowNumber as String] as? Int
    }

    private static func snapshot(_ window: NSWindow?, to path: String) {
        guard let view = window?.contentView?.superview ?? window?.contentView,
              let rep = view.bitmapImageRepForCachingDisplay(in: view.bounds) else { return }
        view.cacheDisplay(in: view.bounds, to: rep)
        try? rep.representation(using: .png, properties: [:])?.write(to: URL(fileURLWithPath: path))
    }

    // SwiftUI accessibility proxies expose selectors without declaring NSAccessibilityProtocol.
    private static func string(_ node: NSObject, _ key: String) -> String? {
        guard node.responds(to: NSSelectorFromString(key)) else { return nil }
        return node.value(forKey: key) as? String
    }
    private static func press(_ node: NSObject) -> Bool {
        let selector = NSSelectorFromString("accessibilityPerformPress")
        guard node.responds(to: selector), let implementation = node.method(for: selector) else { return false }
        typealias Action = @convention(c) (AnyObject, Selector) -> Bool
        return unsafeBitCast(implementation, to: Action.self)(node, selector)
    }
    private static func descendants(_ root: Any, depth: Int = 0) -> [NSObject] {
        guard depth < 40, let node = root as? NSObject else { return [] }
        let children = node.responds(to: NSSelectorFromString("accessibilityChildren"))
            ? (node.value(forKey: "accessibilityChildren") as? [Any] ?? []) : []
        return [node] + children.flatMap { descendants($0, depth: depth + 1) }
    }
}
