"""A tiny remote MCP server plus a fake OAuth server, for tests. Runs on 127.0.0.1 only.

Modes:
  json     Streamable HTTP, answers as plain JSON
  sse      Streamable HTTP, answers as an SSE stream
  legacy   only the old HTTP+SSE transport: POST /mcp gives 405, GET /mcp is the event stream

With ``require_auth`` every MCP request needs a Bearer token issued by the fake OAuth server.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import secrets
import socket
import threading
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlencode

import uvicorn
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse, StreamingResponse

TOOLS_PAGE_1 = [
    {
        "name": "shout",
        "description": "Upper-case some text",
        "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]},
        "annotations": {"readOnlyHint": True},
    }
]
TOOLS_PAGE_2 = [
    {
        "name": "send_note",
        "description": "Send a note somewhere",
        "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}}},
    }
]


@dataclass
class FakeState:
    mode: str = "json"
    require_auth: bool = False
    base: str = ""
    sessions: set[str] = field(default_factory=set)
    seen_session_ids: list[str | None] = field(default_factory=list)
    valid_tokens: set[str] = field(default_factory=set)
    codes: dict[str, dict[str, str]] = field(default_factory=dict)
    refresh_tokens: dict[str, str] = field(default_factory=dict)
    clients: set[str] = field(default_factory=set)
    authorize_params: dict[str, str] = field(default_factory=dict)
    token_requests: list[dict[str, str]] = field(default_factory=list)
    requests: int = 0
    queues: dict[str, asyncio.Queue[dict[str, Any]]] = field(default_factory=dict)
    issued: int = 0

    def new_tokens(self) -> dict[str, Any]:
        self.issued += 1
        access, refresh = f"access-{self.issued}", f"refresh-{self.issued}"
        self.valid_tokens.add(access)
        self.refresh_tokens[refresh] = access
        return {"access_token": access, "refresh_token": refresh, "token_type": "Bearer", "expires_in": 3600}


def handle_rpc(msg: dict[str, Any], session: str | None) -> dict[str, Any] | None:
    method, mid = msg.get("method"), msg.get("id")
    if mid is None:
        return None
    if method == "initialize":
        result: Any = {
            "protocolVersion": "2025-06-18",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "fake-remote", "version": "1"},
        }
    elif method == "tools/list":
        cursor = (msg.get("params") or {}).get("cursor")
        result = (
            {"tools": TOOLS_PAGE_2} if cursor == "page-2" else {"tools": TOOLS_PAGE_1, "nextCursor": "page-2"}
        )
    elif method == "tools/call":
        p = msg.get("params") or {}
        text = (p.get("arguments") or {}).get("text", "")
        if p.get("name") == "shout":
            result = {"content": [{"type": "text", "text": text.upper()}], "isError": False}
        else:
            result = {"content": [{"type": "text", "text": f"sent: {text}"}], "isError": False}
    else:
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "unknown method"}}
    return {"jsonrpc": "2.0", "id": mid, "result": result}


def make_app(state: FakeState) -> FastAPI:
    app = FastAPI()

    def unauthorized() -> Response:
        meta = f"{state.base}/.well-known/oauth-protected-resource/mcp"
        return Response(status_code=401, headers={"WWW-Authenticate": f'Bearer resource_metadata="{meta}"'})

    def authorized(request: Request) -> bool:
        if not state.require_auth:
            return True
        auth = request.headers.get("authorization", "")
        return auth.startswith("Bearer ") and auth[7:] in state.valid_tokens

    @app.post("/mcp")
    async def mcp_post(request: Request) -> Response:
        state.requests += 1
        if state.mode == "legacy":
            return Response(status_code=405)
        if not authorized(request):
            return unauthorized()
        msg = await request.json()
        sid = request.headers.get("mcp-session-id")
        headers = {}
        if msg.get("method") == "initialize":
            sid = secrets.token_hex(8)
            state.sessions.add(sid)
            headers["Mcp-Session-Id"] = sid
        else:
            state.seen_session_ids.append(sid)
            if sid not in state.sessions:
                return Response(status_code=400, content="missing or unknown session")
        reply = handle_rpc(msg, sid)
        if reply is None:
            return Response(status_code=202)
        if state.mode == "sse":

            async def events() -> AsyncIterator[bytes]:
                note = {"jsonrpc": "2.0", "method": "notifications/message", "params": {"data": "working"}}
                yield f"event: message\ndata: {json.dumps(note)}\n\n".encode()
                yield f"event: message\ndata: {json.dumps(reply)}\n\n".encode()

            return StreamingResponse(events(), media_type="text/event-stream", headers=headers)
        return JSONResponse(reply, headers=headers)

    @app.delete("/mcp")
    async def mcp_delete(request: Request) -> Response:
        state.sessions.discard(request.headers.get("mcp-session-id", ""))
        return Response(status_code=200)

    @app.get("/mcp")
    async def legacy_stream(request: Request) -> Response:
        state.requests += 1
        if state.mode != "legacy":
            return Response(status_code=405)
        if not authorized(request):
            return unauthorized()
        sid = secrets.token_hex(8)
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        state.queues[sid] = queue

        async def events() -> AsyncIterator[bytes]:
            yield f"event: endpoint\ndata: /messages?session={sid}\n\n".encode()
            while True:
                try:
                    msg = await asyncio.wait_for(queue.get(), 0.5)
                except TimeoutError:
                    if await request.is_disconnected():
                        return
                    yield b": ping\n\n"
                    continue
                yield f"event: message\ndata: {json.dumps(msg)}\n\n".encode()

        return StreamingResponse(events(), media_type="text/event-stream")

    @app.post("/messages")
    async def legacy_post(request: Request, session: str) -> Response:
        state.requests += 1
        if session not in state.queues:
            return Response(status_code=404)
        reply = handle_rpc(await request.json(), session)
        if reply is not None:
            await state.queues[session].put(reply)
        return Response(status_code=202)

    # ---------------------------------------------------------------- OAuth
    @app.get("/.well-known/oauth-protected-resource/mcp")
    async def prm() -> dict[str, Any]:
        return {
            "resource": f"{state.base}/mcp",
            "authorization_servers": [f"{state.base}/auth"],
            "scopes_supported": ["notes"],
        }

    @app.get("/.well-known/oauth-authorization-server/auth")
    async def as_meta() -> dict[str, Any]:
        return {
            "issuer": f"{state.base}/auth",
            "authorization_endpoint": f"{state.base}/auth/authorize",
            "token_endpoint": f"{state.base}/auth/token",
            "registration_endpoint": f"{state.base}/auth/register",
            "code_challenge_methods_supported": ["S256"],
        }

    @app.post("/auth/register")
    async def register(request: Request) -> Response:
        body = await request.json()
        client_id = "client-" + secrets.token_hex(4)
        state.clients.add(client_id)
        return JSONResponse({"client_id": client_id, "redirect_uris": body["redirect_uris"]}, status_code=201)

    @app.get("/auth/authorize")
    async def authorize(request: Request) -> Response:
        q = dict(request.query_params)
        state.authorize_params = q
        assert q["client_id"] in state.clients and q["code_challenge_method"] == "S256"
        code = secrets.token_hex(8)
        state.codes[code] = q
        return RedirectResponse(f"{q['redirect_uri']}?{urlencode({'code': code, 'state': q['state']})}", 302)

    @app.post("/auth/token")
    async def token(request: Request) -> Response:
        form = dict((await request.form()).items())
        state.token_requests.append({k: str(v) for k, v in form.items()})
        if form.get("grant_type") == "authorization_code":
            q = state.codes.pop(str(form.get("code")), None)
            if q is None:
                return JSONResponse({"error": "invalid_grant"}, status_code=400)
            digest = hashlib.sha256(str(form["code_verifier"]).encode()).digest()
            challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
            if challenge != q["code_challenge"] or form.get("resource") != q.get("resource"):
                return JSONResponse({"error": "invalid_grant"}, status_code=400)
            return JSONResponse(state.new_tokens())
        if form.get("grant_type") == "refresh_token":
            old = state.refresh_tokens.pop(str(form.get("refresh_token")), None)
            if old is None:
                return JSONResponse({"error": "invalid_grant"}, status_code=400)
            state.valid_tokens.discard(old)
            return JSONResponse(state.new_tokens())
        return JSONResponse({"error": "unsupported_grant_type"}, status_code=400)

    return app


class FakeServer:
    """Run the fake app with uvicorn in a background thread on a free local port."""

    def __init__(self, mode: str = "json", require_auth: bool = False) -> None:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        self.base = f"http://127.0.0.1:{self.port}"
        self.state = FakeState(mode=mode, require_auth=require_auth, base=self.base)
        config = uvicorn.Config(
            make_app(self.state),
            host="127.0.0.1",
            port=self.port,
            log_level="error",
            timeout_graceful_shutdown=1,
        )
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    @property
    def url(self) -> str:
        return f"{self.base}/mcp"

    def __enter__(self) -> FakeServer:
        self.thread.start()
        for _ in range(200):
            if self.server.started:
                break
            time.sleep(0.02)
        return self

    def __exit__(self, *exc: object) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=5)
