"""Long tasks keep going through several context compactions without losing the goal."""

from __future__ import annotations

import re
from typing import Any

from iclaude.agent import Agent, AgentServices, Conversation
from iclaude.agent.context import durable_facts, new_facts, without_durable
from iclaude.config import AgentConfig, Paths
from iclaude.providers.base import Completion, Usage
from iclaude.providers.fake import call, say
from iclaude.storage import Memory
from iclaude.tools import BUILTIN_TOOLS

GOAL = "Build the GOAL-7Q report with 12 sections"


class LongTaskModel:
    """Writes 12 big files one by one, then finishes. Answers summary requests like a real model,
    merging the previous summary (so the goal must survive every round)."""

    name = "fake-long"
    context_window = 2400

    def __init__(self) -> None:
        self.step = 0
        self.summaries = 0
        self.requests: list[list[dict[str, Any]]] = []

    async def stream(self, messages, tools=None, *, max_tokens=None, temperature=None, extra=None):
        self.requests.append(messages)
        if messages[0]["content"].startswith("You write concise"):
            self.summaries += 1
            prompt = messages[1]["content"]
            goal = re.search(r"GOAL-7Q[^\n]*", prompt)
            done = sorted(set(re.findall(r"section_(\d+)\.md", prompt)), key=int)
            comp = say(
                f"## Goal\n- {goal.group(0) if goal else 'UNKNOWN'}\n## Decisions\n- one file per section\n"
                f"## Current plan\n- written so far include: {', '.join(done)}\n"
                "## Files touched\n- section files\n"
                "## Open questions\n- none\n## Key facts\n- files go in the working folder\n"
                "## Durable facts\n- Reports use one Markdown file per section\n"
            )
        elif self.step < 12:
            self.step += 1
            comp = call("write_file", {"path": f"section_{self.step}.md", "content": "lorem ipsum " * 60})
        else:
            comp = say("Finished: all 12 sections of the GOAL-7Q report are written.")
        yield Completion(
            text=comp.text, tool_calls=comp.tool_calls, finish_reason=comp.finish_reason, usage=Usage(0, 0)
        )


async def test_long_task_survives_three_compactions_with_goal_intact(workdir, paths: Paths) -> None:
    events: list[dict[str, Any]] = []

    async def emit(ev: dict[str, Any]) -> None:
        events.append(ev)

    async def yes(_: dict[str, Any]) -> bool:
        return True

    model = LongTaskModel()
    memory = Memory(paths)
    agent = Agent(
        model,
        BUILTIN_TOOLS,
        AgentConfig(sandbox=False, keep_recent_messages=4, max_steps=60),
        AgentServices(memory=memory),
        emit=emit,
        ask_permission=yes,
    )
    conv = Conversation(id="c", workdir=workdir, mode="auto", project_id="p1")
    out = await agent.run(conv, GOAL)

    compactions = [e for e in events if e["type"] == "compacted"]
    assert len(compactions) >= 3, len(compactions)
    assert out.startswith("Finished: all 12 sections")
    assert all((workdir / f"section_{i}.md").exists() for i in range(1, 13))
    # the goal survived every merge, and the model kept seeing it
    assert all("GOAL-7Q" in c["summary"] for c in compactions)
    last_task_request = [r for r in model.requests if not r[0]["content"].startswith("You write")][-1]
    assert "GOAL-7Q" in last_task_request[1]["content"]
    # one rolling summary, not a stack of them
    assert conv.summary.count("## Goal") == 1
    # durable facts went into the project memory once, not once per compaction
    assert memory.read("p1").count("one Markdown file per section") == 1
    # each compaction left a marker for the chat view, never sent to the model
    assert sum(1 for m in conv.messages if m.get("kind") == "compaction") == len(compactions)
    assert not any(m.get("ui_only") for r in model.requests for m in r)


def test_durable_facts_are_split_out_and_deduplicated() -> None:
    s = "## Goal\n- x\n## Durable facts\n- Uses uv, not pip.\n- none\n"
    assert durable_facts(s) == ["Uses uv, not pip."]
    assert "Durable" not in without_durable(s) and "## Goal" in without_durable(s)
    mem = "- (2026-12-01) uses UV not pip\n"
    assert new_facts(["Uses uv, not pip.", "Tests live in tests/"], mem) == ["Tests live in tests/"]
    assert durable_facts("## Durable facts\nnone") == []


def test_context_usage_breaks_down_by_part(workdir, paths: Paths) -> None:
    from iclaude.agent.loop import ATTACH_MARK
    from iclaude.providers import FakeProvider

    memory = Memory(paths)
    memory.append("The user likes short answers", "p1")
    agent = Agent(FakeProvider([]), BUILTIN_TOOLS, AgentConfig(), AgentServices(memory=memory))
    conv = Conversation(id="c", workdir=workdir, mode="auto", project_id="p1")
    conv.add({"role": "user", "content": "please read this\n\n" + ATTACH_MARK + "\n- a.txt\n" + "z" * 3500})
    conv.add(
        {"role": "assistant", "content": "", "ui_only": True, "kind": "compaction", "summary": "x" * 9999}
    )
    u = agent.context_usage(conv)
    parts = u["parts"]
    assert u["used"] == sum(parts.values()) and u["window"] == 8192
    assert parts["attachments"] >= 1000 > parts["messages"]  # the attached text counts as attachments
    assert parts["memory"] > 0 and parts["tools"] > 0 and parts["system"] > 0
    assert parts["summary"] == 0  # the UI-only marker is not in the context
