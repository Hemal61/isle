"""The local web server: a JSON API plus the bundled web UI. Listens on 127.0.0.1 only."""

from __future__ import annotations

import asyncio
import html
import json
import re
import secrets
import subprocess
import sys
import webbrowser
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import asdict
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from fastapi import FastAPI, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import __version__
from .agent.loop import ATTACH_MARK
from .attachments import (
    IMAGE_EXT,
    MAX_BYTES,
    AttachmentError,
    attachment_note,
    check_upload,
    image_part,
    process,
    vision_available,
)
from .bridge import (
    HANDOFF_PROMPT,
    load_claude_code_session,
    load_export,
    parse_paste,
    scan_claude_code,
    structured_summary,
    transcript_markdown,
)
from .config import MCPServerConfig, Settings, save_settings
from .connectors import fill_inputs, load_catalog, search_registry, with_status
from .mcp_auth import AuthError, NeedsClientId
from .mcp_import import ParseError, masked, parse_servers, scan, unmask
from .model_compare import comparison
from .models import CATALOG, partial_downloads, scan_local, scan_servers
from .pool import PoolError
from .runtime import APP_DIR, Runtime
from .selfupdate import restart_app
from .skills import import_skill, scan_importable, skill_text, write_user_skill
from .storage import Chat
from .titles import short_title
from .updates import UpdateChecker, build_task

WEB_DIR = APP_DIR / "web"
ASSETS_DIR = APP_DIR / "assets"


class NewChat(BaseModel):
    title: str = "New chat"
    project_id: str | None = None
    workdir: str | None = None
    mode: str | None = None


class ChatPatch(BaseModel):
    title: str | None = None
    project_id: str | None = None
    workdir: str | None = None
    mode: str | None = None
    model: str | None = None
    context: int | None = None
    effort: str | None = None


class ModelPick(BaseModel):
    model: str
    context: int = 0


class ChoiceBody(BaseModel):
    choice: str
    remember: bool = False


class DownloadBody(BaseModel):
    repo: str


class SendBody(BaseModel):
    text: str
    attachments: list[str] = []


class PermissionAnswer(BaseModel):
    allow: bool
    always: bool = False


class NewProject(BaseModel):
    name: str
    folder: str | None = None


class MemoryBody(BaseModel):
    text: str


class MCPAdd(BaseModel):
    text: str = ""  # pasted JSON: a whole mcpServers block or one entry
    name: str = ""  # name for a single unnamed entry, or for the form
    entry: dict[str, Any] | None = None  # from the simple form


class MCPEdit(BaseModel):
    entry: dict[str, Any]
    name: str | None = None  # rename


class MCPToggle(BaseModel):
    enabled: bool


class MCPSignIn(BaseModel):
    client_id: str = ""
    client_secret: str = ""


class MCPImport(BaseModel):
    ids: list[str]


class ProposalEdits(BaseModel):
    note: str = ""
    scope: str = ""
    name: str = ""
    description: str = ""
    body: str = ""


class SkillBody(BaseModel):
    name: str = ""
    description: str = ""
    body: str = ""
    text: str = ""


class RulesBody(BaseModel):
    text: str


class PasteBody(BaseModel):
    text: str
    title: str = ""


class BridgePick(BaseModel):
    id: str
    folder: str = ""


class SelfStart(BaseModel):
    request: str


class SelfApply(BaseModel):
    confirm_security: bool = False
    approve_dependencies: bool = False


class ConnectorAdd(BaseModel):
    id: str
    name: str = ""
    inputs: dict[str, str] = {}


class MCPNames(BaseModel):
    names: list[str]


class MCPPolicy(BaseModel):
    policy: str


class MCPOpen(BaseModel):
    state: str


def masked_settings(settings: Settings) -> dict[str, Any]:
    d = settings.model_dump(by_alias=True)
    d["mcpServers"] = {n: masked(c) for n, c in settings.mcp_servers.items()}
    return d


def chat_json(rt: Runtime, chat: Chat) -> dict[str, Any]:
    d = chat.to_dict()
    d["running"] = chat.id in rt.runs
    return d


LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "[::1]", "::1")
TOKEN_HEADER = "X-Isle-Token"
TOKEN_COOKIE = "isle_session"


def _hostname(value: str) -> str:
    v = value.strip().lower()
    if v.startswith("["):
        return v[: v.find("]") + 1]
    return v.rsplit(":", 1)[0] if v.count(":") == 1 else v


