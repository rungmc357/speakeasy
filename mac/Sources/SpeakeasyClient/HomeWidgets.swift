import SwiftUI
import SpeakeasyCore
#if canImport(UIKit)
import UIKit
#else
import AppKit
#endif

// SPK-654 (Mac matches iPhone): Home's widget pieces, moved here from the iPhone app so the iPhone
// and the Mac draw the same ones: Home's type sizes, the title line's words, the finding card
// (one hero number), the email widget's Send · Edit · Copy row, and the stack's compact rows.

public enum HomeType {
    /// The top bar's profile name.
    public static let topLine: Font = .system(.title, design: .default, weight: .bold)   // B73-08: the round-3 mock's larger title
    /// The chevron beside the top line (SPK-422, Nir): one text style below the title (22 pt at the
    /// default size), so it reads a bit smaller than the title but never as small as the old
    /// subheadline one (SPK-347). Still a text style, so it grows with the text size setting.
    public static let titleChevron: Font = .system(.title2, design: .default, weight: .semibold)
    /// Your message and Todd's reply on Home (same size; weight or colour tells them apart).
    public static let body: Font = .system(.body, design: .default, weight: .regular)
    /// A widget's title.
    public static let widgetTitle: Font = .system(.headline, design: .default, weight: .medium)   // SPK-553: medium-weight titles
    /// Secondary lines: sources, times, subtext.
    public static let secondary: Font = .system(.footnote, design: .default, weight: .regular)
}

/// Home's title stack (SPK-347): the words and the quiet line's strength, testable without a view.
public enum HomeTitleLine {
    public static let title = "Home"
    public static func subtitle(profile: String, model: String?) -> String {
        guard let model, !model.isEmpty, model != profile else { return profile }
        return "\(profile) · \(model)"
    }
    /// The line's model: what the user's work runs on (`work` in `GET /voice/home/model`). Never the
    /// coordinator that writes Home's quick replies; nil (the profile alone) until it is known.
    public static func workModel(_ status: HomeModelStatus?) -> String? {
        guard let work = status?.work else { return nil }
        let name = (work.model ?? work.defaultModel)?.name
        return name?.isEmpty == false ? name : nil
    }
    /// SPK-508: the line names the work model's provider too ("Claude Opus 5.5 · Claude
    /// subscription"), so a pay-per-use account is never in use unnoticed.
    public static func workModelLine(_ status: HomeModelStatus?) -> String? {
        guard let work = status?.work, let m = work.model ?? work.defaultModel, !m.name.isEmpty else { return nil }
        return m.withProvider
    }
    /// SPK-511: the line at the accessibility sizes: the bare model name alone (no profile, no
    /// provider), so one line has room for it; the profile until the model is known.
    public static func compactSubtitle(profile: String, status: HomeModelStatus?) -> String {
        workModel(status) ?? profile
    }
    /// One label for the one button: where you are, then whose and which model.
    public static func spoken(profile: String, model: String?) -> String {
        let line = subtitle(profile: profile, model: model)
        return line == profile ? "Home, profile \(profile)" : "Home, profile \(profile), model \(model ?? "")"
    }
}

/// One compact row of the opened stack: a quiet mark (brass when it needs you), its title, one line.
public struct WidgetRow: View {
    let item: HomeStackItem
    var pick: () -> Void
    public init(item: HomeStackItem, pick: @escaping () -> Void) { self.item = item; self.pick = pick }
    @Environment(\.cardStyle) private var look
    @Environment(\.dynamicTypeSize) private var typeSize
    /// SPK-484: at the accessibility sizes the status word goes under the title (beside it, the
    /// title kept five letters and the word broke inside itself: "Stoppe/d").
    private var stacked: Bool { Self.stacksStatus(typeSize) }
    public static func stacksStatus(_ size: DynamicTypeSize) -> Bool { size.isAccessibilitySize }

    private var status: some View {
        Text(WidgetLabel.word(item)).font(HomeType.secondary)
            .foregroundStyle(item.needsYou ? look.needsYou : look.faint)
            .lineLimit(1).fixedSize(horizontal: true, vertical: false)
    }

