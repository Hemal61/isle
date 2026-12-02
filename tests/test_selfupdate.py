"""'Improve iClaude': worktree branches, checks, Apply, rollback and undo, in a throwaway git repo."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from iclaude.agent import Agent, Conversation
from iclaude.config import AgentConfig
from iclaude.providers import FakeProvider
from iclaude.providers.fake import call, say
from iclaude.selfupdate import SelfUpdater, destructive_patterns
from iclaude.tools import BUILTIN_TOOLS

ROLLBACK = Path(__file__).resolve().parents[1] / "launcher" / "rollback.sh"
PERMS = 'DESTRUCTIVE_PATTERNS = [\n    r"\\brm\\b",\n    r"\\bsudo\\b",\n]\n'


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True).stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    r = tmp_path / "iclaude"
    (r / "web").mkdir(parents=True)
    (r / "src" / "iclaude").mkdir(parents=True)
    (r / "web" / "app.css").write_text(".ring { top: 0; }\n")
    (r / "src" / "iclaude" / "permissions.py").write_text(PERMS)
    (r / "pyproject.toml").write_text('[project]\nname = "x"\ndependencies = ["fastapi>=0.1"]\n')
    git(r, "init", "-q", "-b", "main")
    git(r, "-c", "user.name=t", "-c", "user.email=t@t", "add", "-A")
    git(r, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "start")
    return r


def updater(repo: Path, data: Path, passing: bool = True, starts: bool = True) -> SelfUpdater:
    cmd = ["python3", "-c", f"import sys; sys.exit({0 if passing else 1})"]
    return SelfUpdater(repo, data, check_commands=[cmd], smoke=lambda wt: (starts, "smoke"))


async def agent_edits(worktree: Path, script: list) -> str:
    async def yes(_):
        return True

    a = Agent(FakeProvider(script), BUILTIN_TOOLS, AgentConfig(sandbox=False), ask_permission=yes)
    return await a.run(Conversation(id="self", workdir=worktree, mode="auto"), "Move the ring down")


async def test_apply_merges_tags_and_marks_pending(repo: Path, tmp_path: Path) -> None:
    up = updater(repo, tmp_path / "data")
    slug, wt = up.start("Move the context ring down")
    assert wt.is_dir() and git(repo, "rev-parse", "--abbrev-ref", "HEAD") == "main"
    summary = await agent_edits(
        wt,
        [
            call("edit_file", {"path": "web/app.css", "old": "top: 0", "new": "top: 12px"}),
            say("Moved the ring."),
        ],
    )
    assert (repo / "web" / "app.css").read_text() == ".ring { top: 0; }\n"  # running checkout untouched
    res = up.check(slug, summary)
    assert res.ok and res.files == ["web/app.css"] and "top: 12px" in res.diff and not res.touches_security
    backups: list[Path] = []
    out = up.apply(slug, backup=lambda: backups.append(tmp_path / "b") or tmp_path / "b", summary=summary)
    assert backups, "the data folder is backed up first"
    assert (repo / "web" / "app.css").read_text() == ".ring { top: 12px; }\n"
    assert out["tag"] in git(repo, "tag") and out["restart"]
    assert (tmp_path / "data" / "self-updates" / "pending").read_text().startswith(f"TAG={out['tag']}")
    assert up.history()[-1]["status"] == "applied" and not wt.exists()


async def test_failed_checks_block_apply(repo: Path, tmp_path: Path) -> None:
    up = updater(repo, tmp_path / "data", passing=False)
    slug, wt = up.start("break things")
    (wt / "web" / "app.css").write_text("broken {")
    res = up.check(slug)
    assert not res.ok and not res.steps[0]["ok"]
    with pytest.raises(RuntimeError, match="checks did not pass"):
        up.apply(slug, backup=lambda: tmp_path)
    assert (repo / "web" / "app.css").read_text() == ".ring { top: 0; }\n"
    up2 = updater(repo, tmp_path / "data2", starts=False)
    slug2, wt2 = up2.start("starts badly")
    (wt2 / "web" / "app.css").write_text(".x{}")
    assert not up2.check(slug2).ok  # a failed headless start also blocks


def test_security_changes_need_a_second_confirmation_and_guards_cannot_be_weakened(
    repo: Path, tmp_path: Path
) -> None:
    up = updater(repo, tmp_path / "data")
    slug, wt = up.start("tweak permissions")
    (wt / "src" / "iclaude" / "permissions.py").write_text(PERMS.replace('    r"\\bsudo\\b",\n', ""))
    res = up.check(slug)
    assert res.weakens_guards == ["\\bsudo\\b"] and not res.ok
    with pytest.raises(RuntimeError, match="removes destructive-action guards"):
        up.apply(slug, backup=lambda: tmp_path)
    slug2, wt2 = up.start("stricter permissions")
    (wt2 / "src" / "iclaude" / "permissions.py").write_text(PERMS.replace("]\n", '    r"\\bkill\\b",\n]\n'))
    (wt2 / "pyproject.toml").write_text('[project]\nname = "x"\ndependencies = ["fastapi>=0.1", "leftpad"]\n')
    res2 = up.check(slug2)
    assert (
        res2.ok
        and res2.touches_security == ["src/iclaude/permissions.py"]
        and res2.new_dependencies == ["leftpad"]
    )
    with pytest.raises(PermissionError, match="touches security"):
        up.apply(slug2, backup=lambda: tmp_path)
    with pytest.raises(PermissionError, match="adds dependencies"):
        up.apply(slug2, backup=lambda: tmp_path, confirm_security=True)
    up.apply(slug2, backup=lambda: tmp_path, confirm_security=True, approve_dependencies=True)
    assert destructive_patterns((repo / "src" / "iclaude" / "permissions.py").read_text()) >= {
        "\\brm\\b",
        "\\bsudo\\b",
    }


def test_rollback_after_a_broken_start_and_undo(repo: Path, tmp_path: Path) -> None:
    data = tmp_path / "data"
    up = updater(repo, data)
    slug, wt = up.start("change css")
    (wt / "web" / "app.css").write_text(".ring { top: 99px; }\n")
    assert up.check(slug).ok
    out = up.apply(slug, backup=lambda: tmp_path)
    # the launcher saw the new version fail to start: rollback.sh (git only) restores the good tag
    subprocess.run([str(ROLLBACK), str(repo), str(data)], check=True)
    assert (repo / "web" / "app.css").read_text() == ".ring { top: 0; }\n"
    assert git(repo, "rev-parse", "HEAD") == git(repo, "rev-parse", out["tag"])
    assert not (data / "self-updates" / "pending").exists()
    notice = up.rollback_notice()
    assert out["tag"] in notice and up.history()[-1]["status"] == "rolled back"
    assert up.rollback_notice() == ""  # shown once

    # Undo: apply another update, then undo it from Settings
    slug2, wt2 = up.start("again")
    (wt2 / "web" / "app.css").write_text(".ring { top: 4px; }\n")
    assert up.check(slug2).ok
    out2 = up.apply(slug2, backup=lambda: tmp_path)
    assert (repo / "web" / "app.css").read_text() == ".ring { top: 4px; }\n"
    up.undo_last()
    assert git(repo, "rev-parse", "HEAD") == git(repo, "rev-parse", out2["tag"])
    assert up.history()[-1]["status"] == "undone"
    with pytest.raises(RuntimeError, match="no applied update"):
        up.undo_last()


def test_discard_removes_the_branch(repo: Path, tmp_path: Path) -> None:
    up = updater(repo, tmp_path / "data")
    slug, wt = up.start("never mind")
    up.discard(slug)
    assert not wt.exists() and f"iclaude-self/{slug}" not in git(repo, "branch")


def test_improve_api_flow(repo: Path, tmp_path: Path, paths) -> None:
    from conftest import TEST_HOSTS, make_test_client

    from iclaude.config import Settings
    from iclaude.runtime import Runtime
    from iclaude.server import create_app

    rt = Runtime(paths, Settings(), manage_model=False)
    rt.selfupdate = updater(repo, tmp_path / "data")  # never the real iClaude repo in tests
    with make_test_client(create_app(rt, allowed_hosts=TEST_HOSTS)) as c:
        r = c.post("/api/self/start", json={"request": "Make the ring bigger"}).json()
        cid = r["chat"]["id"]
        assert r["chat"]["self_slug"] and r["message"].startswith("[Improve iClaude]")
        wt = Path(r["chat"]["workdir"])
        (wt / "web" / "app.css").write_text(".ring { top: 0; scale: 1.2; }\n")
        chk = c.post(f"/api/chats/{cid}/self/check").json()["check"]
        assert chk["ok"] and chk["files"] == ["web/app.css"]
        out = c.post(f"/api/chats/{cid}/self/apply", json={}).json()
        assert out["restart"] and "scale: 1.2" in (repo / "web" / "app.css").read_text()
        assert c.get("/api/self/history").json()["history"][0]["status"] == "applied"
        assert c.post(f"/api/chats/{cid}/self/check").status_code == 400  # no longer a self chat
        c.post("/api/self/undo")
        assert "scale" not in (repo / "web" / "app.css").read_text()
