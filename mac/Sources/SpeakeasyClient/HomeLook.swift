import SwiftUI
import SpeakeasyCore

// Mac matches iPhone, phase 1 (Geo 11-25: "the Mac app follows the iPhone app"; iPhone is the
// reference). Home's look lives here, in the shared package, so the Mac draws the iPhone's Home
// instead of its own copy that drifted: the brass accent, the blue → sage → peach page gradient,
// SPK-553's see-through cards (direction B) and the label over every card ("Choice · Needs you").
// The values are the iPhone's (`Theme.accent`, `Theme.canvasBlobs`, `HomeGlass`, `WidgetLabel` /
// `WidgetIdentity`); the iPhone switches its own copies to these in the epic's phone lane.

/// The app's accent: brass. Light mode uses the iPhone's deeper paper brass (B73-25, 4.5:1 on its
/// tint over Home's blue), not `BrandPalette.brass`'s older 8c5a12.
public enum HomeAccent {
    public static let brass = Color.adaptive(dark: Color(hex: 0xd4a24c), light: Color(hex: 0x6b430b))
    /// Text and symbols on a solid brass button.
    public static let onBrass = Color.adaptive(dark: Color(hex: 0x17110a), light: Color(hex: 0xfff8ec))
    /// The solid primary button's fill: the iPhone's `accentFill` (brass on dark, deep brass on paper).
    public static let fill = Color.adaptive(dark: Color(hex: 0xd4a24c), light: Color(hex: 0x7f500d))
    /// RGB of the accent, light and dark (tests compare these with the iPhone's `Theme.accent`).
    public static let lightHex: UInt32 = 0x6b430b
    public static let darkHex: UInt32 = 0xd4a24c
}

/// The page gradient every iPhone page draws: a neutral base under three blurred colour blobs.
public enum HomeCanvas {
    public struct Blob: Equatable, Sendable {
        public var name: String
        public var r, g, b, a: Double
        public var color: Color { Color(red: r, green: g, blue: b).opacity(a) }
    }
    /// Home's strength (SPK-359: 0.7); every other page draws the same gradient at 0.55.
    public static let homeStrength: Double = 0.7
    public static let otherPagesStrength: Double = 0.55
    public static let baseLightHex: UInt32 = 0xedeae4
    public static let baseDarkHex: UInt32 = 0x101113
    public static let base = Color.adaptive(dark: Color(hex: baseDarkHex), light: Color(hex: baseLightHex))

    public static func blobs(dark: Bool) -> [Blob] {
        dark ? [Blob(name: "blue", r: 0.17, g: 0.20, b: 0.31, a: 0.75),
                Blob(name: "sage", r: 0.10, g: 0.21, b: 0.21, a: 0.55),
                Blob(name: "peach", r: 0.27, g: 0.19, b: 0.12, a: 0.50)]
             : [Blob(name: "blue", r: 0.76, g: 0.83, b: 0.92, a: 0.95),
                Blob(name: "sage", r: 0.82, g: 0.88, b: 0.82, a: 0.85),
                Blob(name: "peach", r: 0.95, g: 0.87, b: 0.77, a: 0.85)]
    }
}

/// The gradient itself (the iPhone's `CalmCanvas`): base, then the blobs at the page's strength.
public struct HomeCanvasView: View {
    public var strength: Double
    @Environment(\.colorScheme) private var scheme
    public init(strength: Double = HomeCanvas.homeStrength) { self.strength = strength }
    public var body: some View {
        GeometryReader { g in
            let w = g.size.width, h = g.size.height
            let blobs = HomeCanvas.blobs(dark: scheme == .dark)
            ZStack {
                HomeCanvas.base
                ZStack {
                    Circle().fill(blobs[0].color)
                        .frame(width: w * 1.4).offset(x: -w * 0.45, y: -h * 0.36).blur(radius: 90)
                    Circle().fill(blobs[1].color)
                        .frame(width: w * 1.2).offset(x: w * 0.55, y: -h * 0.02).blur(radius: 100)
                    Circle().fill(blobs[2].color)
                        .frame(width: w * 1.3).offset(x: -w * 0.25, y: h * 0.44).blur(radius: 100)
                }
                .frame(width: w, height: h)
                .clipped()
                .drawingGroup()
                .opacity(strength)
            }
            .frame(width: w, height: h)
        }
        .allowsHitTesting(false)
        .accessibilityHidden(true)
    }
}

/// SPK-553 direction B: Home's cards are see-through, the clean card's material with a lighter
/// tint so the page gradient shows through. Reduce Transparency and Increase Contrast keep the
/// solid clean card.
public enum HomeGlass {
    public static let lightAlpha = 0.56
    public static let darkAlpha = 0.56

