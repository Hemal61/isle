# Design system

Isle aims to feel like a native Mac app built by an Apple-platform developer. It follows Apple's [Human Interface Guidelines for macOS](https://developer.apple.com/design/human-interface-guidelines/designing-for-macos), while drawing its own brand and icons.

> Status: the native macOS redesign has landed. [Before](#before) shows the first UI; [After](#after) shows the native one.

## Principles

- **Content first.** The conversation is the main surface; chrome is quiet, translucent and secondary.
- **Familiar Mac patterns.** A unified toolbar with the traffic lights inset, a source-list sidebar, sheets, popovers, a menu bar with standard shortcuts, and a Settings window with toolbar tabs.
- **Follow the system.** Light and dark mode, the accent colour, Increase Contrast, Reduce Motion, Reduce Transparency, and full keyboard navigation.
- **One brand accent.** Taken from the Atoll app icon (a white ring and core on a `#38BDF8` → `#4F46E5` gradient): indigo on light, sky on dark. It is used sparingly: the send button, links, selection, the context ring, the "thinking" mark. Everything else uses system colours. The in-app logo (sidebar, new-chat page, thinking mark) is the icon itself, drawn inline; its core is lit when the model is ready, pulses while it loads and dims when it's off.

## Typography

The system font stack only (Apple fonts are not bundled):

`-apple-system, BlinkMacSystemFont, system-ui, "Helvetica Neue", sans-serif`, with `ui-monospace, "SF Mono", Menlo` for code.

| Style (macOS) | Size / line | Weight | Used for |
| --- | --- | --- | --- |
| Large Title | 26 / 32 | Regular | Empty-state headline |
| Title 2 | 17 / 22 | Bold | Sheet titles |
| Title 3 | 15 / 20 | Semibold | Section headings |
| Headline | 13 / 16 | Bold | Card titles |
| Body | 13 / 16 | Regular | Messages, lists |
| Callout | 12 / 15 | Regular | Secondary text |
| Subheadline | 11 / 14 | Regular | Badges, captions |
| Footnote | 10 / 13 | Regular | Fine print |

## Colour

CSS variables map to macOS semantic colours, with separate light and dark values (`prefers-color-scheme`) and stronger values under Increase Contrast (`prefers-contrast: more`).

| Token | Meaning | Light | Dark |
| --- | --- | --- | --- |
| `--label` | primary text | `#000000d9` | `#ffffffd9` |
| `--secondary-label` | secondary text | `#00000080` | `#ffffff8c` |
| `--separator` | hairlines | `#0000001a` | `#ffffff1a` |
| `--window-bg` | window background | `#ececec` | `#1e1e1e` |
| `--content-bg` | text area background | `#ffffff` | `#1e1e1e` |
| `--control-bg` | buttons, fields | `#ffffff` | `#ffffff1a` |
| `--sidebar-bg` | source list (translucent) | `#e8e8e8cc` | `#2a2a2acc` |
| `--accent` | brand accent (Atoll indigo / sky; text contrast ≥ 4.5:1) | `#4f46e5` | `#38bdf8` |
| `--accent` with Increase Contrast | stronger accent | `#3730a3` | `#7dd3fc` |
| `--brand-top` / `--brand-bottom` | the icon's gradient (logo only) | `#38bdf8` / `#4f46e5` | same |
| `--system-red/orange/green` | status | Apple system values | Apple system values |

## Layout and controls

- An **8-pt grid**: spacing 4 / 8 / 12 / 16 / 20 / 24.
- **Corner radii:** 6 (controls), 10 (cards), 12 (sheets and popovers). Window corners come from the system.
- **Focus rings** use the accent colour, a 3 px outline offset by 1 px, and are always visible for keyboard focus.

| Control | Use |
| --- | --- |
| Pop-up buttons | Permission mode, context size |
| Segmented control | Effort (Low · Medium · High · Max) |
| Switches | On/off settings |
| Sheets | Slide from the toolbar, for screens that need attention |
| Popovers | The model picker and the context ring |
| Inspector panel | Artifacts |

## Icons

Original line icons drawn as SVG on a 16 × 16 grid with a 1.5 px stroke, in the spirit of the system's style. They are not copies of SF Symbols, whose license only allows use as system-provided assets in apps on Apple platforms.

## Motion

Short (150–250 ms), ease-out transitions; the Atoll "thinking" animation (the ring turns, the core breathes); no motion with Reduce Motion; no translucency with Reduce Transparency.

## Before

| Chat | Models | Connectors | Stats |
| --- | --- | --- | --- |
| <img src="screenshots/chat.jpg" width="240"> | <img src="screenshots/models.jpg" width="240"> | <img src="screenshots/connectors.jpg" width="240"> | <img src="screenshots/stats.jpg" width="240"> |

## After

![The native window: hidden title bar, traffic lights inset in the toolbar row, translucent source-list sidebar](screenshots/after-chat.jpg)

![The model picker as a popover anchored to its toolbar button](screenshots/after-models.jpg)

What changed:

| Area | Before | After |
|---|---|---|
| Window | Standard title bar above a web page | Hidden, see-through title bar; traffic lights inset in the page's 40-pt toolbar row; the row drags the window |
| Sidebar | Flat list | Translucent source list (window vibrancy) with collapsible Chats, Projects and Library sections |
| Menus | pywebview defaults | Real menu bar: App, File, Edit, View, Chat, Window, Help, standard shortcuts, SF Symbols in menus |
| Controls | Selects and plain buttons | Popup buttons, a segmented effort control (radiogroup), circular send/stop, popovers for model and context |
| Settings | One long modal | Settings window with toolbar tabs: General, Models, Connectors, Privacy & Security, Advanced (⌘,) |
| Colour | Custom dark palette | macOS system colours in light and dark, Atoll indigo/sky accent, Increase Contrast and Reduce Transparency variants |
| Icons | Emoji and text | Original SF-Symbols-style SVG sprite (true SF Symbols only via NSImage in native menus) |
| Accessibility | Partial | Every icon-only control has a VoiceOver name (checked by `tests/test_ui_smoke.py`), full keyboard use, Reduce Motion |

Where it lives: `web/native.css` (tokens and components), `web/index.html` (structure and icon sprite), `web/app.js` (Settings tabs, popovers, shortcuts, `isleCommand`), `src/isle/native_mac.py` (window chrome and menu bar).
