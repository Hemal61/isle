"""MCP config formats, importing from other apps, Keychain secrets, the API and the web guard."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from conftest import TEST_HOSTS, make_test_client
from fixtures.fake_remote_mcp import FakeServer

from iclaude.config import MCPServerConfig, Paths, Settings, load_settings
from iclaude.mcp_import import MASK, ParseError, masked, parse_servers, scan
from iclaude.mcp_secrets import externalize, oauth_account, resolve
from iclaude.runtime import Runtime
from iclaude.secrets_store import MemoryStore, is_ref, looks_secret
from iclaude.server import create_app

FIXTURES = Path(__file__).parent / "fixtures"
IMPORT_HOME = FIXTURES / "import_home"
ECHO = {"command": sys.executable, "args": [str(FIXTURES / "echo_mcp_server.py")]}


# ------------------------------------------------------------------ parsing
def test_parse_whole_blocks_single_entries_and_errors() -> None:
    both = parse_servers({"mcpServers": {"a": {"command": "x"}, "b": {"url": "https://b.example/mcp"}}})
    assert set(both) == {"a", "b"} and both["b"].remote and not both["a"].remote
    assert set(parse_servers({"servers": {"v": {"type": "stdio", "command": "y"}}})) == {"v"}  # VS Code
    assert set(parse_servers({"mcp": {"servers": {"s": {"command": "z"}}}})) == {"s"}  # VS Code settings
    assert set(parse_servers({"one": {"command": "uvx", "args": ["a"]}})) == {"one"}  # named entry
    assert set(parse_servers('{"command": "uvx"}', default_name="bare")) == {"bare"}  # bare entry
    with pytest.raises(ParseError):
        parse_servers('{"command": "uvx"}')  # bare entry needs a name
    with pytest.raises(ParseError):
        parse_servers("{not json")
    with pytest.raises(ParseError):
        parse_servers({"mcpServers": {"x": {"note": "nothing"}}})


def test_transport_is_picked_by_type_or_url() -> None:
    assert MCPServerConfig(url="https://a/mcp").transport == "http"
    assert MCPServerConfig(url="https://a/sse").transport == "sse"
    assert MCPServerConfig(url="https://a/mcp", type="sse").transport == "sse"
    assert MCPServerConfig(url="https://a/sse", type="streamable-http").transport == "http"
    assert MCPServerConfig(serverUrl="https://w/sse").url == "https://w/sse"  # type: ignore[call-arg]
    assert MCPServerConfig(command="x", disabled=True).enabled is False  # type: ignore[call-arg]


def test_scan_reads_every_app_format() -> None:
    found, problems = scan(IMPORT_HOME)
    by = {(f.app, f.name): f for f in found}
    assert {
        ("Claude Desktop", "filesystem"),
        ("Claude Desktop", "weather"),
        ("Claude Code", "linear"),
        ("Claude Code", "postgres"),  # from a project
        ("Claude Code", "legacy-sse"),  # ~/.claude/settings.json
        ("Cursor", "browser"),
        ("Windsurf", "docs"),
        ("Windsurf", "old-tool"),
        ("VS Code", "github"),
        ("VS Code", "memory"),
        ("LM Studio", "calculator"),
    } <= set(by)
    assert ("Cursor", "filesystem") not in by  # same server as Claude Desktop's: listed once
    assert (
        by[("Windsurf", "docs")].cfg.transport == "sse" and by[("Windsurf", "old-tool")].cfg.enabled is False
    )
    assert by[("LM Studio", "calculator")].cfg.cwd == "/Users/test/tools"
    assert "/Users/test/code/app" in by[("Claude Code", "postgres")].source
    assert any("broken" in p for p in problems)
    shown = json.dumps([f.to_json(set()) for f in found])
    for secret in ("fake-secret-123", "fake-cursor-key", "u:p@localhost"):
        assert secret not in shown  # the UI never sees secret values


# ------------------------------------------------------------------ secrets
def test_secrets_move_to_the_keychain_and_come_back_only_at_start() -> None:
    kc = MemoryStore()
    cfg = MCPServerConfig(
        command="npx",
        env={
            "API_KEY": "k1",
            "DATABASE_URL": "postgres://u:pw@h/db",
            "FOLDER": "/tmp/x",
            "GH": "${input:gh}",
        },
        headers={"Authorization": "Bearer abc"},
    )
    stored = externalize(kc, "srv", cfg)
    assert is_ref(stored.env["API_KEY"]) and is_ref(stored.env["DATABASE_URL"])
    assert stored.env["FOLDER"] == "/tmp/x" and stored.env["GH"] == "${input:gh}"
    assert is_ref(stored.headers["Authorization"])
    assert "k1" not in stored.model_dump_json() and "abc" not in stored.model_dump_json()
    live = resolve(kc, stored)
    assert live.env["API_KEY"] == "k1" and live.headers["Authorization"] == "Bearer abc"
    assert masked(stored)["env"]["API_KEY"] == MASK and masked(stored)["env"]["FOLDER"] == "/tmp/x"
    assert looks_secret("MY_TOKEN", "x") and not looks_secret("LOG_LEVEL", "debug")


def test_old_mcp_servers_key_is_migrated(paths: Paths) -> None:
    paths.config.write_text(json.dumps({"mcp_servers": {"old": {"command": "x"}}}))
    s = load_settings(paths)
    assert "old" in s.mcp_servers
    saved = json.loads(paths.config.read_text())
    assert "mcpServers" in saved and "mcp_servers" not in saved


# ---------------------------------------------------------------------- API
@pytest.fixture
def app_client(paths: Paths, no_real_keychain: MemoryStore):
    rt = Runtime(paths, Settings(), manage_model=False)
    app = create_app(rt, allowed_hosts=TEST_HOSTS)
    app.state.import_home = IMPORT_HOME
    opened: list[str] = []
    app.state.open_url = opened.append
    with make_test_client(app) as client:
        yield client, rt, opened


def test_added_servers_start_off_until_reviewed(app_client) -> None:
    client, rt, _ = app_client
    r = client.post("/api/mcp/servers", json={"text": json.dumps({"mcpServers": {"echo": ECHO}})}).json()
    assert r["added"] == ["echo"]
    s = r["servers"][0]
    assert (s["enabled"], s["approved"], s["status"]) == (False, False, "off")
    assert "echo__shout" not in {t.name for t in rt.tools()}

    r = client.post("/api/mcp/turn-on", json={"names": ["echo"]}).json()
    assert r["servers"][0]["status"] == "connected"
    assert rt.settings.mcp_servers["echo"].approved and rt.settings.mcp_servers["echo"].pins
    assert "echo__shout" in {t.name for t in rt.tools()}

    r = client.post("/api/mcp/servers/echo/enabled", json={"enabled": False}).json()
    assert r["servers"][0]["status"] == "off" and "echo__shout" not in {t.name for t in rt.tools()}
    r = client.post("/api/mcp/servers/echo/enabled", json={"enabled": True}).json()
    assert r["servers"][0]["status"] == "connected"

    r = client.post("/api/mcp/servers/echo/tools/shout", json={"policy": "off"}).json()
    assert "echo__shout" not in {t.name for t in rt.tools()}

    # same name again: skipped, never overwritten
    r = client.post("/api/mcp/servers", json={"name": "echo", "entry": {"command": "other"}}).json()
    assert r["skipped"] == ["echo"] and rt.settings.mcp_servers["echo"].command == sys.executable
    client.delete("/api/mcp/servers/echo")
    assert "echo" not in rt.settings.mcp_servers


def test_secrets_never_reach_config_or_ui(app_client, no_real_keychain: MemoryStore, paths: Paths) -> None:
    client, rt, _ = app_client
    entry = {"url": "https://api.example/mcp", "headers": {"Authorization": "Bearer sk-test-123"}}
    client.post("/api/mcp/servers", json={"name": "api", "entry": entry})
    assert "sk-test-123" not in paths.config.read_text()
    assert "Bearer sk-test-123" in no_real_keychain.items.values()
    for url in ("/api/mcp", "/api/settings"):
        assert "sk-test-123" not in client.get(url).text
    # saving the settings page back with the mask keeps the real secret
    settings = client.get("/api/settings").json()
    assert settings["mcpServers"]["api"]["headers"]["Authorization"] == MASK
    client.put("/api/settings", json=settings)
    live = resolve(no_real_keychain, rt.settings.mcp_servers["api"])
    assert live.headers["Authorization"] == "Bearer sk-test-123"
    # removing the server deletes its secrets
    client.delete("/api/mcp/servers/api")
    assert "Bearer sk-test-123" not in no_real_keychain.items.values()


def test_import_from_other_apps(app_client, no_real_keychain: MemoryStore, paths: Paths) -> None:
    client, rt, _ = app_client
    client.post("/api/mcp/servers", json={"name": "weather", "entry": {"command": "mine"}})
    found = client.post("/api/mcp/import/scan").json()["found"]
    ids = [f["id"] for f in found]
    r = client.post("/api/mcp/import", json={"ids": ids}).json()
    assert "weather" in r["skipped"] and rt.settings.mcp_servers["weather"].command == "mine"
    assert {"filesystem", "linear", "postgres", "github", "calculator"} <= set(r["added"])
    assert all(not s["enabled"] for s in r["servers"])  # everything off until reviewed
    text = paths.config.read_text()
    assert "u:p@localhost" not in text and "fake-cursor-key" not in text


def test_edit_and_rename_keep_secrets_and_reset_review(app_client, no_real_keychain: MemoryStore) -> None:
    client, rt, _ = app_client
    client.post("/api/mcp/servers", json={"name": "w", "entry": {"command": "a", "env": {"API_KEY": "k"}}})
    client.post("/api/mcp/turn-on", json={"names": ["w"]})
    shown = next(s for s in client.get("/api/mcp").json()["servers"] if s["name"] == "w")["entry"]
    assert shown["env"]["API_KEY"] == MASK
    shown["command"] = "b"
    r = client.put("/api/mcp/servers/w", json={"entry": shown, "name": "w2"})
    assert r.status_code == 200
    cfg = rt.settings.mcp_servers["w2"]
    assert (
        "w" not in rt.settings.mcp_servers and not cfg.enabled and not cfg.approved
    )  # new command: review again
    assert resolve(no_real_keychain, cfg).env["API_KEY"] == "k"


def test_oauth_through_the_api(app_client, no_real_keychain: MemoryStore) -> None:
    client, rt, opened = app_client
    with FakeServer(require_auth=True) as srv:
        rt.oauth.redirect_uri = "http://127.0.0.1:8770/oauth/callback"
        client.post("/api/mcp/servers", json={"name": "notes", "entry": {"url": srv.url}})
        s = client.post("/api/mcp/turn-on", json={"names": ["notes"]}).json()["servers"][0]
        assert s["status"] == "needs_auth"
        r = client.post("/api/mcp/servers/notes/signin", json={}).json()
        assert r["scopes"] == ["notes"] and r["host"] == f"127.0.0.1:{srv.port}" and not opened
        client.post("/api/mcp/signin/open", json={"state": r["state"]})
        assert opened and opened[0].startswith(f"{srv.base}/auth/authorize?")
        assert client.post("/api/mcp/signin/open", json={"state": "forged"}).status_code == 400
        loc = httpx.get(opened[0]).headers["location"]
        page = client.get("/oauth/callback?" + urlsplit(loc).query)
        assert page.status_code == 200 and "Signed in to notes" in page.text
        assert oauth_account("notes") in no_real_keychain.items
        s = client.get("/api/mcp").json()["servers"][0]
        assert s["status"] == "connected" and s["signed_in"]
        # replaying the same callback fails: state is single-use
        assert client.get("/oauth/callback?" + urlsplit(loc).query).status_code == 400
        assert "access-1" not in client.get("/api/mcp").text
        client.post("/api/mcp/servers/notes/signout")
        assert oauth_account("notes") not in no_real_keychain.items
        assert parse_qs(urlsplit(opened[0]).query)["code_challenge_method"] == ["S256"]


# --------------------------------------------------------------- web guard
def test_api_needs_token_and_rejects_foreign_hosts_and_origins(paths: Paths) -> None:
    from fastapi.testclient import TestClient

    rt = Runtime(paths, Settings(), manage_model=False)
    app = create_app(rt, api_token="t0k", allowed_hosts=TEST_HOSTS)
    with TestClient(app) as c:
        assert c.get("/api/status").status_code == 401  # no token
        assert c.get("/api/status", headers={"X-iClaude-Token": "wrong"}).status_code == 401
        ok = {"X-iClaude-Token": "t0k"}
        assert c.get("/api/status", headers=ok).status_code == 200
        assert (
            c.get("/api/status", headers={**ok, "Host": "evil.example"}).status_code == 403
        )  # DNS rebinding
        bad_origin = {**ok, "Origin": "https://evil.example"}
        assert c.post("/api/model/stop", headers=bad_origin).status_code == 403
        assert c.get("/api/status", headers={**ok, "Origin": "http://127.0.0.1:8770"}).status_code == 200
        # the page itself loads without a token, and contains none
        page = c.get("/")
        assert page.status_code == 200 and "t0k" not in page.text
        # the session cookie, set by presenting the token once, covers previews
        r = c.post("/api/session", headers=ok)
        assert (
            "httponly" in r.headers["set-cookie"].lower()
            and "samesite=strict" in r.headers["set-cookie"].lower()
        )
        assert c.get("/api/status").status_code == 200


def test_import_all_adds_everything_off_with_secrets_in_keychain(paths: Paths) -> None:
    from iclaude.mcp_import import import_all

    kc = MemoryStore()
    rows, _ = import_all(paths, kc, home=IMPORT_HOME)
    saved = json.loads(paths.config.read_text())["mcpServers"]
    assert {r["name"] for r in rows if r["status"] == "added"} == set(saved)
    assert all(not s["enabled"] and not s["approved"] for s in saved.values())
    text = paths.config.read_text()
    for secret in ("fake-secret-123", "fake-cursor-key", "u:p@localhost"):
        assert secret not in text
    assert "Bearer fake-cursor-key" in kc.items.values()
    by = {r["name"]: r for r in rows}
    assert by["browser"]["sign_in"].startswith("no") and by["linear"]["sign_in"].startswith("likely")
    again, _ = import_all(paths, kc, home=IMPORT_HOME)  # running twice never overwrites
    assert all(r["status"].startswith("skipped") for r in again)


def test_ui_files_are_always_revalidated(paths: Paths) -> None:
    rt = Runtime(paths, Settings(), manage_model=False)
    with make_test_client(create_app(rt, allowed_hosts=TEST_HOSTS)) as c:
        for url in ("/", "/static/app.js", "/static/native.css"):
            r = c.get(url)
            assert r.status_code == 200 and r.headers["cache-control"] == "no-cache"


def test_ui_assets_get_versioned_urls(paths: Paths) -> None:
    rt = Runtime(paths, Settings(), manage_model=False)
    with make_test_client(create_app(rt, allowed_hosts=TEST_HOSTS)) as c:
        page = c.get("/").text
        assert "/static/app.js?v=" in page and "/static/native.css?v=" in page
