# Isle features

This list is what Isle can already do. The "Check Claude updates" button compares new Claude release notes against it, so keep it up to date when you add features.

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

## Models
- Model picker: models in the Hugging Face cache and LM Studio, models served by Ollama or LM Studio, and a recommended catalog (verified repos, exact sizes) with Download buttons (only on click).
- Memory pre-flight check before loading: weights + KV cache (per layer type) × 1.10 + 2 GB, compared with the GPU limit, free memory and other model servers; green / amber (asks) / red (blocked, with advice). Re-checked before launch; a banner offers to stop generating under memory pressure.
- Swapping never touches another app's server: Isle's own server runs other models on port 8081. Per-chat model and context, default in settings.
- "Comparable to" lines with verified, sourced benchmark numbers (vendor-reported where so).

## Auto model mode
- Auto (the default) picks a model per task with editable rules: pictures → a model that can see; High/Max effort → strongest; subagents → fast; long conversations → largest context; tool-heavy coding → fast agentic; short requests → fastest already loaded. A switching penalty prevents thrashing; a chosen model overrides per chat.
- Model pool: several Isle-owned servers (ports 8081+) with refcounts, LRU unloading of idle models, "Waiting for memory" when busy models hold the memory, idle unload after 10 minutes and under memory pressure. Another app's server (Pattern Tutor) is shared and never stopped.
- Replies show which model answered and why; a Models in memory panel with Unload; routing decisions in Token statistics.
- Asks before sharing another app's loaded model or loading when other apps make memory tight (Share / Wait / Smaller / Load anyway / Cancel, remembered per app); never stops another app's process.
- Paused downloads are never used; they show Paused (X of Y GB) with Resume.

## Effort, context and stats
- Effort per chat (Low / Medium / High / Max): thinking on/off, thinking budget, step limit, self-check, subagent allowance.
- Rolling structured summaries (goal, decisions, plan, files, open questions, key facts) merged at 75% full; durable facts saved to project memory; works inside one long task; "Context refreshed" divider.
- Animated context ring with a breakdown on hover; mini bars per chat and per subagent.
- Token statistics page: per-day chart, by model, chat and effort.

## Connectors, skills and rules
- Connectors screen: 22 verified connectors with source links (MCP reference servers, Xcode, Shopify Dev, GitHub, Notion, Linear, Slack, Metricool, Robinhood Trading, Google Workspace); "Browse more" searches the official MCP Registry only on click (community, unverified).
- Skills screen: create, edit, delete, on/off, import Claude SKILL.md folders; matching skills are suggested in the prompt.
- Rules: global and per-project, plus CLAUDE.md, AGENTS.md and .isle/rules.md from the working folder; a Rules chip per chat.

## Continue from Claude
- Paste a conversation or handoff (with a ready-made handoff prompt), import claude.ai's data export, or a local Claude Code session. A new chat starts from a structured summary with the full transcript as a file, and continues.

## Improve Isle
- Change Isle from a chat: separate git worktree branch, tests + ruff + headless start, an "Update ready" card with diff, Apply with a tagged good version and data backup, automatic rollback if the new version doesn't start, Undo and history. Security code needs a second confirmation; destructive-command guards can't be removed.

## Attachments
- Paste, drag or attach files and pictures (25 MB, no programs). Text extracted on this Mac (PDFKit, textutil, Vision OCR); big files are read in chunks; chips show size and token cost. Models that can see get the picture (needs mlx-vlm, installed only on click).

## Storage
- Everything in `~/Library/Application Support/Isle` (outside the app folder): chats in SQLite, memory, skills, config.
- Automatic backups on start, every 30 minutes and on quit; keeps the newest 20.

## UI
- Local web UI with all assets bundled (no CDN), optional native window. Listens on 127.0.0.1 only, checks Host and Origin (DNS-rebinding protection), and needs a per-launch API token.
- Markdown with syntax-highlighted code blocks and copy buttons.
- Collapsible tool-call cards with input, output, diff and auto-repair notes; subagent progress inside its card.
- Permission prompts inline (allow once, always allow for this run, deny).
- Sidebar with projects and chats, search, delete; projects can point at a folder.
- File attachments (button or drag and drop).
- Artifacts pane: files written in the chat and code blocks, with code view and live preview for HTML, SVG and Markdown; copy and download.
- Thinking animations (animated Lit i mark, shimmering status words, smooth streaming, tool spinners, pulsing subagents; reduced-motion aware).
- Plan panel showing the todo list; high-contrast dark mode and a light mode; keyboard shortcuts (⌘K new chat, ⌘\ sidebar, ⌘. artifacts, Esc stop).

## Quality
- Python 3.12, FastAPI, uv, ruff, type hints, pytest; agent loop tested with a scripted fake model.
- 20-task eval set (`uv run isle-eval`) with Markdown/JSON reports for comparing models, plus a 20-task hard suite with repeat runs (`--suite hard --repeat 3`).
- Search past chats: a full-text index over every chat, and a `search_chats` tool for the agent.
- Opt-in "Check Claude updates" button that proposes changes and builds approved ones on a git branch.
