"""Native macOS touches for iClaude's window: a hidden title bar with the traffic lights inset
into a unified toolbar, and a real menu bar with the standard shortcuts.

Everything here runs on the main thread (AppKit's rule) and is optional: if pyobjc or a newer
API isn't there, the window simply keeps its defaults.
"""

from __future__ import annotations

import contextlib
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

# (title, command, key, modifiers, SF Symbol) ; command None = separator
# modifiers: "c" ⌘, "s" ⇧, "o" ⌥, "t" ⌃
MENUS: list[tuple[str, list[tuple[str, str | None, str, str, str]]]] = [
    (
        "File",
        [
            ("New Chat", "new-chat", "n", "c", "square.and.pencil"),
            ("Attach Files…", "attach", "o", "c", "paperclip"),
            ("Continue from Claude…", "from-claude", "", "", "arrow.uturn.forward"),
            ("", None, "", "", ""),
            ("Close Window", "@performClose:", "w", "c", ""),
        ],
    ),
    (
        "Edit",
        [
            ("Undo", "@undo:", "z", "c", ""),
            ("Redo", "@redo:", "z", "cs", ""),
            ("", None, "", "", ""),
            ("Cut", "@cut:", "x", "c", ""),
            ("Copy", "@copy:", "c", "c", ""),
            ("Paste", "@paste:", "v", "c", ""),
            ("Select All", "@selectAll:", "a", "c", ""),
            ("", None, "", "", ""),
            ("Find Chats…", "find", "f", "c", "magnifyingglass"),
        ],
    ),
    (
        "View",
        [
            ("Toggle Sidebar", "toggle-sidebar", "s", "ct", "sidebar.left"),
            ("Show Artifacts", "toggle-artifacts", "i", "co", "sidebar.right"),
            ("", None, "", "", ""),
            ("Previous Chat", "prev-chat", "[", "cs", "chevron.up"),
            ("Next Chat", "next-chat", "]", "cs", "chevron.down"),
            ("", None, "", "", ""),
            ("Models…", "models", "m", "cs", "cpu"),
            ("Token Statistics", "stats", "t", "cs", "chart.bar"),
            ("", None, "", "", ""),
            ("Enter Full Screen", "@toggleFullScreen:", "f", "ct", ""),
        ],
    ),
    (
        "Chat",
        [
            ("Stop", "stop", ".", "c", "stop.circle"),
            ("Refresh Context", "refresh", "k", "cs", "arrow.clockwise"),
            ("", None, "", "", ""),
            ("Connectors…", "connectors", "", "", "puzzlepiece"),
            ("Skills & Rules…", "skills", "", "", "book"),
            ("Improve iClaude…", "improve", "", "", "sparkles"),
        ],
    ),
    (
        "Window",
        [
            ("Minimize", "@performMiniaturize:", "m", "c", ""),
            ("Zoom", "@performZoom:", "", "", ""),
            ("", None, "", "", ""),
            ("Bring All to Front", "@arrangeInFront:", "", "", ""),
        ],
    ),
    (
        "Help",
        [
            ("iClaude Help", "help", "?", "c", "questionmark.circle"),
        ],
    ),
]


LIGHTS_X = 18  # left inset of the close button, in points
LIGHTS_TOP = 13  # top inset of the lights, centred in the page's 40-pt toolbar row


def _mods(AppKit: Any, spec: str) -> int:
    m = 0
    if "c" in spec:
        m |= AppKit.NSEventModifierFlagCommand
    if "s" in spec:
        m |= AppKit.NSEventModifierFlagShift
    if "o" in spec:
        m |= AppKit.NSEventModifierFlagOption
    if "t" in spec:
        m |= AppKit.NSEventModifierFlagControl
    return m


def js_command(cmd: str) -> str:
    """The JavaScript a menu item runs in the page (commands are plain words, quoted safely)."""
    return f"window.iclaudeCommand && window.iclaudeCommand({json.dumps(cmd)})"


