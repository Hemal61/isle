"""Everything the running app holds: settings, storage, the model, tools and live agent runs."""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import sys
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import httpx

from .agent import Agent, AgentServices, Conversation
from .attachments import vision_available
from .config import MCPServerConfig, ModelConfig, Paths, Settings, save_settings
from .hardware import MemorySnapshot, read_memory
from .learning import LearningStore, Proposal, review_chat, tool_calls_in
from .learning import apply as apply_proposal
from .mcp_auth import OAuthManager, PendingSignIn, TokenStore
from .mcp_client import MCPManager, default_client
from .mcp_import import Found, for_adding, unmask
from .mcp_secrets import externalize, forget, rename, resolve
from .model_manager import ModelManager
from .models import (
    CATALOG,
    Downloader,
    Fit,
    KVParams,
    LocalModel,
    check_fit,
    is_drafter,
    local_drafter,
    scan_local,
)
from .pool import ModelPool, PoolError, short
from .providers import OpenAICompatProvider, Provider
from .router import Candidate, Route, Task, route, traits_for
from .rules import Rules
from .secrets_store import SecretStore, default_store
from .selfupdate import SelfUpdater
from .sharing import app_name, descends_from, listening_pid, port_clients
from .skills import SkillLibrary
from .storage import Chat, Memory, Store
from .tools import BUILTIN_TOOLS, Tool

APP_DIR = Path(__file__).resolve().parents[2]


def discovery_client() -> httpx.AsyncClient:
    """For sign-in discovery and token calls (public metadata may redirect; tokens are POSTed)."""
    return default_client()


BUNDLED_SKILLS = APP_DIR / "skills"


def _port_free(port: int) -> bool:
    import socket

    with socket.socket() as s:
        s.settimeout(0.3)
        return s.connect_ex(("127.0.0.1", port)) != 0


class ReadyManager:
    """Stands in for a model server when none is managed (tests, --no-model)."""

    def __init__(self, cfg: ModelConfig) -> None:
        self.cfg = cfg
        self.status, self.detail, self.shared = "off", "", False

    async def start(self) -> None:
        self.status = "ready"

    async def stop(self) -> None:
        self.status = "off"

    def own_pid(self) -> int | None:
        return None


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
    choices: dict[str, asyncio.Future[dict[str, Any]]] = field(default_factory=dict)


