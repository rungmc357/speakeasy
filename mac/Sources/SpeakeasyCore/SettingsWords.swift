import Foundation

/// SPK-738 / SPK-744: the one wording list for Settings on Mac and iPhone. Default copy is plain
/// words; anything an engineer needs (env vars, config paths, `hermes …` commands) lives only in
/// the `technical` lines, which the apps show inside a "Technical details" disclosure.
public enum SettingsWords {
    /// The Settings tab for Home Assistant. Not "Home": that's Speakeasy's main screen.
    public static let smartHomeTab = "Smart Home"
    /// Lightbulb, not `house`, which belongs to Home.
    public static let smartHomeSymbol = "lightbulb"

    /// Title of the disclosure that holds the engineer-only lines.
    public static let technicalDetails = "Technical details"

    // MARK: Smart Home

    /// Shown when Hermes has no Home Assistant connection.
    public static let homeNotConnected = "Home Assistant isn't connected to your Hermes yet."
    public static let homeSetUp = "Home control uses the Home Assistant connection your Hermes already has. Ask Hermes to connect Home Assistant, then come back here."
    public static let homeTechnical = "Hermes reads HASS_URL and HASS_TOKEN from its .env file."

    /// The server's reason, unless it names an env var, a config path or a command; older plugins
    /// say "…set up (HASS_TOKEN)." Those fall back to the plain line, and the raw reason goes into
    /// Technical details instead.
    public static func homeReason(_ reason: String) -> String {
        let trimmed = reason.trimmingCharacters(in: .whitespacesAndNewlines)
        return trimmed.isEmpty || isTechnical(trimmed) ? homeNotConnected : trimmed
    }

    /// The raw server reason when `homeReason` hid it, for Technical details.
    public static func homeReasonTechnical(_ reason: String) -> String? {
        let trimmed = reason.trimmingCharacters(in: .whitespacesAndNewlines)
        return isTechnical(trimmed) ? trimmed : nil
    }

    // MARK: Task routing (calls)

    public static let routingSaved = "Saved on your Hermes, so calls from every device use this model."
    public static let routingTechnical = "Also: `hermes voice routing` on the machine that runs Hermes. Stored in your Hermes config under auxiliary → speakeasy_router."

    // MARK: Unpair

    public static let unpairMessage = "This Mac forgets its sign-in to your Hermes. To remove it on Hermes' side too, ask Hermes to remove this Mac from its paired devices."
    public static let unpairTechnical = "This Mac's device token is kept in its Keychain. To revoke it on the server: hermes voice devices, then hermes voice revoke <id>."

    /// True for engineer-only text: env-var names, config paths, `.env`, or a `hermes …` command.
    public static func isTechnical(_ text: String) -> Bool {
        if text.contains(".env") || text.contains("auxiliary →") || text.contains("speakeasy_router") { return true }
        if text.range(of: #"\bhermes [a-z]+ [a-z]+"#, options: .regularExpression) != nil { return true }
        // SHOUTY_SNAKE names like HASS_TOKEN or OPENAI_API_KEY.
        return text.range(of: #"\b[A-Z][A-Z0-9]*_[A-Z0-9_]+\b"#, options: .regularExpression) != nil
    }

    /// Every default-copy line, for tests and for the iPhone to reuse.
    public static let plainLines = [smartHomeTab, homeNotConnected, homeSetUp, routingSaved, unpairMessage]
}
