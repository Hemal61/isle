import AppKit

/// The one toolbar row: sidebar and new chat on the left, the chat title centred on the traffic
/// lights' line, and the chat's folder, model, permission mode, context ring, refresh and
/// artifacts on the right. Clicks go to the page as commands; the page sends its state back.
final class IsleToolbar: NSObject, NSToolbarDelegate, NSTextFieldDelegate {
    static let sidebarID = NSToolbarItem.Identifier("isle.toggleSidebar")
    static let newChatID = NSToolbarItem.Identifier("isle.newChat")
    static let titleID = NSToolbarItem.Identifier("isle.title")
    static let folderID = NSToolbarItem.Identifier("isle.folder")
    static let modelID = NSToolbarItem.Identifier("isle.model")
    static let modeID = NSToolbarItem.Identifier("isle.mode")
    static let contextID = NSToolbarItem.Identifier("isle.context")
    static let refreshID = NSToolbarItem.Identifier("isle.refresh")
    static let artifactsID = NSToolbarItem.Identifier("isle.artifacts")

    /// Sends a page command (the same names the menu bar uses).
    var command: (String) -> Void = { _ in }
    /// Sets a value in the page (chat title, permission mode).
    var set: (String, String) -> Void = { _, _ in }

    let toolbar = NSToolbar(identifier: "IsleToolbar")
    private(set) var state = ShellState()

    private let titleField = NSTextField()
    private let folderItem = NSMenuToolbarItem(itemIdentifier: folderID)
    private let modelButton = NSButton()
    private let modePopup = NSPopUpButton(frame: .zero, pullsDown: false)
    private let ringButton = NSButton()

    override init() {
        super.init()
        toolbar.delegate = self
        toolbar.displayMode = .iconOnly
        toolbar.allowsUserCustomization = false
        toolbar.centeredItemIdentifiers = [Self.titleID]

        titleField.stringValue = state.title
        titleField.isBordered = false
        titleField.drawsBackground = false
        titleField.focusRingType = .none
        titleField.alignment = .center
        titleField.font = .systemFont(ofSize: NSFont.systemFontSize, weight: .semibold)
        titleField.lineBreakMode = .byTruncatingTail
        titleField.cell?.usesSingleLineMode = true
        titleField.delegate = self
        titleField.setAccessibilityLabel("Chat title")
        titleField.toolTip = "Chat title (click to rename)"
        // 300 pt when there is room; it gives way (down to 110) before other items overflow
        titleField.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
        titleField.widthAnchor.constraint(lessThanOrEqualToConstant: 300).isActive = true
        titleField.widthAnchor.constraint(greaterThanOrEqualToConstant: 110).isActive = true
        let preferred = titleField.widthAnchor.constraint(equalToConstant: 300)
        preferred.priority = .defaultLow
        preferred.isActive = true

        modelButton.bezelStyle = .toolbar
        modelButton.imagePosition = .imageLeading
        modelButton.target = self
        modelButton.action = #selector(openModels)
        modelButton.setAccessibilityLabel("Model for this chat")
        modelButton.setAccessibilityIdentifier("model-for-chat")

        modePopup.bezelStyle = .toolbar
        for (value, title) in ShellState.modes {
            modePopup.addItem(withTitle: title)
            modePopup.lastItem?.representedObject = value
        }
        modePopup.target = self
        modePopup.action = #selector(modeChanged)
        modePopup.toolTip = "Permission mode"
        modePopup.setAccessibilityLabel("Permission mode")
        // macOS 27 announces a toolbar item's view by the item's label ("Permissions"), not by
        // this label, so UI tests find it by a stable identifier instead.
        modePopup.setAccessibilityIdentifier("permission-mode")

        ringButton.bezelStyle = .toolbar
        ringButton.imagePosition = .imageLeading
        ringButton.target = self
        ringButton.action = #selector(compact)
        ringButton.setAccessibilityLabel("Context usage")
        ringButton.setAccessibilityIdentifier("context-usage")

        folderItem.image = NSImage(systemSymbolName: "folder", accessibilityDescription: "Working folder")
        folderItem.label = "Folder"
        folderItem.showsIndicator = true

        apply(state)
    }

    // MARK: state from the page

