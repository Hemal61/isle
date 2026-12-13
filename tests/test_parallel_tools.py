"""Read-only tool calls from one reply run side by side; everything else stays one at a time."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from isle.providers.base import Completion, ToolCall
from isle.providers.fake import say
from isle.tools.base import Tool, ToolContext, ToolResult, obj


def calls(*items: tuple[str, dict[str, Any]]) -> Completion:
    return Completion(
        tool_calls=[
            ToolCall(id=f"call_{i}", name=name, arguments=json.dumps(args))
            for i, (name, args) in enumerate(items)
        ],
        finish_reason="tool_calls",
    )


class Tracker:
    """Slow tools that record how many of them were running at the same time."""

    def __init__(self) -> None:
        self.running = 0
        self.peak = 0
        self.order: list[str] = []

    def tool(self, name: str, kind: str, delay: float = 0.05, **kw: Any) -> Tool:
        async def run(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
            self.running += 1
            self.peak = max(self.peak, self.running)
            try:
                await asyncio.sleep(float(args.get("delay", delay)))
            finally:
                self.running -= 1
            self.order.append(f"{name}:{args.get('tag', '')}")
            if args.get("fail"):
                return ToolResult(f"{name} failed", is_error=True)
            return ToolResult(f"{name} says {args.get('tag', '')}")

        params = obj({"tag": {"type": "string"}, "delay": {"type": "number"}, "fail": {"type": "boolean"}})
        return Tool(name, f"test tool {name}", params, kind, run, **kw)  # type: ignore[arg-type]


def install(h: Any, *tools: Tool) -> None:
    for t in tools:
        h.agent.tools[t.name] = t


async def test_read_only_calls_run_concurrently_and_results_keep_order(harness):
    tr = Tracker()
    script = [
        calls(
            ("look", {"tag": "a", "delay": 0.15}),
            ("look", {"tag": "b", "delay": 0.01}),
            ("look", {"tag": "c", "delay": 0.05}),
        ),
        say("done"),
    ]
    h = harness(script)
    install(h, tr.tool("look", "read"))
    await h.run("look at three things")
    assert tr.peak == 3, "all three read-only calls should overlap"
    assert tr.order[0] == "look:b", "the fastest one finishes first"
    # ...but the conversation and the UI see results in the order the model asked for them
    tool_msgs = [m for m in h.conv.messages if m["role"] == "tool"]
    assert [m["tool_call_id"] for m in tool_msgs] == ["call_0", "call_1", "call_2"]
    assert [r["output"] for r in h.tool_results()] == ["look says a", "look says b", "look says c"]
    assert any(e["type"] == "status" and "in parallel" in e["text"] for e in h.events)


async def test_write_and_exec_calls_never_overlap(harness):
    tr = Tracker()
    script = [
        calls(
            ("look", {"tag": "1"}), ("change", {"tag": "2"}), ("look", {"tag": "3"}), ("look", {"tag": "4"})
        ),
        say("done"),
    ]
    h = harness(script)
    install(h, tr.tool("look", "read"), tr.tool("change", "write"))
    await h.run("mixed")
    # the write splits the reply into: [look1] [change2] [look3, look4]
    names = ("look", "change", "look", "look")
    batches = h.agent._batches([ToolCall(str(i), n, "{}") for i, n in enumerate(names)])
    assert [len(b) for b in batches] == [1, 1, 2]
    assert tr.order.index("change:2") > tr.order.index("look:1")
    assert tr.order.index("change:2") < min(tr.order.index("look:3"), tr.order.index("look:4"))


async def test_meta_tools_are_not_batched(harness):
    h = harness([say("x")])
    batches = h.agent._batches(
        [ToolCall("a", "todo_write", "{}"), ToolCall("b", "remember", "{}"), ToolCall("c", "read_file", "{}")]
    )
    assert [len(b) for b in batches] == [1, 1, 1]


async def test_parallel_limit_and_switch_off(harness):
    many = [ToolCall(str(i), "read_file", "{}") for i in range(7)]
    h = harness([say("x")], parallel_read_tools=3)
    assert [len(b) for b in h.agent._batches(many)] == [3, 3, 1]
    off = harness([say("x")], parallel_read_tools=1)
    assert [len(b) for b in off.agent._batches(many)] == [1] * 7


async def test_always_ask_tool_is_not_batched(harness):
    tr = Tracker()
    h = harness([say("x")])
    install(h, tr.tool("look", "read"), tr.tool("asky", "read", policy="ask"))
    batches = h.agent._batches(
        [ToolCall("1", "look", "{}"), ToolCall("2", "asky", "{}"), ToolCall("3", "look", "{}")]
    )
    assert [len(b) for b in batches] == [1, 1, 1]


async def test_bad_call_in_a_batch_is_reported_and_others_still_run(harness, workdir):
    (workdir / "a.txt").write_text("alpha\n")
    script = [
        calls(
            ("read_file", {"path": "a.txt"}),
            ("read_file", {"nope": 1}),
            ("search_files", {"pattern": "alpha"}),
        ),
        say("done"),
    ]
    h = harness(script)
    await h.run("go")
    res = h.tool_results()
    assert len(res) == 3
    assert not res[0]["is_error"] and "alpha" in res[0]["output"]
    assert res[1]["is_error"] and "Fix the call" in res[1]["output"]
    assert not res[2]["is_error"] and "a.txt" in res[2]["output"]


async def test_failures_in_a_batch_count_toward_the_error_limit(harness):
    tr = Tracker()
    bad = calls(*[("look", {"tag": str(i), "fail": True}) for i in range(4)])
    h = harness([bad, say("never reached")], max_consecutive_errors=4)
    install(h, tr.tool("look", "read"))
    out = await h.run("fail")
    assert "4 failed tool calls in a row" in out


async def test_stop_cancels_every_call_in_the_batch(harness):
    tr = Tracker()
    script = [calls(("look", {"tag": "a", "delay": 5}), ("look", {"tag": "b", "delay": 5})), say("x")]
    h = harness(script)
    install(h, tr.tool("look", "read"))

    async def stop_soon() -> None:
        while tr.running < 2:
            await asyncio.sleep(0.01)
        h.agent.cancel.set()

    await asyncio.wait_for(asyncio.gather(h.run("slow"), stop_soon()), timeout=3)
    res = h.tool_results()
    assert len(res) == 2 and all("Stopped by the user" in r["output"] for r in res)
    assert h.types()[-1] == "stopped"
