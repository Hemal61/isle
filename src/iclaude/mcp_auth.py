"""Sign-in (OAuth 2.1 + PKCE) for remote MCP servers, following the MCP authorization spec.

The flow when a remote server answers 401:

1. Find the server's protected-resource metadata: the ``resource_metadata`` URL in the
   ``WWW-Authenticate`` header, or ``/.well-known/oauth-protected-resource``.
2. Read its authorization server's metadata (``/.well-known/oauth-authorization-server``,
   falling back to ``openid-configuration``).
3. Register iClaude as a client (dynamic client registration) if the server offers it;
   otherwise you paste a client ID (and secret, if the service gave you one).
4. Open the sign-in page in your browser with PKCE (S256) and the ``resource`` parameter.
   The browser comes back to ``http://127.0.0.1:<port>/oauth/callback``.
5. Swap the code for tokens and keep them in the macOS Keychain. They are never written to
   config.json, backups or logs, they refresh automatically, and they are only ever sent to
   the server they were issued for.

Every remote and sign-in URL must be https:// (plain http is allowed only for this Mac).
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlencode, urlsplit, urlunsplit

import httpx

from .mcp_secrets import oauth_account
from .secrets_store import SecretStore

ClientFactory = Callable[[], httpx.AsyncClient]


class AuthError(RuntimeError):
    pass


class NeedsClientId(AuthError):
    """The server does not offer dynamic registration: the user must paste a client ID."""


class TokenStore:
    """Sign-in tokens, one Keychain item per server (a small JSON blob)."""

    def __init__(self, secrets: SecretStore) -> None:
        self.secrets = secrets

    def load(self, server: str) -> dict[str, Any]:
        raw = self.secrets.get(oauth_account(server))
        if not raw:
            return {}
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return {}
        return data if isinstance(data, dict) else {}

    def save(self, server: str, data: dict[str, Any]) -> None:
        self.secrets.set(oauth_account(server), json.dumps(data))

    def delete(self, server: str) -> bool:
        had = bool(self.load(server))
        self.secrets.delete(oauth_account(server))
        return had


LOOPBACK = {"127.0.0.1", "localhost", "::1"}


def is_loopback(url: str) -> bool:
    return (urlsplit(url).hostname or "") in LOOPBACK


def require_secure(url: str, what: str = "URL") -> str:
    """https:// everywhere, except plain http to this Mac."""
    u = urlsplit(url)
    if u.scheme == "https" and u.hostname:
        return url
    if u.scheme == "http" and (u.hostname or "") in LOOPBACK:
        return url
    raise AuthError(f"The {what} must use https:// ({url[:80]}).")


def same_origin(a: str, b: str) -> bool:
    ua, ub = urlsplit(a), urlsplit(b)
    return (ua.scheme, ua.hostname, ua.port) == (ub.scheme, ub.hostname, ub.port)


def pkce_pair() -> tuple[str, str]:
    verifier = base64.urlsafe_b64encode(secrets.token_bytes(48)).rstrip(b"=").decode()
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


def parse_www_authenticate(header: str) -> dict[str, str]:
    """``Bearer resource_metadata="...", scope="a b"`` -> {"resource_metadata": ..., "scope": ...}."""
    return {k.lower(): v for k, v in re.findall(r'([A-Za-z_]+)\s*=\s*"([^"]*)"', header or "")}


def canonical_resource(url: str) -> str:
    """The MCP server URL as the ``resource`` parameter: lower-case scheme and host, no fragment."""
    u = urlsplit(url)
    path = u.path if u.path not in ("", "/") else ""
    return urlunsplit((u.scheme.lower(), u.netloc.lower(), path, u.query, ""))


def _origin(url: str) -> str:
    u = urlsplit(url)
    return f"{u.scheme}://{u.netloc}"


def _well_known(base: str, name: str) -> list[str]:
    """Candidate well-known URLs for ``base``, path-inserted first, then at the root."""
    u = urlsplit(base)
    path = u.path.rstrip("/")
    out = []
    if path:
        out.append(f"{u.scheme}://{u.netloc}/.well-known/{name}{path}")
    out.append(f"{u.scheme}://{u.netloc}/.well-known/{name}")
    return out


@dataclass
class PendingSignIn:
    server: str
    verifier: str
    redirect_uri: str
    token_endpoint: str
    client_id: str
    client_secret: str
    resource: str
    url: str = ""
    scopes: str = ""
    created: float = field(default_factory=time.time)


