"""The agent loop, driven by a scripted fake model."""

from __future__ import annotations

import asyncio
import itertools
import json

from isle.providers.base import Completion, ToolCall
from isle.providers.fake import call, say


async def test_plain_answer_stops_after_one_step(harness):
    h = harness([say("Hello there!")])
    out = await h.run("hi")
    assert out == "Hello there!"
    assert h.types()[-1] == "done"
    assert [m["role"] for m in h.conv.messages] == ["user", "assistant"]


async def test_tool_call_then_answer(harness, workdir):
    (workdir / "notes.txt").write_text("alpha\nbeta\n")
    h = harness([call("read_file", {"path": "notes.txt"}), say("It has two lines.")])
    out = await h.run("what is in notes.txt?")
    assert out == "It has two lines."
    res = h.tool_results()
    assert len(res) == 1 and "alpha" in res[0]["output"] and not res[0]["is_error"]
    # the tool result was fed back to the model on the second request
    second = h.provider.requests[1]
    assert any(m["role"] == "tool" and "beta" in m["content"] for m in second)


async def test_bad_json_is_repaired_without_a_round_trip(harness, workdir):
    raw = "```json\n{'path': 'a.txt', 'content': 'hi', }\n```"
    h = harness([call("write_file", raw), say("ok")])
    await h.run("make a.txt")
    assert (workdir / "a.txt").read_text() == "hi"
    tc = next(e for e in h.events if e["type"] == "tool_call")
    assert tc["repairs"], "repairs should be reported to the UI"


async def test_wrong_argument_names_and_types_are_fixed(harness, workdir):
    (workdir / "f.txt").write_text("".join(f"line {i}\n" for i in range(1, 50)))
    h = harness([call("Read_File", {"file_path": "f.txt", "offset": "10", "limit": "2"}), say("ok")])
    await h.run("read")
    out = h.tool_results()[0]["output"]
    assert "line 10" in out and "line 12" not in out


async def test_unrepairable_call_gets_error_and_model_retries(harness, workdir):
    h = harness(
        [
            call("write_file", {"content": "x"}),  # missing path
            call("write_file", {"path": "b.txt", "content": "x"}),
            say("done"),
        ]
    )
    await h.run("write b")
    results = h.tool_results()
    assert results[0]["is_error"] and "missing required" in results[0]["output"]
    assert not results[1]["is_error"]
    assert (workdir / "b.txt").exists()


async def test_unknown_tool_lists_available_tools(harness):
    h = harness([call("teleport", {}), say("sorry")])
    await h.run("go")
    assert "Available tools" in h.tool_results()[0]["output"]


async def test_step_cap(harness):
    script = [call("search_files", {"glob": f"*{i}*"}) for i in range(10)]
    h = harness(script, max_steps=3)
    out = await h.run("loop forever")
    assert "step limit" in out
    assert sum(1 for m in h.conv.messages if m["role"] == "assistant" and m.get("tool_calls")) == 3


async def test_loop_detection_nudges_then_stops(harness):
    same = call("search_files", {"pattern": "nothing-here"})
    h = harness([same] * 10, loop_repeat_limit=3)
    out = await h.run("find it")
    assert "repeating" in out
    nudges = [m for m in h.conv.messages if m.get("internal") and "same tool call" in m["content"]]
    assert len(nudges) == 1


async def test_consecutive_error_limit(harness):
    h = harness([call("read_file", {"path": f"missing{i}.txt"}) for i in range(10)], max_consecutive_errors=3)
    out = await h.run("read")
    assert "3 failed tool calls" in out


async def test_json_written_as_text_is_treated_as_a_call(harness, workdir):
    (workdir / "x.md").write_text("hello")
    text = json.dumps({"name": "read_file", "arguments": {"path": "x.md"}})
    h = harness([say(text), say("It says hello.")])
    await h.run("read x.md")
    assert "hello" in h.tool_results()[0]["output"]


async def test_empty_reply_is_nudged_once(harness):
    h = harness([say(""), say("Here you go.")])
    out = await h.run("hi")
    assert out == "Here you go."


async def test_cut_off_reply_continues(harness):
    h = harness([Completion(text="part one", finish_reason="length"), say("part two")])
    out = await h.run("long answer please")
    assert out == "part two"


async def test_model_error_is_retried(harness, workdir):
    calls = {"n": 0}

    def flaky(_msgs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("server hiccup")
        return say("recovered")

    h = harness([flaky, flaky])
    h.agent.cfg.max_steps = 5
    # FakeProvider pops the scripted callable each time, so give it two copies.
    out = await h.run("hi")
    assert out == "recovered"
    assert any(e["type"] == "status" and "retrying" in e["text"] for e in h.events)


async def test_stop_button_cancels_a_running_tool(harness):
    h = harness([call("run_shell", {"command": "sleep 30"}), say("never")])

    async def press_stop():
        while not any(e["type"] == "tool_call" for e in h.events):
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.2)
        h.agent.cancel.set()

    await asyncio.wait_for(asyncio.gather(h.run("sleep"), press_stop()), timeout=10)
    assert "stopped" in h.types()
    assert "Stopped by the user" in h.tool_results()[0]["output"]


