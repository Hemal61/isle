# Architecture

Isle is a local web app with a native window. A FastAPI server holds everything; a plain HTML, CSS and JS front end talks to it over a token-protected local API; models run in separate MLX server processes.

## The big picture

```mermaid
flowchart LR
  subgraph Window["Native window (pywebview / WKWebView)"]
    UI["Web UI<br/>web/app.js"]
  end
  UI -- "HTTP + SSE<br/>127.0.0.1:8770<br/>token + Host/Origin checks" --> API["FastAPI server<br/>server.py"]
  API --> RT["Runtime<br/>runtime.py"]
  RT --> AG["Agent loop<br/>agent/loop.py"]
  RT --> ST[("SQLite chats + stats<br/>memory, rules, skills<br/>~/Library/Application Support/Isle")]
  RT --> RO["Router<br/>router.py"]
  RT --> PO["Model pool<br/>pool.py"]
  AG --> TL["Built-in tools<br/>tools/ + permissions.py"]
  AG --> MCP["MCP client<br/>mcp_client.py"]
  AG --> PR["Provider<br/>providers/openai_compat.py"]
  PO --> M1["mlx_lm.server :8081"]
  PO --> M2["mlx_lm.server :8082"]
  PO -. "shared, never stopped" .-> PT["Other app's server<br/>(e.g. Pattern Tutor :8080)"]
  PR --> M1
  MCP --> L["Local MCP servers (stdio)"]
  MCP --> R["Remote MCP servers<br/>(HTTPS, OAuth)"]
  RT --> KC[("macOS Keychain")]
```

## One message, end to end

```mermaid
sequenceDiagram
  participant U as You
  participant UI as Web UI
  participant S as Server
  participant R as Router + Pool
  participant A as Agent loop
  participant M as Model server
  participant T as Tools / MCP
  U->>UI: type a message (+ attachments)
  UI->>S: POST /api/chats/{id}/send
  S->>R: plan_route(task) → model + reason
  R-->>UI: (if another app's model is involved) pop-up: share / wait / smaller / cancel
  R->>M: acquire: fit check → evict idle LRU → load → wait until ready
  S->>A: run(conversation)
  loop until done or step limit
    A->>A: compact old turns if the context is ≥75% full
    A->>M: stream(messages, tools, enable_thinking)
    M-->>UI: tokens (SSE)
    A->>A: guard: validate and repair tool calls, detect loops
    A->>T: call tool (permission check: ask / auto / read-only)
    T-->>A: result (remote results are wrapped as untrusted)
  end
  A-->>UI: done (+ "Auto → model (reason)")
  S->>R: release(model)
```

## Main parts

| Part | Files | What it does |
| --- | --- | --- |
| Launcher | `app.py`, `macos/` (native app), `launcher/make_app.sh` (legacy) | Single instance (focus the window or replace an older windowless instance), per-launch API token, native window, health check after self-updates |
| API | `server.py` | REST + SSE, request guard (Host/Origin/token), all screens' endpoints |
| Runtime | `runtime.py` | Owns settings, storage, MCP, model pool, router, runs; starts runs and subagents |
| Agent loop | `agent/loop.py`, `guard.py`, `context.py`, `effort.py` | Tool-calling loop, repair of malformed calls, loop detection, step caps, effort levels, rolling summaries, context breakdown |
| Providers | `providers/` | One interface (`stream`) for any OpenAI-compatible server; `FakeProvider` for tests |
| Model discovery and fit | `models.py`, `hardware.py` | HF cache / LM Studio / Ollama discovery, KV-cache estimate per layer type, memory snapshot, downloads |
| Router | `router.py` | Rule table, traits, switching penalty → `Route(model, reason)` |
| Model pool | `pool.py`, `model_manager.py` | Several servers on 8081+, refcounts, LRU eviction of idle models only, waiting for memory, idle unload |
| Sharing | `sharing.py` | Finds other apps' model servers (process tree) and clients of ours (lsof) |
| MCP | `mcp_client.py`, `mcp_auth.py`, `mcp_secrets.py`, `mcp_import.py`, `connectors.py` | stdio / Streamable HTTP / HTTP+SSE, OAuth 2.1 + PKCE, Keychain secrets, import, verified catalog |
| Storage | `storage.py`, `config.py` | SQLite chats and stats, Markdown memory, JSON config, backups |
| Skills and rules | `skills.py`, `rules.py` | Skill library with keyword suggestions; rules from settings and the working folder |
| Continue from Claude | `bridge.py` | Paste, claude.ai export, Claude Code sessions → summary + transcript |
| Improve Isle | `selfupdate.py`, `launcher/rollback.sh` | Worktree branch → checks → Apply with tag → health check → rollback / undo |
| Attachments | `attachments.py` | Limits, type detection, PDFKit / textutil / Vision OCR extraction, image parts |

## Model pool and router