    public var body: some View {
        Button(action: pick) {
            HStack(alignment: .firstTextBaseline, spacing: 10) {
                Circle().fill(item.needsYou ? look.needsYou : look.faint.opacity(0.6)).frame(width: 7, height: 7)
                VStack(alignment: .leading, spacing: 2) {
                    Text(item.title).font(HomeType.body.weight(.semibold)).foregroundStyle(look.ink).lineLimit(stacked ? 2 : 1)
                    if !item.line.isEmpty {
                        Text(item.line).font(HomeType.secondary).foregroundStyle(look.secondary).lineLimit(1)
                    }
                    if stacked { status }
                }
                if !stacked {
                    Spacer(minLength: 6)
                    status
                }
            }
            .padding(.horizontal, look.padding).padding(.vertical, 11)
            .frame(maxWidth: .infinity, alignment: .leading)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityIdentifier("widget-row-\(item.id)")
    }
}

/// The small label over a widget: what it is and whether it needs you.
public enum WidgetLabel {
    /// A stop line that names no reason ("Stopped: unknown", "Stopped: none", "Stopped."): the
    /// widget leaves it out (its label row already says Stopped, and when).
    public static func vagueStop(_ line: String) -> Bool {
        var r = line.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        for p in ["stopped:", "stopped -", "stopped"] where r.hasPrefix(p) { r = String(r.dropFirst(p.count)); break }
        r = r.trimmingCharacters(in: .whitespacesAndNewlines.union(.punctuationCharacters))
        return ["", "unknown", "unknown error", "unknown reason", "none", "null", "nil", "n/a", "error"].contains(r)
    }

    public static func word(_ item: HomeStackItem) -> String {
        switch item.kind {
        case .decision: return "Needs you"
        case .stopped: return "Stopped"
        case .result: return "Done"
        case .unknown: return item.needsYou ? "Needs you" : "New"
        }
    }

    /// The widget's label: the kind word, then the result's kind or where it came from.
    public static func text(kind: NowItem.Kind, card: ViewCard?, source: String?, approval: Bool) -> String {
        switch kind {
        case .question: return approval ? "Needs your OK" : "Needs you"
        case .stopped: return "Stopped · needs you"
        case .newAnswer, .seenAnswer:
            // A purchase/send/booking still waiting for approval is a decision, not a finished answer.
            if let card, card.kind == "confirm", (card["state"].string ?? "pending") == "pending" { return "Needs your OK" }
            if let card, let word = cardWord(card) { return "Done · " + word }
            if let source, !source.isEmpty, source != "Speakeasy" { return "Done · " + source }
            return "Done"
        case .working, .waiting: return "Working"
        }
    }

    /// The status half of the label row ("Needs you", "Stopped", "Done").
    public static func status(kind: NowItem.Kind, card: ViewCard?, approval: Bool) -> String {
        switch kind {
        case .question: return approval ? "Needs your OK" : "Needs you"
        case .stopped: return "Stopped"
        case .newAnswer, .seenAnswer:
            if let card, card.kind == "confirm", (card["state"].string ?? "pending") == "pending" { return "Needs your OK" }
            return "Done"
        case .working, .waiting: return "Working"
        }
    }

    public static func cardWord(_ card: ViewCard) -> String? {
        switch card.kind {
        case "draft": return EmailCardInfo(card) != nil ? "Email" : "Draft"
        case "message_draft": return "Email"
        case "mockups", "explore", "preview", "images", "gallery", "photos": return "Pictures"
        case "chart", "metric": return "Chart"
        case "weather": return "Weather"
        case "places", "place": return "Places"
        case "list", "steps": return "List"
        case "pr": return "Pull request"
        case "issue": return "Issue"
        case "site": return "Site"
        default: return nil
        }
    }
}

// MARK: - The finding card

/// What a numbers result shows: its hero number and the rest (pure, unit-tested).
public enum WidgetFinding {
    public struct Hero: Equatable {
        public var value: String
        public var caption: String
        /// The bar's fill, 0...1, when the number is a share of something ("106 … of 652", "81%").
        public var fraction: Double?
        public init(value: String, caption: String, fraction: Double?) { self.value = value; self.caption = caption; self.fraction = fraction }
    }
    public struct Cell: Equatable {
        public var value: String; public var label: String
        public init(value: String, label: String) { self.value = value; self.label = label }
    }

