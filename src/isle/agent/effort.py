"""Effort levels: how hard the agent works on a chat (Low, Medium, High, Max)."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Effort:
    name: str
    thinking: bool | None  # reason before answering (Qwen-style enable_thinking); None = server default
    thinking_budget: int  # tokens of thinking per reply before it is asked to answer (0 = none)
    max_steps: int
    verify: bool  # one self-check pass before finishing
    subagents: int  # how many subagents one run may start


EFFORTS: dict[str, Effort] = {
    "low": Effort("low", thinking=False, thinking_budget=0, max_steps=15, verify=False, subagents=0),
    "medium": Effort("medium", thinking=True, thinking_budget=1024, max_steps=30, verify=False, subagents=1),
    "high": Effort("high", thinking=True, thinking_budget=4096, max_steps=50, verify=True, subagents=2),
    "max": Effort("max", thinking=True, thinking_budget=16384, max_steps=100, verify=True, subagents=4),
}

VERIFY_PROMPT = (
    "[Isle] Before you finish, check your work against the user's goal. If there are tests or a "
    "quick way to run what you built, do it now. Fix anything that is wrong. Then give your final "
    "answer with a short summary."
)

BUDGET_PROMPT = "[Isle] Thinking budget reached. Stop thinking and answer, or call a tool, now."


# No level chosen (evals, tests, older callers): keep the server's defaults and the configured limits.
UNSET = Effort("default", thinking=None, thinking_budget=0, max_steps=0, verify=False, subagents=99)


def get_effort(name: str | None) -> Effort:
    """The Effort for a name; no name gives the unset default, an unknown name gives "medium"."""
    if not name:
        return UNSET
    return EFFORTS.get(name.lower(), EFFORTS["medium"])