    public static let style: CardStyle = {
        var s = CardStyle.clean
        s.name = "homeGlass"
        s.fill = .adaptive(dark: Color(white: 0.115).opacity(darkAlpha), light: Color.white.opacity(lightAlpha))
        s.edge = .adaptive(dark: Color.white.opacity(0.10), light: Color.white.opacity(0.55))
        return s
    }()

    /// The look Home's cards take with these settings.
    public static func look(reduceTransparency: Bool, increaseContrast: Bool) -> CardStyle {
        reduceTransparency || increaseContrast ? .clean : style
    }
}

public struct HomeGlassCards: ViewModifier {
    @Environment(\.accessibilityReduceTransparency) private var reduceTransparency
    @Environment(\.colorSchemeContrast) private var contrast
    public init() {}
    public func body(content: Content) -> some View {
        content.environment(\.cardStyle, HomeGlass.look(reduceTransparency: reduceTransparency, increaseContrast: contrast == .increased))
    }
}

extension View {
    /// SPK-553: Home's see-through cards (iPhone and Mac).
    public func homeGlassCards() -> some View { modifier(HomeGlassCards()) }
}

/// The small label over a Home card: what it is, then whether it needs you ("Choice · Needs you",
/// "Job · Stopped", "Answer · Done"). The iPhone's `WidgetIdentity.of(card: nil, item:)` and
/// `WidgetLabel.status` for an item without a card.
public enum HomeCardLabel {
    public struct Identity: Equatable, Sendable {
        public var symbol: String
        public var name: String
        /// Asks (questions, approvals) take the brass; everything else the quiet slate.
        public var brass: Bool
    }

    public static func identity(_ item: NowItem) -> Identity {
        switch item.kind {
        case .question:
            if item.question?.shape == .approval { return Identity(symbol: "hand.raised.fill", name: "Approval", brass: true) }
            if item.question?.comparable == true { return Identity(symbol: "square.grid.2x2.fill", name: "Choice", brass: true) }
            return Identity(symbol: "questionmark.bubble.fill", name: "Question", brass: true)
        case .stopped: return Identity(symbol: "pause.circle.fill", name: "Job", brass: false)
        case .working, .waiting: return Identity(symbol: "gearshape.fill", name: "Job", brass: false)
        case .newAnswer, .seenAnswer:
            if let src = item.sourceLabel, !src.isEmpty, src != "Speakeasy" {
                return Identity(symbol: "text.bubble.fill", name: src, brass: false)
            }
            return Identity(symbol: "text.bubble.fill", name: "Answer", brass: false)
        }
    }

    /// The status half: "Needs you", "Needs your OK", "Stopped", "Done", "Working".
    public static func status(_ item: NowItem) -> String {
        switch item.kind {
        case .question: return item.question?.shape == .approval ? "Needs your OK" : "Needs you"
        case .stopped: return "Stopped"
        case .newAnswer, .seenAnswer: return "Done"
        case .working, .waiting: return "Working"
        }
    }

    /// The whole label: "Choice · Needs you".
    public static func text(_ item: NowItem) -> String { "\(identity(item).name) · \(status(item))" }

    /// The approval card's two buttons, in the iPhone's words.
    public static let allowOnce = "Allow once"
    public static let dontAllow = "Don't allow"
}

/// An approval's answers, in the iPhone's words and order: its recommended answer said as itself
/// (else "Allow once"), "Allow for this chat" when the task offers it, then "Don't" / "Don't allow".
public enum HomeApproval {
    public struct Answer: Equatable, Sendable {
        public var title: String
        public var choice: String
        public var prominent: Bool
    }
    public static func answers(_ q: NowQuestion) -> [Answer] {
        let allow = q.approveOptionID.flatMap { id in q.options.first { $0.id == id }?.text } ?? HomeCardLabel.allowOnce
        var out = [Answer(title: allow, choice: "once", prominent: true)]
        if q.approvalChoices.contains("session") { out.append(Answer(title: "Allow for this chat", choice: "session", prominent: false)) }
        out.append(Answer(title: q.approveOptionID != nil ? "Don't" : HomeCardLabel.dontAllow, choice: "deny", prominent: false))
        return out
    }
}

/// The iPhone's answer pill (`NowPill`): semibold, a solid brass capsule for the recommended answer,
/// a quiet neutral capsule for the rest.
public struct HomePill: View {
    public var title: String
    public var prominent: Bool
    public var action: () -> Void
    public init(_ title: String, prominent: Bool = false, action: @escaping () -> Void) {
        self.title = title; self.prominent = prominent; self.action = action
    }
    public var body: some View {
        Button(action: action) {
            Text(title).font(.subheadline.weight(.semibold)).lineLimit(1)
                .padding(.horizontal, 14).frame(minHeight: 32)
                .foregroundStyle(prominent ? HomeAccent.onBrass : Color.primary)
                .background(Capsule().fill(prominent ? AnyShapeStyle(HomeAccent.fill) : AnyShapeStyle(Color.primary.opacity(0.07))))
                .contentShape(Capsule())
        }
        .buttonStyle(.plain)
    }
}

