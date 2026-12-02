"""Everything the running app holds: settings, storage, the model, tools and live agent runs."""

from __future__ import annotations

import asyncio
import contextlib
import os
import sys
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from .agent import Agent, AgentServices, Conversation
from .attachments import vision_available
from .config import MCPServerConfig, ModelConfig, Paths, Settings, save_settings
from .hardware import MemorySnapshot, read_memory
from .mcp_auth import OAuthManager, PendingSignIn, TokenStore
from .mcp_client import MCPManager, default_client
from .mcp_import import Found, for_adding, unmask
from .mcp_secrets import externalize, forget, rename, resolve
from .model_manager import ModelManager
from .models import CATALOG, Downloader, Fit, KVParams, LocalModel, check_fit, scan_local
from .providers import OpenAICompatProvider, Provider
from .rules import Rules
from .secrets_store import SecretStore, default_store
from .selfupdate import SelfUpdater
from .skills import SkillLibrary
from .storage import Chat, Memory, Store
from .tools import BUILTIN_TOOLS, Tool

APP_DIR = Path(__file__).resolve().parents[2]


def discovery_client() -> httpx.AsyncClient:
    """For sign-in discovery and token calls (public metadata may redirect; tokens are POSTed)."""
    return default_client()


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
    model_key: str = ""


