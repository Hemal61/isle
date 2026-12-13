"""Find files by name and search their contents (pure Python, no extra installs)."""

from __future__ import annotations

import fnmatch
import os
import re
from typing import Any

from .base import Tool, ToolContext, ToolResult, obj

SKIP_DIRS = {".git", ".venv", "node_modules", "__pycache__", ".mypy_cache", ".ruff_cache", ".pytest_cache"}
MAX_HITS = 200


def _walk(root: str):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for f in filenames:
            yield os.path.join(dirpath, f)


async def search_files(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    root = ctx.resolve(args.get("path") or ".")
    if not root.exists():
        return ToolResult(f"Path not found: {args.get('path')}", is_error=True)
    glob = args.get("glob") or "*"
    pattern = args.get("pattern")
    try:
        rx = re.compile(pattern, 0 if args.get("case_sensitive") else re.I) if pattern else None
    except re.error as e:
        return ToolResult(f"Invalid regex {pattern!r}: {e}. Escape special characters.", is_error=True)
    hits: list[str] = []
    # Paths are shown relative to the real folder: os.walk gives resolved paths, so a working
    # folder reached through a symlink (/tmp on macOS) would otherwise show "../../private/…".
    base = ctx.workdir.resolve()
    files = [str(root)] if root.is_file() else _walk(str(root))
    for path in files:
        rel = os.path.relpath(path, base)
        if not (fnmatch.fnmatch(os.path.basename(path), glob) or fnmatch.fnmatch(rel, glob)):
            continue
        if rx is None:
            hits.append(rel)
        else:
            try:
                with open(path, encoding="utf-8") as fh:
                    for n, line in enumerate(fh, 1):
                        if rx.search(line):
                            hits.append(f"{rel}:{n}: {line.rstrip()[:240]}")
                            if len(hits) >= MAX_HITS:
                                break
            except (UnicodeDecodeError, OSError):
                continue
        if len(hits) >= MAX_HITS:
            break
    if not hits:
        return ToolResult("No matches.")
    suffix = f"\n… stopped at {MAX_HITS} results; narrow the search." if len(hits) >= MAX_HITS else ""
    return ToolResult("\n".join(hits) + suffix)


TOOLS = [
    Tool(
        "search_files",
        "Find files by glob (e.g. '*.py') and/or search their contents with a regex pattern. "
        "Without pattern it lists matching file paths; with pattern it returns path:line: text.",
        obj(
            {
                "pattern": {"type": "string", "description": "Regex to search for inside files"},
                "glob": {"type": "string", "description": "File name filter, e.g. '*.py'", "default": "*"},
                "path": {"type": "string", "description": "Folder to search", "default": "."},
                "case_sensitive": {"type": "boolean", "default": False},
            },
        ),
        "read",
        search_files,
    )
]