    func apply(_ s: ShellState) {
        state = s
        if titleField.currentEditor() == nil { titleField.stringValue = s.title }

        modelButton.title = s.model
        modelButton.image = Self.dot(fit: s.modelFit)
        modelButton.toolTip = s.modelTip.isEmpty ? "Choose the model for this chat" : s.modelTip

        if let i = ShellState.modes.firstIndex(where: { $0.value == s.mode }) { modePopup.selectItem(at: i) }

        ringButton.title = "\(s.ctx)%"
        ringButton.image = Self.ring(percent: s.ctx, level: s.ctxLevel)
        ringButton.toolTip = s.ctxTip.isEmpty ? "Context usage. Click to summarize older messages." : s.ctxTip
        ringButton.setAccessibilityValue("\(s.ctx) percent of context used")

        let menu = NSMenu()
        let change = menu.addItem(withTitle: "Change Working Folder…", action: #selector(changeFolder), keyEquivalent: "")
        change.target = self
        change.isEnabled = s.hasChat
        if !s.workdir.isEmpty {
            let path = menu.addItem(withTitle: s.workdir, action: nil, keyEquivalent: "")
            path.isEnabled = false
        }
        menu.addItem(.separator())
        let rules = menu.addItem(withTitle: s.rules.isEmpty ? "Skills and Rules…" : "Rules: \(s.rules)…",
                                 action: #selector(openRules), keyEquivalent: "")
        rules.target = self
        folderItem.menu = menu
        folderItem.toolTip = s.workdir.isEmpty ? "Working folder" : "Working folder: \(s.workdir)"
    }

    // MARK: actions

    @objc private func openModels() { command("models") }
    @objc private func compact() { command("compact") }
    @objc private func changeFolder() { command("workdir") }
    @objc private func openRules() { command("rules") }
    @objc func refresh() { command("refresh") }
    @objc func toggleArtifacts() { command("toggle-artifacts") }
    @objc func toggleSidebar() { command("toggle-sidebar") }
    @objc func newChat() { command("new-chat") }

    @objc private func modeChanged() {
        if let v = modePopup.selectedItem?.representedObject as? String { set("mode", v) }
    }

    func controlTextDidEndEditing(_ obj: Notification) {
        let t = titleField.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
        if t.isEmpty { titleField.stringValue = state.title; return }
        if t != state.title { set("title", t) }
        titleField.window?.makeFirstResponder(nil)
    }

    // MARK: NSToolbarDelegate

    static let order: [NSToolbarItem.Identifier] = [
        sidebarID, newChatID, .flexibleSpace, titleID, .flexibleSpace,
        folderID, modelID, modeID, contextID, refreshID, artifactsID,
    ]

    func toolbarDefaultItemIdentifiers(_ toolbar: NSToolbar) -> [NSToolbarItem.Identifier] { Self.order }
    func toolbarAllowedItemIdentifiers(_ toolbar: NSToolbar) -> [NSToolbarItem.Identifier] { Self.order + [.space] }

    func toolbar(_ toolbar: NSToolbar, itemForItemIdentifier id: NSToolbarItem.Identifier,
                 willBeInsertedIntoToolbar flag: Bool) -> NSToolbarItem? {
        func button(_ symbol: String, _ label: String, _ tip: String, _ action: Selector) -> NSToolbarItem {
            let item = NSToolbarItem(itemIdentifier: id)
            item.label = label
            item.toolTip = tip
            item.image = NSImage(systemSymbolName: symbol, accessibilityDescription: label)
            item.target = self
            item.action = action
            item.isBordered = true
            return item
        }
        func view(_ v: NSView, _ label: String) -> NSToolbarItem {
            let item = NSToolbarItem(itemIdentifier: id)
            item.label = label
            item.view = v
            return item
        }
        switch id {
        case Self.sidebarID: return button("sidebar.left", "Sidebar", "Show or hide the sidebar (⌃⌘S)", #selector(toggleSidebar))
        case Self.newChatID: return button("square.and.pencil", "New Chat", "New chat (⌘N)", #selector(newChat))
        case Self.titleID: return view(titleField, "Title")
        case Self.folderID: return folderItem
        case Self.modelID: return view(modelButton, "Model")
        case Self.modeID: return view(modePopup, "Permissions")
        case Self.contextID: return view(ringButton, "Context")
        case Self.refreshID:
            return button("arrow.clockwise", "Refresh", "Refresh context: start clean, keep memory and rules (⇧⌘K)", #selector(refresh))
        case Self.artifactsID: return button("sidebar.right", "Artifacts", "Show artifacts (⌥⌘I)", #selector(toggleArtifacts))
        default: return nil
        }
    }

    // MARK: small drawings

    /// The model's fit as a coloured dot (green fits or is loaded, amber is tight, red won't fit).
    static func dot(fit: String) -> NSImage {
        let color: NSColor = switch fit {
        case "green", "loaded": .systemGreen
        case "amber": .systemOrange
        case "red": .systemRed
        default: .tertiaryLabelColor
        }
        let img = NSImage(size: NSSize(width: 9, height: 9), flipped: false) { r in
            color.setFill()
            NSBezierPath(ovalIn: r.insetBy(dx: 0.5, dy: 0.5)).fill()
            return true
        }
        return img
    }

    /// The context ring: a track and an arc that fills clockwise from the top.
    static func ring(percent: Int, level: String) -> NSImage {
        let color: NSColor = switch level {
        case "hot": .systemRed
        case "warm": .systemOrange
        default: .controlAccentColor
        }
        let img = NSImage(size: NSSize(width: 16, height: 16), flipped: false) { r in
            let c = NSPoint(x: r.midX, y: r.midY), radius: CGFloat = 6.25
            let track = NSBezierPath()
            track.appendArc(withCenter: c, radius: radius, startAngle: 0, endAngle: 360)
            track.lineWidth = 2.5
            NSColor.tertiaryLabelColor.setStroke()
            track.stroke()
            let pct = CGFloat(max(0, min(100, percent))) / 100
            if pct > 0 {
                let arc = NSBezierPath()
                arc.appendArc(withCenter: c, radius: radius, startAngle: 90, endAngle: 90 - 360 * pct, clockwise: true)
                arc.lineWidth = 2.5
                arc.lineCapStyle = .round
                color.setStroke()
                arc.stroke()
            }
            return true
        }
        img.isTemplate = false
        return img
    }
}
