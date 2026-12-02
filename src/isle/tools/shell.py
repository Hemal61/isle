"""Run shell commands, Python snippets and tests inside the chat's working folder.

On macOS, commands run under ``sandbox-exec`` with a profile that only lets them
write inside the working folder (plus temp and cache folders). Every command
also has a timeout, and the whole process group is killed when it runs out.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import shutil
import signal
import sys
import tempfile
from pathlib import Path
from typing import Any

from .base import Tool, ToolContext, ToolResult, obj

MAX_OUTPUT = 30_000


def sandbox_profile(workdir: Path) -> str:
    home = Path.home()
    writable = [
        workdir.resolve(),
        Path("/private/tmp"),
        Path("/private/var/folders"),
        Path(tempfile.gettempdir()).resolve(),
        home / ".cache",
        home / "Library" / "Caches",
    ]
    allowed = " ".join(f'(subpath "{p}")' for p in writable)
    return (
        "(version 1)\n(allow default)\n(deny file-write*)\n"
        f'(allow file-write* {allowed} (literal "/dev/null") (literal "/dev/tty") (regex #"^/dev/fd/"))\n'
    )


def _env() -> dict[str, str]:
    env = dict(os.environ)
    extra = [str(Path.home() / ".local" / "bin"), "/opt/homebrew/bin", "/usr/local/bin"]
    env["PATH"] = os.pathsep.join([*extra, env.get("PATH", "/usr/bin:/bin")])
    env.setdefault("PYTHONUNBUFFERED", "1")
    env.setdefault("PYTHONDONTWRITEBYTECODE", "1")  # quick same-size edits must not run stale .pyc
    env["TERM"] = "dumb"
    return env


def _clip(text: str) -> str:
    if len(text) <= MAX_OUTPUT:
        return text
    half = MAX_OUTPUT // 2
    return text[:half] + f"\n… ({len(text) - MAX_OUTPUT} characters cut) …\n" + text[-half:]


async def run_command(argv: list[str], ctx: ToolContext, timeout: float) -> ToolResult:
    ctx.workdir.mkdir(parents=True, exist_ok=True)
    if ctx.sandbox and sys.platform == "darwin" and shutil.which("sandbox-exec"):
        argv = ["sandbox-exec", "-p", sandbox_profile(ctx.workdir), *argv]
    proc = await asyncio.create_subprocess_exec(
        *argv,
        cwd=str(ctx.workdir),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        stdin=asyncio.subprocess.DEVNULL,
        env=_env(),
        start_new_session=True,
    )
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except (TimeoutError, asyncio.CancelledError) as exc:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)
        with contextlib.suppress(Exception):
            await proc.wait()
        if isinstance(exc, asyncio.CancelledError):
            raise
        return ToolResult(f"Timed out after {timeout:.0f}s and was stopped.", is_error=True)
    text = _clip(out.decode(errors="replace"))
    code = proc.returncode
    status = f"[exit code {code}]"
    return ToolResult(f"{text.rstrip()}\n{status}" if text.strip() else status, is_error=code != 0)


async def run_shell(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    timeout = min(float(args.get("timeout") or ctx.timeout_s), 1800)
    return await run_command(["/bin/bash", "-c", args["command"]], ctx, timeout)


async def run_python(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    scratch = ctx.workdir / ".isle"
    scratch.mkdir(parents=True, exist_ok=True)
    script = scratch / "snippet.py"
    script.write_text(args["code"])
    timeout = min(float(args.get("timeout") or ctx.timeout_s), 1800)
    return await run_command([sys.executable, str(script)], ctx, timeout)


async def run_tests(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    target = args.get("target") or ""
    extra = args.get("args") or ""
    cmd = f"{sys.executable} -m pytest -q {target} {extra}".strip()
    timeout = min(float(args.get("timeout") or ctx.timeout_s * 2), 1800)
    return await run_command(["/bin/bash", "-c", cmd], ctx, timeout)


TOOLS = [
    Tool(
        "run_shell",
        "Run a bash command in the working folder. Output and exit code are returned. "
        "Long-running servers are not allowed; commands are stopped at the timeout.",
        obj(
            {
                "command": {"type": "string", "description": "The bash command"},
                "timeout": {"type": "integer", "description": "Seconds before it is stopped", "default": 120},
            },
            ["command"],
        ),
        "exec",
        run_shell,
    ),
    Tool(
        "run_python",
        "Run a Python 3 script in the working folder and return what it prints.",
        obj(
            {
                "code": {"type": "string", "description": "Full Python source to run"},
                "timeout": {"type": "integer", "default": 120},
            },
            ["code"],
        ),
        "exec",
        run_python,
    ),
    Tool(
        "run_tests",
        "Run pytest in the working folder. target is an optional file or test id.",
        obj(
            {
                "target": {"type": "string", "description": "e.g. tests/test_x.py::test_y", "default": ""},
                "args": {"type": "string", "description": "Extra pytest flags", "default": ""},
                "timeout": {"type": "integer", "default": 240},
            },
        ),
        "exec",
        run_tests,
    ),
]
