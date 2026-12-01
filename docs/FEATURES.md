# iClaude features

This list is what iClaude can already do. The "Check Claude updates" button compares new Claude release notes against it, so keep it up to date when you add features.

## Model
- Any OpenAI-compatible local server behind one provider interface (MLX by default; Ollama, LM Studio, llama.cpp, vLLM by config).
- Starts the MLX server on launch and stops it on quit; on/off toggle; status light (off, loading, ready, error).
- Reasoning (`<think>`) shown as a collapsible "Thinking" block; text-format `<tool_call>` tags parsed.

## Agent harness
- Agent loop: plan, call tools, read results, retry on errors, stop when done; streams tokens and tool calls live.
- Tool-call guard: strict JSON schemas, automatic repair (code fences, Python literals, trailing commas, wrong argument names, wrong types, fuzzy tool names, enum fixes), clear errors otherwise.
- Step cap, limit on consecutive errors, loop detection with one nudge, then stop.
- Stop button cancels the model and any running tool.
- Built-in tools: read_file, write_file, edit_file (with diffs), search_files, run_shell, run_python, run_tests, todo_write, remember, load_skill, subagent.
- Shell commands run in the chat's working folder, with timeouts, under a macOS sandbox that only allows writes inside that folder.
- Permission modes: ask every time, auto-approve inside the folder, read-only. Destructive actions always ask.
- Subagents: a fresh context for a focused task, read-only by default, returns a summary.
- MCP client: local (stdio) and remote (Streamable HTTP, with fallback to HTTP+SSE) servers in the shared `mcpServers` format; tools appear as `<server>__<tool>`.
- MCP servers screen: status (off, connecting, connected, needs sign-in, error), local / 🌐 internet badge, tool list, on/off, sign in / sign out, edit, remove, reconnect; add by pasting JSON, a simple form, or importing from Claude Desktop, Claude Code, Cursor, Windsurf, VS Code and LM Studio. Changes apply without a restart.
- MCP safety: new servers start off and are reviewed first ("Review and turn on"); secrets in the macOS Keychain; OAuth 2.1 sign-in with PKCE S256, state, resource indicators, loopback redirect, scopes shown first, tokens bound to their server; https only; per-tool Ask / Allow / Off; tool pinning (changed tools switched off until reviewed); untrusted wrapping, size limits and timeouts for remote results; minimal environment for local servers.
- Context management: token estimate calibrated by the server's real counts, auto-compaction into a summary at 75%, a context ring, a manual compact (click the ring), and Refresh (fresh context, keeps system prompt and memory).
- Memory: global and per-project Markdown files, the `remember` tool, an editor in Settings.
- Skills: Markdown instruction files (bundled + your own); the agent sees names and descriptions and loads one when it fits.

## Storage
- Everything in `~/Library/Application Support/iClaude` (outside the app folder): chats in SQLite, memory, skills, config.
- Automatic backups on start, every 30 minutes and on quit; keeps the newest 20.

## UI
- Local web UI with all assets bundled (no CDN), optional native window. Listens on 127.0.0.1 only, checks Host and Origin (DNS-rebinding protection), and needs a per-launch API token.
- Markdown with syntax-highlighted code blocks and copy buttons.
- Collapsible tool-call cards with input, output, diff and auto-repair notes; subagent progress inside its card.
- Permission prompts inline (allow once, always allow for this run, deny).
- Sidebar with projects and chats, search, delete; projects can point at a folder.
- File attachments (button or drag and drop).
- Artifacts pane: files written in the chat and code blocks, with code view and live preview for HTML, SVG and Markdown; copy and download.
- Plan panel showing the todo list; high-contrast dark mode and a light mode; keyboard shortcuts (⌘K new chat, ⌘\ sidebar, ⌘. artifacts, Esc stop).

## Quality
- Python 3.12, FastAPI, uv, ruff, type hints, pytest; agent loop tested with a scripted fake model.
- 20-task eval set (`uv run iclaude-eval`) with Markdown/JSON reports for comparing models.
- Opt-in "Check Claude updates" button that proposes changes and builds approved ones on a git branch.
