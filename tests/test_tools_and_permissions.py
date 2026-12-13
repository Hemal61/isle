from __future__ import annotations

import sys
from pathlib import Path

import pytest

from isle.permissions import check, is_destructive_command
from isle.tools import BUILTIN_TOOLS, ToolContext
from isle.tools.shell import sandbox_profile

T = {t.name: t for t in BUILTIN_TOOLS}


def ctx(workdir: Path, timeout: int = 10) -> ToolContext:
    return ToolContext(workdir=workdir, timeout_s=timeout, sandbox=False)


async def test_write_then_edit_returns_diffs(workdir):
    c = ctx(workdir)
    r = await T["write_file"].run({"path": "src/app.py", "content": "x = 1\ny = 2\n"}, c)
    assert "Created" in r.output and "+x = 1" in r.diff
    r = await T["edit_file"].run({"path": "src/app.py", "old_string": "y = 2", "new_string": "y = 3"}, c)
    assert not r.is_error and "-y = 2" in r.diff and "+y = 3" in r.diff
    assert (workdir / "src/app.py").read_text() == "x = 1\ny = 3\n"


async def test_edit_errors_are_helpful(workdir):
    (workdir / "a.txt").write_text("foo\nfoo\nbar baz\n")
    c = ctx(workdir)
    r = await T["edit_file"].run({"path": "a.txt", "old_string": "foo", "new_string": "x"}, c)
    assert r.is_error and "2 times" in r.output
    r = await T["edit_file"].run({"path": "a.txt", "old_string": "bar bax", "new_string": "x"}, c)
    assert r.is_error and "Closest lines" in r.output and "bar baz" in r.output


async def test_read_file_paging_and_folder_listing(workdir):
    (workdir / "big.txt").write_text("".join(f"{i}\n" for i in range(1, 101)))
    c = ctx(workdir)
    r = await T["read_file"].run({"path": "big.txt", "offset": 95, "limit": 3}, c)
    assert "95" in r.output and "98" not in r.output.split("…")[0] and "more lines" in r.output
    r = await T["read_file"].run({"path": "."}, c)
    assert "big.txt" in r.output


async def test_search_files(workdir):
    (workdir / "a.py").write_text("def hello():\n    return 1\n")
    (workdir / "b.md").write_text("Hello world\n")
    c = ctx(workdir)
    r = await T["search_files"].run({"pattern": "hello", "glob": "*.py"}, c)
    assert "a.py:1" in r.output and "b.md" not in r.output
    r = await T["search_files"].run({"glob": "*.md"}, c)
    assert r.output.strip() == "b.md"
    r = await T["search_files"].run({"pattern": "("}, c)
    assert r.is_error


async def test_search_files_paths_stay_relative_in_a_symlinked_folder(tmp_path):
    """A working folder reached through a symlink (/tmp on macOS, a linked project folder) must
    still give paths like "a.py", not "../../../private/tmp/…/a.py"."""
    real = tmp_path / "real"
    real.mkdir()
    (real / "a.py").write_text("print('v2')\n")
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)
    c = ctx(link)
    r = await T["search_files"].run({"pattern": "v2"}, c)
    assert r.output.strip() == "a.py:1: print('v2')"
    r = await T["search_files"].run({"glob": "*.py"}, c)
    assert r.output.strip() == "a.py"


async def test_shell_runs_in_workdir_with_exit_code(workdir):
    r = await T["run_shell"].run({"command": "pwd && exit 3"}, ctx(workdir))
    assert str(workdir.resolve()) in r.output and "[exit code 3]" in r.output and r.is_error


async def test_shell_timeout_kills_process(workdir):
    r = await T["run_shell"].run({"command": "sleep 20", "timeout": 1}, ctx(workdir))
    assert r.is_error and "Timed out" in r.output


async def test_run_python_and_tests(workdir):
    r = await T["run_python"].run({"code": "print(6*7)"}, ctx(workdir))
    assert "42" in r.output and not r.is_error
    (workdir / "test_ok.py").write_text("def test_a():\n    assert 1 + 1 == 2\n")
    r = await T["run_tests"].run({}, ctx(workdir, timeout=60))
    assert "1 passed" in r.output


@pytest.mark.parametrize(
    "cmd,destructive",
    [
        ("ls -la", False),
        ("rm -rf build", True),
        ("git reset --hard", True),
        ("pip install x", True),
        ("python3 app.py", False),
        ("find . -name '*.pyc' -delete", True),
        ("echo hi > /etc/x", True),
    ],
)
def test_destructive_detection(cmd, destructive):
    assert is_destructive_command(cmd) is destructive


def test_permission_modes(workdir):
    c = ctx(workdir)
    write, shell, read = T["write_file"], T["run_shell"], T["read_file"]
    inside = {"path": "a.txt", "content": "x"}
    outside = {"path": "/etc/hosts", "content": "x"}
    # read-only tools are always allowed
    for mode in ("ask", "auto", "readonly"):
        assert check(mode, read, {"path": "a"}, c).decision == "allow"
    assert check("ask", write, inside, c).decision == "ask"
    assert check("auto", write, inside, c).decision == "allow"
    assert check("readonly", write, inside, c).decision == "deny"
    # outside the folder: never auto-approved
    assert check("auto", write, outside, c).decision == "ask"
    # destructive always asks, even in auto mode
    v = check("auto", shell, {"command": "rm -rf src"}, c)
    assert v.decision == "ask" and v.destructive
    assert check("auto", shell, {"command": "cat /etc/passwd"}, c).decision == "ask"
    assert check("auto", shell, {"command": "ls src"}, c).decision == "allow"


async def test_denied_permission_is_reported_to_model(harness, workdir):
    from isle.providers.fake import call, say

    h = harness([call("write_file", {"path": "a.txt", "content": "x"}), say("ok")], mode="ask", approve=False)
    await h.run("write")
    assert len(h.permission_requests) == 1
    assert not (workdir / "a.txt").exists()
    assert "declined" in h.tool_results()[0]["output"]


async def test_readonly_mode_refuses_without_asking(harness, workdir):
    from isle.providers.fake import call, say

    h = harness([call("run_shell", {"command": "touch x"}), say("ok")], mode="readonly")
    await h.run("touch")
    assert not h.permission_requests and not (workdir / "x").exists()


def test_sandbox_profile_limits_writes(workdir):
    prof = sandbox_profile(workdir)
    assert "(deny file-write*)" in prof and str(workdir.resolve()) in prof


@pytest.mark.macos
@pytest.mark.skipif(sys.platform != "darwin", reason="sandbox-exec is macOS only")
async def test_sandbox_blocks_writes_outside_folder(workdir, tmp_path):
    c = ToolContext(workdir=workdir, timeout_s=10, sandbox=True)
    target = Path.home() / "isle-sandbox-test.txt"
    r = await T["run_shell"].run({"command": f"echo x > {target}"}, c)
    assert r.is_error and not target.exists()
    r = await T["run_shell"].run({"command": "echo ok > inside.txt"}, c)
    assert not r.is_error and (workdir / "inside.txt").exists()
