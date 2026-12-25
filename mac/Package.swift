// swift-tools-version:5.7
import PackageDescription

let package = Package(
    name: "slopDrop",
    platforms: [.macOS(.v13)],
    targets: [.executableTarget(name: "slopDrop", path: "Sources/slopDrop")]
)
