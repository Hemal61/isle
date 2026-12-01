"""The verified connector catalog, installed detection, inputs, and the registry search (mocked)."""

from __future__ import annotations

import httpx
import pytest
from conftest import TEST_HOSTS, make_test_client

from iclaude.config import MCPServerConfig, Paths, Settings
from iclaude.connectors import fill_inputs, load_catalog, registry_entry, search_registry, with_status
from iclaude.runtime import Runtime
from iclaude.server import create_app


def test_every_catalog_entry_is_valid_and_sourced() -> None:
    items = load_catalog()
    assert len(items) >= 15
    for c in items:
        assert c["source"].startswith("https://") and c["category"] and c["description"]
        assert c["kind"] in ("local", "remote")
        cfg = MCPServerConfig.model_validate(
            {**c["entry"], "args": [a for a in c["entry"].get("args", []) if "{" not in a]}
        )
        assert cfg.remote == (c["kind"] == "remote")
        if cfg.remote:
            assert cfg.url.startswith("https://") and c["internet"] is True
    ids = {c["id"] for c in items}
    assert {
        "filesystem",
        "git",
        "fetch",
        "time",
        "memory",
        "sequential-thinking",
        "xcode",
        "github",
        "notion",
        "linear",
        "slack",
        "google-gmail",
        "google-drive",
    } <= ids


def test_installed_detection_and_inputs() -> None:
    items = load_catalog()
    servers = {
        "xc": MCPServerConfig(command="/Applications/Xcode.app/Contents/Developer/usr/bin/mcpbridge"),
        "gh": MCPServerConfig(url="https://api.githubcopilot.com/mcp"),
    }
    st = with_status(items, servers, [{"name": "gh", "status": "needs_auth", "enabled": True}])
    by = {c["id"]: c for c in st}
    assert by["xcode"]["installed"] == "xc" and by["github"]["status"] == "needs_auth"
    assert by["notion"]["installed"] == ""
    fs = next(c for c in items if c["id"] == "filesystem")
    entry = fill_inputs(fs["entry"], {"FOLDER": "~/Work"}, fs["inputs"])
    assert entry["args"][-1].endswith("/Work") and not entry["args"][-1].startswith("~")
    with pytest.raises(ValueError):
        fill_inputs(fs["entry"], {"FOLDER": " "}, [{"id": "FOLDER", "label": "Folder"}])


def test_registry_entries_map_to_runnable_configs() -> None:
    assert registry_entry({"remotes": [{"type": "streamable-http", "url": "https://x.example/mcp"}]}) == {
        "type": "http",
        "url": "https://x.example/mcp",
    }
    assert registry_entry({"remotes": [{"url": "http://insecure.example/mcp"}]}) is None
    assert registry_entry({"packages": [{"registryType": "npm", "identifier": "@a/b"}]}) == {
        "command": "npx",
        "args": ["-y", "@a/b"],
    }
    assert registry_entry({"packages": [{"registryType": "pypi", "identifier": "thing-mcp"}]}) == {
        "command": "uvx",
        "args": ["thing-mcp"],
    }
    assert registry_entry({"packages": [{"registryType": "npm", "identifier": "x; rm -rf ~"}]}) is None


async def test_registry_search_marks_results_as_community() -> None:
    seen = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req.url)
        return httpx.Response(
            200,
            json={
                "servers": [
                    {
                        "server": {
                            "name": "io.example/weather",
                            "description": "Weather",
                            "remotes": [{"url": "https://w.example/mcp"}],
                        }
                    },
                    {
                        "server": {
                            "name": "io.example/docker-only",
                            "packages": [{"registryType": "oci", "identifier": "x"}],
                        }
                    },
                ]
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
        res = await search_registry("weather", client=c)
    assert [r["name"] for r in res] == ["weather"] and res[0]["community"] is True
    assert seen[0].host == "registry.modelcontextprotocol.io" and seen[0].params["search"] == "weather"


def test_adding_a_connector_goes_through_review(paths: Paths) -> None:
    rt = Runtime(paths, Settings(), manage_model=False)
    with make_test_client(create_app(rt, allowed_hosts=TEST_HOSTS)) as client:
        r = client.post("/api/connectors/add", json={"id": "time"}).json()
        assert r["added"] == ["time"]
        s = r["servers"][0]
        assert (s["enabled"], s["approved"]) == (False, False)  # off until reviewed
        listing = client.get("/api/connectors").json()["connectors"]
        assert next(c for c in listing if c["id"] == "time")["installed"] == "time"
        assert client.post("/api/connectors/add", json={"id": "nope"}).status_code == 404
        assert client.get("/api/connectors/registry?q=x").status_code == 400
