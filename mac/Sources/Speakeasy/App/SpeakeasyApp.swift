import AppKit
import AVFoundation
import Combine
import SpeakeasyCore
import SpeakeasyClient
import SwiftUI

@main
struct SpeakeasyApp: App {
    @NSApplicationDelegateAdaptor(AppDelegate.self) private var delegate
    /// The menus' state (call open/expanded): observed here so SwiftUI rebuilds the menu bar when it changes.
    @ObservedObject private var commands = AppCommands.shared

    var body: some Scene {
        // SwiftUI needs a scene; Settings itself is an app-owned window (SettingsWindow.swift),
        // because macOS 14+ won't open this scene from code. The app menu's Settings… (⌘,) opens
        // that window, and anything that still reaches this scene is redirected to it.
        Settings {
            SettingsSceneRedirect()
        }
        .commands {
            CommandGroup(replacing: .appSettings) {
                Button("Settings…") { AppModel.shared.showSettings() }
                    .keyboardShortcut(",", modifiers: .command)
            }
        }
        // SPK-667: the app's menu bar (File · View · Window · Help) with real items.
        .commands { SpeakeasyCommands(actions: commands) }
    }
}

/// Menu bar item, global hotkeys, the call client, pairing links and onboarding.
@MainActor
final class AppDelegate: NSObject, NSApplicationDelegate, NSMenuDelegate {
    private let app = AppModel.shared
    private var statusItem: NSStatusItem!
    private(set) var statusMenu: NSMenu?
    private let nowPopover = NSPopover()
    private var updateItem: NSMenuItem?
    private var hotKey: GlobalHotKey?
    /// In-call mute shortcut: registered only while a call is open.
    private var muteHotKey: GlobalHotKey?
    private var muteGesture = MuteKeyGesture()
    private var muteShortcut: KeyShortcut?
    private var muteShortcutProblem: String?
    /// Pause/Resume shortcut: registered while a call is open or paused.
    private var pauseHotKey: GlobalHotKey?
    private var pauseShortcut: KeyShortcut?
    private var pauseShortcutProblem: String?
    /// Screen sharing on/off: registered while a call that can share is open and not paused.
    private var screenHotKey: GlobalHotKey?
    private var screenShortcut: KeyShortcut?
    private var screenShortcutProblem: String?
    private var callItem: NSMenuItem?
    private var muteItem: NSMenuItem?
    private var screenItem: NSMenuItem?
    private var pauseItem: NSMenuItem?
    private var statusLine: NSMenuItem?
    private var expandItem: NSMenuItem?
    private var collapseItem: NSMenuItem?
    private(set) var native: NativeVoiceClient!
    /// Listening mode: hears the room without answering; turning it off starts a call that knows.
    private var room: RoomListeningController!
    private var listenItem: NSMenuItem?
    private var discardListenItem: NSMenuItem?
    /// Listening mode on/off shortcut: registered whenever one is set (off until the user sets it).
    private var listenHotKey: GlobalHotKey?
    private var listenShortcut: KeyShortcut?
    /// SPK-764: hold to record a voice message to Home, let go to send. Registered whenever one is set
    /// (default ⌃⌥V); the press itself checks pairing, a call and Home's composer.
    private var voiceHotKey: GlobalHotKey?
    /// The same shortcut on the Globe key (watched, not registered) and its permission re-check.
    private var globeKey: GlobeKeyMonitor?
    private var globeRetry: Timer?
    private var voiceShortcut: KeyShortcut?
    private var voiceHold = HoldToRecord()
    /// The floating pill that shows the shortcut is recording and how it ended (SPK-773).
    private lazy var voicePill: VoicePillController = {
        let c = VoicePillController()
        c.watch(MacHomeComposerModel.shared)
        return c
    }()
    /// The message in flight came from the shortcut (its delivery gets a sound; the mic button's doesn't).
    private var voiceSentByShortcut = false
    /// Listening mode is a beta: hidden everywhere until it's turned on in Settings › Beta.
    private var listeningBeta: Bool { UserDefaults.standard.bool(forKey: Prefs.listeningBeta) }
    private var lastListeningBeta: Bool?
    private var badgeOn = false
    private(set) var active = false
    /// Session / task history window (servers with `capabilities.history`).
    private(set) lazy var history = HistoryWindowController()
    private var quitPending = false
    private var idle: IdleContinuity?
    private var onboarding: OnboardingWindowController?
    private var setupCheck: SetupCheckWindowController?
    private var bag = Set<AnyCancellable>()
    /// A pairing link that arrived before launch finished.
    private var pendingLink: URL?
    private var secureInput: SecureInputWindowController?

