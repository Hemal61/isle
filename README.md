<p align="center"><img src="assets/logo/iclaude-256.png" width="112" alt="iClaude logo: a white i with a glowing teal dot"></p>

<h1 align="center">iClaude</h1>

<p align="center"><b>A private AI assistant that lives on your Mac.</b><br>
It chats, writes and fixes code, works with your files and tools, and never sends your data anywhere.</p>

---

iClaude is an agent app in the style of Claude that runs entirely on your Mac. It uses local open models on Apple Silicon (MLX), so it works offline, costs nothing per message, and keeps every chat, file and memory on your own disk. It picks the right model for each task, loads models when needed and frees memory when they're idle. It can use the same tools other AI apps use (MCP), follows your rules and skills, can pick up a conversation you started in Claude, and can even improve its own code, safely.

<p align="center"><img src="docs/screenshots/chat.jpg" width="820" alt="iClaude fixing a bug: tool cards with a diff and test results"></p>

## What it does

- **Works on your files.** It reads, writes and edits files with diffs, searches, runs commands and tests in a sandboxed folder, and keeps a plan. Every change asks first, unless you allow it.
- **Picks the model for you.** In **Auto** mode it chooses a model for each task: the strongest one for hard work, a fast one for coding loops, one that can see for pictures. It loads models when needed and unloads idle ones, after checking each fits in memory first.
- **Respects other apps.** If another app (like Pattern Tutor) already has a model loaded, iClaude asks before sharing it or using the memory, and never closes another app.
- **Adds more tools.** A catalog of 22 verified MCP connectors (GitHub, Notion, Linear, Slack, Google Workspace, Xcode, …), plus import from Claude Desktop, Claude Code, Cursor, Windsurf, VS Code and LM Studio. Secrets go in your Keychain.
- **Follows your rules and skills.** Global and per-project rules, `CLAUDE.md` and `AGENTS.md`, and Claude-style skills it loads when they fit.
- **Keeps long tasks going.** When the context fills up, it summarizes older messages into a rolling summary (goal, decisions, plan, files) and carries on.
- **Continues from Claude.** Paste a handoff, import your claude.ai data export, or open a Claude Code session, and iClaude carries on the work.
- **Reads pictures and documents on your Mac.** PDFs, Word, RTF and HTML, and text in images via on-device OCR. Models that can see get the picture itself.
- **Improves itself.** Ask for a change to iClaude. It builds it on a separate branch, tests it, shows you the diff, and only applies it when you click, with automatic rollback.
- **Shows its work.** Effort levels (Low → Max), a live context meter, token statistics, and a note under every reply saying which model answered and why.

<p align="center">
  <img src="docs/screenshots/models.jpg" width="400" alt="Model picker with Auto and memory fit badges">
  <img src="docs/screenshots/stats.jpg" width="400" alt="Token statistics">
</p>

## Requirements