```mermaid
flowchart TD
  T["Task: text, effort, pictures, subagent, size"] --> F{"First matching rule"}
  F -->|pictures| V["prefer: can see"]
  F -->|High/Max| S["prefer: strongest"]
  F -->|subagent| Q["prefer: fast"]
  F -->|long context| C["prefer: largest context"]
  F -->|tool-heavy| AF["prefer: fast + agentic"]
  F -->|short / Low| FL["prefer: fastest loaded"]
  V & S & Q & C & AF & FL --> SC["Score installed, fitting models<br/>− switching penalty if not loaded"]
  SC --> P["Pool.acquire(model)"]
  P --> FIT{"Fit check"}
  FIT -->|fits| LOAD["Load on a free port 8081+"]
  FIT -->|"fits after unloading idle (LRU)"| EV["Unload idle Isle models"] --> LOAD
  FIT -->|"busy models hold memory"| W["Wait for memory (X is finishing)"] --> FIT
  FIT -->|"never fits"| ERR["Explain and stop"]
```

Never unloaded: models with active runs (refcount > 0), servers started by other apps, and Isle servers that another process is connected to.

## Self-update flow

```mermaid
flowchart LR
  A["✨ Improve: describe a change"] --> B["git worktree add<br/>branch isle-self/slug"]
  B --> C["Agent edits the worktree"]
  C --> D["Check: commit, pytest, ruff,<br/>headless start on a spare port"]
  D --> E{"Update ready card"}
  E -->|Apply| F["Backup data → tag isle-good-… → merge"]
  F --> G["Restart → launcher health check (60 s)"]
  G -->|OK| H["Done"]
  G -->|fails| I["rollback.sh: reset to tag, notify"]
  E -->|Discard| J["Remove worktree and branch"]
```

## Native app (`macos/`)

Isle.app in the Dock is a small Swift/AppKit app around the same web UI. The pywebview launcher is kept as a fallback, `Isle (legacy).app`.

| | Native app (`Isle.app`, `com.hemal.isle`) | pywebview launcher (`Isle (legacy).app`, `com.hemal.isle.legacy`) |
|---|---|---|
| Window | Swift/AppKit owns it: one unified `NSToolbar` row (sidebar, new chat, the chat title centred on the traffic lights' line, working folder and rules menu, model, permission mode, context ring, refresh, artifacts) and a native menu bar | Python opens a WKWebView via pywebview; `native_mac.py` adds menus and insets the traffic lights; the page draws its own toolbar row |
| Backend | Child process: `uv run --offline isle --no-window --port <port>` in the project folder with `ISLE_OWNER=shell`, logged to `<data>/logs/shell-backend.log` | Same process |
| Token | Read from `<data>/session-token` (mode 0600, written by the backend) and put in the URL fragment (`/?shell=1#t=…`) | Put in the URL fragment by the Python side |
| Already running | Reuses an Isle that answers `/api/status` with the saved token, and never stops it | Focuses its window; if the native app owns the backend (`/api/status` says `owner: shell`) it opens the native app instead and never asks that backend to quit; an older windowless Isle is replaced |
| Quit | ⌘Q, closing the window or SIGTERM stops the backend it started (SIGTERM, then SIGKILL after 15 s); "Quit Isle" in the page ends the backend and the app follows | Closing the window stops everything |
| After a self-update | First start is a health check: if the backend doesn't come up, `rollback.sh` (bundled) resets to the last good tag and it tries once more | The same check, in the launcher script |
| Errors | A native sheet with **Show Log** | Dialog via osascript |

**Page ↔ toolbar.** A `WKUserScript` marks the page as inside the shell before any of its scripts run (`html.shell`), which hides the page's own top bar and sidebar header. The page sends its toolbar state (title, model and its fit, mode, context %, folder, rules, theme) to the `isle` message handler whenever it changes; the app accepts it only from the main frame on 127.0.0.1. Toolbar clicks go back as `window.isleCommand(...)` (the same commands as the menu bar) or `window.isleShellSet(key, value)` for the title and mode, JSON-quoted. An explicit Light/Dark choice in Settings sets the window's appearance too; Auto follows macOS. `alert`/`confirm`/`prompt`, file pickers and downloads (to ~/Downloads, never overwriting) are native.

**Build and install.** `make shell` builds `macos/build/Isle.app` (xcodebuild, ad-hoc signed); `make shell-test` runs its unit tests; `make native` (or double-click `Switch Isle to native.command`) installs it at `./Isle.app`, the path the Dock entry points to, and keeps the legacy launcher. It never quits a running Isle. The app finds the project from `IsleProjectDir` in its Info.plist (or `ISLE_PROJECT`), and honours `ISLE_HOME` and `ISLE_PORT`. `ISLE_DEBUG_CONTROL=1` turns on a test hook (`DebugControl.swift`) that lets a script press shortcuts, switch appearance, resize and save window snapshots of that one process; it is off otherwise.

## Web UI

A single page (`web/index.html`, `web/app.js`, `web/app.css`) with no build step. Markdown is rendered with marked, sanitized with DOMPurify and highlighted with highlight.js; all three are vendored (no network). The page receives the API token through the URL fragment and keeps it in `sessionStorage`; a same-site cookie covers previews.
