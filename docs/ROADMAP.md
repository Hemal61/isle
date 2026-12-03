# Roadmap

## Now (personal app)

- Done: everything in [FEATURES.md](FEATURES.md).
- Next:
  - download the Auto-mode models (Qwen3.6-35B-A3B, Gemma 4 26B-A4B) and smoke-test vision through mlx-vlm
  - test the managed model start and stop with Pattern Tutor closed
  - a native macOS UI pass (done; see [DESIGN.md](DESIGN.md))
  - a thin native shell: **done** in `macos/` (Swift/AppKit, WKWebView, one native toolbar row, native menus and dialogs, backend as a child process; it is the Dock's Isle.app, with the pywebview launcher kept as `Isle (legacy).app`; see ARCHITECTURE.md). Still to do: an NSVisualEffectView sidebar drawn natively, a SwiftUI Settings scene, Developer ID signing and notarization

## Path to a product

1. **Name and brand: done.** The app is now Isle, with the Lit i mark. Still to do before selling: a trademark search and a domain.
2. **A real Mac app.** Replace the uv-based launcher with a self-contained `.app`:
   - bundle Python and dependencies (py2app or PyInstaller, or a Swift shell embedding Python)
   - code-sign with a Developer ID
   - get it notarized by Apple
   - meet hardened-runtime entitlements (network client and server, Apple Events only if needed)
   - consider the Mac App Store sandbox, which needs a different model-server approach
3. **Model runtime packaging.** Ship or download `mlx_lm` inside the app. Let the user choose a models folder, show a first-run download assistant, and check disk space.
4. **Auto-update.** Use Sparkle (EdDSA-signed appcasts) for app updates, kept separate from the developer-facing "Improve Isle".
5. **Opt-in crash reporting.** Off by default, with a clear consent screen and scrubbing of paths and prompts. The privacy policy needs updating first.
6. **Licensing and payments.**
   - Choose a model (one-time, subscription, or free with a pro tier), with license keys or the App Store.
   - Do a legal review of the model licenses for redistribution (Qwen: Apache-2.0; Gemma: its own terms; gpt-oss: Apache-2.0).
   - Credit third-party code ([THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md)).
7. **Quality and support.** Broader evals across models, UI tests in CI, a user guide on a website, and a support channel.
8. **Security review.** An external review of the local API, the MCP sign-in flow, sandboxing and the self-update path, done before release.

## Ideas

- Voice input with on-device dictation
- A Spotlight-like quick-ask window
- Shortcuts and App Intents
- Per-project model defaults
- Shared team catalogs of connectors and skills
