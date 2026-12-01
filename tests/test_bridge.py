"""'Continue from Claude': paste, claude.ai export and Claude Code sessions (fixture files only)."""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

from conftest import TEST_HOSTS, make_test_client

from iclaude.bridge import (
    load_claude_code_session,
    load_export,
    parse_paste,
    scan_claude_code,
    structured_summary,
)
from iclaude.config import Paths, Settings
from iclaude.runtime import Runtime
from iclaude.server import create_app

FX = Path(__file__).parent / "fixtures" / "bridge"


def test_export_json_and_zip() -> None:
    raw = (FX / "conversations.json").read_bytes()
    convs = load_export(raw, "conversations.json")
    assert [c.title for c in convs] == ["Build the invoice parser"]  # empty ones are skipped
    c = convs[0]
    assert [t.role for t in c.turns] == ["user", "assistant", "user", "assistant"]
    assert "pdfplumber" in c.turns[1].text  # text from content blocks
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("data-2026/conversations.json", raw)
    assert load_export(buf.getvalue(), "export.zip")[0].title == "Build the invoice parser"


def test_claude_code_session() -> None:
    sessions = scan_claude_code(FX / "home")
    assert len(sessions) == 1
    s = sessions[0]
    assert s.title == "Refactor the API client" and s.folder == "/Users/test/code/app"
    texts = [t.text for t in s.turns]
    assert not any("system-reminder" in t or "subagent chatter" in t for t in texts)
    assert any("[used Read" in t for t in texts) and texts[-1].startswith("Switched to httpx")
    assert load_claude_code_session(Path("/nope.jsonl")) is None


def test_paste_and_summary() -> None:
    conv, handoff = parse_paste(
        "User: make a todo app in app.js\nClaude: Started app.js with a list.\nUser: add dark mode"
    )
    assert not handoff and [t.role for t in conv.turns] == ["user", "assistant", "user"]
    s = structured_summary(conv, "/tmp/t.md")
    assert "## Goal\nmake a todo app in app.js" in s and "app.js" in s.split("## Files mentioned")[1]
    h, is_h = parse_paste("## Goal\n- Ship v2\n## Next steps\n- Fix login")
    assert is_h and "Ship v2" in structured_summary(h, "/tmp/t.md", "## Goal\n- Ship v2")


def test_import_creates_a_chat_that_continues(paths: Paths, tmp_path: Path) -> None:
    rt = Runtime(paths, Settings(), manage_model=False)
    app = create_app(rt, allowed_hosts=TEST_HOSTS)
    app.state.import_home = FX / "home"
    with make_test_client(app) as c:
        r = c.post(
            "/api/bridge/export",
            files={"file": ("conversations.json", (FX / "conversations.json").read_bytes())},
        )
        conv_id = r.json()["conversations"][0]["id"]
        res = c.post("/api/bridge/import", json={"id": conv_id}).json()
        chat = rt.store.get_chat(res["chat"]["id"])
        assert chat is not None and chat.title.startswith("↪ Build the invoice parser")
        assert "## Goal" in chat.summary and "parser.py" in chat.summary
        transcript = Path(json.loads(json.dumps(rt.store.messages(chat.id)[0]))["transcript"])
        assert transcript.exists() and "Next: handle VAT" in transcript.read_text()
        assert res["continue"].startswith("Continue this task")

        # Claude Code: the session's folder is used when it exists; here we pick one
        sessions = c.post("/api/bridge/claude-code/scan").json()["conversations"]
        folder = tmp_path / "app"
        folder.mkdir()
        res = c.post("/api/bridge/import", json={"id": sessions[0]["id"], "folder": str(folder)}).json()
        assert res["chat"]["workdir"] == str(folder)
        assert c.post("/api/bridge/import", json={"id": "unknown"}).status_code == 404
        assert c.post("/api/bridge/paste", json={"text": "hi"}).status_code == 400
        assert "## Goal" in c.get("/api/bridge/prompt").json()["prompt"]
