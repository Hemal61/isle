import XCTest
@testable import IsleShell

final class BackendTests: XCTestCase {
    func testTokenGoesInTheFragmentOnly() {
        let url = Backend.pageURL(base: URL(string: "http://127.0.0.1:8775")!, token: "abc")
        XCTAssertEqual(url.absoluteString, "http://127.0.0.1:8775/?shell=1#t=abc")
        XCTAssertEqual(url.query, "shell=1")
        XCTAssertEqual(url.fragment, "t=abc")
    }

    func testCommandMatchesTheLauncherWithoutItsWindow() {
        XCTAssertEqual(Backend.command(port: 8770), ["uv", "run", "--offline", "isle", "--no-window", "--port", "8770"])
    }

    func testPortAndHomeFollowTheEnvironment() throws {
        let tmp = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: tmp, withIntermediateDirectories: true)
        let paths = IslePaths.current(env: ["ISLE_HOME": tmp.path])
        XCTAssertEqual(paths.home.path, tmp.path)
        XCTAssertEqual(paths.port(env: [:]), 8770)
        try #"{"port": 8899}"#.write(to: paths.config, atomically: true, encoding: .utf8)
        XCTAssertEqual(paths.port(env: [:]), 8899)
        XCTAssertEqual(paths.port(env: ["ISLE_PORT": "8775"]), 8775)
        XCTAssertNil(paths.readToken())
        try " tok \n".write(to: paths.tokenFile, atomically: true, encoding: .utf8)
        XCTAssertEqual(paths.readToken(), "tok")
    }
}
