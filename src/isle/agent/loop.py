"""The agent loop: plan, call tools, read results, retry on errors, stop when done.

One "step" is one model reply. After each reply:
  * no tool calls      -> the task is done (or the model asked you something)
  * tool calls         -> each is checked by the guard, permission-checked, run,
                          and its result goes back to the model for the next step
Safety nets for a weaker model: a step cap, a limit on errors in a row, loop
detection (the same call over and over), and automatic context compaction.
"""

from __future__ import annotations

import asyncio
import json
import platform
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from ..config import AgentConfig
from ..permissions import check as check_permission
from ..providers.base import Completion, Provider, TextDelta, ThinkingDelta, complete
from ..tools.base import Tool, ToolContext, ToolResult
from .context import (
    IMAGE_TOKENS,
    SUMMARY_PROMPT,
    TokenCounter,
    content_text,
    durable_facts,
    new_facts,
    rough_tokens,
    split_point,
    to_model,
    transcript,
    without_durable,
)
from .effort import BUDGET_PROMPT, VERIFY_PROMPT, Effort, get_effort
from .guard import check_call

Emit = Callable[[dict[str, Any]], Awaitable[None]]
AskPermission = Callable[[dict[str, Any]], Awaitable[bool]]

ATTACH_MARK = "Attached files (saved in the working folder):"
NOTE_MARK = "[Isle note, not from the user: the current state of this task]"

SYSTEM_PROMPT = """You are Isle, a careful and capable assistant running fully offline on the user's Mac.
You help with coding, writing, analysis and everyday tasks, and you can act through tools.

How to work:
- For a task with several steps, first write a short plan with todo_write, then work through it,
  updating the plan as steps finish.
- Use tools to look before you change things: read files before editing them, search instead of guessing.
- When you need to look at several files or searches, request those read-only calls together in one
  reply: they run in parallel.
- Call tools with exactly one JSON object of arguments that matches the tool's schema.
- Prefer edit_file for small changes; copy old_string exactly from read_file output (without line numbers).
- After changing code, run it or its tests to check your work. If a tool returns an error, read it,
  fix the cause, and try again differently. Never repeat the exact same failing call.
- Keep shell commands short-lived; do not start servers that never exit.
- When the task is complete, stop calling tools and reply with a brief summary of what you did.
- If something is ambiguous or risky, ask the user instead of guessing.
- Write answers in clear Markdown. Use fenced code blocks with a language tag.
"""


@dataclass
class Conversation:
    """The messages of one chat plus its compaction state. Persists through `on_change` if given."""

    id: str
    workdir: Path
    mode: str = "ask"
    project_id: str | None = None
    messages: list[dict[str, Any]] = field(default_factory=list)
    summary: str = ""
    context_start: int = 0
    todos: list[dict[str, Any]] = field(default_factory=list)
    on_append: Callable[[dict[str, Any]], object] | None = None
    on_state: Callable[[str, int], None] | None = None

    def add(self, msg: dict[str, Any]) -> dict[str, Any]:
        msg.setdefault("ts", time.time())
        self.messages.append(msg)
        if self.on_append:
            self.on_append(msg)
        return msg

    def set_compaction(self, summary: str, start: int) -> None:
        self.summary, self.context_start = summary, start
        if self.on_state:
            self.on_state(summary, start)


@dataclass
class _Prepared:
    """One tool call after the guard and permission check: ready to run, or already settled."""

    call_id: str
    name: str
    args: Any
    raw_args: str | None = None
    result: ToolResult | None = None  # set when the call must not run (bad call, denied, declined)
    tool: Tool | None = None
    ctx: ToolContext | None = None


@dataclass
class AgentServices:
    memory: Any = None  # storage.Memory
    skills: Any = None  # skills.SkillLibrary
    store: Any = None  # storage.Store
    rules: str = ""  # the "Rules" section for this chat (always in the system prompt)


async def _noop_emit(_: dict[str, Any]) -> None:
    return None


async def _deny_all(_: dict[str, Any]) -> bool:
    return False


