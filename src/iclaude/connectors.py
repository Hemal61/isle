"""The Connectors screen: a verified catalog of MCP servers, plus a search of the official
MCP Registry that only runs when you click "Browse more" (it uses the internet)."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import httpx

from .config import MCPServerConfig

CATALOG_FILE = Path(__file__).resolve().parents[2] / "assets" / "catalog" / "connectors.json"
REGISTRY = "https://registry.modelcontextprotocol.io/v0/servers"


def load_catalog(path: Path = CATALOG_FILE) -> list[dict[str, Any]]:
    try:
        data = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return []
    return [c for c in data.get("connectors", []) if isinstance(c, dict) and c.get("id")]


def fill_inputs(
    entry: dict[str, Any], values: dict[str, str], inputs: list[dict[str, Any]]
) -> dict[str, Any]:
    """Replace {NAME} placeholders with what you typed (or the default). Paths starting with ~ expand."""
    vals = {i["id"]: (values.get(i["id"]) or i.get("default") or "").strip() for i in inputs}
    missing = [i.get("label", i["id"]) for i in inputs if not vals[i["id"]]]
    if missing:
        raise ValueError("Please fill in: " + ", ".join(missing))

    def sub(s: str) -> str:
        out = re.sub(r"\{([A-Z_]+)\}", lambda m: vals.get(m.group(1), m.group(0)), s)
        return str(Path(out).expanduser()) if out.startswith("~") else out

    e = json.loads(json.dumps(entry))
    if "args" in e:
        e["args"] = [sub(a) for a in e["args"]]
    if "env" in e:
        e["env"] = {k: sub(v) for k, v in e["env"].items()}
    return e


def _identity(c: MCPServerConfig) -> tuple[str, str]:
    """What program a local server really is: `xcrun mcpbridge` and /.../mcpbridge are the same."""
    args = [a for a in c.args if not a.startswith("-")]
    prog = Path(c.command).name
    if prog == "xcrun" and args:
        return args[0], ""
    if prog in ("npx", "uvx", "pipx", "bunx") and args:
        return prog, re.sub(r"@[^/@]*$", "", args[0]) if args[0].count("@") > (
            1 if args[0].startswith("@") else 0
        ) else args[0]
    return prog, ""


def same_server(a: MCPServerConfig, b: MCPServerConfig) -> bool:
    if a.remote or b.remote:
        return a.remote and b.remote and a.url.rstrip("/") == b.url.rstrip("/")
    return _identity(a) == _identity(b)


def with_status(
    catalog: list[dict[str, Any]], servers: dict[str, MCPServerConfig], status: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    by_name = {s["name"]: s for s in status}
    out = []
    for c in catalog:
        probe = MCPServerConfig.model_validate(
            {**c["entry"], "args": [a for a in c["entry"].get("args", []) if "{" not in a]}
        )
        installed = next((n for n, cfg in servers.items() if same_server(cfg, probe)), "")
        st = by_name.get(installed, {})
        out.append(
            {**c, "installed": installed, "status": st.get("status", ""), "enabled": st.get("enabled", False)}
        )
    return out


def registry_entry(server: dict[str, Any]) -> dict[str, Any] | None:
    """Turn a registry record into an mcpServers entry we can run (remote URL, npm or PyPI)."""
    for r in server.get("remotes") or []:
        url = r.get("url") or ""
        if url.startswith("https://"):
            t = (r.get("type") or r.get("transport_type") or "").lower()
            return {"type": "sse" if t == "sse" else "http", "url": url}
    for p in server.get("packages") or []:
        kind = (p.get("registryType") or p.get("registry_type") or "").lower()
        ident = p.get("identifier") or p.get("name") or ""
        if not re.fullmatch(r"[@A-Za-z0-9_./-]+", ident):
            continue
        if kind == "npm":
            return {"command": "npx", "args": ["-y", ident]}
        if kind == "pypi":
            return {"command": "uvx", "args": [ident]}
    return None


async def search_registry(
    query: str, client: httpx.AsyncClient | None = None, limit: int = 40
) -> list[dict[str, Any]]:
    """Only called from your click. Results are community listings: not checked by iClaude."""
    own = client is None
    client = client or httpx.AsyncClient(timeout=20, follow_redirects=True)
    try:
        r = await client.get(REGISTRY, params={"search": query[:80], "limit": str(limit)})
        r.raise_for_status()
        data = r.json()
    finally:
        if own:
            await client.aclose()
    seen: set[str] = set()
    out = []
    for item in data.get("servers", []):
        s = item.get("server", item)
        name = str(s.get("name") or "")
        if not name or name in seen:
            continue
        seen.add(name)
        entry = registry_entry(s)
        if entry is None:
            continue
        out.append(
            {
                "id": "registry:" + name,
                "name": name.split("/")[-1],
                "registry_name": name,
                "description": str(s.get("description") or "")[:300],
                "kind": "remote" if "url" in entry else "local",
                "internet": True if "url" in entry else None,
                "entry": entry,
                "source": (s.get("repository") or {}).get("url") or f"{REGISTRY}?search={name}",
                "community": True,
            }
        )
    return out
