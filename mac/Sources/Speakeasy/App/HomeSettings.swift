import AppKit
import SpeakeasyCore
import SwiftUI

/// Fallback copy for older servers that don't send an explainer.
let homeExplainerFallback = "Home control lets your voice run your Home Assistant devices directly, in about a second. Say \"lights off in the kitchen and the den to 70\" and it's done before you finish your sentence. It only uses the devices you tick below. Anything with a time, a condition, or a device it isn't sure about still goes to your agent as a normal task."

/// The device list shared by the setup step and Settings: every device Home Assistant offers,
/// grouped by kind, each with a checkbox. `selection` is the set of entity ids ticked.
struct HomeDevicePicker: View {
    let info: HomeControlInfo
    @Binding var selection: Set<String>
    @State private var filter = ""
    @State private var expanded: Set<String> = []

    private func matches(_ d: HomeControlInfo.Device) -> Bool {
        let q = filter.trimmingCharacters(in: .whitespaces).lowercased()
        return q.isEmpty || d.name.lowercased().contains(q) || d.entityID.contains(q)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack {
                TextField("Filter devices", text: $filter).textFieldStyle(.roundedBorder)
                Text("\(selection.count) of \(info.devices.count) on").font(.caption).foregroundStyle(.secondary)
                    .monospacedDigit()
            }
            List {
                ForEach(info.groups, id: \.kind) { group in
                    let shown = group.devices.filter(matches)
                    if !shown.isEmpty {
                        let ids = Set(group.devices.map(\.entityID))
                        let on = ids.intersection(selection).count
                        DisclosureGroup(isExpanded: Binding(
                            get: { expanded.contains(group.kind) || !filter.isEmpty },
                            set: { if $0 { expanded.insert(group.kind) } else { expanded.remove(group.kind) } })) {
                            ForEach(shown) { device in
                                Toggle(isOn: Binding(
                                    get: { selection.contains(device.entityID) },
                                    set: { if $0 { selection.insert(device.entityID) } else { selection.remove(device.entityID) } })) {
                                    HStack {
                                        Text(device.name).lineLimit(1)
                                        Spacer()
                                        Text(device.state.replacingOccurrences(of: "_", with: " "))
                                            .font(.caption).foregroundStyle(.secondary)
                                    }
                                }
                                .toggleStyle(.checkbox)
                                .help(device.entityID)
                            }
                        } label: {
                            HStack {
                                Text(group.devices.first?.kindLabel ?? group.kind).fontWeight(.medium)
                                Spacer()
                                Text("\(on)/\(group.devices.count)").font(.caption).foregroundStyle(.secondary).monospacedDigit()
                                Button(on == group.devices.count ? "None" : "All") {
                                    if on == group.devices.count { selection.subtract(ids) } else { selection.formUnion(ids) }
                                }
                                .buttonStyle(.borderless).font(.caption)
                                .accessibilityLabel(on == group.devices.count ? "Untick all \(group.devices.first?.kindLabel ?? "")"
                                                                              : "Tick all \(group.devices.first?.kindLabel ?? "")")
                            }
                        }
                    }
                }
            }
            .listStyle(.bordered(alternatesRowBackgrounds: false))
            if info.devices.contains(where: { $0.kind == "lock" }) {
                Text("Locks are always confirmed out loud before anything happens.")
                    .font(.caption).foregroundStyle(.secondary)
            }
        }
    }
}

/// SPK-738: the engineer-only lines (env vars, config paths, `hermes …` commands), closed by
/// default. A real DisclosureGroup, so Tab reaches it and Space opens it.
struct TechnicalDetails: View {
    let lines: [String]
    @State private var open: Bool

    init(lines: [String], open: Bool = false) {
        self.lines = lines
        _open = State(initialValue: open)
    }

    var body: some View {
        DisclosureGroup(SettingsWords.technicalDetails, isExpanded: $open) {
            VStack(alignment: .leading, spacing: 4) {
                ForEach(lines, id: \.self) { line in
                    Text(line).font(.caption.monospaced()).foregroundStyle(.secondary)
                        .textSelection(.enabled).fixedSize(horizontal: false, vertical: true)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.top, 2)
        }
        .font(.caption).foregroundStyle(.secondary)
        .accessibilityIdentifier("settings.technicalDetails")
    }
}

/// Smart Home when Hermes has no Home Assistant: plain words, the env-var detail tucked away.
struct HomeUnavailable: View {
    let reason: String
    var detailsOpen = false

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            Label(SettingsWords.homeReason(reason), systemImage: "lightbulb.slash")
                .foregroundStyle(.secondary)
            Text(SettingsWords.homeSetUp)
                .font(.caption).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
            TechnicalDetails(lines: [SettingsWords.homeTechnical]
                             + [SettingsWords.homeReasonTechnical(reason)].compactMap { $0 },
                             open: detailsOpen)
        }
    }
}