- A Mac with **Apple Silicon** (M1 or later). 32 GB of memory or more is recommended; it was built on 64 GB.
- **macOS 14** or later.
- **[uv](https://docs.astral.sh/uv/)**, the Python package manager (`brew install uv`).
- **An MLX model server:** `mlx_lm` installed as a uv tool (`uv tool install mlx-lm`), with at least one MLX model downloaded, for example `mlx-community/Qwen3.8-27B-4bit`. Ollama and LM Studio also work.

## Quick start

1. Get the code and install its Python packages into the project (nothing global):
   ```bash
   cd ~/Projects/iclaude
   uv sync --extra desktop
   ```
2. Double-click **`Set up iClaude.command`**. It builds `iClaude.app`, adds it to your Dock, and enables the native window.
3. Click **iClaude** in the Dock. The first start loads the model, which takes a minute; the light in the top bar turns green when it's ready.
4. Optional: double-click **`Get Auto models.command`** on a fast, unmetered connection to download the two extra models Auto mode uses (about 35 GB).

After setup everything works with Wi-Fi off. Read the **[User Guide](docs/USER_GUIDE.md)** for a tour.

## Documentation

| For everyone | For developers |
| --- | --- |
| [User Guide](docs/USER_GUIDE.md) | [Architecture](docs/ARCHITECTURE.md) |
| [FAQ](docs/FAQ.md) | [Security model](docs/SECURITY.md) |
| [Privacy](docs/PRIVACY.md) | [Design system](docs/DESIGN.md) |
| [Features](docs/FEATURES.md) | [Contributing](CONTRIBUTING.md) |
| [Roadmap](docs/ROADMAP.md) | [Changelog](CHANGELOG.md) |

---

## Models and Auto routing

Open the model chip in the top bar.

- **Auto** (the default) chooses per task:

  | Situation | Model it prefers |
  | --- | --- |
  | Pictures attached | one that can see |
  | High or Max effort | the strongest |
  | Subagents | a fast one |
  | Long conversations | the one with the most room |
  | Coding and tool-heavy work | a fast agentic one |
  | Short questions or Low effort | the fastest already loaded |

  A switching cost keeps it from swapping models for a small gain. You can edit the rules and model traits in Settings (`auto_routing`).
- **Memory fit check:** before loading anything, iClaude estimates what's needed:

  > weights + KV cache (counted per layer type) × 1.10 + 2 GB

  It compares that with the GPU limit (about 75% of RAM unless you raised it), the memory free right now, and other apps' model servers. **Green** fits, **amber** is tight (asks first), **red** won't fit (blocked, with advice).
- **Model pool:** iClaude's own servers run on ports 8081 and up. A model that's answering is never unloaded. Idle models unload after 10 minutes, or straight away under memory pressure. When busy models hold the memory, a task waits ("Waiting for memory…") instead of overloading your Mac.
- **Recommended models** (verified repos, exact sizes; a download only starts when you click): Qwen3.8-27B, Qwen3.6-35B-A3B, Qwen3.6-27B, Gemma 4 31B and 26B-A4B, gpt-oss-20b, Qwen3-Coder-Next. Each shows a "Comparable to" line with its sourced benchmark.

## Connectors, skills and rules

- **🧩 Connectors:** a catalog of verified MCP servers, each with a link to its official source. **Browse more** searches the official MCP Registry when you click (results are marked "community, unverified").
- **🔌 MCP:** everything you've added. New servers start switched off until you review their command or URL. Remote servers can sign in with OAuth (PKCE). Each tool can be set to Ask, Allow or Off. If a tool's description changes later, it's switched off until you look at it.
- **📚 Skills and rules:** create skills or import Claude `SKILL.md` folders. Rules are always followed: global rules, project rules, and `CLAUDE.md`, `AGENTS.md` and `.iclaude/rules.md` from the chat's folder.

## Continue from Claude, Improve iClaude, attachments

- **↪ From Claude:** paste a conversation or handoff (a ready-made handoff prompt is included), import claude.ai's data export, or pick a Claude Code session. No cookies, no scraping.
- **✨ Improve:** describe a change to iClaude. It's built on a git worktree branch and checked with tests, ruff and a headless start, then shown to you as an "Update ready" card.
  - Applying backs up your data and tags the last good version.
  - If the new version doesn't start, the launcher rolls back by itself.
  - Changes to security code need a second confirmation, and removing destructive-command guards is refused.
- **📎 Attachments:** paste, drag or attach (25 MB max; programs are refused). Text is extracted on your Mac. Large files are read in chunks so they don't flood the context.

## Security, in short

iClaude only listens on `127.0.0.1`. It checks the `Host` and `Origin` of every request and requires a random token made fresh at each launch, so other web pages and apps can't drive it.

| Protection | What it means |
| --- | --- |
| Keychain secrets | Stored via `security -i`, never in files or backups |
| Shell sandbox | Shell commands can only write inside the chat's folder |
| Destructive actions | Always ask, whatever the permission mode |
| Remote tool results | Marked as untrusted for the model |
| Tool pinning | Blocks tool "rug pulls": a tool that changes is switched off until you review it |
| Self-updates | Can't weaken the destructive-action prompts |

Full details: [docs/SECURITY.md](docs/SECURITY.md).

## Your data

Everything you create lives outside the app folder, in **`~/Library/Application Support/iClaude/`**:

| Path | What's in it |
| --- | --- |
| `config.json` | Settings, including MCP servers. Secrets are stored as `keychain:` references only. |
| `chats.db` | Chats and token statistics (SQLite) |
| `memory/`, `rules/`, `skills/` | Your memory, rules and skills |
| `backups/` | Copies made automatically; the newest 20 are kept |
| `logs/` | Including `launcher.log` and `model-server.log` |
| `workspaces/`, `imports/`, `self-updates/`, `evals/` | Chat working folders, imported transcripts, self-update branches and eval reports |

Models stay in the normal Hugging Face cache, `~/.cache/huggingface/hub`. Set `ICLAUDE_HOME` to move the data folder.

## Configuration

Open **⚙ Settings**, or edit `config.json` directly:

| Key | What it controls |
| --- | --- |
| `model` | The default model server, and its `swap_port` |
| `default_model` | `"auto"` or a model id |
| `default_effort` | The starting effort level |
| `auto_routing` | Rules, traits and the switch penalty for Auto mode |
| `idle_unload_minutes` | How long an idle model stays loaded |
| `mcpServers` | Your MCP servers, in the same format as other apps |
| `default_permission_mode` | `ask`, `auto` or `readonly` |
| `agent` | Step limits, compaction and sandbox settings |
| `port` | The UI port (default 8770) |

## Development

```bash
uv sync --extra desktop                                  # install into .venv
uv run pytest -q                                         # 180+ tests, no GPU needed (fake models)
uv run ruff check . && uv run ruff format --check .      # lint and format
uv run iclaude --no-window --no-model --port 8771        # headless, for poking the API
```

See [CONTRIBUTING.md](CONTRIBUTING.md) for the workflow and commit style.

### Evals

`uv run iclaude-eval --name <label>` runs 20 agentic tasks (files, coding, search, shell, analysis, safety and multi-step) against the model server in your config, and writes a Markdown and JSON report to the data folder.

| Date | Model | Score | Notes |
| --- | --- | --- | --- |
| 2026-12-01 | Qwen3.8-27B 4-bit (thinking off) | **20/20** | 8–93 s per task; 2 tasks recovered from tool errors on their own |

### Troubleshooting

| Symptom | Fix |
| --- | --- |
| **"Port in use"** or the app won't start | Another program holds port 8770. iClaude shows which; change `port` in `config.json`. Pattern Tutor uses 8765 and 8080, which is fine. |
| **It opens in a browser tab, not its own window** | An older iClaude was still running. Clicking the Dock icon now restarts it with a window; if not, run `Set up iClaude.command` again. |
| **The model won't load** | Open the model picker: a red badge says why. Check `logs/model-server.log`. |
| **Anything else at launch** | Read `~/Library/Application Support/iClaude/logs/launcher.log`. |

### Project layout

| Path | What it is |
| --- | --- |
| `src/iclaude/app.py` | Launcher: server, window, single instance, token |
| `src/iclaude/server.py` | FastAPI API and request guard |
| `src/iclaude/runtime.py` | Wires everything together |
| `src/iclaude/agent/` | Agent loop, tool-call guard, context and summaries, effort |
| `src/iclaude/providers/` | Model interface (OpenAI-compatible, plus a fake for tests) |
| `src/iclaude/router.py`, `pool.py`, `models.py`, `hardware.py`, `model_manager.py` | Auto routing, model pool, discovery and fit check, server lifecycle |
| `src/iclaude/sharing.py` | Detects other apps' model servers |
| `src/iclaude/mcp_client.py`, `mcp_auth.py`, `mcp_secrets.py`, `mcp_import.py`, `connectors.py` | MCP |
| `src/iclaude/secrets_store.py` | macOS Keychain |
| `src/iclaude/tools/`, `permissions.py` | Built-in tools and permission modes |
| `src/iclaude/skills.py`, `rules.py`, `bridge.py`, `selfupdate.py`, `attachments.py` | Skills, rules, Continue from Claude, Improve iClaude, attachments |
| `src/iclaude/evals.py` | The 20-task eval |
| `web/` | The UI: plain HTML, CSS and JS; libraries vendored in `web/vendor/` |
| `assets/` | Logo, connector catalog, model comparisons |
| `launcher/` | `make_app.sh` (builds `iClaude.app`) and `rollback.sh` |
| `skills/` | Bundled skills |
| `tests/` | pytest suite with fake models and fake servers |

## License and names

Copyright © 2026 Hemal. All rights reserved (see [LICENSE](LICENSE)). The repository is private; if it's ever open-sourced, the license can be switched to MIT. Third-party code is listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

"Claude" is a trademark of Anthropic, PBC. iClaude is an independent personal project and is not affiliated with or endorsed by Anthropic. **Rename it before making the repository public or selling it** (see [docs/ROADMAP.md](docs/ROADMAP.md)).
