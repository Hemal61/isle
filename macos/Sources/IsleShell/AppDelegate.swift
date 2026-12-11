import AppKit
import WebKit

final class AppDelegate: NSObject, NSApplicationDelegate, WKNavigationDelegate, WKUIDelegate,
                         WKScriptMessageHandler, WKDownloadDelegate {
    var window: NSWindow!
    var webView: WKWebView!
    var backend: Backend!
    let bar = IsleToolbar()
    private var quitting = false

    func applicationDidFinishLaunching(_ notification: Notification) {
        let paths = IslePaths.current()
        backend = Backend(paths: paths, port: paths.port(), projectDir: Self.projectDir())
        backend.onExit = { [weak self] code in
            DispatchQueue.main.async { self?.backendExited(code) }
        }
        NSApp.mainMenu = MainMenu.build(target: self)
        makeWindow()
        DebugControl.installIfAsked(self)
        Task { @MainActor in await startBackend(retryAfterRollback: true) }
        NSApp.activate(ignoringOtherApps: true)
    }

    /// Start (or reuse) the backend. The first start after a self-update is a health check, the same
    /// as the pywebview launcher's: if it fails, roll the code back to the last good tag and try once more.
    @MainActor func startBackend(retryAfterRollback: Bool) async {
        let pending = backend.paths.home.appendingPathComponent("self-updates/pending")
        switch await backend.start() {
        case .ready(let url):
            try? FileManager.default.removeItem(at: pending)
            webView.load(URLRequest(url: url))
        case .failed(let reason):
            if retryAfterRollback, FileManager.default.fileExists(atPath: pending.path), rollBack() {
                await startBackend(retryAfterRollback: false)
            } else {
                showError(reason)
            }
        }
    }

    /// Runs rollback.sh (a copy lives in the app bundle, so a broken update can't break it).
    func rollBack() -> Bool {
        backend.stop()
        let script = Bundle.main.url(forResource: "rollback", withExtension: "sh")
            ?? backend.projectDir.appendingPathComponent("launcher/rollback.sh")
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/bin/bash")
        p.arguments = [script.path, backend.projectDir.path, backend.paths.home.path]
        guard (try? p.run()) != nil else { return false }
        p.waitUntilExit()
        return p.terminationStatus == 0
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
        // Tell the page it is inside the shell before any of its scripts run: it hides its own
        // top bar and sidebar header, and sends its toolbar state here.
        let flag = "document.documentElement.classList.add('shell');"
            + "try { sessionStorage.setItem('isle-shell', '1'); } catch (e) {}"
        config.userContentController.addUserScript(
            WKUserScript(source: flag, injectionTime: .atDocumentStart, forMainFrameOnly: true))
        config.userContentController.add(WeakHandler(self), name: "isle")
        webView = WKWebView(frame: .zero, configuration: config)
        webView.navigationDelegate = self
        webView.uiDelegate = self
        webView.setValue(false, forKey: "drawsBackground")  // no white flash before the page paints
        webView.allowsMagnification = false

        window = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 1320, height: 860),
            styleMask: [.titled, .closable, .miniaturizable, .resizable],
            backing: .buffered, defer: false)
        window.title = "Isle"
        window.titleVisibility = .hidden  // the chat title is the centred toolbar item
        window.minSize = NSSize(width: 760, height: 520)
        window.setFrameAutosaveName("IsleMainWindow")  // standard window restoration of size and place
        window.contentView = webView
        bar.command = { [weak self] in self?.send($0) }
        bar.set = { [weak self] key, value in self?.setInPage(key, value) }
        window.toolbar = bar.toolbar
        window.toolbarStyle = .unified
        if !window.setFrameUsingName("IsleMainWindow") { window.center() }  // first launch: centred
        window.makeKeyAndOrderFront(nil)
    }

    // MARK: page → shell

    func userContentController(_ controller: WKUserContentController, didReceive message: WKScriptMessage) {
        // Only our own page (on this Mac) may drive the toolbar.
        guard message.frameInfo.isMainFrame, message.frameInfo.securityOrigin.host == "127.0.0.1",
              let json = message.body as? String, let state = ShellState.parse(json) else { return }
        bar.apply(state)
        window.title = state.title.isEmpty ? "Isle" : state.title  // Window menu and Mission Control
        // An explicit Light or Dark choice in Isle's Settings also sets the toolbar; Auto follows macOS.
        let want: NSAppearance? = switch state.theme {
        case "light": NSAppearance(named: .aqua)
        case "dark": NSAppearance(named: .darkAqua)
        default: nil
        }
        if window.appearance?.name != want?.name { window.appearance = want }
    }

    // MARK: commands (menu bar and toolbar both land here)

    func send(_ command: String) {
        guard let data = try? JSONSerialization.data(withJSONObject: [command]),
              let arg = String(data: data, encoding: .utf8) else { return }
        // arg is a JSON array, so the command is always a quoted string in the page
        webView?.evaluateJavaScript("window.isleCommand && window.isleCommand(\(arg)[0])")
    }

    /// Set a value in the page (the chat title, the permission mode), JSON-quoted.
    func setInPage(_ key: String, _ value: String) {
        guard let data = try? JSONSerialization.data(withJSONObject: [key, value]),
              let args = String(data: data, encoding: .utf8) else { return }
        webView?.evaluateJavaScript("window.isleShellSet && window.isleShellSet(...\(args))")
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

    // MARK: navigation, downloads and page dialogs

    // Links to other sites open in the default browser, not inside Isle.
    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        if action.shouldPerformDownload { decisionHandler(.download); return }
        if let url = action.request.url, let host = url.host,
           !["127.0.0.1", "localhost"].contains(host), action.navigationType == .linkActivated {
            NSWorkspace.shared.open(url)
            decisionHandler(.cancel)
            return
        }
        decisionHandler(.allow)
    }

    func webView(_ webView: WKWebView, navigationAction: WKNavigationAction, didBecome download: WKDownload) {
        download.delegate = self
    }

    func webView(_ webView: WKWebView, navigationResponse: WKNavigationResponse, didBecome download: WKDownload) {
        download.delegate = self
    }

    /// Downloads (an artifact's Download button) go to ~/Downloads, never overwriting a file.
    func download(_ download: WKDownload, decideDestinationUsing response: URLResponse,
                  suggestedFilename: String, completionHandler: @escaping (URL?) -> Void) {
        completionHandler(Self.freeDownloadURL(for: suggestedFilename))
    }

    func downloadDidFinish(_ download: WKDownload) {
        if let url = download.progress.fileURL { NSWorkspace.shared.activateFileViewerSelecting([url]) }
    }

    static func freeDownloadURL(for name: String,
                                in dir: URL = FileManager.default.urls(for: .downloadsDirectory, in: .userDomainMask)[0]) -> URL {
        let safe = (name as NSString).lastPathComponent.isEmpty ? "download" : (name as NSString).lastPathComponent
        var url = dir.appendingPathComponent(safe)
        let stem = (safe as NSString).deletingPathExtension, ext = (safe as NSString).pathExtension
        var n = 2
        while FileManager.default.fileExists(atPath: url.path) {
            url = dir.appendingPathComponent(ext.isEmpty ? "\(stem) \(n)" : "\(stem) \(n).\(ext)")
            n += 1
        }
        return url
    }

    // target=_blank links: open outside Isle.
    func webView(_ webView: WKWebView, createWebViewWith configuration: WKWebViewConfiguration,
                 for action: WKNavigationAction, windowFeatures: WKWindowFeatures) -> WKWebView? {
        if let url = action.request.url { NSWorkspace.shared.open(url) }
        return nil
    }

    // alert(), confirm() and prompt() show as native sheets (a WKWebView shows nothing without these).
    func webView(_ webView: WKWebView, runJavaScriptAlertPanelWithMessage message: String,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping () -> Void) {
        let a = NSAlert()
        a.messageText = message
        a.addButton(withTitle: "OK")
        a.beginSheetModal(for: window) { _ in completionHandler() }
    }

    func webView(_ webView: WKWebView, runJavaScriptConfirmPanelWithMessage message: String,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping (Bool) -> Void) {
        let a = NSAlert()
        a.messageText = message
        a.addButton(withTitle: "OK")
        a.addButton(withTitle: "Cancel")
        a.beginSheetModal(for: window) { completionHandler($0 == .alertFirstButtonReturn) }
    }

    func webView(_ webView: WKWebView, runJavaScriptTextInputPanelWithPrompt prompt: String,
                 defaultText: String?, initiatedByFrame frame: WKFrameInfo,
                 completionHandler: @escaping (String?) -> Void) {
        let a = NSAlert()
        a.messageText = prompt
        let field = NSTextField(frame: NSRect(x: 0, y: 0, width: 360, height: 24))
        field.stringValue = defaultText ?? ""
        a.accessoryView = field
        a.addButton(withTitle: "OK")
        a.addButton(withTitle: "Cancel")
        a.window.initialFirstResponder = field
        a.beginSheetModal(for: window) { completionHandler($0 == .alertFirstButtonReturn ? field.stringValue : nil) }
    }

    // <input type=file> (Attach, ⌘O): the standard open panel.
    func webView(_ webView: WKWebView, runOpenPanelWith parameters: WKOpenPanelParameters,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping ([URL]?) -> Void) {
        let panel = NSOpenPanel()
        panel.allowsMultipleSelection = parameters.allowsMultipleSelection
        panel.canChooseDirectories = parameters.allowsDirectories
        panel.canChooseFiles = true
        panel.beginSheetModal(for: window) { completionHandler($0 == .OK ? panel.urls : nil) }
    }
}

/// WKUserContentController keeps its handlers alive; this breaks the cycle with the app delegate.
final class WeakHandler: NSObject, WKScriptMessageHandler {
    weak var target: WKScriptMessageHandler?
    init(_ target: WKScriptMessageHandler) { self.target = target }
    func userContentController(_ c: WKUserContentController, didReceive message: WKScriptMessage) {
        target?.userContentController(c, didReceive: message)
    }
}
