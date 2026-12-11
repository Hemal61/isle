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

    func testBackendIsMarkedAsTheShells() {
        let env = Backend.environment(["PATH": "/usr/bin:/bin", "HOME": "/Users/x"])
        XCTAssertEqual(env["ISLE_OWNER"], "shell")  // /api/status then says owner: shell
        XCTAssertTrue(env["PATH"]!.hasSuffix("/usr/bin:/bin"))
        XCTAssertEqual(env["HOME"], "/Users/x")
    }

    func testStopNeverTouchesABackendItDidNotStart() {
        let b = Backend(paths: IslePaths.current(env: ["ISLE_HOME": "/tmp/isle-none"]), port: 1, projectDir: URL(fileURLWithPath: "/"))
        XCTAssertFalse(b.ownsBackend)
        b.stop()  // no process: nothing to signal
        XCTAssertNil(b.process)
    }
}

final class ShellStateTests: XCTestCase {
    func testPageStateIsRead() {
        let s = ShellState.parse(#"{"title":"Fix tests","model":"Qwen 27B","modelFit":"green","mode":"auto","ctx":42,"ctxLevel":"warm","workdir":"/tmp/w","rules":"2 rules","artifacts":true,"sidebar":false,"hasChat":true,"theme":"dark"}"#)
        XCTAssertEqual(s?.title, "Fix tests")
        XCTAssertEqual(s?.mode, "auto")
        XCTAssertEqual(s?.ctx, 42)
        XCTAssertEqual(s?.theme, "dark")
        XCTAssertEqual(s?.sidebar, false)
    }

    func testMissingOrOddFieldsFallBack() {
        let s = ShellState.parse(#"{"title":"T","ctx":250,"mode":7}"#)
        XCTAssertEqual(s?.title, "T")
        XCTAssertEqual(s?.ctx, 100)       // clamped
        XCTAssertEqual(s?.mode, "ask")    // wrong type: default
        XCTAssertNil(ShellState.parse("not json"))
    }

    func testDownloadsNeverOverwrite() throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        XCTAssertEqual(AppDelegate.freeDownloadURL(for: "a.txt", in: dir).lastPathComponent, "a.txt")
        try "x".write(to: dir.appendingPathComponent("a.txt"), atomically: true, encoding: .utf8)
        XCTAssertEqual(AppDelegate.freeDownloadURL(for: "a.txt", in: dir).lastPathComponent, "a 2.txt")
        XCTAssertEqual(AppDelegate.freeDownloadURL(for: "../../etc/passwd", in: dir).lastPathComponent, "passwd")
    }

    func testToolbarHasOneRowOfControls() {
        let bar = IsleToolbar()
        XCTAssertEqual(bar.toolbar.centeredItemIdentifiers, [IsleToolbar.titleID])
        for id in [IsleToolbar.modelID, IsleToolbar.modeID, IsleToolbar.contextID, IsleToolbar.refreshID, IsleToolbar.artifactsID] {
            XCTAssertNotNil(bar.toolbar(bar.toolbar, itemForItemIdentifier: id, willBeInsertedIntoToolbar: true))
        }
        var sent: [String] = []
        bar.command = { sent.append($0) }
        bar.refresh(); bar.toggleArtifacts(); bar.toggleSidebar(); bar.newChat()
        XCTAssertEqual(sent, ["refresh", "toggle-artifacts", "toggle-sidebar", "new-chat"])
    }
}
