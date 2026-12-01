// swift-tools-version: 6.0
import PackageDescription

// The shared Speakeasy libraries for apps that depend on this repo by URL (the iPhone/iPad app).
// SpeakeasyCore is pure logic; SpeakeasyClient is the server API, WebRTC call engine, call client
// and panel model. They build for macOS and iOS. The Mac app itself builds from mac/Package.swift; keep the
// two dependency lists in step (the iPhone app pins this file's commit, SPK-650).
let package = Package(
    name: "Speakeasy",
    platforms: [.macOS(.v14), .iOS(.v17), .visionOS(.v2)],
    products: [
        .library(name: "SpeakeasyCore", targets: ["SpeakeasyCore"]),
        .library(name: "SpeakeasyClient", targets: ["SpeakeasyClient"]),
    ],
    dependencies: [
        .package(url: "https://github.com/stasel/WebRTC.git", exact: "153.0.0"),
        // iPhone, iPad and Vision Pro: the same WebRTC, built by LiveKit (kept in step with
        // mac/Package.swift). Class names carry an LK prefix; SpeakeasyClient/WebRTCNames.swift maps them back.
        .package(url: "https://github.com/livekit/webrtc-xcframework.git", exact: "150.7871.03"),
    ],
    targets: [
        .target(name: "SpeakeasyCore", path: "mac/Sources/SpeakeasyCore"),
        .target(name: "SpeakeasyClient", dependencies: [
            "SpeakeasyCore",
            .product(name: "WebRTC", package: "WebRTC", condition: .when(platforms: [.macOS])),
            .product(name: "LiveKitWebRTC", package: "webrtc-xcframework", condition: .when(platforms: [.iOS, .visionOS])),
        ], path: "mac/Sources/SpeakeasyClient"),
    ],
    swiftLanguageModes: [.v5]
)
