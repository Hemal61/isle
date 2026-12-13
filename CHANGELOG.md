# Changelog

All notable changes, newest first. Versions follow [Semantic Versioning](https://semver.org/).

## Unreleased

### Changed
- **The app matches its new Atoll icon.** The logo inside Isle (sidebar, new-chat page, the "thinking" mark) is now the Atoll icon instead of the old Lit i, and the accent colour moves from teal to the icon's colours: indigo `#4F46E5` in light mode and sky `#38BDF8` in dark mode, with stronger variants for Increase Contrast. All accent text meets WCAG AA (4.5:1). The native toolbar's context ring uses the same accent. While Isle thinks, the atoll's ring turns and its core breathes (still with Reduce Motion respected); the logo's core dims when the model is off.

### Added
- **Faster replies with a draft model (speculative decoding).** When a model has a small draft model downloaded (for Qwen3.8 27B: `mlx-community/Qwen3.8-27B-MTP-4bit`, 247 MB) and mlx-vlm is installed, the model servers Isle starts run mlx-vlm with `--draft-model`. The draft guesses a few tokens ahead and the big model checks them in one pass, so answers are the same but come faster: on an M5 Pro, 1.7 to 2.1x more tokens per second (31 vs 17 for prose, 36 vs 17 for code), with tool calls unchanged. Servers other apps run (like Pattern Tutor's) and custom commands are never changed; `model.speculative: false` turns it off. Draft models never show up in the model list.
- **Learning loop.** After a task that took real work (4 or more tool calls; `learning.min_tool_calls`), Isle makes one extra model call that reads the chat and suggests up to 3 lasting facts to remember and at most one reusable skill. Suggestions appear above the message box; edit them, then **Save** or **Dismiss**. Nothing is saved without you, and dismissed ideas aren't suggested again. The 💡 button next to the effort control asks on demand. The reviewer sees only what you and the assistant said and the names of tools used, never tool output (so a file can't plant a skill), and suggestions that look like secrets are dropped. Turn the automatic review off with `learning.auto: false`.
- **Parallel read-only tools.** When one reply asks for several read-only calls in a row (`read_file`, `search_files`, `search_chats`, MCP tools marked read-only), they now run side by side, up to `agent.parallel_read_tools` at once (default 4; 1 turns it off). Results still go back to the model, and show in the chat, in the order it asked. Writes, commands, meta tools (plan, memory, skills, subagents) and tools set to "always ask" still run one at a time, and the stop button cancels the whole batch.
- **Native macOS app** in `macos/`: a Swift/AppKit app built with xcodebuild that runs the Python backend as a child process (or reuses one already running) and shows the UI in a WKWebView. One native toolbar row holds the sidebar and new-chat buttons, the chat title (centred, click to rename), the working folder and rules menu, the model picker, permission mode, context ring, refresh and artifacts; the page's own top bar is hidden. Native menu bar (⌘N, ⌃⌘S, ⌘, and more), native alert/confirm/prompt sheets, file pickers and downloads, the per-launch token in the URL fragment, the Lit i icon, an error sheet with **Show Log**, and the same post-self-update health check and rollback as the launcher. `make shell`, `make shell-test`, `make native` / `Switch Isle to native.command` (puts it in the Dock's Isle.app), and a CI job that builds and tests it.
- **Search past chats.** A full-text index over what you and the model said in every chat (built once from your existing chats, then kept up to date). The agent gets a `search_chats` tool for questions like "what did we decide about the database last week?". Tool output and Isle's internal notes are left out.
- **Harder eval suite.** `isle-eval --suite hard --repeat 3` (or `make eval-hard`) runs 20 longer tasks: multi-file refactors, two-bug debugging, a spec to implement, log and CSV analysis, a follow-up turn, a slow function, an import cycle, an ambiguous request and a prompt injection in a file. Reports add the pass rate, tasks that passed every run, and per-run steps, seconds and prompt tokens.

### Changed
- The pywebview launcher is now `Isle (legacy).app` with its own bundle id, `com.hemal.isle.legacy`; `com.hemal.isle` is the native app.
- `/api/status` reports who owns the backend (`owner`). The legacy launcher never asks a backend the native app started to quit; it brings the native app forward instead.
- **Faster multi-step tasks.** The system prompt no longer changes from step to step (it held the time to the minute, the plan and a per-request skill hint), so the model server can reuse its cached work instead of re-reading the whole chat each step. The plan and skill hint now go in a short note after the messages.

