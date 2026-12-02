"""The one interface every model sits behind.

The agent only ever calls ``Provider.stream``. Swapping MLX for Ollama, LM Studio
or a bigger model means writing (or configuring) another Provider, nothing else.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: str  # raw JSON text exactly as the model wrote it


@dataclass
class TextDelta:
    text: str


@dataclass
class ThinkingDelta:
    text: str


@dataclass
class Usage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    reasoning_tokens: int = 0


@dataclass
class Completion:
    """The final event of every stream."""

    text: str = ""
    thinking: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    finish_reason: str = "stop"
    usage: Usage | None = None


StreamEvent = TextDelta | ThinkingDelta | Completion


class Provider(Protocol):
    name: str
    context_window: int

    def stream(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        *,
        max_tokens: int | None = None,
        temperature: float | None = None,
        extra: dict[str, Any] | None = None,
    ) -> AsyncIterator[StreamEvent]: ...


async def complete(provider: Provider, messages: list[dict[str, Any]], **kw: Any) -> Completion:
    """Run a stream to the end and return only the final Completion."""
    final = Completion()
    async for ev in provider.stream(messages, **kw):
        if isinstance(ev, Completion):
            final = ev
    return final
