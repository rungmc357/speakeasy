import AppKit
import SwiftUI
import UniformTypeIdentifiers

// Geo (11-30, on the Mac): "can't drag a screenshot into the text field on a thread or Home" and
// "a lot of latency when entering text". One AppKit text view for every Mac composer:
// - the text lives in the NSTextView while you type; SwiftUI only hears about it through a small
//   box (`ComposerText`), never through the page's big model, so a keystroke redraws the field, not
//   the whole thread or Home column;
// - a drag of a file, a picture or the screenshot thumbnail onto it attaches it (the stock field
//   swallowed the drop as text), and ⌘V of a copied screenshot or file attaches it too.

/// The words in one composer. Only the field and its own buttons observe it.
@MainActor
final class ComposerText: ObservableObject {
    @Published var text: String { didSet { if text != oldValue { changed(text) } } }
    /// Each change (saving the draft, the "/" list); never published to the page.
    var changed: (String) -> Void = { _ in }
    init(_ text: String = "") { self.text = text }
    var isBlank: Bool { text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty }
}

/// What a drop or a paste brings: files on disk (a screenshot's bytes are written to a temporary
/// PNG first, so every path ends as file URLs).
enum ComposerDrop {
    static let types: [NSPasteboard.PasteboardType] = [.fileURL, .png, .tiff,
        NSPasteboard.PasteboardType(UTType.jpeg.identifier), NSPasteboard.PasteboardType(UTType.heic.identifier)]
        + NSFilePromiseReceiver.readableDraggedTypes.map { NSPasteboard.PasteboardType($0) }

    /// Whether the pasteboard holds something to attach (not just words).
    static func offers(_ pb: NSPasteboard) -> Bool {
        if let urls = pb.readObjects(forClasses: [NSURL.self], options: [.urlReadingFileURLsOnly: true]) as? [URL], !urls.isEmpty { return true }
        if pb.canReadObject(forClasses: [NSFilePromiseReceiver.self], options: nil) { return true }
        return imageData(pb) != nil
    }

    /// The files on the pasteboard, waiting for promised ones (the screenshot thumbnail hands over a
    /// promise) to land. Calls back on the main actor with what it found (maybe none).
    static func files(from pb: NSPasteboard, _ done: @escaping @MainActor ([URL]) -> Void) {
        if let urls = pb.readObjects(forClasses: [NSURL.self], options: [.urlReadingFileURLsOnly: true]) as? [URL], !urls.isEmpty {
            Task { @MainActor in done(urls) }; return
        }
        if let promises = pb.readObjects(forClasses: [NSFilePromiseReceiver.self], options: nil) as? [NSFilePromiseReceiver],
           !promises.isEmpty {
            let dir = scratch()
            let queue = OperationQueue()
            var got: [URL] = []
            let group = DispatchGroup()
            for p in promises {
                group.enter()
                p.receivePromisedFiles(atDestination: dir, options: [:], operationQueue: queue) { url, error in
                    if error == nil { got.append(url) }
                    group.leave()
                }
            }
            group.notify(queue: .main) {
                if got.isEmpty, let data = imageData(pb), let url = write(data) { MainActor.assumeIsolated { done([url]) }; return }
                MainActor.assumeIsolated { done(got) }
            }
            return
        }
        if let data = imageData(pb), let url = write(data) { Task { @MainActor in done([url]) }; return }
        Task { @MainActor in done([]) }
    }

    /// A picture on the pasteboard, as PNG.
    static func imageData(_ pb: NSPasteboard) -> Data? {
        if let png = pb.data(forType: .png) { return png }
        for type in [NSPasteboard.PasteboardType(UTType.jpeg.identifier), NSPasteboard.PasteboardType(UTType.heic.identifier), .tiff] {
            if let data = pb.data(forType: type), let rep = NSBitmapImageRep(data: data),
               let png = rep.representation(using: .png, properties: [:]) { return png }
        }
        return nil
    }

    private static func scratch() -> URL {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("speakeasy-drops", isDirectory: true)
            .appendingPathComponent(UUID().uuidString, isDirectory: true)
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        return dir
    }

    static func write(_ png: Data) -> URL? {
        let f = DateFormatter(); f.dateFormat = "yyyy-MM-dd 'at' h.mm.ss a"
        let url = scratch().appendingPathComponent("Screenshot \(f.string(from: Date())).png")
        return (try? png.write(to: url)) != nil ? url : nil
    }
}

/// The composer's text field. Grows from one line to `maxLines`, then scrolls.
struct MacComposerField: NSViewRepresentable {
    @ObservedObject var text: ComposerText
    var placeholder: String
    var font: NSFont = .systemFont(ofSize: 13.5)
    var maxLines = 8
    var enabled = true
    /// Bumped to put the caret in the field.
    var focusToken = 0
    var identifier: String
    /// ↩ (⌥↩ and ⇧↩ add a line).
    var onSubmit: () -> Void
    /// Dropped or pasted files; nil = this composer takes no attachments (the drop is refused).
    var onFiles: (([URL]) -> Void)?
    /// ↑ ↓ tab esc while something (the "/" list) wants them: true = handled.
    var onKey: (ComposerKey) -> Bool = { _ in false }
    var onFocus: (Bool) -> Void = { _ in }

