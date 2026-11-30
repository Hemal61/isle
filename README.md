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
| `src/iclaude/mcp_client.py` | Connects MCP servers. |
| `src/iclaude/updates.py` | The "Check Claude updates" button. |
| `src/iclaude/evals.py` | The 20-task eval set. |
| `web/` | The UI. Plain HTML, CSS and JS, with libraries vendored in `web/vendor/`. |
| `skills/` | The bundled skills. Your own skills go in the data folder's `skills/`. |

## Your data

Everything you create lives in `~/Library/Application Support/iClaude/`, never in this folder:

- `config.json` holds the model, permissions, MCP servers and update sources. You can also edit it under **Settings & memory**.
- `chats.db` holds every chat.
- `memory/` has `global.md` plus one file per project.
- `skills/` is for your own skills: a `name.md` file, or `name/SKILL.md` with a `name:` and `description:` header.
- `backups/` gets dated copies on start, every 30 minutes and on quit. The newest 20 are kept.
- `workspaces/` holds the default working folders for chats.

## Using a different model

Open **Settings & memory** and change `model`, for example to use Ollama:

```json
"model": {"name": "ollama", "base_url": "http://127.0.0.1:11434/v1", "model": "qwen3:32b", "manage": false}
```

Set `manage` to `false` when another app runs the server.

## Adding MCP tools

Add entries under `mcp_servers` in the settings:

```json
"mcp_servers": {"time": {"command": "uvx", "args": ["mcp-server-time"]}}
```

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
