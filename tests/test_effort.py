"""Effort levels change thinking, budgets, step limits, self-checks and subagents."""

from __future__ import annotations

from iclaude.agent import Agent, Conversation
from iclaude.agent.effort import BUDGET_PROMPT, EFFORTS, VERIFY_PROMPT, get_effort
from iclaude.config import AgentConfig
from iclaude.providers import FakeProvider
from iclaude.providers.base import Completion
from iclaude.providers.fake import call, say
from iclaude.tools import BUILTIN_TOOLS


def agent(script, effort, **cfg):
    events: list[dict] = []

    async def emit(ev):
        events.append(ev)

    async def yes(_):
        return True

    prov = FakeProvider(script)
    a = Agent(
        prov, BUILTIN_TOOLS, AgentConfig(sandbox=False, **cfg), emit=emit, ask_permission=yes, effort=effort
    )
    return a, prov, events


async def test_low_turns_thinking_off_and_has_no_subagents(workdir) -> None:
    a, prov, _ = agent([say("hi")], "low")
    await a.run(Conversation(id="c", workdir=workdir, mode="auto"), "hello")
    assert prov.extras[0] == {"chat_template_kwargs": {"enable_thinking": False}}
    assert "subagent" not in a.tools and a.cfg.max_steps == 15


async def test_unset_effort_keeps_server_defaults(workdir) -> None:
    a, prov, _ = agent([say("hi")], None, max_steps=7)
    await a.run(Conversation(id="c", workdir=workdir, mode="auto"), "hello")
    assert prov.extras[0] == {} and a.cfg.max_steps == 7


async def test_thinking_budget_stops_long_thinking_and_asks_for_the_answer(workdir) -> None:
    long = Completion(text="unused", thinking="hmm " * 2000)  # far over medium's 1024-token budget
    a, prov, events = agent([long, say("The answer is 4.")], "medium")
    out = await a.run(Conversation(id="c", workdir=workdir, mode="auto"), "2+2?")
    assert out == "The answer is 4."
    assert prov.extras[0]["chat_template_kwargs"]["enable_thinking"] is True
    assert prov.extras[1]["chat_template_kwargs"]["enable_thinking"] is False
    assert prov.requests[1][-1]["content"] == BUDGET_PROMPT
    assert any(e["type"] == "status" and "budget" in e["text"] for e in events)


async def test_high_effort_checks_its_work_once_before_finishing(workdir) -> None:
    script = [call("write_file", {"path": "a.txt", "content": "x"}), say("Done."), say("Checked: all good.")]
    a, _prov, _ = agent(script, "high")
    conv = Conversation(id="c", workdir=workdir, mode="auto")
    out = await a.run(conv, "make a.txt")
    assert out == "Checked: all good."
    assert sum(1 for m in conv.messages if m.get("content") == VERIFY_PROMPT) == 1


async def test_subagent_allowance(workdir) -> None:
    script = [
        call("subagent", {"task": "one"}),
        say("sub one done"),
        call("subagent", {"task": "two"}),
        say("finished"),
    ]
    a, _, events = agent(script, "medium")  # medium allows 1 subagent
    await a.run(Conversation(id="c", workdir=workdir, mode="auto"), "go")
    outs = [e["output"] for e in events if e["type"] == "tool_result" and e["name"] == "subagent"]
    assert "Subagent finished" in outs[0] and "limit reached" in outs[1]


async def test_every_model_call_reports_stats_with_effort(workdir) -> None:
    a, _, events = agent([say("hello there")], "max")
    await a.run(Conversation(id="c", workdir=workdir, mode="auto"), "hi")
    stats = [e for e in events if e["type"] == "model_call"]
    assert stats and stats[0]["effort"] == "max" and stats[0]["completion_tokens"] >= 0
    assert stats[0]["duration"] >= 0 and "ttft" in stats[0]


def test_levels_increase() -> None:
    order = [EFFORTS[k] for k in ("low", "medium", "high", "max")]
    assert [e.max_steps for e in order] == sorted(e.max_steps for e in order)
    assert get_effort("nonsense").name == "medium" and get_effort("").name == "default"
