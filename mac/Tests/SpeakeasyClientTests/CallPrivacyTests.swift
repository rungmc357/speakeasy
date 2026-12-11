import XCTest
import SpeakeasyCore
@testable import SpeakeasyClient

#if DEBUG
final class CallPrivacyTests: XCTestCase {
    @MainActor private final class Surface: VoiceSurface {
        var isVisible = false
        var onEscape: (() -> Void)?
        var onAllSpaces = false
        func show() {}
        func hide() {}
        func focus() {}
        func setNeedsResize() {}
    }

    private final class Transport: CallTransport {
        var onMessage: ((Data) -> Void)?
        var onChannelOpen: (() -> Void)?
        var onChannelClosed: (() -> Void)?
        var onConnectionFailed: (() -> Void)?
        var onAudioFormatChanged: (() -> Void)?
        var isAudioHeld = false
        var log: [String] = []
        func send(json object: [String: Any]) -> Bool { log.append(object["type"] as? String ?? "unknown"); return true }
        func setMicEnabled(_ enabled: Bool) { log.append(enabled ? "on" : "off") }
        func setRemoteAudioEnabled(_ enabled: Bool) {}
        func audioLevels(_ completion: @escaping (Double, Double) -> Void) {}
        func micProbe(_ completion: @escaping (Double?, Int?) -> Void) {}
        func callStats(_ completion: @escaping (CallStatsSample) -> Void) {}
        func holdAudio() { isAudioHeld = true }
        func releaseAudio() { isAudioHeld = false }
        func close() {}
    }

    @MainActor private func client() -> NativeVoiceClient {
        let client = NativeVoiceClient(config: AppConfig(serverURL: nil, deviceToken: nil)) { _ in Surface() }
        client.showPreview(VoiceState(), workExpanded: false)
        client.dispatch(.startRequested)
        return client
    }

    @MainActor func testEndCutsInputBeforeCloseAndNeverResumes() async {
        for mode in ["live", "pause", "repair"] {
            let client = client(), transport = Transport()
            client.dispatch(.sessionAdmitted(interactionID: "vi_example"))
            client.dispatch(.sessionStarted)
            client.installCallFixture(transport, repairing: mode == "repair")
            if mode != "live" { client.dispatch(.pauseRequested) }
            client.end()
            guard case .ending = client.model.state.phase else { return XCTFail(mode) }
            client.end()
            client.dispatch(.pauseFailed("late"))
            XCTAssertEqual(transport.log, ["on", "off", "session.close"], mode)
            XCTAssertFalse(client.model.state.localAudioEnabled)
            client.dispatch(.endTimedOut)
            client.dispatch(.resumeRequested)
            XCTAssertEqual(client.model.state.phase, .ended(.incomplete))
        }
    }

    @MainActor func testMuteUnmuteCancelsConnectingListenerAndDropsLateWords() async {
        let client = client(), transport = Transport(), listener = EarlyCapture()
        listener.onPartial = { _ in XCTFail("cancelled listener delivered words") }
        client.installCallFixture(transport, listener: listener)
        client.dispatch(.earlyListening(true))
        client.dispatch(.earlyHeard("draft"))
        XCTAssertEqual(client.model.state.earlyHeard, "draft")
        client.setMicMuted(true)
        XCTAssertNil(listener.onPartial)
        client.setMicMuted(false)
        client.dispatch(.earlyHeard("late"))
        XCTAssertEqual(client.model.state.earlyHeard, "")
        XCTAssertFalse(client.model.state.earlyListening)
        XCTAssertEqual(transport.log, ["off", "on"])
        let words = await listener.finish()
        XCTAssertEqual(words, "")
        client.end()
    }

    func testQueuedRelayFrameCannotCrossMuteEvenAfterUnmute() {
        var gate = RelayCallEngine.MicGate()
        let queued = gate.epoch
        XCTAssertTrue(gate.accepts(queued))
        gate.set(false)
        XCTAssertFalse(gate.accepts(queued))
        gate.set(true)
        XCTAssertFalse(gate.accepts(queued))
        XCTAssertTrue(gate.accepts(gate.epoch))
    }
}
#endif
