"""The HTTP API end to end, with the fake model."""

from __future__ import annotations

import json
from typing import Any

import pytest
from conftest import TEST_HOSTS, make_test_client
from fastapi.testclient import TestClient

from iclaude.config import Paths, Settings
from iclaude.providers import FakeProvider
from iclaude.providers.fake import call, say
from iclaude.runtime import Runtime
from iclaude.server import create_app


@pytest.fixture
def make_client(paths: Paths):
    def make(script: list[Any]) -> tuple[TestClient, Runtime]:
        settings = Settings()
        settings.agent.sandbox = False
        rt = Runtime(paths, settings, provider=FakeProvider(script), manage_model=False)
        return make_test_client(create_app(rt, allowed_hosts=TEST_HOSTS)), rt

    return make


def stream(client: TestClient, cid: str, text: str) -> list[dict[str, Any]]:
    events = []
    with client.stream("POST", f"/api/chats/{cid}/send", json={"text": text}) as r:
        assert r.status_code == 200
        for line in r.iter_lines():
            if line.startswith("data:"):
                events.append(json.loads(line[5:]))
    return events


def test_ui_and_assets_are_served_locally(make_client):
    client, _ = make_client([])
    with client:
        html = client.get("/").text
        assert "iClaude" in html and "http" not in html.replace("http-equiv", "")  # no external URLs
        assert client.get("/static/vendor/marked.min.js").status_code == 200
        assert client.get("/static/app.js").status_code == 200
        assert client.get("/assets/logo/iclaude.svg").status_code == 200


def test_chat_roundtrip_with_streaming(make_client):
    client, _ = make_client(
        [call("write_file", {"path": "hi.txt", "content": "hello"}), say("Wrote hi.txt.")]
    )
    with client:
        chat = client.post("/api/chats", json={"mode": "auto"}).json()
        events = stream(client, chat["id"], "Please write hi.txt")
        types = [e["type"] for e in events]
        assert types[0] == "start" and types[-1] == "end"
        assert "tool_call" in types and "tool_result" in types and "done" in types
        result = next(e for e in events if e["type"] == "tool_result")
        assert "+hello" in result["diff"]
        full = client.get(f"/api/chats/{chat['id']}").json()
        assert full["title"] == "Please write hi.txt"
        assert [m["role"] for m in full["messages"]] == ["user", "assistant", "tool", "assistant"]
        assert client.get(f"/api/chats/{chat['id']}/file", params={"path": "hi.txt"}).text == "hello"
        assert client.get(
            f"/api/chats/{chat['id']}/file", params={"path": "../../etc/passwd"}
        ).status_code in (403, 404)


def test_permission_prompt_flow(make_client):
    client, _ = make_client([call("write_file", {"path": "a.txt", "content": "x"}), say("ok")])
    with client:
        chat = client.post("/api/chats", json={"mode": "ask"}).json()
        events = []
        with client.stream("POST", f"/api/chats/{chat['id']}/send", json={"text": "write"}) as r:
            for line in r.iter_lines():
                if not line.startswith("data:"):
                    continue
                ev = json.loads(line[5:])
                events.append(ev)
                if ev["type"] == "permission_request":
                    ans = client.post(
                        f"/api/chats/{chat['id']}/permissions/{ev['request_id']}", json={"allow": True}
                    )
                    assert ans.status_code == 200
        assert any(e["type"] == "permission_request" for e in events)
        res = next(e for e in events if e["type"] == "tool_result")
        assert not res["is_error"]


def test_refresh_keeps_history_but_resets_context(make_client):
    client, rt = make_client([say("one"), say("two")])
    with client:
        chat = client.post("/api/chats", json={}).json()
        stream(client, chat["id"], "first")
        r = client.post(f"/api/chats/{chat['id']}/refresh").json()
        assert r["context_start"] == 2
        stream(client, chat["id"], "second")
        sent = rt.provider.requests[-1]
        assert sent[0]["role"] == "system"
        assert [m["content"] for m in sent[1:]] == ["second"]
        assert len(client.get(f"/api/chats/{chat['id']}").json()["messages"]) == 4


def test_projects_memory_upload_and_settings(make_client, tmp_path):
    client, _ = make_client([])
    with client:
        folder = tmp_path / "proj"
        folder.mkdir()
        p = client.post("/api/projects", json={"name": "Demo", "folder": str(folder)}).json()
        chat = client.post("/api/chats", json={"project_id": p["id"]}).json()
        assert chat["workdir"] == str(folder.resolve())
        client.put("/api/memory", params={"project_id": p["id"]}, json={"text": "- uses uv"})
        assert client.get("/api/memory", params={"project_id": p["id"]}).json()["text"] == "- uses uv"
        up = client.post(f"/api/chats/{chat['id']}/upload", files={"file": ("notes.md", b"# hi")}).json()
        assert up["path"] == "attachments/notes.md" and (folder / "attachments/notes.md").exists()
        s = client.get("/api/settings").json()
        s["default_permission_mode"] = "auto"
        assert client.put("/api/settings", json=s).json()["default_permission_mode"] == "auto"
        assert client.post("/api/chats", json={}).json()["mode"] == "auto"
        assert client.patch(f"/api/chats/{chat['id']}", json={"mode": "nope"}).status_code == 400


def test_update_proposals_flow(make_client, paths, monkeypatch):
    import httpx

    from iclaude import updates as up

    proposal = json.dumps(
        [
            {
                "title": "Add a /compact slash command",
                "claude_feature": "Claude Code /compact",
                "iclaude_version": "Type /compact in the composer",
                "effort": "small",
                "files": ["web/app.js"],
            }
        ]
    )
    client, _ = make_client([say(proposal)])

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, text="## 1.2.0\n- Added /compact command\n", headers={"content-type": "text/plain"}
        )

    real_client = httpx.AsyncClient

    def fake_client(*a, **kw):
        kw.pop("transport", None)
        return real_client(transport=httpx.MockTransport(handler))

    monkeypatch.setattr(up.httpx, "AsyncClient", fake_client)
    with client:
        r = client.post("/api/updates/check").json()
        assert len(r["new"]) == 1
        pid = r["new"][0]["id"]
        again = client.post("/api/updates/check").json()  # same content: nothing new, no model call
        assert again["new"] == []
        a = client.post(f"/api/updates/{pid}/approve").json()
        assert "git checkout -b iclaude-update/add-a-compact-slash-command" in a["task"]
        assert a["chat"]["mode"] == "ask"
        assert client.get("/api/updates").json()[0]["status"] == "approved"
