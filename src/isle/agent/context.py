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


IMAGE_TOKENS = 800  # rough cost of one picture for a vision model


def content_text(content: Any) -> str:
    """The text of a message's content (pictures are not counted as text)."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            str(c.get("text", "")) for c in content if isinstance(c, dict) and c.get("type") == "text"
        )
    return json.dumps(content or "")


def rough_tokens(messages: list[dict[str, Any]]) -> int:
    """About 3.5 characters per token for English and code, plus a little per message."""
    chars = 0
    for m in messages:
        c = m.get("content")
        chars += len(content_text(c))
        if isinstance(c, list):
            chars += int(3.5 * IMAGE_TOKENS) * sum(
                1 for x in c if isinstance(x, dict) and x.get("type") == "image_url"
            )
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
    # One long task started by a single request has no later user message: cut at the start of
    # an assistant step instead (its tool calls and their results stay together after the cut).
    for i in range(target, start, -1):
        m = messages[i] if i < len(messages) else None
        if m and m.get("role") == "assistant" and not m.get("ui_only"):
            return i
    return start


def transcript(messages: list[dict[str, Any]], limit: int = 2000) -> str:
    """A newline-joined transcript of the messages, with each body truncated to ``limit`` characters."""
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
            lines.append(f"User: {content_text(m.get('content', ''))[:limit]}")
    return "\n".join(lines)


SUMMARY_PROMPT = """You keep a running summary of a long task so the work can continue without
the old messages. {merge}

Write the summary with exactly these headings, short bullet points under each, at most 450 words:

## Goal
(the user's goal and preferences, in their words where possible)
## Decisions
## Current plan
(what is done, what is next; keep todo items)
## Files touched
(paths, and what changed)
## Open questions
## Key facts
(commands that worked or failed, values, names; anything needed to finish)
## Durable facts
(only facts worth remembering in FUTURE chats about this project, such as conventions, paths or
preferences; write "none" if there are none)

Drop chit-chat and full file contents.
{previous}
New conversation since then:
{transcript}
"""

SUMMARY_HEADINGS = ("Goal", "Decisions", "Current plan", "Files touched", "Open questions", "Key facts")


def durable_facts(summary: str) -> list[str]:
    """Bullet points under '## Durable facts' (empty if 'none')."""
    out: list[str] = []
    inside = False
    for line in summary.splitlines():
        if line.startswith("## "):
            inside = line[3:].strip().lower().startswith("durable facts")
            continue
        if inside:
            t = line.strip().lstrip("-*• ").strip()
            if t and t.lower().rstrip(".") not in ("none", "n/a"):
                out.append(t)
    return out[:10]


def without_durable(summary: str) -> str:
    """The summary the model keeps seeing: durable facts go to memory instead."""
    lines, skip = [], False
    for line in summary.splitlines():
        if line.startswith("## "):
            skip = line[3:].strip().lower().startswith("durable facts")
        if not skip:
            lines.append(line)
    return "\n".join(lines).strip()


def _norm(t: str) -> str:
    import re

    return re.sub(r"[^a-z0-9]+", " ", t.lower()).strip()


def new_facts(facts: list[str], memory_text: str) -> list[str]:
    """Facts not already in memory (ignoring case, punctuation and dates)."""
    have = {
        _norm(line.split(")", 1)[-1] if line.lstrip("- ").startswith("(") else line)
        for line in memory_text.splitlines()
        if line.strip()
    }
    out, seen = [], set()
    for f in facts:
        n = _norm(f)
        if n and n not in have and n not in seen:
            out.append(f)
            seen.add(n)
    return out
