import SwiftUI
import SpeakeasyCore

// Artifact cards v1 (catalog P1 carousel, P3 compare, P5 status tiles, P8 draft). The server sends
// typed fields only; layout, links and the photo-or-icon choice live here. Premium bar: no table
// grids, photos only when they load (an icon tile otherwise), one gold primary per card.

/// Highlights (brass on classic, neutral ink on clean) and the one primary action, from the card look.
private var gold: Color { CardStyle.active.emphasis }
private var look: CardStyle { CardStyle.active }

// MARK: - P1 Explore: sections of swipeable things

struct ExploreCard: View {
    let card: ViewCard
    @Environment(\.cardFit) private var fit
    @State private var byDay = false
    var body: some View {
        let days = ExploreByDay.sections(card)
        let sections = byDay ? (days ?? card["sections"].array) : card["sections"].array
        VStack(alignment: .leading, spacing: 18) {
            if let days, !days.isEmpty, fit != .compact {
                // Things that name their day can be read day by day instead of kind by kind.
                Picker("Show", selection: $byDay) {
                    Text("By kind").tag(false)
                    Text("By day").tag(true)
                }
                .pickerStyle(.segmented).labelsHidden().frame(maxWidth: 260)
                .accessibilityIdentifier("explore-by-day")
            }
            ForEach(Array(sections.prefix(fit == .compact ? 1 : 10).enumerated()), id: \.offset) { _, section in
                ExploreSection(section: section)
            }
        }
    }
}

struct ExploreSection: View {
    let section: JSONValue
    @State private var page: Int? = 0
    var body: some View {
        let entity = section["entity"].string ?? "place"
        let items = section["items"].array
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 8) {
                Image(systemName: ArtifactLinks.symbol(entity)).font(.system(size: 12, weight: .semibold)).foregroundStyle(gold)
                    .frame(width: 26, height: 26).background(RoundedRectangle(cornerRadius: 7, style: .continuous).fill(gold.opacity(0.16)))
                Text(section["label"].string ?? "").cardFont(17, weight: .semibold)
                    .accessibilityIdentifier("explore-section-label")
                Spacer(minLength: 4)
            }
            ScrollView(.horizontal) {
                // SPK-693: tiles share a top edge and one height, whether or not each has a picture.
                // A centred row left a text-only tile floating between empty bands beside a pictured
                // one. The row is eager (a section holds a handful of things) so the tallest tile is
                // always measured, sized to its tallest tile, and each tile fills that height.
                ExploreTileRow {
                    ForEach(Array(items.enumerated()), id: \.offset) { i, item in
                        // One thing fills the width; several peek the next one so the swipe is obvious.
                        EntityTile(item: item, entity: item["_entity"].string ?? entity)
                            .containerRelativeFrame(.horizontal) { w, _ in items.count == 1 ? w : min(w * 0.82, 340) }
                            .id(i)
                    }
                }
                .scrollTargetLayout()
            }
            .scrollIndicators(.hidden)
            .scrollTargetBehavior(.viewAligned)
            .scrollPosition(id: $page)
            // Clipped to the card's content width (SPK-401): with clipping off, the peeking tile drew
            // over the card's padding out to the screen edge on Home. Tiles are 82% wide, so the
            // next one still peeks, inside the card.
            // SPK-517: the clip sliced the peeking tile's words mid-letter ("Juw", "Soba"), which
            // reads as broken text on an iPhone SE. The side where another tile peeks fades out
            // instead, so the peek reads as "more this way"; a side with nothing beyond stays sharp.
            .modifier(CarouselEdgeFade(enabled: items.count > 1))
            if items.count > 1 {
                HStack(spacing: 5) {
                    ForEach(0..<items.count, id: \.self) { i in
                        Capsule().fill(i == (page ?? 0) ? gold : Color.primary.opacity(0.22))
                            .frame(width: i == (page ?? 0) ? 16 : 6, height: 6)
                    }
                }
                .frame(maxWidth: .infinity).accessibilityHidden(true)
            }
        }
    }
}

/// SPK-693: a carousel's row of tiles, top-aligned and as tall as its tallest tile. Each tile
/// stretches to that height (`EntityTile` fills it, its facts and buttons pinned to the bottom), so
/// a text-only tile beside a pictured one shares its top, its bottom and its button line.
struct ExploreTileRow<Content: View>: View {
    @ViewBuilder let content: Content
    var body: some View {
        HStack(alignment: .top, spacing: 12) { content }
            .fixedSize(horizontal: false, vertical: true)
    }
}