/// A card's label row: the kind's glyph on its small tile, then "Choice · Needs you", then the time.
public struct HomeCardLabelRow: View {
    public var item: NowItem
    public var trailing: String?
    @Environment(\.cardStyle) private var look
    public init(item: NowItem, trailing: String?) { self.item = item; self.trailing = trailing }
    public var body: some View {
        let id = HomeCardLabel.identity(item)
        HStack(alignment: .center, spacing: 8) {
            Image(systemName: id.symbol)
                .font(.system(size: 11, weight: .semibold))
                .foregroundStyle(id.brass ? HomeAccent.brass : look.secondary)
                .frame(width: 22, height: 22)
                .background(RoundedRectangle(cornerRadius: 6, style: .continuous).fill(Color.primary.opacity(0.06)))
            Text(HomeCardLabel.text(item))
                .font(.footnote.weight(.medium))
                .foregroundStyle(id.brass ? HomeAccent.brass : look.secondary)
                .lineLimit(1)
            Spacer(minLength: 6)
            if let trailing {
                Text(trailing).font(.footnote).foregroundStyle(look.faint).lineLimit(1).fixedSize()
            }
        }
        .accessibilityElement(children: .combine)
        .accessibilityIdentifier("home-card-label")
    }
}

// MARK: - The running strip (SPK-553 direction B, SPK-426)

/// The work a call started shows as ONE see-through strip, a row per job: its icon with a status
/// dot, its title in medium weight, its current step under it, and a SINGLE time ("12 min", or
/// "Quiet 7 min" with Check once it has gone quiet). Up to three rows; more collapse to "N running"
/// with Show. The iPhone's `HomeRunning` / `HomeRunningStrip` rules, shared so the Mac draws the same.
public enum HomeRunning {
    public static let maxRows = 3
    /// A job with no new step for this long reads as quiet (the plugin's IDLE_AFTER_S).
    public static let quietAfter = 120
    /// The last-resort step label (the iPhone's `HomeStatusLine.fallback`).
    public static let fallback = "Working on it"
    private static let idlePrefixes = ["No steps reported yet", "No new steps"]

    public struct Row: Equatable, Identifiable, Sendable {
        public var id: String
        public var title: String
        public var time: String
        public var quiet: Bool
        public var step: String?
    }

    /// Elapsed on working rows: "Just now", "12 min", "1 hr 5 min".
    public static func elapsed(since: Date?, now: Date = Date()) -> String? {
        guard let since else { return nil }
        let m = max(0, Int(now.timeIntervalSince(since) / 60))
        if m < 1 { return "Just now" }
        if m < 60 { return "\(m) min" }
        let h = m / 60, r = m % 60
        return r == 0 ? "\(h) hr" : "\(h) hr \(r) min"
    }

    /// A running job's ONE time: "Quiet 7 min" once quiet, else how long it has run.
    public static func workingTime(_ item: NowItem, now: Date = Date()) -> String? {
        if let idle = item.idleSeconds, idle >= quietAfter { return "Quiet \(max(1, idle / 60)) min" }
        return elapsed(since: item.startedAt, now: now)
    }

    /// A live line without the time the plugin appends ("No steps reported yet · 7 min" -> "No steps reported yet").
    public static func withoutTrailingTime(_ line: String) -> String {
        guard let r = line.range(of: #"\s*·\s*([0-9]+ h )?[0-9]+ min$"#, options: .regularExpression) else { return line }
        let rest = String(line[..<r.lowerBound])
        return rest.isEmpty ? line : rest
    }

    /// The job's current step in the Work page's words, else the last-resort label.
    public static func statusStep(_ item: NowItem) -> String {
        let line = withoutTrailingTime(item.line.trimmingCharacters(in: .whitespacesAndNewlines))
        return line.isEmpty ? fallback : line
    }

    /// The row's step line: the status step, except "Working on it" and the plugin's idle lines,
    /// which give way to the job's last real step if it sent one.
    public static func step(_ item: NowItem) -> String? {
        let line = statusStep(item)
        let idle = idlePrefixes.contains { line.hasPrefix($0) }
        if !idle && line != fallback { return line }
        let last = item.steps.last?.text.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        return last.isEmpty ? nil : withoutTrailingTime(last)
    }

    public static func rows(_ items: [NowItem], now: Date = Date()) -> [Row] {
        items.map { item in
            let quiet = (item.idleSeconds ?? 0) >= quietAfter
            let time = workingTime(item, now: now) ?? "Just now"
            let title = item.title.trimmingCharacters(in: .whitespacesAndNewlines)
            return Row(id: item.id, title: title.isEmpty ? statusStep(item) : title, time: time, quiet: quiet,
                       step: title.isEmpty ? nil : step(item))
        }
    }

    public static func showsRows(count: Int, expanded: Bool) -> Bool { expanded || count <= maxRows }
    public static func collapsedTitle(_ count: Int) -> String { "\(count) running" }
    public static func spoken(_ row: Row) -> String {
        let step = row.step.map { " \($0)." } ?? ""
        return row.quiet ? "Working, \(row.title).\(step) \(row.time) without a new step"
                         : "Working, \(row.title).\(step) \(row.time)"
    }
}

/// The strip itself, drawn the same on the Mac as on the iPhone (the iPhone's `HomeRunningStrip`
/// layout at the default text size). `open` opens a row's job.
public struct HomeRunningRows: View {
    public let items: [NowItem]
    public var open: (NowItem) -> Void
    @State private var expanded = false
    @Environment(\.cardStyle) private var look
    public init(items: [NowItem], open: @escaping (NowItem) -> Void) { self.items = items; self.open = open }