    enum ComposerKey { case up, down, tab, escape }

    func makeCoordinator() -> Coordinator { Coordinator(self) }

    /// One line up to `maxLines` tall: SwiftUI would otherwise stretch the scroll view to fill.
    func sizeThatFits(_ proposal: ProposedViewSize, nsView: ComposerScroll, context: Context) -> CGSize? {
        if let width = proposal.width, width.isFinite, let tv = nsView.textView, abs(tv.frame.width - width) > 0.5 {
            tv.frame.size.width = width
        }
        let height = nsView.intrinsicContentSize.height
        return CGSize(width: proposal.width ?? 200, height: height)
    }

    func makeNSView(context: Context) -> ComposerScroll {
        let scroll = ComposerScroll()
        let view = ComposerTextView(frame: .zero)
        view.coordinator = context.coordinator
        view.isRichText = false
        view.importsGraphics = false
        view.allowsUndo = true
        view.drawsBackground = false
        view.isAutomaticQuoteSubstitutionEnabled = false
        view.isAutomaticDashSubstitutionEnabled = false
        view.isAutomaticTextReplacementEnabled = false
        view.textContainerInset = .zero
        view.textContainer?.lineFragmentPadding = 0
        view.textContainer?.widthTracksTextView = true
        view.isHorizontallyResizable = false
        view.isVerticallyResizable = true
        view.autoresizingMask = [.width]
        view.delegate = context.coordinator
        view.registerForDraggedTypes(ComposerDrop.types)
        scroll.documentView = view
        scroll.drawsBackground = false
        scroll.hasVerticalScroller = false
        scroll.hasHorizontalScroller = false
        scroll.borderType = .noBorder
        scroll.textView = view
        context.coordinator.view = view
        apply(view, scroll: scroll, coordinator: context.coordinator)
        return scroll
    }

    func updateNSView(_ scroll: ComposerScroll, context: Context) {
        context.coordinator.parent = self
        guard let view = scroll.textView else { return }
        apply(view, scroll: scroll, coordinator: context.coordinator)
        if context.coordinator.focusToken != focusToken {
            context.coordinator.focusToken = focusToken
            DispatchQueue.main.async { view.window?.makeFirstResponder(view) }
        }
    }

    private func apply(_ view: ComposerTextView, scroll: ComposerScroll, coordinator: Coordinator) {
        if view.font != font { view.font = font }
        view.textColor = .labelColor
        view.insertionPointColor = .labelColor
        view.isEditable = enabled
        view.isSelectable = true
        view.placeholder = placeholder
        view.placeholderFont = font
        view.setAccessibilityIdentifier(identifier)
        view.setAccessibilityPlaceholderValue(placeholder)
        if view.string != text.text, !view.hasMarkedText() {
            view.string = text.text
            view.setSelectedRange(NSRange(location: (text.text as NSString).length, length: 0))
        }
        scroll.lineHeight = ceil(font.ascender - font.descender + font.leading)
        scroll.maxLines = maxLines
        scroll.invalidateIntrinsicContentSize()
        view.needsDisplay = true
    }

    @MainActor
    final class Coordinator: NSObject, NSTextViewDelegate {
        var parent: MacComposerField
        weak var view: ComposerTextView?
        var focusToken: Int
        init(_ parent: MacComposerField) { self.parent = parent; self.focusToken = parent.focusToken }

        func textDidChange(_ notification: Notification) {
            guard let view else { return }
            if parent.text.text != view.string { parent.text.text = view.string }
            (view.enclosingScrollView as? ComposerScroll)?.invalidateIntrinsicContentSize()
            view.needsDisplay = true
        }

        func textView(_ textView: NSTextView, doCommandBy selector: Selector) -> Bool {
            switch selector {
            case #selector(NSResponder.insertNewline(_:)):
                let flags = NSApp.currentEvent?.modifierFlags ?? []
                if flags.contains(.option) || flags.contains(.shift) {
                    textView.insertNewlineIgnoringFieldEditor(nil); return true
                }
                parent.onSubmit(); return true
            case #selector(NSResponder.insertNewlineIgnoringFieldEditor(_:)):
                textView.insertNewlineIgnoringFieldEditor(nil); return true
            case #selector(NSResponder.moveUp(_:)): return parent.onKey(.up)
            case #selector(NSResponder.moveDown(_:)): return parent.onKey(.down)
            case #selector(NSResponder.insertTab(_:)): return parent.onKey(.tab)
            case #selector(NSResponder.cancelOperation(_:)): return parent.onKey(.escape)
            default: return false
            }
        }

        var acceptsFiles: Bool { parent.onFiles != nil && parent.enabled }
        func take(_ pb: NSPasteboard) {
            guard let onFiles = parent.onFiles else { return }
            ComposerDrop.files(from: pb) { urls in if !urls.isEmpty { onFiles(urls) } }
        }
        func focusChanged(_ on: Bool) { parent.onFocus(on) }
    }
}