/// Settings › Smart Home (Home Assistant). Not Speakeasy's Home screen.
struct HomeSettings: View {
    @EnvironmentObject var app: AppModel
    @State private var selection: Set<String> = []
    @State private var loaded = false
    @State private var saving = false
    @State private var saved = false

    private var info: HomeControlInfo? { app.home }
    private var dirty: Bool { loaded && info.map { Set($0.includedIDs) != selection } == true }

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text(info?.explainer.isEmpty == false ? info!.explainer : homeExplainerFallback)
                .font(.callout).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
            if let info {
                if info.available {
                    Toggle("Use home control on calls", isOn: Binding(
                        get: { info.enabled },
                        set: { v in Task { saving = true; await app.setHome(enabled: v); saving = false; sync() } }))
                    .disabled(saving)
                    HomeDevicePicker(info: info, selection: $selection)
                        .disabled(!info.enabled)
                        .opacity(info.enabled ? 1 : 0.5)
                } else {
                    HomeUnavailable(reason: info.reason)
                    Spacer()
                }
            } else if let error = app.homeError {
                Label("Couldn't load home control: \(error)", systemImage: "exclamationmark.triangle").foregroundStyle(.orange)
                Spacer()
            } else {
                ProgressView("Looking for Home Assistant…").frame(maxWidth: .infinity, maxHeight: .infinity)
            }
            HStack {
                if let error = app.homeError, info != nil { Text(error).font(.caption).foregroundStyle(.orange).lineLimit(2) }
                else if saved && !dirty { Text("Saved").font(.caption).foregroundStyle(.secondary) }
                Spacer()
                Button("Refresh") { Task { await app.refreshHome(); sync() } }.disabled(saving)
                Button("Revert") { sync() }.disabled(!dirty || saving)
                Button("Save") {
                    Task {
                        saving = true
                        saved = await app.setHome(entities: Array(selection))
                        saving = false
                        sync()
                    }
                }
                .keyboardShortcut("s", modifiers: .command)
                .disabled(!dirty || saving || info?.enabled != true)
            }
        }
        .padding(20)
        .task { await app.refreshHome(); sync() }
    }

    private func sync() {
        if let info { selection = Set(info.includedIDs); loaded = true }
    }
}

/// Setup step, shown only when Hermes already has Home Assistant.
struct HomeStepContent: View {
    @EnvironmentObject var app: AppModel
    @Binding var selection: Set<String>
    let info: HomeControlInfo

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(info.explainer.isEmpty ? homeExplainerFallback : info.explainer)
                .font(.callout).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
            Text("We found your Home Assistant. These are the devices it would use; untick anything you'd rather it didn't touch.")
                .font(.callout).fixedSize(horizontal: false, vertical: true)
            HomeDevicePicker(info: info, selection: $selection)
        }
    }
}


// MARK: Home smoke (development only)

#if DEBUG
/// `--home-smoke <dir>`: snapshots the Home tab and the setup step with a sample device list
/// (no server or Home Assistant is contacted). Run on a development machine, never a user's.
@MainActor
enum HomeSmoke {
    static let sample = HomeControlInfo(
        enabled: true, configured: true, available: true, reason: "",
        devices: [
            .init(entityID: "light.kitchen", name: "Ceiling Lights", kind: "light", state: "on", included: true),
            .init(entityID: "light.pendants", name: "Pendant Lights", kind: "light", state: "off", included: true),
            .init(entityID: "light.bed_left", name: "Reading lamp", kind: "light", state: "on", included: true),
            .init(entityID: "light.office", name: "Study Lights", kind: "light", state: "off", included: false),
            .init(entityID: "climate.den", name: "Den", kind: "climate", state: "cool", included: true),
            .init(entityID: "climate.bedroom", name: "Bedroom", kind: "climate", state: "cool", included: true),
            .init(entityID: "fan.bedroom", name: "Bedroom Fan", kind: "fan", state: "off", included: true),
            .init(entityID: "switch.kettle", name: "Kettle", kind: "switch", state: "off", included: false),
            .init(entityID: "cover.blinds", name: "Living Room Blinds", kind: "cover", state: "open", included: false),
            .init(entityID: "lock.front", name: "Front Door", kind: "lock", state: "locked", included: false),
        ],
        explainer: homeExplainerFallback, unit: "C")