@dataclass
class Situation:
    """Something about other apps' models that you should decide on before Isle continues."""

    kind: str  # foreign_model / tight_memory
    app: str
    model: str
    held_gb: float
    text: str
    options: list[dict[str, str]]
    smaller: str = ""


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
        # filled by the server: skills found by an import scan, and conversations to continue from
        self.skill_scan: dict[str, Any] = {}
        self.bridge_cache: dict[str, Any] = {}
        self.memory = Memory(paths)
        self.skills = SkillLibrary(paths.skills, BUNDLED_SKILLS, disabled=set(settings.disabled_skills))
        self.rules = Rules(paths.rules)
        self.learning = LearningStore.open(paths.home)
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
        self.find_drafter: Callable[[str], str | None] = local_drafter
        self.model = ModelManager(self.with_drafter(settings.model, settings.model.model), paths.logs)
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
        self.pool = ModelPool(
            self._make_manager,
            lambda: self.read_memory(),
            self._pool_fit,
            first_port=settings.model.swap_port,
            idle_minutes=settings.idle_unload_minutes,
            port_free=_port_free,
            outside=self._outside_clients,
        )
        self._reap_task: asyncio.Task[None] | None = None
        self.provider_factory: Callable[[ModelConfig], Provider] = OpenAICompatProvider
        self.sharing_checks = manage_model and provider is None  # ask before touching other apps' models
        self.app_name: Callable[[int], str] = app_name
        self.listening_pid: Callable[[int], int | None] = listening_pid
        self.descends_from: Callable[[int, int], bool] = lambda pid, anc: descends_from(pid, anc)
        self._forget_bad_sharing_choices()

    # ---------------------------------------------------------------- lifecycle
    async def startup(self) -> None:
        with contextlib.suppress(Exception):
            self.notice = self.selfupdate.rollback_notice()
        self.store.backup(self.settings.backup_keep)
        self._backup_task = asyncio.create_task(self._backup_every(30 * 60))
        # MCP servers connect in the background so a slow one never holds up the app.
        self._mcp_task = asyncio.create_task(self.mcp.start_all())
        self._reap_task = asyncio.create_task(self._reap_every(30))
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
        if self._reap_task:
            self._reap_task.cancel()
        with contextlib.suppress(Exception):
            await self.pool.stop_all()  # only Isle's own servers; shared ones are left alone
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
        # keep Isle's own safety fields; a changed command or URL needs a fresh review
        same_target = cfg.connection_key() | {"enabled": None} == old.connection_key() | {"enabled": None}
        keep: dict[str, Any] = {"tool_policy": old.tool_policy, "pins": old.pins if same_target else None}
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
                if snap.pressure != "normal":
                    gone = await self.pool.unload_idle_all()
                    if gone:
                        self.notice = "macOS was short of memory, so Isle unloaded idle models: " + ", ".join(
                            short(m) for m in gone
                        )
                self.memory_state = {
                    "pressure": snap.pressure,
                    "available_gb": round(snap.available / 2**30, 1),
                    "swap_used_gb": round(snap.swap_used / 2**30, 1),
                }
            await asyncio.sleep(5)

    def is_auto(self, chat: Chat | None) -> bool:
        chosen = (chat.model if chat else "") or self.settings.default_model
        return chosen in ("", "auto")

    def model_id_for(self, chat: Chat | None) -> str:
        """The model a chat is set to (for Auto: the configured model, used for previews)."""
        chosen = (chat.model if chat else "") or self.settings.default_model
        return self.settings.model.model if chosen in ("", "auto") else chosen

    def context_for(self, chat: Chat | None) -> int:
        return (
            (chat.context if chat else 0)
            or self.settings.default_context
            or self.settings.model.context_window
        )

    def model_cfg_for(self, chat: Chat | None) -> ModelConfig:
        """The model a chat is set to (for Auto, the configured default)."""
        return self.cfg_for_model(self.model_id_for(chat), self.context_for(chat))

    def cfg_for_model(self, want: str, ctx: int, port: int | None = None) -> ModelConfig:
        """How to run a model. The configured model keeps its own settings; any other one either
        comes from an app that already serves it, or runs in Isle's own server on ``port``."""
        base = self.settings.model
        if want == base.model:
            return self.with_drafter(base.model_copy(update={"context_window": ctx}), want)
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
        port = port or base.swap_port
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
        cfg = base.model_copy(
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
        return self.with_drafter(cfg, want)

    def with_drafter(self, cfg: ModelConfig, repo: str) -> ModelConfig:
        """Speculative decoding for a server Isle starts itself: when ``repo`` has a downloaded
        drafter and mlx-vlm is installed, run mlx-vlm's server with ``--draft-model``. Leaves
        alone servers other apps run, custom commands, and setups without a drafter."""
        if not (cfg.manage and cfg.speculative and cfg.command):
            return cfg
        drafter = self.find_drafter(repo)
        if drafter is None or not vision_available():
            return cfg
        cmd = list(cfg.command)
        program = os.path.basename(os.path.expanduser(cmd[0]))
        if cmd[1:3] == ["-m", "mlx_vlm.server"]:
            pass
        elif program == "mlx_lm.server":
            cmd = [sys.executable, "-m", "mlx_vlm.server", *cmd[1:]]
        else:
            return cfg  # a command you wrote yourself: not ours to rewrite
        if "--draft-model" not in cmd:
            cmd += ["--draft-model", drafter]
        return cfg.model_copy(update={"command": cmd, "draft_model": drafter})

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
                loaded_by = "Isle" if srv.pid == own else f"another app's server on port {srv.port}"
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

    # ------------------------------------------------------------- the pool
    def _make_manager(self, cfg: ModelConfig) -> Any:
        if self._fixed_provider is not None or not self.manage_model:
            return ReadyManager(cfg)
        return ModelManager(cfg, self.paths.logs)

    def _pool_fit(
        self, model: str, ctx: int, mem: MemorySnapshot, pids: tuple[int, ...], rss: int
    ) -> Fit | None:
        if self._fixed_provider is not None or not self.manage_model:
            return None  # tests and "--no-model": nothing real is loaded
        facts = self.model_facts(model)
        if facts is None:
            return None
        busy_pids = {s.own_pid for s in self.pool.slots.values() if s.model == model}
        loaded_by = next(
            (
                f"the server on port {p.port}"
                for p in mem.servers
                if p.model == model and p.pid not in busy_pids
            ),
            "",
        )
        weights, kv = facts
        return check_fit(weights, kv, ctx, mem, own_rss=rss, own_pids=pids, loaded_by=loaded_by)

    async def _reap_every(self, seconds: int) -> None:
        while True:
            await asyncio.sleep(seconds)
            with contextlib.suppress(Exception):
                self.pool.idle_minutes = self.settings.idle_unload_minutes
                await self.pool.reap_idle()

    def candidates(self, ctx: int) -> list[Candidate]:
        """Installed models that could run this task right now (red fits are left out)."""
        if not self.known_models:
            for m in scan_local():
                self.known_models.setdefault(m.id, m)
        ids = [m.id for m in self.known_models.values() if m.runnable and m.source in ("hf", "lmstudio")]
        ids += [m.id for m in self.known_models.values() if m.base_url]
        ids = [i for i in ids if not is_drafter(i)]  # a draft model can't answer on its own
        if self.settings.model.model not in ids:
            ids.append(self.settings.model.model)
        loaded = self.pool.loaded()
        mem = self.read_memory() if self.manage_model and self._fixed_provider is None else None
        vision_ok = vision_available()
        overrides = (self.settings.auto_routing or {}).get("traits", {})
        out = []
        for mid in dict.fromkeys(ids):
            fit = "green"
            if mem is not None and mid not in loaded:
                idle = self.pool.idle_own(exclude=mid)
                pids = tuple(p for p in (s.own_pid for s in idle) if p)
                f = self._pool_fit(mid, ctx, mem, pids, sum(self.pool.rss(mem, p) for p in pids))
                fit = f.level if f else "green"
            if fit == "red":
                continue
            # in memory already: loaded by Isle, or served by another app (no extra memory)
            out.append(
                Candidate(mid, mid in loaded or fit == "loaded", fit, traits_for(mid, overrides, vision_ok))
            )
        return out

    def plan_route(
        self, chat: Chat | None, text: str = "", images: bool = False, subagent: bool = False, tokens: int = 0
    ) -> Route:
        """Which model runs this task, and why."""
        if not self.is_auto(chat):
            want = self.model_id_for(chat)
            return Route(
                want, "chosen by you", "manual", vision=images and self.cfg_for_model(want, 0).vision
            )
        recent = 0
        if chat is not None:
            for m in self.store.messages(chat.id)[-12:]:
                recent += len(m.get("tool_calls") or [])
        task = Task(
            text=text,
            effort=(chat.effort if chat else "") or self.settings.default_effort,
            images=images,
            subagent=subagent,
            tokens=tokens or (chat.ctx_used if chat else 0),
            recent_tools=recent,
        )
        r = route(task, self.candidates(self.context_for(chat)), self.settings.auto_routing)
        return r or Route(self.settings.model.model, "nothing else fits right now", "fallback")

    def _outside_clients(self, slot: Any) -> list[str]:
        """Other processes connected to one of Isle's own model servers (then it's shared)."""
        if not self.sharing_checks or slot.shared:
            return []
        port = int(slot.cfg.base_url.rsplit(":", 1)[-1].split("/")[0])
        own = {os.getpid(), *(p for p in [slot.own_pid] if p)}
        return [c.name for c in port_clients(port, own)]

    def _forget_bad_sharing_choices(self) -> None:
        """An old bug named Isle's own model server "Claude" (its folder was called iclaude).
        Answers remembered for that name, or for Isle itself, are dropped."""
        choices = dict(self.settings.sharing_choices or {})
        bad = [k for k in choices if re.search(r"claude|isle", k, re.I)]
        if bad:
            for k in bad:
                choices.pop(k)
            self.settings.sharing_choices = choices
            with contextlib.suppress(Exception):
                save_settings(self.paths, self.settings)

    def _is_ours(self, pid: int) -> bool:
        """A model server Isle started (in its pool, as the main model, or any child of Isle)."""
        own = {s.own_pid for s in self.pool.slots.values() if s.own_pid}
        with contextlib.suppress(Exception):
            main_pid = self.model.own_pid()
            if main_pid:
                own.add(main_pid)
        return pid in own or self.descends_from(pid, os.getpid())

    def _configured_port(self) -> int:
        try:
            return int(self.settings.model.base_url.rsplit(":", 1)[-1].split("/")[0])
        except ValueError:
            return 0

    def smaller_choice(self, ctx: int, avoid: str) -> str:
        """The strongest installed model, other than ``avoid``, that fits comfortably."""
        best = sorted(
            (c for c in self.candidates(ctx) if c.id != avoid and c.fit in ("green", "loaded")),
            key=lambda c: (c.traits["strength"], c.loaded),
            reverse=True,
        )
        return best[0].id if best else ""

    def assess_models(self, plan: Route, ctx: int) -> Situation | None:
        """Does using ``plan.model`` touch another app's model, or need memory other apps hold?"""
        if not self.sharing_checks:
            return None
        mem = self.read_memory()
        foreign = []
        for p in mem.servers:
            if self._is_ours(p.pid):
                continue
            # only the process LISTENING on the port is the server; clients connected to it are not
            listener = self.listening_pid(p.port) if p.port else None
            if listener is not None and listener != p.pid:
                continue
            foreign.append(p)
        if not foreign:
            return None
        same = next((p for p in foreign if p.model == plan.model), None)
        if same is not None and same.port and same.port == self._configured_port():
            # the server Isle is set up to use already has this model: just use it, no question
            return None
        smaller = self.smaller_choice(ctx, plan.model)
        name = short(plan.model)
        if same is not None:
            app = self.app_name(same.pid)
            known = self.known_models.get(plan.model)
            size = known.weights if known and known.weights else same.rss  # RSS misses mapped weights
            opts = [
                {"id": "share", "label": f"Share it (use {app}'s {name})"},
                {"id": "wait", "label": f"Wait until {app} is done with it"},
            ]
            if smaller:
                opts.append({"id": "smaller", "label": f"Use {short(smaller)} instead"})
            opts.append({"id": "cancel", "label": "Cancel"})
            return Situation(
                "foreign_model",
                app,
                plan.model,
                round(size / 2**30, 1),
                f"{app} already has {name} loaded ({size / 2**30:.1f} GB) and may be using it "
                "right now. Isle wants to use the same model for this chat. Sharing saves memory, "
                "but if both apps are answering at once, each one is slower.",
                opts,
                smaller,
            )
        if plan.model in self.pool.loaded():
            return None
        idle = self.pool.idle_own(exclude=plan.model)
        pids = tuple(p for p in (s.own_pid for s in idle) if p)
        fit = self._pool_fit(plan.model, ctx, mem, pids, sum(self.pool.rss(mem, p) for p in pids))
        if fit is None or fit.level in ("green", "loaded"):
            return None
        apps = sorted({self.app_name(p.pid) for p in foreign})
        held = round(sum(p.rss for p in foreign) / 2**30, 1)
        opts = [{"id": "wait", "label": "Wait until memory is free"}]
        if smaller:
            opts.append({"id": "smaller", "label": f"Use {short(smaller)} instead (it fits)"})
        if fit.level == "amber":
            opts.append({"id": "load_anyway", "label": "Load anyway (may slow other apps)"})
        opts.append({"id": "cancel", "label": "Cancel"})
        verb = "is tight" if fit.level == "amber" else "won't fit"
        return Situation(
            "tight_memory",
            ", ".join(apps),
            plan.model,
            held,
            f"Loading {name} {verb}: {fit.message} {', '.join(apps)} "
            f"{'is' if len(apps) == 1 else 'are'} holding {held} GB for "
            f"{'its' if len(apps) == 1 else 'their'} own model. Isle never closes another app; "
            "if you want that memory back, close it yourself and choose Wait.",
            opts,
            smaller,
        )

    async def ask_choice(self, run: Run, sit: Situation) -> dict[str, Any]:
        remembered = (self.settings.sharing_choices or {}).get(sit.app)
        if remembered in {o["id"] for o in sit.options}:
            return {"choice": remembered, "remembered": True}
        rid = uuid.uuid4().hex[:10]
        fut: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        run.choices[rid] = fut
        await run.queue.put({"type": "model_choice", "request_id": rid, **asdict(sit)})
        cancel = asyncio.create_task(run.agent.cancel.wait())
        try:
            waiters: set[asyncio.Future[Any]] = {fut, cancel}
            done, _ = await asyncio.wait(waiters, return_when=asyncio.FIRST_COMPLETED)
            answer = fut.result() if fut in done else {"choice": "cancel"}
        finally:
            cancel.cancel()
            run.choices.pop(rid, None)
        if answer.get("remember") and answer.get("choice") in ("share", "wait", "smaller", "cancel"):
            self.settings.sharing_choices = {
                **(self.settings.sharing_choices or {}),
                sit.app: answer["choice"],
            }
            save_settings(self.paths, self.settings)
        return answer

    def answer_choice(self, chat_id: str, rid: str, choice: str, remember: bool) -> bool:
        run = self.runs.get(chat_id)
        fut = run.choices.get(rid) if run else None
        if fut is None or fut.done():
            return False
        fut.set_result({"choice": choice, "remember": remember})
        return True

    async def settle_models(self, run: Run, plan: Route, ctx: int, say: Any) -> Route | None:
        """Ask about other apps' models before loading. Returns the route to use, or None to stop."""
        sit = await asyncio.to_thread(self.assess_models, plan, ctx)
        while sit is not None:
            answer = await self.ask_choice(run, sit)
            choice = answer.get("choice")
            allowed = {o["id"] for o in sit.options}
            if choice not in allowed or choice == "cancel":
                await run.queue.put({"type": "error", "text": "Cancelled: nothing was loaded."})
                return None
            if choice in ("share", "load_anyway"):
                return plan
            if choice == "smaller" and sit.smaller:
                return Route(
                    sit.smaller, f"smaller model that fits, instead of {short(plan.model)}", "smaller"
                )
            # wait: check again every few seconds; the stop button ends the wait
            await say(
                f"Waiting until {sit.app} {'is done' if sit.kind == 'foreign_model' else 'frees memory'}…"
            )
            while True:
                if run.agent.cancel.is_set():
                    return None
                await asyncio.sleep(5)
                nxt = await asyncio.to_thread(self.assess_models, plan, ctx)
                if nxt is None or nxt.kind != sit.kind:
                    sit = nxt
                    break
        return plan

    def label_for(self, r: Route) -> str:
        return (
            f"{short(r.model)} ({r.reason})"
            if r.rule == "manual"
            else f"Auto → {short(r.model)} ({r.reason})"
        )

    def provider_for(self, chat: Chat | None) -> Provider:
        if self._fixed_provider is not None:
            return self._fixed_provider
        return self.provider_factory(self.model_cfg_for(chat))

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
                waiters: set[asyncio.Future[Any]] = {fut, cancel}
                done, _ = await asyncio.wait(waiters, return_when=asyncio.FIRST_COMPLETED)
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
            elif inner.get("type") == "route":
                self.store.record_call(
                    chat_id, {"model": inner["model"], "note": inner.get("note", "")}, kind="route"
                )
            elif inner.get("type") == "compacted":
                self.store.record_call(chat_id, {"subagent": ev is not inner}, kind="compaction")

    def start_run(
        self,
        chat: Chat,
        text: str,
        parts: list[dict[str, Any]] | None = None,
        meta: dict[str, Any] | None = None,
        plan: Route | None = None,
    ) -> Run:
        if chat.id in self.runs:
            raise RuntimeError("This chat is already running.")
        run = Run(chat.id, None, asyncio.Queue())  # type: ignore[arg-type]
        run.agent = self.new_agent(run, chat)
        route: Route = plan or self.plan_route(chat, text, images=bool(parts))
        run.model_key = route.model
        conv = self.conversation(chat)
        ctx = self.context_for(chat)

        async def say(text: str) -> None:
            await run.queue.put({"type": "status", "text": text})

        async def pick_subagent(task: str) -> tuple[Provider, Callable[[], None]]:
            sub = self.plan_route(chat, task, subagent=True)
            slot = await self.pool.acquire(
                sub.model, ctx, lambda port: self.cfg_for_model(sub.model, ctx, port), say
            )
            self._record_stats(
                chat.id, {"type": "route", "model": sub.model, "note": "subagent: " + sub.reason}
            )
            prov = self._fixed_provider or self.provider_factory(slot.cfg)
            return prov, lambda: self.pool.release(sub.model)

        async def go() -> None:
            nonlocal route
            held = False
            try:
                settled = await self.settle_models(run, route, ctx, say)
                if settled is None:
                    return
                route = settled
                run.model_key = route.model
                try:
                    slot = await self.pool.acquire(
                        route.model, ctx, lambda port: self.cfg_for_model(route.model, ctx, port), say
                    )
                except PoolError as e:
                    await run.queue.put({"type": "error", "text": str(e)})
                    return
                held = True
                if self._fixed_provider is None:
                    run.agent.provider = self.provider_factory(slot.cfg)
                if self.is_auto(chat):
                    run.agent.pick_subagent = pick_subagent
                run.agent.route_label = self.label_for(route)
                await run.queue.put({"type": "route", "model": route.model, "label": run.agent.route_label})
                self._record_stats(chat.id, {"type": "route", "model": route.model, "note": route.reason})
                before = len(conv.messages)
                await run.agent.run(conv, text, parts, meta)
                if (
                    self.settings.learning.auto
                    and not run.agent.cancel.is_set()
                    and tool_calls_in(conv.messages[before:]) >= self.settings.learning.min_tool_calls
                ):
                    await self._learn(run.agent.provider, chat, conv.messages, run.queue)
            except Exception as e:  # never leave the UI hanging
                await run.queue.put({"type": "error", "text": f"{type(e).__name__}: {e}"})
            finally:
                if held:
                    self.pool.release(route.model)
                usage = run.agent.context_usage(conv)
                with contextlib.suppress(Exception):
                    self.store.update_chat(chat.id, ctx_used=usage["used"], ctx_window=usage["window"])
                await run.queue.put({"type": "usage", **usage})
                await run.queue.put(None)
                self.runs.pop(chat.id, None)

        self.runs[chat.id] = run
        run.task = asyncio.create_task(go())
        return run

    # ----------------------------------------------------------------- learning
    async def _learn(
        self,
        provider: Provider,
        chat: Chat,
        messages: list[dict[str, Any]],
        queue: asyncio.Queue[dict[str, Any] | None] | None = None,
    ) -> list[Proposal]:
        """Ask the model what from this chat is worth keeping; queue proposals for approval.
        Never fails the chat: a bad or missing answer just means nothing to propose."""
        if queue is not None:
            await queue.put({"type": "status", "text": "Noting what's worth remembering…"})
        try:
            found = await review_chat(
                provider,
                messages,
                chat.id,
                chat.project_id,
                self.memory.combined(chat.project_id),
                {s.name for s in self.skills.all()},
            )
        except Exception:
            found = []
        added = self.learning.add(found)
        if queue is not None and added:
            await queue.put({"type": "learning", "proposals": [asdict(p) for p in added]})
        return added

    async def learn_now(self, chat: Chat) -> list[Proposal]:
        """The "What did Isle learn?" button: review a chat now (holds its model meanwhile)."""
        if chat.id in self.runs:
            raise RuntimeError("This chat is still working. Try again when it has finished.")
        route = self.plan_route(chat, "summarize what to remember from this chat")
        ctx = self.context_for(chat)

        async def say(_: str) -> None:
            return None

        slot = await self.pool.acquire(
            route.model, ctx, lambda port: self.cfg_for_model(route.model, ctx, port), say
        )
        try:
            provider = self._fixed_provider or self.provider_factory(slot.cfg)
            await self._learn(provider, chat, self.store.messages(chat.id))
        finally:
            self.pool.release(route.model)
        return self.learning.pending(chat.id)

    def save_proposal(self, pid: str, edits: dict[str, Any] | None = None) -> Proposal:
        p = self.learning.get(pid)
        if p is None or p.status != "pending":
            raise KeyError(pid)
        for k in ("note", "scope", "name", "description", "body"):
            if edits and isinstance(edits.get(k), str) and edits[k].strip():
                setattr(p, k, edits[k].strip())
        apply_proposal(p, self.memory, self.paths.skills)
        return self.learning.set_status(pid, "saved")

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
