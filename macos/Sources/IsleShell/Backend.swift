import Foundation

/// Where Isle keeps its data, the same rule as the Python side (`ISLE_HOME`, else Application Support).
struct IslePaths {
    let home: URL
    var tokenFile: URL { home.appendingPathComponent("session-token") }
    var logDir: URL { home.appendingPathComponent("logs") }
    var shellLog: URL { logDir.appendingPathComponent("shell-backend.log") }
    var config: URL { home.appendingPathComponent("config.json") }

    static func current(env: [String: String] = ProcessInfo.processInfo.environment) -> IslePaths {
        if let custom = env["ISLE_HOME"], !custom.isEmpty {
            return IslePaths(home: URL(fileURLWithPath: (custom as NSString).expandingTildeInPath))
        }
        let support = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
        return IslePaths(home: support.appendingPathComponent("Isle"))
    }

    /// The UI port: ISLE_PORT, else config.json's "port", else 8770.
    func port(env: [String: String] = ProcessInfo.processInfo.environment) -> Int {
        if let p = env["ISLE_PORT"].flatMap(Int.init) { return p }
        if let data = try? Data(contentsOf: config),
           let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
           let p = obj["port"] as? Int {
            return p
        }
        return 8770
    }

    func readToken() -> String? {
        guard let raw = try? String(contentsOf: tokenFile, encoding: .utf8) else { return nil }
        let t = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        return t.isEmpty ? nil : t
    }
}

/// Runs (or reuses) the Python backend. Only a backend this shell started is ever stopped.
final class Backend {
    enum Outcome { case ready(URL), failed(String) }

    let paths: IslePaths
    let port: Int
    let projectDir: URL
    private(set) var process: Process?
    var onExit: ((Int32) -> Void)?

    init(paths: IslePaths, port: Int, projectDir: URL) {
        self.paths = paths
        self.port = port
        self.projectDir = projectDir
    }

    var base: URL { URL(string: "http://127.0.0.1:\(port)")! }

    /// The page URL. The token goes in the fragment, which is never sent to a server.
    static func pageURL(base: URL, token: String) -> URL {
        URL(string: "\(base.absoluteString)/?shell=1#t=\(token)")!
    }

    /// The command the Dock launcher uses, without the pywebview window: the shell is the window.
    static func command(port: Int) -> [String] {
        ["uv", "run", "--offline", "isle", "--no-window", "--port", String(port)]
    }

    /// The backend's environment. ISLE_OWNER=shell makes /api/status report that the shell owns
    /// it, so the old launcher brings the shell forward instead of asking this backend to quit.
    static func environment(_ base: [String: String]) -> [String: String] {
        var env = base
        env["PATH"] = searchPath(base["PATH"])
        env["ISLE_OWNER"] = "shell"
        return env
    }

    /// True only for a backend this shell started (stop() never touches a reused one).
    var ownsBackend: Bool { process != nil }

    static func searchPath(_ current: String?) -> String {
        let home = NSHomeDirectory()
        return ["\(home)/.local/bin", "/opt/homebrew/bin", "/usr/local/bin", current ?? "/usr/bin:/bin"]
            .joined(separator: ":")
    }

    /// True when an Isle answers on the port with this token.
    func answers(token: String) async -> Bool {
        var req = URLRequest(url: base.appendingPathComponent("api/status"))
        req.setValue(token, forHTTPHeaderField: "X-Isle-Token")
        req.timeoutInterval = 2
        guard let (_, resp) = try? await URLSession.shared.data(for: req) else { return false }
        return (resp as? HTTPURLResponse)?.statusCode == 200
    }

    func portInUse() async -> Bool {
        var req = URLRequest(url: base)
        req.timeoutInterval = 1
        return (try? await URLSession.shared.data(for: req)) != nil
    }

    func start(timeout: TimeInterval = 90) async -> Outcome {
        // 1. An Isle is already running on this port: reuse it (and never stop it).
        if await portInUse() {
            if let token = paths.readToken(), await answers(token: token) {
                return .ready(Self.pageURL(base: base, token: token))
            }
            return .failed("Port \(port) is used by another program, so Isle can't start.")
        }
        // 2. Start our own backend; it writes a fresh token to session-token (mode 0600).
        try? FileManager.default.createDirectory(at: paths.logDir, withIntermediateDirectories: true)
        let previousToken = paths.readToken()
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/usr/bin/env")
        p.arguments = Self.command(port: port)
        p.currentDirectoryURL = projectDir
        p.environment = Self.environment(ProcessInfo.processInfo.environment)
        if !FileManager.default.fileExists(atPath: paths.shellLog.path) {
            FileManager.default.createFile(atPath: paths.shellLog.path, contents: nil)
        }
        if let log = try? FileHandle(forWritingTo: paths.shellLog) {
            log.seekToEndOfFile()
            log.write("=== \(Date()) starting: \(Self.command(port: port).joined(separator: " "))\n".data(using: .utf8)!)
            p.standardOutput = log
            p.standardError = log
        }
        p.terminationHandler = { [weak self] proc in self?.onExit?(proc.terminationStatus) }
        do { try p.run() } catch {
            return .failed("Couldn't run uv in \(projectDir.path): \(error.localizedDescription)")
        }
        process = p
        let deadline = Date().addingTimeInterval(timeout)
        while Date() < deadline {
            if !p.isRunning {
                return .failed("The backend stopped while starting (exit code \(p.terminationStatus)).")
            }
            if let token = paths.readToken(), token != previousToken || previousToken == nil,
               await answers(token: token) {
                return .ready(Self.pageURL(base: base, token: token))
            }
            try? await Task.sleep(nanoseconds: 300_000_000)
        }
        return .failed("The backend didn't answer within \(Int(timeout)) seconds.")
    }

    /// Stop the backend we started: SIGTERM (it stops its model servers), then SIGKILL after 15 s.
    func stop() {
        guard let p = process, p.isRunning else { return }
        onExit = nil
        p.terminate()
        let deadline = Date().addingTimeInterval(15)
        while p.isRunning && Date() < deadline { usleep(100_000) }
        if p.isRunning { kill(p.processIdentifier, SIGKILL) }
    }
}
