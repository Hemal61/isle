"""Everything the running app holds: settings, storage, the model, tools and live agent runs."""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .agent import Agent, AgentServices, Conversation
from .config import Paths, Settings, save_settings
from .mcp_client import MCPManager
from .model_manager import ModelManager
from .providers import OpenAICompatProvider, Provider
from .skills import SkillLibrary
from .storage import Chat, Memory, Store
from .tools import BUILTIN_TOOLS, Tool

APP_DIR = Path(__file__).resolve().parents[2]
BUNDLED_SKILLS = APP_DIR / "skills"


@dataclass
class Run:
    chat_id: str
    agent: Agent
    queue: asyncio.Queue[dict[str, Any] | None]
    task: asyncio.Task[Any] | None = None
    permissions: dict[str, asyncio.Future[bool]] = field(default_factory=dict)
    always_allow: set[str] = field(default_factory=set)
    pending_tools: dict[str, str] = field(default_factory=dict)


class Runtime:
    def __init__(
        self, paths: Paths, settings: Settings, provider: Provider | None = None, manage_model: bool = True
    ) -> None:
        self.paths = paths
        self.settings = settings
        self.store = Store(paths)
        self.memory = Memory(paths)
        self.skills = SkillLibrary(paths.skills, BUNDLED_SKILLS)
        self.mcp = MCPManager(settings.mcp_servers)
        self.model = ModelManager(settings.model, paths.logs)
        self.manage_model = manage_model
        self._fixed_provider = provider
        self.provider: Provider = provider or OpenAICompatProvider(settings.model)
        self.runs: dict[str, Run] = {}
        self._backup_task: asyncio.Task[None] | None = None

    # ---------------------------------------------------------------- lifecycle
    async def startup(self) -> None:
        self.store.backup(self.settings.backup_keep)
        self._backup_task = asyncio.create_task(self._backup_every(30 * 60))
        await self.mcp.start_all()
        if self.manage_model:
            await self.model.start()
        elif self._fixed_provider is not None:
            self.model.status, self.model.detail = "ready", "Test provider."

    async def shutdown(self) -> None:
        for run in list(self.runs.values()):
            run.agent.cancel.set()
        if self._backup_task:
            self._backup_task.cancel()
        with contextlib.suppress(Exception):
            self.store.backup(self.settings.backup_keep)
        await self.mcp.stop_all()
        if self.manage_model:
            await self.model.stop()

    async def _backup_every(self, seconds: int) -> None:
        while True:
            await asyncio.sleep(seconds)
            with contextlib.suppress(Exception):
                self.store.backup(self.settings.backup_keep)

    async def apply_settings(self, new: Settings) -> None:
        model_changed = new.model != self.settings.model
        mcp_changed = new.mcp_servers != self.settings.mcp_servers
        self.settings = new
        save_settings(self.paths, new)
        if model_changed and self._fixed_provider is None:
            if self.manage_model:
                await self.model.stop()
            self.model = ModelManager(new.model, self.paths.logs)
            self.provider = OpenAICompatProvider(new.model)
            if self.manage_model:
                await self.model.start()
        if mcp_changed:
            await self.mcp.stop_all()
            self.mcp = MCPManager(new.mcp_servers)
            await self.mcp.start_all()

    # ------------------------------------------------------------------- agents
    def tools(self) -> list[Tool]:
        return [*BUILTIN_TOOLS, *self.mcp.tools()]

    def conversation(self, chat: Chat) -> Conversation:
        conv = Conversation(
            id=chat.id,
            workdir=Path(chat.workdir),
            mode=chat.mode,
            project_id=chat.project_id,
            messages=self.store.messages(chat.id),
            summary=chat.summary,
            context_start=chat.context_start,
            todos=chat.todos,
        )
        conv.on_append = lambda m: self.store.append_message(chat.id, m)
        conv.on_state = lambda s, i: self.store.update_chat(chat.id, summary=s, context_start=i)
        return conv

    def new_agent(self, run: Run | None = None) -> Agent:
        async def emit(ev: dict[str, Any]) -> None:
            if run is not None:
                await run.queue.put(ev)

        async def ask(req: dict[str, Any]) -> bool:
            if run is None:
                return False
            if not req["destructive"] and req["tool"] in run.always_allow:
                return True
            rid = uuid.uuid4().hex[:10]
            fut: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
            run.permissions[rid] = fut
            run.pending_tools[rid] = req["tool"]
            await run.queue.put({"type": "permission_request", "request_id": rid, **req})
            cancel = asyncio.create_task(run.agent.cancel.wait())
            try:
                done, _ = await asyncio.wait({fut, cancel}, return_when=asyncio.FIRST_COMPLETED)
                return fut in done and fut.result()
            finally:
                cancel.cancel()
                run.permissions.pop(rid, None)
                run.pending_tools.pop(rid, None)

        return Agent(
            self.provider,
            self.tools(),
            self.settings.agent,
            AgentServices(memory=self.memory, skills=self.skills, store=self.store),
            emit=emit,
            ask_permission=ask,
        )

    def start_run(self, chat: Chat, text: str) -> Run:
        if chat.id in self.runs:
            raise RuntimeError("This chat is already running.")
        run = Run(chat.id, None, asyncio.Queue())  # type: ignore[arg-type]
        run.agent = self.new_agent(run)
        conv = self.conversation(chat)

        async def go() -> None:
            try:
                await run.agent.run(conv, text)
            except Exception as e:  # never leave the UI hanging
                await run.queue.put({"type": "error", "text": f"{type(e).__name__}: {e}"})
            finally:
                await run.queue.put({"type": "usage", **run.agent.context_usage(conv)})
                await run.queue.put(None)
                self.runs.pop(chat.id, None)

        self.runs[chat.id] = run
        run.task = asyncio.create_task(go())
        return run

    def context_usage(self, chat: Chat) -> dict[str, int]:
        agent = self.new_agent()
        return agent.context_usage(self.conversation(chat))

    async def compact(self, chat: Chat) -> bool:
        agent = self.new_agent()
        return await agent.maybe_compact(self.conversation(chat), force=True)

    def refresh(self, chat: Chat) -> None:
        """Start a clean context. History stays visible; system prompt and memory are kept."""
        n = len(self.store.messages(chat.id))
        self.store.update_chat(chat.id, summary="", context_start=n, todos=[])
