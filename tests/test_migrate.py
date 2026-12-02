"""The one-time move from iClaude to Isle, on a fake home folder and a fake Keychain."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from isle import migrate
from isle.secrets_store import MemoryStore


def _old_install(old: Path) -> None:
    (old / "memory").mkdir(parents=True)
    (old / "workspaces" / "c1").mkdir(parents=True)
    (old / "config.json").write_text(json.dumps({"port": 8770, "permission_mode": "auto"}))
    (old / "memory" / "MEMORY.md").write_text("remember this\n")
    (old / "workspaces" / "c1" / "notes.txt").write_text("work")
    (old / "sharing.json").write_text(json.dumps({"remembered": {"pattern-tutor": "share"}}))
    con = sqlite3.connect(old / "chats.db")
    con.execute("CREATE TABLE chats (id TEXT, workdir TEXT)")
    con.execute("CREATE TABLE projects (id TEXT, folder TEXT)")
    con.execute("INSERT INTO chats VALUES ('c1', ?)", (str(old / "workspaces" / "c1"),))
    con.execute("INSERT INTO chats VALUES ('c2', '/Users/someone/code')")
    con.execute("INSERT INTO projects VALUES ('p1', ?)", (str(old) + "-other",))  # not inside it
    con.commit()
    con.close()


def test_data_is_copied_verified_and_old_folder_kept(tmp_path: Path) -> None:
    old, new = tmp_path / "iClaude", tmp_path / "Isle"
    _old_install(old)

    r = migrate.migrate_data(old, new, today="2026-12-02")

    assert r["data"] == "migrated" and r["files_checked"] == 5 and r["paths_repointed"] == 1
    assert not old.exists()
    kept = tmp_path / "iClaude.migrated-2026-12-02"
    assert (kept / "memory" / "MEMORY.md").read_text() == "remember this\n"  # old copy intact
    assert (new / "memory" / "MEMORY.md").read_text() == "remember this\n"
    assert json.loads((new / "config.json").read_text())["permission_mode"] == "auto"
    assert json.loads((new / "sharing.json").read_text())["remembered"] == {"pattern-tutor": "share"}
    con = sqlite3.connect(new / "chats.db")
    rows = dict(con.execute("SELECT id, workdir FROM chats"))
    folder = con.execute("SELECT folder FROM projects").fetchone()[0]
    con.close()
    assert rows == {"c1": str(new / "workspaces" / "c1"), "c2": "/Users/someone/code"}
    assert folder == str(old) + "-other"
    # the old copy's database still points at the old folder: it is a true backup
    con = sqlite3.connect(kept / "chats.db")
    assert con.execute("SELECT workdir FROM chats WHERE id='c1'").fetchone()[0].startswith(str(old))
    con.close()


def test_nothing_happens_when_already_migrated_or_nothing_to_move(tmp_path: Path) -> None:
    old, new = tmp_path / "iClaude", tmp_path / "Isle"
    assert migrate.migrate_data(old, new)["data"] == "nothing to migrate"
    _old_install(old)
    new.mkdir()
    (new / "config.json").write_text("{}")
    assert migrate.migrate_data(old, new)["data"] == "already migrated"
    assert old.exists()  # untouched


def test_a_new_folder_with_only_the_launcher_log_does_not_block_migration(tmp_path: Path) -> None:
    old, new = tmp_path / "iClaude", tmp_path / "Isle"
    _old_install(old)
    (old / "logs").mkdir()
    (old / "logs" / "launcher.log").write_text("old log\n")
    (new / "logs").mkdir(parents=True)
    (new / "logs" / "launcher.log").write_text("=== launching Isle\n")
    assert migrate.migrate_data(old, new, today="2026-12-02")["data"] == "migrated"
    assert (new / "logs" / "launcher.log").read_text() == "old log\n"
    assert (new / "logs" / "launcher.isle.log").read_text() == "=== launching Isle\n"


def test_a_failed_copy_check_changes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    old, new = tmp_path / "iClaude", tmp_path / "Isle"
    _old_install(old)
    real = migrate._inventory
    calls = {"n": 0}

    def flaky(root: Path) -> dict[str, tuple[int, str]]:
        calls["n"] += 1
        inv = real(root)
        if calls["n"] == 2:
            inv.pop(next(iter(inv)))
        return inv

    monkeypatch.setattr(migrate, "_inventory", flaky)
    with pytest.raises(RuntimeError, match="nothing was changed"):
        migrate.migrate_data(old, new)
    assert old.exists() and not new.exists()
    assert not (tmp_path / "Isle.migrating").exists()


def test_second_migration_on_the_same_day_gets_a_new_backup_name(tmp_path: Path) -> None:
    (tmp_path / "iClaude.migrated-2026-12-02").mkdir()
    old, new = tmp_path / "iClaude", tmp_path / "Isle"
    _old_install(old)
    r = migrate.migrate_data(old, new, today="2026-12-02")
    assert r["kept_old_copy_at"].endswith("iClaude.migrated-2026-12-02-2")


DUMP = """keychain: "/Users/x/Library/Keychains/login.keychain-db"
version: 512
class: "genp"
attributes:
    "acct"<blob>="mcp/github/token"
    "svce"<blob>="iClaude"
keychain: "/Users/x/Library/Keychains/login.keychain-db"
class: "genp"
attributes:
    "acct"<blob>="someone-else"
    "svce"<blob>="OtherApp"
keychain: "/Users/x/Library/Keychains/login.keychain-db"
class: "inet"
attributes:
    "acct"<blob>="web"
    "svce"<blob>="iClaude"
keychain: "/Users/x/Library/Keychains/login.keychain-db"
class: "genp"
attributes:
    "acct"<blob>="oauth/notion"
    "svce"<blob>="iClaude"
"""


def test_keychain_accounts_are_found_by_service_only() -> None:
    assert migrate.keychain_accounts("iClaude", run=lambda _cmd: DUMP) == ["mcp/github/token", "oauth/notion"]


def test_keychain_items_are_copied_checked_and_old_ones_kept() -> None:
    old, new = MemoryStore(), MemoryStore()
    old.set("mcp/github/token", "ghp_fake")
    old.set("oauth/notion", "tok")
    new.set("oauth/notion", "tok")
    r = migrate.migrate_keychain(old, new, ["mcp/github/token", "oauth/notion", "gone"])
    assert r["copied"] == ["mcp/github/token"]
    assert r["already_there"] == ["oauth/notion"]
    assert r["failed"] == ["gone"]
    assert new.get("mcp/github/token") == "ghp_fake" and old.get("mcp/github/token") == "ghp_fake"


def test_run_does_everything_once_and_records_it(tmp_path: Path) -> None:
    old, new = tmp_path / "iClaude", tmp_path / "Isle"
    _old_install(old)
    old_kc, new_kc = MemoryStore(), MemoryStore()
    old_kc.set("mcp/a", "1")
    logs: list[str] = []
    rec = migrate.run(
        new, old_home=old, old_store=old_kc, new_store=new_kc, accounts=["mcp/a"], log=logs.append
    )
    assert rec["data"]["data"] == "migrated" and rec["keychain"]["done"] is True
    assert new_kc.get("mcp/a") == "1"
    assert json.loads((new / "migration.json").read_text())["keychain"]["copied"] == ["mcp/a"]
    # a second launch does nothing new
    again = migrate.run(new, old_home=old, old_store=old_kc, new_store=new_kc, accounts=["mcp/a"])
    assert again["keychain"]["copied"] == ["mcp/a"]
    assert len(logs) == 2
