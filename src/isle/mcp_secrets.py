"""Move MCP secrets into the Keychain and bring them back only when a server starts."""

from __future__ import annotations

from .config import MCPServerConfig
from .secrets_store import SecretError, SecretStore, account_of, is_ref, looks_secret, ref, safe_account


def oauth_account(server: str) -> str:
    return safe_account("mcp", server, "oauth")


def externalize(store: SecretStore, server: str, cfg: MCPServerConfig) -> MCPServerConfig:
    """Replace secret-looking env values and every header value with Keychain references."""
    env = dict(cfg.env)
    for k, v in cfg.env.items():
        if looks_secret(k, v):
            acc = safe_account("mcp", server, "env", k)
            store.set(acc, v)
            env[k] = ref(acc)
    headers = dict(cfg.headers)
    for k, v in cfg.headers.items():
        if v and not is_ref(v) and not v.startswith("${"):
            acc = safe_account("mcp", server, "header", k)
            store.set(acc, v)
            headers[k] = ref(acc)
    return cfg.model_copy(update={"env": env, "headers": headers})


def resolve(store: SecretStore, cfg: MCPServerConfig) -> MCPServerConfig:
    """The config with real values, for starting the server. Never save or log the result."""
    missing: list[str] = []

    def get(name: str, value: str) -> str:
        if not is_ref(value):
            return value
        got = store.get(account_of(value))
        if got is None:
            missing.append(name)
            return ""
        return got

    env = {k: get(k, v) for k, v in cfg.env.items()}
    headers = {k: get(k, v) for k, v in cfg.headers.items()}
    if missing:
        raise SecretError(
            f"Missing from the Keychain: {', '.join(missing)}. Edit the server to enter them again."
        )
    return cfg.model_copy(update={"env": env, "headers": headers})


def refs_of(cfg: MCPServerConfig) -> list[str]:
    return [account_of(v) for v in [*cfg.env.values(), *cfg.headers.values()] if is_ref(v)]


def forget(store: SecretStore, server: str, cfg: MCPServerConfig | None) -> None:
    """Delete every secret this server owns (its references and its sign-in)."""
    for acc in refs_of(cfg) if cfg else []:
        store.delete(acc)
    store.delete(oauth_account(server))


def rename(store: SecretStore, old: str, new: str, cfg: MCPServerConfig) -> MCPServerConfig:
    """Move a server's secrets to the new name's Keychain entries (its sign-in is dropped)."""
    plain = resolve(store, cfg)
    forget(store, old, cfg)
    return externalize(store, new, plain)
