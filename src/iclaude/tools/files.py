"""Read, write and edit files. Every change returns a unified diff for the UI."""

from __future__ import annotations

import difflib
from pathlib import Path
from typing import Any

from .base import Tool, ToolContext, ToolResult, obj

MAX_READ_CHARS = 60_000


def make_diff(path: str, before: str, after: str) -> str:
    return "".join(
        difflib.unified_diff(
            before.splitlines(keepends=True),
            after.splitlines(keepends=True),
            fromfile=f"a/{path}",
            tofile=f"b/{path}",
        )
    )


def _rel(p: Path, ctx: ToolContext) -> str:
    try:
        return str(p.relative_to(ctx.workdir.resolve()))
    except ValueError:
        return str(p)


async def read_file(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    p = ctx.resolve(args["path"])
    if not p.exists():
        return ToolResult(f"File not found: {args['path']}", is_error=True)
    if p.is_dir():
        entries = sorted(x.name + ("/" if x.is_dir() else "") for x in p.iterdir())
        return ToolResult(f"{args['path']} is a folder. Contents:\n" + "\n".join(entries[:500]))
    try:
        text = p.read_text()
    except UnicodeDecodeError:
        return ToolResult(f"{args['path']} is a binary file ({p.stat().st_size} bytes).", is_error=True)
    lines = text.splitlines()
    offset = max(int(args.get("offset") or 1), 1)
    limit = int(args.get("limit") or 2000)
    chunk = lines[offset - 1 : offset - 1 + limit]
    body = "\n".join(f"{i:>5}\t{line}" for i, line in enumerate(chunk, start=offset))
    if len(body) > MAX_READ_CHARS:
        body = body[:MAX_READ_CHARS] + "\n… (truncated; use offset/limit to read more)"
    more = len(lines) - (offset - 1 + len(chunk))
    if more > 0:
        body += f"\n… {more} more lines (use offset={offset + len(chunk)})"
    return ToolResult(body or "(empty file)")


async def write_file(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    p = ctx.resolve(args["path"])
    before = p.read_text() if p.exists() and p.is_file() else ""
    p.parent.mkdir(parents=True, exist_ok=True)
    content = args["content"]
    p.write_text(content)
    rel = _rel(p, ctx)
    verb = "Updated" if before else "Created"
    return ToolResult(
        f"{verb} {rel} ({len(content.splitlines())} lines).", diff=make_diff(rel, before, content)
    )


async def edit_file(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    p = ctx.resolve(args["path"])
    if not p.exists():
        return ToolResult(f"File not found: {args['path']}. Use write_file to create it.", is_error=True)
    before = p.read_text()
    old, new = args["old_string"], args["new_string"]
    if old == new:
        return ToolResult("old_string and new_string are identical; nothing to change.", is_error=True)
    count = before.count(old)
    if count == 0:
        # Help a weaker model: show the closest matching lines.
        close = difflib.get_close_matches(
            old.strip().splitlines()[0] if old.strip() else old, before.splitlines(), n=3, cutoff=0.5
        )
        hint = ("\nClosest lines in the file:\n" + "\n".join(close)) if close else ""
        return ToolResult(
            f"old_string was not found in {args['path']}. Read the file and copy the text exactly.{hint}",
            is_error=True,
        )
    if count > 1 and not args.get("replace_all"):
        return ToolResult(
            f"old_string appears {count} times. Add more surrounding lines to make it unique, "
            "or set replace_all to true.",
            is_error=True,
        )
    after = before.replace(old, new) if args.get("replace_all") else before.replace(old, new, 1)
    p.write_text(after)
    rel = _rel(p, ctx)
    return ToolResult(f"Edited {rel}.", diff=make_diff(rel, before, after))


TOOLS = [
    Tool(
        "read_file",
        "Read a text file (with line numbers) or list a folder. Paths are relative to the working folder.",
        obj(
            {
                "path": {"type": "string", "description": "File or folder path"},
                "offset": {"type": "integer", "description": "First line to read (1-based)", "default": 1},
                "limit": {"type": "integer", "description": "Max lines to read", "default": 2000},
            },
            ["path"],
        ),
        "read",
        read_file,
    ),
    Tool(
        "write_file",
        "Create a file or replace its whole content. Prefer edit_file for small changes.",
        obj(
            {
                "path": {"type": "string"},
                "content": {"type": "string", "description": "The full new content"},
            },
            ["path", "content"],
        ),
        "write",
        write_file,
    ),
    Tool(
        "edit_file",
        "Replace an exact snippet in a file. old_string must match the file exactly and be unique.",
        obj(
            {
                "path": {"type": "string"},
                "old_string": {"type": "string", "description": "Exact text to replace"},
                "new_string": {"type": "string", "description": "Replacement text"},
                "replace_all": {"type": "boolean", "default": False},
            },
            ["path", "old_string", "new_string"],
        ),
        "write",
        edit_file,
    ),
]