    func applicationWillFinishLaunching(_ notification: Notification) {
        // SPK-667: a regular app from the first moment (Info.plist LSUIElement is false), so its menu
        // bar works on launch; "menu bar only" (Settings › General) drops to the menu bar icon before
        // anything shows. As a UI element that switched later, the menu bar often didn't work until
        // you clicked another app and back.
        applyDockPolicy()
        // speakeasy://pair links (Info.plist CFBundleURLTypes). An Apple Event handler works
        // whether or not SwiftUI has a scene that could claim the URL.
        NSAppleEventManager.shared().setEventHandler(self, andSelector: #selector(handleURLEvent(_:reply:)),
                                                     forEventClass: AEEventClass(kInternetEventClass),
                                                     andEventID: AEEventID(kAEGetURL))
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        applyDockPolicy()
        MacAppearance.apply()
        let args = ProcessInfo.processInfo.arguments
        // Release keeps only the update check, which runs on a copy of the signed app before a release.
        if let i = args.firstIndex(of: "--update-smoke"), i + 1 < args.count {
            AppUpdater.shared.runSmoke(feed: args[i + 1]); return
        }
        // SPK-650: every other launch-arg harness (smoke runs, screenshots, film frames, previews) is
        // test scaffolding and exists only in Debug builds.
        #if DEBUG
        if let i = args.firstIndex(of: "--confirm-shots"), i + 1 < args.count { ConfirmationShots.run(dir: args[i + 1]); return }
        if let i = args.firstIndex(of: "--welcome-shots"), i + 1 < args.count { DispatchQueue.main.async { WelcomeShots.run(dir: args[i + 1]) }; return }
        if let i = args.firstIndex(of: "--now-mac-shots"), i + 1 < args.count { NowMacShots.run(dir: args[i + 1]); return }
        if let i = args.firstIndex(of: "--call-bar-shots"), i + 1 < args.count { CallBarShots.run(dir: args[i + 1]); return }
        if let i = args.firstIndex(of: "--history-shots"), i + 1 < args.count { HistoryShots.run(dir: args[i + 1]); return }
        if let i = args.firstIndex(of: "--hold-recording-smoke"), i + 1 < args.count { HoldRecordingSmoke.run(dir: args[i + 1]); return }
        if let i = args.firstIndex(of: "--voice-pill-shots"), i + 1 < args.count { VoicePillShots.run(dir: args[i + 1]); return }
        if let i = args.firstIndex(of: "--card-panel-smoke"), i + 1 < args.count { CardPanelSmoke.run(dir: args[i + 1]); return }
        if let i = args.firstIndex(of: "--secure-input-shots"), i + 1 < args.count { SecureInputShots.run(dir: args[i + 1]); return }
        if args.contains("--native-offer-smoke") { NativeSmoke.offer(); return }
        if args.contains("--native-mic-smoke") { NativeSmoke.mic(); return }
        if args.contains("--live-call-smoke") { LiveCallSmoke.run(); return }
        if let i = args.firstIndex(of: "--room-smoke"), i + 1 < args.count { RoomSmoke.run(path: args[i + 1]); return }
        if let i = args.firstIndex(of: "--relay-smoke"), i + 1 < args.count {
            RelaySmoke.run(url: args[i + 1], seconds: i + 2 < args.count ? Double(args[i + 2]) ?? 5 : 5); return
        }
        if let i = args.firstIndex(of: "--codex-login-snapshot"), i + 1 < args.count {
            let rest = Array(args.dropFirst(i + 2))
            CodexLoginSnapshot.render(to: args[i + 1], appearance: rest.first ?? "dark",
                                      phase: rest.count > 1 ? rest[1] : "pending"); return
        }
        if let i = args.firstIndex(of: "--setup-check-snapshot"), i + 1 < args.count {
            let rest = Array(args.dropFirst(i + 2))
            SetupCheckSnapshot.render(to: args[i + 1], appearance: rest.first ?? "dark", state: rest.count > 1 ? rest[1] : "fix"); return
        }
        if let i = args.firstIndex(of: "--privacy-shots"), i + 1 < args.count {
            WhoHearsWhatSnapshot.run(dir: args[i + 1]); return
        }
        if let i = args.firstIndex(of: "--onboarding-window-smoke"), i + 1 < args.count {
            DispatchQueue.main.async { OnboardingWindowSmoke.run(dir: args[i + 1]) }; return
        }
        if let i = args.firstIndex(of: "--onboarding-snapshot"), i + 1 < args.count {
            OnboardingSnapshot.render(to: args[i + 1], step: i + 2 < args.count && !args[i + 2].hasPrefix("--") ? args[i + 2] : nil); return
        }
        if args.contains("--panel-smoke") {
            let dir = args.firstIndex(of: "--snapshot-dir").flatMap { $0 + 1 < args.count ? args[$0 + 1] : nil }
            PanelSmoke.run(config: app.config, snapshotDir: dir); return
        }
        if let i = args.firstIndex(of: "--film-frames"), i + 1 < args.count {
            FilmFrames.run(config: AppConfig(serverURL: nil, deviceToken: nil), dir: args[i + 1]); return
        }
        if let i = args.firstIndex(of: "--cards-smoke"), i + 2 < args.count {
            CardsSmoke.run(json: args[i + 1], dir: args[i + 2]); return
        }
        if let index = args.firstIndex(of: "--ui-preview") { runPreview(args, index: index); return }
        if let i = args.firstIndex(of: "--home-smoke"), i + 1 < args.count {
            HomeSmoke.run(app: app, dir: args[i + 1]); return
        }
        if let i = args.firstIndex(of: "--settings-voice-snapshot"), i + 1 < args.count {
            VoiceSignInSnapshot.run(app: app, dir: args[i + 1]); return
        }
        if let i = args.firstIndex(of: "--settings-calls-snapshot"), i + 1 < args.count {
            CallLimitsSnapshot.run(dir: args[i + 1]); return
        }
        if let i = args.firstIndex(of: "--voice-smoke"), i + 1 < args.count {
            VoiceSmoke.run(dir: args[i + 1]); return
        }
        if let i = args.firstIndex(of: "--settings-smoke"), i + 3 < args.count {
            SettingsSmoke.run(app: app, dir: args[i + 1], provider: args[i + 2], model: args[i + 3]); return
        }
        #endif

        native = NativeVoiceClient(config: app.config)
        history.voice = native.model
        // Initial launch is not a pairing change: keep persisted pending choices.
        history.store.backend = native.api.map { LiveHistoryBackend(api: $0) }
        MacNowPresentation.shared.openHome = { [weak self] in self?.showHistory() }
        MacNowPresentation.shared.expandCall = { [weak self] in self?.expandCall() }
        MacNowPresentation.shared.collapseCall = { [weak self] in self?.collapseCall() }
        MacNowPresentation.shared.showCallSurface = { [weak self] in self?.showCallSurface() }
        // SPK-750: one window for the call bar, the call view and the app.
        history.callOpen = { [weak self] in
            guard let self else { return false }
            return self.native.model.state.connection.isOpen && !self.native.model.state.workOnly
        }
        history.onOpenApp = { [weak self] session in self?.openHistory(session: session) }
        history.onModeChanged = { [weak self] mode in
            MacNowPresentation.shared.windowMode = mode
            AppCommands.shared.windowMode = mode
            self?.updateMenu()
            self?.applyDockPolicy()
        }
        history.typing.post = { [weak self] text in
            guard let self, let api = self.native.api, let id = self.native.model.state.interactionID else {
                throw URLError(.notConnectedToInternet)
            }
            return try await api.inputText(interactionID: id, text: text)
        }
        history.typing.show = { [weak self] text in self?.native.dispatch(.typedTurn(text, origin: .local)) }
        wireCommands()
        observeWindowsForChrome()
        history.onFrontmostChanged = { frontmost in
            MacNowPresentation.shared.homeFrontmost = frontmost
        }
        room = RoomListeningController()
        applyClientPrefs()
        resolveMuteShortcut()
        resolvePauseShortcut()
        resolveScreenShortcut()
        resolveVoiceShortcut()
        configureClient()
        configureListening()
        configureStatusItem()
        configureIdle()
        registerCallHotKey(app.callShortcut)
        observeModel()

        #if DEBUG
        if let i = args.firstIndex(of: "--settings-open-smoke"), i + 1 < args.count {
            runSettingsOpenSmoke(dir: args[i + 1]); return
        }
        // `--chrome-smoke <dir>` (ChromeSmoke.swift): the real app delegate, menus and windows, with
        // no server, no setup window and no update checks.
        let chromeSmoke = args.firstIndex(of: "--chrome-smoke").flatMap { $0 + 1 < args.count ? args[$0 + 1] : nil }
        // `--one-window-smoke <dir>` (OneWindowSmoke.swift, SPK-750): one window through every size.
        let oneWindowSmoke = args.firstIndex(of: "--one-window-smoke").flatMap { $0 + 1 < args.count ? args[$0 + 1] : nil }
        #else
        let chromeSmoke: String? = nil
        let oneWindowSmoke: String? = nil
        #endif
        if chromeSmoke == nil && oneWindowSmoke == nil {
            if let link = pendingLink { pendingLink = nil; handlePairURL(link) }
            else if !app.isPaired || !UserDefaults.standard.bool(forKey: Prefs.onboardingDone) { showOnboarding() }
            Task { await app.refresh() }
            // The secure box for keys and sudo passwords a job asks for (SecureInputWindow.swift).
            secureInput = SecureInputWindowController(client: { [weak self] in self?.app.api })
            secureInput?.start()
            AppUpdater.shared.start()
            app.checkForUpdatesIfDue()
        }
        // Card buttons, job progress and spoken choices show only on servers that have them.
        app.$status
            .map { $0?.capabilities }
            .removeDuplicates()
            .sink { [weak self] caps in
                self?.native.model.capabilities = caps
                if let self, caps != nil {
                    self.history.store.supported = caps?.history ?? false
                    self.history.store.modelsSupported = caps?.modelChoice ?? false
                    self.history.store.schedulesSupported = caps?.schedules ?? false
                    self.wireHermesTranscription(caps?.transcribe ?? false)
                    self.history.store.voiceNotesSupported = caps?.voiceNotes ?? false
                    MacHomeComposerModel.shared.voiceNotesSupported = caps?.newVoiceNotes ?? false
                    MacHomeComposerModel.shared.homeChat = caps?.homeChat ?? false
                    self.history.store.boardsSupported = caps?.boards ?? false
                    self.history.store.skillsSupported = caps?.slashSkills ?? false
                    self.history.store.filesSupported = caps?.files ?? false
                    self.wireNow(caps?.now ?? false)
                }
            }
            .store(in: &bag)
        // Opening a task anywhere in the panel opens its session page in History.
        native.openSessionPage = { [weak self] session in self?.openHistory(session: session) }
        // A job page's "Full session" opens its conversation in History.
        NotificationCenter.default.publisher(for: .speakeasyOpenHistory)
            .receive(on: RunLoop.main)
            .sink { [weak self] note in self?.openHistory(session: note.object as? String) }
            .store(in: &bag)
        // A live call takes the mic: the history composer's voice-message button hides meanwhile.
        native.model.$state
            .map { $0.connection.isInCall }
            .removeDuplicates()
            .sink { [weak self] live in self?.history.store.setCallLive(live) }
            .store(in: &bag)
        native.model.$state
            .map { $0.connection.isOpen && !$0.workOnly }
            .removeDuplicates()
            .sink { [weak self] open in
                DispatchQueue.main.async {
                    MacNowPresentation.shared.callStartedAt = open ? (MacNowPresentation.shared.callStartedAt ?? Date()) : nil
                    AppCommands.shared.callOpen = open
                    guard let self, MacNowPresentation.shared.enabled else { return }
                    // SPK-750: the call opens in the window that's there (the app keeps it, docked
                    // at its bottom) or as the bar; when it ends, the bar or call view goes away.
                    if open {
                        self.history.present(MacOneWindow.onCallOpened(mode: self.history.mode, windowOnScreen: self.history.onScreen))
                    } else if self.history.mode != nil {
                        let next = MacOneWindow.onCallEnded(mode: self.history.mode)
                        if next != self.history.mode { self.history.present(next) }
                    }
                    self.updateMenu()
                }
            }.store(in: &bag)
        Timer.publish(every: 24 * 3600, on: .main, in: .common).autoconnect()
            .sink { [weak self] _ in
                self?.app.checkForUpdatesIfDue()
                Task { await self?.app.checkPluginVersion() }
            }
            .store(in: &bag)
        #if DEBUG
        if let dir = chromeSmoke {
            DispatchQueue.main.asyncAfter(deadline: .now() + 1.0) { [weak self] in self?.runChromeSmoke(dir: dir) }
            return
        }
        if let dir = oneWindowSmoke {
            DispatchQueue.main.asyncAfter(deadline: .now() + 1.0) { [weak self] in self?.runOneWindowSmoke(dir: dir) }
            return
        }
        #endif
        Task { await app.checkPluginVersion() }
        configurePluginUpdate()
        DispatchQueue.main.asyncAfter(deadline: .now() + .milliseconds(400)) { [weak self] in
            guard let self, !self.active else { return }
            self.native.hideIfIdle()
        }
    }

