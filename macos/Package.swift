// swift-tools-version:5.10
// Isle's native macOS shell: a small AppKit app that runs the Python backend as a child
// process and shows the UI in a WKWebView with a real toolbar and menu bar.
import PackageDescription

let package = Package(
    name: "IsleShell",
    platforms: [.macOS(.v14)],
    targets: [
        .executableTarget(
            name: "IsleShell",
            path: "Sources/IsleShell",
            linkerSettings: [.linkedFramework("AppKit"), .linkedFramework("WebKit")]
        ),
        .testTarget(name: "IsleShellTests", dependencies: ["IsleShell"], path: "Tests/IsleShellTests"),
    ]
)
