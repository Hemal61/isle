import AppKit
import WebKit

/// A test hook, off unless ISLE_DEBUG_CONTROL=1 is set at launch. It lets a script drive this
/// instance (and only this process: notifications carry its pid) while the screen is locked:
/// press a menu shortcut, switch light/dark, resize, and save a snapshot of the whole window.
///
///   name: "com.hemal.isle.debug", object: "<pid>", userInfo: {"cmd": ..., "arg": ...}
///   cmd: key ("cmd+n", "ctrl+cmd+s", "cmd+,"), appearance ("light"/"dark"/"auto"),
///        size ("760x520"), snapshot ("/path/out.png"), probe ("/path/out.json|<JS expression>")
enum DebugControl {
    static func installIfAsked(_ app: AppDelegate) {
        guard ProcessInfo.processInfo.environment["ISLE_DEBUG_CONTROL"] == "1" else { return }
        let me = String(ProcessInfo.processInfo.processIdentifier)
        DistributedNotificationCenter.default().addObserver(
            forName: Notification.Name("com.hemal.isle.debug"), object: me, queue: .main
        ) { note in
            let cmd = note.userInfo?["cmd"] as? String ?? ""
            let arg = note.userInfo?["arg"] as? String ?? ""
            MainActor.assumeIsolated { run(app, cmd, arg) }
        }
        print("debug control on for pid \(me)")
    }

    @MainActor static func run(_ app: AppDelegate, _ cmd: String, _ arg: String) {
        guard let window = app.window else { return }
        switch cmd {
        case "key": press(arg)
        case "appearance":
            window.appearance = arg == "light" ? NSAppearance(named: .aqua)
                : arg == "dark" ? NSAppearance(named: .darkAqua) : nil
        case "size":
            let p = arg.split(separator: "x").compactMap { Double($0) }
            if p.count == 2 { window.setContentSize(NSSize(width: p[0], height: p[1])) }
        case "snapshot": snapshot(window, app.webView, to: URL(fileURLWithPath: arg))
        case "probe":  // "<out file>|<expression>": the page's answer, as JSON, into the file
            let parts = arg.split(separator: "|", maxSplits: 1).map(String.init)
            guard parts.count == 2 else { return }
            app.webView.evaluateJavaScript("JSON.stringify(\(parts[1]))") { value, error in
                let text = (value as? String) ?? "error: \(String(describing: error))"
                try? text.write(toFile: parts[0], atomically: true, encoding: .utf8)
            }
        default: print("debug: unknown command \(cmd)")
        }
    }

    /// Sends a key equivalent through the main menu, the same path a real key press takes.
    @MainActor static func press(_ combo: String) {
        var flags: NSEvent.ModifierFlags = []
        var key = ""
        for part in combo.lowercased().split(separator: "+") {
            switch part {
            case "cmd": flags.insert(.command)
            case "ctrl": flags.insert(.control)
            case "opt", "alt": flags.insert(.option)
            case "shift": flags.insert(.shift)
            default: key = String(part)
            }
        }
        if key == "comma" { key = "," }
        guard let e = NSEvent.keyEvent(with: .keyDown, location: .zero, modifierFlags: flags,
                                       timestamp: ProcessInfo.processInfo.systemUptime,
                                       windowNumber: NSApp.mainWindow?.windowNumber ?? 0, context: nil,
                                       characters: key, charactersIgnoringModifiers: key,
                                       isARepeat: false, keyCode: 0) else { return }
        let handled = NSApp.mainMenu?.performKeyEquivalent(with: e) ?? false
        print("debug: \(combo) handled by menu: \(handled)")
    }

    /// The window as drawn (toolbar, traffic lights, title) with the web content composited in.
    @MainActor static func snapshot(_ window: NSWindow, _ web: WKWebView, to url: URL) {
        guard let frameView = window.contentView?.superview else { return }
        let bounds = frameView.bounds
        guard let rep = frameView.bitmapImageRepForCachingDisplay(in: bounds) else { return }
        frameView.cacheDisplay(in: bounds, to: rep)
        web.takeSnapshot(with: nil) { image, _ in
            let final = NSImage(size: bounds.size, flipped: false) { r in
                rep.draw(in: r)
                if let image {
                    let webRect = web.convert(web.bounds, to: frameView)
                    image.draw(in: webRect)
                }
                return true
            }
            guard let tiff = final.tiffRepresentation, let bmp = NSBitmapImageRep(data: tiff),
                  let png = bmp.representation(using: .png, properties: [:]) else { return }
            try? png.write(to: url)
            print("debug: snapshot \(url.path) \(Int(bounds.width))x\(Int(bounds.height))")
        }
    }
}