class Runtime:
    def __init__(
        self,
        paths: Paths,
        settings: Settings,
        provider: Provider | None = None,
        manage_model: bool = True,
        secrets: SecretStore | None = None,
    ) -> None:
        self.paths = paths
        self.settings = settings
        self.store = Store(paths)
        self.memory = Memory(paths)
        self.skills = SkillLibrary(paths.skills, BUNDLED_SKILLS, disabled=set(settings.disabled_skills))
        self.rules = Rules(paths.rules)
        self.selfupdate = SelfUpdater(APP_DIR, paths.home)
        self.notice = ""  # shown once in the app (e.g. "the last update was rolled back")
        self.secrets = secrets if secrets is not None else default_store()
        self.oauth = OAuthManager(
            TokenStore(self.secrets), discovery_client, f"http://127.0.0.1:{settings.port}/oauth/callback"
        )
        self.mcp = MCPManager(
            settings.mcp_servers,
            oauth=self.oauth,
            resolve=lambda c: resolve(self.secrets, c),
            save_pins=self._save_pins,
        )
        self.mcp_scan: dict[str, Found] = {}  # last "Import from other apps" scan
        self._mcp_task: asyncio.Task[None] | None = None
        self.model = ModelManager(settings.model, paths.logs)
        self.manage_model = manage_model
        self._fixed_provider = provider
        self.provider: Provider = provider or OpenAICompatProvider(settings.model)
        self.runs: dict[str, Run] = {}
        self._backup_task: asyncio.Task[None] | None = None
        # models: discovery, pre-flight checks, swapping, downloads and the memory watch
        self.read_memory: Callable[[], MemorySnapshot] = read_memory
        self.known_models: dict[str, LocalModel] = {}
        hub = Path(os.environ.get("HF_HUB_CACHE") or Path.home() / ".cache" / "huggingface" / "hub")
        self.downloader = Downloader(hub, paths.logs)
        self.memory_state: dict[str, Any] = {"pressure": "normal"}
        self._mem_task: asyncio.Task[None] | None = None
        self._swap_lock = asyncio.Lock()

    # ---------------------------------------------------------------- lifecycle
    async def startup(self) -> None:
        with contextlib.suppress(Exception):
            self.notice = self.selfupdate.rollback_notice()
        self.store.backup(self.settings.backup_keep)
        self._backup_task = asyncio.create_task(self._backup_every(30 * 60))
        # MCP servers connect in the background so a slow one never holds up the app.
        self._mcp_task = asyncio.create_task(self.mcp.start_all())
        if self.manage_model:
            self._mem_task = asyncio.create_task(self._watch_memory())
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
        if self._mcp_task and not self._mcp_task.done():
            self._mcp_task.cancel()
        if self._mem_task:
            self._mem_task.cancel()
        self.downloader.cancel()
        await self.mcp.stop_all()
        if self.manage_model:
            await self.model.stop()

    async def _backup_every(self, seconds: int) -> None:
        while True:
            await asyncio.sleep(seconds)
            with contextlib.suppress(Exception):
                self.store.backup(self.settings.backup_keep)

    async def apply_settings(self, new: Settings) -> None:
        new.mcp_servers = {n: self._secure(n, c) for n, c in new.mcp_servers.items()}
        for gone in set(self.settings.mcp_servers) - set(new.mcp_servers):
            forget(self.secrets, gone, self.settings.mcp_servers[gone])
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
            await self.mcp.apply(new.mcp_servers)

    # ------------------------------------------------------------- MCP servers
    def _save_mcp(self, servers: dict[str, MCPServerConfig]) -> None:
        self.settings = self.settings.model_copy(update={"mcp_servers": servers})
        save_settings(self.paths, self.settings)

    def _save_pins(self, name: str, pins: dict[str, str]) -> None:
        current = dict(self.settings.mcp_servers)
        if name in current:
            current[name] = current[name].model_copy(update={"pins": pins})
            self._save_mcp(current)

    def _secure(self, name: str, cfg: MCPServerConfig) -> MCPServerConfig:
        """Move secrets into the Keychain before anything is written to disk."""
        return externalize(self.secrets, name, cfg)

    async def add_mcp_servers(self, servers: dict[str, MCPServerConfig]) -> dict[str, list[str]]:
        """Add new servers, switched off until you review them. Never overwrites a name you have."""
        current = dict(self.settings.mcp_servers)
        added, skipped = [], []
        for name, cfg in servers.items():
            if name in current:
                skipped.append(name)
                continue
            current[name] = self._secure(name, for_adding(cfg))
            added.append(name)
        if added:
            self._save_mcp(current)
            await self.mcp.apply(current)
        return {"added": added, "skipped": skipped}

    async def update_mcp_server(self, name: str, cfg: MCPServerConfig, new_name: str | None = None) -> None:
        current = dict(self.settings.mcp_servers)
        old = current.get(name)
        if old is None:
            raise KeyError(name)
        cfg = unmask(cfg, old)
        # keep iClaude's own safety fields; a changed command or URL needs a fresh review
        same_target = cfg.connection_key() | {"enabled": None} == old.connection_key() | {"enabled": None}
        keep = {"tool_policy": old.tool_policy, "pins": old.pins if same_target else None}
        if not same_target:
            keep |= {"approved": False, "enabled": False}
        else:
            keep |= {"approved": old.approved, "enabled": old.enabled}
        cfg = cfg.model_copy(update=keep)
        target = new_name or name
        if target != name:
            if target in current:
                raise ValueError(f"There is already a server called '{target}'.")
            cfg = rename(self.secrets, name, target, cfg)
            current = {(target if k == name else k): v for k, v in current.items()}
        cfg = self._secure(target, cfg)
        current[target] = cfg
        self._save_mcp(current)
        await self.mcp.apply(current)

    async def remove_mcp_server(self, name: str) -> None:
        current = dict(self.settings.mcp_servers)
        cfg = current.pop(name, None)
        if cfg is None:
            raise KeyError(name)
        forget(self.secrets, name, cfg)
        self.oauth.sign_out(name)
        self._save_mcp(current)
        await self.mcp.apply(current)

    async def set_mcp_enabled(self, names: list[str], enabled: bool) -> None:
        """Turning a server on is your approval of its command or URL."""
        current = dict(self.settings.mcp_servers)
        for name in names:
            if name not in current:
                raise KeyError(name)
        for name in names:
            update: dict[str, object] = {"enabled": enabled}
            if enabled:
                update["approved"] = True
            current[name] = current[name].model_copy(update=update)
        self._save_mcp(current)
        await self.mcp.apply(current)

    async def set_tool_policy(self, name: str, tool: str, policy: str) -> None:
        current = dict(self.settings.mcp_servers)
        if name not in current:
            raise KeyError(name)
        pol = dict(current[name].tool_policy)
        if policy == "default":
            pol.pop(tool, None)
        elif policy in ("ask", "allow", "off"):
            pol[tool] = policy  # type: ignore[assignment]
        else:
            raise ValueError("policy must be default, ask, allow or off")
        current[name] = current[name].model_copy(update={"tool_policy": pol})
        self._save_mcp(current)
        await self.mcp.apply(current)

    def approve_mcp_tools(self, name: str) -> None:
        """Accept a server's tools as they are now (after a change was flagged)."""
        if name not in self.mcp.states:
            raise KeyError(name)
        pins = self.mcp.approve_tools(name)
        self._save_pins(name, pins)

    async def mcp_sign_in(self, name: str, client_id: str = "", client_secret: str = "") -> PendingSignIn:
        cfg = self.settings.mcp_servers.get(name)
        if cfg is None or not cfg.remote:
            raise KeyError(name)
        st = self.mcp.states.get(name)
        www = st.www_authenticate if st else ""
        return await self.oauth.begin(name, cfg.url, www, client_id, client_secret)

    async def mcp_sign_in_done(self, state: str, code: str) -> str:
        name = await self.oauth.complete(state, code)
        cfg = self.settings.mcp_servers.get(name)
        if cfg is not None and cfg.enabled and name in self.mcp.states:
            await self.mcp.connect(name)
        return name

    async def mcp_sign_out(self, name: str) -> None:
        self.oauth.sign_out(name)
        if name in self.mcp.states:
            await self.mcp.connect(name)

    # ----------------------------------------------------------------- models
    async def _watch_memory(self) -> None:
        """Every few seconds: how much memory is left, and is macOS under pressure?"""
        while True:
            with contextlib.suppress(Exception):
                snap = await asyncio.to_thread(self.read_memory)
                self.memory_state = {
                    "pressure": snap.pressure,
                    "available_gb": round(snap.available / 2**30, 1),
                    "swap_used_gb": round(snap.swap_used / 2**30, 1),
                }
            await asyncio.sleep(5)

    def model_id_for(self, chat: Chat | None) -> str:
        return (chat.model if chat else "") or self.settings.default_model or self.settings.model.model

    def context_for(self, chat: Chat | None) -> int:
        return (
            (chat.context if chat else 0)
            or self.settings.default_context
            or self.settings.model.context_window
        )

    def model_cfg_for(self, chat: Chat | None) -> ModelConfig:
        """The model a chat runs on. The configured model keeps its own settings; any other one
        either comes from an app that already serves it, or runs in iClaude's own server."""
        base = self.settings.model
        want, ctx = self.model_id_for(chat), self.context_for(chat)
        if want == base.model:
            return base.model_copy(update={"context_window": ctx})
        lm = self.known_models.get(want)
        if lm is not None and lm.base_url:
            return base.model_copy(
                update={
                    "name": lm.source,
                    "model": want,
                    "base_url": lm.base_url,
                    "manage": False,
                    "context_window": ctx,
                    "thinking_switch": False,
                }
            )
        path = lm.path if lm is not None and lm.source == "lmstudio" else want
        port = base.swap_port
        command = [base.server_bin, "--model", path, "--host", "127.0.0.1", "--port", str(port)]
        sees = any(c.repo == want and c.vision for c in CATALOG) and vision_available()
        if sees:
            # A model that can see needs mlx-vlm's server (installed with "Enable image understanding").
            command = [
                sys.executable,
                "-m",
                "mlx_vlm.server",
                "--model",
                path,
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
            ]
        return base.model_copy(
            update={
                "name": want.split("/")[-1],
                "model": path,
                "base_url": f"http://127.0.0.1:{port}/v1",
                "manage": True,
                "command": command,
                "context_window": ctx,
                "vision": sees,
            }
        )

    def model_facts(self, model_id: str) -> tuple[int, KVParams] | None:
        """Weights size and attention layout, from the disk (or the catalog before a download)."""
        lm = self.known_models.get(model_id)
        if lm is None:
            for m in scan_local():
                self.known_models.setdefault(m.id, m)
            lm = self.known_models.get(model_id)
        if lm is not None and lm.weights:
            return lm.weights, lm.kv
        for c in CATALOG:
            if c.repo == model_id:
                return c.weights, c.kv
        return None

    def fit_for(self, model_id: str, context: int, mem: MemorySnapshot | None = None) -> Fit | None:
        facts = self.model_facts(model_id)
        if facts is None:
            return None
        mem = mem or self.read_memory()
        own = self.model.own_pid()
        loaded_by = ""
        for srv in mem.servers:
            if srv.model == model_id:
                loaded_by = "iClaude" if srv.pid == own else f"another app's server on port {srv.port}"
        own_rss = sum(s.rss for s in mem.servers if s.pid == own) if own else 0
        weights, kv = facts
        return check_fit(
            weights, kv, context, mem, own_rss=own_rss, own_pids=(own,) if own else (), loaded_by=loaded_by
        )

    def preflight(self, cfg: ModelConfig) -> str | None:
        """Right before loading: None if it may start, otherwise the reason it may not."""
        if not cfg.manage:
            return None
        fit = self.fit_for(cfg.model, cfg.context_window)
        if fit is not None and fit.level == "red":
            return fit.message
        return None

    async def ensure_model(self, cfg: ModelConfig, say: Callable[[str], Awaitable[None]]) -> str | None:
        """Make sure ``cfg``'s model is loaded and ready. Returns an error message, or None."""
        if self._fixed_provider is not None or not self.manage_model:
            return None
        async with self._swap_lock:
            cur = self.model.cfg
            same = cur.model == cfg.model and cur.base_url == cfg.base_url
            if not same or self.model.status in ("off", "error"):
                busy = [cid for cid, r in self.runs.items() if r.model_key and r.model_key != cfg.model]
                if not same and busy:
                    return (
                        "Another chat is still running on a different model. Wait for it, or stop it, first."
                    )
                problem = await asyncio.to_thread(self.preflight, cfg)
                if problem:
                    return problem
                if not same:
                    await say(f"Switching model to {cfg.name}…")
                    await self.model.stop()  # only ever stops iClaude's own server
                    self.model = ModelManager(cfg, self.paths.logs)
                    self.provider = OpenAICompatProvider(cfg)
                await self.model.start()
        waited = 0
        while self.model.status == "loading":
            if waited % 10 == 0:
                await say(f"Loading {cfg.name} into memory… ({waited}s)")
            await asyncio.sleep(1)
            waited += 1
        if self.model.status != "ready":
            return self.model.detail or "The model did not start."
        return None

    def provider_for(self, chat: Chat | None) -> Provider:
        if self._fixed_provider is not None:
            return self._fixed_provider
        cfg = self.model_cfg_for(chat)
        return OpenAICompatProvider(cfg)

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

    def new_agent(self, run: Run | None = None, chat: Chat | None = None) -> Agent:
        async def emit(ev: dict[str, Any]) -> None:
            if chat is not None:
                self._record_stats(chat.id, ev)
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
            self.provider_for(chat),
            self.tools(),
            self.settings.agent,
            AgentServices(
                memory=self.memory,
                skills=self.skills,
                store=self.store,
                rules=Rules.prompt_section(self.active_rules(chat)) if chat else "",
            ),
            emit=emit,
            ask_permission=ask,
            effort=(chat.effort if chat else "") or self.settings.default_effort,
        )

    def active_rules(self, chat: Chat | None) -> list[dict[str, Any]]:
        if chat is None:
            return []
        return self.rules.active(chat.project_id, chat.workdir)

    def _record_stats(self, chat_id: str, ev: dict[str, Any]) -> None:
        inner = ev.get("event") if ev.get("type") == "subagent" else ev
        if not isinstance(inner, dict):
            return
        with contextlib.suppress(Exception):
            if inner.get("type") == "model_call":
                self.store.record_call(chat_id, inner)
            elif inner.get("type") == "compacted":
                self.store.record_call(chat_id, {"subagent": ev is not inner}, kind="compaction")

    def start_run(
        self,
        chat: Chat,
        text: str,
        parts: list[dict[str, Any]] | None = None,
        meta: dict[str, Any] | None = None,
    ) -> Run:
        if chat.id in self.runs:
            raise RuntimeError("This chat is already running.")
        run = Run(chat.id, None, asyncio.Queue())  # type: ignore[arg-type]
        run.agent = self.new_agent(run, chat)
        cfg = self.model_cfg_for(chat)
        run.model_key = cfg.model
        conv = self.conversation(chat)

        async def say(text: str) -> None:
            await run.queue.put({"type": "status", "text": text})

        async def go() -> None:
            try:
                problem = await self.ensure_model(cfg, say)
                if problem:
                    await run.queue.put({"type": "error", "text": problem})
                    return
                await run.agent.run(conv, text, parts, meta)
            except Exception as e:  # never leave the UI hanging
                await run.queue.put({"type": "error", "text": f"{type(e).__name__}: {e}"})
            finally:
                usage = run.agent.context_usage(conv)
                with contextlib.suppress(Exception):
                    self.store.update_chat(chat.id, ctx_used=usage["used"], ctx_window=usage["window"])
                await run.queue.put({"type": "usage", **usage})
                await run.queue.put(None)
                self.runs.pop(chat.id, None)

        self.runs[chat.id] = run
        run.task = asyncio.create_task(go())
        return run

    def context_usage(self, chat: Chat) -> dict[str, Any]:
        agent = self.new_agent(chat=chat)
        usage = agent.context_usage(self.conversation(chat))
        if (usage["used"], usage["window"]) != (chat.ctx_used, chat.ctx_window):
            with contextlib.suppress(Exception):
                self.store.update_chat(chat.id, ctx_used=usage["used"], ctx_window=usage["window"])
        return usage

    async def compact(self, chat: Chat) -> bool:
        agent = self.new_agent(chat=chat)
        return await agent.maybe_compact(self.conversation(chat), force=True)

    def refresh(self, chat: Chat) -> None:
        """Start a clean context. History stays visible; system prompt and memory are kept."""
        n = len(self.store.messages(chat.id))
        self.store.update_chat(chat.id, summary="", context_start=n, todos=[])