/// SPK-517: fades a carousel's edge where another tile peeks past it, so the clip never slices a
/// word mid-letter. The fade spans the peek (the strip left over beside one 82% tile), so the tile
/// in view stays fully sharp; an edge with nothing beyond it (the first tile's leading edge, the
/// last tile's trailing edge) isn't faded.
struct CarouselEdgeFade: ViewModifier {
    let enabled: Bool
    @State private var leading = false
    @State private var trailing = true
    @State private var width: CGFloat = 0

    /// The width of the strip the next tile peeks through, at a carousel `width` wide.
    static func peek(_ width: CGFloat) -> CGFloat {
        max(0, width - min(width * 0.82, 340) - 12)
    }

    /// Which edges of a carousel `box` wide, scrolled to `offset` over `content`, cut through a
    /// tile. A tile snapped flush to an edge isn't cut there, so that edge stays sharp: after a
    /// swipe the tile in view sits flush at the leading edge and must not fade.
    static func cut(offset: CGFloat, content: CGFloat, box: CGFloat) -> (leading: Bool, trailing: Bool) {
        let slot = min(box * 0.82, 340), pitch = slot + 12
        guard box > 0, content > box + 1 else { return (false, false) }
        let count = Int(((content + 12) / pitch).rounded())
        func cuts(_ x: CGFloat) -> Bool {
            (0..<max(count, 1)).contains { i in
                let start = CGFloat(i) * pitch
                return start < x - 1 && start + slot > x + 1
            }
        }
        return (cuts(offset), cuts(offset + box))
    }

    func body(content: Content) -> some View {
        if !enabled {
            content
        } else if #available(iOS 18.0, macOS 15.0, visionOS 2.0, *) {
            content
                .onScrollGeometryChange(for: [CGFloat].self) { g in
                    [g.contentOffset.x + g.contentInsets.leading, g.contentSize.width, g.containerSize.width]
                } action: { _, v in
                    let cut = Self.cut(offset: v[0], content: v[1], box: v[2])
                    width = v[2]
                    leading = cut.leading
                    trailing = cut.trailing
                }
                .mask(mask)
        } else {
            content.mask(mask)
        }
    }

    private var mask: some View {
        GeometryReader { g in
            let peek = Self.peek(width > 0 ? width : g.size.width)
            let f = g.size.width > 0 ? min(0.45, peek / g.size.width) : 0
            LinearGradient(stops: [
                .init(color: .black.opacity(leading ? 0 : 1), location: 0),
                .init(color: .black.opacity(leading ? 0.15 : 1), location: f * 0.45),
                .init(color: .black, location: f),
                .init(color: .black, location: 1 - f),
                .init(color: .black.opacity(trailing ? 0.15 : 1), location: 1 - f * 0.45),
                .init(color: .black.opacity(trailing ? 0 : 1), location: 1),
            ], startPoint: .leading, endPoint: .trailing)
        }
        .allowsHitTesting(false)
    }
}

