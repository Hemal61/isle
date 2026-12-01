"""Who may do what.

Three modes:
  ask       ask before every write or command
  auto      auto-approve anything that stays inside the chat's working folder
  readonly  only tools that look; everything else is refused

Destructive actions always ask, whatever the mode.
"""

from __future__ import annotations

import re
import shlex
from dataclasses import dataclass
from typing import Any, Literal

from .tools.base import Tool, ToolContext

Decision = Literal["allow", "ask", "deny"]

DESTRUCTIVE_PATTERNS = [
    r"\brm\b",
    r"\brmdir\b",
    r"\bunlink\b",
    r"\bshred\b",
    r"\bmkfs",
    r"\bdd\b",
    r"\bsudo\b",
    r"\bchmod\s+-R\b",
    r"\bchown\b",
    r"\bkill(all)?\b",
    r"\bgit\s+(reset\s+--hard|clean|push\s+(-f|--force)|branch\s+-D|checkout\s+--\s|restore\b)",
    r"\bfind\b.*-delete",
    r"\bmv\b",
    r">\s*/",  # redirect into an absolute path
    r"\bcurl\b.*\|\s*(ba|z)?sh",
    r"\bdiskutil\b",
    r"\blaunchctl\b",
    r"\bbrew\s+(uninstall|remove)",
    r"\b(pip|uv|npm|brew)\s+(install|add)\b",  # installs always ask
]


@dataclass
class Verdict:
    decision: Decision
    reason: str
    destructive: bool = False


def is_destructive_command(command: str) -> bool:
    return any(re.search(p, command) for p in DESTRUCTIVE_PATTERNS)


def _command_leaves_folder(command: str, ctx: ToolContext) -> bool:
    try:
        parts = shlex.split(command)
    except ValueError:
        return True
    for part in parts:
        if part.startswith(("/", "~", "..")) and not part.startswith(("/dev/null", "/tmp")):
            p = ctx.resolve(part)
            if not ctx.inside(p):
                return True
    return False


def classify(tool: Tool, args: dict[str, Any], ctx: ToolContext) -> tuple[bool, bool]:
    """Return (destructive, outside_folder) for one call."""
    if tool.kind in ("read", "meta"):
        return False, False
    if tool.remote or tool.destructive:
        # Remote MCP tools send data off this Mac, so even auto mode asks (you can pick
        # "always allow" for the chat). A tool that says it is destructive always asks.
        return tool.destructive, tool.remote
    if tool.name in ("write_file", "edit_file"):
        p = ctx.resolve(str(args.get("path", "")))
        outside = not ctx.inside(p)
        # Writing outside the working folder is treated as destructive: it always asks.
        return outside, outside
    if tool.kind == "exec":
        cmd = str(args.get("command") or args.get("code") or "")
        if tool.name == "run_python":
            destructive = bool(
                re.search(r"\b(shutil\.rmtree|os\.remove|os\.unlink|os\.rmdir|subprocess)\b", cmd)
            )
            return destructive, False
        return is_destructive_command(cmd), _command_leaves_folder(cmd, ctx)
    return False, False


def check(mode: str, tool: Tool, args: dict[str, Any], ctx: ToolContext) -> Verdict:
    if tool.policy == "ask":
        if mode == "readonly" and tool.kind not in ("read", "meta"):
            return Verdict("deny", "This chat is read-only. Switch the mode to allow changes.")
        return Verdict("ask", "You set this tool to always ask.", tool.destructive)
    if tool.kind in ("read", "meta"):
        return Verdict("allow", "read-only tool")
    destructive, outside = classify(tool, args, ctx)
    if mode == "readonly":
        return Verdict("deny", "This chat is read-only. Switch the mode to allow changes.", destructive)
    if destructive:
        return Verdict("ask", "Destructive action: always asks.", True)
    if tool.policy == "allow":
        return Verdict("allow", "You allowed this tool.")
    if mode == "auto" and not outside:
        return Verdict("allow", "auto-approved inside the working folder")
    if tool.remote:
        return Verdict("ask", "Remote MCP tool: it sends data to a server on the internet.")
    if outside:
        return Verdict("ask", "Touches files outside the working folder.")
    return Verdict("ask", "Ask mode: every write or command needs approval.")
