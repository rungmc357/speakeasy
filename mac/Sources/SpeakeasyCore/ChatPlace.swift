import Foundation

/// SPK-642: where a Telegram or Discord chat lives, so a row leads with the place the person knows
/// ("Errands", "#research › Q3 plan", a DM's person) instead of the session's auto title ("Freezer
/// life of lemon curd"), which becomes the smaller line. Plugins from build 102 send `place_name`,
/// `place_detail` and `platform` on chats-API entries; older plugins send none and nothing changes.
public struct ChatPlace: Equatable, Sendable, Hashable {
    /// What the row leads with. Never empty.
    public var name: String
    /// The small context line: "Telegram", "Discord · Lantern Works", "Telegram · Direct message".
    public var detail: String
    /// `telegram` / `discord`.
    public var platform: String

    public init(name: String, detail: String, platform: String) {
        self.name = name; self.detail = detail; self.platform = platform
    }

    /// The place on a chats-API entry; nil when the chat has no name of its own (rows keep the title).
    public init?(json o: [String: Any]) {
        guard let name = Self.clean(o["place_name"], max: 80) else { return nil }
        let platform = Self.clean(o["platform"], max: 30)?.lowercased() ?? (Self.clean(o["source"], max: 30) ?? "").lowercased()
        self.init(name: name, detail: Self.clean(o["place_detail"], max: 80) ?? Self.platformName(platform), platform: platform)
    }

    /// "Telegram", "Discord"; the raw id title-cased for anything else.
    public static func platformName(_ platform: String) -> String {
        switch platform.lowercased() {
        case "telegram": return "Telegram"
        case "discord": return "Discord"
        case "": return ""
        default: return platform.prefix(1).uppercased() + platform.dropFirst()
        }
    }

    /// The SF Symbol for the platform (never an emoji).
    public var symbol: String { Self.symbol(platform) }
    public static func symbol(_ platform: String) -> String {
        switch platform.lowercased() {
        case "telegram": return "paperplane.fill"
        case "discord": return "number"
        default: return "bubble.left.fill"
        }
    }

    /// The topic line under the place: the session's title, unless it only repeats the place.
    public func topic(_ title: String) -> String? {
        let t = title.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !t.isEmpty, t != "Untitled conversation" else { return nil }
        let norm = { (s: String) in s.lowercased().filter { $0.isLetter || $0.isNumber } }
        return norm(t) == norm(name) ? nil : t
    }

    /// Said or read as one phrase: "Errands on Telegram".
    public var spoken: String { "\(name) on \(Self.platformName(platform))" }

    private static func clean(_ raw: Any?, max: Int) -> String? {
        guard let s = raw as? String else { return nil }
        let one = s.split(whereSeparator: \.isNewline).joined(separator: " ").trimmingCharacters(in: .whitespaces)
        return one.isEmpty ? nil : String(one.prefix(max))
    }
}
