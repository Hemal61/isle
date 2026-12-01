"""Settings and where iClaude keeps your data.

Your data never lives inside the app folder. By default it goes in
``~/Library/Application Support/iClaude`` (macOS), so updating or deleting the
app cannot lose chats, memory or skills. Set ``ICLAUDE_HOME`` to move it.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

PermissionMode = Literal["ask", "auto", "readonly"]


def default_home() -> Path:
    env = os.environ.get("ICLAUDE_HOME")
    if env:
        return Path(env).expanduser()
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "iClaude"
    return Path.home() / ".local" / "share" / "iclaude"


class ModelConfig(BaseModel):
    """How to reach (and optionally run) the model.

    Any OpenAI-compatible server works: MLX, Ollama (``http://127.0.0.1:11434/v1``)
    or LM Studio (``http://127.0.0.1:1234/v1``). ``manage`` decides whether iClaude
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


class AgentConfig(BaseModel):
    max_steps: int = 40
    max_consecutive_errors: int = 4
    loop_repeat_limit: int = 3
    compact_at: float = 0.75  # compact when context is this full
    keep_recent_messages: int = 8
    shell_timeout_s: int = 120
    sandbox: bool = True  # macOS sandbox-exec: commands may only write inside the working folder
    subagent_max_steps: int = 15


class UpdatesConfig(BaseModel):
    sources: list[str] = Field(
        default_factory=lambda: [
            "https://docs.anthropic.com/en/release-notes/claude-apps",
            "https://docs.anthropic.com/en/release-notes/api",
            "https://raw.githubusercontent.com/anthropics/claude-code/main/CHANGELOG.md",
        ]
    )


class MCPServerConfig(BaseModel):
    command: str
    args: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)
    enabled: bool = True


class Settings(BaseModel):
    host: str = "127.0.0.1"
    port: int = 8770
    model: ModelConfig = Field(default_factory=ModelConfig)
    models: list[ModelConfig] = Field(default_factory=list)  # extra saved providers to switch between
    agent: AgentConfig = Field(default_factory=AgentConfig)
    default_permission_mode: PermissionMode = "ask"
    mcp_servers: dict[str, MCPServerConfig] = Field(default_factory=dict)
    updates: UpdatesConfig = Field(default_factory=UpdatesConfig)
    backup_keep: int = 20
    open_window: bool = True


class Paths:
    """All the places iClaude reads and writes, created on first use."""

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
    tmp.write_text(json.dumps(settings.model_dump(), indent=2))
    tmp.replace(paths.config)
