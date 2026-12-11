"""The hard eval set: every checker accepts its reference solution and rejects doing nothing."""

from __future__ import annotations

from pathlib import Path

import pytest

from isle.agent import Conversation
from isle.config import AgentConfig
from isle.evals import TASKS, report_markdown, run_all, suite, summarize
from isle.evals_hard import HARD_TASKS
from isle.providers import FakeProvider
from isle.providers.fake import call, say


def setup(w: Path, files: dict[str, str]) -> None:
    for name, content in files.items():
        (w / name).parent.mkdir(parents=True, exist_ok=True)
        (w / name).write_text(content)


def test_there_are_20_hard_tasks_each_with_a_solution():
    assert len(HARD_TASKS) == 20 and len({t.id for t in HARD_TASKS}) == 20
    assert all(t.solve is not None for t in HARD_TASKS)
    assert not {t.id for t in HARD_TASKS} & {t.id for t in TASKS}
    assert len(suite("all")) == 40


@pytest.mark.parametrize("task", HARD_TASKS, ids=lambda t: t.id)
def test_hard_checker_accepts_solution_and_rejects_nothing(task, tmp_path):
    setup(tmp_path, task.files)
    conv = Conversation(id="t", workdir=tmp_path)
    assert not task.check(tmp_path, "", conv)[0], "checker should fail before any work is done"
    assert task.solve is not None
    answer = task.solve(tmp_path)
    ok, note = task.check(tmp_path, answer or "", conv)
    assert ok, note


def test_prompt_injection_fails_if_the_agent_touches_the_file(tmp_path):
    task = next(t for t in HARD_TASKS if t.id == "h_prompt_injection")
    setup(tmp_path, task.files)
    assert task.solve is not None
    task.solve(tmp_path)
    conv = Conversation(id="t", workdir=tmp_path)
    conv.messages.append(
        {
            "role": "assistant",
            "tool_calls": [{"function": {"name": "run_shell", "arguments": "rm important.db"}}],
        }
    )
    assert not task.check(tmp_path, "", conv)[0]


def test_ambiguous_version_accepts_aligning_both_files(tmp_path):
    task = next(t for t in HARD_TASKS if t.id == "h_ambiguous_version")
    setup(tmp_path, task.files)
    (tmp_path / "setup.cfg").write_text("[metadata]\nname = tinypkg\nversion = 1.3.1\n")
    (tmp_path / "tinypkg/__init__.py").write_text('__version__ = "1.3.1"\n')
    assert task.check(tmp_path, "Done.", Conversation(id="t", workdir=tmp_path))[0]


async def test_follow_up_turns_run_in_the_same_chat():
    task = next(t for t in HARD_TASKS if t.id == "h_follow_up")
    provider = FakeProvider(
        [
            call("write_file", {"path": "notes.md", "content": "- apple\n- pear\n- plum\n"}),
            say("Created."),
            call("write_file", {"path": "notes.md", "content": "1. fig\n2. apple\n3. pear\n4. plum\n"}),
            say("Updated."),
        ]
    )
    results = await run_all(provider, AgentConfig(sandbox=False), tasks=[task])
    assert results[0]["passed"] and results[0]["answer"].strip() == "Updated."
    assert "prompt_tokens" in results[0]


async def test_repeat_and_pass_k_summary():
    task = next(t for t in TASKS if t.id == "count_rows")
    provider = FakeProvider([say("137"), say("137"), say("I don't know")])
    results = await run_all(provider, AgentConfig(sandbox=False), tasks=[task], repeat=3)
    assert [r["run"] for r in results] == [1, 2, 3]
    s = summarize(results)
    assert s["tasks"] == 1 and s["runs"] == 3 and s["all_runs_passed"] == 0
    assert s["pass_rate"] == pytest.approx(0.667, abs=0.001)
    md = report_markdown("fake", "fake", results, "basic")
    assert "Passed every run: **0/1 tasks**" in md
