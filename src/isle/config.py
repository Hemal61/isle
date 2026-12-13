"""Settings and where Isle keeps your data.

Your data never lives inside the app folder. By default it goes in
``~/Library/Application Support/Isle`` (macOS), so updating or deleting the
app cannot lose chats, memory or skills. Set ``ISLE_HOME`` to move it.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any, Literal

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, model_validator

PermissionMode = Literal["ask", "auto", "readonly"]


def default_home() -> Path:
    env = os.environ.get("ISLE_HOME")
    if env:
        return Path(env).expanduser()
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Isle"
    return Path.home() / ".local" / "share" / "isle"


class ModelConfig(BaseModel):
    """How to reach (and optionally run) the model.

    Any OpenAI-compatible server works: MLX, Ollama (``http://127.0.0.1:11434/v1``)
    or LM Studio (``http://127.0.0.1:1234/v1``). ``manage`` decides whether Isle
    starts and stops the server itself.
    """

    name: str = "mlx-qwen"
    provider: Literal["openai"] = "openai"
    base_url: str = "http://127.0.0.1:8080/v1"
    model: str = "mlx-community/Qwen3.8-27B-4bit"
    api_key: str = "local"
    manage: bool = True
    command: list[str] = Field(
        default_factory=lambda: [
            "~/.local/bin/mlx_lm.server",
            "--model",
            "mlx-community/Qwen3.8-27B-4bit",
            "--host",
            "127.0.0.1",
            "--port",
            "8080",
        ]
    )
    context_window: int = 32768
    max_output_tokens: int = 4096
    temperature: float = 0.6
    startup_timeout_s: int = 600
    extra_body: dict[str, Any] = Field(default_factory=dict)
    # Swapping models: Isle runs its own mlx_lm.server on this port, never on another app's.
    swap_port: int = 8081
    server_bin: str = "~/.local/bin/mlx_lm.server"
    thinking_switch: bool = True  # send chat_template_kwargs.enable_thinking per request (Qwen, etc.)
    vision: bool = False  # the server can take pictures (OpenAI image_url parts)
    # Speculative decoding: when the model has a downloaded draft model (models.DRAFTERS) and
    # mlx-vlm is installed, the servers Isle starts use it (about 2x faster, same answers).
    speculative: bool = True
    draft_model: str = ""  # set by Isle on the server it starts; shown in the status


class AgentConfig(BaseModel):
    max_steps: int = 40
    max_consecutive_errors: int = 4
    loop_repeat_limit: int = 3
    compact_at: float = 0.75  # compact when context is this full
    keep_recent_messages: int = 8
    shell_timeout_s: int = 120
    sandbox: bool = True  # macOS sandbox-exec: commands may only write inside the working folder
    subagent_max_steps: int = 15
    # Read-only tool calls from one reply (read_file, search_files, read-only MCP tools) run side
    # by side, up to this many at once. 1 runs every call one after another.
    parallel_read_tools: int = Field(default=4, ge=1, le=16)


class LearningConfig(BaseModel):
    """The learning loop: after real work, propose memory and skills for you to approve."""

    auto: bool = True  # review a chat on its own after a task with enough tool calls
    min_tool_calls: int = Field(default=4, ge=1)


class UpdatesConfig(BaseModel):
    sources: list[str] = Field(
        default_factory=lambda: [
            "https://docs.anthropic.com/en/release-notes/claude-apps",
            "https://docs.anthropic.com/en/release-notes/api",
            "https://raw.githubusercontent.com/anthropics/claude-code/main/CHANGELOG.md",
        ]
    )


MCPTransport = Literal["stdio", "http", "streamable-http", "sse"]
ToolPolicy = Literal["ask", "allow", "off"]


class MCPServerConfig(BaseModel):
    """One MCP server, in the same shape other AI apps use.

    Local (runs on this Mac):  {"command": "uvx", "args": [...], "env": {...}, "cwd": "..."}
    Remote (uses the internet): {"url": "https://...", "headers": {...}}, optionally with
    "type": "http" / "streamable-http" / "sse".
    """

    model_config = ConfigDict(extra="ignore")

    type: MCPTransport | None = None
    command: str = ""
    args: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)
    cwd: str | None = None
    url: str = ""
    headers: dict[str, str] = Field(default_factory=dict)
    enabled: bool = True
    # Isle's own safety fields (not part of the shared format):
    approved: bool = False  # you reviewed the command / URL and turned it on at least once
    pins: dict[str, str] | None = None  # tool name -> fingerprint, saved when first approved
    tool_policy: dict[str, ToolPolicy] = Field(default_factory=dict)  # per-tool: ask / allow / off

    @model_validator(mode="before")
    @classmethod
    def _other_apps_spellings(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        d = dict(data)
        if not d.get("url"):  # Windsurf and some docs say serverUrl / httpUrl
            for k in ("serverUrl", "httpUrl"):
                if d.get(k):
                    d["url"] = d[k]
                    if k == "httpUrl" and not d.get("type"):
                        d["type"] = "http"
                    break
        if "disabled" in d and "enabled" not in d:  # Cline / Windsurf style
            d["enabled"] = not bool(d["disabled"])
        if d.get("type") not in (None, "stdio", "http", "streamable-http", "sse"):
            d["type"] = None  # unknown types: decide from command / url
        for k in ("env", "headers"):
            if isinstance(d.get(k), dict):
                d[k] = {str(a): "" if b is None else str(b) for a, b in d[k].items()}
        if isinstance(d.get("args"), list):
            d["args"] = [str(a) for a in d["args"]]
        return d

    @model_validator(mode="after")
    def _needs_command_or_url(self) -> MCPServerConfig:
        if not self.command and not self.url:
            raise ValueError("an MCP server needs a 'command' (local) or a 'url' (remote)")
        return self

    @property
    def remote(self) -> bool:
        return bool(self.url) and self.type != "stdio"

    @property
    def transport(self) -> Literal["stdio", "http", "sse"]:
        """stdio for local servers; for remote ones the type, or a guess from the URL."""
        if not self.remote:
            return "stdio"
        if self.type == "sse":
            return "sse"
        if self.type in ("http", "streamable-http"):
            return "http"
        return "sse" if self.url.rstrip("/").endswith("/sse") else "http"

    def to_standard(self) -> dict[str, Any]:
        """The entry as other apps write it (no empty fields)."""
        out: dict[str, Any] = {}
        if self.remote:
            if self.type:
                out["type"] = self.type
            out["url"] = self.url
            if self.headers:
                out["headers"] = dict(self.headers)
        else:
            out["command"] = self.command
            if self.args:
                out["args"] = list(self.args)
            if self.env:
                out["env"] = dict(self.env)
            if self.cwd:
                out["cwd"] = self.cwd
        out["enabled"] = self.enabled
        return out

    def connection_key(self) -> dict[str, Any]:
        """The fields that need a reconnect when they change (not policies or pins)."""
        return self.model_dump(exclude={"approved", "pins", "tool_policy"})


class Settings(BaseModel):
    host: str = "127.0.0.1"
    port: int = 8770
    model: ModelConfig = Field(default_factory=ModelConfig)
    models: list[ModelConfig] = Field(default_factory=list)  # extra saved providers to switch between
    agent: AgentConfig = Field(default_factory=AgentConfig)
    default_permission_mode: PermissionMode = "ask"
    default_model: str = ""  # model id for new chats ("" or "auto" = Auto: picked per task)
    default_context: int = 0  # context for new chats (0 = the model's context_window)
    default_effort: str = "medium"
    disabled_skills: list[str] = Field(default_factory=list)
    auto_routing: dict[str, Any] = Field(default_factory=dict)  # overrides for router.DEFAULT_CONFIG
    idle_unload_minutes: float = 10  # unload Isle's own idle models after this long
    sharing_choices: dict[str, str] = Field(default_factory=dict)  # "Remember for this app" answers
    # Saved as "mcpServers", the key other AI apps use. The old "mcp_servers" key is still read.
    mcp_servers: dict[str, MCPServerConfig] = Field(
        default_factory=dict,
        validation_alias=AliasChoices("mcpServers", "mcp_servers"),
        serialization_alias="mcpServers",
    )
    updates: UpdatesConfig = Field(default_factory=UpdatesConfig)
    learning: LearningConfig = Field(default_factory=LearningConfig)
    backup_keep: int = 20
    open_window: bool = True

    model_config = ConfigDict(populate_by_name=True)

    @model_validator(mode="before")
    @classmethod
    def _migrate_mcp_key(cls, data: Any) -> Any:
        """Merge the old ``mcp_servers`` key into ``mcpServers`` (new key wins on a clash)."""
        if isinstance(data, dict) and "mcp_servers" in data and "mcpServers" in data:
            d = dict(data)
            old = d.pop("mcp_servers") or {}
            d["mcpServers"] = {**old, **(d["mcpServers"] or {})}
            return d
        return data


class Paths:
    """All the places Isle reads and writes, created on first use."""

    def __init__(self, home: Path | None = None) -> None:
        self.home = (home or default_home()).expanduser()
        self.config = self.home / "config.json"
        self.db = self.home / "chats.db"
        self.memory = self.home / "memory"
        self.skills = self.home / "skills"
        self.backups = self.home / "backups"
        self.workspaces = self.home / "workspaces"
        self.logs = self.home / "logs"
        self.evals = self.home / "evals"
        self.updates = self.home / "updates"
        self.rules = self.home / "rules"

    def ensure(self) -> None:
        for p in (
            self.home,
            self.memory,
            self.skills,
            self.backups,
            self.workspaces,
            self.logs,
            self.evals,
            self.updates,
        ):
            p.mkdir(parents=True, exist_ok=True)


def load_settings(paths: Paths) -> Settings:
    paths.ensure()
    if paths.config.exists():
        data = json.loads(paths.config.read_text())
        settings = Settings.model_validate(data)
    else:
        settings = Settings()
    save_settings(paths, settings)  # writes defaults for any new fields
    return settings


def save_settings(paths: Paths, settings: Settings) -> None:
    paths.ensure()
    tmp = paths.config.with_suffix(".tmp")
    tmp.write_text(json.dumps(settings.model_dump(by_alias=True), indent=2))
    tmp.replace(paths.config)
