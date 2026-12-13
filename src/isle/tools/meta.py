"""Tools that work on the agent itself: the plan, memory, skills and subagents."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from .base import Tool, ToolContext, ToolResult, obj

STATUSES = ["pending", "in_progress", "done"]


async def todo_write(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    items = []
    for it in args.get("todos") or []:
        if isinstance(it, str):
            it = {"content": it, "status": "pending"}
        status = it.get("status", "pending")
        if status not in STATUSES:
            status = "done" if status in ("completed", "complete", "finished") else "pending"
        items.append({"content": str(it.get("content", "")).strip(), "status": status})
    store = ctx.services.get("store")
    if store and ctx.chat_id:
        store.update_chat(ctx.chat_id, todos=items)
    marks = {"pending": "[ ]", "in_progress": "[~]", "done": "[x]"}
    text = "\n".join(f"{marks[i['status']]} {i['content']}" for i in items) or "(empty plan)"
    return ToolResult("Plan updated:\n" + text, data={"todos": items})


async def remember(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    memory = ctx.services.get("memory")
    if memory is None:
        return ToolResult("Memory is not available.", is_error=True)
    scope = args.get("scope") or ("project" if ctx.project_id else "global")
    if scope == "project" and ctx.project_id:
        memory.append(args["note"], ctx.project_id)
        return ToolResult("Saved to project memory.")
    memory.append(args["note"], None)
    if scope == "project":  # no project for this chat: say where it really went
        return ToolResult("Saved to global memory (this chat is not in a project).")
    return ToolResult("Saved to global memory.")


async def load_skill(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    skills = ctx.services.get("skills")
    if skills is None:
        return ToolResult("Skills are not available.", is_error=True)
    skill = skills.get(args["name"])
    if skill is None:
        names = ", ".join(s.name for s in skills.list()) or "none"
        return ToolResult(f"No skill named {args['name']!r}. Available: {names}", is_error=True)
    return ToolResult(f"# Skill: {skill.name}\n\n{skill.body}")


async def search_chats(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    store = ctx.services.get("store")
    if store is None:
        return ToolResult("Chat search is not available here.", is_error=True)
    limit = max(1, min(int(args.get("limit") or 8), 20))
    scope = ctx.project_id if args.get("this_project_only") else None
    hits = store.search_messages(
        args["query"], limit=limit, exclude_chat=ctx.chat_id or None, project_id=scope
    )
    if not hits:
        return ToolResult(f"No earlier chats mention {args['query']!r}.")
    lines = []
    for h in hits:
        when = datetime.fromtimestamp(h["updated"]).strftime("%d %b %Y")
        who = {"user": "user", "assistant": "you"}.get(h["role"], "chat")
        snippet = " ".join(str(h["snippet"]).split())
        lines.append(f'- "{h["title"]}" ({when}, {who}): {snippet}')
    return ToolResult(f"{len(hits)} matches in earlier chats, best first:\n" + "\n".join(lines))


async def subagent(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    runner = ctx.services.get("run_subagent")
    if runner is None:
        return ToolResult("Subagents are not available here.", is_error=True)
    summary = await runner(args["task"], bool(args.get("allow_changes")), ctx)
    return ToolResult(summary)


TOOLS = [
    Tool(
        "todo_write",
        "Write or update your step-by-step plan for this task. Send the whole list each time. "
        "Use it for any task with 3 or more steps; mark one step in_progress at a time.",
        obj(
            {
                "todos": {
                    "type": "array",
                    "items": obj(
                        {"content": {"type": "string"}, "status": {"type": "string", "enum": STATUSES}},
                        ["content", "status"],
                    ),
                }
            },
            ["todos"],
        ),
        "meta",
        todo_write,
    ),
    Tool(
        "remember",
        "Save a short, lasting fact to memory (user preferences, project facts). Not for temporary notes.",
        obj(
            {
                "note": {"type": "string"},
                "scope": {"type": "string", "enum": ["project", "global"]},
            },
            ["note"],
        ),
        "meta",
        remember,
    ),
    Tool(
        "load_skill",
        "Load the full instructions of a skill listed in your system prompt when it fits the task.",
        obj({"name": {"type": "string"}}, ["name"]),
        "meta",
        load_skill,
    ),
    Tool(
        "search_chats",
        "Search the user's earlier chats in Isle by keywords (what was decided, said or made before). "
        "Use it when the user refers to a past conversation. Returns matching snippets with chat titles.",
        obj(
            {
                "query": {"type": "string", "description": "A few distinctive keywords"},
                "limit": {"type": "integer", "default": 8},
                "this_project_only": {"type": "boolean", "default": False},
            },
            ["query"],
        ),
        "read",
        search_chats,
    ),
    Tool(
        "subagent",
        "Hand a focused task (research, reading many files, a self-contained fix) to a helper with a "
        "fresh context. It returns a short summary. Give it everything it needs in the task text.",
        obj(
            {
                "task": {"type": "string", "description": "Complete, self-contained instructions"},
                "allow_changes": {
                    "type": "boolean",
                    "default": False,
                    "description": "Let it write files and run commands (follows this chat's permissions)",
                },
            },
            ["task"],
        ),
        "meta",
        subagent,
    ),
]