async def test_todo_plan_is_tracked_and_shown_after_the_messages(harness):
    plan = {
        "todos": [
            {"content": "Read files", "status": "done"},
            {"content": "Write fix", "status": "in progress"},
        ]
    }
    h = harness([call("todo_write", plan), say("ok")])
    await h.run("plan it")
    assert h.conv.todos[1]["status"] == "in_progress"  # enum repaired
    second = h.provider.requests[1]
    assert "Read files" not in second[0]["content"], "the plan must not change the system prompt"
    note = second[-1]
    assert note["role"] == "user" and note["content"].startswith("[Isle note")
    assert "[x] Read files" in note["content"] and "[~] Write fix" in note["content"]


async def test_prompt_prefix_stays_stable_across_steps(harness, workdir):
    """The model server can only reuse its cache if every request starts with the previous one.
    So request N+1 must begin with request N's messages (except the trailing note)."""
    (workdir / "a.txt").write_text("hello")
    plan = {"todos": [{"content": "Read a.txt", "status": "in_progress"}]}
    done = {"todos": [{"content": "Read a.txt", "status": "done"}]}
    h = harness(
        [call("todo_write", plan), call("read_file", {"path": "a.txt"}), call("todo_write", done), say("ok")]
    )
    await h.run("read a.txt")
    reqs = h.provider.requests
    assert len(reqs) == 4
    for prev, nxt in itertools.pairwise(reqs):
        body = [m for m in prev if not str(m.get("content", "")).startswith("[Isle note")]
        assert nxt[: len(body)] == body


async def test_remember_and_memory_in_prompt(harness):
    h = harness([call("remember", {"note": "User prefers tabs"}), say("noted")])
    await h.run("remember that I prefer tabs")
    assert "User prefers tabs" in h.memory.read(None)
    assert "User prefers tabs" in h.provider.requests[1][0]["content"]


async def test_remember_says_where_it_really_saved(harness):
    """The local model often asks for scope "project" in a chat with no project. The note then
    goes to global memory, and the result must say so instead of claiming "project memory"."""
    h = harness([call("remember", {"note": "Codename is Heron", "scope": "project"}), say("noted")])
    await h.run("remember my codename")
    assert "Codename is Heron" in h.memory.read(None)
    out = h.tool_results()[0]["output"]
    assert "global memory" in out and "project memory" not in out


async def test_skill_is_listed_and_loaded(harness, paths):
    (paths.skills / "haiku.md").write_text("---\nname: haiku\ndescription: Use for poems.\n---\nWrite 5-7-5.")
    h = harness([call("load_skill", {"name": "haiku"}), say("A poem")])
    await h.run("write a poem")
    assert "haiku: Use for poems." in h.provider.requests[0][0]["content"]
    assert "Write 5-7-5." in h.tool_results()[0]["output"]


async def test_subagent_runs_in_fresh_context_and_returns_summary(harness, workdir):
    (workdir / "data.txt").write_text("secret=42")

    def sub_first(msgs):
        # the subagent sees only its own task, not the main conversation
        assert not any("MAIN-ONLY" in str(m.get("content")) for m in msgs)
        return call("read_file", {"path": "data.txt"})

    h = harness(
        [
            call("subagent", {"task": "Find the secret in data.txt"}),
            sub_first,
            say("The secret is 42."),
            say("Your secret is 42."),
        ]
    )
    out = await h.run("MAIN-ONLY: what's the secret?")
    assert out == "Your secret is 42."
    res = h.tool_results()[-1]
    assert res["name"] == "subagent" and "42" in res["output"]
    assert any(e["type"] == "subagent" for e in h.events)


async def test_subagent_is_read_only_by_default(harness, workdir):
    h = harness(
        [
            call("subagent", {"task": "write a file"}),
            call("write_file", {"path": "x.txt", "content": "no"}),
            say("could not"),
            say("ok"),
        ]
    )
    await h.run("delegate")
    assert not (workdir / "x.txt").exists()


async def test_compaction_keeps_system_prompt_and_recent_turns(harness, paths):
    h = harness([], context_window=1200, keep_recent_messages=2)
    h.memory.append("Project uses Python 3.12")
    for i in range(12):
        h.conv.add({"role": "user", "content": f"question {i} " + "x" * 200})
        h.conv.add({"role": "assistant", "content": f"answer {i} " + "y" * 200})
    h.provider.script = [say("- user asked 12 questions"), say("final")]
    await h.run("last question")
    assert h.conv.summary.startswith("- user asked")
    assert h.conv.context_start > 0
    sent = h.provider.requests[-1]
    assert sent[0]["role"] == "system" and "Python 3.12" in sent[0]["content"]
    assert sent[1]["content"].startswith("[Summary of the earlier conversation.")
    assert sent[-1]["content"] == "last question"
    assert any(e["type"] == "compacted" for e in h.events)


async def test_text_tool_call_from_provider_tags(harness, workdir):
    (workdir / "t.txt").write_text("tagged")
    comp = Completion(
        text="", tool_calls=[ToolCall("c1", "read_file", '{"path": "t.txt"}')], finish_reason="tool_calls"
    )
    h = harness([comp, say("ok")])
    await h.run("read")
    assert "tagged" in h.tool_results()[0]["output"]
