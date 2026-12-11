import AppKit
import SwiftUI
import SpeakeasyCore
import SpeakeasyClient

// Geo (11-30): "threads don't seem to have file uploads or image uploads". A thread's composer (and
// New chat's) now takes pictures and documents like Home's: the + button, a drop, or ⌘V. Each pick is
// uploaded at once (the server stages it) and its id rides on the message.

@MainActor
final class AttachmentTray: ObservableObject {
    struct Pick: Identifiable, Equatable {
        let id = UUID()
        let url: URL
        var serverID: String?
        var progress: Double = 0
        var failure: String?
        var thumbnail: NSImage?
        static func == (a: Pick, b: Pick) -> Bool {
            a.id == b.id && a.serverID == b.serverID && a.progress == b.progress && a.failure == b.failure
        }
    }
    @Published private(set) var picks: [Pick] = []
    @Published var notice: String?
    var api: () -> ServerClient? = { nil }

    var isEmpty: Bool { picks.isEmpty }
    /// Every pick is uploaded (nothing still going or failed).
    var ready: Bool { picks.allSatisfy { $0.serverID != nil && $0.failure == nil } }
    var serverIDs: [String] { picks.compactMap(\.serverID) }

    func choose() {
        let panel = NSOpenPanel()
        panel.allowsMultipleSelection = true
        panel.canChooseDirectories = false
        panel.allowedContentTypes = [.image, .pdf, .plainText, .json]
        panel.message = "Add a picture or document."
        panel.begin { [weak self] result in
            guard result == .OK else { return }
            Task { @MainActor in self?.add(panel.urls) }
        }
    }

    func add(_ urls: [URL]) {
        for url in urls {
            guard picks.count < AttachmentPolicy.maxAttachments else {
                notice = "You can attach up to three items."; break
            }
            var pick = Pick(url: url)
            pick.thumbnail = NSImage(contentsOf: url)
            picks.append(pick)
            retry(pick.id)
        }
    }

    func remove(_ id: UUID) {
        guard let pick = picks.first(where: { $0.id == id }) else { return }
        picks.removeAll { $0.id == id }
        if let serverID = pick.serverID, let api = api() {
            Task { try? await api.removeStagedAttachment(id: serverID) }
        }
    }

    /// After a send took them: the server owns the staged files now.
    func clear() { picks.removeAll(); notice = nil }

    private var uploads: [UUID: Task<Void, Never>] = [:]
    func discardForPairingChange() {
        for task in uploads.values { task.cancel() }
        uploads.removeAll()
        clear()
    }

    #if DEBUG
    /// Screenshots: a pick shown as uploaded, with nothing sent anywhere.
    func demoAdd(_ url: URL) {
        var pick = Pick(url: url); pick.thumbnail = NSImage(contentsOf: url); pick.serverID = "demo"; pick.progress = 1
        picks.append(pick)
    }
    #endif

    func retry(_ id: UUID) {
        guard let index = picks.firstIndex(where: { $0.id == id }), picks[index].serverID == nil else { return }
        picks[index].failure = nil; picks[index].progress = 0
        let url = picks[index].url
        uploads[id] = Task { [weak self] in
            guard let self else { return }
            defer { self.uploads[id] = nil }
            do {
                let encoded = try await Task.detached(priority: .utility) { try AttachmentEncoder.encode(fileAt: url) }.value
                try Task.checkCancellation()
                guard let api = self.api() else { throw URLError(.notConnectedToInternet) }
                let staged = try await api.stageAttachment(encoded, as: encoded.kind == .image ? .picture : .file) { [weak self] value in
                    Task { @MainActor in
                        guard let self, let i = self.picks.firstIndex(where: { $0.id == id }) else { return }
                        self.picks[i].progress = value
                    }
                }
                guard !Task.isCancelled else { return }
                guard let i = self.picks.firstIndex(where: { $0.id == id }) else {
                    try? await api.removeStagedAttachment(id: staged.id); return
                }
                self.picks[i].serverID = staged.id; self.picks[i].progress = 1
            } catch {
                if let i = self.picks.firstIndex(where: { $0.id == id }) { self.picks[i].failure = HistoryStore.message(error) }
            }
        }
    }
}

/// The picks above a composer: a thumbnail (or a document icon), the name, upload progress, ✕.
struct AttachmentTrayRow: View {
    @ObservedObject var tray: AttachmentTray
    var body: some View {
        if !tray.picks.isEmpty || tray.notice != nil {
            VStack(alignment: .leading, spacing: 6) {
                if let notice = tray.notice {
                    Text(notice).font(.system(size: 11)).foregroundStyle(.secondary)
                }
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 8) {
                        ForEach(tray.picks) { pick in chip(pick) }
                    }
                }
            }
            .padding(.horizontal, 6)
            .accessibilityIdentifier("composer-attachments")
        }
    }

    private func chip(_ pick: AttachmentTray.Pick) -> some View {
        HStack(spacing: 8) {
            Group {
                if let image = pick.thumbnail {
                    Image(nsImage: image).resizable().scaledToFill()
                } else {
                    Image(systemName: "doc").font(.system(size: 15)).foregroundStyle(.secondary)
                }
            }
            .frame(width: 36, height: 36).clipShape(RoundedRectangle(cornerRadius: 7, style: .continuous))
            VStack(alignment: .leading, spacing: 3) {
                Text(pick.url.lastPathComponent).font(.system(size: 11.5, weight: .medium)).lineLimit(1).truncationMode(.middle)
                if let failure = pick.failure {
                    HStack(spacing: 6) {
                        Text(failure).font(.system(size: 10.5)).foregroundStyle(Live.red).lineLimit(1)
                        Button("Retry") { tray.retry(pick.id) }.buttonStyle(.plain)
                            .font(.system(size: 10.5, weight: .semibold)).foregroundStyle(Live.brassText)
                    }
                } else if pick.serverID == nil {
                    ProgressView(value: pick.progress).frame(width: 110).controlSize(.small)
                        .accessibilityLabel("Uploading attachment")
                } else {
                    Text("Ready").font(.system(size: 10.5)).foregroundStyle(.secondary)
                }
            }
            .frame(maxWidth: 160, alignment: .leading)
            Button { tray.remove(pick.id) } label: {
                Image(systemName: "xmark").font(.system(size: 9.5, weight: .bold)).foregroundStyle(.secondary)
                    .frame(width: 18, height: 18).background(Circle().fill(Color.primary.opacity(0.07)))
            }
            .buttonStyle(.plain).help("Remove").accessibilityLabel("Remove " + pick.url.lastPathComponent)
        }
        .padding(6)
        .background(RoundedRectangle(cornerRadius: 10, style: .continuous).fill(HistoryLook.field))
        .overlay(RoundedRectangle(cornerRadius: 10, style: .continuous).strokeBorder(Live.hairline, lineWidth: 0.5))
    }
}
