import XCTest

/// Drives the real native app (window, toolbar, menu bar and the page inside its WKWebView) the
/// way a person does. The app reuses a scripted backend the test run starts first
/// (UITests/fake_backend.py: answers "Echo: <message>"), so no model or network is needed.
///
/// xcodebuild passes TEST_RUNNER_ISLE_HOME and TEST_RUNNER_ISLE_PORT to this runner as
/// ISLE_HOME and ISLE_PORT; `make shell-ui-test` and CI set them.
final class IsleShellUITests: XCTestCase {
    var app: XCUIApplication!

    override func setUpWithError() throws {
        continueAfterFailure = false
        let env = ProcessInfo.processInfo.environment
        guard let home = env["ISLE_HOME"], let port = env["ISLE_PORT"] else {
            throw XCTSkip("Start UITests/fake_backend.py and set TEST_RUNNER_ISLE_HOME/PORT (make shell-ui-test)")
        }
        app = XCUIApplication()
        app.launchEnvironment["ISLE_HOME"] = home
        app.launchEnvironment["ISLE_PORT"] = port
        app.launch()
        XCTAssertTrue(app.windows.firstMatch.waitForExistence(timeout: 20), "no window")
        XCTAssertTrue(messageBox.waitForExistence(timeout: 60), "the chat page never loaded in the window")
    }

    override func tearDownWithError() throws {
        app?.terminate()
    }

    /// The page's message box (a <textarea aria-label="Message">) inside the web view.
    var messageBox: XCUIElement { app.webViews.textViews["Message"].firstMatch }

    func text(containing s: String) -> XCUIElement {
        app.webViews.staticTexts.containing(NSPredicate(format: "value CONTAINS %@ OR label CONTAINS %@", s, s))
            .firstMatch
    }

    func send(_ message: String) {
        // Typing needs the box to hold keyboard focus. If the app isn't frontmost (someone used the
        // Mac during the run), bring it back and click again instead of typing into nothing.
        var focused: Bool { messageBox.value(forKey: "hasKeyboardFocus") as? Bool ?? false }
        messageBox.click()
        for _ in 0..<3 where !focused {
            app.activate()
            messageBox.click()
        }
        XCTAssertTrue(focused, "the message box never got keyboard focus")
        messageBox.typeText(message + "\r")
    }

    func testWindowHasTheNativeToolbar() {
        let toolbar = app.toolbars.firstMatch
        XCTAssertTrue(toolbar.exists, "no native toolbar")
        XCTAssertTrue(toolbar.popUpButtons["permission-mode"].exists)
        XCTAssertTrue(toolbar.textFields["Chat title"].exists)
        // the page hides its own top bar inside the shell: no second "Chat title" field in the web view
        let pageTitle = app.webViews.textFields["Chat title"]
        XCTAssertFalse(pageTitle.exists && pageTitle.isHittable)
    }

    /// Every toolbar control must be clickable: none may sit under another (e.g. the centred title).
    func testToolbarControlsDoNotOverlap() {
        let toolbar = app.toolbars.firstMatch
        let controls = toolbar.descendants(matching: .any).allElementsBoundByIndex.filter {
            [.button, .popUpButton, .menuButton, .textField].contains($0.elementType) && !$0.frame.isEmpty
        }
        let described = controls.map { "\($0.elementType.rawValue) '\($0.label)' \($0.frame)" }
            .joined(separator: "\n")
        let window = app.windows.firstMatch.frame
        for (i, a) in controls.enumerated() {
            for b in controls[(i + 1)...] where a.frame.intersects(b.frame) {
                // a control inside a toolbar item group can contain its own button: only flag siblings
                if a.frame.contains(b.frame) || b.frame.contains(a.frame) { continue }
                XCTFail("toolbar controls overlap: '\(a.label)' \(a.frame) and '\(b.label)' \(b.frame) "
                        + "in a window \(window)\n\(described)")
            }
        }
    }

    func testSendingAMessageShowsTheReply() {
        send("hello from xcuitest")
        XCTAssertTrue(text(containing: "Echo: hello from xcuitest").waitForExistence(timeout: 30),
                      "the streamed reply never appeared")
    }

    func testNewChatFromTheMenuBarShortcut() {
        send("first chat")
        XCTAssertTrue(text(containing: "Echo: first chat").waitForExistence(timeout: 30))
        app.typeKey("n", modifierFlags: .command)
        let gone = NSPredicate(format: "exists == false")
        expectation(for: gone, evaluatedWith: text(containing: "Echo: first chat"))
        waitForExpectations(timeout: 10)
    }

    func testSettingsOpensWithCommandComma() {
        app.typeKey(",", modifierFlags: .command)
        XCTAssertTrue(app.webViews.buttons["Close"].waitForExistence(timeout: 10), "Settings did not open")
        app.webViews.buttons["Close"].click()
    }

    func testPermissionModeFromTheToolbarReachesThePage() {
        let popup = app.toolbars.popUpButtons["permission-mode"]
        XCTAssertTrue(popup.isEnabled)
        // A view inside an NSToolbarItem answers hit tests through its item, so XCUITest calls it
        // "not hittable" even when nothing covers it (testToolbarControlsDoNotOverlap checks that).
        // Click its centre the way a person would.
        popup.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.5)).click()
        let readOnlyItem = app.menuItems["Read-Only"]
        XCTAssertTrue(readOnlyItem.waitForExistence(timeout: 5), "the mode menu did not open")
        readOnlyItem.click()
        // the page saves the mode and sends its state back; the popup must still show it
        let readOnly = NSPredicate(format: "value == %@", "Read-Only")
        expectation(for: readOnly, evaluatedWith: popup)
        waitForExpectations(timeout: 10)
        send("which mode?")
        XCTAssertTrue(text(containing: "Echo: which mode?").waitForExistence(timeout: 30))
        XCTAssertEqual(popup.value as? String, "Read-Only", "the mode snapped back after the first message")
    }

    func testSidebarToggleShortcut() {
        let search = app.webViews.textFields["Search chats"]
        XCTAssertTrue(search.waitForExistence(timeout: 10))
        app.typeKey("s", modifierFlags: [.command, .control])
        expectation(for: NSPredicate(format: "isHittable == false"), evaluatedWith: search)
        waitForExpectations(timeout: 10)
        app.typeKey("s", modifierFlags: [.command, .control])
        expectation(for: NSPredicate(format: "isHittable == true"), evaluatedWith: search)
        waitForExpectations(timeout: 10)
    }

    /// A new chat shows the app's Atoll mark (the same art as the Dock icon) above the greeting.
    func testNewChatShowsTheAtollLogo() {
        app.typeKey("n", modifierFlags: .command)
        let logo = app.webViews.images["Isle"]
        XCTAssertTrue(logo.waitForExistence(timeout: 10), "the new-chat page has no Isle logo")
        XCTAssertGreaterThan(logo.frame.width, 40, "the logo is drawn too small")
        XCTAssertTrue(text(containing: "How can I help?").exists)
    }
}
