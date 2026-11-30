"""Counting tokens and compacting old turns into a summary."""

from __future__ import annotations

import json
from typing import Any

MODEL_KEYS = {"role", "content", "tool_calls", "tool_call_id", "name"}


def to_model(msg: dict[str, Any]) -> dict[str, Any]:
    """Strip UI-only fields (diffs, thinking, timings) before sending to the model."""
    out = {k: v for k, v in msg.items() if k in MODEL_KEYS}
    if out.get("role") == "assistant" and not out.get("tool_calls"):
        out.pop("tool_calls", None)
    if out.get("role") == "assistant" and out.get("content") is None:
        out["content"] = ""
    return out


def rough_tokens(messages: list[dict[str, Any]]) -> int:
    """About 3.5 characters per token for English and code, plus a little per message."""
    chars = 0
    for m in messages:
        c = m.get("content")
        chars += len(c) if isinstance(c, str) else len(json.dumps(c or ""))
        if m.get("tool_calls"):
            chars += len(json.dumps(m["tool_calls"]))
        chars += 16
    return int(chars / 3.5)


class TokenCounter:
    """Rough estimate, corrected by the real prompt size the server reports after each reply."""

    def __init__(self) -> None:
        self.ratio = 1.0

    def estimate(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None) -> int:
        base = rough_tokens(messages) + (int(len(json.dumps(tools)) / 3.5) if tools else 0)
        return int(base * self.ratio)

    def calibrate(self, estimated_raw: int, actual: int) -> None:
        if estimated_raw > 200 and actual > 0:
            r = actual / estimated_raw
            self.ratio = max(0.5, min(2.5, 0.5 * self.ratio + 0.5 * r))


def split_point(messages: list[dict[str, Any]], start: int, keep_recent: int) -> int:
    """Index where the recent tail begins. Always lands on a real user message so tool
    calls never get separated from their results."""
    target = max(start, len(messages) - keep_recent)
    for i in range(target, start, -1):
        m = messages[i] if i < len(messages) else None
        if m and m.get("role") == "user" and not m.get("internal"):
            return i
    return start


def transcript(messages: list[dict[str, Any]], limit: int = 2000) -> str:
    lines = []
    for m in messages:
        role = m.get("role")
        if role == "tool":
            body = str(m.get("content", ""))
            lines.append(f"[tool result {m.get('name', '')}] {body[:limit]}")
        elif role == "assistant":
            if m.get("content"):
                lines.append(f"Assistant: {m['content'][:limit]}")
            for tc in m.get("tool_calls") or []:
                fn = tc.get("function", {})
                lines.append(f"[assistant called {fn.get('name')}] {str(fn.get('arguments'))[:400]}")
        else:
            lines.append(f"User: {str(m.get('content', ''))[:limit]}")
    return "\n".join(lines)


SUMMARY_PROMPT = """Summarize the conversation below so work can continue without it.
Keep: the user's goals and preferences, decisions made, files created or changed (with paths),
commands that worked or failed, open questions, and the current state of the plan.
Drop chit-chat and full file contents. Use short bullet points. At most 400 words.

{previous}
Conversation:
{transcript}
"""