def create_app(
    rt: Runtime, api_token: str | None = None, allowed_hosts: tuple[str, ...] = LOOPBACK_HOSTS
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        await rt.startup()
        yield
        await rt.shutdown()

    app = FastAPI(title="Isle", version=__version__, lifespan=lifespan)
    app.state.rt = rt
    app.state.quit = None  # set by the launcher to a callable that stops the server
    app.state.focus = None  # set by the launcher when Isle has its own window
    # "shell" when the native macOS shell started this backend: another launch must never quit it
    app.state.owner = "launcher"
    app.state.open_url = webbrowser.open  # sign-in pages open in your browser (tests replace this)
    app.state.import_home = None  # where "Import from other apps" looks (None = your home folder)
    app.state.api_token = api_token or secrets.token_urlsafe(32)
    hosts = {h.lower() for h in allowed_hosts}

    @app.middleware("http")
    async def guard(request: Request, call_next: Any) -> Response:
        """Only this Mac's own Isle page may use the API.

        - Host must be a loopback name: stops DNS-rebinding attacks from web pages.
        - Origin, when a browser sends one, must be this app: stops other sites' scripts.
        - /api needs this launch's random token (header, or the cookie the page sets).
        """
        if _hostname(request.headers.get("host", "")) not in hosts:
            return PlainTextResponse("Forbidden host", status_code=403)
        origin = request.headers.get("origin")
        if origin and (origin == "null" or _hostname(urlsplit(origin).netloc) not in hosts):
            return PlainTextResponse("Forbidden origin", status_code=403)
        if request.url.path.startswith("/api/"):
            given = request.headers.get(TOKEN_HEADER) or request.cookies.get(TOKEN_COOKIE) or ""
            if not secrets.compare_digest(given.encode(), app.state.api_token.encode()):
                return JSONResponse({"detail": "Open Isle from its app icon."}, status_code=401)
        response: Response = await call_next(request)
        if request.url.path == "/" or request.url.path.startswith(("/static/", "/assets/")):
            # always revalidate: after an update (or a self-update) the window must not run stale code
            response.headers["Cache-Control"] = "no-cache"
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        return response

    @app.post("/api/session")
    async def session(response: Response) -> dict[str, bool]:
        """The page presents the launch token once; this cookie then covers iframes and links."""
        response.set_cookie(TOKEN_COOKIE, app.state.api_token, httponly=True, samesite="strict", path="/")
        return {"ok": True}

    updates = UpdateChecker(rt.paths, rt.settings.updates.sources)

    def get_chat(cid: str) -> Chat:
        chat = rt.store.get_chat(cid)
        if not chat:
            raise HTTPException(404, "chat not found")
        return chat

    # ------------------------------------------------------------- UI files
    @app.get("/", response_class=HTMLResponse)
    async def index() -> HTMLResponse:
        html_text = (WEB_DIR / "index.html").read_text()

        def versioned(m: re.Match[str]) -> str:
            # app.js?v=<modified time>: a new version always gets a new URL, so no stale cache
            f = WEB_DIR / m.group(2)
            v = int(f.stat().st_mtime) if f.exists() else 0
            return f'{m.group(1)}/static/{m.group(2)}?v={v}"'

        return HTMLResponse(re.sub(r'((?:src|href)=")/static/([\w./-]+)"', versioned, html_text))

    app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")
    if ASSETS_DIR.exists():
        app.mount("/assets", StaticFiles(directory=ASSETS_DIR), name="assets")

    # --------------------------------------------------------------- status
    @app.get("/api/status")
    async def status() -> dict[str, Any]:
        return {
            "version": __version__,
            "owner": app.state.owner,
            "model": rt.model.info(),
            "mcp": rt.mcp.status(),
            "skills": [{"name": s.name, "description": s.description} for s in rt.skills.list()],
            "data_dir": str(rt.paths.home),
            "running": list(rt.runs),
            "memory": rt.memory_state,
            "notice": rt.notice,
            "auto_default": rt.is_auto(None),
            "download": rt.downloader.progress(),
        }

    # ------------------------------------------------------------ statistics
    @app.get("/api/stats")
    async def stats(days: int = 30) -> dict[str, Any]:
        return rt.store.stats(max(1, min(days, 3650)))

    # ---------------------------------------------------------------- models
    @app.get("/api/models")
    async def models_list(context: int = 0) -> dict[str, Any]:
        """Everything on this Mac, what's running, the catalog, and whether each fits right now."""
        local = await asyncio.to_thread(scan_local)
        served = await scan_servers()
        rt.known_models = {m.id: m for m in [*local, *served]}
        mem = await asyncio.to_thread(rt.read_memory)
        ctx = context or rt.context_for(None)

        def with_fit(model_id: str, d: dict[str, Any]) -> dict[str, Any]:
            fit = rt.fit_for(model_id, ctx, mem)
            d["fit"] = asdict(fit) if fit else None
            d["compare"] = comparison(model_id)
            return d

        have = {m.id for m in local}
        partial = await asyncio.to_thread(partial_downloads, rt.downloader.hub, have)
        return {
            "context": ctx,
            "default": rt.model_id_for(None),
            "active": rt.model.info(),
            "memory": mem.to_json(),
            "local": [with_fit(m.id, m.to_json()) for m in local],
            "served": [with_fit(m.id, m.to_json()) for m in served],
            "catalog": [
                with_fit(
                    c.repo,
                    {
                        "id": c.repo,
                        "name": c.label,
                        "note": c.note,
                        "size_gb": round(c.weights / 2**30, 1),
                        "downloaded": c.repo in have,
                        "vision": c.vision,
                        "partial_gb": round(partial[c.repo] / 2**30, 2) if c.repo in partial else None,
                    },
                )
                for c in CATALOG
            ],
            "download": rt.downloader.progress(),
        }

    @app.get("/api/pool")
    async def pool_status() -> dict[str, Any]:
        """The 'Models in memory' panel."""
        mem = await asyncio.to_thread(rt.read_memory) if rt.manage_model else None
        return {
            "loaded": rt.pool.status(mem),
            "idle_unload_minutes": rt.settings.idle_unload_minutes,
            "auto_default": rt.is_auto(None),
        }

    @app.post("/api/chats/{cid}/model-choice/{rid}")
    async def model_choice(cid: str, rid: str, body: ChoiceBody) -> dict[str, bool]:
        if not rt.answer_choice(cid, rid, body.choice, body.remember):
            raise HTTPException(404, "That question has already been answered.")
        return {"ok": True}

    @app.get("/api/sharing")
    async def sharing_get() -> dict[str, Any]:
        return {"remembered": rt.settings.sharing_choices}

    @app.post("/api/sharing/reset")
    async def sharing_reset() -> dict[str, Any]:
        rt.settings.sharing_choices = {}
        save_settings(rt.paths, rt.settings)
        return {"remembered": {}}

    @app.post("/api/pool/unload")
    async def pool_unload(body: ModelPick) -> dict[str, Any]:
        if not await rt.pool.unload(body.model):
            raise HTTPException(400, "That model is busy, shared with another app, or not loaded.")
        return {"loaded": rt.pool.status()}

    @app.post("/api/models/fit")
    async def model_fit(body: ModelPick) -> dict[str, Any]:
        fit = await asyncio.to_thread(rt.fit_for, body.model, body.context or rt.context_for(None))
        return {"fit": asdict(fit) if fit else None}

    @app.post("/api/models/default")
    async def model_default(body: ModelPick) -> dict[str, Any]:
        new = rt.settings.model_copy(update={"default_model": body.model, "default_context": body.context})
        await rt.apply_settings(new)
        return {"default": rt.model_id_for(None), "context": rt.context_for(None)}

    @app.post("/api/models/download")
    async def model_download(body: DownloadBody) -> dict[str, Any]:
        """Only ever called from your click on a Download button."""
        entry = next((c for c in CATALOG if c.repo == body.repo), None)
        if entry is None:
            raise HTTPException(400, "Only models from the recommended list can be downloaded here.")
        try:
            rt.downloader.start(entry.repo, entry.weights)
        except (RuntimeError, ValueError) as e:
            raise HTTPException(400, str(e)) from e
        return {"download": rt.downloader.progress()}

    @app.post("/api/models/download/cancel")
    async def model_download_cancel() -> dict[str, Any]:
        rt.downloader.cancel()
        return {"download": rt.downloader.progress()}

    @app.post("/api/model/{action}")
    async def model_action(action: str) -> dict[str, Any]:
        if action == "start":
            await rt.model.start()
        elif action == "stop":
            for run in list(rt.runs.values()):
                run.agent.cancel.set()
            await rt.model.stop()
        else:
            raise HTTPException(400, "action must be start or stop")
        return rt.model.info()

    @app.post("/api/focus")
    async def focus_window() -> dict[str, bool]:
        """Another click on the app icon: bring this window to the front."""
        fn = app.state.focus
        return {"focused": bool(fn and await asyncio.to_thread(fn))}

    @app.post("/api/quit")
    async def quit_app() -> dict[str, str]:
        if app.state.quit:
            app.state.quit()
        return {"status": "quitting"}

    # ------------------------------------------------------------- settings
    @app.get("/api/settings")
    async def get_settings() -> dict[str, Any]:
        return masked_settings(rt.settings)  # env and header values are hidden

    @app.put("/api/settings")
    async def put_settings(body: dict[str, Any]) -> dict[str, Any]:
        try:
            new = Settings.model_validate(body)
        except Exception as e:
            raise HTTPException(400, str(e)) from e
        old = rt.settings.mcp_servers
        new.mcp_servers = {n: unmask(c, old.get(n)) for n, c in new.mcp_servers.items()}
        await rt.apply_settings(new)
        return masked_settings(rt.settings)

    # ---------------------------------------------------------- MCP servers
    def mcp_view() -> dict[str, Any]:
        servers = []
        for st in rt.mcp.status():
            cfg = rt.settings.mcp_servers.get(st["name"])
            servers.append({**st, "entry": masked(cfg) if cfg else {}})
        return {"servers": servers}

    def known(name: str) -> None:
        if name not in rt.settings.mcp_servers:
            raise HTTPException(404, f"No MCP server called '{name}'.")

    @app.get("/api/mcp")
    async def mcp_list() -> dict[str, Any]:
        return mcp_view()

    @app.post("/api/mcp/servers")
    async def mcp_add(body: MCPAdd) -> dict[str, Any]:
        try:
            if body.entry is not None:
                if not body.name.strip():
                    raise ParseError("Give the server a name.")
                servers = parse_servers({body.name.strip(): body.entry})
            else:
                servers = parse_servers(body.text, default_name=body.name.strip())
        except ParseError as e:
            raise HTTPException(400, str(e)) from e
        result = await rt.add_mcp_servers(servers)
        return {**result, **mcp_view()}

    @app.put("/api/mcp/servers/{name}")
    async def mcp_edit(name: str, body: MCPEdit) -> dict[str, Any]:
        known(name)
        try:
            cfg = MCPServerConfig.model_validate(body.entry)
            await rt.update_mcp_server(name, cfg, (body.name or "").strip() or None)
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        return mcp_view()

    @app.delete("/api/mcp/servers/{name}")
    async def mcp_remove(name: str) -> dict[str, Any]:
        known(name)
        await rt.remove_mcp_server(name)
        return mcp_view()

    @app.post("/api/mcp/servers/{name}/enabled")
    async def mcp_toggle(name: str, body: MCPToggle) -> dict[str, Any]:
        known(name)
        await rt.set_mcp_enabled([name], body.enabled)
        return mcp_view()

    @app.post("/api/mcp/turn-on")
    async def mcp_turn_on(body: MCPNames) -> dict[str, Any]:
        """'Review and turn on': you have seen each command or URL in the list."""
        for n in body.names:
            known(n)
        await rt.set_mcp_enabled(body.names, True)
        return mcp_view()

    @app.post("/api/mcp/servers/{name}/reconnect")
    async def mcp_reconnect(name: str) -> dict[str, Any]:
        known(name)
        await rt.mcp.connect(name)
        return mcp_view()

    @app.post("/api/mcp/servers/{name}/tools/{tool}")
    async def mcp_tool_policy(name: str, tool: str, body: MCPPolicy) -> dict[str, Any]:
        known(name)
        try:
            await rt.set_tool_policy(name, tool, body.policy)
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        return mcp_view()

    @app.post("/api/mcp/servers/{name}/approve-tools")
    async def mcp_approve_tools(name: str) -> dict[str, Any]:
        known(name)
        rt.approve_mcp_tools(name)
        return mcp_view()

    @app.post("/api/mcp/servers/{name}/signin")
    async def mcp_signin(name: str, body: MCPSignIn) -> dict[str, Any]:
        """Step 1: discover and prepare. Returns the host and scopes for you to confirm."""
        known(name)
        try:
            p = await rt.mcp_sign_in(name, body.client_id.strip(), body.client_secret.strip())
        except NeedsClientId as e:
            return {"needs_client_id": True, "message": str(e)}
        except KeyError as e:
            raise HTTPException(400, "Only remote servers have a sign-in.") from e
        except Exception as e:
            raise HTTPException(400, f"Sign-in could not start: {e}") from e
        host = urlsplit(p.url).netloc
        state = parse_qs(urlsplit(p.url).query).get("state", [""])[0]
        return {"state": state, "host": host, "scopes": p.scopes.split() if p.scopes else []}

    @app.post("/api/mcp/signin/open")
    async def mcp_signin_open(body: MCPOpen) -> dict[str, Any]:
        """Step 2, after you confirmed: open that sign-in page (only one this app prepared)."""
        try:
            url = rt.oauth.url_for(body.state)
        except AuthError as e:
            raise HTTPException(400, str(e)) from e
        await asyncio.to_thread(app.state.open_url, url)
        return {"url": url}

    @app.post("/api/mcp/servers/{name}/signout")
    async def mcp_signout(name: str) -> dict[str, Any]:
        known(name)
        await rt.mcp_sign_out(name)
        return mcp_view()

    # ---------------------------------------------------------- skills, rules
    def skill_view() -> list[dict[str, Any]]:
        user = rt.paths.skills.resolve()
        return [
            {
                "name": sk.name,
                "description": sk.description,
                "enabled": sk.name not in rt.skills.disabled,
                "source": "yours" if user in sk.path.resolve().parents else "bundled",
            }
            for sk in rt.skills.all()
        ]

    def find_skill(name: str) -> Any:
        sk = next((x for x in rt.skills.all() if x.name == name), None)
        if sk is None:
            raise HTTPException(404, f"No skill called {name}.")
        return sk

    @app.get("/api/skills")
    async def skills_list() -> dict[str, Any]:
        return {"skills": skill_view(), "folder": str(rt.paths.skills)}

    @app.get("/api/skills/{name}")
    async def skill_get(name: str) -> dict[str, Any]:
        return {"name": name, "text": find_skill(name).path.read_text()}

    @app.post("/api/skills")
    async def skill_create(body: SkillBody) -> dict[str, Any]:
        name = body.name.strip().lower()
        if any(x.name == name for x in rt.skills.all()):
            raise HTTPException(400, f"A skill called {name} already exists.")
        try:
            write_user_skill(rt.paths.skills, name, skill_text(name, body.description, body.body))
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        return {"skills": skill_view()}

    @app.put("/api/skills/{name}")
    async def skill_save(name: str, body: SkillBody) -> dict[str, Any]:
        find_skill(name)
        try:
            write_user_skill(rt.paths.skills, name, body.text)  # bundled skills get your own copy
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        return {"skills": skill_view()}

    @app.delete("/api/skills/{name}")
    async def skill_delete(name: str) -> dict[str, Any]:
        sk = find_skill(name)
        user = rt.paths.skills.resolve()
        if user not in sk.path.resolve().parents:
            raise HTTPException(400, "Bundled skills can't be deleted; switch them off instead.")
        import shutil

        if sk.path.name == "SKILL.md":
            shutil.rmtree(sk.path.parent)
        else:
            sk.path.unlink()
        return {"skills": skill_view()}

    @app.post("/api/skills/{name}/enabled")
    async def skill_enabled(name: str, body: MCPToggle) -> dict[str, Any]:
        find_skill(name)
        disabled = set(rt.settings.disabled_skills)
        (disabled.discard if body.enabled else disabled.add)(name)
        rt.settings.disabled_skills = sorted(disabled)
        rt.skills.disabled = set(disabled)
        save_settings(rt.paths, rt.settings)
        return {"skills": skill_view()}

    @app.post("/api/skills/import/scan")
    async def skills_scan(chat_id: str = "") -> dict[str, Any]:
        """Looks in ~/.claude/skills (and the chat folder's .claude/skills). Only when you click Import."""
        roots = (
            [app.state.import_home / ".claude" / "skills"]
            if app.state.import_home
            else [Path.home() / ".claude" / "skills"]
        )
        chat = rt.store.get_chat(chat_id) if chat_id else None
        if chat:
            roots.append(Path(chat.workdir) / ".claude" / "skills")
        found = await asyncio.to_thread(scan_importable, *roots)
        have = {x.name for x in rt.skills.all()}
        rt.skill_scan = {f["id"]: f for f in found}
        return {"found": [{**f, "exists": f["name"] in have} for f in found]}

    @app.post("/api/skills/import")
    async def skills_import(body: MCPImport) -> dict[str, Any]:
        added, skipped = [], []
        for i in body.ids:
            if i not in getattr(rt, "skill_scan", {}):
                continue
            try:
                added.append(import_skill(rt.paths.skills, Path(i)))
            except (FileExistsError, ValueError) as e:
                skipped.append(str(e))
        return {"added": added, "skipped": skipped, "skills": skill_view()}

    @app.get("/api/rules")
    async def rules_get(project_id: str | None = None) -> dict[str, str]:
        return {"text": rt.rules.read(project_id)}

    @app.put("/api/rules")
    async def rules_put(body: RulesBody, project_id: str | None = None) -> dict[str, bool]:
        rt.rules.write(body.text, project_id)
        return {"ok": True}

    @app.get("/api/chats/{cid}/rules")
    async def chat_rules(cid: str) -> dict[str, Any]:
        active = rt.active_rules(get_chat(cid))
        return {
            "rules": [{k: v for k, v in r.items() if k != "text"} | {"chars": len(r["text"])} for r in active]
        }

    # ------------------------------------------------------ continue from Claude
    def make_import_chat(conv: Any, folder: str = "", pasted_summary: str = "") -> dict[str, Any]:
        workdir = folder or (conv.folder if conv.folder and Path(conv.folder).is_dir() else "")
        if workdir and not Path(workdir).expanduser().is_dir():
            raise HTTPException(400, f"Folder not found: {workdir}")
        chat = rt.store.create_chat(
            "↪ " + conv.title[:70],
            workdir=str(Path(workdir).expanduser()) if workdir else None,
            mode=rt.settings.default_permission_mode,
        )
        imports = rt.paths.home / "imports"
        imports.mkdir(parents=True, exist_ok=True)
        tfile = imports / f"{chat.id}.md"
        tfile.write_text(transcript_markdown(conv))
        summary = structured_summary(conv, str(tfile), pasted_summary)
        rt.store.update_chat(chat.id, summary=summary)
        rt.store.append_message(
            chat.id,
            {
                "role": "assistant",
                "ui_only": True,
                "kind": "import",
                "content": "",
                "summary": summary,
                "source": conv.source,
                "title": conv.title,
                "transcript": str(tfile),
                "turns": len(conv.turns),
            },
        )
        return {
            "chat": chat_json(rt, rt.store.get_chat(chat.id)),  # type: ignore[arg-type]
            "continue": "Continue this task from where the Claude conversation left off. Start by checking "
            "the current state (files, tests), then do the next step.",
        }

    @app.get("/api/bridge/prompt")
    async def bridge_prompt() -> dict[str, str]:
        return {"prompt": HANDOFF_PROMPT}

    @app.post("/api/bridge/paste")
    async def bridge_paste(body: PasteBody) -> dict[str, Any]:
        if len(body.text.strip()) < 20:
            raise HTTPException(400, "Paste a conversation or a handoff summary first.")
        conv, is_handoff = parse_paste(body.text, body.title.strip())
        return make_import_chat(conv, pasted_summary=body.text if is_handoff else "")

    @app.post("/api/bridge/export")
    async def bridge_export(file: UploadFile) -> dict[str, Any]:
        data = await file.read()
        try:
            convs = await asyncio.to_thread(load_export, data, file.filename or "")
        except (ValueError, Exception) as e:
            raise HTTPException(400, str(e)) from e
        rt.bridge_cache = {c.id: c for c in convs}
        return {"conversations": [c.listing() for c in convs]}

    @app.post("/api/bridge/claude-code/scan")
    async def bridge_cc_scan() -> dict[str, Any]:
        """Lists Claude Code sessions on this Mac. Only runs when you click."""
        convs = await asyncio.to_thread(scan_claude_code, app.state.import_home)
        rt.bridge_cache = {c.id: c for c in convs}
        return {"conversations": [c.listing() for c in convs]}

    @app.post("/api/bridge/import")
    async def bridge_import(body: BridgePick) -> dict[str, Any]:
        cache = getattr(rt, "bridge_cache", {})
        conv = cache.get(body.id)
        if conv is None:
            raise HTTPException(404, "Pick a conversation from the list again.")
        if conv.source == "claude-code":
            conv = await asyncio.to_thread(load_claude_code_session, Path(body.id)) or conv
            conv.id = body.id
        return make_import_chat(conv, folder=body.folder.strip())

    # ------------------------------------------------------- improve Isle
    SELF_BRIEF = (
        "[Improve Isle] You are changing Isle's own source code. Your working folder is a separate "
        "git worktree on its own branch, so the running app is not affected. Rules: keep the change small "
        "and focused; follow the existing style; add or update tests; run `uv run --offline pytest -q` and "
        "`uv run --offline ruff check .` here before you finish; never touch the user's data folder; don't "
        "weaken permission prompts, the sandbox, the Keychain or sign-in code. When done, reply with a short "
        "plain-language summary of what changed.\n\nThe change the user wants:\n"
    )

    def self_chat(cid: str) -> Chat:
        chat = get_chat(cid)
        if not chat.self_slug:
            raise HTTPException(400, "This isn't an 'Improve Isle' chat.")
        return chat

    @app.post("/api/self/start")
    async def self_start(body: SelfStart) -> dict[str, Any]:
        req = body.request.strip()
        if len(req) < 5:
            raise HTTPException(400, "Describe the change you want.")
        try:
            slug, wt = await asyncio.to_thread(rt.selfupdate.start, req)
        except RuntimeError as e:
            raise HTTPException(400, str(e)) from e
        chat = rt.store.create_chat("✨ " + req[:60], workdir=str(wt), mode="auto")
        rt.store.update_chat(chat.id, self_slug=slug)
        return {"chat": chat_json(rt, rt.store.get_chat(chat.id)), "message": SELF_BRIEF + req}  # type: ignore[arg-type]

    @app.post("/api/chats/{cid}/self/check")
    async def self_check(cid: str) -> dict[str, Any]:
        chat = self_chat(cid)
        if cid in rt.runs:
            raise HTTPException(409, "Wait for the agent to finish first.")
        summary = next(
            (
                m.get("content")
                for m in reversed(rt.store.messages(cid))
                if m.get("role") == "assistant" and m.get("content")
            ),
            "",
        )
        try:
            res = await asyncio.to_thread(rt.selfupdate.check, chat.self_slug, summary or "")
        except RuntimeError as e:
            raise HTTPException(400, str(e)) from e
        return {"check": asdict(res), "summary": summary}

    @app.post("/api/chats/{cid}/self/apply")
    async def self_apply(cid: str, body: SelfApply) -> dict[str, Any]:
        chat = self_chat(cid)
        summary = next(
            (
                m.get("content")
                for m in reversed(rt.store.messages(cid))
                if m.get("role") == "assistant" and m.get("content")
            ),
            "",
        )

        def rebuild() -> None:
            subprocess.run([str(APP_DIR / "launcher" / "make_app.sh")], cwd=APP_DIR, timeout=120, check=False)

        try:
            out = await asyncio.to_thread(
                rt.selfupdate.apply,
                chat.self_slug,
                lambda: rt.store.backup(rt.settings.backup_keep),
                body.confirm_security,
                body.approve_dependencies,
                summary or "",
                rebuild,
            )
        except PermissionError as e:
            raise HTTPException(409, str(e)) from e
        except RuntimeError as e:
            raise HTTPException(400, str(e)) from e
        if body.approve_dependencies:
            # approved new dependencies go into this project's own .venv only
            await asyncio.to_thread(
                subprocess.run, ["uv", "sync", "--extra", "desktop"], cwd=APP_DIR, timeout=900, check=False
            )
        rt.store.update_chat(cid, self_slug="")
        return out

    @app.post("/api/chats/{cid}/self/discard")
    async def self_discard(cid: str) -> dict[str, bool]:
        chat = self_chat(cid)
        await asyncio.to_thread(rt.selfupdate.discard, chat.self_slug)
        rt.store.update_chat(cid, self_slug="")
        return {"ok": True}

    @app.get("/api/self/history")
    async def self_history() -> dict[str, Any]:
        return {"history": list(reversed(rt.selfupdate.history()))}

    @app.post("/api/self/undo")
    async def self_undo() -> dict[str, Any]:
        try:
            return await asyncio.to_thread(rt.selfupdate.undo_last)
        except RuntimeError as e:
            raise HTTPException(400, str(e)) from e

    @app.post("/api/self/restart")
    async def self_restart() -> dict[str, str]:
        """Quit and open Isle again (chats are kept: they live in the data folder)."""
        restart_app(APP_DIR)
        if app.state.quit:
            app.state.quit()
        return {"status": "restarting"}

    @app.post("/api/notice/dismiss")
    async def notice_dismiss() -> dict[str, bool]:
        rt.notice = ""
        return {"ok": True}

    # ------------------------------------------------------------ connectors
    @app.get("/api/connectors")
    async def connectors() -> dict[str, Any]:
        items = with_status(load_catalog(), rt.settings.mcp_servers, rt.mcp.status())
        return {"connectors": items, "categories": sorted({c["category"] for c in items})}

    @app.post("/api/connectors/add")
    async def connector_add(body: ConnectorAdd) -> dict[str, Any]:
        item = next((c for c in load_catalog() if c["id"] == body.id), None)
        if item is None:
            raise HTTPException(404, "Unknown connector.")
        try:
            entry = fill_inputs(item["entry"], body.inputs, item.get("inputs", []))
            servers = parse_servers({(body.name or item["id"]).strip(): entry})
        except (ValueError, ParseError) as e:
            raise HTTPException(400, str(e)) from e
        result = await rt.add_mcp_servers(servers)
        return {**result, **mcp_view()}

    @app.get("/api/connectors/registry")
    async def connector_registry(q: str = "") -> dict[str, Any]:
        """Searches the official MCP Registry. Runs only when you click 'Browse more'."""
        if len(q.strip()) < 2:
            raise HTTPException(400, "Type at least 2 letters to search.")
        try:
            results = await search_registry(q.strip())
        except Exception as e:
            raise HTTPException(
                502, f"Couldn't reach the MCP Registry ({type(e).__name__}). Are you online?"
            ) from e
        return {"results": results}

    @app.post("/api/mcp/import/scan")
    async def mcp_import_scan() -> dict[str, Any]:
        """Reads other apps' MCP files. Only called when you click Import."""
        found, problems = await asyncio.to_thread(scan, app.state.import_home)
        rt.mcp_scan = {f.id: f for f in found}
        existing = set(rt.settings.mcp_servers)
        return {"found": [f.to_json(existing) for f in found], "problems": problems}

    @app.post("/api/mcp/import")
    async def mcp_import(body: MCPImport) -> dict[str, Any]:
        picked = [rt.mcp_scan[i] for i in body.ids if i in rt.mcp_scan]
        servers: dict[str, MCPServerConfig] = {}
        for f in picked:
            servers.setdefault(f.name, f.cfg)
        result = await rt.add_mcp_servers(servers)
        return {**result, **mcp_view()}

    @app.get("/oauth/callback", response_class=HTMLResponse)
    async def oauth_callback(
        state: str = "", code: str = "", error: str = "", error_description: str = ""
    ) -> HTMLResponse:
        def page(title: str, text: str, status: int = 200) -> HTMLResponse:
            body = (
                '<!doctype html><meta charset="utf-8"><title>Isle sign-in</title>'
                '<body style="background:#0b0d10;color:#f2f4f7;font:16px system-ui;padding:48px">'
                f"<h2>{html.escape(title)}</h2><p>{html.escape(text)}</p></body>"
            )
            return HTMLResponse(body, status_code=status, headers={"Referrer-Policy": "no-referrer"})

        if error:
            rt.oauth.pending.pop(state, None)
            return page("Sign-in was not completed", error_description or error, 400)
        try:
            name = await rt.mcp_sign_in_done(state, code)
        except Exception as e:
            return page("Sign-in failed", str(e), 400)
        return page(f"Signed in to {name}", "You can close this tab and go back to Isle.")

    # ------------------------------------------------------------- projects
    @app.get("/api/projects")
    async def projects() -> list[dict[str, Any]]:
        return rt.store.list_projects()

    @app.post("/api/projects")
    async def new_project(body: NewProject) -> dict[str, Any]:
        folder = body.folder
        if folder:
            p = Path(folder).expanduser()
            if not p.is_dir():
                raise HTTPException(400, f"Folder not found: {folder}")
            folder = str(p.resolve())
        return rt.store.create_project(body.name, folder)

    @app.delete("/api/projects/{pid}")
    async def delete_project(pid: str) -> dict[str, bool]:
        rt.store.delete_project(pid)
        return {"ok": True}

    @app.get("/api/memory")
    async def get_memory(project_id: str | None = None) -> dict[str, str]:
        return {"text": rt.memory.read(project_id)}

    @app.put("/api/memory")
    async def put_memory(body: MemoryBody, project_id: str | None = None) -> dict[str, bool]:
        rt.memory.write(body.text, project_id)
        return {"ok": True}

    # ------------------------------------------------------------- learning
    @app.get("/api/learning")
    async def learning_pending(chat_id: str | None = None) -> dict[str, Any]:
        return {"proposals": [asdict(p) for p in rt.learning.pending(chat_id)]}

    @app.post("/api/chats/{cid}/learn")
    async def learn(cid: str) -> dict[str, Any]:
        chat = get_chat(cid)
        try:
            found = await rt.learn_now(chat)
        except RuntimeError as e:
            raise HTTPException(409, str(e)) from e
        except PoolError as e:
            raise HTTPException(503, str(e)) from e
        return {"proposals": [asdict(p) for p in found]}

    @app.post("/api/learning/{pid}/save")
    async def learning_save(pid: str, body: ProposalEdits | None = None) -> dict[str, Any]:
        if body is not None and body.scope and body.scope not in ("project", "global"):
            raise HTTPException(400, "scope must be project or global")
        try:
            p = rt.save_proposal(pid, body.model_dump() if body else None)
        except KeyError as e:
            raise HTTPException(404, "No pending suggestion with that id.") from e
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        return {"proposal": asdict(p)}

    @app.post("/api/learning/{pid}/dismiss")
    async def learning_dismiss(pid: str) -> dict[str, Any]:
        p = rt.learning.get(pid)
        if p is None or p.status != "pending":
            raise HTTPException(404, "No pending suggestion with that id.")
        return {"proposal": asdict(rt.learning.set_status(pid, "dismissed"))}

    # ---------------------------------------------------------------- chats
    @app.get("/api/chats")
    async def chats() -> list[dict[str, Any]]:
        return [chat_json(rt, c) for c in rt.store.list_chats()]

    @app.post("/api/chats")
    async def new_chat(body: NewChat) -> dict[str, Any]:
        mode = body.mode or rt.settings.default_permission_mode
        chat = rt.store.create_chat(body.title, body.project_id, body.workdir, mode)
        return chat_json(rt, chat)

    @app.get("/api/chats/{cid}")
    async def get_chat_full(cid: str) -> dict[str, Any]:
        chat = get_chat(cid)
        return {**chat_json(rt, chat), "messages": rt.store.messages(cid), "usage": rt.context_usage(chat)}

    @app.patch("/api/chats/{cid}")
    async def patch_chat(cid: str, body: ChatPatch) -> dict[str, Any]:
        get_chat(cid)
        fields = body.model_dump(exclude_none=True)
        if "mode" in fields and fields["mode"] not in ("ask", "auto", "readonly"):
            raise HTTPException(400, "mode must be ask, auto or readonly")
        if "effort" in fields and fields["effort"] not in ("", "low", "medium", "high", "max"):
            raise HTTPException(400, "effort must be low, medium, high or max")
        if "context" in fields and not (0 <= fields["context"] <= 1_048_576):
            raise HTTPException(400, "context out of range")
        if "workdir" in fields:
            p = Path(fields["workdir"]).expanduser()
            p.mkdir(parents=True, exist_ok=True)
            fields["workdir"] = str(p.resolve())
        if fields:
            rt.store.update_chat(cid, **fields)
        return chat_json(rt, get_chat(cid))

    @app.delete("/api/chats/{cid}")
    async def delete_chat(cid: str) -> dict[str, bool]:
        if cid in rt.runs:
            rt.runs[cid].agent.cancel.set()
        rt.store.delete_chat(cid)
        return {"ok": True}

    @app.post("/api/chats/{cid}/send")
    async def send(cid: str, body: SendBody) -> StreamingResponse:
        chat = get_chat(cid)
        text = body.text.strip()
        if not text:
            raise HTTPException(400, "empty message")
        parts: list[dict[str, Any]] = []
        meta: dict[str, Any] = {}
        images = any(Path(a).suffix.lower() in IMAGE_EXT for a in body.attachments)
        plan = await asyncio.to_thread(rt.plan_route, chat, body.text, images)
        if body.attachments:
            wd = Path(chat.workdir).resolve()
            items = []
            for rel in body.attachments[:20]:
                p = (wd / rel).resolve()
                if not p.is_file() or wd not in p.parents:
                    raise HTTPException(400, f"Attachment not found: {rel}")
                items.append(await asyncio.to_thread(process, wd, str(p.relative_to(wd))))
            sees = plan.vision
            text += "\n\n" + attachment_note(wd, items, sees, ATTACH_MARK)
            if sees:
                parts = [image_part(wd / a.path) for a in items if a.kind == "image"]
            meta = {
                "attachments": [
                    {"path": a.path, "name": a.name, "kind": a.kind, "size": a.size} for a in items
                ]
            }
        if chat.title == "New chat":
            rt.store.update_chat(cid, title=short_title(body.text))
        try:
            run = rt.start_run(rt.store.get_chat(cid) or chat, text, parts, meta, plan)
        except RuntimeError as e:
            raise HTTPException(409, str(e)) from e

        async def events() -> AsyncIterator[str]:
            yield f"data: {json.dumps({'type': 'start', 'chat_id': cid})}\n\n"
            while True:
                ev = await run.queue.get()
                if ev is None:
                    yield f"data: {json.dumps({'type': 'end'})}\n\n"
                    break
                yield f"data: {json.dumps(ev, default=str)}\n\n"

        return StreamingResponse(
            events(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.post("/api/chats/{cid}/stop")
    async def stop(cid: str) -> dict[str, bool]:
        run = rt.runs.get(cid)
        if run:
            run.agent.cancel.set()
        return {"ok": bool(run)}

    @app.post("/api/chats/{cid}/permissions/{rid}")
    async def answer_permission(cid: str, rid: str, body: PermissionAnswer) -> dict[str, bool]:
        run = rt.runs.get(cid)
        fut = run.permissions.get(rid) if run else None
        if not run or not fut or fut.done():
            raise HTTPException(404, "no pending request")
        if body.allow and body.always:
            tool = run.pending_tools.get(rid)
            if tool:
                run.always_allow.add(tool)
        fut.set_result(body.allow)
        return {"ok": True}

    @app.post("/api/chats/{cid}/refresh")
    async def refresh(cid: str) -> dict[str, Any]:
        chat = get_chat(cid)
        if cid in rt.runs:
            raise HTTPException(409, "Stop the chat before refreshing.")
        rt.refresh(chat)
        chat = get_chat(cid)
        return {**chat_json(rt, chat), "usage": rt.context_usage(chat)}

    @app.post("/api/chats/{cid}/compact")
    async def compact(cid: str) -> dict[str, Any]:
        chat = get_chat(cid)
        if cid in rt.runs:
            raise HTTPException(409, "Stop the chat before compacting.")
        done = await rt.compact(chat)
        chat = get_chat(cid)
        return {"compacted": done, "summary": chat.summary, "usage": rt.context_usage(chat)}

    @app.post("/api/chats/{cid}/upload")
    async def upload(cid: str, file: UploadFile) -> dict[str, Any]:
        chat = get_chat(cid)
        name = re.sub(r"[^\w.\- ]", "_", Path(file.filename or "file").name) or "file"
        data = await file.read(MAX_BYTES + 1)
        try:
            check_upload(name, data)
        except AttachmentError as e:
            raise HTTPException(400, str(e)) from e
        dest_dir = Path(chat.workdir) / "attachments"
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / name
        n = 1
        while dest.exists():
            dest = dest_dir / f"{Path(name).stem}-{n}{Path(name).suffix}"
            n += 1
        dest.write_bytes(data)
        att = await asyncio.to_thread(process, Path(chat.workdir), str(dest.relative_to(chat.workdir)))
        return {**att.to_json(), "sees_images": rt.model_cfg_for(chat).vision}

    @app.get("/api/vision")
    async def vision_status() -> dict[str, Any]:
        return {"installed": vision_available()}

    @app.post("/api/vision/enable")
    async def vision_enable() -> dict[str, Any]:
        """Only from your click: installs mlx-vlm into Isle's own .venv (a download)."""
        if vision_available():
            return {"installed": True}
        proc = await asyncio.to_thread(
            subprocess.run,
            ["uv", "pip", "install", "--python", sys.executable, "mlx-vlm"],
            cwd=APP_DIR,
            capture_output=True,
            text=True,
            timeout=1800,
        )
        import importlib

        importlib.invalidate_caches()
        if proc.returncode != 0:
            raise HTTPException(502, "The install didn't finish: " + (proc.stderr or proc.stdout)[-400:])
        return {"installed": vision_available()}

    @app.get("/api/chats/{cid}/file")
    async def chat_file(cid: str, path: str) -> PlainTextResponse:
        chat = get_chat(cid)
        p = safe_path(chat, path)
        try:
            return PlainTextResponse(p.read_text())
        except UnicodeDecodeError as e:
            raise HTTPException(415, "binary file") from e

    @app.get("/api/chats/{cid}/raw/{path:path}")
    async def chat_raw(cid: str, path: str) -> FileResponse:
        return FileResponse(safe_path(get_chat(cid), path))

    # -------------------------------------------------------------- updates
    @app.get("/api/updates")
    async def list_updates() -> list[dict[str, Any]]:
        return updates.proposals()

    @app.post("/api/updates/check")
    async def check_updates() -> dict[str, Any]:
        if rt.model.status != "ready":
            raise HTTPException(409, "Turn the model on first: it reads the release notes.")
        updates.sources = rt.settings.updates.sources
        return await updates.check(rt.provider)

    @app.post("/api/updates/{pid}/{action}")
    async def update_action(pid: str, action: str) -> dict[str, Any]:
        if action == "dismiss":
            p = updates.set_status(pid, "dismissed")
            return {"proposal": p}
        if action != "approve":
            raise HTTPException(400, "action must be approve or dismiss")
        p = updates.set_status(pid, "approved")
        if not p:
            raise HTTPException(404, "proposal not found")
        chat = rt.store.create_chat(f"Update: {p['title']}"[:60], None, str(APP_DIR), "ask")
        return {"proposal": p, "chat": chat_json(rt, chat), "task": build_task(p)}

    return app


def safe_path(chat: Chat, path: str) -> Path:
    root = Path(chat.workdir).resolve()
    p = (root / path).resolve()
    try:
        p.relative_to(root)
    except ValueError as e:
        raise HTTPException(403, "outside the working folder") from e
    if not p.is_file():
        raise HTTPException(404, "file not found")
    return p
