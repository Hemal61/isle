# Changelog

All notable changes, newest first. Dates are when the work was committed.

## 2026-12-02

### Added
- **Auto model mode.** Picks a model per task from installed models that fit, using editable rules. A model pool loads and unloads iClaude's own models (LRU, refcounts, waits for memory, idle unload). Each reply shows which model answered and why.
- **Asks before sharing another app's model** (for example Pattern Tutor's), or before loading when other apps make memory tight: Share / Wait / Smaller model / Load anyway / Cancel, with "Remember for this app".
- **Improve iClaude:** self-updates built on a separate branch and tested before Apply, with automatic rollback and undo.
- **Attachments:** paste, drag or attach pictures and documents. Text is extracted on the Mac (PDFKit, textutil, Vision OCR), and pictures go to models that can see.
- **Get Auto models.command:** a one-click download for the Auto-mode models and image understanding.

### Changed
- A paused or partial download is never treated as an installed model. It shows "Paused (X of Y GB)" with a Resume button.

## 2026-12-01

### Added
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
- **Skills and rules:** a skills screen, Claude `SKILL.md` import, keyword suggestions, and rules from settings, `CLAUDE.md`, `AGENTS.md` and `.iclaude/rules.md`.
- **Continue from Claude:** paste, claude.ai data export, or Claude Code sessions.
- **MCP:**
  - remote servers (Streamable HTTP, HTTP+SSE)
  - OAuth 2.1 sign-in with PKCE
  - import from other AI apps
  - Keychain-stored secrets
  - tool pinning and per-tool policies
  - review before first run
- **Native window and Dock icon** via pywebview; a one-click setup file.

### Changed
- The UI port moved to 8770, so it no longer clashes with Pattern Tutor.
- The local API needs a per-launch token and checks Host and Origin.

### Fixed
- Clicking the Dock icon always opens iClaude's own window: it focuses the running one, or replaces an older windowless instance.
- Eval report file names keep the dots in model names.

## 2026-11-30

### Added
- **iClaude 0.1:**
  - agent loop with tool-call repair, loop detection and step caps
  - built-in file, shell, Python, test, plan, memory, skill and subagent tools
  - permission modes, with a sandbox for shell commands
  - context compaction and memory
  - a local web UI with tool cards, diffs and an artifacts pane
  - MLX model management
  - a 20-task eval
