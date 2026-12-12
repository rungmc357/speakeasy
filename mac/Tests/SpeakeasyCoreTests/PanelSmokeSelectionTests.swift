#if DEBUG
import XCTest
@testable import SpeakeasyCore

// Debug only, like PanelSmokeSelection itself (SPK-650): `swift test -c release` compiles this file to nothing.
final class PanelSmokeSelectionTests: XCTestCase {
    private typealias Case = PanelSmokeSelection.Case
    private let regular: [Case] = [.workScroll, .workStatus, .transcriptScroll, .drag, .ended, .lookAtThis, .dropAnytime]

    private func assertRejects(_ only: String?, snapshotDir: String? = nil,
                               _ expected: PanelSmokeSelection.ValidationError,
                               file: StaticString = #filePath, line: UInt = #line) {
        XCTAssertThrowsError(try PanelSmokeSelection.resolve(only: only, snapshotDir: snapshotDir),
                             "\(String(describing: only)), \(String(describing: snapshotDir))", file: file, line: line) {
            XCTAssertEqual($0 as? PanelSmokeSelection.ValidationError, expected, file: file, line: line)
        }
    }

    func testUnsetPreservesDefaultCasesWithoutSnapshots() throws {
        XCTAssertEqual(try PanelSmokeSelection.resolve(only: nil, snapshotDir: nil), regular)
    }

    func testUnsetIncludesSnapshotsWithDirectory() throws {
        XCTAssertEqual(try PanelSmokeSelection.resolve(only: nil, snapshotDir: "out"), regular + [.snapshots])
    }

    /// main ran the whole harness and then failed on the first PNG aimed at `/`. Skipping the snapshots
    /// instead would print "panel-smoke ok" with none written.
    func testBlankDirectoryIsRejectedWhateverTheSelection() {
        for directory in ["", "  ", " \n"] {
            for only: String? in [nil, "drop-anytime", "look-at-this,ended", "snapshots", "drag,snapshots"] {
                assertRejects(only, snapshotDir: directory, .blankSnapshotDirectory)
            }
        }
    }

    func testExplicitEmptySelectionIsRejected() {
        for value in ["", ",", ",,,", "  \n", " , "] {
            assertRejects(value, .emptySelection)
        }
    }

    /// main ran exactly this for `SPEAKEASY_PANEL_SMOKE_ONLY=drop-anytime`, with or without a snapshot directory.
    func testDropAnytimeAloneRunsOnlyTheDropCheck() throws {
        for directory: String? in [nil, "out"] {
            XCTAssertEqual(try PanelSmokeSelection.resolve(only: "drop-anytime", snapshotDir: directory), [.dropAnytime])
        }
    }

    /// The names are the interface: CONTRIBUTING and the harness comment spell them out.
    func testCaseNamesInRunOrder() {
        XCTAssertEqual(Case.allCases.map(\.rawValue),
                       ["work-scroll", "work-status", "transcript-scroll", "drag", "ended", "look-at-this", "drop-anytime", "snapshots"])
    }

    func testUnknownOnlySelectionIsRejected() {
        assertRejects("bogus", .unknownCases(["bogus"]))
    }

    func testMixedUnknownSelectionIsRejected() {
        assertRejects("drag,bogus", .unknownCases(["bogus"]))
    }

    func testExplicitSnapshotsRequiresDirectory() {
        assertRejects("snapshots", .snapshotsRequireDirectory)
        assertRejects("drag,snapshots", .snapshotsRequireDirectory)
    }

    func testSnapshotsWithDirectoryIsExecutable() throws {
        XCTAssertEqual(try PanelSmokeSelection.resolve(only: "snapshots", snapshotDir: "out"), [.snapshots])
    }

    func testExplicitSubsetRunsInRunOrderWithoutDuplicates() throws {
        XCTAssertEqual(try PanelSmokeSelection.resolve(only: "ended,drag,ended", snapshotDir: nil), [.drag, .ended])
    }

    func testSpacesAndLetterCaseAreIgnored() throws {
        XCTAssertEqual(try PanelSmokeSelection.resolve(only: " Look-At-This, drag ,", snapshotDir: nil), [.drag, .lookAtThis])
    }

    func testEachRegularCaseIsExecutableWithoutDirectory() throws {
        for smokeCase in regular {
            XCTAssertEqual(try PanelSmokeSelection.resolve(only: smokeCase.rawValue, snapshotDir: nil), [smokeCase])
        }
    }

    /// What the person at the terminal reads after `panel-smoke FAILED: `.
    func testEachRejectionSaysWhatToChange() {
        typealias E = PanelSmokeSelection.ValidationError
        XCTAssertEqual(E.emptySelection.description, "SPEAKEASY_PANEL_SMOKE_ONLY must select at least one case")
        XCTAssertEqual(E.unknownCases(["bogus", "alpha"]).description,
                       "Unknown panel-smoke cases: alpha, bogus (known: work-scroll, work-status, transcript-scroll, "
                       + "drag, ended, look-at-this, drop-anytime, snapshots)")
        XCTAssertEqual(E.snapshotsRequireDirectory.description, "The snapshots case requires --snapshot-dir DIR")
        XCTAssertEqual(E.blankSnapshotDirectory.description, "--snapshot-dir is blank: give a directory or leave it out")
    }
}
#endif
