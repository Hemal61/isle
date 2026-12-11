import AppKit

/// The menu bar. Standard actions go to the responder chain; Isle's own commands go to the page.
enum MainMenu {
    static func build(target: AppDelegate) -> NSMenu {
        let main = NSMenu()

        func item(_ title: String, _ action: Selector?, _ key: String = "",
                  _ mods: NSEvent.ModifierFlags = [.command], symbol: String? = nil,
                  command: String? = nil) -> NSMenuItem {
            let mi = NSMenuItem(title: title, action: action, keyEquivalent: key)
            mi.keyEquivalentModifierMask = mods
            if let command {
                mi.target = target
                mi.representedObject = command
            } else if let action, [#selector(AppDelegate.newChat(_:)), #selector(AppDelegate.toggleSidebar(_:)),
                                   #selector(AppDelegate.openSettings(_:)), #selector(AppDelegate.showLog(_:))].contains(action) {
                mi.target = target
            }
            if let symbol { mi.image = NSImage(systemSymbolName: symbol, accessibilityDescription: nil) }
            return mi
        }
        @discardableResult
        func menu(_ title: String, _ items: [NSMenuItem]) -> NSMenuItem {
            let holder = NSMenuItem()
            let m = NSMenu(title: title)
            items.forEach(m.addItem)
            holder.submenu = m
            main.addItem(holder)
            return holder
        }
        let page = #selector(AppDelegate.pageCommand(_:))

        menu("Isle", [
            item("About Isle", #selector(NSApplication.orderFrontStandardAboutPanel(_:)), ""),
            .separator(),
            item("Settings…", #selector(AppDelegate.openSettings(_:)), ",", symbol: "gearshape"),
            .separator(),
            item("Hide Isle", #selector(NSApplication.hide(_:)), "h"),
            item("Hide Others", #selector(NSApplication.hideOtherApplications(_:)), "h", [.command, .option]),
            item("Show All", #selector(NSApplication.unhideAllApplications(_:)), ""),
            .separator(),
            item("Quit Isle", #selector(NSApplication.terminate(_:)), "q"),
        ])
        menu("File", [
            item("New Chat", #selector(AppDelegate.newChat(_:)), "n", symbol: "square.and.pencil"),
            item("Attach Files…", page, "o", symbol: "paperclip", command: "attach"),
            item("Continue from Claude…", page, symbol: "arrow.uturn.forward", command: "from-claude"),
            .separator(),
            item("Close Window", #selector(NSWindow.performClose(_:)), "w"),
        ])
        menu("Edit", [
            item("Undo", Selector(("undo:")), "z"),
            item("Redo", Selector(("redo:")), "z", [.command, .shift]),
            .separator(),
            item("Cut", #selector(NSText.cut(_:)), "x"),
            item("Copy", #selector(NSText.copy(_:)), "c"),
            item("Paste", #selector(NSText.paste(_:)), "v"),
            item("Select All", #selector(NSText.selectAll(_:)), "a"),
            .separator(),
            item("Find Chats…", page, "f", symbol: "magnifyingglass", command: "find"),
        ])
        menu("View", [
            item("Toggle Sidebar", #selector(AppDelegate.toggleSidebar(_:)), "s", [.command, .control], symbol: "sidebar.left"),
            item("Show Artifacts", page, "i", [.command, .option], symbol: "sidebar.right", command: "toggle-artifacts"),
            .separator(),
            item("Previous Chat", page, "[", [.command, .shift], command: "prev-chat"),
            item("Next Chat", page, "]", [.command, .shift], command: "next-chat"),
            .separator(),
            item("Models…", page, "m", [.command, .shift], symbol: "cpu", command: "models"),
            item("Token Statistics", page, "t", [.command, .shift], symbol: "chart.bar", command: "stats"),
            .separator(),
            item("Enter Full Screen", #selector(NSWindow.toggleFullScreen(_:)), "f", [.command, .control]),
        ])
        menu("Chat", [
            item("Stop", page, ".", symbol: "stop.circle", command: "stop"),
            item("Refresh Context", page, "k", [.command, .shift], symbol: "arrow.clockwise", command: "refresh"),
            .separator(),
            item("Connectors…", page, symbol: "puzzlepiece", command: "connectors"),
            item("Skills & Rules…", page, symbol: "book", command: "skills"),
        ])
        let window = menu("Window", [
            item("Minimize", #selector(NSWindow.performMiniaturize(_:)), "m"),
            item("Zoom", #selector(NSWindow.performZoom(_:)), ""),
            .separator(),
            item("Bring All to Front", #selector(NSApplication.arrangeInFront(_:)), ""),
        ])
        let help = menu("Help", [
            item("Show Backend Log", #selector(AppDelegate.showLog(_:)), ""),
        ])
        NSApp.windowsMenu = window.submenu
        NSApp.helpMenu = help.submenu
        return main
    }
}