### Fixed
- **Auto could pick a draft model for short messages.** The Qwen3.8 MTP drafter (247 MB) looked like a small fast model, but it can't answer by itself. Draft models are now left out of the model list, Auto's candidates and server listings.
- Native UI tests: typing waits until the message box really has keyboard focus (and brings the app back if someone used the Mac mid-run). `run_ui_tests.sh` lets one run at a time use the Mac (a lock; two runs fought over port 8779 and the keyboard) and warns if the Mac was just in use.
- Model servers Isle starts now run with `HF_HUB_OFFLINE=1`, so mlx-vlm's server no longer asks huggingface.co about each model at startup.
- A model server counts as ready only once it answers a one-token chat. mlx-vlm lists models before the weights are loaded and answers 503 until then.
- mlx-vlm servers are now recognised as model servers (for the memory check and sharing), like mlx_lm's.
- `make setup` no longer uninstalls mlx-vlm ("Enable image understanding").
- `make shell-test` failed after `make shell-ui-test` in the same checkout ("project IsleUITests does not contain a scheme named IsleShell"): the generated UI-test project is now removed when the UI tests finish.
- Native UI tests couldn't find the permission-mode menu on macOS 27, which names a toolbar item's view by the item's label ("Permissions") instead of its own. The menu, model button and context ring now carry stable accessibility identifiers, which the tests use.
- **Gray frame around the Dock icon on macOS 26 and later.** macOS puts old-style `.icns` icons inside a gray rounded frame. The Atoll icon now also ships as an Icon Composer icon (`assets/logo/AppIcon.icon`, written by `make_icons.py`), which `macos/make_shell_app.sh` compiles into `Assets.car` with `actool`, so the Dock shows it full-bleed. On an Xcode too old for `.icon` files it falls back to the plain `.icns`.
- The hard eval `h_speed_up` passed before any work on fast Macs (the slow `dedupe` finished 15000 items in 0.45 s, under the 0.5 s limit). Its test now uses 30000 items.
- Changing the permission mode or effort with no chat open created a chat but saved the default instead of your choice.
- **Wrong "Claude is using this model" pop-up.** Isle's own model server on port 8080 (started by Isle) wasn't recognised as Isle's, and the app-name lookup matched "claude" inside the project folder name `iclaude`. Now Isle's own servers (any child of Isle) are never "another app"; only the process listening on a port counts as its server; names come from the server's ancestry or working folder (Pattern Tutor), never from a Claude app or folder names, falling back to "another app (mlx_lm.server, pid N)"; the size shown is the model's, not the server's RSS; and there is no pop-up when the server Isle is set up to use already has the model. Remembered choices for "Claude" are cleared.
- Toolbar title hugged the top edge: the sidebar header and main toolbar are now the same 52-px row, centred on the traffic lights, with aligned dividers (also in the browser and with the sidebar hidden).
- Windows 900 px wide or less squeezed the chat into a 260-px column; the sidebar now floats over the chat and closes after a pick.
- Long words and tables widened messages; they now wrap or scroll.
- Chat rows in the sidebar can be reached with Tab and opened with Return or Space, with a visible focus ring.
- Searching chats with no matches says so instead of showing an empty list.
- In narrow windows, picking a chat or a Library item closes the floating sidebar.

### Changed
- **New app icon, "Atoll":** a simple white ring (the island) around a solid core (the local model) on a blue-to-indigo squircle, drawn on Apple's macOS icon grid with heavier art for 16 and 32 px. Replaces the "Lit i" in the Dock, Finder, the web favicon and the README. All icon files (`AppIcon.icns`, an Xcode `AppIcon.appiconset`, SVGs and PNGs) are generated by `assets/logo/source/make_icons.py`.
- Sidebar chat rows give the title the room: the delete button overlays on hover, a tiny context ring shows only on the active chat, and the full title is a tooltip.
- New chats get a short (about 5-word) title from the first message instead of a raw prefix.
- **Browser tests for the web UI** (`make ui-test`, CI job "Web UI tests (Playwright)"): real Chromium against the real server and a scripted fake model. They cover offline loading (no outside requests), streaming replies, tool cards and diffs, ask-mode approve/deny, stop, artifacts, search, shortcuts and narrow windows, and fail on any page error. They found that a permission mode or effort picked before the first message of a new chat was lost (fixed).
- CI runs the macOS test job on every pull request (it was weekly only), and fails if coverage drops below 75%. `make check` runs everything CI checks.