    /// The grid's most cells (two rows of two).
    public static let maxCells = 4

    /// A stats card with at least one number leads with its hero number.
    public static func applies(_ card: ViewCard?) -> Bool {
        guard let card, card.kind == "stats" else { return false }
        return hero(card) != nil
    }

    public static func hero(_ card: ViewCard) -> Hero? {
        guard let first = card["items"].array.first, let value = first["value"].string, !value.isEmpty else { return nil }
        let caption = first["label"].string ?? ""
        return Hero(value: value, caption: caption, fraction: fraction(value: value, caption: caption, total: first["total"].double))
    }

    public static func cells(_ card: ViewCard) -> [Cell] {
        card["items"].array.dropFirst().prefix(maxCells).compactMap { s in
            guard let v = s["value"].string, !v.isEmpty else { return nil }
            return Cell(value: v, label: s["label"].string ?? "")
        }
    }

    /// The number as a share: a percentage, or the value over a total ("of 652" in its caption, or
    /// the item's `total`). Nil when it is not a share (no bar then).
    public static func fraction(value: String, caption: String, total: Double?) -> Double? {
        let raw = value.replacingOccurrences(of: ",", with: "").trimmingCharacters(in: .whitespaces)
        if raw.hasSuffix("%"), let p = Double(raw.dropLast()) { return min(1, max(0, p / 100)) }
        guard let v = Double(raw) else { return nil }
        var whole = total
        if whole == nil, let r = caption.range(of: #"\bof ([0-9][0-9,]*)"#, options: .regularExpression) {
            whole = Double(caption[r].dropFirst(3).replacingOccurrences(of: ",", with: ""))
        }
        guard let whole, whole > 0, v <= whole else { return nil }
        return v / whole
    }
}

/// The finding card's body inside a widget: the hero number and its bar, then the grid. Its
/// buttons are `WidgetFindingButtons` (always shown, under the body's cap).
public struct WidgetFindingBody: View {
    let card: ViewCard
    public init(card: ViewCard) { self.card = card }
    @Environment(\.cardStyle) private var look
    @Environment(\.cardFit) private var fit
    @Environment(\.dynamicTypeSize) private var typeSize

