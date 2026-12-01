from __future__ import annotations

import json
import sys
from pathlib import Path

import httpx

from iclaude.config import MCPServerConfig, ModelConfig, Paths, load_settings
from iclaude.mcp_client import MCPManager
from iclaude.providers import Completion, OpenAICompatProvider, TextDelta, ThinkingDelta
from iclaude.providers.openai_compat import TagSplitter
from iclaude.skills import SkillLibrary
from iclaude.storage import Memory, Store
from iclaude.tools import ToolContext

FIXTURES = Path(__file__).parent / "fixtures"


def test_data_lives_outside_app_and_survives(paths: Paths):
    store = Store(paths)
    chat = store.create_chat("First")
    store.append_message(chat.id, {"role": "user", "content": "hi"})
    store.update_chat(chat.id, todos=[{"content": "a", "status": "done"}])
    store.conn.close()
    again = Store(paths)  # e.g. after an app update
    assert again.messages(chat.id) == [{"role": "user", "content": "hi"}]
    assert again.get_chat(chat.id).todos[0]["status"] == "done"
    assert Path(chat.workdir).is_dir()


def test_backups_rotate(paths: Paths):
    store = Store(paths)
    Memory(paths).append("likes tea")
    for _ in range(4):
        store.backup(keep=2)
    backups = sorted(paths.backups.iterdir())
    assert len(backups) == 2
    assert (backups[-1] / "chats.db").exists() and (backups[-1] / "memory" / "global.md").exists()


def test_settings_roundtrip(paths: Paths):
    s = load_settings(paths)
    assert s.model.base_url.endswith(":8080/v1")
    data = json.loads(paths.config.read_text())
    data["model"]["context_window"] = 65536
    paths.config.write_text(json.dumps(data))
    assert load_settings(paths).model.context_window == 65536


def test_project_memory_is_separate(paths: Paths):
    m = Memory(paths)
    m.append("global fact")
    m.append("project fact", "p1")
    combined = m.combined("p1")
    assert "global fact" in combined and "project fact" in combined
    assert "project fact" not in m.combined(None)


def test_skills_folder_formats(paths: Paths):
    (paths.skills / "a.md").write_text("---\nname: alpha\ndescription: Use for A.\n---\nDo A.")
    (paths.skills / "beta").mkdir()
    (paths.skills / "beta" / "SKILL.md").write_text("Use for B.\nDetails.")
    lib = SkillLibrary(paths.skills)
    names = {s.name: s.description for s in lib.list()}
    assert names == {"alpha": "Use for A.", "beta": "Use for B."}
    assert "alpha: Use for A." in lib.prompt_section()


def test_tag_splitter_handles_split_tags():
    sp = TagSplitter()
    out = []
    for chunk in [
        "Hel",
        "lo <thi",
        "nk>pondering</th",
        "ink> world <tool_",
        'call>{"name": "x"}</tool_call>!',
    ]:
        out += sp.feed(chunk)
    out += sp.flush()
    text = "".join(s for k, s in out if k == "text")
    thinking = "".join(s for k, s in out if k == "thinking")
    assert text == "Hello  world !" and thinking == "pondering"
    assert sp.tool_bodies == ['{"name": "x"}']


def _sse(chunks: list[dict]) -> bytes:
    return b"".join(f"data: {json.dumps(c)}\n\n".encode() for c in chunks) + b"data: [DONE]\n\n"


async def test_openai_stream_with_structured_tool_calls():
    chunks = [
        {"choices": [{"delta": {"content": "Let me look."}}]},
        {
            "choices": [
                {
                    "delta": {
                        "tool_calls": [
                            {"index": 0, "id": "c1", "function": {"name": "read_file", "arguments": '{"pa'}}
                        ]
                    }
                }
            ]
        },
        {
            "choices": [
                {
                    "delta": {"tool_calls": [{"index": 0, "function": {"arguments": 'th": "a"}'}}]},
                    "finish_reason": "tool_calls",
                }
            ]
        },
        {"choices": [], "usage": {"prompt_tokens": 120, "completion_tokens": 9}},
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert body["stream"] and body["tools"]
        return httpx.Response(200, content=_sse(chunks), headers={"content-type": "text/event-stream"})

    p = OpenAICompatProvider(ModelConfig(), client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    events = [e async for e in p.stream([{"role": "user", "content": "hi"}], [{"type": "function"}])]
    final = events[-1]
    assert isinstance(final, Completion)
    assert final.text == "Let me look." and final.usage.prompt_tokens == 120
    assert final.tool_calls[0].name == "read_file" and json.loads(final.tool_calls[0].arguments) == {
        "path": "a"
    }


async def test_openai_stream_with_qwen_text_tags():
    content = (
        '<think>plan</think>Sure.<tool_call>\n{"name": "run_shell", '
        '"arguments": {"command": "ls"}}\n</tool_call>'
    )
    chunks = [{"choices": [{"delta": {"content": content[i : i + 7]}}]} for i in range(0, len(content), 7)]

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=_sse(chunks))

    p = OpenAICompatProvider(ModelConfig(), client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    events = [e async for e in p.stream([{"role": "user", "content": "hi"}])]
    assert "".join(e.text for e in events if isinstance(e, ThinkingDelta)) == "plan"
    assert "".join(e.text for e in events if isinstance(e, TextDelta)) == "Sure."
    final = events[-1]
    assert final.tool_calls[0].name == "run_shell" and final.finish_reason == "tool_calls"


async def test_mcp_client_lists_and_calls_tools(workdir):
    mgr = MCPManager(
        {"echo": MCPServerConfig(command=sys.executable, args=[str(FIXTURES / "echo_mcp_server.py")])}
    )
    await mgr.start_all()
    try:
        st = mgr.status()[0]
        assert (st["name"], st["status"], st["tools"], st["error"], st["remote"]) == (
            "echo",
            "connected",
            ["shout"],
            "",
            False,
        )
        tool = mgr.tools()[0]
        assert tool.name == "echo__shout" and tool.kind == "read"
        r = await tool.run({"text": "hi"}, ToolContext(workdir=workdir))
        assert r.output == "HI"
    finally:
        await mgr.stop_all()


async def test_broken_mcp_server_does_not_crash(workdir):
    mgr = MCPManager({"bad": MCPServerConfig(command="/nonexistent/server")})
    await mgr.start_all()
    assert mgr.status()[0]["error"] and mgr.tools() == []