    static func run(app: AppModel, dir: String) {
        try? FileManager.default.createDirectory(atPath: dir, withIntermediateDirectories: true)
        app.home = sample
        func window<V: View>(_ view: V, _ size: NSSize, _ title: String) -> NSWindow {
            let w = NSWindow(contentViewController: NSHostingController(rootView: view.environmentObject(app)))
            w.title = title; w.setContentSize(size); w.makeKeyAndOrderFront(nil)
            return w
        }
        let settings = window(HomeSettingsPreview().frame(width: 560, height: 470), NSSize(width: 560, height: 470), "Home")
        let step = window(HomeStepPreview().padding(24).frame(width: 520, height: 460), NSSize(width: 520, height: 460), "Setup")
        // SPK-738: Hermes without Home Assistant, as an older plugin words it (env var in the reason).
        let oldReason = "Hermes doesn't have Home Assistant set up (HASS_TOKEN)."
        func unavailable(_ open: Bool) -> some View {
            VStack(alignment: .leading, spacing: 10) {
                Text(homeExplainerFallback).font(.callout).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
                HomeUnavailable(reason: oldReason, detailsOpen: open)
                Spacer()
            }.padding(20).frame(width: 560, height: 470).background(Color(nsColor: .windowBackgroundColor))
        }
        let missing = window(unavailable(false), NSSize(width: 560, height: 470), "Smart Home")
        let missingOpen = window(unavailable(true), NSSize(width: 560, height: 470), "Smart Home")
        let routing = window(Form {
            Section("Task routing") {
                Text(routingExplainerFallback).font(.callout).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
                Text(SettingsWords.routingSaved).font(.caption).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
                TechnicalDetails(lines: [SettingsWords.routingTechnical], open: true)
            }
            Section { TechnicalDetails(lines: [SettingsWords.unpairTechnical]) }
        }.formStyle(.grouped).frame(width: 560, height: 360), NSSize(width: 560, height: 360), "Behavior")
        // The real toolbar tabs, every tab shown: none may fall into the overflow chevron.
        let tabs = NSTabViewController()
        tabs.tabStyle = .toolbar
        for tab in SettingsPages.tabs(approvals: true) {
            let host = NSHostingController(rootView: Color.clear)
            host.preferredContentSize = SettingsPages.size
            let item = NSTabViewItem(viewController: host)
            item.label = SettingsPages.title(tab)
            item.image = NSImage(systemSymbolName: SettingsPages.symbol(tab), accessibilityDescription: item.label)
            tabs.addTabViewItem(item)
        }
        let bar = NSWindow(contentViewController: tabs)
        bar.styleMask = [.titled, .closable]
        bar.toolbarStyle = .preference
        bar.setContentSize(SettingsPages.size)
        bar.makeKeyAndOrderFront(nil)
        Task { @MainActor in
            try? await Task.sleep(nanoseconds: 1_500_000_000)
            let all = bar.toolbar?.items.count ?? 0, visible = bar.toolbar?.visibleItems?.count ?? 0
            print("settings toolbar: \(visible) of \(all) tabs visible at width \(Int(bar.frame.width)) "
                  + "(\(SettingsPages.tabs(approvals: true).map(SettingsPages.title).joined(separator: ", ")))")
            for (w, name) in [(settings, "home-settings"), (step, "home-setup"), (missing, "home-settings-missing"),
                              (missingOpen, "home-settings-missing-details"), (routing, "routing-details")] {
                guard let view = w.contentView, let rep = view.bitmapImageRepForCachingDisplay(in: view.bounds) else { continue }
                view.cacheDisplay(in: view.bounds, to: rep)
                try? rep.representation(using: .png, properties: [:])?.write(to: URL(fileURLWithPath: "\(dir)/\(name).png"))
                print("snapshot \(dir)/\(name).png")
            }
            exit(0)
        }
    }
}
#endif

#if DEBUG
/// The Settings tab body without its network loading, for the smoke snapshot.
private struct HomeSettingsPreview: View {
    @EnvironmentObject var app: AppModel
    @State private var selection: Set<String> = Set(HomeSmoke.sample.includedIDs)
    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text(homeExplainerFallback).font(.callout).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
            Toggle("Use home control on calls", isOn: .constant(true))
            HomeDevicePicker(info: HomeSmoke.sample, selection: $selection)
            HStack { Spacer(); Button("Refresh") {}; Button("Revert") {}.disabled(true); Button("Save") {}.disabled(true) }
        }
        .padding(20)
    }
}
#endif

#if DEBUG
private struct HomeStepPreview: View {
    @State private var selection: Set<String> = Set(HomeSmoke.sample.includedIDs)
    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text("Home control").font(.title2.bold())
            Text("Control your home by voice, instantly.").foregroundStyle(.secondary)
            HomeStepContent(selection: $selection, info: HomeSmoke.sample).frame(maxHeight: .infinity)
            HStack { Button("Back") {}; Spacer(); Button("Not now") {}; Button("Turn on") {}.keyboardShortcut(.defaultAction) }
            Text("You can change this any time in Settings › \(SettingsWords.smartHomeTab).").font(.caption).foregroundStyle(.secondary)
        }
    }
}
#endif
