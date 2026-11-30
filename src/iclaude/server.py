"""The local web server: a JSON API plus the bundled web UI. Listens on 127.0.0.1 only."""

from __future__ import annotations

import json
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import __version__
from .config import Settings
from .runtime import APP_DIR, Runtime
from .storage import Chat
from .updates import UpdateChecker, build_task

WEB_DIR = APP_DIR / "web"
ASSETS_DIR = APP_DIR / "assets"
TEXT_INLINE_LIMIT = 20_000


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


def chat_json(rt: Runtime, chat: Chat) -> dict[str, Any]:
    d = chat.to_dict()
    d["running"] = chat.id in rt.runs
    return d


def create_app(rt: Runtime) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        await rt.startup()
        yield
        await rt.shutdown()

    app = FastAPI(title="iClaude", version=__version__, lifespan=lifespan)
    app.state.rt = rt
    app.state.quit = None  # set by the launcher to a callable that stops the server
    updates = UpdateChecker(rt.paths, rt.settings.updates.sources)

    def get_chat(cid: str) -> Chat:
        chat = rt.store.get_chat(cid)
        if not chat:
            raise HTTPException(404, "chat not found")
        return chat

    # ------------------------------------------------------------- UI files
    @app.get("/", response_class=HTMLResponse)
    async def index() -> HTMLResponse:
        return HTMLResponse((WEB_DIR / "index.html").read_text())

    app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")
    if ASSETS_DIR.exists():
        app.mount("/assets", StaticFiles(directory=ASSETS_DIR), name="assets")

    # --------------------------------------------------------------- status
    @app.get("/api/status")
    async def status() -> dict[str, Any]:
        return {
            "version": __version__,
            "model": rt.model.info(),
            "mcp": rt.mcp.status(),
            "skills": [{"name": s.name, "description": s.description} for s in rt.skills.list()],
            "data_dir": str(rt.paths.home),
            "running": list(rt.runs),
        }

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

    @app.post("/api/quit")
    async def quit_app() -> dict[str, str]:
        if app.state.quit:
            app.state.quit()
        return {"status": "quitting"}

    # ------------------------------------------------------------- settings
    @app.get("/api/settings")
    async def get_settings() -> dict[str, Any]:
        return rt.settings.model_dump()

    @app.put("/api/settings")
    async def put_settings(body: dict[str, Any]) -> dict[str, Any]:
        try:
            new = Settings.model_validate(body)
        except Exception as e:
            raise HTTPException(400, str(e)) from e
        await rt.apply_settings(new)
        return rt.settings.model_dump()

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
        if body.attachments:
            text += "\n\n" + attachment_note(Path(chat.workdir), body.attachments)
        if chat.title == "New chat":
            title = re.sub(r"\s+", " ", body.text.strip())[:60]
            rt.store.update_chat(cid, title=title)
        try:
            run = rt.start_run(rt.store.get_chat(cid) or chat, text)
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
    async def upload(cid: str, file: UploadFile) -> dict[str, str]:
        chat = get_chat(cid)
        name = re.sub(r"[^\w.\- ]", "_", Path(file.filename or "file").name) or "file"
        dest_dir = Path(chat.workdir) / "attachments"
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / name
        n = 1
        while dest.exists():
            dest = dest_dir / f"{dest.stem}-{n}{dest.suffix}"
            n += 1
        dest.write_bytes(await file.read())
        return {"path": str(dest.relative_to(chat.workdir)), "name": dest.name}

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


def attachment_note(workdir: Path, rels: list[str]) -> str:
    parts = ["Attached files (saved in the working folder):"]
    for rel in rels:
        p = (workdir / rel).resolve()
        line = f"- {rel}"
        try:
            if p.stat().st_size <= TEXT_INLINE_LIMIT:
                content = p.read_text()
                lang = p.suffix.lstrip(".")
                line += f"\n```{lang}\n{content}\n```"
        except (UnicodeDecodeError, OSError):
            line += " (binary file; use tools to inspect it)"
        parts.append(line)
    return "\n".join(parts)
