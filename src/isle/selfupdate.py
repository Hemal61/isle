"""'Improve Isle': change Isle's own code from a chat, safely.

1. A self-update chat works in a separate git worktree on a branch ``isle-self/<slug>``,
   never in the checkout that is running.
2. When the agent is done, ``check`` commits the work on that branch and runs the full tests,
   ruff and a quick headless start (spare port, throwaway data folder).
3. You see a card with a summary, the diff and the results. Nothing changes until you click
   Apply. Apply is refused if the checks failed, if the change removes a destructive-command
   guard, or if new dependencies were not approved.
4. Apply backs up the data folder, tags the current main as ``isle-good-<timestamp>``,
   merges the branch, rebuilds the launcher if needed, and writes a "pending" marker. The
   launcher checks the next start; if Isle does not answer within about 60 s it rolls main
   back to the tag by itself (see launcher/rollback.sh) and tells you.
5. "Undo last update" moves main back to the tag. Your data (chats, memory, config, Keychain)
   is never part of an update.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import tomllib
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

# Changes here get a red "touches security" warning and need a second confirmation.
PROTECTED = (
    "src/isle/permissions.py",
    "src/isle/tools/shell.py",
    "src/isle/secrets_store.py",
    "src/isle/mcp_auth.py",
    "src/isle/mcp_secrets.py",
    "src/isle/app.py",
    "src/isle/selfupdate.py",
    "launcher/",
)
# In server.py only the request guard (Host/Origin/token checks) is protected.
GUARD_WORDS = re.compile(r"guard|TOKEN|api_token|allowed_hosts|compare_digest|origin|_hostname", re.I)

Runner = Callable[[list[str], Path, dict[str, str] | None, int], tuple[int, str]]


def run(cmd: list[str], cwd: Path, env: dict[str, str] | None = None, timeout: int = 900) -> tuple[int, str]:
    try:
        p = subprocess.run(
            cmd, cwd=cwd, env={**os.environ, **(env or {})}, capture_output=True, text=True, timeout=timeout
        )
        return p.returncode, (p.stdout + p.stderr)[-20_000:]
    except subprocess.TimeoutExpired:
        return 124, f"Timed out after {timeout}s: {' '.join(cmd)}"
    except OSError as e:
        return 127, str(e)


def slugify(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:40].strip("-")
    return f"{s or 'change'}-{time.strftime('%m%d-%H%M%S')}"


def destructive_patterns(source: str) -> set[str]:
    m = re.search(r"DESTRUCTIVE_PATTERNS\s*=\s*\[(.*?)\n\]", source, re.S)
    return set(re.findall(r'r"([^"]+)"', m.group(1))) if m else set()


def dependencies(pyproject: str) -> set[str]:
    try:
        data = tomllib.loads(pyproject)
    except tomllib.TOMLDecodeError:
        return set()
    proj = data.get("project", {})
    deps = set(proj.get("dependencies", []))
    for extra in (proj.get("optional-dependencies") or {}).values():
        deps |= set(extra)
    for group in (data.get("dependency-groups") or {}).values():
        deps |= {d for d in group if isinstance(d, str)}
    return {re.split(r"[<>=!~;\[ ]", d, maxsplit=1)[0].strip().lower() for d in deps}


@dataclass
class CheckResult:
    ok: bool
    steps: list[dict[str, Any]] = field(default_factory=list)
    diff: str = ""
    files: list[str] = field(default_factory=list)
    touches_security: list[str] = field(default_factory=list)
    weakens_guards: list[str] = field(default_factory=list)
    new_dependencies: list[str] = field(default_factory=list)
    commit: str = ""


class SelfUpdater:
    def __init__(
        self,
        repo: Path,
        data_dir: Path,
        runner: Runner = run,
        check_commands: list[list[str]] | None = None,
        smoke: Callable[[Path], tuple[bool, str]] | None = None,
        main_branch: str = "main",
    ) -> None:
        self.repo = repo
        self.home = data_dir / "self-updates"
        self.run = runner
        self.main = main_branch
        self.check_commands = check_commands or [
            ["uv", "run", "--offline", "pytest", "-q"],
            ["uv", "run", "--offline", "ruff", "check", "."],
            ["uv", "run", "--offline", "ruff", "format", "--check", "."],
        ]
        self.smoke = smoke if smoke is not None else self.smoke_start

    # ---------------------------------------------------------------- helpers
    def git(self, *args: str, cwd: Path | None = None) -> str:
        code, out = self.run(["git", *args], cwd or self.repo, None, 120)
        if code != 0:
            raise RuntimeError(f"git {' '.join(args)} failed: {out.strip()[-400:]}")
        return out.strip()

    def worktree(self, slug: str) -> Path:
        return self.home / "worktrees" / slug

    def history_file(self) -> Path:
        return self.home / "history.json"

    def history(self) -> list[dict[str, Any]]:
        try:
            return json.loads(self.history_file().read_text())
        except (OSError, json.JSONDecodeError):
            return []

    def _save_history(self, items: list[dict[str, Any]]) -> None:
        self.home.mkdir(parents=True, exist_ok=True)
        self.history_file().write_text(json.dumps(items, indent=2))

    # ------------------------------------------------------------------ start
    def start(self, request: str) -> tuple[str, Path]:
        """A fresh branch and worktree from main, for one change."""
        if not (self.repo / ".git").exists():
            raise RuntimeError("Isle's folder is not a git repository, so it can't update itself safely.")
        slug = slugify(request)
        wt = self.worktree(slug)
        wt.parent.mkdir(parents=True, exist_ok=True)
        self.git("worktree", "add", "-b", f"isle-self/{slug}", str(wt), self.main)
        return slug, wt

    # ------------------------------------------------------------------ check
    def check(self, slug: str, summary: str = "") -> CheckResult:
        wt = self.worktree(slug)
        if not wt.is_dir():
            raise RuntimeError("That update's working copy is gone. Start it again.")
        self.git("add", "-A", cwd=wt)
        if self.git("status", "--porcelain", cwd=wt):
            msg = "Isle self-update: " + (summary.strip().splitlines()[0][:72] if summary.strip() else slug)
            self.git(
                "-c",
                "user.name=Isle",
                "-c",
                "user.email=isle@localhost",
                "commit",
                "-q",
                "-m",
                msg,
                cwd=wt,
            )
        files = [f for f in self.git("diff", "--name-only", f"{self.main}...HEAD", cwd=wt).splitlines() if f]
        res = CheckResult(ok=False, files=files, commit=self.git("rev-parse", "HEAD", cwd=wt))
        if not files:
            res.steps.append({"name": "changes", "ok": False, "output": "The agent didn't change any files."})
            return res
        res.diff = self.git("diff", f"{self.main}...HEAD", cwd=wt)[:200_000]
        # protected areas
        for f in files:
            if any(f == p or (p.endswith("/") and f.startswith(p)) for p in PROTECTED):
                res.touches_security.append(f)
        server_diff = self.git("diff", f"{self.main}...HEAD", "--", "src/isle/server.py", cwd=wt)
        changed = [
            ln for ln in server_diff.splitlines() if ln[:1] in "+-" and not ln.startswith(("+++", "---"))
        ]
        if any(GUARD_WORDS.search(ln) for ln in changed):
            res.touches_security.append("src/isle/server.py (request guard)")
        # destructive-action prompts can never be weakened by a self-update
        old = destructive_patterns(self._show(self.main, "src/isle/permissions.py"))
        new = destructive_patterns(self._show("HEAD", "src/isle/permissions.py", wt))
        res.weakens_guards = sorted(old - new)
        # new dependencies need your approval
        res.new_dependencies = sorted(
            dependencies(self._show("HEAD", "pyproject.toml", wt))
            - dependencies(self._show(self.main, "pyproject.toml"))
        )
        all_ok = True
        for cmd in self.check_commands:
            code, out = self.run(cmd, wt, {"ISLE_HOME": str(self.home / "check-data")}, 900)
            res.steps.append({"name": " ".join(cmd[-3:]), "ok": code == 0, "output": out[-6000:]})
            all_ok &= code == 0
        ok, out = self.smoke(wt)
        res.steps.append({"name": "headless start", "ok": ok, "output": out[-3000:]})
        res.ok = all_ok and ok and not res.weakens_guards
        (self.home / f"{slug}.check.json").write_text(json.dumps(asdict(res)))
        return res

    def _show(self, ref: str, path: str, cwd: Path | None = None) -> str:
        code, out = self.run(["git", "show", f"{ref}:{path}"], cwd or self.repo, None, 60)
        return out if code == 0 else ""

    def smoke_start(self, wt: Path) -> tuple[bool, str]:
        """Start the changed Isle headless on a spare port with a throwaway data folder."""
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        data = Path(tempfile.mkdtemp(prefix="isle-smoke-"))
        env = {**os.environ, "ISLE_HOME": str(data)}
        proc = subprocess.Popen(
            ["uv", "run", "--offline", "isle", "--no-window", "--no-model", "--port", str(port)],
            cwd=wt,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        try:
            import urllib.request

            for _ in range(120):
                time.sleep(0.5)
                if proc.poll() is not None:
                    return False, (proc.stdout.read().decode(errors="replace") if proc.stdout else "")[-3000:]
                tok = (
                    (data / "session-token").read_text().strip() if (data / "session-token").exists() else ""
                )
                if not tok:
                    continue
                try:
                    req = urllib.request.Request(
                        f"http://127.0.0.1:{port}/api/status", headers={"X-Isle-Token": tok}
                    )
                    with urllib.request.urlopen(req, timeout=2) as r:
                        if r.status == 200:
                            return True, f"Started and answered on port {port}."
                except OSError:
                    continue
            return False, "It did not answer within 60 seconds."
        finally:
            if proc.poll() is None:
                os.killpg(proc.pid, 15)
                try:
                    proc.wait(10)
                except subprocess.TimeoutExpired:
                    os.killpg(proc.pid, 9)
            shutil.rmtree(data, ignore_errors=True)

    # ------------------------------------------------------------------ apply
    def apply(
        self,
        slug: str,
        backup: Callable[[], Path],
        confirm_security: bool = False,
        approve_dependencies: bool = False,
        summary: str = "",
        rebuild: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        f = self.home / f"{slug}.check.json"
        if not f.exists():
            raise RuntimeError("Run the checks first.")
        res = json.loads(f.read_text())
        wt = self.worktree(slug)
        if self.git("rev-parse", "HEAD", cwd=wt) != res["commit"]:
            raise RuntimeError("The update changed after it was checked. Check it again.")
        if res["weakens_guards"]:
            raise RuntimeError(
                "Refused: this change removes destructive-action guards: " + ", ".join(res["weakens_guards"])
            )
        if not res["ok"]:
            raise RuntimeError("Refused: the checks did not pass.")
        if res["touches_security"] and not confirm_security:
            raise PermissionError("This update touches security code. Confirm it a second time to apply.")
        if res["new_dependencies"] and not approve_dependencies:
            raise PermissionError("This update adds dependencies: " + ", ".join(res["new_dependencies"]))
        if self.git("status", "--porcelain", "--untracked-files=no"):
            raise RuntimeError("Isle's own folder has uncommitted changes. Commit or stash them first.")
        if self.git("rev-parse", "--abbrev-ref", "HEAD") != self.main:
            raise RuntimeError(f"Isle's folder is not on {self.main}.")
        backup_dir = backup()
        good = self.git("rev-parse", "HEAD")
        tag = f"isle-good-{time.strftime('%Y%m%d-%H%M%S')}-{good[:7]}"
        existing = set(self.git("tag", "--list", "isle-good-*").split())
        n = 1
        while tag in existing:
            n += 1
            tag = f"isle-good-{time.strftime('%Y%m%d-%H%M%S')}-{good[:7]}-{n}"
        self.git("tag", tag, good)
        self.git(
            "-c",
            "user.name=Isle",
            "-c",
            "user.email=isle@localhost",
            "merge",
            "--no-ff",
            "-q",
            "-m",
            f"Apply Isle self-update {slug}",
            f"isle-self/{slug}",
        )
        merged = self.git("rev-parse", "HEAD")
        if rebuild and any(x.startswith("launcher/") for x in res["files"]):
            rebuild()
        # the launcher checks the next start and rolls back to this tag if it fails
        (self.home / "pending").write_text(f"TAG={tag}\nMERGED={merged}\nSLUG={slug}\n")
        hist = self.history()
        hist.append(
            {
                "slug": slug,
                "summary": summary[:300],
                "tag": tag,
                "merged": merged,
                "files": res["files"],
                "applied": time.strftime("%Y-%m-%d %H:%M"),
                "backup": str(backup_dir),
                "status": "applied",
            }
        )
        self._save_history(hist)
        self.git("worktree", "remove", "--force", str(wt))
        return {"tag": tag, "merged": merged, "restart": True}

    def undo_last(self) -> dict[str, Any]:
        hist = self.history()
        last = next((h for h in reversed(hist) if h["status"] == "applied"), None)
        if last is None:
            raise RuntimeError("There is no applied update to undo.")
        if self.git("rev-parse", "HEAD") != last["merged"]:
            raise RuntimeError(
                "Isle's code has changed since that update, so it can't be undone automatically."
            )
        if self.git("status", "--porcelain", "--untracked-files=no"):
            raise RuntimeError("Isle's own folder has uncommitted changes.")
        self.git("reset", "--hard", last["tag"])
        last["status"] = "undone"
        last["undone"] = time.strftime("%Y-%m-%d %H:%M")
        self._save_history(hist)
        (self.home / "pending").unlink(missing_ok=True)
        return {"tag": last["tag"], "restart": True}

    def rollback_notice(self) -> str:
        f = self.home / "rolled-back"
        if f.exists():
            text = f.read_text().strip()
            f.unlink()
            for h in (hist := self.history()):
                if h["status"] == "applied" and h["tag"] in text:
                    h["status"] = "rolled back"
            self._save_history(hist)
            return text
        return ""

    def discard(self, slug: str) -> None:
        wt = self.worktree(slug)
        if wt.exists():
            self.git("worktree", "remove", "--force", str(wt))
        self.run(["git", "branch", "-D", f"isle-self/{slug}"], self.repo, None, 60)


def restart_app(app_dir: Path) -> None:
    """Relaunch Isle after the current process quits (keeps chats: they're in the data folder).

    The native shell (Isle.app) if it is installed, otherwise the pywebview launcher.
    """
    app = next((a for a in (app_dir / "Isle.app", app_dir / "Isle (legacy).app") if a.exists()), None)
    if sys.platform == "darwin" and app is not None:
        subprocess.Popen(
            ["/bin/bash", "-c", f'sleep 3; open "{app}"'],
            start_new_session=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
