"""A scripted model for tests: no GPU, no server, fully predictable."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from typing import Any

from .base import Completion, StreamEvent, TextDelta, ThinkingDelta, ToolCall, Usage

Script = Completion | Callable[[list[dict[str, Any]]], Completion]


def say(text: str) -> Completion:
    return Completion(text=text, finish_reason="stop")


def call(name: str, args: dict[str, Any] | str, text: str = "") -> Completion:
    raw = args if isinstance(args, str) else json.dumps(args)
    return Completion(
        text=text,
        tool_calls=[ToolCall(id=f"call_{name}_{abs(hash(raw)) % 10**6}", name=name, arguments=raw)],
        finish_reason="tool_calls",
    )


class FakeProvider:
    """Replays a list of completions in order. After the script ends it keeps saying "done"."""

    def __init__(self, script: list[Script] | None = None, context_window: int = 8192) -> None:
        self.script = list(script or [])
        self.name = "fake"
        self.context_window = context_window
        self.requests: list[list[dict[str, Any]]] = []
        self.extras: list[dict[str, Any]] = []

    async def stream(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        *,
        max_tokens: int | None = None,
        temperature: float | None = None,
        extra: dict[str, Any] | None = None,
    ) -> AsyncIterator[StreamEvent]:
        self.requests.append(messages)
        self.extras.append(dict(extra or {}))
        item: Script = self.script.pop(0) if self.script else say("done")
        comp = item(messages) if callable(item) else item
        for word in comp.thinking.split(" "):
            if word:
                yield ThinkingDelta(word + " ")
        for word in comp.text.split(" "):
            if word:
                yield TextDelta(word + " ")
        prompt = sum(len(str(m.get("content") or "")) for m in messages) // 4
        yield Completion(
            text=comp.text,
            thinking=comp.thinking,
            tool_calls=list(comp.tool_calls),
            finish_reason=comp.finish_reason,
            usage=comp.usage or Usage(prompt, len(comp.text) // 4),
        )