    /// Clicking the Dock icon (or opening the app again from Finder) brings back what's unfinished:
    /// setup if it isn't done, otherwise Settings. Nothing gets lost behind other windows.
    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        // SPK-750: the Dock icon opens the app in the one window (out of the bar, during a call).
        showMainWindow()
        return false
    }

    /// Dock icon and the app's menu bar by default; Settings › General › Show in Dock off makes
    /// Speakeasy live in its menu bar icon. Even then, while one of its ordinary windows is open
    /// (Home, Settings, setup, the expanded call view) the app is a regular app with its menu bar,
    /// so there's never a window you can't reach Settings or Quit from (SPK-667: with
    /// `showInDock` off there was no menu bar at all, and Settings didn't open from anywhere).
    private func applyDockPolicy() {
        let regular = AppChrome.showsDockAndMenuBar(showInDock: UserDefaults.standard.bool(forKey: Prefs.showInDock),
                                                    ordinaryWindowOpen: Self.ordinaryWindowOpen(except: nil))
        let policy: NSApplication.ActivationPolicy = regular ? .regular : .accessory
        if NSApp.activationPolicy() != policy { NSApp.setActivationPolicy(policy) }
    }

    /// About to show one of the app's windows: become a regular app first, so its menu bar is there
    /// the moment the window is (switching after it's key leaves a menu bar that needs a click away
    /// and back before it works).
    private func prepareToShowWindow() {
        if NSApp.activationPolicy() != .regular { NSApp.setActivationPolicy(.regular) }
    }

    /// One of the app's titled windows is on screen (not the floating call bar, a popover or the
    /// menu bar icon). `except`: a window that is closing right now.
    static func ordinaryWindowOpen(except closing: NSWindow?) -> Bool {
        NSApp.windows.contains { w in
            guard w !== closing, w.isVisible, !w.isMiniaturized, w.styleMask.contains(.titled) else { return false }
            // The one window counts as the call view or the app (SPK-750), never as the bar.
            if let one = w as? SpeakeasyWindow { return one.mode != .bar }
            return !(w is NSPanel) && w.canBecomeMain
        }
    }

    private func observeWindowsForChrome() {
        let center = NotificationCenter.default
        for name in [NSWindow.didBecomeKeyNotification, NSWindow.didBecomeMainNotification,
                     NSWindow.didDeminiaturizeNotification] {
            center.publisher(for: name).receive(on: RunLoop.main)
                .sink { [weak self] _ in self?.applyDockPolicy() }.store(in: &bag)
        }
        for name in [NSWindow.willCloseNotification, NSWindow.didMiniaturizeNotification] {
            center.publisher(for: name).receive(on: RunLoop.main)
                .sink { [weak self] _ in
                    // After the window is gone: then count what's left.
                    DispatchQueue.main.async { self?.applyDockPolicy() }
                }.store(in: &bag)
        }
    }

    // MARK: The menu bar's commands

    private func wireCommands() {
        let commands = AppCommands.shared
        commands.newChat = { [weak self] in
            guard let self else { return }
            self.showHistory()
            self.history.store.newChat()
        }
        commands.toggleCall = { [weak self] in self?.toggleConversation() }
        commands.show = { [weak self] place in
            guard let self else { return }
            self.showHistory()
            switch place {
            case .home: self.history.store.goHome()
            case .chats: self.history.store.showChats()
            case .work: self.history.store.showWork()
            }
        }
        commands.toggleExpandedCall = { [weak self] in self?.expandCall() }
        commands.collapseToBar = { [weak self] in self?.collapseCall() }
        commands.toggleWorkPanel = { [weak self] in
            guard let self else { return }
            self.showHistory()
            self.history.store.toggleWorkPanel += 1
        }
        commands.showWindow = { [weak self] in self?.showMainWindow() }
        commands.checkForUpdates = { [weak self] in self?.checkForUpdatesFromMenu() }
        commands.openSettings = { [weak self] in self?.openSettings() }
    }

    /// The app's main window: Home on a Home-capable server; otherwise setup until it's done, then
    /// Settings (an older server has no Home window).
    @objc func showMainWindow() {
        if onboarding != nil || !app.isPaired || !UserDefaults.standard.bool(forKey: Prefs.onboardingDone) {
            showOnboarding()
        } else if history.store.nowSupported || app.status?.capabilities?.history == true {
            showHistory()
        } else {
            openSettings()
        }
    }

    // MARK: The one window's sizes (SPK-750)

    /// One step bigger: bar → call view → app (the bar's button, View › Expand Call ⇧⌘E, the menu
    /// bar icon). The same window grows in place; nothing opens beside it.
    @objc func expandCall() {
        guard MacNowPresentation.shared.enabled else {
            // An older server: its one full panel is the expanded view.
            if active { native.showPanel() }
            return
        }
        let callOpen = native.model.state.connection.isOpen && !native.model.state.workOnly
        if !callOpen { showHistory(); return }
        if MacOneWindow.expanded(from: history.onScreen ? history.mode : nil) == .app { openHistory(session: nil) }
        else { history.expand() }
        updateMenu()
    }

    /// Back to the call bar at its last spot (Collapse, ⇧⌘M, Esc in the call view, the menu bar
    /// icon, or closing the window during a call). The call goes on.
    @objc func collapseCall() {
        guard MacNowPresentation.shared.enabled else { return }
        history.collapseToBar()
        updateMenu()
    }

    /// The shared call client asked to show the call (a hotkey, listening mode, a job's question):
    /// the window that's there keeps it; with none on screen, the bar.
    private func showCallSurface() {
        guard native.model.state.connection.isOpen, !native.model.state.workOnly else { return }
        if history.onScreen, history.mode != nil { return }
        history.present(.bar)
    }

    func applicationWillTerminate(_ notification: Notification) {
        if active { native.end() }
        // SPK-670: quitting mid-recording keeps Home's voice message (and typed words) for next launch.
        MacHomeComposerModel.shared.holdRecording()
        room?.discard()   // what listening mode heard lives only in memory; quitting drops it
    }

    // MARK: Plugin update notice

    /// The panel's "Speakeasy plugin X is available" card: Update starts the update as a normal job
    /// (no call needed), then the card confirms the new version or says the update didn't take.
    private func configurePluginUpdate() {
        let notice = native.model.pluginUpdate
        app.startPluginUpdate = { [weak self] in self?.native.model.onPluginUpdate() }
        native.model.onPluginUpdate = { [weak self] in
            guard let self, let api = self.app.api else { return }
            Task { @MainActor in
                await notice.update { text in try await api.startJob(text: text) }
                if notice.error == nil, !self.native.model.state.workOnly, !self.active {
                    self.native.showWork(active: false)   // the job shows on the board like any other
                }
            }
        }
        native.model.onCopyPluginUpdate = { [weak self] in self?.app.copyPluginUpdateRequest() }
        native.model.onOpenPluginUpdateJob = { [weak self] runID in
            guard let self else { return }
            if let job = self.native.model.jobs.first(where: { j in j.tasks.contains { $0.info.runID == runID } }) {
                self.native.model.onOpenJob(job.id)
            } else {
                self.native.showWork(active: self.active)
            }
        }
        let board: AnyPublisher<PluginBoardSnapshot, Never> = native.model.$state
            .map { PluginBoardSnapshot(tasks: $0.tasks, inCall: $0.connection.isInCall) }
            .removeDuplicates()
            .eraseToAnyPublisher()
        let server: AnyPublisher<(ServerStatus?, String?), Never> = app.$status.combineLatest(app.$latestPluginVersion)
            .eraseToAnyPublisher()
        server.combineLatest(board)
            .receive(on: RunLoop.main)
            .sink { [weak self] server, snapshot in
                guard let self, self.app.isPaired else { return }
                let (status, latest) = server
                notice.setLatest(latest)
                notice.setCall(active: snapshot.inCall)
                notice.observe(running: status?.version, startJobs: status?.capabilities?.startJobs == true,
                               tasks: snapshot.tasks)
                if case .available(let version, _) = notice.phase, notice.needsNote(for: version) {
                    notice.setNote(nil, for: version)
                    Task { notice.setNote(await PluginUpdateFetch.whatsNew(version: version, userAgent: "Speakeasy/\(self.app.appVersion)"),
                                          for: version) }
                }
            }.store(in: &bag)
        notice.objectWillChange
            .receive(on: RunLoop.main)
            .sink { [weak self] _ in self?.native.surface.setNeedsResize() }
            .store(in: &bag)
        // While an update is under way, look at the server's version every 15 s (the new version loads
        // by itself once the call and the job are over).
        Timer.publish(every: 15, on: .main, in: .common).autoconnect()
            .sink { [weak self] _ in
                guard let self, case .updating = notice.phase else { return }
                Task { await self.app.refresh() }
            }.store(in: &bag)
    }

    // MARK: Model wiring

    private func observeModel() {
        app.$status.combineLatest(app.$latestPluginVersion)
            .receive(on: RunLoop.main)
            .sink { [weak self] status, _ in
                guard let self else { return }
                // Whether this Hermes takes screens, pictures and files (the next call declares it).
                self.native.attachmentSupport = status?.attachments
                // The call view's and the app's call dock's Type button (SPK-750).
                MacNowPresentation.shared.canType = status?.takesTypedTurns == true
                self.updateMenu()
                self.refreshListening()   // the plugin's room_listening support may have changed
                if let version = self.app.pluginUpdateAvailable {
                    self.idle?.notifyPluginUpdate(version: version)
                }
            }.store(in: &bag)
        app.configChanged.sink { [weak self] config in
            guard let self else { return }
            if self.active { self.native.end() }
            self.native.update(config: config)
            self.history.bindHistory(to: self.native.api)
            self.configureIdle()
            self.updateMenu()
        }.store(in: &bag)
        app.settingsChanged.sink { [weak self] settings in
            self?.native.apply(settings: settings)
        }.store(in: &bag)
        app.shortcutChanged.sink { [weak self] shortcut in
            self?.registerCallHotKey(shortcut)
        }.store(in: &bag)
        app.extraShortcutsChanged.sink { [weak self] in
            guard let self else { return }
            self.resolveMuteShortcut()
            self.resolvePauseShortcut()
            self.resolveScreenShortcut()
            self.resolveListenShortcut()
            self.resolveVoiceShortcut()
            if self.active {  // swap live hotkeys without ending the call
                self.unregisterMuteHotKey(); self.pauseHotKey = nil; self.screenHotKey = nil
                if !self.native.isPaused { self.registerMuteHotKey() }
                self.registerPauseHotKey()
                self.syncScreenHotKey()
            }
            self.updateMenu()
        }.store(in: &bag)
        // Screen sharing: the menu-bar icon tints while it's on, the shortcut exists only while
        // the call can share, and the menu item follows the button.
        native.model.$state
            .map { ScreenMenuState(button: $0.sharing.button, paused: $0.connection == .paused) }
            .removeDuplicates()
            .receive(on: RunLoop.main)
            .sink { [weak self] screen in
                guard let self else { return }
                self.statusItem?.button?.contentTintColor = screen.button == .on ? .systemPurple : nil
                self.syncScreenHotKey()
                self.updateMenu()
            }.store(in: &bag)
        app.startCall = { [weak self] in
            guard let self, !self.active else { return }
            self.startConversation()
        }
        NotificationCenter.default.publisher(for: UserDefaults.didChangeNotification)
            .receive(on: RunLoop.main)
            .sink { [weak self] _ in self?.applyClientPrefs(); self?.applyDockPolicy(); self?.applyListeningBeta() }
            .store(in: &bag)
    }

    private func applyClientPrefs() {
        let defaults = UserDefaults.standard
        native?.startMuted = defaults.bool(forKey: Prefs.startMuted)
        native?.showPanelOnStart = defaults.bool(forKey: Prefs.showPanelOnStart)
        native?.followSystemAudio = defaults.bool(forKey: Prefs.followSystemAudio)
        native?.startSlim = defaults.bool(forKey: Prefs.startSlim)
        native?.model.showCaptions = defaults.bool(forKey: Prefs.showCaptions)
        native?.panelOnAllSpaces = defaults.bool(forKey: Prefs.panelOnAllSpaces)
        history.barOnAllSpaces = defaults.bool(forKey: Prefs.panelOnAllSpaces)
        idle?.notifyWhenDone = defaults.bool(forKey: Prefs.notifyWhenDone)
    }

    private func configureIdle() {
        let continuity = IdleContinuity(config: app.config)
        continuity.onOpenWork = { [weak self] in self?.showRecentWork() }
        continuity.onOpenSettings = { [weak self] tab in self?.app.showSettings(tab) }
        continuity.onResume = { [weak self] in
            guard let self, self.native.isPaused else { self?.showRecentWork(); return }
            self.togglePause()
        }
        continuity.onBadge = { [weak self] on in self?.setBadge(on) }
        continuity.notifyWhenDone = UserDefaults.standard.bool(forKey: Prefs.notifyWhenDone)
        idle = continuity
    }

    /// Home (SPK-124): the window's Now column, and the menu bar dot while a question waits.
    private var questionsWaiting = 0
    func wireNow(_ on: Bool) {
        history.store.nowSupported = on
        let was = MacNowPresentation.shared.enabled
        MacNowPresentation.shared.enabled = on
        MacNowPresentation.shared.homeFrontmost = history.window?.isKeyWindow == true && history.mode == .app
        if on != was, native.model.state.connection.isOpen {
            // The server's Home support changed mid-call: move the call between the old panel and
            // the one window (SPK-750).
            if !on, history.mode == .bar || history.mode == .call { history.present(nil) }
            native.panel.show()
        }
        let now = MacNowModel.shared
        guard on else { now.stop(); return }
        now.api = { [weak self] in self?.native.api }
        MacHomeComposerModel.shared.api = { [weak self] in self?.native.api }
        MacHomeComposerModel.shared.status = { [weak self] in self?.app.status }
        // SPK-670: Home's unsent words and a kept voice message survive quitting.
        if !MacHomeComposerModel.shared.keeps { MacHomeComposerModel.shared.keepAcrossLaunches() }
        now.onQuestions = { [weak self] n in
            guard let self, n != self.questionsWaiting else { return }
            self.questionsWaiting = n
            self.statusItem?.button?.image = BrandGlyph.menuBarImage(badge: self.badgeOn || n > 0, listening: self.room?.isOn == true,
                                                                             recording: self.voiceHold.recording)
        }
        now.start()
    }

    private func setBadge(_ on: Bool) {
        badgeOn = on
        statusItem?.button?.image = BrandGlyph.menuBarImage(badge: on || questionsWaiting > 0, listening: room?.isOn == true,
                                                             recording: voiceHold.recording)
    }

    // MARK: Pairing links

    @objc private func handleURLEvent(_ event: NSAppleEventDescriptor, reply: NSAppleEventDescriptor) {
        guard let raw = event.paramDescriptor(forKeyword: keyDirectObject)?.stringValue, let url = URL(string: raw) else { return }
        if native == nil { pendingLink = url; return }
        handlePairURL(url)
    }

    private func handlePairURL(_ url: URL) {
        switch PairingLink.parse(url) {
        case .success(let link):
            showOnboarding()
            onboarding?.flow.pairFromLink(link)
        case .failure(let error):
            let alert = NSAlert()
            alert.messageText = "Couldn't use that pairing link"
            alert.informativeText = error.userMessage
            NSApp.activate(ignoringOtherApps: true)
            alert.runModal()
        }
    }

    // MARK: Onboarding & settings

    func showOnboarding() {
        if onboarding == nil {
            let controller = OnboardingWindowController(app: app)
            controller.onFinish = { [weak self] in
                if !UserDefaults.standard.bool(forKey: Prefs.onboardingDone) {
                    UserDefaults.standard.set(true, forKey: Prefs.tourPending)
                }
                UserDefaults.standard.set(true, forKey: Prefs.onboardingDone)
                self?.onboarding = nil
            }
            onboarding = controller
        }
        prepareToShowWindow()
        onboarding?.show()
    }

    @objc func openSettings() {
        prepareToShowWindow()
        app.showSettings()
    }

    #if DEBUG
    /// SettingsOpenSmoke through this app's real wiring: the same menu items, notification handler,
    /// Setup check button and call-problem fixes a user clicks.
    private func runSettingsOpenSmoke(dir: String) {
        let check = SetupCheckWindowController(app: app, backend: .demo(SettingsOpenSmoke.setupCheck))
        let entries: [SettingsOpenSmoke.Entry] = [
            .init(name: "menu-bar-settings", tab: nil) { [weak self] in
                guard let menu = self?.statusMenu, let index = menu.items.firstIndex(where: { $0.title == "Settings…" })
                else { print("no menu bar Settings… item"); return }
                menu.performActionForItem(at: index)
            },
            .init(name: "app-menu-command-comma", tab: nil) { [weak self] in
                guard let (menu, index) = self?.settingsItem(NSApp.mainMenu, key: ",") else { print("no ⌘, item in the app menu"); return }
                print("app menu item: \(menu.items[index].title)")
                menu.performActionForItem(at: index)
            },
            .init(name: "plugin-update-notification", tab: .about, hideFirst: true) { [weak self] in
                self?.idle?.handleClick(category: IdleContinuity.pluginUpdateCategory)
            },
            .init(name: "setup-check-fix", tab: .delivery) {
                check.show()
                try? await Task.sleep(nanoseconds: 1_200_000_000)
                if !SettingsOpenSmoke.pressSetupFix(check.shownWindow, row: "delivery") { print("setup check fix not pressed") }
            },
            .init(name: "call-problem-choose-voice", tab: .voice) { [weak self] in
                self?.native.fixProblem(.chooseVoice)
            },
            .init(name: "panel-screen-set-up", tab: .general) { [weak self] in
                self?.native.model.onOpenScreenSettings()
            },
        ]
        SettingsOpenSmoke.run(dir: dir, entries: entries)
    }
    #endif

    private func settingsItem(_ menu: NSMenu?, key: String) -> (NSMenu, Int)? {
        guard let menu else { return nil }
        for (index, item) in menu.items.enumerated() {
            if item.keyEquivalent == key && item.keyEquivalentModifierMask == .command && item.action != nil { return (menu, index) }
            if let found = settingsItem(item.submenu, key: key) { return found }
        }
        return nil
    }

    // MARK: Menu bar

    private func configureStatusItem() {
        statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        statusItem.button?.image = BrandGlyph.menuBarImage()
        statusItem.button?.toolTip = "Speakeasy"
        let menu = NSMenu()
        let status = NSMenuItem(title: "", action: nil, keyEquivalent: "")
        status.isEnabled = false
        menu.addItem(status); statusLine = status
        menu.addItem(.separator())
        let call = NSMenuItem(title: "Start call", action: #selector(toggleConversation), keyEquivalent: "")
        call.target = self
        menu.addItem(call); callItem = call
        let listen = NSMenuItem(title: "Turn on listening mode", action: #selector(toggleListeningFromMenu), keyEquivalent: "")
        listen.target = self
        menu.addItem(listen); listenItem = listen
        let discardListen = NSMenuItem(title: "Discard what listening mode heard", action: #selector(discardListeningFromMenu),
                                       keyEquivalent: "")
        discardListen.target = self
        menu.addItem(discardListen); discardListenItem = discardListen
        let pause = NSMenuItem(title: "Pause call", action: #selector(togglePauseFromMenu), keyEquivalent: "")
        pause.target = self
        menu.addItem(pause); pauseItem = pause
        let mute = NSMenuItem(title: "Mute microphone", action: #selector(toggleMuteFromMenu), keyEquivalent: "")
        mute.target = self
        menu.addItem(mute); muteItem = mute
        let screen = NSMenuItem(title: "Share screen", action: #selector(toggleScreenFromMenu), keyEquivalent: "")
        screen.target = self
        screen.isHidden = true
        menu.addItem(screen); screenItem = screen
        let work = NSMenuItem(title: "Recent work", action: #selector(showRecentWork), keyEquivalent: "")
        work.target = self
        menu.addItem(work)
        let expand = NSMenuItem(title: "Expand call", action: #selector(toggleExpandedFromMenu), keyEquivalent: "")
        expand.target = self
        menu.addItem(expand); expandItem = expand
        let collapse = NSMenuItem(title: "Collapse to call bar", action: #selector(collapseFromMenu), keyEquivalent: "")
        collapse.target = self
        collapse.isHidden = true
        menu.addItem(collapse); collapseItem = collapse
        // Always here, in every mode (SPK-667): the window, Settings and Quit.
        let open = NSMenuItem(title: AppChrome.showWindowTitle, action: #selector(showMainWindow), keyEquivalent: "0")
        open.target = self
        menu.addItem(open)
        let reset = NSMenuItem(title: "Reset panel position and size", action: #selector(resetPanelPosition), keyEquivalent: "")
        reset.target = self
        menu.addItem(reset)
        menu.addItem(.separator())
        let settings = NSMenuItem(title: "Settings…", action: #selector(openSettings), keyEquivalent: ",")
        settings.target = self
        menu.addItem(settings)
        let updates = NSMenuItem(title: "Check for Updates…", action: #selector(checkForUpdatesFromMenu), keyEquivalent: "")
        updates.target = self
        menu.addItem(updates); updateItem = updates
        let quit = NSMenuItem(title: "Quit Speakeasy", action: #selector(quit), keyEquivalent: "q")
        quit.target = self
        menu.addItem(quit)
        menu.autoenablesItems = false
        menu.delegate = self
        statusMenu = menu
        statusItem.button?.target = self
        statusItem.button?.action = #selector(openStatusItem)
        statusItem.button?.sendAction(on: [.leftMouseUp, .rightMouseUp])
        updateMenu()
    }

    @objc private func openStatusItem() {
        if NSApp.currentEvent?.type == .rightMouseUp || !history.store.nowSupported {
            openStatusMenu(); return
        }
        guard let button = statusItem.button else { return }
        if nowPopover.isShown { nowPopover.performClose(nil); return }
        nowPopover.behavior = .transient
        nowPopover.contentViewController = NSHostingController(rootView: MacNowPopover(
            now: MacNowModel.shared, voice: native.model,
            open: { [weak self] session in
                self?.nowPopover.performClose(nil)
                self?.openHistory(session: session)
            }, more: { [weak self] in
                self?.nowPopover.performClose(nil)
                self?.openStatusMenu()
            }))
        nowPopover.show(relativeTo: button.bounds, of: button, preferredEdge: .minY)
    }

    private func openStatusMenu() {
        guard let menu = statusMenu, let button = statusItem.button else { return }
        updateMenu()
        menu.popUp(positioning: nil, at: NSPoint(x: 0, y: button.bounds.minY), in: button)
    }

    func menuWillOpen(_ menu: NSMenu) { updateMenu() }

    /// Menu: check now and say the result in an alert (download offered when newer).
    @objc private func checkForUpdatesFromMenu() {
        Task { @MainActor in
            await app.checkForUpdates()
            let alert = NSAlert()
            alert.icon = NSApp.applicationIconImage
            if let version = app.pluginUpdateAvailable {
                alert.messageText = "Hermes plugin update available"
                let oneTap = app.status?.capabilities?.startJobs == true
                alert.informativeText = "Speakeasy on Hermes is \(app.status?.version ?? "unknown"); \(version) is available. "
                    + (oneTap ? "Update starts the update as a job on your Hermes. It switches over by itself after any call; nothing restarts."
                              : "Ask your agent to update the plugin (the request below runs `hermes plugins update speakeasy`).")
                    + " The Mac app updates separately."
                alert.addButton(withTitle: oneTap ? "Update" : "Copy update request")
                alert.addButton(withTitle: "Later")
                NSApp.activate(ignoringOtherApps: true)
                if alert.runModal() == .alertFirstButtonReturn {
                    if oneTap { native.model.onPluginUpdate() } else { app.copyPluginUpdateRequest() }
                }
            } else if AppUpdater.shared.isAvailable {
                AppUpdater.shared.checkForUpdates()
            } else if let release = app.updateAvailable {
                alert.messageText = "Speakeasy \(release.version) is available"
                alert.informativeText = "You have \(app.appVersion). Download the new version, then drag it into Applications to replace this one."
                alert.addButton(withTitle: "Download")
                alert.addButton(withTitle: "Later")
                NSApp.activate(ignoringOtherApps: true)
                if alert.runModal() == .alertFirstButtonReturn { app.openUpdate(release) }
            } else {
                switch app.updateOutcome {
                case .upToDate?: alert.messageText = "You're up to date"
                    alert.informativeText = "Speakeasy \(app.appVersion) is the latest version."
                case .noReleases?: alert.messageText = "No releases yet"
                    alert.informativeText = "There's no published Speakeasy release to compare against yet."
                default: alert.messageText = "Couldn't check for updates"
                    alert.informativeText = app.updateError ?? "Try again later."
                }
                NSApp.activate(ignoringOtherApps: true)
                alert.runModal()
            }
            updateMenu()
        }
    }

    private func updateMenu() {
        if app.inCall != active { app.inCall = active }
        if let version = app.pluginUpdateAvailable { updateItem?.title = "Hermes plugin update: \(version)…" }
        else if let release = app.updateAvailable { updateItem?.title = "Update available: \(release.version)…" }
        else { updateItem?.title = "Check for Updates…" }
        let name = app.assistantName
        if !app.isPaired {
            statusLine?.title = "Not paired yet"
        } else if let fix = app.status?.checks.first(where: { !$0.ok && $0.id != "brief" })?.fix {
            statusLine?.title = fix
        } else if app.status == nil {
            statusLine?.title = app.lastError ?? "Connecting to \(name)…"
        } else {
            statusLine?.title = "\(name) is ready"
        }
        callItem?.title = (active ? "End call" : "Start call") + " (\(app.callShortcut.display))"
        callItem?.isEnabled = app.isPaired
        let callOpen = native.model.state.connection.isOpen && !native.model.state.workOnly
        let mode = history.onScreen ? history.mode : nil
        expandItem?.isHidden = !(callOpen && MacNowPresentation.shared.enabled) || mode == .app
        expandItem?.title = mode == .call ? "Open Speakeasy with the call" : "Expand call"
        collapseItem?.isHidden = !(callOpen && MacNowPresentation.shared.enabled) || mode == .bar || mode == nil
        AppCommands.shared.nowSupported = MacNowPresentation.shared.enabled
        if let room, let listenItem {
            let shortcut = listenShortcut.map { " (\($0.display))" } ?? ""
            if room.isOn {
                statusLine?.title = room.presentation().map { "\($0.title) · \($0.detail)" } ?? statusLine?.title ?? ""
                callItem?.title = "Turn off listening mode and ask (\(app.callShortcut.display))"
                listenItem.title = "Turn off listening mode and ask" + shortcut
            } else if room.canAsk {
                callItem?.title = "Ask about what listening mode heard (\(app.callShortcut.display))"
                listenItem.title = "Ask about what listening mode heard" + shortcut
            } else {
                listenItem.title = "Turn on listening mode" + shortcut
            }
            listenItem.isHidden = !listeningBeta || !room.isSupported || !(room.callActive() || room.canAsk)   // during a call only
            listenItem.isEnabled = app.isPaired && (room.canAsk || room.blocker == nil)
            listenItem.toolTip = room.canAsk ? nil : room.blocker
            discardListenItem?.isHidden = !room.canAsk
        }
        if let pauseItem {
            let shortcut = pauseShortcut.map { " (\($0.display))" } ?? ""
            pauseItem.title = (native.isPaused ? "Resume call" : "Pause call") + shortcut
            pauseItem.isEnabled = active && (native.isPaused || native.micControllable)
            pauseItem.toolTip = pauseShortcutProblem
        }
        if let muteItem {
            let shortcut = muteShortcut.map { " (\($0.display); hold to talk)" } ?? ""
            muteItem.title = (native.micMuted ? "Unmute microphone" : "Mute microphone") + shortcut
            muteItem.isEnabled = active && native.micControllable
            muteItem.toolTip = muteShortcutProblem
        }
        if let screenItem {
            // Only during a call that can share its screen.
            let button = native.model.screenState
            let shortcut = screenShortcut.map { " (\($0.display))" } ?? ""
            screenItem.isHidden = !active || button == .unavailable
            screenItem.title = (button == .on ? "Stop sharing screen" : "Share screen") + shortcut
            screenItem.isEnabled = active && !native.isPaused
            screenItem.toolTip = screenShortcutProblem
        }
    }

    /// Voice messages (History composer, new schedule by voice) go to Hermes to transcribe when the
    /// server can: the whole clip, the way a Telegram voice note is. Otherwise on-device only.
    private func wireHermesTranscription(_ supported: Bool) {
        var hermes: (@MainActor (Data) async throws -> String)?
        if supported {
            hermes = { [weak self] (clip: Data) async throws -> String in
                guard let api = self?.native.api else { throw URLError(.notConnectedToInternet) }
                return try await api.transcribeVoice(clip, mimeType: VoiceMemoAudio.mimeType)
            }
        }
        (history.store.recorder as? VoiceMessageRecorder)?.hermes = hermes
        (history.store.scheduleDictation.recorder as? VoiceMessageRecorder)?.hermes = hermes
    }

    @objc private func resetPanelPosition() {
        native.panel.resetPlacement()
        history.resetPlacement()
    }

    @objc private func toggleExpandedFromMenu() { AppCommands.shared.toggleExpandedCall() }
    @objc private func collapseFromMenu() { AppCommands.shared.collapseToBar() }

    @objc private func quit() {
        if active { quitPending = true; endConversation() } else { NSApp.terminate(nil) }
    }

    /// Every session and task: open one, see the work, type or speak to it (by id, never the router).
    @objc func showHistory() { openHistory(session: nil) }

    func openHistory(session: String?) {
        history.bindHistory(to: native.api)
        let store = history.store
        store.panel = native.model
        if store.schedules.backend == nil { store.schedules.backend = LiveScheduleBackend { [weak store] in (store?.backend as? LiveHistoryBackend)?.api } }
        store.supported = app.status?.capabilities?.history ?? false
        store.modelsSupported = app.status?.capabilities?.modelChoice ?? false
        store.agentsSupported = app.status?.capabilities?.agents ?? false
        store.schedulesSupported = app.status?.capabilities?.schedules ?? false
        wireHermesTranscription(app.status?.capabilities?.transcribe ?? false)
        store.voiceNotesSupported = app.status?.capabilities?.voiceNotes ?? false
        if store.board.backend == nil { store.board.backend = LiveBoardBackend { [weak store] in (store?.backend as? LiveHistoryBackend)?.api } }
        store.boardsSupported = app.status?.capabilities?.boards ?? false
        store.skillsSupported = app.status?.capabilities?.slashSkills ?? false
        if store.files.backend == nil { store.files.backend = LiveAgentFilesBackend { [weak store] in (store?.backend as? LiveHistoryBackend)?.api } }
        store.filesSupported = app.status?.capabilities?.files ?? false
        // Before the server's status arrives, keep what's known (turning Home off would move a live
        // call out of the one window into the old panel).
        if app.status?.capabilities != nil { wireNow(app.status?.capabilities?.now ?? false) }
        store.setCallLive(native.model.state.connection.isInCall)
        prepareToShowWindow()
        history.show()
        if let session { store.open(session) }
    }

    @objc private func showRecentWork() {
        setBadge(false)
        if history.store.nowSupported { showHistory(); return }
        native.showWork(active: active)
    }

    // MARK: Call

    /// Menu Start/End: explicit, never hides-only.
    @objc func toggleConversation() {
        if active { endConversation() } else { startConversation() }
    }

    /// The call is on screen somewhere: the panel or slim bar, the expanded call view, or Home in
    /// front (its bottom bar is the call's dock). SPK-667: with only the panel counted, the hotkey
    /// during an expanded call or with Home in front asked to "show the panel", which the call
    /// surface rules then hid again: the shortcut did nothing.
    var callSurfaceVisible: Bool {
        MacNowPresentation.shared.enabled ? history.onScreen && history.mode != nil : native.panelVisible
    }

    /// The global hotkey: start when idle and hidden, hide when idle and shown, end during a call.
    /// While listening mode is on it turns listening off into the call, panel shown or not.
    private func hotkeyPressed() {
        if room.canAsk { startConversation(); return }
        let connection = native.model.state.connection
        switch hotkeyAction(connection: active ? connection : (connection.isOpen ? connection : .idle),
                            panelVisible: callSurfaceVisible, unifiedWindow: MacNowPresentation.shared.enabled) {
        case .startCall: startConversation()
        case .endCall: endConversation()
        case .hidePanel: native.closePanel()
        case .showPanel: native.showPanel()
        }
    }

    /// Every way of starting a call (menu, panel Start, hotkey, Settings) comes through here, so
    /// while listening mode is on each of them turns it off into a call that knows what was said.
    private func startConversation() {
        guard app.isPaired else { showOnboarding(); return }
        if room.canAsk { room.takeOff(); return }   // continues in beginCall(room:takeoffAt:)
        // Setup isn't finished (voice not signed in, Hermes needs a restart…): show the Setup check
        // instead of dialing into an error. Ask the server again first: the fix may be done already.
        if !active, let status = app.status, status.needsSetupCheck {
            Task { [weak self] in
                guard let self else { return }
                await self.app.refresh()
                if self.app.status?.needsSetupCheck == true { self.showSetupCheck() } else { self.beginCall(room: nil, takeoffAt: nil) }
            }
            return
        }
        beginCall(room: nil, takeoffAt: nil)
    }

    func showSetupCheck() {
        if setupCheck == nil {
            let controller = SetupCheckWindowController(app: app)
            controller.onStartCall = { [weak self] in self?.beginCall(room: nil, takeoffAt: nil) }
            setupCheck = controller
        }
        setupCheck?.show()
    }

    private func beginCall(room text: String?, takeoffAt: Date?) {
        MacHomeComposerModel.shared.holdRecording()
        if history.store.noteSession != nil { history.store.holdVoice() }
        if native.isPaused, let text, let takeoffAt {
            // Listening mode was turned on mid-conversation: back to that conversation, with what was heard.
            native.start(room: text, takeoffAt: takeoffAt)
            updateMenu()
            refreshListening()
            return
        }
        active = true
        idle?.callStarted()
        native.pendingTour = UserDefaults.standard.bool(forKey: Prefs.tourPending) ? tourShortcuts() : nil
        if let text, let takeoffAt { native.start(room: text, takeoffAt: takeoffAt) } else { native.start() }
        registerMuteHotKey()
        registerPauseHotKey()
        updateMenu()
        refreshListening()
    }

    // MARK: Listening mode

    private func configureListening() {
        // nil = no status yet (Hermes unreachable at launch): turning listening on asks again.
        // Listening mode always resumes the call it paused, so the plugin must take room text on a resume.
        room.pluginSupportsRoom = { [weak self] in
            self?.app.status.map { $0.roomListening == true && $0.roomOnResume == true }
        }
        room.refreshStatus = { [weak self] in await self?.app.refresh() }
        room.callBusy = { [weak self] in
            guard let self else { return false }
            let connection = self.native.model.state.connection
            return connection == .connecting || connection == .ending
        }
        room.callActive = { [weak self] in
            guard let self else { return false }
            let connection = self.native.model.state.connection
            return connection == .live || connection == .paused
        }
        // Mid-conversation, the call pauses first: the voice stops hearing and answering.
        room.prepareMic = { [weak self] in
            guard let self else { return false }
            guard self.native.model.state.connection == .live else { return true }
            let paused = await self.native.pauseForListening()
            self.updateMenu()
            return paused
        }
        room.onChange = { [weak self] in self?.refreshListening() }
        room.onShowPanel = { [weak self] in self?.native.showPanel() }
        room.onTakeoff = { [weak self] text, at in
            self?.beginCall(room: text, takeoffAt: at)
        }
        native.onRoomTakeoffOutcome = { [weak self] outcome in self?.room.callOutcome(outcome) }
        native.model.onToggleRoom = { [weak self] in
            guard let self else { return }
            if self.room.isOn { self.startConversation() } else { self.room.turnOn() }
        }
        native.model.onAskRoom = { [weak self] in self?.startConversation() }
        native.model.onDiscardRoom = { [weak self] in self?.room.discard() }
        native.model.onDismissRoomNotice = { [weak self] in self?.room.dismissNotice() }
        resolveListenShortcut()
        refreshListening()
    }

    /// Mirror listening mode into the panel, the menu and the menu bar glyph.
    private func refreshListening() {
        guard let room, let native else { return }
        let model = native.model
        let presentation = room.presentation()
        let notice = room.notice
        let offered = listeningBeta && room.isSupported && app.isPaired
        let blocked = room.isOn ? nil : room.blocker
        let changedShape = (model.room == nil) != (presentation == nil) || (model.roomNotice == nil) != (notice == nil)
            || model.room?.warnings != presentation?.warnings
        if model.room != presentation { model.room = presentation }
        if model.roomNotice != notice { model.roomNotice = notice }
        if model.roomOffered != offered { model.roomOffered = offered }
        if model.roomBlocked != blocked { model.roomBlocked = blocked }
        if model.roomCanAsk != room.canAsk { model.roomCanAsk = room.canAsk }
        if changedShape { native.surface.setNeedsResize() }
        setBadge(badgeOn)
        updateMenu()
    }

    private func applyListeningBeta() {
        let on = listeningBeta
        guard on != lastListeningBeta, room != nil, native != nil else { return }
        lastListeningBeta = on
        if !on && (room.isOn || room.canAsk) { room.discard() }
        resolveListenShortcut()
        refreshListening()
    }

    @objc private func toggleListeningFromMenu() {
        guard listeningBeta else { return }
        if room.canAsk { startConversation() } else { room.turnOn() }
    }

    @objc private func discardListeningFromMenu() { room.discard() }

    /// `defaults write <bundle id> listeningShortcut "ctrl+opt+l"`; unset or empty = no shortcut.
    private func resolveListenShortcut() {
        listenHotKey = nil
        listenShortcut = nil
        let raw = UserDefaults.standard.string(forKey: Prefs.listeningShortcut)?.trimmingCharacters(in: .whitespaces)
        var problem: String?
        if listeningBeta, let raw, !raw.isEmpty {
            switch KeyShortcut.parse(raw, reserved: app.callShortcut) {
            case .failure(let error):
                problem = "Listening shortcut '\(raw)' rejected: \(error)"
            case .success(let shortcut):
                if shortcut == muteShortcut || shortcut == pauseShortcut {
                    problem = "Listening shortcut \(shortcut.display) is already another Speakeasy shortcut"
                } else if GlobalHotKey.collidesWithSystemShortcut(keyCode: shortcut.keyCode, modifiers: shortcut.modifiers) {
                    problem = "Listening shortcut \(shortcut.display) is used by a macOS system shortcut"
                } else {
                    do {
                        listenHotKey = try GlobalHotKey(keyCode: shortcut.keyCode, modifiers: shortcut.modifiers,
                                                        display: shortcut.display) { [weak self] in
                            self?.toggleListeningFromMenu()
                        }
                        listenShortcut = shortcut
                    } catch {
                        problem = error.localizedDescription
                    }
                }
            }
        }
        app.listeningShortcutProblem = problem
        native.model.roomShortcutHint = listenShortcut.map { "\($0.display): turn listening mode on or off" } ?? ""
        updateMenu()
    }

    // MARK: Hold to send a voice message (SPK-764)

    /// `defaults write <bundle id> voiceMessageShortcut "ctrl+opt+v"`; unset = ⌃⌥V, empty = off.
    private func resolveVoiceShortcut() {
        if voiceHold.recording { voiceShortcutReleased() }   // changing it mid-hold sends what was said
        voiceHotKey = nil
        globeKey = nil
        globeRetry?.invalidate(); globeRetry = nil
        voiceShortcut = nil
        var problem: String?
        if let shortcut = AppModel.storedShortcut(Prefs.voiceMessageShortcut, default: .defaultVoiceMessage) {
            let others = [app.callShortcut, muteShortcut, pauseShortcut, screenShortcut, listenShortcut].compactMap { $0 }
            if others.contains(shortcut) {
                problem = "Voice message shortcut \(shortcut.display) is already another Speakeasy shortcut"
            } else if shortcut.isGlobe {
                // Globe isn't a hot key: watch modifier changes (needs Input Monitoring) instead.
                globeKey = GlobeKeyMonitor(onPress: { [weak self] in self?.voiceShortcutPressed() },
                                           onRelease: { [weak self] in self?.voiceShortcutReleased() },
                                           onChord: { [weak self] in self?.voiceShortcutChorded() })
                voiceShortcut = shortcut
                problem = globeProblem()
                if !GlobeKeyMonitor.allowed { GlobeKeyMonitor.requestAccess() }
                if problem != nil {   // re-check until Input Monitoring is on and macOS lets go of Globe
                    globeRetry = Timer.scheduledTimer(withTimeInterval: 3, repeats: true) { [weak self] _ in
                        DispatchQueue.main.async { self?.recheckGlobe() }
                    }
                }
            } else if GlobalHotKey.collidesWithSystemShortcut(keyCode: shortcut.keyCode, modifiers: shortcut.modifiers) {
                problem = "Voice message shortcut \(shortcut.display) is used by a macOS system shortcut"
            } else {
                do {
                    voiceHotKey = try GlobalHotKey(keyCode: shortcut.keyCode, modifiers: shortcut.modifiers,
                                                   display: shortcut.display,
                                                   onRelease: { [weak self] in self?.voiceShortcutReleased() }) { [weak self] in
                        self?.voiceShortcutPressed()
                    }
                    voiceShortcut = shortcut
                } catch {
                    problem = error.localizedDescription
                }
            }
        }
        app.voiceMessageShortcutProblem = problem
        updateMenu()
    }

    private func voiceShortcutPressed() {
        let composer = MacHomeComposerModel.shared
        let blocker = HoldToRecordBlocker.check(
            paired: app.isPaired,
            voiceMessages: MacNowPresentation.shared.enabled && composer.voiceNotesSupported,
            onCall: active || native.model.state.connection.isOpen,
            busy: composer.recording || composer.sending)
        switch voiceHold.press(blocker: blocker) {
        case .start:
            composer.voiceNoteDelivered = { [weak self] delivered in self?.voiceShortcutDelivered(delivered) }
            voicePill.model.pressed()
            composer.startVoiceMessage { [weak self] started in
                guard let self else { return }
                guard started else {
                    // No mic (permission, or it failed), or you let go before macOS answered the prompt.
                    if self.voiceHold.recording {
                        self.voiceHold.reset(); NSSound.beep()
                        self.voicePill.model.finish(.noMic)
                    } else {
                        self.voicePill.model.cancel()
                    }
                    self.setBadge(self.badgeOn)
                    return
                }
                guard self.voiceHold.recording else { return }   // let go while the mic was coming on
                self.voicePill.model.started()
                NSSound(named: "Tink")?.play()
            }
            setBadge(badgeOn)
        case .send, .discard:   // the release got lost; this press ends it
            voiceShortcutFinished(send: true)
        case .ignore(let reason):
            if let reason {
                NSLog("speakeasy voice message shortcut: %@", reason.text)
                // Globe also types fn combinations and opens emoji/dictation: a refused Globe press stays quiet.
                if voiceShortcut?.isGlobe != true { NSSound.beep(); voicePill.model.finish(.blocked(reason)) }
            }
        }
    }

    private func voiceShortcutReleased() {
        switch voiceHold.release() {
        case .send: voiceShortcutFinished(send: true)
        case .discard: voiceShortcutFinished(send: false)
        case .start, .ignore: break
        }
    }

    /// Globe was held for a key combination (fn-arrow, Globe-E…): drop the recording quietly.
    private func voiceShortcutChorded() {
        guard voiceHold.recording else { return }
        voiceHold.reset()
        MacHomeComposerModel.shared.cancelRecording()
        voicePill.model.cancel()
        setBadge(badgeOn)
    }

    /// Why Globe can't work yet, in one line (nil = ready).
    private func globeProblem() -> String? {
        if !GlobeKeyMonitor.allowed {
            return "To use the Globe key, turn on Speakeasy in System Settings › Privacy & Security › Input Monitoring."
        }
        return GlobeKeySystemUse.note
    }

    private func recheckGlobe() {
        guard let globeKey else { globeRetry?.invalidate(); globeRetry = nil; return }
        globeKey.retryTap()
        let problem = globeProblem()
        if app.voiceMessageShortcutProblem != problem { app.voiceMessageShortcutProblem = problem }
        if problem == nil { globeRetry?.invalidate(); globeRetry = nil }
    }

    private func voiceShortcutFinished(send: Bool) {
        let composer = MacHomeComposerModel.shared
        setBadge(badgeOn)
        guard composer.recordingSince != nil else {
            composer.cancelRecording()   // still waiting on the mic prompt: nothing was recorded
            voicePill.model.cancel()
            return
        }
        if send {
            voiceSentByShortcut = true
            composer.finishRecording()
            if composer.sending {   // on its way to Home
                NSSound(named: "Pop")?.play()
                voicePill.model.sending()
            } else {                // nothing heard / not sent
                voiceSentByShortcut = false; NSSound.beep()
                voicePill.model.finish(.nothingHeard)
            }
        } else {
            composer.cancelRecording()   // a tap, not a message
            if voiceShortcut?.isGlobe != true {   // a Globe tap is usually meant for macOS
                NSSound.beep()
                voicePill.model.finish(.tooShort)
            } else {
                voicePill.model.cancel()
            }
        }
    }

    /// The shortcut's message didn't reach Hermes: the error sound (Home says why and offers Retry).
    private func voiceShortcutDelivered(_ delivered: Bool) {
        guard voiceSentByShortcut else { return }
        voiceSentByShortcut = false
        voicePill.model.delivered(delivered)
        if !delivered { NSSound(named: "Basso")?.play() }
    }

    /// Shortcut labels the tour mentions (only the ones that are set).
    private func tourShortcuts() -> [String: String] {
        var out = ["call": app.callShortcut.display]
        if let muteShortcut { out["mute"] = muteShortcut.display }
        if let pauseShortcut, native.supportsPause { out["pause"] = pauseShortcut.display }
        return out
    }

    private func endConversation() {
        guard active else { return }
        native.end()
    }

    private func configureClient() {
        native.onPauseChanged = { [weak self] paused in
            guard let self else { return }
            if paused { self.unregisterMuteHotKey() } else { self.registerMuteHotKey() }
            self.updateMenu()
        }
        native.model.onStart = { [weak self] in self?.startConversation() }
        // A failed call's Sign in to ChatGPT / Choose another voice: Settings › Voice (with the sheet).
        native.onAccountFix = { [weak self] fix in
            guard let app = self?.app else { return }
            app.showSettings(.voice)
            if fix == .signInCodex { app.showingCodexLogin = true }
        }
        native.model.onTogglePause = { [weak self] in self?.togglePause() }
        native.model.onSkipTour = { [weak self] in self?.native.skipTour() }
        native.onTourStarted = { UserDefaults.standard.set(false, forKey: Prefs.tourPending) }
        native.onPausedTaskSettled = { [weak self] notice in
            guard let self else { return }
            if let idle = self.idle { idle.pausedNotice(notice) } else { self.setBadge(true) }
        }
        native.onClosed = { [weak self] in
            guard let self else { return }
            self.active = false
            self.unregisterMuteHotKey()
            self.pauseHotKey = nil
            self.screenHotKey = nil
            self.updateMenu()
            let state = self.native.model.state
            // A delegated run whose first work update never arrived is still in flight.
            self.idle?.callEnded(lastWork: state.workInfo ?? state.runID.map { WorkInfo(runID: $0, status: "running") })
            self.room.callEnded()   // listening mode only exists during a call
            self.refreshListening()
            if self.quitPending { NSApp.terminate(nil) }
        }
    }

    // MARK: Hotkeys

    private func registerCallHotKey(_ shortcut: KeyShortcut) {
        hotKey = nil
        do {
            hotKey = try GlobalHotKey(keyCode: shortcut.keyCode, modifiers: shortcut.modifiers, display: shortcut.display) { [weak self] in
                self?.hotkeyPressed()
            }
            app.callShortcutProblem = nil
        } catch {
            app.callShortcutProblem = error.localizedDescription
        }
        native.setCallShortcutHint(shortcut.spoken)
        updateMenu()
    }

    /// `defaults write <bundle id> muteShortcut "ctrl+opt+m"` (empty disables).
    private func resolveMuteShortcut() {
        let raw = UserDefaults.standard.string(forKey: Prefs.muteShortcut)
        if raw?.trimmingCharacters(in: .whitespaces).isEmpty == true {
            muteShortcut = nil; muteShortcutProblem = "Mute shortcut disabled"
        } else {
            switch raw.map({ KeyShortcut.parse($0, reserved: app.callShortcut) }) ?? .success(.defaultMute) {
            case .failure(let error):
                muteShortcut = nil; muteShortcutProblem = "Mute shortcut '\(raw ?? "")' rejected: \(error)"
            case .success(let shortcut):
                if GlobalHotKey.collidesWithSystemShortcut(keyCode: shortcut.keyCode, modifiers: shortcut.modifiers) {
                    muteShortcut = nil; muteShortcutProblem = "Mute shortcut \(shortcut.display) is used by a macOS system shortcut"
                } else {
                    muteShortcut = shortcut; muteShortcutProblem = nil
                }
            }
        }
        app.muteShortcutProblem = muteShortcutProblem
        native.model.muteShortcutHint = muteShortcut.map { "\($0.display): tap to mute/unmute, hold to talk" } ?? ""
    }

    /// `defaults write <bundle id> pauseShortcut "ctrl+opt+p"` (empty disables).
    private func resolvePauseShortcut() {
        let raw = UserDefaults.standard.string(forKey: Prefs.pauseShortcut)
        if raw?.trimmingCharacters(in: .whitespaces).isEmpty == true {
            pauseShortcut = nil; pauseShortcutProblem = "Pause shortcut disabled"
        } else {
            switch raw.map({ KeyShortcut.parse($0, reserved: app.callShortcut) }) ?? .success(.defaultPause) {
            case .failure(let error):
                pauseShortcut = nil; pauseShortcutProblem = "Pause shortcut '\(raw ?? "")' rejected: \(error)"
            case .success(let shortcut):
                if shortcut == muteShortcut {
                    pauseShortcut = nil; pauseShortcutProblem = "Pause shortcut \(shortcut.display) is the mute shortcut"
                } else if GlobalHotKey.collidesWithSystemShortcut(keyCode: shortcut.keyCode, modifiers: shortcut.modifiers) {
                    pauseShortcut = nil; pauseShortcutProblem = "Pause shortcut \(shortcut.display) is used by a macOS system shortcut"
                } else {
                    pauseShortcut = shortcut; pauseShortcutProblem = nil
                }
            }
        }
        app.pauseShortcutProblem = pauseShortcutProblem
        native.model.pauseShortcutHint = pauseShortcut.map { "\($0.display): pause or resume the call" } ?? ""
    }

    /// `defaults write <bundle id> screenShortcut "ctrl+opt+s"` (empty disables).
    private func resolveScreenShortcut() {
        let raw = UserDefaults.standard.string(forKey: Prefs.screenShortcut)
        if raw?.trimmingCharacters(in: .whitespaces).isEmpty == true {
            screenShortcut = nil; screenShortcutProblem = "Screen shortcut disabled"
        } else {
            switch raw.map({ KeyShortcut.parse($0, reserved: app.callShortcut) }) ?? .success(.defaultScreen) {
            case .failure(let error):
                screenShortcut = nil; screenShortcutProblem = "Screen shortcut '\(raw ?? "")' rejected: \(error)"
            case .success(let shortcut):
                if shortcut == muteShortcut || shortcut == pauseShortcut {
                    screenShortcut = nil
                    screenShortcutProblem = "Screen shortcut \(shortcut.display) is the \(shortcut == muteShortcut ? "mute" : "pause") shortcut"
                } else if GlobalHotKey.collidesWithSystemShortcut(keyCode: shortcut.keyCode, modifiers: shortcut.modifiers) {
                    screenShortcut = nil; screenShortcutProblem = "Screen shortcut \(shortcut.display) is used by a macOS system shortcut"
                } else {
                    screenShortcut = shortcut; screenShortcutProblem = nil
                }
            }
        }
        app.screenShortcutProblem = screenShortcutProblem
        native.model.screenShortcutHint = screenShortcut.map { "\($0.display): share your screen or stop" } ?? ""
    }

    /// The screen shortcut is held only while it can do something: a call is open, not paused, and
    /// can share its screen. Otherwise the key combination stays free for other apps.
    private func syncScreenHotKey() {
        let wanted = active && !native.isPaused && native.model.screenState != .unavailable
        guard wanted, let shortcut = screenShortcut else { screenHotKey = nil; return }
        guard screenHotKey == nil else { return }
        do {
            screenHotKey = try GlobalHotKey(keyCode: shortcut.keyCode, modifiers: shortcut.modifiers,
                                            display: shortcut.display, exclusive: true,
                                            callback: { [weak self] in self?.toggleScreen() })
        } catch {
            screenShortcutProblem = error.localizedDescription
        }
    }

    /// The shortcut or menu item. Without Screen Recording the panel shows the Set up line, so a
    /// hidden panel comes back to show it.
    private func toggleScreen() {
        guard active, !native.isPaused else { return }
        if native.model.screenState == .needsPermission && !native.panelVisible { native.showPanel() }
        native.toggleScreen()
        updateMenu()
    }

    @objc private func toggleScreenFromMenu() { toggleScreen() }

    private func registerPauseHotKey() {
        guard pauseHotKey == nil, native.supportsPause, let shortcut = pauseShortcut else { return }
        do {
            pauseHotKey = try GlobalHotKey(keyCode: shortcut.keyCode, modifiers: shortcut.modifiers,
                                           display: shortcut.display, exclusive: true,
                                           callback: { [weak self] in self?.togglePause() })
        } catch {
            pauseShortcutProblem = error.localizedDescription
        }
    }

    /// Pause / Resume (panel, menu, shortcut, the paused-task notice). While listening mode holds a
    /// paused call, Resume turns listening off into that conversation, with what was heard.
    private func togglePause() {
        guard active else { return }
        if native.isPaused && room.canAsk { startConversation(); return }
        native.togglePause()
        updateMenu()
    }

    @objc private func togglePauseFromMenu() { togglePause() }

    private func registerMuteHotKey() {
        guard muteHotKey == nil, let shortcut = muteShortcut else { return }
        muteGesture.cancel()
        do {
            muteHotKey = try GlobalHotKey(keyCode: shortcut.keyCode, modifiers: shortcut.modifiers,
                                          display: shortcut.display, exclusive: true,
                                          onRelease: { [weak self] in self?.muteKeyUp() },
                                          callback: { [weak self] in self?.muteKeyDown() })
        } catch {
            muteShortcutProblem = error.localizedDescription
        }
    }

    private func unregisterMuteHotKey() {
        muteHotKey = nil
        muteGesture.cancel()
    }

    private func muteKeyDown() {
        guard active, native.micControllable,
              let next = muteGesture.press(current: native.micMuted ? .muted : .live, now: Date()) else { return }
        native.setMicMuted(next == .muted)
        updateMenu()
    }

    private func muteKeyUp() {
        guard let restore = muteGesture.release(now: Date()) else { return }
        guard active, native.micControllable else { return }
        native.setMicMuted(restore == .muted)
        updateMenu()
    }

    @objc private func toggleMuteFromMenu() {
        guard active, native.micControllable else { return }
        native.setMicMuted(!native.micMuted)
        updateMenu()
    }

    // MARK: Previews (offline; no network)

    #if DEBUG
    private func runPreview(_ args: [String], index: Int) {
        let name = index + 1 < args.count ? args[index + 1] : "listening"
        guard let fixture = PreviewFixtures.state(name) else {
            print("unknown --ui-preview state '\(name)'; expected one of: \(PreviewFixtures.names.joined(separator: ", "))")
            exit(2)
        }
        let preview = NativeVoiceClient(config: app.config)
        native = preview
        if name == "image" { preview.model.loadProductImage = { _, _ in PreviewFixtures.sampleImage() } }
        if name == "looking" { preview.model.loadLiveImage = { _ in PreviewFixtures.sampleDesign(variant: 1) } }
        if name == "design-review" { preview.model.loadProductImage = { _, n in PreviewFixtures.sampleDesign(variant: n - 1) } }
        if !PreviewFixtures.showJobFixture(name, on: preview) {
            preview.showPreview(fixture.0, workExpanded: fixture.workExpanded, captionExpanded: name == "text-reply")
        }
        print("ui-preview \(name) window=\(preview.panel.windowNumber)")
        if let appearance = args.firstIndex(of: "--appearance").flatMap({ $0 + 1 < args.count ? args[$0 + 1] : nil }) {
            NSApp.appearance = NSAppearance(named: appearance == "light" ? .aqua : .darkAqua)
        }
        if let snap = args.firstIndex(of: "--snapshot"), snap + 1 < args.count {
            let url = URL(fileURLWithPath: args[snap + 1])
            // A slow or busy machine can still be mid-transition at 1.5 s: `--snapshot-delay <s>` waits longer.
            let delay = args.firstIndex(of: "--snapshot-delay").flatMap { $0 + 1 < args.count ? Double(args[$0 + 1]) : nil } ?? 1.5
            DispatchQueue.main.asyncAfter(deadline: .now() + delay) {
                do { try preview.panel.snapshot(to: url); print("snapshot \(url.path)"); exit(0) }
                catch { print("snapshot failed: \(error)"); exit(1) }
            }
        }
    }
    #endif
}

/// What the menu bar follows of the call's screen sharing.
private struct ScreenMenuState: Equatable {
    var button: ScreenButton
    var paused: Bool
}

extension PairingLink.ParseError {
    var userMessage: String {
        switch self {
        case .notSpeakeasy, .notPairing: return "This isn't a Speakeasy pairing link."
        case .missingServer: return "The link doesn't say which server to connect to."
        case .untrustedServer: return "The link points to a server Speakeasy won't trust. Use this Mac (127.0.0.1) or an https Tailscale address."
        case .invalidCode: return "That link's code is broken (it should have 6 digits). Ask your Hermes for a new one."
        }
    }
}

extension KeyShortcut {
    /// "Control–Option–Space" for the idle panel hint.
    var spoken: String {
        var parts: [String] = []
        if modifiers & Self.control != 0 { parts.append("Control") }
        if modifiers & Self.option != 0 { parts.append("Option") }
        if modifiers & Self.shift != 0 { parts.append("Shift") }
        if modifiers & Self.command != 0 { parts.append("Command") }
        return (parts + [keyName]).joined(separator: "–")
    }
}
