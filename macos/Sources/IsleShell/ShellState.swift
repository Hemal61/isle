import Foundation

/// What the page's (hidden) top bar shows, sent by the page whenever it changes (web/app.js
/// `shellState`). The native toolbar draws from this.
struct ShellState: Decodable, Equatable {
    var title = "New chat"
    var model = "Model"
    var modelTip = ""
    var modelFit = ""      // "green" | "loaded" | "amber" | "red" | ""
    var mode = "ask"       // "ask" | "auto" | "readonly"
    var ctx = 0            // percent of the context window in use
    var ctxLevel = ""      // "" | "warm" | "hot"
    var ctxTip = ""
    var workdir = ""
    var rules = ""
    var artifacts = false
    var sidebar = true
    var hasChat = false
    var theme = "auto"     // "auto" follows macOS; "light" / "dark" is the user's choice in Settings

    init() {}

    init(from decoder: Decoder) throws {
        // Every field is optional, so an older or newer page never breaks the toolbar.
        let c = try decoder.container(keyedBy: CodingKeys.self)
        func get<T: Decodable>(_ key: CodingKeys, _ fallback: T) -> T {
            (try? c.decodeIfPresent(T.self, forKey: key)) ?? fallback
        }
        title = get(.title, title)
        model = get(.model, model)
        modelTip = get(.modelTip, modelTip)
        modelFit = get(.modelFit, modelFit)
        mode = get(.mode, mode)
        ctx = max(0, min(100, get(.ctx, ctx)))
        ctxLevel = get(.ctxLevel, ctxLevel)
        ctxTip = get(.ctxTip, ctxTip)
        workdir = get(.workdir, workdir)
        rules = get(.rules, rules)
        artifacts = get(.artifacts, artifacts)
        sidebar = get(.sidebar, sidebar)
        hasChat = get(.hasChat, hasChat)
        theme = get(.theme, theme)
    }

    private enum CodingKeys: String, CodingKey {
        case title, model, modelTip, modelFit, mode, ctx, ctxLevel, ctxTip, workdir, rules
        case artifacts, sidebar, hasChat, theme
    }

    static func parse(_ json: String) -> ShellState? {
        guard let data = json.data(using: .utf8) else { return nil }
        return try? JSONDecoder().decode(ShellState.self, from: data)
    }

    static let modes: [(value: String, title: String)] = [
        ("ask", "Ask Every Time"), ("auto", "Auto in Folder"), ("readonly", "Read-Only"),
    ]
}