class Agent:
    def __init__(
        self,
        provider: Provider,
        tools: list[Tool],
        cfg: AgentConfig | None = None,
        services: AgentServices | None = None,
        emit: Emit | None = None,
        ask_permission: AskPermission | None = None,
        system_prompt: str = SYSTEM_PROMPT,
        is_subagent: bool = False,
        effort: Effort | str | None = None,
    ) -> None:
        self.effort = effort if isinstance(effort, Effort) else get_effort(effort)
        self.provider = provider
        self.tools = {t.name: t for t in tools}
        if self.effort.subagents == 0:
            self.tools.pop("subagent", None)
        self.cfg = cfg or AgentConfig()
        if self.effort.max_steps:
            self.cfg = self.cfg.model_copy(update={"max_steps": self.effort.max_steps})
        self.subagents_used = 0
        self.route_label = ""  # e.g. "Auto → Qwen3.6-35B (tool-heavy task)", shown under each reply
        # Auto mode: an async function giving (provider, release) for a subagent's model
        self.pick_subagent: Callable[[str], Awaitable[tuple[Provider, Callable[[], None]]]] | None = None
        self.services = services or AgentServices()
        self.emit = emit or _noop_emit
        self.ask_permission = ask_permission or _deny_all
        self.system_prompt = system_prompt
        self.is_subagent = is_subagent
        self.counter = TokenCounter()
        self.cancel = asyncio.Event()
        self.last_prompt_tokens = 0

    # ------------------------------------------------------------------ prompt
    def build_system(self, conv: Conversation) -> str:
        """The system prompt. It must stay byte-for-byte the same from step to step: the model
        server reuses its cached work for any prefix it has seen before, so a prompt that changes
        (a clock, the plan, a per-request hint) makes it re-read the whole chat on every step.
        Anything that changes during a chat goes in ``turn_note`` instead, after the messages."""
        parts = [self.system_prompt.strip()]
        parts.append(
            "## Environment\n"
            f"- Working folder: {conv.workdir}\n"
            f"- Date: {datetime.now():%A %d %B %Y}\n"
            f"- System: {platform.system()} {platform.machine()}\n"
            f"- Permission mode: {conv.mode}"
            + (" (read-only: you cannot change files or run commands)" if conv.mode == "readonly" else "")
        )
        if self.services.memory is not None:
            mem = self.services.memory.combined(conv.project_id)
            if mem:
                parts.append(
                    "# Memory (facts saved earlier; trust them unless the user says otherwise)\n" + mem
                )
        if self.services.rules:
            parts.append(self.services.rules)
        if self.services.skills is not None and "load_skill" in self.tools:
            sk = self.services.skills.prompt_section()
            if sk:
                parts.append(sk)
        return "\n\n".join(parts)

    def turn_note(self, conv: Conversation) -> str:
        """What changes during a chat (the current plan, skills that fit the latest request).
        It is sent after the messages, so everything before it stays cached."""
        parts: list[str] = []
        if self.services.skills is not None and "load_skill" in self.tools:
            last = next(
                (
                    m.get("content")
                    for m in reversed(conv.messages)
                    if m.get("role") == "user" and not m.get("internal")
                ),
                "",
            )
            hits = self.services.skills.suggest(last) if isinstance(last, str) and last else []
            if hits:
                names = ", ".join(hits)
                parts.append(f"Skills likely useful for this request: {names} (load it before you start).")
        if conv.todos:
            marks = {"pending": "[ ]", "in_progress": "[~]", "done": "[x]"}
            plan = "\n".join(f"{marks.get(t['status'], '[ ]')} {t['content']}" for t in conv.todos)
            parts.append("Current plan:\n" + plan)
        if not parts:
            return ""
        return NOTE_MARK + "\n" + "\n\n".join(parts)

    def model_messages(self, conv: Conversation) -> list[dict[str, Any]]:
        msgs: list[dict[str, Any]] = [{"role": "system", "content": self.build_system(conv)}]
        if conv.summary:
            msgs.append(
                {
                    "role": "user",
                    "content": "[Summary of the earlier conversation. Older messages were removed to free up "
                    "context; continue the task from here.]\n" + conv.summary,
                }
            )
            tail = [m for m in conv.messages[conv.context_start :] if not m.get("ui_only")]
            if not tail or tail[0].get("role") != "assistant":
                msgs.append(
                    {"role": "assistant", "content": "Understood. I'll continue the task from there."}
                )
        for m in conv.messages[conv.context_start :]:
            if m.get("ui_only"):
                continue
            msgs.append(to_model(m))
        note = self.turn_note(conv)
        if note:
            msgs.append({"role": "user", "content": note})
        return msgs

    def tool_schemas(self, conv: Conversation) -> list[dict[str, Any]]:
        return [t.schema() for t in self.tools.values()]

    def context_usage(self, conv: Conversation) -> dict[str, Any]:
        """Tokens in use, and what they are made of (for the context meter)."""
        r = self.counter.ratio
        tok = lambda text: int(len(text) / 3.5 * r)  # noqa: E731
        system_full = self.build_system(conv) + self.turn_note(conv)
        memory = self.services.memory.combined(conv.project_id) if self.services.memory is not None else ""
        tools = json.dumps(self.tool_schemas(conv)) if self.tools else ""
        messages, attachments = 0, 0
        for m in conv.messages[conv.context_start :]:
            if m.get("ui_only"):
                continue
            body = content_text(m.get("content"))
            if isinstance(m.get("content"), list):
                attachments += IMAGE_TOKENS * sum(1 for c in m["content"] if c.get("type") == "image_url")
            if m.get("tool_calls"):
                body += json.dumps(m["tool_calls"])
            cut = body.find(ATTACH_MARK) if m.get("role") == "user" else -1
            if cut >= 0:
                attachments += tok(body[cut:])
                body = body[:cut]
            messages += tok(body) + int(16 / 3.5 * r)
        parts = {
            "system": max(0, tok(system_full) - tok(memory)),
            "memory": tok(memory),
            "tools": tok(tools),
            "summary": tok(conv.summary) if conv.summary else 0,
            "messages": messages,
            "attachments": attachments,
        }
        return {"used": sum(parts.values()), "window": self.provider.context_window, "parts": parts}

    # -------------------------------------------------------------- compaction
    async def maybe_compact(self, conv: Conversation, force: bool = False) -> bool:
        window = self.provider.context_window
        used = self.counter.estimate(self.model_messages(conv), self.tool_schemas(conv))
        if not force and used < self.cfg.compact_at * window:
            return False
        cut = split_point(conv.messages, conv.context_start, self.cfg.keep_recent_messages)
        if cut <= conv.context_start:
            return False
        old = [m for m in conv.messages[conv.context_start : cut] if not m.get("ui_only")]
        await self.emit({"type": "status", "text": "Context is getting full: summarizing older messages…"})
        if conv.summary:
            merge = (
                "Below is the summary so far, then the newer conversation. Write ONE updated summary that "
                "merges both: keep everything still true, update what changed, and never drop the goal."
            )
            previous = f"Summary so far:\n{conv.summary}\n"
        else:
            merge, previous = "", ""
        prompt = SUMMARY_PROMPT.format(merge=merge, previous=previous, transcript=transcript(old))
        # Keep the summarization request itself inside the window.
        max_chars = int(window * 3.5 * 0.6)
        if len(prompt) > max_chars:
            prompt = prompt[: max_chars // 2] + "\n…\n" + prompt[-max_chars // 2 :]
        try:
            result = await complete(
                self.provider,
                [
                    {"role": "system", "content": "You write concise, factual summaries."},
                    {"role": "user", "content": prompt},
                ],
                max_tokens=1000,
                temperature=0.2,
                extra={"chat_template_kwargs": {"enable_thinking": False}},
            )
            raw = result.text.strip()
        except Exception:
            raw = ""
        if not raw:
            # The model could not summarize: keep the old summary and a plain excerpt, never lose the goal.
            raw = (conv.summary + "\n\n" if conv.summary else "") + transcript(old, limit=200)[-4000:]
        facts = durable_facts(raw)
        summary = without_durable(raw) or raw
        saved = self._save_durable(conv, facts)
        conv.set_compaction(summary, cut)
        conv.add(
            {
                "role": "assistant",
                "ui_only": True,
                "kind": "compaction",
                "content": "",
                "summary": summary,
                "saved_facts": saved,
            }
        )
        await self.emit({"type": "compacted", "summary": summary, "context_start": cut, "saved_facts": saved})
        await self.emit({"type": "usage", **self.context_usage(conv)})
        return True

    def _save_durable(self, conv: Conversation, facts: list[str]) -> list[str]:
        """Facts worth keeping go into the project's memory (never duplicated). Chats outside a
        project don't write to memory on their own."""
        mem = self.services.memory
        if not facts or mem is None or not conv.project_id or self.is_subagent:
            return []
        fresh = new_facts(facts, mem.read(conv.project_id))
        for f in fresh:
            mem.append(f, conv.project_id)
        return fresh

    # -------------------------------------------------------------------- run
    async def run(
        self,
        conv: Conversation,
        user_text: str | None = None,
        parts: list[dict[str, Any]] | None = None,
        meta: dict[str, Any] | None = None,
    ) -> str:
        """Run until the model stops calling tools. Returns the final assistant text.
        ``parts`` are extra content parts (pictures for a model that can see); ``meta`` is kept
        on the message for the chat view only."""
        self.cancel.clear()
        if user_text is not None:
            content: Any = [{"type": "text", "text": user_text}, *parts] if parts else user_text
            conv.add({"role": "user", "content": content, **(meta or {})})
        steps = 0
        errors_in_row = 0
        recent: list[str] = []
        loop_warned = False
        empty_retries = 0
        final_text = ""
        verified = False

        while True:
            if self.cancel.is_set():
                await self.emit({"type": "stopped"})
                return final_text
            if steps >= self.cfg.max_steps:
                msg = f"Stopped after {steps} steps (the step limit). Say 'continue' to keep going."
                conv.add({"role": "assistant", "content": msg, "notice": True})
                await self.emit({"type": "error", "text": msg})
                return msg

            await self.maybe_compact(conv)
            messages = self.model_messages(conv)
            schemas = self.tool_schemas(conv)
            raw_est = int(self.counter.estimate(messages, schemas) / self.counter.ratio)
            await self.emit({"type": "usage", **self.context_usage(conv)})

            comp = await self._call_model(messages, schemas)
            if comp is None:  # stopped or failed (already reported)
                return final_text
            steps += 1
            if comp.usage and comp.usage.prompt_tokens:
                self.counter.calibrate(raw_est, comp.usage.prompt_tokens)
                self.last_prompt_tokens = comp.usage.prompt_tokens
                live = self.context_usage(conv)
                live["used"] = comp.usage.prompt_tokens + comp.usage.completion_tokens
                await self.emit({"type": "usage", **live})

            calls = list(comp.tool_calls)
            if not calls:
                promoted = self._json_text_call(comp.text)
                if promoted:
                    calls = [promoted]
                    comp.text = ""

            assistant: dict[str, Any] = {"role": "assistant", "content": comp.text}
            if self.route_label:
                assistant["via"] = self.route_label
            if comp.thinking:
                assistant["thinking"] = comp.thinking
            if calls:
                assistant["tool_calls"] = [
                    {"id": c.id, "type": "function", "function": {"name": c.name, "arguments": c.arguments}}
                    for c in calls
                ]
            conv.add(assistant)
            await self.emit({"type": "assistant_done", "text": comp.text})

            if not calls:
                if not comp.text.strip() and empty_retries < 1:
                    empty_retries += 1
                    conv.add(
                        {
                            "role": "user",
                            "internal": True,
                            "content": "[Isle] Your last reply was empty. Continue the task, or summarize "
                            "what you did if it is finished.",
                        }
                    )
                    continue
                if comp.finish_reason == "length":
                    conv.add(
                        {
                            "role": "user",
                            "internal": True,
                            "content": "[Isle] Your reply was cut off by the length limit. "
                            "Continue exactly where you stopped.",
                        }
                    )
                    continue
                if self.effort.verify and not verified and steps > 1 and not self.is_subagent:
                    verified = True
                    conv.add({"role": "user", "internal": True, "content": VERIFY_PROMPT})
                    await self.emit({"type": "status", "text": "Checking the work before finishing…"})
                    continue
                final_text = comp.text
                await self.emit({"type": "done", "steps": steps})
                return final_text

            for batch in self._batches(calls):
                if self.cancel.is_set():
                    for call in batch:
                        conv.add(
                            {
                                "role": "tool",
                                "tool_call_id": call.id,
                                "name": call.name,
                                "content": "Stopped by the user before this ran.",
                                "is_error": True,
                            }
                        )
                    continue
                for ok in await self._handle_batch(conv, batch, recent):
                    errors_in_row = 0 if ok else errors_in_row + 1

            if self.cancel.is_set():
                await self.emit({"type": "stopped"})
                return final_text

            # Loop detection: the same call (same tool, same arguments) again and again.
            if (
                len(recent) >= self.cfg.loop_repeat_limit
                and len(set(recent[-self.cfg.loop_repeat_limit :])) == 1
            ):
                if loop_warned:
                    msg = "Stopped: the model kept repeating the same action. Try rephrasing the request."
                    conv.add({"role": "assistant", "content": msg, "notice": True})
                    await self.emit({"type": "error", "text": msg})
                    return msg
                loop_warned = True
                recent.clear()
                conv.add(
                    {
                        "role": "user",
                        "internal": True,
                        "content": "[Isle] You have made the same tool call several times with the same "
                        "result. Stop repeating it. Try a different approach, or explain what is "
                        "blocking you.",
                    }
                )
                await self.emit(
                    {"type": "status", "text": "Loop detected: nudging the model to change approach."}
                )

            if errors_in_row >= self.cfg.max_consecutive_errors:
                msg = f"Stopped after {errors_in_row} failed tool calls in a row."
                conv.add({"role": "assistant", "content": msg, "notice": True})
                await self.emit({"type": "error", "text": msg})
                return msg

    async def _call_model(
        self, messages: list[dict[str, Any]], schemas: list[dict[str, Any]]
    ) -> Completion | None:
        eff = self.effort
        thinking_on = eff.thinking
        budget_chars = int(eff.thinking_budget * 3.5) if eff.thinking and eff.thinking_budget else 0
        for attempt in range(3):
            final: Completion | None = None
            stream_task: asyncio.Task[Completion | None] | None = None
            extra = (
                {"chat_template_kwargs": {"enable_thinking": thinking_on}} if thinking_on is not None else {}
            )
            started = time.monotonic()
            first: list[float] = []
            over_budget = False

            async def consume(
                messages: list[dict[str, Any]], extra: dict[str, Any], first: list[float], budget_chars: int
            ) -> Completion | None:
                nonlocal over_budget
                done: Completion | None = None
                thought = 0
                stream = self.provider.stream(messages, schemas or None, extra=extra)
                async for ev in stream:
                    if not first and isinstance(ev, TextDelta | ThinkingDelta):
                        first.append(time.monotonic())
                    if isinstance(ev, TextDelta):
                        await self.emit({"type": "text", "delta": ev.text})
                    elif isinstance(ev, ThinkingDelta):
                        thought += len(ev.text)
                        await self.emit({"type": "thinking", "delta": ev.text})
                        if budget_chars and thought > budget_chars:
                            over_budget = True
                            break
                    elif isinstance(ev, Completion):
                        done = ev
                return done

            stream_task = asyncio.create_task(consume(messages, extra, first, budget_chars))
            cancel_wait = asyncio.create_task(self.cancel.wait())
            try:
                finished, _ = await asyncio.wait(
                    {stream_task, cancel_wait}, return_when=asyncio.FIRST_COMPLETED
                )
                if cancel_wait in finished:
                    stream_task.cancel()
                    await self.emit({"type": "stopped"})
                    return None
                final = stream_task.result()
                if over_budget:
                    # Out of thinking budget: ask for the answer, with thinking off.
                    await self.emit({"type": "status", "text": "Thinking budget reached: answering now."})
                    messages = [*messages, {"role": "user", "content": BUDGET_PROMPT}]
                    thinking_on, budget_chars = False, 0
                    continue
                final = final or Completion()
                await self._report_call(final, started, first[0] if first else None)
                return final
            except Exception as e:
                if attempt == 2:
                    await self.emit({"type": "error", "text": f"Model request failed: {e}"})
                    return None
                await self.emit({"type": "status", "text": f"Model request failed ({e}); retrying…"})
                await asyncio.sleep(1.5 * (attempt + 1))
            finally:
                cancel_wait.cancel()
        return None

    async def _report_call(self, comp: Completion, started: float, first: float | None) -> None:
        """One line of token statistics per model call (saved by the app)."""
        end = time.monotonic()
        u = comp.usage
        completion = u.completion_tokens if u else 0
        reasoning = (u.reasoning_tokens if u else 0) or int(len(comp.thinking) / 3.5)
        gen_time = end - (first or started)
        await self.emit(
            {
                "type": "model_call",
                "model": getattr(self.provider, "name", ""),
                "effort": self.effort.name,
                "subagent": self.is_subagent,
                "prompt_tokens": u.prompt_tokens if u else 0,
                "completion_tokens": completion,
                "reasoning_tokens": reasoning,
                "ttft": round((first - started), 3) if first else None,
                "duration": round(end - started, 3),
                "tokens_per_sec": round(completion / gen_time, 1) if completion and gen_time > 0 else None,
            }
        )

    def _json_text_call(self, text: str):  # -> ToolCall | None
        """A model sometimes writes a call as plain JSON text. Treat it as a call if it clearly is one."""
        from ..providers.base import ToolCall

        s = text.strip()
        if s.startswith("```"):
            s = s.strip("`").removeprefix("json").strip()
        if not (s.startswith("{") and s.endswith("}")):
            return None
        try:
            data = json.loads(s)
        except json.JSONDecodeError:
            return None
        name = data.get("name") or data.get("tool")
        if not isinstance(name, str) or name not in self.tools:
            return None
        args = data.get("arguments", data.get("parameters", data.get("args", {})))
        return ToolCall(
            id="call_" + uuid.uuid4().hex[:10],
            name=name,
            arguments=args if isinstance(args, str) else json.dumps(args),
        )

    def _is_parallel_safe(self, name: str) -> bool:
        """Read-only tools that only look (read_file, search_files, read-only MCP tools) can run
        side by side. Anything that writes, runs code or changes the agent's state runs alone."""
        tool = self.tools.get(name)
        return tool is not None and tool.kind == "read" and tool.policy != "ask"

    def _batches(self, calls: list[Any]) -> list[list[Any]]:
        """Split one reply's calls into runs: consecutive read-only calls share a batch (run in
        parallel), every other call is a batch of its own. Order is kept."""
        limit = max(1, self.cfg.parallel_read_tools)
        out: list[list[Any]] = []
        for call in calls:
            if (
                limit > 1
                and out
                and len(out[-1]) < limit
                and self._is_parallel_safe(call.name)
                and all(self._is_parallel_safe(c.name) for c in out[-1])
            ):
                out[-1].append(call)
            else:
                out.append([call])
        return out

    async def _handle_batch(self, conv: Conversation, batch: list[Any], recent: list[str]) -> list[bool]:
        """Run a batch of calls. A batch of one is the normal path. A batch of read-only calls is
        checked one by one (so any permission question is asked in order), then run concurrently,
        and the results are recorded in the order the model asked for them."""
        if len(batch) == 1:
            c = batch[0]
            _, ok = await self._handle_call(conv, c.id, c.name, c.arguments, recent)
            return [ok]
        prepared = [await self._prepare_call(conv, c.id, c.name, c.arguments) for c in batch]
        await self.emit({"type": "status", "text": f"Running {len(batch)} read-only tools in parallel…"})

        async def run_one(p: _Prepared) -> tuple[ToolResult, float]:
            if p.result is not None:
                return p.result, 0.0
            assert p.tool is not None and p.ctx is not None
            return await self._execute(p.tool, p.args, p.ctx)

        outcomes = await asyncio.gather(*(run_one(p) for p in prepared))
        oks: list[bool] = []
        for p, (result, elapsed) in zip(prepared, outcomes, strict=True):
            await self._record(conv, p.call_id, p.name, p.args, result, recent, p.raw_args, elapsed=elapsed)
            oks.append(not result.is_error)
        return oks

    async def _handle_call(
        self, conv: Conversation, call_id: str, name: str, raw_args: str, recent: list[str]
    ) -> tuple[ToolResult, bool]:
        p = await self._prepare_call(conv, call_id, name, raw_args)
        if p.result is not None:
            rec = await self._record(conv, call_id, p.name, p.args, p.result, recent, p.raw_args)
            return rec, False
        assert p.tool is not None and p.ctx is not None
        result, elapsed = await self._execute(p.tool, p.args, p.ctx)
        if p.tool.name == "todo_write" and result.data:
            conv.todos = result.data.get("todos", [])
        return await self._record(
            conv, call_id, p.tool.name, p.args, result, recent, elapsed=elapsed
        ), not result.is_error

    async def _prepare_call(self, conv: Conversation, call_id: str, name: str, raw_args: str) -> _Prepared:
        """Guard, permission check and (if needed) the user's approval, without running the tool.
        Returns either a ready-to-run call or the error result to record instead."""
        g = check_call(name, raw_args, self.tools)
        await self.emit(
            {
                "type": "tool_call",
                "id": call_id,
                "name": g.tool.name if g.tool else name,
                "args": g.args if g.ok else raw_args,
                "repairs": g.repairs,
            }
        )
        if not g.ok or g.tool is None:
            result = ToolResult(f"Error: {g.error} Fix the call and try again.", is_error=True)
            return _Prepared(call_id, name, g.args, raw_args, result=result)

        tool, args = g.tool, g.args
        ctx = ToolContext(
            workdir=conv.workdir,
            chat_id=conv.id,
            project_id=conv.project_id,
            timeout_s=self.cfg.shell_timeout_s,
            sandbox=self.cfg.sandbox,
            services={
                "memory": self.services.memory,
                "skills": self.services.skills,
                "store": self.services.store if not self.is_subagent else None,
                "run_subagent": None if self.is_subagent else self._run_subagent,
                "parent_call_id": call_id,
                "conversation": conv,
            },
        )
        verdict = check_permission(conv.mode, tool, args, ctx)
        if verdict.decision == "deny":
            result = ToolResult(f"Not allowed: {verdict.reason}", is_error=True)
            return _Prepared(call_id, tool.name, args, result=result)
        if verdict.decision == "ask":
            approved = await self.ask_permission(
                {
                    "call_id": call_id,
                    "tool": tool.name,
                    "args": args,
                    "reason": verdict.reason,
                    "destructive": verdict.destructive,
                }
            )
            if not approved:
                result = ToolResult(
                    "The user declined this action. Do not retry it; ask the user what they "
                    "would like instead, or choose another way.",
                    is_error=True,
                )
                return _Prepared(call_id, tool.name, args, result=result)
        return _Prepared(call_id, tool.name, args, tool=tool, ctx=ctx)

    async def _execute(self, tool: Tool, args: dict[str, Any], ctx: ToolContext) -> tuple[ToolResult, float]:
        """Run one approved call; the stop button cancels it. Returns (result, seconds)."""
        run_task: asyncio.Future[ToolResult] = asyncio.ensure_future(tool.run(args, ctx))
        cancel_wait = asyncio.create_task(self.cancel.wait())
        started = time.monotonic()
        try:
            waiters: set[asyncio.Future[Any]] = {run_task, cancel_wait}
            finished, _ = await asyncio.wait(waiters, return_when=asyncio.FIRST_COMPLETED)
            if cancel_wait in finished:
                run_task.cancel()
                result = ToolResult("Stopped by the user while running.", is_error=True)
            else:
                result = run_task.result()
        except Exception as e:
            result = ToolResult(f"Error while running {tool.name}: {type(e).__name__}: {e}", is_error=True)
        finally:
            cancel_wait.cancel()
        return result, time.monotonic() - started

    async def _record(
        self,
        conv: Conversation,
        call_id: str,
        name: str,
        args: Any,
        result: ToolResult,
        recent: list[str],
        raw_args: str | None = None,
        elapsed: float = 0.0,
    ) -> ToolResult:
        recent.append(name + json.dumps(args, sort_keys=True, default=str) + str(result.is_error))
        msg: dict[str, Any] = {
            "role": "tool",
            "tool_call_id": call_id,
            "name": name,
            "content": result.output,
            "is_error": result.is_error,
            "args": args,
            "elapsed": round(elapsed, 2),
        }
        if result.diff:
            msg["diff"] = result.diff
        if result.data:
            msg["data"] = result.data
        conv.add(msg)
        await self.emit(
            {
                "type": "tool_result",
                "id": call_id,
                "name": name,
                "output": result.output,
                "is_error": result.is_error,
                "diff": result.diff,
                "data": result.data,
                "elapsed": round(elapsed, 2),
            }
        )
        return result

    # --------------------------------------------------------------- subagents
    async def _run_subagent(self, task: str, allow_changes: bool, parent_ctx: ToolContext) -> str:
        if self.subagents_used >= self.effort.subagents:
            return (
                f"Subagent limit reached for {self.effort.name} effort ({self.effort.subagents}). "
                "Do this part yourself."
            )
        self.subagents_used += 1
        parent_conv: Conversation = parent_ctx.services["conversation"]
        parent_id = parent_ctx.services.get("parent_call_id")
        allowed = [
            t
            for t in self.tools.values()
            if t.name != "subagent"
            and t.name != "todo_write"
            and (allow_changes or t.kind == "read" or t.name == "load_skill")
        ]

        async def forward(ev: dict[str, Any]) -> None:
            if ev["type"] in ("tool_call", "tool_result", "status", "usage", "model_call", "compacted"):
                await self.emit({"type": "subagent", "parent": parent_id, "event": ev})

        provider, release = self.provider, None
        if self.pick_subagent is not None:
            try:
                provider, release = await self.pick_subagent(task)
            except Exception as e:  # no room or no model: the main model does it
                await self.emit({"type": "status", "text": f"Subagent uses the main model ({e})."})
                provider, release = self.provider, None
        sub = Agent(
            provider,
            allowed,
            self.cfg,
            AgentServices(
                memory=self.services.memory, skills=self.services.skills, rules=self.services.rules
            ),
            emit=forward,
            ask_permission=self.ask_permission,
            system_prompt=SYSTEM_PROMPT
            + "\nYou are a subagent. Do the task you are given, then reply with a "
            "concise summary of what you found or did (paths, facts, results). The summary is all the main "
            "agent will see.",
            is_subagent=True,
            effort=Effort(
                self.effort.name,
                self.effort.thinking,
                self.effort.thinking_budget,
                min(self.cfg.subagent_max_steps, self.effort.max_steps),
                False,
                0,
            ),
        )
        sub.cancel = self.cancel  # the stop button stops subagents too
        conv = Conversation(
            id=parent_conv.id + "-sub",
            workdir=parent_conv.workdir,
            mode=parent_conv.mode if allow_changes else "readonly",
            project_id=parent_conv.project_id,
        )
        try:
            answer = await sub.run(conv, task)
        finally:
            if release is not None:
                release()
        steps = sum(1 for m in conv.messages if m["role"] == "assistant")
        return f"Subagent finished in {steps} steps.\n\n{answer or '(no summary returned)'}"


def estimate_messages_tokens(messages: list[dict[str, Any]]) -> int:
    return rough_tokens(messages)
