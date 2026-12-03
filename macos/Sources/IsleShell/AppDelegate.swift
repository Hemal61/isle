import AppKit
import WebKit

final class AppDelegate: NSObject, NSApplicationDelegate, NSToolbarDelegate, WKNavigationDelegate {
    var window: NSWindow!
    var webView: WKWebView!
    var backend: Backend!
    private var quitting = false

    static let toggleSidebarID = NSToolbarItem.Identifier("isle.toggleSidebar")
    static let newChatID = NSToolbarItem.Identifier("isle.newChat")

    func applicationDidFinishLaunching(_ notification: Notification) {
        let paths = IslePaths.current()
        backend = Backend(paths: paths, port: paths.port(), projectDir: Self.projectDir())
        backend.onExit = { [weak self] code in
            DispatchQueue.main.async { self?.backendExited(code) }
        }
        NSApp.mainMenu = MainMenu.build(target: self)
        makeWindow()
        Task { @MainActor in
            switch await backend.start() {
            case .ready(let url): webView.load(URLRequest(url: url))
            case .failed(let reason): showError(reason)
            }
        }
        NSApp.activate(ignoringOtherApps: true)
    }

    /// The Isle project folder: ISLE_PROJECT, else the path written into Info.plist at build time.
    static func projectDir() -> URL {
        if let p = ProcessInfo.processInfo.environment["ISLE_PROJECT"], !p.isEmpty {
            return URL(fileURLWithPath: p)
        }
        if let p = Bundle.main.object(forInfoDictionaryKey: "IsleProjectDir") as? String, !p.isEmpty {
            return URL(fileURLWithPath: p)
        }
        return URL(fileURLWithPath: FileManager.default.currentDirectoryPath)
    }

    // MARK: window

    func makeWindow() {
        let config = WKWebViewConfiguration()
        config.websiteDataStore = .default()
        webView = WKWebView(frame: .zero, configuration: config)
        webView.navigationDelegate = self
        webView.setValue(false, forKey: "drawsBackground")  // no white flash before the page paints
        webView.allowsMagnification = false

        window = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 1320, height: 860),
            styleMask: [.titled, .closable, .miniaturizable, .resizable],
            backing: .buffered, defer: false)
        window.title = "Isle"
        window.titleVisibility = .hidden
        window.minSize = NSSize(width: 760, height: 520)
        window.setFrameAutosaveName("IsleMainWindow")  // standard window restoration of size and place
        window.contentView = webView
        let toolbar = NSToolbar(identifier: "IsleToolbar")
        toolbar.delegate = self
        toolbar.displayMode = .iconOnly
        window.toolbar = toolbar
        window.toolbarStyle = .unified
        window.center()
        window.makeKeyAndOrderFront(nil)
    }

    func toolbarDefaultItemIdentifiers(_ toolbar: NSToolbar) -> [NSToolbarItem.Identifier] {
        [Self.toggleSidebarID, Self.newChatID, .flexibleSpace]
    }

    func toolbarAllowedItemIdentifiers(_ toolbar: NSToolbar) -> [NSToolbarItem.Identifier] {
        [Self.toggleSidebarID, Self.newChatID, .flexibleSpace, .space]
    }

    func toolbar(_ toolbar: NSToolbar, itemForItemIdentifier id: NSToolbarItem.Identifier,
                 willBeInsertedIntoToolbar flag: Bool) -> NSToolbarItem? {
        let item = NSToolbarItem(itemIdentifier: id)
        switch id {
        case Self.toggleSidebarID:
            item.label = "Sidebar"
            item.toolTip = "Show or hide the sidebar (⌃⌘S)"
            item.image = NSImage(systemSymbolName: "sidebar.left", accessibilityDescription: "Toggle sidebar")
            item.action = #selector(toggleSidebar(_:))
        case Self.newChatID:
            item.label = "New Chat"
            item.toolTip = "New chat (⌘N)"
            item.image = NSImage(systemSymbolName: "square.and.pencil", accessibilityDescription: "New chat")
            item.action = #selector(newChat(_:))
        default:
            return nil
        }
        item.target = self
        item.isBordered = true
        return item
    }

    // MARK: commands (menu bar and toolbar both land here)

    func send(_ command: String) {
        guard let data = try? JSONSerialization.data(withJSONObject: [command]),
              let arg = String(data: data, encoding: .utf8) else { return }
        // arg is a JSON array, so the command is always a quoted string in the page
        webView?.evaluateJavaScript("window.isleCommand && window.isleCommand(\(arg)[0])")
    }

    @objc func newChat(_ sender: Any?) { send("new-chat") }
    @objc func toggleSidebar(_ sender: Any?) { send("toggle-sidebar") }
    @objc func openSettings(_ sender: Any?) { send("settings") }
    @objc func pageCommand(_ sender: NSMenuItem) {
        if let cmd = sender.representedObject as? String { send(cmd) }
    }
    @objc func showLog(_ sender: Any?) {
        NSWorkspace.shared.activateFileViewerSelecting([backend.paths.shellLog])
    }

    // MARK: lifecycle

    func backendExited(_ code: Int32) {
        if quitting { return }
        if webView.url == nil {
            showError("The backend stopped while starting (exit code \(code)).")
        } else {
            NSApp.terminate(nil)  // "Quit Isle" in the page stops the backend: the shell follows
        }
    }

    /// Quit even while a sheet is up (SIGTERM, logout): stop our backend, close the sheet, terminate.
    func quitNow() {
        quitting = true
        backend?.stop()
        if let sheet = window?.attachedSheet { window.endSheet(sheet) }
        NSApp.terminate(nil)
        DispatchQueue.main.asyncAfter(deadline: .now() + 3) { exit(0) }  // if AppKit still holds on
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }

    func applicationWillTerminate(_ notification: Notification) {
        quitting = true
        backend?.stop()  // only stops a backend this shell started
    }

    func showError(_ reason: String) {
        let alert = NSAlert()
        alert.alertStyle = .critical
        alert.messageText = "Isle couldn't start"
        alert.informativeText = reason + "\n\nThe log has the details."
        alert.addButton(withTitle: "Show Log")
        alert.addButton(withTitle: "Quit")
        alert.beginSheetModal(for: window) { [weak self] response in
            if response == .alertFirstButtonReturn { self?.showLog(nil) }
            NSApp.terminate(nil)
        }
    }

    // Links to other sites open in the default browser, not inside Isle.
    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        if let url = action.request.url, let host = url.host,
           !["127.0.0.1", "localhost"].contains(host), action.navigationType == .linkActivated {
            NSWorkspace.shared.open(url)
            decisionHandler(.cancel)
            return
        }
        decisionHandler(.allow)
    }
}
