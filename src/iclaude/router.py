"""Auto model routing: pick the model for each task (not each token) from what's installed and fits.

Rules come first, in order, and are cheap and predictable:
  pictures attached    -> a model that can see (else the text found in them is used)
  High or Max effort   -> the strongest model that fits
  subagent             -> a fast model
  long conversation    -> the model with the largest context
  tool-heavy / coding  -> a fast agentic model
  short or Low effort  -> the fastest model already in memory
  otherwise            -> a balance of strength and speed
A model that isn't loaded pays a switching penalty, so iClaude doesn't swap for a small gain.
Everything here can be changed in Settings under "auto_routing".
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

# What we know about the recommended models (1-5 scales). Unknown models get average values.
DEFAULT_TRAITS: dict[str, dict[str, Any]] = {
    "mlx-community/Qwen3.8-27B-4bit": {
        "strength": 5,
        "speed": 2,
        "agentic": True,
        "vision": False,
        "context": 262144,
    },
    "mlx-community/Qwen3.6-27B-4bit": {
        "strength": 4,
        "speed": 2,
        "agentic": True,
        "vision": False,
        "context": 262144,
    },
    "mlx-community/Qwen3.6-35B-A3B-4bit": {
        "strength": 4,
        "speed": 5,
        "agentic": True,
        "vision": False,
        "context": 262144,
    },
    "mlx-community/gemma-4-31b-it-4bit": {
        "strength": 4,
        "speed": 2,
        "agentic": False,
        "vision": True,
        "context": 262144,
    },
    "mlx-community/gemma-4-26b-a4b-it-4bit": {
        "strength": 3,
        "speed": 5,
        "agentic": False,
        "vision": True,
        "context": 262144,
    },
    "mlx-community/gpt-oss-20b-MXFP4-Q8": {
        "strength": 3,
        "speed": 5,
        "agentic": True,
        "vision": False,
        "context": 131072,
    },
    "mlx-community/Qwen3-Coder-Next-4bit": {
        "strength": 5,
        "speed": 4,
        "agentic": True,
        "vision": False,
        "context": 262144,
    },
}
UNKNOWN_TRAITS = {"strength": 2, "speed": 3, "agentic": False, "vision": False, "context": 32768}

DEFAULT_RULES: list[dict[str, str]] = [
    {"if": "images", "prefer": "vision", "label": "pictures attached"},
    {"if": "effort_high", "prefer": "strongest", "label": "high effort"},
    {"if": "subagent", "prefer": "fast", "label": "subagent"},
    {"if": "long_context", "prefer": "largest_context", "label": "long conversation"},
    {"if": "tool_heavy", "prefer": "agentic_fast", "label": "tool-heavy task"},
    {"if": "short_or_low", "prefer": "fastest_loaded", "label": "short request"},
]

DEFAULT_CONFIG: dict[str, Any] = {
    "switch_penalty": 1.5,  # how much better a model must be to be worth loading
    "long_context_tokens": 24000,
    "rules": DEFAULT_RULES,
    "default": "balanced",
    "traits": {},  # your overrides, by model id
}

TOOL_WORDS = re.compile(
    r"\b(code|coding|file|files|fix|bug|test|tests|build|run|refactor|implement|script|function|repo|install|"
    r"debug|deploy|compile|lint|commit|class|module|api|endpoint|parse|csv|json|folder|edit|rename|migrate)\b",
    re.I,
)


@dataclass
class Candidate:
    id: str
    loaded: bool
    fit: str  # green / amber / loaded (red ones are never candidates)
    traits: dict[str, Any] = field(default_factory=dict)


@dataclass
class Task:
    text: str = ""
    effort: str = ""
    images: bool = False
    subagent: bool = False
    tokens: int = 0  # conversation size so far
    recent_tools: int = 0  # tool calls in the last few turns


@dataclass
class Route:
    model: str
    reason: str
    rule: str
    vision: bool = False


def traits_for(model_id: str, overrides: dict[str, Any], vision_ok: bool) -> dict[str, Any]:
    t = {**UNKNOWN_TRAITS, **DEFAULT_TRAITS.get(model_id, {}), **(overrides.get(model_id) or {})}
    t["vision"] = bool(t.get("vision")) and vision_ok
    return t


def features(task: Task, cfg: dict[str, Any]) -> dict[str, bool]:
    tool_heavy = bool(TOOL_WORDS.search(task.text)) or task.recent_tools >= 2
    return {
        "images": task.images,
        "effort_high": task.effort in ("high", "max"),
        "subagent": task.subagent,
        "long_context": task.tokens >= int(cfg.get("long_context_tokens", 24000)),
        "tool_heavy": tool_heavy,
        "short_or_low": task.effort == "low" or (len(task.text) < 160 and not tool_heavy),
    }


def _score(prefer: str, c: Candidate) -> float:
    t = c.traits
    s, v = float(t["strength"]), float(t["speed"])
    if prefer == "vision":
        return (100 if t["vision"] else 0) + s
    if prefer == "strongest":
        return s * 2 + v * 0.2
    if prefer == "fast":
        return v * 2 + s * 0.3
    if prefer == "largest_context":
        return t["context"] / 16384 + s * 0.2
    if prefer == "agentic_fast":
        return (3 if t["agentic"] else 0) + v * 1.5 + s * 2  # many steps: speed and quality both count
    if prefer == "fastest_loaded":
        return v + (5 if c.loaded else 0)
    return s + v  # balanced


def route(task: Task, candidates: list[Candidate], config: dict[str, Any] | None = None) -> Route | None:
    cfg = {**DEFAULT_CONFIG, **(config or {})}
    usable = [c for c in candidates if c.fit != "red"]
    if not usable:
        return None
    feats = features(task, cfg)
    rule = next((r for r in cfg["rules"] if feats.get(r["if"])), None)
    prefer = rule["prefer"] if rule else cfg["default"]
    label = rule.get("label", rule["if"]) if rule else "general task"
    penalty = float(cfg["switch_penalty"])

    def total(c: Candidate) -> float:
        sc = _score(prefer, c)
        if not c.loaded:
            sc -= penalty  # loading costs time and memory: only worth it for a clear gain
        if c.fit == "amber":
            sc -= 1.0
        return sc

    best = max(usable, key=lambda c: (total(c), c.loaded, c.traits["strength"]))
    reason = label
    if task.images and not best.traits["vision"]:
        reason = "no model that can see is available; using the text found in the pictures"
    return Route(
        best.id, reason, rule["if"] if rule else "default", vision=bool(best.traits["vision"] and task.images)
    )
