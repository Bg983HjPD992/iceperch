// swift-tools-version: 6.0
// PROTOCOL.md in Swift, kept out of the app target so it can be tested on the Mac with `swift test`.
import PackageDescription

let package = Package(
    name: "IceperchKit",
    platforms: [.iOS("17.0"), .macOS("14.0")],
    products: [
        .library(name: "IceperchProtocol", targets: ["IceperchProtocol"]),
    ],
    targets: [
        .target(name: "IceperchProtocol"),
        .testTarget(name: "IceperchProtocolTests", dependencies: ["IceperchProtocol"]),
    ]
)
