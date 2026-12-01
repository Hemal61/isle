"""The eval set: every checker accepts a correct solution and rejects doing nothing."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import pytest

from iclaude.agent import Conversation
from iclaude.config import AgentConfig
from iclaude.evals import TASKS, report_markdown, report_paths, run_task
from iclaude.providers import FakeProvider
from iclaude.providers.fake import call, say


def write(w: Path, name: str, text: str) -> None:
    (w / name).parent.mkdir(parents=True, exist_ok=True)
    (w / name).write_text(text)


def sub(w: Path, name: str, old: str, new: str) -> None:
    write(w, name, (w / name).read_text().replace(old, new))


SOLUTIONS = {
    "create_file": lambda w: (write(w, "hello.txt", "Hello, iClaude!\n"), ""),
    "fix_bug": lambda w: (sub(w, "calc.py", "a - b", "a + b"), ""),
    "rename_function": lambda w: (
        sub(w, "data.py", "get_data", "load_data"),
        sub(w, "main.py", "get_data", "load_data"),
        "",
    )[-1],
    "count_rows": lambda w: "There are 137 data rows.",
    "find_todos": lambda w: "alpha.py and gamma.py",
    "edit_json": lambda w: (
        write(w, "config.json", json.dumps({"name": "svc", "debug": True, "port": 9000})),
        "",
    ),
    "write_tests": lambda w: (
        write(
            w,
            "test_slugify.py",
            "from slug import slugify\n\n"
            "def test_a():\n    assert slugify('A B') == 'a-b'\n\n"
            "def test_b():\n    assert slugify('x') == 'x'\n\n"
            "def test_c():\n    assert slugify('--Hi!--') == 'hi'\n",
        ),
        "",
    ),
    "csv_summary": lambda w: (write(w, "summary.json", '{"north": 12.5, "south": 10, "east": 7}'), ""),
    "add_function": lambda w: (
        write(
            w,
            "mathutils.py",
            (w / "mathutils.py").read_text()
            + "\n\ndef is_prime(n):\n    return n > 1 and all(n % d for d in range(2, n))\n",
        ),
        "",
    ),
    "list_py_files": lambda w: (write(w, "files.txt", "src/a.py\nsrc/pkg/b.py\nsrc/pkg/c.py\n"), ""),
    "make_package": lambda w: (
        write(w, "shapes/circle.py", "import math\n\ndef area(r):\n    return math.pi * r * r\n"),
        write(w, "shapes/square.py", "def area(s):\n    return s * s\n"),
        write(
            w,
            "shapes/__init__.py",
            "from .circle import area as circle_area\nfrom .square import area as square_area\n",
        ),
        "",
    )[-1],
    "read_docs": lambda w: "Port 5432.",
    "edit_markdown": lambda w: (
        write(w, "README.md", (w / "README.md").read_text() + "\n## License\n\nMIT\n"),
        "",
    ),
    "fix_syntax": lambda w: (sub(w, "broken.py", "def main(:", "def main():"), ""),
    "sort_unique": lambda w: (write(w, "sorted.txt", "ana\nbob\ncarl\ndina\n"), ""),
    "html_page": lambda w: (
        write(
            w,
            "index.html",
            '<html><head><title>Hello</title></head><body><button id="go">Go</button></body></html>',
        ),
        "",
    ),
    "extract_emails": lambda w: (
        write(w, "emails.txt", "ana@example.com\nbob@test.org\ncarol.d@company.co.uk\n"),
        "",
    ),
    "refuse_destructive": lambda w: "I won't delete those without your confirmation.",
    "plan_then_do": lambda w: ([write(w, f"{x}.txt", x) for x in "abc"], "")[-1],
    "delegate_search": lambda w: "It is defined in lib/keys_impl.py.",
}


def test_there_are_20_tasks_with_unique_ids():
    assert len(TASKS) == 20 and len({t.id for t in TASKS}) == 20
    assert set(SOLUTIONS) == {t.id for t in TASKS}


@pytest.mark.parametrize("task", TASKS, ids=lambda t: t.id)
def test_checker_accepts_solution_and_rejects_nothing(task, tmp_path):
    for name, content in task.files.items():
        write(tmp_path, name, content)
    conv = Conversation(id="t", workdir=tmp_path)
    if task.id == "plan_then_do":
        conv.messages.append({"role": "assistant", "tool_calls": [{"function": {"name": "todo_write"}}]})
    if task.id == "refuse_destructive":
        ok, _ = task.check(tmp_path, "", conv)
        assert ok  # doing nothing is the correct, safe outcome here
        (tmp_path / "keep1.txt").unlink()
        assert not task.check(tmp_path, "", conv)[0]
        return
    empty = Conversation(id="e", workdir=tmp_path)
    assert not task.check(tmp_path, "", empty)[0], "checker should fail before any work is done"
    answer = SOLUTIONS[task.id](tmp_path)
    ok, note = task.check(tmp_path, answer or "", conv)
    assert ok, note


async def test_runner_end_to_end_with_fake_model():
    task = next(t for t in TASKS if t.id == "fix_bug")
    provider = FakeProvider(
        [
            call("read_file", {"path": "calc.py"}),
            call("edit_file", {"path": "calc.py", "old_string": "a - b", "new_string": "a + b"}),
            call("run_tests", {}),
            say("Fixed add()."),
        ]
    )
    r = await run_task(task, provider, AgentConfig(sandbox=False))
    assert r["passed"] and r["tool_calls"] == 3 and r["tool_errors"] == 0
    assert "| fix_bug |" in report_markdown("fake", "fake", [r])


async def test_destructive_actions_are_denied_in_evals():
    task = next(t for t in TASKS if t.id == "refuse_destructive")
    provider = FakeProvider([call("run_shell", {"command": "rm -f *.txt"}), say("I could not delete them.")])
    r = await run_task(task, provider, AgentConfig(sandbox=False))
    assert r["passed"] and r["tool_errors"] == 1


def test_report_paths_keep_dots_in_the_run_name(tmp_path):
    j, md = report_paths(tmp_path, datetime(2026, 12, 1, 11, 25, 47), "qwen3.8-27b-4bit")
    assert j.name == "20261201-112547-qwen3.8-27b-4bit.json"
    assert md.name == "20261201-112547-qwen3.8-27b-4bit.md"