class OAuthManager:
    def __init__(self, store: TokenStore, client_factory: ClientFactory, redirect_uri: str) -> None:
        self.store = store
        self.client_factory = client_factory
        self.redirect_uri = redirect_uri
        self.pending: dict[str, PendingSignIn] = {}

    @property
    def redirect_uri(self) -> str:
        return self._redirect_uri

    @redirect_uri.setter
    def redirect_uri(self, value: str) -> None:
        u = urlsplit(value)
        if u.scheme != "http" or (u.hostname or "") not in LOOPBACK:
            raise AuthError("The sign-in redirect must be a loopback address on this Mac.")
        self._redirect_uri = value

    # ---------------------------------------------------------------- discovery
    async def _get_json(self, client: httpx.AsyncClient, url: str) -> dict[str, Any] | None:
        try:
            r = await client.get(
                url, headers={"Accept": "application/json", "MCP-Protocol-Version": "2025-06-18"}
            )
        except httpx.HTTPError:
            return None
        if r.status_code != 200:
            return None
        try:
            data = r.json()
        except ValueError:
            return None
        return data if isinstance(data, dict) else None

    async def discover(self, server_url: str, www_authenticate: str = "") -> dict[str, Any]:
        """Return {"resource", "scope", "as": <authorization server metadata>}."""
        require_secure(server_url, "server URL")
        hints = parse_www_authenticate(www_authenticate)
        if hints.get("resource_metadata"):
            require_secure(hints["resource_metadata"], "resource metadata URL")
        async with self.client_factory() as client:
            prm: dict[str, Any] | None = None
            candidates = [hints["resource_metadata"]] if hints.get("resource_metadata") else []
            candidates += _well_known(server_url, "oauth-protected-resource")
            for url in candidates:
                prm = await self._get_json(client, url)
                if prm:
                    break
            if prm and prm.get("authorization_servers"):
                issuer = str(prm["authorization_servers"][0])
            else:  # older servers: the MCP server's own origin is the authorization server
                issuer = _origin(server_url)
            require_secure(issuer, "sign-in server")
            as_meta: dict[str, Any] | None = None
            urls = _well_known(issuer, "oauth-authorization-server") + _well_known(
                issuer, "openid-configuration"
            )
            if urlsplit(issuer).path.strip("/"):
                urls.append(issuer.rstrip("/") + "/.well-known/openid-configuration")
            for url in urls:
                as_meta = await self._get_json(client, url)
                if as_meta and as_meta.get("authorization_endpoint") and as_meta.get("token_endpoint"):
                    break
                as_meta = None
            if not as_meta:
                raise AuthError(f"Could not find the sign-in server for {server_url}.")
            for key in ("authorization_endpoint", "token_endpoint", "registration_endpoint"):
                if as_meta.get(key):
                    require_secure(str(as_meta[key]), key.replace("_", " "))
            methods = as_meta.get("code_challenge_methods_supported")
            if methods and "S256" not in methods:
                raise AuthError("This sign-in server does not support PKCE (S256), so iClaude won't use it.")
        scope = hints.get("scope") or " ".join((prm or {}).get("scopes_supported") or [])
        resource = str((prm or {}).get("resource") or canonical_resource(server_url))
        if not same_origin(resource, server_url):
            raise AuthError("The server's metadata names a different site as the resource. Not signing in.")
        return {"resource": resource, "scope": scope, "as": as_meta}

    async def register(self, as_meta: dict[str, Any]) -> tuple[str, str]:
        endpoint = as_meta.get("registration_endpoint")
        if not endpoint:
            raise NeedsClientId("This server does not let apps register themselves. Paste a client ID.")
        body = {
            "client_name": "iClaude",
            "redirect_uris": [self.redirect_uri],
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "token_endpoint_auth_method": "none",
        }
        async with self.client_factory() as client:
            r = await client.post(endpoint, json=body)
        if r.status_code not in (200, 201):
            raise AuthError(f"Client registration failed (HTTP {r.status_code}).")
        data = r.json()
        return str(data["client_id"]), str(data.get("client_secret") or "")

    # ------------------------------------------------------------------- sign in
    async def begin(
        self,
        server: str,
        server_url: str,
        www_authenticate: str = "",
        client_id: str = "",
        client_secret: str = "",
    ) -> PendingSignIn:
        """Prepare a sign-in. Nothing opens yet: show ``scopes`` and the host first, then
        open ``url`` (see ``url_for``)."""
        info = await self.discover(server_url, www_authenticate)
        as_meta = info["as"]
        saved = self.store.load(server)
        if (
            not client_id
            and saved.get("client_id")
            and saved.get("token_endpoint") == as_meta["token_endpoint"]
        ):
            client_id, client_secret = saved["client_id"], saved.get("client_secret", "")
        if not client_id:
            client_id, client_secret = await self.register(as_meta)
        verifier, challenge = pkce_pair()
        state = secrets.token_urlsafe(24)
        self.pending = {k: v for k, v in self.pending.items() if time.time() - v.created < 900}
        params = {
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": self.redirect_uri,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "state": state,
            "resource": info["resource"],
        }
        if info["scope"]:
            params["scope"] = info["scope"]
        sep = "&" if "?" in as_meta["authorization_endpoint"] else "?"
        pending = PendingSignIn(
            server=server,
            verifier=verifier,
            redirect_uri=self.redirect_uri,
            token_endpoint=as_meta["token_endpoint"],
            client_id=client_id,
            client_secret=client_secret,
            resource=info["resource"],
            url=f"{as_meta['authorization_endpoint']}{sep}{urlencode(params)}",
            scopes=info["scope"],
        )
        self.pending[state] = pending
        return pending

    def url_for(self, state: str) -> str:
        """The sign-in page for a sign-in this app started (never an arbitrary URL)."""
        p = self.pending.get(state)
        if p is None:
            raise AuthError("This sign-in has expired. Start it again.")
        return p.url

    async def complete(self, state: str, code: str) -> str:
        """Finish a sign-in from the browser callback. Returns the server name."""
        p = self.pending.pop(state, None)
        if p is None:
            raise AuthError("This sign-in link has expired or was already used. Try signing in again.")
        data = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": p.redirect_uri,
            "client_id": p.client_id,
            "code_verifier": p.verifier,
            "resource": p.resource,
        }
        if p.client_secret:
            data["client_secret"] = p.client_secret
        tokens = await self._token_request(p.token_endpoint, data)
        self._save_tokens(p.server, tokens, p.token_endpoint, p.client_id, p.client_secret, p.resource)
        return p.server

    async def _token_request(self, endpoint: str, data: dict[str, str]) -> dict[str, Any]:
        require_secure(endpoint, "token endpoint")
        async with self.client_factory() as client:
            r = await client.post(endpoint, data=data, headers={"Accept": "application/json"})
        if r.status_code != 200:
            raise AuthError(f"The sign-in server refused the request (HTTP {r.status_code}).")
        tokens = r.json()
        if not tokens.get("access_token"):
            raise AuthError("The sign-in server sent no access token.")
        return dict(tokens)

    def _save_tokens(
        self,
        server: str,
        tokens: dict[str, Any],
        token_endpoint: str,
        client_id: str,
        client_secret: str,
        resource: str,
        old_refresh: str = "",
    ) -> None:
        expires_in = tokens.get("expires_in")
        self.store.save(
            server,
            {
                "access_token": tokens["access_token"],
                "refresh_token": tokens.get("refresh_token") or old_refresh,
                "token_type": tokens.get("token_type", "Bearer"),
                "expires_at": time.time() + float(expires_in) if expires_in else None,
                "token_endpoint": token_endpoint,
                "client_id": client_id,
                "client_secret": client_secret,
                "resource": resource,
            },
        )

    # ------------------------------------------------------------------- tokens
    def signed_in(self, server: str) -> bool:
        return bool(self.store.load(server).get("access_token"))

    async def refresh(self, server: str) -> bool:
        saved = self.store.load(server)
        if not saved.get("refresh_token") or not saved.get("token_endpoint"):
            return False
        data = {
            "grant_type": "refresh_token",
            "refresh_token": saved["refresh_token"],
            "client_id": saved.get("client_id", ""),
        }
        if saved.get("resource"):
            data["resource"] = saved["resource"]
        if saved.get("client_secret"):
            data["client_secret"] = saved["client_secret"]
        try:
            tokens = await self._token_request(saved["token_endpoint"], data)
        except (AuthError, httpx.HTTPError, ValueError):
            return False
        self._save_tokens(
            server,
            tokens,
            saved["token_endpoint"],
            saved.get("client_id", ""),
            saved.get("client_secret", ""),
            saved.get("resource", ""),
            old_refresh=saved["refresh_token"],
        )
        return True

    async def access_token(self, server: str, server_url: str) -> str:
        """A valid token for this server, refreshed if about to expire. Empty if none, or if
        the server's address no longer matches the site the token was issued for."""
        saved = self.store.load(server)
        if not saved.get("access_token"):
            return ""
        if not saved.get("resource") or not same_origin(str(saved["resource"]), server_url):
            return ""
        exp = saved.get("expires_at")
        if exp is not None and float(exp) - time.time() < 60 and await self.refresh(server):
            saved = self.store.load(server)
        return str(saved.get("access_token", ""))

    def sign_out(self, server: str) -> bool:
        for state, p in list(self.pending.items()):
            if p.server == server:
                self.pending.pop(state, None)
        return self.store.delete(server)