/// Sizes itself to its text: one line up to `maxLines`, then scrolls.
final class ComposerScroll: NSScrollView {
    weak var textView: ComposerTextView?
    var lineHeight: CGFloat = 17
    var maxLines = 8
    override var intrinsicContentSize: NSSize {
        guard let tv = textView, let lm = tv.layoutManager, let tc = tv.textContainer else {
            return NSSize(width: NSView.noIntrinsicMetric, height: lineHeight)
        }
        lm.ensureLayout(for: tc)
        let used = max(lineHeight, ceil(lm.usedRect(for: tc).height))
        let height = min(used, lineHeight * CGFloat(maxLines))
        hasVerticalScroller = used > height + 1
        return NSSize(width: NSView.noIntrinsicMetric, height: height)
    }
    override func layout() {
        super.layout()
        if let tv = textView, abs(tv.frame.width - contentSize.width) > 0.5 {
            tv.frame.size.width = contentSize.width
            invalidateIntrinsicContentSize()
        }
    }
}

final class ComposerTextView: NSTextView {
    weak var coordinator: MacComposerField.Coordinator?
    var placeholder = ""
    var placeholderFont: NSFont = .systemFont(ofSize: 13.5)

    override func draw(_ dirtyRect: NSRect) {
        super.draw(dirtyRect)
        guard string.isEmpty, !placeholder.isEmpty else { return }
        (placeholder as NSString).draw(at: NSPoint(x: textContainerInset.width, y: textContainerInset.height),
                                       withAttributes: [.font: placeholderFont, .foregroundColor: NSColor.placeholderTextColor])
    }

    override func becomeFirstResponder() -> Bool {
        let ok = super.becomeFirstResponder()
        if ok { MainActor.assumeIsolated { coordinator?.focusChanged(true) } }
        return ok
    }
    override func resignFirstResponder() -> Bool {
        let ok = super.resignFirstResponder()
        if ok { MainActor.assumeIsolated { coordinator?.focusChanged(false) } }
        return ok
    }

    // ⌘V: a copied screenshot or file attaches; words paste as words.
    override func paste(_ sender: Any?) {
        let pb = NSPasteboard.general
        let words = pb.string(forType: .string)
        if MainActor.assumeIsolated({ coordinator?.acceptsFiles ?? false }), (words ?? "").isEmpty, ComposerDrop.offers(pb) {
            MainActor.assumeIsolated { coordinator?.take(pb) }
            return
        }
        pasteAsPlainText(sender)
    }

    private func carriesFiles(_ info: NSDraggingInfo) -> Bool {
        MainActor.assumeIsolated { coordinator?.acceptsFiles ?? false } && ComposerDrop.offers(info.draggingPasteboard)
    }
    override func draggingEntered(_ sender: NSDraggingInfo) -> NSDragOperation {
        carriesFiles(sender) ? .copy : super.draggingEntered(sender)
    }
    override func draggingUpdated(_ sender: NSDraggingInfo) -> NSDragOperation {
        carriesFiles(sender) ? .copy : super.draggingUpdated(sender)
    }
    override func prepareForDragOperation(_ sender: NSDraggingInfo) -> Bool {
        carriesFiles(sender) ? true : super.prepareForDragOperation(sender)
    }
    override func performDragOperation(_ sender: NSDraggingInfo) -> Bool {
        if carriesFiles(sender) {
            let pb = sender.draggingPasteboard
            MainActor.assumeIsolated { coordinator?.take(pb) }
            return true
        }
        return super.performDragOperation(sender)
    }
}

extension View {
    /// The rest of a composer (its box, chips, buttons) takes the same drops as its field.
    func composerDrop(enabled: Bool, _ onFiles: @escaping ([URL]) -> Void) -> some View {
        onDrop(of: [.fileURL, .image, .png, .tiff], isTargeted: nil) { providers in
            guard enabled else { return false }
            ComposerProviders.load(providers) { urls in if !urls.isEmpty { onFiles(urls) } }
            return true
        }
    }
}

/// SwiftUI drops (outside the text view): file URLs, or a picture's bytes written to a PNG.
enum ComposerProviders {
    static func load(_ providers: [NSItemProvider], _ done: @escaping @MainActor ([URL]) -> Void) {
        let group = DispatchGroup()
        let lock = NSLock()
        var urls: [URL] = []
        for p in providers {
            group.enter()
            if p.hasItemConformingToTypeIdentifier(UTType.fileURL.identifier) {
                _ = p.loadObject(ofClass: URL.self) { url, _ in
                    if let url { lock.lock(); urls.append(url); lock.unlock() }
                    group.leave()
                }
            } else if p.hasItemConformingToTypeIdentifier(UTType.image.identifier) {
                p.loadDataRepresentation(forTypeIdentifier: UTType.image.identifier) { data, _ in
                    if let data, let rep = NSBitmapImageRep(data: data), let png = rep.representation(using: .png, properties: [:]),
                       let url = ComposerDrop.write(png) {
                        lock.lock(); urls.append(url); lock.unlock()
                    }
                    group.leave()
                }
            } else { group.leave() }
        }
        group.notify(queue: .main) { MainActor.assumeIsolated { done(urls) } }
    }
}
