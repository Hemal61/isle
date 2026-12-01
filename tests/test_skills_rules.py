"""Skills are suggested and loaded when they fit; rules are always in the prompt."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from conftest import TEST_HOSTS, make_test_client

from iclaude.agent import Agent, AgentServices, Conversation
from iclaude.config import AgentConfig, Paths, Settings
from iclaude.providers import FakeProvider
from iclaude.providers.fake import call, say
from iclaude.rules import Rules
from iclaude.runtime import BUNDLED_SKILLS, Runtime
from iclaude.server import create_app
from iclaude.skills import SkillLibrary, import_skill, scan_importable
from iclaude.tools import BUILTIN_TOOLS


def test_rules_from_settings_and_the_working_folder(tmp_path: Path) -> None:
    rules = Rules(tmp_path / "rules")
    rules.write("Use uv, not pip.")
    rules.write("Project uses Django.", "p1")
    wd = tmp_path / "work"
    (wd / ".iclaude").mkdir(parents=True)
    (wd / "CLAUDE.md").write_text("Run tests with pytest -q.")
    (wd / "AGENTS.md").write_text("x" * 20_000)
    (wd / ".iclaude" / "rules.md").write_text("Never touch migrations.")
    active = rules.active("p1", wd)
    assert [r["label"] for r in active] == [
        "Global rules",
        "Project rules",
        "CLAUDE.md",
        "AGENTS.md",
        ".iclaude/rules.md",
    ]
    assert active[3]["text"].endswith("[... cut]") and len(active[3]["text"]) < 12_100
    section = Rules.prompt_section(active)
    assert section.startswith("## Rules (always follow these)") and "Never touch migrations." in section
    assert rules.active(None, None) == [
        {"source": "global", "label": "Global rules", "text": "Use uv, not pip."}
    ]


def test_skill_suggestions_and_disabling() -> None:
    lib = SkillLibrary(BUNDLED_SKILLS)
    assert lib.suggest("Please add pytest tests to my Python package")[0] == "python-project"
    assert "web-page" in lib.suggest("Build an HTML page with a small web app demo")
    assert lib.suggest("hello there") == []
    lib.disabled = {"python-project"}
    assert "python-project" not in [s.name for s in lib.list()]
    assert "python-project" not in lib.suggest("Please add pytest tests to my Python package")
    assert lib.get("python-project") is None and any(s.name == "python-project" for s in lib.all())


async def test_the_model_is_pointed_at_the_matching_skill_and_loads_it(workdir: Path) -> None:
    seen: dict[str, Any] = {}

    def first(messages: list[dict[str, Any]]):
        seen["system"] = messages[0]["content"]
        if "Likely useful for this request: python-project" in messages[0]["content"]:
            return call("load_skill", {"name": "python-project"})
        return say("no skill")

    events: list[dict[str, Any]] = []

    async def emit(ev: dict[str, Any]) -> None:
        events.append(ev)

    agent = Agent(
        FakeProvider([first, say("Done, following the skill.")]),
        BUILTIN_TOOLS,
        AgentConfig(sandbox=False),
        AgentServices(skills=SkillLibrary(BUNDLED_SKILLS), rules="## Rules (always follow these)\nUse uv."),
        emit=emit,
    )
    out = await agent.run(
        Conversation(id="c", workdir=workdir, mode="auto"), "Set up a Python package with tests"
    )
    assert out == "Done, following the skill."
    assert "## Rules (always follow these)" in seen["system"]
    res = next(e for e in events if e["type"] == "tool_result")
    assert res["name"] == "load_skill" and res["output"].startswith("# Skill: python-project")


def test_import_claude_skills(tmp_path: Path) -> None:
    src = tmp_path / "claude-skills"
    (src / "pdf-tools" / "scripts").mkdir(parents=True)
    (src / "pdf-tools" / "SKILL.md").write_text(
        "---\nname: pdf-tools\ndescription: Use for PDFs.\n---\nSteps"
    )
    (src / "pdf-tools" / "scripts" / "split.py").write_text("print(1)")
    (src / "notes.md").write_text("---\nname: notes\ndescription: Use for notes.\n---\nBody")
    (src / "linked").symlink_to(src / "pdf-tools")
    found = scan_importable(src)
    assert sorted(f["name"] for f in found) == ["notes", "pdf-tools"]
    dest = tmp_path / "mine"
    for f in found:
        import_skill(dest, Path(f["id"]))
    assert (dest / "pdf-tools" / "scripts" / "split.py").exists() and (dest / "notes" / "SKILL.md").exists()


def test_skills_and_rules_api(paths: Paths, tmp_path: Path) -> None:
    rt = Runtime(paths, Settings(), manage_model=False)
    app = create_app(rt, allowed_hosts=TEST_HOSTS)
    with make_test_client(app) as c:
        r = c.post(
            "/api/skills",
            json={"name": "csv-reports", "description": "Use for CSV reports.", "body": "1. Read"},
        )
        assert any(s["name"] == "csv-reports" and s["source"] == "yours" for s in r.json()["skills"])
        assert c.post("/api/skills", json={"name": "Bad Name!", "description": "x"}).status_code == 400
        c.post("/api/skills/csv-reports/enabled", json={"enabled": False})
        assert "csv-reports" in rt.settings.disabled_skills and rt.skills.get("csv-reports") is None
        text = c.get("/api/skills/debugging").json()["text"]
        c.put(
            "/api/skills/debugging", json={"text": text + "\nExtra step."}
        )  # your own copy of a bundled skill
        assert "Extra step." in (paths.skills / "debugging" / "SKILL.md").read_text()
        assert c.delete("/api/skills/web-page").status_code == 400  # bundled: switch off instead
        c.put("/api/rules", json={"text": "Be brief."})
        cid = c.post("/api/chats", json={}).json()["id"]
        rules = c.get(f"/api/chats/{cid}/rules").json()["rules"]
        assert rules == [{"source": "global", "label": "Global rules", "chars": 9}]