def install(
    window: Any, on_command: Callable[[str], None], on_quit: Callable[[], None], app_dir: Path
) -> None:
    """Called on the main thread once the window is shown."""
    try:
        import AppKit  # type: ignore[import-not-found]
        import objc  # type: ignore[import-not-found]
        from Foundation import NSObject  # type: ignore[import-not-found]
    except ImportError:
        return

    class MenuTarget(NSObject):  # type: ignore[misc]
        def command_(self, sender: Any) -> None:
            cmd = str(sender.representedObject())
            if cmd == "quit":
                on_quit()
            elif cmd == "help":
                guide = app_dir / "docs" / "USER_GUIDE.md"
                AppKit.NSWorkspace.sharedWorkspace().openURL_(AppKit.NSURL.fileURLWithPath_(str(guide)))
            else:
                on_command(cmd)

    target = MenuTarget.alloc().init()
    install.target = target  # type: ignore[attr-defined]  # keep a reference (AppKit doesn't retain targets)

    native = window.native
    # --- window chrome: hidden, see-through title bar over full-size content; the page draws its
    # own 40-pt toolbar row and the traffic lights are nudged to sit centred in it (Mail-style)
    with contextlib.suppress(Exception):
        native.setStyleMask_(native.styleMask() | AppKit.NSWindowStyleMaskFullSizeContentView)
        native.setTitlebarAppearsTransparent_(True)
        native.setTitleVisibility_(AppKit.NSWindowTitleHidden)
        with contextlib.suppress(Exception):
            native.setTitlebarSeparatorStyle_(AppKit.NSTitlebarSeparatorStyleNone)
        native.setStyleMask_(native.styleMask() | AppKit.NSWindowStyleMaskResizable)

        def place_lights(_note: Any = None) -> None:
            with contextlib.suppress(Exception):
                for n, kind in enumerate(
                    (AppKit.NSWindowCloseButton, AppKit.NSWindowMiniaturizeButton, AppKit.NSWindowZoomButton)
                ):
                    b = native.standardWindowButton_(kind)
                    b.setHidden_(False)  # pywebview hides them for frameless windows
                    h = b.superview().frame().size.height
                    b.setFrameOrigin_(
                        AppKit.NSMakePoint(LIGHTS_X + n * 20, h - b.frame().size.height - LIGHTS_TOP)
                    )

        place_lights()
        center = AppKit.NSNotificationCenter.defaultCenter()
        for name in (
            "NSWindowDidResizeNotification",
            "NSWindowDidEndLiveResizeNotification",
            "NSWindowDidExitFullScreenNotification",
            "NSWindowDidBecomeKeyNotification",
        ):
            install.observers = getattr(install, "observers", [])  # type: ignore[attr-defined]
            install.observers.append(  # type: ignore[attr-defined]
                center.addObserverForName_object_queue_usingBlock_(name, native, None, place_lights)
            )

    # --- menu bar
    main = AppKit.NSMenu.alloc().initWithTitle_("MainMenu")

    def item(title: str, cmd: str | None, key: str, mods: str, symbol: str) -> Any:
        if cmd is None:
            return AppKit.NSMenuItem.separatorItem()
        if cmd.startswith("@"):  # a standard action handled by the responder chain
            mi = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(title, cmd[1:], key)
        else:
            mi = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(title, "command:", key)
            mi.setTarget_(target)
            mi.setRepresentedObject_(cmd)
        if key:
            mi.setKeyEquivalentModifierMask_(_mods(AppKit, mods))
        if symbol:
            with contextlib.suppress(Exception):  # macOS 11+: system-provided SF Symbols
                img = AppKit.NSImage.imageWithSystemSymbolName_accessibilityDescription_(symbol, None)
                if img is not None:
                    mi.setImage_(img)
        return mi

    app_menu = AppKit.NSMenu.alloc().initWithTitle_("iClaude")
    for mi in (
        item("About iClaude", "@orderFrontStandardAboutPanel:", "", "", ""),
        item("", None, "", "", ""),
        item("Settings…", "settings", ",", "c", "gearshape"),
        item("", None, "", "", ""),
        item("Hide iClaude", "@hide:", "h", "c", ""),
        item("Hide Others", "@hideOtherApplications:", "h", "co", ""),
        item("Show All", "@unhideAllApplications:", "", "", ""),
        item("", None, "", "", ""),
        item("Quit iClaude", "quit", "q", "c", ""),
    ):
        app_menu.addItem_(mi)
    top = AppKit.NSMenuItem.alloc().init()
    top.setSubmenu_(app_menu)
    main.addItem_(top)
    window_menu = None
    for title, items in MENUS:
        sub = AppKit.NSMenu.alloc().initWithTitle_(title)
        for spec in items:
            sub.addItem_(item(*spec))
        holder = AppKit.NSMenuItem.alloc().init()
        holder.setSubmenu_(sub)
        main.addItem_(holder)
        if title == "Window":
            window_menu = sub
        if title == "Help":
            AppKit.NSApp.setHelpMenu_(sub)
    AppKit.NSApp.setMainMenu_(main)
    if window_menu is not None:
        AppKit.NSApp.setWindowsMenu_(window_menu)
    objc.release  # noqa: B018 - keep the import used on older pyobjc


def run_on_main(fn: Callable[[], None]) -> None:
    try:
        from PyObjCTools import AppHelper  # type: ignore[import-not-found]
    except ImportError:
        return
    AppHelper.callAfter(fn)