    public var body: some View {
        let cells = WidgetFinding.cells(card)
        let shown = fit == .full ? cells : Array(cells.prefix(2))
        VStack(alignment: .leading, spacing: CleanGrid.m) {
            if let hero = WidgetFinding.hero(card) { heroView(hero) }
            if !shown.isEmpty { grid(shown) }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private var stacked: Bool { typeSize.isAccessibilitySize }

    @ViewBuilder private func heroView(_ hero: WidgetFinding.Hero) -> some View {
        VStack(alignment: .leading, spacing: CleanGrid.s) {
            let row = stacked ? AnyLayout(VStackLayout(alignment: .leading, spacing: 2))
                              : AnyLayout(HStackLayout(alignment: .firstTextBaseline, spacing: CleanGrid.s))
            row {
                Text(hero.value).font(.system(.largeTitle, design: .default, weight: .semibold)).monospacedDigit()
                    .foregroundStyle(look.ink).lineLimit(1).minimumScaleFactor(0.6)
                if !hero.caption.isEmpty {
                    Text(hero.caption).font(.subheadline).foregroundStyle(look.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            .accessibilityElement(children: .combine)
            .accessibilityIdentifier("widget-hero-number")
            if let f = hero.fraction {
                Capsule().fill(look.hairline)
                    .overlay(alignment: .leading) {
                        GeometryReader { g in Capsule().fill(HomeAccent.brass).frame(width: max(6, g.size.width * f)) }
                    }
                    .frame(height: 6)
                    .accessibilityElement()
                    .accessibilityLabel("\(Int((f * 100).rounded())) percent")
                    .accessibilityIdentifier("widget-hero-bar")
            }
        }
    }

    private func grid(_ cells: [WidgetFinding.Cell]) -> some View {
        let perRow = stacked ? 1 : 2
        let rows = stride(from: 0, to: cells.count, by: perRow).map { Array(cells[$0..<min($0 + perRow, cells.count)]) }
        return VStack(alignment: .leading, spacing: 0) {
            ForEach(Array(rows.enumerated()), id: \.offset) { _, row in
                Rectangle().fill(look.hairline).frame(height: 0.5)
                HStack(alignment: .top, spacing: CleanGrid.m) {
                    ForEach(Array(row.enumerated()), id: \.offset) { _, cell in
                        VStack(alignment: .leading, spacing: 2) {
                            Text(cell.value).font(.headline.weight(.medium)).monospacedDigit().foregroundStyle(look.ink)
                            Text(cell.label).font(.footnote).foregroundStyle(look.secondary)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .accessibilityElement(children: .combine)
                        .accessibilityIdentifier("widget-hero-cell")
                    }
                    if row.count < perRow { Color.clear.frame(maxWidth: .infinity) }
                }
                .padding(.vertical, CleanGrid.s)
            }
        }
    }
}

/// Open report / Ask about this: the finding card's two buttons, 44 pt each.
public struct WidgetFindingButtons: View {
    var openReport: () -> Void
    var ask: () -> Void
    public init(openReport: @escaping () -> Void, ask: @escaping () -> Void) { self.openReport = openReport; self.ask = ask }
    @Environment(\.cardStyle) private var look
    @Environment(\.dynamicTypeSize) private var typeSize

    public var body: some View {
        let layout = typeSize.isAccessibilitySize ? AnyLayout(VStackLayout(alignment: .leading, spacing: CleanGrid.s))
                                                  : AnyLayout(HStackLayout(spacing: CleanGrid.s))
        layout {
            Button(action: openReport) { pill("Open report", fill: look.action, ink: look.onAction) }
                .buttonStyle(.plain)
                .accessibilityIdentifier("widget-open-report")
            Button(action: ask) { pill("Ask about this", fill: look.quietFill, ink: look.quietInk) }
                .buttonStyle(.plain)
                .accessibilityIdentifier("widget-ask-about")
        }
    }

    private func pill(_ title: String, fill: Color, ink: Color) -> some View {
        Text(title).font(.subheadline.weight(.semibold)).foregroundStyle(ink)
            .multilineTextAlignment(.center)
            .fixedSize(horizontal: false, vertical: true)
            .padding(.horizontal, CleanGrid.l)
            .frame(minHeight: 44)
            .frame(maxWidth: typeSize.isAccessibilitySize ? .infinity : nil)
            .background(Capsule().fill(fill))
            .contentShape(Capsule())
    }
}

// MARK: - The email widget

/// An email draft as a widget: who it goes to and its first lines, then Send / Edit / Copy always
/// showing. The whole email (every edit) opens on tap, as the full card. Send opens it too: the
/// widget hides Cc, Bcc and the subject, so nothing is sent from here unseen (SPK-364).
public struct WidgetEmailBody: View {
    let info: EmailCardInfo
    let runID: String?
    /// How many of the body's lines show: slim 2, larger sizes more (the full email opens on tap).
    var lines: Int = 2
    var open: () -> Void
    public init(info: EmailCardInfo, runID: String?, lines: Int = 2, open: @escaping () -> Void) {
        self.info = info; self.runID = runID; self.lines = lines; self.open = open
    }
    @ObservedObject private var memory = EmailCardMemory.shared
    @Environment(\.cardStyle) private var look
    @State private var copied = false

    private var fields: EmailCardInfo.Fields { memory.edits[info.draftID] ?? info.fields }

    public var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            Button(action: open) {
                VStack(alignment: .leading, spacing: 3) {
                    let to = fields.to.map { $0.name.isEmpty ? $0.address : $0.name }.joined(separator: ", ")
                    if !to.isEmpty {
                        Text("To " + to).font(HomeType.secondary).foregroundStyle(look.secondary).lineLimit(1)
                    }
                    Text(lines > 2 ? fields.body.trimmingCharacters(in: .whitespacesAndNewlines) : Self.preview(fields.body))
                        .font(.subheadline).foregroundStyle(look.ink).lineLimit(lines)
                        .accessibilityIdentifier("widget-email-body")
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            footer
        }
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("widget-email")
    }

    /// The body's opening lines on one run (a greeting alone says nothing: it is skipped).
    public static func preview(_ body: String) -> String {
        var lines = body.split(whereSeparator: \.isNewline).map { $0.trimmingCharacters(in: .whitespaces) }.filter { !$0.isEmpty }
        if lines.count > 1, let first = lines.first, first.count < 24, first.hasSuffix(",") { lines.removeFirst() }
        return lines.prefix(3).joined(separator: " ")
    }

    @ViewBuilder private var footer: some View {
        switch memory.phase(for: info) {
        case .waiting(let verb, let until)?:
            HStack(spacing: 12) {
                TimelineView(.periodic(from: .now, by: 1)) { context in
                    let left = min(Int(EmailCardMemory.undoSeconds), max(1, Int(ceil(until.timeIntervalSince(context.date)))))
                    Text(verb == "send" ? "Sending in \(left) s" : "Discarding in \(left) s")
                        .font(.subheadline.weight(.medium)).foregroundStyle(look.ink).monospacedDigit()
                }
                Spacer(minLength: 4)
                Button("Undo") { memory.undo(info.draftID) }
                    .font(.subheadline.weight(.semibold)).foregroundStyle(look.ink).buttonStyle(.plain)
                    .frame(minHeight: 44).accessibilityIdentifier("widget-email-undo")
            }
        case .asked?:
            state
        case nil:
            if info.status == .pending {
                HStack(spacing: 8) {
                    pill("Send", primary: true, action: open)
                        .disabled(!fields.sendable)
                        .accessibilityHint("Shows the whole email first")
                        .accessibilityIdentifier("widget-email-send")
                    pill("Edit", primary: false, action: open).accessibilityIdentifier("widget-email-edit")
                    pill(copied ? "Copied" : "Copy", primary: false) { copy() }.accessibilityIdentifier("widget-email-copy")
                }
            } else {
                state
            }
        }
    }

    /// The full card's word: "Sending…" while Hermes has it, then "Sent" or "Didn't send".
    private var state: some View {
        Text(info.stateWord(memory.phase[info.draftID], editedHere: memory.edits[info.draftID] != nil))
            .font(HomeType.secondary)
            .foregroundStyle(info.status == .sent ? look.good : info.status == .failed ? look.bad : look.secondary)
            .accessibilityIdentifier("widget-email-state")
    }

    private func pill(_ title: String, primary: Bool, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Text(title).font(.subheadline.weight(.semibold)).lineLimit(1)
                .frame(maxWidth: .infinity, minHeight: 44)
                .background(Capsule().fill(primary ? look.action : look.quietFill))
                .foregroundStyle(primary ? look.onAction : look.quietInk)
                .contentShape(Capsule())
        }
        .buttonStyle(WidgetPressStyle())
    }

    private func copy() {
        let f = fields
        var lines = ["To: " + f.to.map(\.wire).joined(separator: ", ")]
        if !f.cc.isEmpty { lines.append("Cc: " + f.cc.map(\.wire).joined(separator: ", ")) }
        if !f.subject.isEmpty { lines.append("Subject: " + f.subject) }
        let text = lines.joined(separator: "\n") + "\n\n" + f.body
        #if canImport(UIKit)
        UIPasteboard.general.string = text
        #else
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(text, forType: .string)
        #endif
        copied = true
        DispatchQueue.main.asyncAfter(deadline: .now() + 1.6) { copied = false }
    }
}

/// A widget button's press: a slight shrink while held (the iPhone's `PressableStyle`).
struct WidgetPressStyle: ButtonStyle {
    func makeBody(configuration: Configuration) -> some View {
        configuration.label.scaleEffect(configuration.isPressed ? 0.93 : 1)
            .animation(.spring(response: 0.25, dampingFraction: 0.7), value: configuration.isPressed)
    }
}
