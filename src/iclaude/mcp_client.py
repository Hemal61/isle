"""A small MCP client (stdio transport) so you can plug in more tools later.

Add servers to ``config.json`` under ``mcp_servers``:

    "mcp_servers": {
      "fetch": {"command": "uvx", "args": ["mcp-server-fetch"]}
    }

Each server's tools show up to the agent as ``<server>__<tool>``.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
from typing import Any

from .config import MCPServerConfig
from .tools.base import Tool, ToolContext, ToolResult

PROTOCOL_VERSION = "2025-06-18"


class MCPError(RuntimeError):
    pass


class MCPServer:
    def __init__(self, name: str, cfg: MCPServerConfig) -> None:
        self.name = name
        self.cfg = cfg
        self.proc: asyncio.subprocess.Process | None = None
        self._id = 0
        self._pending: dict[int, asyncio.Future[Any]] = {}
        self._reader: asyncio.Task[None] | None = None
        self.tools: list[dict[str, Any]] = []
        self.error = ""

    async def start(self, timeout: float = 30) -> None:
        env = {**os.environ, **self.cfg.env}
        self.proc = await asyncio.create_subprocess_exec(
            self.cfg.command,
            *self.cfg.args,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env=env,
        )
        self._reader = asyncio.create_task(self._read_loop())
        await self.request(
            "initialize",
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "iclaude", "version": "0.1.0"},
            },
            timeout,
        )
        await self.notify("notifications/initialized", {})
        result = await self.request("tools/list", {}, timeout)
        self.tools = list(result.get("tools", []))

    async def _read_loop(self) -> None:
        assert self.proc and self.proc.stdout
        while True:
            line = await self.proc.stdout.readline()
            if not line:
                break
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue
            mid = msg.get("id")
            if mid in self._pending and ("result" in msg or "error" in msg):
                fut = self._pending.pop(mid)
                if "error" in msg:
                    fut.set_exception(MCPError(str(msg["error"].get("message", msg["error"]))))
                else:
                    fut.set_result(msg["result"])
        for fut in self._pending.values():
            if not fut.done():
                fut.set_exception(MCPError(f"MCP server '{self.name}' closed"))
        self._pending.clear()

    async def _send(self, msg: dict[str, Any]) -> None:
        if not self.proc or not self.proc.stdin:
            raise MCPError("server not running")
        self.proc.stdin.write((json.dumps(msg) + "\n").encode())
        await self.proc.stdin.drain()

    async def request(self, method: str, params: dict[str, Any], timeout: float = 60) -> Any:
        self._id += 1
        fut: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        self._pending[self._id] = fut
        await self._send({"jsonrpc": "2.0", "id": self._id, "method": method, "params": params})
        return await asyncio.wait_for(fut, timeout)

    async def notify(self, method: str, params: dict[str, Any]) -> None:
        await self._send({"jsonrpc": "2.0", "method": method, "params": params})

    async def call_tool(self, name: str, args: dict[str, Any], timeout: float = 120) -> ToolResult:
        result = await self.request("tools/call", {"name": name, "arguments": args}, timeout)
        parts = []
        for c in result.get("content", []):
            if c.get("type") == "text":
                parts.append(c.get("text", ""))
            else:
                parts.append(f"[{c.get('type')} content]")
        return ToolResult("\n".join(parts) or "(no output)", is_error=bool(result.get("isError")))

    async def stop(self) -> None:
        if self._reader:
            self._reader.cancel()
        if self.proc and self.proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                self.proc.terminate()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self.proc.wait(), 5)


def _safe(name: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_]", "_", name)


class MCPManager:
    def __init__(self, servers: dict[str, MCPServerConfig]) -> None:
        self.configs = servers
        self.servers: dict[str, MCPServer] = {}

    async def start_all(self) -> None:
        for name, cfg in self.configs.items():
            if not cfg.enabled:
                continue
            srv = MCPServer(name, cfg)
            try:
                await srv.start()
            except Exception as e:  # a broken server must not stop the app
                srv.error = str(e) or type(e).__name__
                await srv.stop()
            self.servers[name] = srv

    async def stop_all(self) -> None:
        for srv in self.servers.values():
            await srv.stop()

    def status(self) -> list[dict[str, Any]]:
        return [
            {"name": n, "tools": [t["name"] for t in s.tools], "error": s.error}
            for n, s in self.servers.items()
        ]

    def tools(self) -> list[Tool]:
        out: list[Tool] = []
        for sname, srv in self.servers.items():
            if srv.error:
                continue
            for t in srv.tools:
                out.append(self._wrap(sname, srv, t))
        return out

    @staticmethod
    def _wrap(sname: str, srv: MCPServer, spec: dict[str, Any]) -> Tool:
        tname = spec["name"]

        async def run(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
            return await srv.call_tool(tname, args, timeout=ctx.timeout_s)

        schema = spec.get("inputSchema") or {"type": "object", "properties": {}}
        annotations = spec.get("annotations") or {}
        kind = "read" if annotations.get("readOnlyHint") else "exec"
        return Tool(
            name=f"{_safe(sname)}__{_safe(tname)}",
            description=f"[MCP {sname}] {spec.get('description', '')}".strip(),
            parameters=schema,
            kind=kind,  # type: ignore[arg-type]
            run=run,
        )
