<p align="center"><img src="assets/logo/iclaude-256.png" width="96" alt="iClaude logo"></p>

# iClaude

A Claude-style agent app that runs entirely on your Mac. It uses your local MLX model, works offline, and keeps your chats and memory on your disk.

## Start it

1. Double-click **iClaude.app**. It starts the model, the server and a window. Quitting stops all three.
2. Or run it from a terminal: `uv run iclaude`. Useful flags are `--no-model` (don't start the model), `--browser` and `--no-window`.

The first launch needs `uv sync` to have been run once, which installs the Python packages into `.venv/`. After that, everything works with Wi-Fi off.

To rebuild the launcher after moving this folder, run `./launcher/make_app.sh`.

## How it fits together

```
Browser UI (web/)  ──HTTP + streaming──▶  FastAPI server (server.py, runtime.py)
                                              │
                         ┌────────────────────┼─────────────────────┐
                         ▼                    ▼                     ▼
                 Agent loop (agent/)    Storage + memory      Model manager
                 guard · context ·      (storage.py)          (model_manager.py)
                 subagents                  │                       │
                         │                  ▼                       ▼
                         ▼          ~/Library/Application     mlx_lm.server
                 Tools (tools/)       Support/iClaude/        (or Ollama, LM Studio)
                 + MCP servers
```

| Folder or file | What it is |
| --- | --- |
| `src/iclaude/providers/` | The one model interface. `openai_compat.py` talks to MLX, Ollama or LM Studio, and `fake.py` is used in tests. |
| `src/iclaude/agent/loop.py` | The agent loop: plan, call tools, read results, retry, and stop. |
| `src/iclaude/agent/guard.py` | Checks and repairs the model's tool calls. |
| `src/iclaude/agent/context.py` | Token counting and compaction. |
| `src/iclaude/tools/` | The built-in tools. |
| `src/iclaude/permissions.py` | The ask, auto and read-only modes. Destructive actions always ask. |
| `src/iclaude/mcp_client.py` | Connects MCP servers (stdio, Streamable HTTP, HTTP+SSE). |
| `src/iclaude/mcp_auth.py` | Sign-in for remote MCP servers (OAuth 2.1 + PKCE). |
| `src/iclaude/mcp_import.py` | Reads other apps' MCP configs; `uv run python -m iclaude.mcp_import` imports them all (off). |
| `src/iclaude/secrets_store.py` | Keeps secrets in the macOS Keychain. |
| `src/iclaude/models.py`, `hardware.py` | Model discovery, memory pre-flight check, downloads. |
| `src/iclaude/connectors.py` | The verified connector catalog (`assets/catalog/connectors.json`). |
| `src/iclaude/rules.py`, `skills.py` | Rules and skills. |
| `src/iclaude/bridge.py` | Continue from Claude. |
| `src/iclaude/selfupdate.py`, `launcher/rollback.sh` | Improve iClaude, with rollback. |
| `src/iclaude/attachments.py` | Attachments and on-device text extraction. |
| `src/iclaude/updates.py` | The "Check Claude updates" button. |
| `src/iclaude/evals.py` | The 20-task eval set. |
| `web/` | The UI. Plain HTML, CSS and JS, with libraries vendored in `web/vendor/`. |
| `skills/` | The bundled skills. Your own skills go in the data folder's `skills/`. |

## Your data

Everything you create lives in `~/Library/Application Support/iClaude/`, never in this folder:

- `config.json` holds the model, permissions, MCP servers and update sources. You can also edit it under **Settings & memory**. It never holds secrets: those are in your Keychain.
- `chats.db` holds every chat.
- `memory/` has `global.md` plus one file per project.
- `skills/` is for your own skills: a `name.md` file, or `name/SKILL.md` with a `name:` and `description:` header.
- `backups/` gets dated copies on start, every 30 minutes and on quit. The newest 20 are kept.
- `workspaces/` holds the default working folders for chats.

## What's in the app

- **Model picker** (top bar): choose a model per chat. It checks memory first, and never uses another app's model server for a different model.
- **Effort** (next to Send): Low, Medium, High or Max.
- **Sidebar**: ✨ Improve (change iClaude itself, safely), ↪ From Claude (continue a Claude conversation), 📚 Skills & rules, 🧩 Connectors, 🔌 MCP, 📊 Stats, ⟳ Updates, ⚙ Settings.
- **Attachments**: paste, drag or 📎. Pictures and documents are read on this Mac.

## Using a different model

Open **Settings & memory** and change `model`, for example to use Ollama:

```json
"model": {"name": "ollama", "base_url": "http://127.0.0.1:11434/v1", "model": "qwen3:32b", "manage": false}
```

Set `manage` to `false` when another app runs the server.

## Adding MCP servers (more tools)

Open **🔌 MCP servers** in the sidebar. There are three ways to add a server:

- **Paste JSON**: paste the config from any app's or server's docs. A whole `mcpServers` block, VS Code's `servers` block, or a single server all work.
- **Simple form**: Local (command, arguments, environment) or Remote (URL plus an optional header such as `Authorization`).
- **Import from other apps**: reads the MCP settings of Claude Desktop, Claude Code (`~/.claude.json`, including per-project servers, and `~/.claude/settings.json`), Cursor (`~/.cursor/mcp.json`), Windsurf (`~/.codeium/windsurf/mcp_config.json`), VS Code (`~/Library/Application Support/Code/User/mcp.json`) and LM Studio (`~/.lmstudio/mcp.json`). It only reads them when you click, and you tick what to add. Names you already have are skipped, never overwritten.

The format is the one other apps use, saved in `config.json` under `mcpServers` (the old `mcp_servers` key is still read):

```json
"mcpServers": {
  "time":   {"command": "uvx", "args": ["mcp-server-time"]},
  "github": {"type": "http", "url": "https://api.githubcopilot.com/mcp/"}
}
```

Local servers run on this Mac over stdio. Remote servers use the internet, over Streamable HTTP, or the older HTTP+SSE when the server only speaks that. Each server's tools appear to the model as `<server>__<tool>`.

### Safety

- **Everything new starts off.** A new server never runs or connects until you've seen its exact command or URL under **Review and turn on** and turned it on.
- **Secrets live in your macOS Keychain** (service "iClaude"), not in files. That covers API keys, tokens, passwords and `Authorization` headers. `config.json` and backups only hold a `keychain:` reference, and the settings screens show `••••••`. Secrets are written through `security -i` on stdin, so they never appear in the process list.
- **Sign-in (OAuth)** follows the MCP authorization spec: PKCE (S256), a checked random `state`, the `resource` parameter, and a loopback redirect to `http://127.0.0.1:8770/oauth/callback`. Before your browser opens, iClaude shows you the site and the access it asks for. Tokens are kept in the Keychain, refreshed automatically, and only ever sent to the server they were issued for. **Sign out** deletes them.
- **https only** for remote servers and sign-in servers, except addresses on this Mac.
- **Per-tool control:** each tool can be set to Always ask, Allow or Off. Remote tools ask by default unless they're marked read-only. Remote results are marked as untrusted for the model, cut at 40,000 characters, and time out after 120 s.
- **Tool pinning:** when you approve a server, iClaude remembers a fingerprint of each tool's name, description and inputs. If a tool changes or a new one appears later, it's switched off and flagged until you review it. This protects against tool poisoning and "rug pulls".
- **Minimal environment:** local servers get only `PATH`, `HOME` and their own `env`, not your whole shell environment.
- **The local web server** listens on 127.0.0.1 only. It checks the `Host` and `Origin` of every request, which blocks DNS rebinding and other websites, and the API needs a random token created at each launch. Only the window iClaude opens gets that token.

The Keychain keeps secrets out of files, backups and logs. It can't protect them from malware that is already running as your user.

## Measuring a model

```
uv run iclaude-eval                     # uses the model in your config
uv run iclaude-eval --list              # see the 20 tasks
uv run iclaude-eval --name ollama-qwen --base-url http://127.0.0.1:11434/v1 --model qwen3:32b
```

Reports go to `~/Library/Application Support/iClaude/evals/`.

## Development

```
uv sync            # install
uv run pytest      # tests (the agent loop is tested with a fake model)
uv run ruff check . && uv run ruff format --check .
```
