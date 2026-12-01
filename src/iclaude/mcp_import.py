"""Read MCP server lists the way other AI apps write them, and import them on request.

Nothing here runs by itself: the app only reads these files when you click "Import".

Supported sources (paths relative to your home folder):
  Claude Desktop  Library/Application Support/Claude/claude_desktop_config.json   (mcpServers)
  Claude Code     .claude.json (mcpServers, plus each project's), .claude/settings.json
  Cursor          .cursor/mcp.json                                                 (mcpServers)
  Windsurf        .codeium/windsurf/mcp_config.json                                (mcpServers)
  VS Code         Library/Application Support/Code/User/mcp.json                  (servers)
  LM Studio       .lmstudio/mcp.json                                               (mcpServers)
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .config import MCPServerConfig
from .secrets_store import is_ref, looks_secret

MASK = "••••••"

SOURCES: list[tuple[str, str]] = [
    ("Claude Desktop", "Library/Application Support/Claude/claude_desktop_config.json"),
    ("Claude Code", ".claude.json"),
    ("Claude Code", ".claude/settings.json"),
    ("Cursor", ".cursor/mcp.json"),
    ("Windsurf", ".codeium/windsurf/mcp_config.json"),
    ("VS Code", "Library/Application Support/Code/User/mcp.json"),
    ("LM Studio", ".lmstudio/mcp.json"),
]

_ENTRY_KEYS = {"command", "url", "serverUrl", "httpUrl"}


class ParseError(ValueError):
    pass


def _is_entry(v: Any) -> bool:
    return isinstance(v, dict) and bool(_ENTRY_KEYS & set(v))


def _server_block(data: dict[str, Any]) -> dict[str, Any] | None:
    for key in ("mcpServers", "servers"):
        if isinstance(data.get(key), dict):
            return data[key]
    mcp = data.get("mcp")
    if isinstance(mcp, dict) and isinstance(mcp.get("servers"), dict):  # VS Code settings.json
        return mcp["servers"]
    return None


def parse_servers(data: Any, default_name: str = "") -> dict[str, MCPServerConfig]:
    """Accept a whole block ({"mcpServers": {...}} or {"servers": {...}}), a map of named
    entries ({"name": {...}}), or one bare entry ({"command": ...} / {"url": ...})."""
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except json.JSONDecodeError as e:
            raise ParseError(f"That isn't valid JSON: {e.msg} (line {e.lineno}).") from e
    if not isinstance(data, dict):
        raise ParseError("Expected a JSON object.")
    block = _server_block(data)
    if block is None:
        if _is_entry(data):
            if not default_name:
                raise ParseError("This is a single server with no name. Give it a name.")
            block = {default_name: data}
        elif data and all(_is_entry(v) for v in data.values()):
            block = data
        else:
            raise ParseError(
                'No MCP servers found. Expected "mcpServers": {...} or {"name": {"command": ...}}.'
            )
    out: dict[str, MCPServerConfig] = {}
    errors = []
    for name, raw in block.items():
        if not isinstance(raw, dict):
            continue
        try:
            out[str(name)] = MCPServerConfig.model_validate(raw)
        except ValueError as e:
            errors.append(f"{name}: {e}")
    if not out:
        raise ParseError("No usable MCP servers found." + (" " + "; ".join(errors) if errors else ""))
    return out


def for_adding(cfg: MCPServerConfig) -> MCPServerConfig:
    """Every new server starts switched off and unreviewed. Nothing runs, and nothing
    connects to the internet, until you have seen its command or URL and turned it on."""
    return cfg.model_copy(update={"enabled": False, "approved": False, "pins": None, "tool_policy": {}})


def masked(cfg: MCPServerConfig) -> dict[str, Any]:
    """The entry for showing in the UI: secrets (Keychain references) are hidden. Plain,
    non-secret env values (like a folder path) stay visible so you can check them."""
    d = cfg.to_standard()
    if d.get("env"):
        d["env"] = {k: (MASK if is_ref(v) or looks_secret(k, v) else v) for k, v in d["env"].items()}
    if d.get("headers"):
        d["headers"] = {k: (MASK if v else "") for k, v in d["headers"].items()}
    return d


def unmask(new: MCPServerConfig, old: MCPServerConfig | None) -> MCPServerConfig:
    """Put back secret values the UI only saw as the mask."""
    if old is None:
        return new
    env = {k: (old.env.get(k, "") if v == MASK else v) for k, v in new.env.items()}
    headers = {k: (old.headers.get(k, "") if v == MASK else v) for k, v in new.headers.items()}
    return new.model_copy(update={"env": env, "headers": headers})


@dataclass
class Found:
    id: str
    app: str
    source: str
    name: str
    cfg: MCPServerConfig

    def to_json(self, existing: set[str]) -> dict[str, Any]:
        return {
            "id": self.id,
            "app": self.app,
            "source": self.source,
            "name": self.name,
            "remote": self.cfg.remote,
            "entry": masked(self.cfg),
            "exists": self.name in existing,
        }


def _found_id(app: str, source: str, name: str) -> str:
    return hashlib.sha1(f"{app}|{source}|{name}".encode()).hexdigest()[:12]


def scan(home: Path | None = None) -> tuple[list[Found], list[str]]:
    """Read every known app's MCP list. Returns (servers found, problems)."""
    home = home or Path.home()
    found: list[Found] = []
    problems: list[str] = []
    seen: set[tuple[str, str]] = set()
    for app, rel in SOURCES:
        path = home / rel
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_text())
        except (OSError, json.JSONDecodeError) as e:
            problems.append(f"{app}: could not read {path.name} ({type(e).__name__})")
            continue
        if not isinstance(data, dict):
            continue
        blocks: list[tuple[str, dict[str, Any]]] = []
        top = _server_block(data)
        if top:
            blocks.append((str(path), top))
        if app == "Claude Code" and isinstance(data.get("projects"), dict):
            for proj, pdata in data["projects"].items():
                if (
                    isinstance(pdata, dict)
                    and isinstance(pdata.get("mcpServers"), dict)
                    and pdata["mcpServers"]
                ):
                    blocks.append((f"{path} → {proj}", pdata["mcpServers"]))
        for source, block in blocks:
            for name, raw in block.items():
                if not isinstance(raw, dict):
                    continue
                try:
                    cfg = MCPServerConfig.model_validate(raw)
                except ValueError:
                    problems.append(f"{app}: skipped '{name}' (not a command or URL server)")
                    continue
                key = (str(name), json.dumps(cfg.to_standard(), sort_keys=True))
                if key in seen:  # same server listed by two apps: show it once
                    continue
                seen.add(key)
                found.append(Found(_found_id(app, source, str(name)), app, source, str(name), cfg))
    return found, problems