    public var body: some View {
        TimelineView(.periodic(from: .now, by: 30)) { context in
            let rows = HomeRunning.rows(items, now: context.date)
            VStack(alignment: .leading, spacing: 0) {
                if HomeRunning.showsRows(count: rows.count, expanded: expanded) {
                    ForEach(Array(rows.enumerated()), id: \.element.id) { n, row in
                        if n > 0 { Rectangle().fill(look.hairline).frame(height: 0.5).padding(.leading, 30 + 12) }
                        rowView(row)
                    }
                } else {
                    collapsed(rows)
                }
            }
            .padding(.horizontal, look.padding)
            .padding(.vertical, 4)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(CardSurface(style: look))
        }
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("home-running-strip")
    }

    private func icon(_ quiet: Bool) -> some View {
        Image(systemName: "gearshape.fill")
            .font(.system(size: 13, weight: .semibold))
            .foregroundStyle(look.secondary)
            .frame(width: 30, height: 30)
            .background(RoundedRectangle(cornerRadius: 8, style: .continuous).fill(Color.primary.opacity(0.06)))
            .overlay(alignment: .bottomTrailing) {
                Circle().fill(quiet ? look.warn : look.good).frame(width: 9, height: 9)
                    .overlay(Circle().strokeBorder(Color.primary.opacity(0.12), lineWidth: 1))
                    .offset(x: 3, y: 3)
            }
            .accessibilityHidden(true)
    }

    private func rowView(_ row: HomeRunning.Row) -> some View {
        let item = items.first { $0.id == row.id }
        return HStack(alignment: .center, spacing: 12) {
            icon(row.quiet)
            VStack(alignment: .leading, spacing: 1) {
                HStack(alignment: .firstTextBaseline, spacing: 8) {
                    Text(row.title).font(.body.weight(.medium)).foregroundStyle(look.ink).lineLimit(1)
                        .accessibilityIdentifier("home-running-title")
                    Spacer(minLength: 4)
                    Text(row.time).font(.callout.weight(row.quiet ? .semibold : .regular))
                        .foregroundStyle(row.quiet ? look.warn : look.faint).monospacedDigit().lineLimit(1).fixedSize()
                        .accessibilityIdentifier("home-running-time")
                }
                if let step = row.step {
                    Text(step).font(.callout).foregroundStyle(look.secondary).lineLimit(1).truncationMode(.tail)
                        .accessibilityIdentifier("home-running-step")
                }
            }
            .padding(.vertical, row.step == nil ? 0 : 4)
            if row.quiet, let item {
                Button { open(item) } label: {
                    Text("Check").font(.callout.weight(.semibold)).foregroundStyle(HomeAccent.brass)
                        .frame(minWidth: 44, minHeight: 32).contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityIdentifier("home-running-check")
            }
        }
        .frame(maxWidth: .infinity, minHeight: 44, alignment: .leading)
        .contentShape(Rectangle())
        .onTapGesture { if let item { open(item) } }
        .accessibilityElement(children: .contain)
        .accessibilityLabel(HomeRunning.spoken(row))
        .accessibilityIdentifier("home-call-working")
    }

    private func collapsed(_ rows: [HomeRunning.Row]) -> some View {
        Button { withAnimation(.spring(response: 0.38, dampingFraction: 0.9)) { expanded = true } } label: {
            HStack(spacing: 12) {
                icon(rows.contains(where: \.quiet))
                Text(HomeRunning.collapsedTitle(rows.count)).font(.body.weight(.medium)).foregroundStyle(look.ink).lineLimit(1)
                Spacer(minLength: 4)
                Text("Show").font(.callout.weight(.semibold)).foregroundStyle(HomeAccent.brass)
            }
            .frame(maxWidth: .infinity, minHeight: 44, alignment: .leading)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityIdentifier("home-running-show")
    }
}