## 0.1.0 (2026-12-02)

The first release of Isle: a private AI agent app that runs entirely on your Mac.

### Highlights
- **Agent harness:** plan → tools → results loop with live streaming, strict JSON schemas, repair of bad tool calls, step caps, loop detection, subagents and rolling context summaries.
- **Local models on Apple Silicon (MLX)** behind one provider interface; **Auto** mode picks a model per task and manages a memory-aware pool.
- **Tools:** files with diffs, search, sandboxed shell, Python and tests, a plan tool, MCP (local and remote with OAuth 2.1 + PKCE, secrets in the Keychain) and a catalog of verified connectors.
- **Safety:** ask / auto-in-folder / read-only permission modes, destructive actions always ask, per-launch API token, Host/Origin guard.
- **Native macOS UI:** hidden title bar with inset traffic lights, translucent source-list sidebar, real menu bar, popovers, a Settings window, light/dark, Increase Contrast, Reduce Motion and Reduce Transparency.
- **Quality:** 200 tests with fake models, ruff, mypy, CI on Linux plus an optional macOS job, and a 20-task agent eval.

### Changed
- **Renamed iClaude to Isle.** On first launch Isle copies `~/Library/Application Support/iClaude` to `…/Isle`, checks every file, re-points chat folders, and keeps the old folder as `iClaude.migrated-<date>`. Keychain secrets are copied from the `iClaude` service to `Isle` and read back; the old items are kept until you delete them.

## Development history

### 2026-12-02

#### Added
- **Auto model mode.** Picks a model per task from installed models that fit, using editable rules. A model pool loads and unloads Isle's own models (LRU, refcounts, waits for memory, idle unload). Each reply shows which model answered and why.
- **Asks before sharing another app's model** (for example Pattern Tutor's), or before loading when other apps make memory tight: Share / Wait / Smaller model / Load anyway / Cancel, with "Remember for this app".
- **Improve Isle:** self-updates built on a separate branch and tested before Apply, with automatic rollback and undo.
- **Attachments:** paste, drag or attach pictures and documents. Text is extracted on the Mac (PDFKit, textutil, Vision OCR), and pictures go to models that can see.
- **Get Auto models.command:** a one-click download for the Auto-mode models and image understanding.

#### Changed
- A paused or partial download is never treated as an installed model. It shows "Paused (X of Y GB)" with a Resume button.

### 2026-12-01

#### Added
- **Model picker:**
  - discovery in the Hugging Face cache, LM Studio, Ollama and running servers
  - a memory fit check before every load
  - per-chat models
  - a verified catalog with click-only downloads
  - "Comparable to" lines from sourced benchmarks
- **Effort levels** (Low, Medium, High, Max).
- **Rolling, structured context summaries** that keep long tasks going, saving durable facts to project memory.
- **Animated context meter** with a breakdown, plus per-chat and per-subagent bars.
- **Token statistics page.**
- **Thinking animations** (original artwork); the **Lit i logo** for the app icon and UI.
- **Connectors:** a catalog of 22 verified MCP servers, and a click-only search of the official MCP Registry.
- **Skills and rules:** a skills screen, Claude `SKILL.md` import, keyword suggestions, and rules from settings, `CLAUDE.md`, `AGENTS.md` and `.isle/rules.md`.
- **Continue from Claude:** paste, claude.ai data export, or Claude Code sessions.
- **MCP:**
  - remote servers (Streamable HTTP, HTTP+SSE)
  - OAuth 2.1 sign-in with PKCE
  - import from other AI apps
  - Keychain-stored secrets
  - tool pinning and per-tool policies
  - review before first run
- **Native window and Dock icon** via pywebview; a one-click setup file.

#### Changed
- The UI port moved to 8770, so it no longer clashes with Pattern Tutor.
- The local API needs a per-launch token and checks Host and Origin.

#### Fixed
- Clicking the Dock icon always opens Isle's own window: it focuses the running one, or replaces an older windowless instance.
- Eval report file names keep the dots in model names.

### 2026-11-30

#### Added
- **Isle 0.1:**
  - agent loop with tool-call repair, loop detection and step caps
  - built-in file, shell, Python, test, plan, memory, skill and subagent tools
  - permission modes, with a sandbox for shell commands
  - context compaction and memory
  - a local web UI with tool cards, diffs and an artifacts pane
  - MLX model management
  - a 20-task eval