def needs_sign_in(cfg: MCPServerConfig) -> str:
    """A best guess before connecting: local servers never sign in; remote ones with a static
    Authorization header use that key; other remote ones usually ask you to sign in."""
    if not cfg.remote:
        return "no"
    if any(k.lower() == "authorization" for k in cfg.headers):
        return "no (uses an API key)"
    return "likely (you'll see when you turn it on)"


def import_all(paths: Any, store: Any, home: Path | None = None) -> tuple[list[dict[str, str]], list[str]]:
    """Add every server found in other apps to iClaude, switched off, secrets in the Keychain.
    Names that already exist are skipped. Nothing is started and nothing connects."""
    from .config import load_settings, save_settings
    from .mcp_secrets import externalize

    settings = load_settings(paths)
    current = dict(settings.mcp_servers)
    found, problems = scan(home)
    rows: list[dict[str, str]] = []
    for f in found:
        status = "added"
        if f.name in current:
            status = "skipped (name already in iClaude)"
        else:
            current[f.name] = externalize(store, f.name, for_adding(f.cfg))
        rows.append(
            {
                "name": f.name,
                "kind": "internet" if f.cfg.remote else "local",
                "app": f.app,
                "sign_in": needs_sign_in(f.cfg),
                "status": status,
            }
        )
    settings.mcp_servers = current
    save_settings(paths, settings)
    return rows, problems


def main() -> None:
    """``uv run python -m iclaude.mcp_import``: import every MCP server from your other apps."""
    from .config import Paths
    from .secrets_store import default_store

    rows, problems = import_all(Paths(), default_store())
    if not rows:
        print("No MCP servers found in Claude Desktop, Claude Code, Cursor, Windsurf, VS Code or LM Studio.")
    for r in rows:
        print(f"{r['name']:24} {r['kind']:9} {r['app']:15} sign-in: {r['sign_in']:40} {r['status']}")
    for p in problems:
        print("note:", p)
    print("\nEverything imported is OFF. Review and turn servers on in iClaude: 🔌 MCP servers.")


if __name__ == "__main__":
    main()
