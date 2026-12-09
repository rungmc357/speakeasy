import Foundation
import XCTest
@testable import SpeakeasyCore

/// SPK-738: Mac Settings speaks plain words. Env vars, config paths and `hermes …` commands live
/// only in the "Technical details" lines, and the Home Assistant tab is "Smart Home", not "Home".
final class SettingsWordsTests: XCTestCase {
    func testDefaultLinesCarryNoEngineerText() {
        for line in SettingsWords.plainLines {
            XCTAssertFalse(SettingsWords.isTechnical(line), line)
            for word in ["HASS_", ".env", "speakeasy_router", "auxiliary", "hermes voice", "token", "config"] {
                XCTAssertFalse(line.lowercased().contains(word.lowercased()), "\(word) in: \(line)")
            }
        }
    }

    func testTechnicalLinesKeepTheDetail() {
        XCTAssertTrue(SettingsWords.homeTechnical.contains("HASS_URL") && SettingsWords.homeTechnical.contains("HASS_TOKEN"))
        XCTAssertTrue(SettingsWords.routingTechnical.contains("auxiliary → speakeasy_router"))
        XCTAssertTrue(SettingsWords.routingTechnical.contains("hermes voice routing"))
        XCTAssertTrue(SettingsWords.unpairTechnical.contains("hermes voice revoke"))
        for line in [SettingsWords.homeTechnical, SettingsWords.routingTechnical, SettingsWords.unpairTechnical] {
            XCTAssertTrue(SettingsWords.isTechnical(line), line)
        }
    }

    func testSmartHomeTabIsNotHome() {
        XCTAssertEqual(SettingsWords.smartHomeTab, "Smart Home")
        XCTAssertNotEqual(SettingsWords.smartHomeSymbol, "house")
    }

    /// An older plugin's reason names the env var: show the plain line, keep the raw one for details.
    func testHomeReasonHidesEnvVars() {
        let old = "Hermes doesn't have Home Assistant set up (HASS_TOKEN)."
        XCTAssertEqual(SettingsWords.homeReason(old), SettingsWords.homeNotConnected)
        XCTAssertEqual(SettingsWords.homeReasonTechnical(old), old)
        XCTAssertEqual(SettingsWords.homeReason(""), SettingsWords.homeNotConnected)
        XCTAssertNil(SettingsWords.homeReasonTechnical(""))
        let plain = "Home Assistant didn't answer. Check that it's running."
        XCTAssertEqual(SettingsWords.homeReason(plain), plain)
        XCTAssertNil(SettingsWords.homeReasonTechnical(plain))
        XCTAssertTrue(SettingsWords.isTechnical("Run hermes voice revoke abc"))
        XCTAssertTrue(SettingsWords.isTechnical("Set OPENAI_API_KEY first"))
        XCTAssertFalse(SettingsWords.isTechnical("Ask Hermes to connect Home Assistant"))
    }

    /// The Settings pages' own string literals: the retired engineer lines are gone from default copy.
    func testSettingsSourceHasNoRetiredJargon() throws {
        let app = URL(fileURLWithPath: #filePath).deletingLastPathComponent()
            .deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("Sources/Speakeasy/App")
        let retired = ["HASS_URL and HASS_TOKEN in its .env", "Stored in your Hermes config under auxiliary",
                       "Revoke it on the server with hermes voice revoke", "case .home: return \"Home\"",
                       "case .home: return \"house\"", "Settings › Home."]
        var hits: [String] = []
        for name in ["SettingsView.swift", "HomeSettings.swift"] {
            let text = try String(contentsOf: app.appendingPathComponent(name), encoding: .utf8)
            for old in retired where text.contains(old) { hits.append("\(name): \(old)") }
        }
        XCTAssertEqual(hits, [])
    }
}
