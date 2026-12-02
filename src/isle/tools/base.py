"""What a tool is, and what it gets to work with."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

# read: looks only. write: changes files in the working folder. exec: runs code.
# Destructive is decided per call (see permissions.classify).
Kind = Literal["read", "write", "exec", "meta"]


@dataclass
class ToolResult:
    output: str
    is_error: bool = False
    diff: str | None = None
    data: dict[str, Any] | None = None  # extra structured info for the UI (todos, etc.)


@dataclass
class ToolContext:
    workdir: Path
    chat_id: str = ""
    project_id: str | None = None
    timeout_s: int = 120
    sandbox: bool = True
    # Filled by the agent so tools like `subagent` and `remember` can reach shared services.
    services: dict[str, Any] = field(default_factory=dict)

    def resolve(self, path: str) -> Path:
        p = Path(path).expanduser()
        if not p.is_absolute():
            p = self.workdir / p
        return p.resolve()

    def inside(self, p: Path) -> bool:
        try:
            p.resolve().relative_to(self.workdir.resolve())
            return True
        except ValueError:
            return False


Runner = Callable[[dict[str, Any], ToolContext], Awaitable[ToolResult]]


@dataclass
class Tool:
    name: str
    description: str
    parameters: dict[str, Any]  # JSON schema (type: object)
    kind: Kind
    run: Runner
    remote: bool = False  # talks to a server on the internet (remote MCP)
    destructive: bool = False  # always ask, whatever the mode (e.g. MCP destructiveHint)
    # Per-tool setting for MCP tools: "ask" always asks, "allow" skips asking (destructive
    # calls still ask), "default" follows the chat's permission mode.
    policy: Literal["default", "ask", "allow"] = "default"

    def schema(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


def obj(properties: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": required or [],
        "additionalProperties": False,
    }