/// One thing: its photo (or an icon tile), the name over a gradient, a when pill, two lines of
/// facts and up to three actions.
struct EntityTile: View {
    let item: JSONValue
    let entity: String
    @Environment(\.openURL) private var openURL
    @Environment(\.artifactOpener) private var opener
    var body: some View {
        let pictured = item["photo_url"].url != nil || item["image"].double != nil
        VStack(alignment: .leading, spacing: 0) {
            if !pictured {
                // No photo found: the name on the card's own surface, not a grey square standing in
                // for a picture (reviewers read even a small glyph tile as a missing image).
                HStack(alignment: .center, spacing: 10) {
                    Text(item["name"].string ?? "").cardFont(18, weight: .bold).lineLimit(2)
                    Spacer(minLength: 0)
                    if let when = item["when"].string {
                        Text(when).cardFont(12, weight: .semibold).foregroundStyle(.secondary).lineLimit(1)
                    }
                }
                .padding([.horizontal, .top], 12)
            } else {
            ZStack(alignment: .bottomLeading) {
                ArtifactPhoto(url: item["photo_url"].url, symbol: ArtifactLinks.symbol(entity, item: item), number: item["image"].double.map { Int($0) })
                    .frame(height: 138).frame(maxWidth: .infinity).clipped()
                LinearGradient(colors: [.clear, .black.opacity(0.72)], startPoint: .center, endPoint: .bottom)
                Text(item["name"].string ?? "").cardFont(18, weight: .bold).foregroundStyle(.white)
                    .lineLimit(2).padding(12)
            }
            .overlay(alignment: .topLeading) {
                if let when = item["when"].string {
                    Text(when).cardFont(12, weight: .semibold).foregroundStyle(.white)
                        .padding(.horizontal, 9).padding(.vertical, 5)
                        .background(Capsule().fill(.ultraThinMaterial)).environment(\.colorScheme, .dark).padding(10)
                }
            }
            }
            // SPK-693: in a row with a taller tile, the gap opens here, so every tile's facts and
            // buttons sit on the same line at the bottom.
            Spacer(minLength: 0)
            VStack(alignment: .leading, spacing: 4) {
                let sub = item["sub"].string ?? item["creator"].string
                // "Old Town, Springfield · Springfield": the city only when the line doesn't already say it.
                let city = item["city"].string.flatMap { c in sub?.localizedCaseInsensitiveContains(c) == true ? nil : c }
                // The rating leads (the reason it's on the list), then what it is and the price; a
                // trailing district ("Riverside, Springfield") gives way first, never "$$$…".
                let shortSub = entity == "place" ? sub.map { $0.replacingOccurrences(of: #",\s*[^,·]+$"#, with: "", options: .regularExpression) } : sub
                let first = [item["rating"].double.map { String(format: "★ %.1f", $0) }, shortSub, city, item["price"].string,
                             item["state"].string].compactMap { $0 }
                if !first.isEmpty { Text(first.joined(separator: " · ")).cardFont(14).lineLimit(1) }
                let facts = item["facts"].strings
                if !facts.isEmpty { Text(facts.joined(separator: " · ")).cardFont(13).foregroundStyle(.secondary).lineLimit(2) }
                let actions = EntityActions.of(item, entity: entity)
                if !actions.isEmpty {
                    // Every label when they fit; otherwise the first keeps its words and the rest
                    // become round icon buttons (never a clipped "M…").
                    ViewThatFits(in: .horizontal) {
                        HStack(spacing: 8) {
                            ForEach(Array(actions.enumerated()), id: \.offset) { i, a in
                                PillButton(title: a.title, icon: a.icon, primary: i == 0) { run(a) }.fixedSize()
                            }
                            Spacer(minLength: 0)
                        }
                        HStack(spacing: 8) {
                            ForEach(Array(actions.enumerated()), id: \.offset) { i, a in
                                PillButton(title: a.title, icon: a.icon, primary: i == 0 && entity == "product", iconOnly: i > 0) { run(a) }.fixedSize()   // the card's own next step owns the accent; a Maps on every tile was three gold fills
                            }
                            Spacer(minLength: 0)
                        }
                    }
                    .padding(.top, 6)
                }
            }
            .padding(12)
        }
        .frame(maxHeight: .infinity, alignment: .top)
        .background(RoundedRectangle(cornerRadius: 18, style: .continuous).fill(look.well))
        .clipShape(RoundedRectangle(cornerRadius: 18, style: .continuous))
        .overlay(RoundedRectangle(cornerRadius: 18, style: .continuous).strokeBorder(look.hairline))
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("explore-tile")
    }

    private func run(_ a: EntityActions.Action) {
        switch a.kind {
        case .play: opener.play(item)
        case .maps: opener.maps(item)
        case .open(let url): openURL(url)
        }
    }
}

enum EntityActions {
    enum Kind { case play, maps, open(URL) }
    struct Action { var title: String; var icon: String; var kind: Kind }
    static func of(_ item: JSONValue, entity: String) -> [Action] {
        var out: [Action] = []
        if ArtifactLinks.isMusic(item, entity: entity) { out.append(Action(title: "Play", icon: "play.fill", kind: .play)) }
        if entity != "media", entity != "pr", entity != "article", ArtifactLinks.hasPlace(item) {
            out.append(Action(title: "Maps", icon: "mappin", kind: .maps))
        }
        if let url = item["url"].url {
            let title = entity == "product" ? "Buy" : entity == "pr" || entity == "article" ? "Open" : "Website"
            out.append(Action(title: title, icon: entity == "product" ? "bag" : "globe", kind: .open(url)))
        }
        if let tel = ArtifactLinks.call(item), out.count < 3 { out.append(Action(title: "Call", icon: "phone.fill", kind: .open(tel))) }
        return Array(out.prefix(3))
    }
}

/// The photo when it loads; an icon tile while it loads and when it can't (never a dead grey box).
struct ArtifactPhoto: View {
    let url: URL?
    let symbol: String
    var number: Int? = nil
    @Environment(\.questionActions) private var actions
    @State private var loaded: Image?
    var body: some View {
        // The caller sets the size, never the picture (SPK-401): a filled wide photo reported its own
        // width, so an event tile grew wider than its slot, hung off the card and drew its panel
        // under the next tile. Color.clear takes exactly the offered size; the photo fills it, cut.
        // Decorative (the name is on the tile), and hidden so its uncut frame isn't the tile's.
        Color.clear.overlay { picture }.clipped().accessibilityHidden(true)
    }

    @ViewBuilder private var picture: some View {
        Group {
        if let loaded {
            loaded.resizable().aspectRatio(contentMode: .fill)
        } else if let number, actions.image != nil {
            IconTile(symbol: symbol).task(id: number) {
                guard let data = await actions.image?(number) else { return }
                if let image = await PictureDecode.image(data) { loaded = image }
            }
        } else if let url {
            AsyncImage(url: url) { phase in
                if let image = phase.image { image.resizable().aspectRatio(contentMode: .fill) } else { IconTile(symbol: symbol) }
            }
        } else {
            IconTile(symbol: symbol)
        }
        }
    }
}

struct IconTile: View {
    let symbol: String
    var body: some View {
        ZStack {
            LinearGradient(colors: [gold.opacity(0.30), gold.opacity(0.08)], startPoint: .topLeading, endPoint: .bottomTrailing)
            Image(systemName: symbol).font(.system(size: 34, weight: .semibold)).foregroundStyle(gold.opacity(0.9))
                .offset(y: -12)
        }
        .accessibilityHidden(true)
    }
}

struct PillButton: View {
    var title: String
    var icon: String
    var primary: Bool
    var iconOnly = false
    var action: () -> Void
    var body: some View {
        Button(action: action) {
            HStack(spacing: 5) {
                Image(systemName: icon).font(.system(size: 12, weight: .semibold))
                if !iconOnly { Text(title).cardFont(14, weight: .semibold).lineLimit(1) }
            }
            .padding(.horizontal, iconOnly ? 0 : 14).frame(minWidth: 34).frame(height: 34)
            .foregroundStyle(primary ? look.onAction : look.quietInk)
            .background(Capsule().fill(primary ? AnyShapeStyle(look.action) : AnyShapeStyle(look.quietFill)))
            .contentShape(Capsule())
        }
        .buttonStyle(.plain)
        .accessibilityLabel(title)
    }
}

// MARK: - P3 Compare: the pick first, runners-up beside each other

struct CompareCard: View {
    let card: ViewCard
    @Environment(\.openURL) private var openURL
    @Environment(\.cardFit) private var fit
    var body: some View {
        let options = card["options"].array
        let w = Int(card["winner"].double ?? 0)
        let others = options.enumerated().filter { $0.offset != w }.map(\.element)
        VStack(alignment: .leading, spacing: 12) {
            if let title = card["title"].string { Text(title).cardFont(13, weight: .semibold).foregroundStyle(.secondary) }
            if options.indices.contains(w) {
                let pick = options[w]
                VStack(alignment: .leading, spacing: 10) {
                    if let url = pick["photo_url"].url {
                        ArtifactPhoto(url: url, symbol: "bag.fill").frame(height: 120).frame(maxWidth: .infinity).clipped()
                            .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
                    }
                    HStack(spacing: 8) {
                        Label("MY PICK", systemImage: "star.fill").cardFont(11, weight: .bold).tracking(0.6)
                            .foregroundStyle(look.onAction).padding(.horizontal, 8).padding(.vertical, 4)
                            .background(Capsule().fill(gold))
                        Text(card["why"].string ?? "").cardFont(13).foregroundStyle(.secondary).lineLimit(2)
                    }
                    HStack(alignment: .firstTextBaseline) {
                        Text(pick["name"].string ?? "").cardFont(22, weight: .bold).lineLimit(2)
                        Spacer(minLength: 8)
                        if let price = pick["price"].string { Text(price).cardFont(22, weight: .bold).foregroundStyle(gold) }
                    }
                    let sub = [pick["sub"].string].compactMap { $0 } + pick["facts"].strings
                    if !sub.isEmpty { Text(sub.joined(separator: " · ")).cardFont(13).foregroundStyle(.secondary) }
                    if fit != .compact {
                        ForEach(card["reasons"].strings, id: \.self) { r in
                            Label { Text(r).cardFont(14) } icon: { Image(systemName: "checkmark").foregroundStyle(gold) }
                        }
                        if let caveat = card["caveat"].string { Text(caveat).cardFont(12.5).foregroundStyle(.secondary) }
                    }
                    if let url = pick["url"].url {
                        PillButton(title: "Open", icon: "arrow.up.right", primary: false) { openURL(url) }
                    }
                }
                .padding(14)
                .background(RoundedRectangle(cornerRadius: 18, style: .continuous).fill(look.capsHeaders ? gold.opacity(0.08) : look.well))
                .overlay(RoundedRectangle(cornerRadius: 18, style: .continuous)
                    .strokeBorder(look.capsHeaders ? gold.opacity(0.85) : look.hairline, lineWidth: look.capsHeaders ? 1.2 : 0.7))
            }
            if !others.isEmpty && fit != .compact {
                LazyVGrid(columns: [GridItem(.flexible(), spacing: 10, alignment: .top), GridItem(.flexible(), spacing: 10, alignment: .top)], spacing: 10) {
                    ForEach(Array(others.enumerated()), id: \.offset) { _, o in
                        Button { if let url = o["url"].url { openURL(url) } } label: {
                            VStack(alignment: .leading, spacing: 4) {
                                Text(o["name"].string ?? "").cardFont(15, weight: .semibold).lineLimit(2)
                                if let price = o["price"].string { Text(price).cardFont(15, weight: .bold) }
                                if let why = o["why"].string ?? o["sub"].string {
                                    Text(why).cardFont(12.5).foregroundStyle(.secondary).lineLimit(3)
                                }
                            }
                            .frame(maxWidth: .infinity, alignment: .leading).padding(12)
                            .background(RoundedRectangle(cornerRadius: 14, style: .continuous).fill(look.well))
                        }
                        .buttonStyle(.plain).disabled(o["url"].url == nil)
                    }
                }
            } else if !others.isEmpty {
                Text(others.compactMap { o in [o["name"].string, o["price"].string].compactMap { $0 }.joined(separator: " ") }.joined(separator: " · "))
                    .cardFont(13).foregroundStyle(.secondary).lineLimit(1)
            }
        }
    }
}

// MARK: - P5 Status tiles

struct StatusTilesCard: View {
    let card: ViewCard
    @Environment(\.cardFit) private var fit
    @Environment(\.openURL) private var openURL
    var body: some View {
        let items = card["items"].array
        let order: [String: Int] = ["needs_you": 0, "bad": 1, "warn": 2, "info": 3, "on": 4, "ok": 5, "off": 6]
        // Trouble first; among it a job that is stuck leads, because it's usually why the others missed
        // their runs (the cause sat last, under the jobs it held up).
        let rank = { (item: JSONValue) -> Int in StatusTile.word(for: item) == "Stuck" ? 0 : (order[item["state"].string ?? ""] ?? 9) + 1 }
        let sorted = items.enumerated().sorted { (rank($0.element), $0.offset) < (rank($1.element), $1.offset) }.map(\.element)
        VStack(alignment: .leading, spacing: 10) {
            // The app the facts came from, then what they are about ("Vercel · fieldnote-web"), as the designs head a card.
            let head = [card["source"].string, card["scope"].string].compactMap { $0 }.removingDuplicates()
            AppHeader(parts: head, source: card["source"].string)
            // Past four, or with names too long for half a row ("Codex usage threshold + reset alerts"
            // cut to "Codex usage thr…" in a tile), status reads as rows.
            let longNames = sorted.prefix(4).contains { ($0["name"].string ?? "").count > 22 }
            if items.count > 4 || longNames {
                // Past four, tiles turn into a wall of repeated state words ("Check" seven times):
                // one row each, what's wrong first, the state word at the end.
                let cap = fit == .compact ? 4 : 6
                // Every row in one state ("Needs a look" six times): say it once, under the heading,
                // and let the rows keep their width for their names.
                let states = Set(sorted.map { $0["state"].string ?? "" })
                let words = Set(sorted.map { StatusTile.word(for: $0) })
                let shared = states.count == 1 && words.count == 1 && sorted.allSatisfy { $0["value"].string == nil } ? states.first : nil
                if let shared, let word = words.first, !word.isEmpty {
                    Text(sorted.count == 2 ? "Both: \(word.lowercased())" : "All \(sorted.count): \(word.lowercased())")
                        .cardFont(13, weight: .semibold).foregroundStyle(StatusTile.color(shared)).padding(.top, -6)
                }
                VStack(spacing: 0) {
                    ForEach(Array(sorted.prefix(cap).enumerated()), id: \.offset) { n, item in
                        if n > 0 { Divider().overlay(look.hairline) }
                        StatusRow(item: item, sayState: shared == nil).onTapGesture { if let url = item["url"].url { openURL(url) } }
                    }
                }
                .padding(.horizontal, 12)
                .background(RoundedRectangle(cornerRadius: 16, style: .continuous).fill(look.well))
                if sorted.count > cap {
                    // The sort puts trouble first, so what's left is either all fine or said in the answer.
                    let rest = sorted.dropFirst(cap)
                    let fine = rest.allSatisfy { ["ok", "on", "off", "info"].contains($0["state"].string ?? "") }
                    Text(fine ? "\(rest.count) more, all fine" : "\(rest.count) more")
                        .cardFont(12.5).foregroundStyle(.secondary)
                }
            } else {
                // Two to a row, equal heights; an odd last tile takes the whole row (three tiles left a hole).
                PairGrid(count: min(sorted.count, 4), spacing: 10, leadSpans: true) { n in
                    StatusTile(item: sorted[n]).onTapGesture { if let url = sorted[n]["url"].url { openURL(url) } }
                }
            }
        }
    }
}

struct StatusTile: View {
    let item: JSONValue
    static func color(_ state: String?) -> Color {
        switch state {
        case "ok", "on": return look.good
        case "warn", "needs_you": return look.needsYou
        case "bad": return look.bad
        default: return .secondary
        }
    }
    /// The state word for one item: a deploy or build whose note says it failed reads "Failed", not
    /// "Down" (the site behind it may be up on the last good deploy).
    static func word(for item: JSONValue) -> String {
        let state = item["state"].string
        let note = item["note"].string ?? ""
        func says(_ re: String) -> Bool { note.range(of: re, options: [.regularExpression, .caseInsensitive]) != nil }
        if state == "bad" || state == "warn" {
            // A job's trouble in its own word: "Missed 9:00 AM run" is Missed, a run that never ends is Stuck.
            if says(#"\bfail"#) { return "Failed" }
            if says(#"\bmissed\b"#) { return "Missed" }
            if says(#"\b(stuck|running since|hung)\b"#) { return "Stuck" }
            // A server that still answers but is drowning is overloaded, not "Down".
            if says(#"\b(overload|overloaded|struggling|out of memory|memory nearly gone|load climbing)\b"#) { return "Overloaded" }
            // A scheduled job (its role is its schedule: "every 5m", "daily 9:30 AM") that stopped
            // running missed its runs; it isn't a server that's "Down".
            let role = item["role"].string ?? ""
            if role.range(of: #"\b(every|daily|hourly|weekly|monthly|nightly|\d+x)\b"#, options: [.regularExpression, .caseInsensitive]) != nil {
                return "Missed"
            }
        }
        return word(state)
    }
    /// The colour of the word the tile shows: "Missed" and "Failed" are red whether the agent said warn or bad.
    static func color(for item: JSONValue) -> Color {
        let state = item["state"].string
        guard state == "warn" || state == "bad", item["value"].string == nil else { return color(state) }
        switch word(for: item) { case "Failed", "Down", "Overloaded": return look.bad; case "Missed", "Stuck": return look.warn; default: return color(state) }
    }
    static func word(_ state: String?) -> String {
        ["ok": "OK", "on": "On", "off": "Off", "warn": "Needs a look", "bad": "Down", "needs_you": "Needs you", "info": "Info"][state ?? ""] ?? ""
    }
    var body: some View {
        let state = item["state"].string
        let loud = state == "needs_you" || state == "warn" || state == "bad"
        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 7) {
                Circle().fill(Self.color(for: item)).frame(width: 8, height: 8)
                Text(item["name"].string ?? "").cardFont(16, weight: .semibold).lineLimit(1)
                if loud, item["value"].string != nil {
                    // "8h" alone said nothing about what went wrong: the word rides beside the name.
                    Spacer(minLength: 4)
                    Text(Self.word(for: item)).cardFont(12.5, weight: .semibold).foregroundStyle(Self.color(for: item))
                        .lineLimit(1).fixedSize()
                }
            }
            if let role = item["role"].string { Text(role).cardFont(12.5).foregroundStyle(.secondary).lineLimit(1) }
            if let value = item["value"].string {
                Text(value).cardFont(26, weight: .bold).lineLimit(1).minimumScaleFactor(0.6).padding(.top, 2)
                if let unit = item["unit"].string { Text(unit).cardFont(12.5).foregroundStyle(.secondary).lineLimit(1) }
            } else {
                Text(Self.word(for: item)).cardFont(20, weight: .bold).foregroundStyle(loud ? Self.color(for: item) : .primary).padding(.top, 2)
            }
            let history = item["history"].doubles
            // A trend needs a handful of points; three drew a crude V that read as the opposite of the note.
            if history.count >= 5 { Spark(points: history, tint: loud ? Self.color(for: item) : gold).frame(height: 18) }
            if let note = item["note"].string { Text(note).cardFont(12.5).foregroundStyle(.secondary).lineLimit(2) }
        }
        .padding(12).frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .background(RoundedRectangle(cornerRadius: 16, style: .continuous).fill(loud ? Self.color(state).opacity(0.08) : look.well))
        .overlay(RoundedRectangle(cornerRadius: 16, style: .continuous).strokeBorder(loud ? Self.color(state).opacity(0.7) : look.hairline))
        .accessibilityElement(children: .combine)
    }
}

/// Cells two to a row with equal heights per row; an odd cell spans both columns: the last one, or
/// with `leadSpans` the first (a status card's trouble, sorted first, gets the wide tile).
struct PairGrid<Cell: View>: View {
    let count: Int
    var spacing: CGFloat = 10
    var leadSpans = false
    @ViewBuilder let cell: (Int) -> Cell
    var body: some View {
        let lead = leadSpans && count % 2 == 1
        Grid(alignment: .topLeading, horizontalSpacing: spacing, verticalSpacing: spacing) {
            if lead { GridRow { cell(0).gridCellColumns(2) } }
            ForEach(Array(stride(from: lead ? 1 : 0, to: count, by: 2)), id: \.self) { n in
                if n + 1 < count {
                    GridRow { cell(n); cell(n + 1) }
                } else {
                    GridRow { cell(n).gridCellColumns(2) }
                }
            }
        }
    }
}

/// One status as a row (cards with more than four): dot, name, the note under it, and the value or
/// state word at the end.
struct StatusRow: View {
    let item: JSONValue
    /// False when the card says the one state every row shares above the rows.
    var sayState = true
    var body: some View {
        let state = item["state"].string
        let loud = state == "needs_you" || state == "warn" || state == "bad"
        HStack(alignment: .center, spacing: 10) {
            Circle().fill(StatusTile.color(for: item)).frame(width: 8, height: 8)
            // A short figure ("38% CPU", "Missed") sits at the end; a long one ("9:31 AM yesterday last
            // run") took half the row and wrapped the name, so it joins the line under the name.
            let figure = [item["value"].string, item["unit"].string].compactMap({ $0 }).joined(separator: " ").nonEmpty
            let long = (figure?.count ?? 0) > 12
            VStack(alignment: .leading, spacing: 2) {
                Text(item["name"].string ?? "").cardFont(15, weight: .semibold).lineLimit(2)
                    .fixedSize(horizontal: false, vertical: true)   // a long job name wraps, never "Codex usage thresh…"
                if let note = [item["note"].string ?? item["role"].string, long ? figure : nil].compactMap({ $0 }).joined(separator: " · ").nonEmpty {
                    Text(note).cardFont(12.5).foregroundStyle(.secondary).lineLimit(2)
                }
            }
            Spacer(minLength: 8)
            if let trailing = (long ? nil : figure)
                ?? (sayState && state != "info" ? StatusTile.word(for: item) : nil) {   // "Info" said nothing
                Text(trailing)
                    .cardFont(13, weight: .semibold, digits: true)
                    .foregroundStyle(loud ? StatusTile.color(for: item) : .secondary).lineLimit(1).fixedSize()
            }
        }
        .padding(.vertical, 10)
        .frame(minHeight: 44)
        .accessibilityElement(children: .combine)
    }
}

private extension String { var nonEmpty: String? { isEmpty ? nil : self } }

/// A plain line through the points (no axes, no fill).
struct Spark: View {
    let points: [Double]
    var tint: Color = gold
    var body: some View {
        GeometryReader { geo in
            let lo = points.min() ?? 0, hi = points.max() ?? 1, span = max(hi - lo, 0.0001)
            Path { p in
                for (i, v) in points.enumerated() {
                    let pt = CGPoint(x: geo.size.width * CGFloat(i) / CGFloat(max(points.count - 1, 1)),
                                     y: geo.size.height * (1 - CGFloat((v - lo) / span)))
                    if i == 0 { p.move(to: pt) } else { p.addLine(to: pt) }
                }
            }
            .stroke(tint, style: StrokeStyle(lineWidth: 1.6, lineCap: .round, lineJoin: .round))
        }
        .accessibilityHidden(true)
    }
}

// MARK: - P8 Draft to approve

struct ArtifactDraftCard: View {
    let card: ViewCard
    @Environment(\.cardFit) private var fit
    static func icon(_ channel: String?) -> String {
        switch channel {
        case "email": return "envelope.fill"
        case "imessage", "sms", "whatsapp": return "message.fill"
        case "slack", "discord", "telegram": return "bubble.left.and.bubble.right.fill"
        case "x", "linkedin": return "text.bubble.fill"
        default: return "paperplane.fill"
        }
    }
    static func channelName(_ channel: String?) -> String {
        ["email": "Email", "imessage": "iMessage", "sms": "Text", "slack": "Slack", "discord": "Discord", "telegram": "Telegram",
         "x": "Post on X", "linkedin": "LinkedIn", "whatsapp": "WhatsApp"][channel ?? ""] ?? "Message"
    }
    var body: some View {
        // An email the server drew from a stored draft: the full email card (recipients, thread,
        // its own Send / Edit). Anything else (a text, a post, an older server): the plain draft.
        if let info = EmailCardInfo(card) { EmailCard(card: card, info: info) } else { plain }
    }
    private var plain: some View {
        let channel = card["channel"].string
        return VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 8) {
                Image(systemName: Self.icon(channel)).font(.system(size: 13, weight: .semibold)).foregroundStyle(gold)
                Text("\(Self.channelName(channel)) to \(card["to"].string ?? "")").cardFont(14, weight: .semibold).lineLimit(1)
                Spacer(minLength: 4)
                Text(card["revision"].double.map { "Draft \(Int($0))" } ?? "Draft").cardFont(12, weight: .semibold).foregroundStyle(gold)
            }
            if let from = card["send_as"].string { Text("From \(from)").cardFont(12.5).foregroundStyle(.secondary) }
            if let subject = card["subject"].string { Text(subject).cardFont(15, weight: .semibold) }
            Text(card["body"].string ?? "").cardFont(14.5).textSelection(.enabled)
                .lineLimit(fit == .compact ? 3 : nil).fixedSize(horizontal: false, vertical: true)
                .padding(12).frame(maxWidth: .infinity, alignment: .leading)
                .background(RoundedRectangle(cornerRadius: 14, style: .continuous).fill(look.well))
            if let changes = card["changes"].string { Text(changes).cardFont(12.5).foregroundStyle(.secondary) }
        }
    }
}

// MARK: - Opening music and places: ask once

/// Opens music and places in the user's chosen app. The first tap asks which app, with
/// "Remember my choice"; Settings can change or clear it. Set by the host (`ArtifactOpenerHost`).
public struct ArtifactOpener {
    var ask: (Pending) -> Void = { _ in }
    enum Pending: Identifiable { case play(JSONValue), maps(JSONValue)
        var id: String { switch self { case .play(let i): "p" + (i["name"].string ?? ""); case .maps(let i): "m" + (i["name"].string ?? "") } }
    }
    func play(_ item: JSONValue) { ask(.play(item)) }
    func maps(_ item: JSONValue) { ask(.maps(item)) }
}
private struct ArtifactOpenerKey: EnvironmentKey { static let defaultValue = ArtifactOpener() }
extension EnvironmentValues {
    var artifactOpener: ArtifactOpener {
        get { self[ArtifactOpenerKey.self] }
        set { self[ArtifactOpenerKey.self] = newValue }
    }
}

/// Wraps an artifact: opens straight away when a choice is saved, else shows the one-time chooser.
struct ArtifactOpenerHost<Content: View>: View {
    @ViewBuilder var content: Content
    @State private var pending: ArtifactOpener.Pending?
    @State private var remember = true
    @Environment(\.openURL) private var openURL

    var body: some View {
        content
            .environment(\.artifactOpener, ArtifactOpener(ask: { p in
                switch p {
                case .play(let item): if let app = OpenInPrefs.music(), let url = ArtifactLinks.music(item, app: app) { openURL(url) } else { pending = p }
                case .maps(let item): if let app = OpenInPrefs.maps(), let url = ArtifactLinks.maps(item, app: app) { openURL(url) } else { pending = p }
                }
            }))
            .sheet(item: $pending) { p in chooser(p) }
    }

    @ViewBuilder private func chooser(_ p: ArtifactOpener.Pending) -> some View {
        VStack(spacing: 14) {
            switch p {
            case .play(let item):
                Text("Open in Apple Music or Spotify?").font(.headline).multilineTextAlignment(.center)
                ForEach(MusicApp.allCases, id: \.self) { app in
                    choice(app.label) {
                        if remember { OpenInPrefs.setMusic(app) }
                        if let url = ArtifactLinks.music(item, app: app) { openURL(url) }
                    }
                }
            case .maps(let item):
                Text("Open in Apple Maps or Google Maps?").font(.headline).multilineTextAlignment(.center)
                ForEach(MapsApp.allCases, id: \.self) { app in
                    choice(app.label) {
                        if remember { OpenInPrefs.setMaps(app) }
                        if let url = ArtifactLinks.maps(item, app: app) { openURL(url) }
                    }
                }
            }
            Toggle("Remember my choice", isOn: $remember).font(.subheadline)
                .accessibilityIdentifier("artifact-remember-choice")
            Text("You can change this in Settings.").font(.footnote).foregroundStyle(.secondary)
        }
        .padding(22)
        .frame(minWidth: 300)
        #if os(iOS)
        .presentationDetents([.height(300)])
        .presentationDragIndicator(.visible)
        #endif
    }

    private func choice(_ title: String, _ go: @escaping () -> Void) -> some View {
        Button { pending = nil; go() } label: {
            Text(title).cardFont(16, weight: .semibold).frame(maxWidth: .infinity).frame(height: 44)
                .foregroundStyle(look.onAction).background(Capsule().fill(look.action))
        }
        .buttonStyle(.plain)
    }
}
