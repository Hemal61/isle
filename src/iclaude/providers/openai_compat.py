"""Provider for any OpenAI-compatible server: mlx_lm.server, Ollama, LM Studio, llama.cpp, vLLM.

Local models sometimes put their reasoning in ``<think>`` tags and their tool calls
in ``<tool_call>`` tags inside plain text instead of the structured fields. This
provider handles both, so the agent always gets clean text plus a list of calls.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx

from ..config import ModelConfig
from .base import Completion, StreamEvent, TextDelta, ThinkingDelta, ToolCall, Usage


class TagSplitter:
    """Splits streamed text into normal text, <think> text and <tool_call> bodies."""

    TAGS = ("think", "tool_call")

    def __init__(self) -> None:
        self.buf = ""
        self.mode = "text"
        self.tool_bodies: list[str] = []
        self._tool = ""

    def feed(self, chunk: str) -> list[tuple[str, str]]:
        self.buf += chunk
        out: list[tuple[str, str]] = []
        while self.buf:
            if self.mode == "text":
                opens = [(self.buf.find(f"<{t}>"), t) for t in self.TAGS]
                opens = [(i, t) for i, t in opens if i >= 0]
                if opens:
                    i, tag = min(opens)
                    if i:
                        out.append(("text", self.buf[:i]))
                    self.buf = self.buf[i + len(tag) + 2 :]
                    self.mode = tag
                    continue
                keep = self._partial_suffix(self.buf, [f"<{t}>" for t in self.TAGS])
                emit = self.buf[: len(self.buf) - keep]
                if emit:
                    out.append(("text", emit))
                self.buf = self.buf[len(self.buf) - keep :]
                break
            close = f"</{self.mode}>"
            i = self.buf.find(close)
            if i >= 0:
                self._emit_inner(self.buf[:i], out)
                self.buf = self.buf[i + len(close) :]
                if self.mode == "tool_call":
                    self.tool_bodies.append(self._tool)
                    self._tool = ""
                self.mode = "text"
                continue
            keep = self._partial_suffix(self.buf, [close])
            self._emit_inner(self.buf[: len(self.buf) - keep], out)
            self.buf = self.buf[len(self.buf) - keep :]
            break
        return out

    def _emit_inner(self, s: str, out: list[tuple[str, str]]) -> None:
        if not s:
            return
        if self.mode == "think":
            out.append(("thinking", s))
        else:
            self._tool += s

    def flush(self) -> list[tuple[str, str]]:
        out: list[tuple[str, str]] = []
        if self.mode == "text" and self.buf:
            out.append(("text", self.buf))
        elif self.mode == "think" and self.buf:
            out.append(("thinking", self.buf))
        elif self.mode == "tool_call":
            self._tool += self.buf
            if self._tool.strip():
                self.tool_bodies.append(self._tool)
        self.buf = ""
        return out

    @staticmethod
    def _partial_suffix(s: str, tokens: list[str]) -> int:
        best = 0
        for tok in tokens:
            for n in range(1, len(tok)):
                if s.endswith(tok[:n]):
                    best = max(best, n)
        return best


def parse_text_tool_call(body: str) -> ToolCall | None:
    """Turn a ``<tool_call>`` body like ``{"name": .., "arguments": {..}}`` into a ToolCall."""
    body = body.strip()
    name = ""
    args: Any = {}
    try:
        data = json.loads(body)
        name = str(data.get("name", ""))
        args = data.get("arguments", data.get("parameters", {}))
    except (json.JSONDecodeError, AttributeError):
        # Leave repair to the guard: pass the raw body through as arguments.
        import re

        m = re.search(r'"name"\s*:\s*"([^"]+)"', body)
        if not m:
            return None
        name = m.group(1)
        am = re.search(r'"arguments"\s*:\s*(\{.*\})', body, re.S)
        args = am.group(1) if am else "{}"
    raw = args if isinstance(args, str) else json.dumps(args)
    return ToolCall(id="call_" + uuid.uuid4().hex[:10], name=name, arguments=raw)


class OpenAICompatProvider:
    def __init__(self, cfg: ModelConfig, client: httpx.AsyncClient | None = None) -> None:
        self.cfg = cfg
        self.name = cfg.name
        self.context_window = cfg.context_window
        self._client = client

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=httpx.Timeout(600, connect=10))
        return self._client

    async def stream(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        *,
        max_tokens: int | None = None,
        temperature: float | None = None,
        extra: dict[str, Any] | None = None,
    ) -> AsyncIterator[StreamEvent]:
        body: dict[str, Any] = {
            "model": self.cfg.model,
            "messages": messages,
            "stream": True,
            "max_tokens": max_tokens or self.cfg.max_output_tokens,
            "temperature": self.cfg.temperature if temperature is None else temperature,
            "stream_options": {"include_usage": True},
            **self.cfg.extra_body,
        }
        if extra:
            if "chat_template_kwargs" in extra and not self.cfg.thinking_switch:
                extra = {k: v for k, v in extra.items() if k != "chat_template_kwargs"}
            body.update(extra)
        if tools:
            body["tools"] = tools
            body["tool_choice"] = "auto"
        url = self.cfg.base_url.rstrip("/") + "/chat/completions"
        headers = {"Authorization": f"Bearer {self.cfg.api_key}"}

        splitter = TagSplitter()
        text, thinking = [], []
        calls: dict[int, dict[str, str]] = {}
        finish = "stop"
        usage: Usage | None = None

        def route(parts: list[tuple[str, str]]) -> list[StreamEvent]:
            evs: list[StreamEvent] = []
            for kind, s in parts:
                if kind == "text":
                    text.append(s)
                    evs.append(TextDelta(s))
                else:
                    thinking.append(s)
                    evs.append(ThinkingDelta(s))
            return evs

        async with self._http().stream("POST", url, json=body, headers=headers) as resp:
            if resp.status_code >= 400:
                detail = (await resp.aread()).decode(errors="replace")[:500]
                raise RuntimeError(f"Model server error {resp.status_code}: {detail}")
            async for line in resp.aiter_lines():
                if not line.startswith("data:"):
                    continue
                payload = line[5:].strip()
                if payload == "[DONE]":
                    break
                try:
                    chunk = json.loads(payload)
                except json.JSONDecodeError:
                    continue
                if chunk.get("usage"):
                    u = chunk["usage"]
                    usage = Usage(u.get("prompt_tokens", 0), u.get("completion_tokens", 0))
                for choice in chunk.get("choices") or []:
                    delta = choice.get("delta") or {}
                    reasoning = delta.get("reasoning_content") or delta.get("reasoning")
                    if reasoning:
                        thinking.append(reasoning)
                        yield ThinkingDelta(reasoning)
                    if delta.get("content"):
                        for ev in route(splitter.feed(delta["content"])):
                            yield ev
                    for tc in delta.get("tool_calls") or []:
                        slot = calls.setdefault(
                            tc.get("index", len(calls)), {"id": "", "name": "", "args": ""}
                        )
                        if tc.get("id"):
                            slot["id"] = tc["id"]
                        fn = tc.get("function") or {}
                        if fn.get("name"):
                            slot["name"] += fn["name"]
                        if fn.get("arguments"):
                            a = fn["arguments"]
                            slot["args"] += a if isinstance(a, str) else json.dumps(a)
                    if choice.get("finish_reason"):
                        finish = choice["finish_reason"]
        for ev in route(splitter.flush()):
            yield ev

        tool_calls = [
            ToolCall(
                id=c["id"] or "call_" + uuid.uuid4().hex[:10], name=c["name"], arguments=c["args"] or "{}"
            )
            for _, c in sorted(calls.items())
        ]
        for b in splitter.tool_bodies:
            parsed = parse_text_tool_call(b)
            if parsed:
                tool_calls.append(parsed)
        if tool_calls:
            finish = "tool_calls"
        yield Completion(
            text="".join(text).strip(),
            thinking="".join(thinking).strip(),
            tool_calls=tool_calls,
            finish_reason=finish,
            usage=usage,
        )

    async def ping(self) -> bool:
        try:
            r = await self._http().get(self.cfg.base_url.rstrip("/") + "/models", timeout=3)
            return r.status_code < 500
        except httpx.HTTPError:
            return False
