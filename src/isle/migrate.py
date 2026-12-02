"""One-time move from the app's old name (iClaude) to Isle.

On the first launch of Isle:

1. **Data folder.** ``~/Library/Application Support/iClaude`` is copied to ``…/Isle``, every
   file is checked (size and SHA-256), chat working folders that pointed inside the old folder
   are re-pointed at the new one, and only then does the copy become ``Isle``. The old folder is
   kept, renamed ``iClaude.migrated-<date>``, so nothing is ever deleted.
2. **Keychain.** Each secret under the Keychain service ``iClaude`` is copied to ``Isle`` and
   read back to check it. The old items are left in place until you delete them.

The result is written to ``migration.json`` in the new folder. Each step is skipped when there
is nothing to do, so this is safe to run on every launch.
"""

from __future__ import annotations

import datetime as _dt
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .secrets_store import SECURITY, SecretStore

LEGACY_NAME = "iClaude"
LEGACY_SERVICE = "iClaude"
RECORD = "migration.json"


def legacy_home_for(new_home: Path) -> Path:
    """Where the old app kept its data, next to the new folder."""
    name = LEGACY_NAME if sys.platform == "darwin" else LEGACY_NAME.lower()
    return new_home.parent / name


def _digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _inventory(root: Path) -> dict[str, tuple[int, str]]:
    out: dict[str, tuple[int, str]] = {}
    for p in sorted(root.rglob("*")):
        if p.is_file() and not p.is_symlink():
            out[str(p.relative_to(root))] = (p.stat().st_size, _digest(p))
    return out


def _repoint_paths(db: Path, old: Path, new: Path) -> int:
    """Chat working folders and project folders inside the old data folder move with it."""
    if not db.exists():
        return 0
    prefix_old, prefix_new = str(old), str(new)
    changed = 0
    con = sqlite3.connect(db)
    try:
        for table, col in (("chats", "workdir"), ("projects", "folder")):
            try:
                cur = con.execute(
                    f"UPDATE {table} SET {col} = ? || substr({col}, ?) WHERE {col} = ? OR {col} LIKE ?",
                    (prefix_new, len(prefix_old) + 1, prefix_old, prefix_old + "/%"),
                )
                changed += cur.rowcount
            except sqlite3.OperationalError:  # table not there in a very old database
                continue
        con.commit()
    finally:
        con.close()
    return changed


def _already_in_use(p: Path) -> bool:
    """The new folder holds real data (not just the launcher's log from this very launch)."""
    return (p / "config.json").exists() or (p / "chats.db").exists()


def _merge_into(src: Path, dest: Path) -> None:
    """Move files written to the new folder before migration (launcher logs) into the copy."""
    for f in sorted(src.rglob("*")):
        if not f.is_file():
            continue
        target = dest / f.relative_to(src)
        if target.exists():
            target = target.with_name(target.stem + ".isle" + target.suffix)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(f), target)


def migrate_data(old: Path, new: Path, today: str | None = None) -> dict[str, Any]:
    """Copy, verify and switch over. Returns what happened (never raises for "nothing to do")."""
    today = today or _dt.date.today().isoformat()
    if not old.is_dir():
        return {"data": "nothing to migrate"}
    if _already_in_use(new):
        return {"data": "already migrated"}

    staging = new.with_name(new.name + ".migrating")
    if staging.exists():
        shutil.rmtree(staging)  # a copy left over from an interrupted attempt
    shutil.copytree(old, staging, symlinks=True)

    before, after = _inventory(old), _inventory(staging)
    if before != after:
        shutil.rmtree(staging, ignore_errors=True)
        missing = sorted(set(before) ^ set(after)) or [k for k in before if before[k] != after.get(k)]
        raise RuntimeError(f"Copy check failed; nothing was changed. Differences: {missing[:5]}")

    repointed = _repoint_paths(staging / "chats.db", old, new)
    if new.exists():
        _merge_into(new, staging)
        shutil.rmtree(new)
    staging.rename(new)

    kept = old.with_name(f"{old.name}.migrated-{today}")
    n = 2
    while kept.exists():
        kept = old.with_name(f"{old.name}.migrated-{today}-{n}")
        n += 1
    old.rename(kept)
    return {
        "data": "migrated",
        "from": str(old),
        "kept_old_copy_at": str(kept),
        "files_checked": len(before),
        "paths_repointed": repointed,
        "date": today,
    }


def keychain_accounts(service: str, run: Callable[[list[str]], str] | None = None) -> list[str]:
    """Account names of the generic passwords stored under ``service`` (names only, no values)."""

    def _run(cmd: list[str]) -> str:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        return r.stdout

    text = (run or _run)([SECURITY, "dump-keychain"])
    accounts: list[str] = []
    for block in re.split(r"(?m)^keychain: ", text):
        if not re.search(r'^\s*class: "genp"', block, re.M):
            continue
        svce = re.search(r'"svce"<blob>="([^"]*)"', block)
        acct = re.search(r'"acct"<blob>="([^"]*)"', block)
        if svce and acct and svce.group(1) == service and acct.group(1) not in accounts:
            accounts.append(acct.group(1))
    return accounts


def migrate_keychain(old: SecretStore, new: SecretStore, accounts: list[str]) -> dict[str, Any]:
    """Copy each secret and read it back. Old items are left alone."""
    copied: list[str] = []
    already: list[str] = []
    failed: list[str] = []
    for acc in accounts:
        try:
            value = old.get(acc)
            if value is None:
                failed.append(acc)
                continue
            if new.get(acc) == value:
                already.append(acc)
                continue
            new.set(acc, value)
            (copied if new.get(acc) == value else failed).append(acc)
        except Exception:
            failed.append(acc)
    return {"copied": copied, "already_there": already, "failed": failed, "old_items_kept": True}


def _read_record(home: Path) -> dict[str, Any]:
    try:
        data = json.loads((home / RECORD).read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_record(home: Path, record: dict[str, Any]) -> None:
    home.mkdir(parents=True, exist_ok=True)
    tmp = home / (RECORD + ".tmp")
    tmp.write_text(json.dumps(record, indent=2))
    os.replace(tmp, home / RECORD)


def run(
    new_home: Path,
    *,
    old_home: Path | None = None,
    old_store: SecretStore | None = None,
    new_store: SecretStore | None = None,
    accounts: list[str] | None = None,
    log: Callable[[str], None] = print,
) -> dict[str, Any]:
    """Everything above, once. Safe to call on every launch."""
    old_home = old_home or legacy_home_for(new_home)
    record = _read_record(new_home)
    result = migrate_data(old_home, new_home)
    if result["data"] == "migrated":
        log(f"moved your data from {result['from']} (old copy kept at {result['kept_old_copy_at']})")
        record["data"] = result
    if not new_home.exists() or record.get("keychain", {}).get("done"):
        if record:
            _write_record(new_home, record)
        return record

    if old_store is None or new_store is None:
        if sys.platform != "darwin":
            return record
        from .secrets_store import KeychainStore

        old_store, new_store = KeychainStore(LEGACY_SERVICE), KeychainStore()
    try:
        names = accounts if accounts is not None else keychain_accounts(LEGACY_SERVICE)
    except Exception as e:
        log(f"could not list old Keychain items: {e}")
        return record
    kc = migrate_keychain(old_store, new_store, names)
    kc["done"] = not kc["failed"]
    record["keychain"] = kc
    _write_record(new_home, record)
    if kc["copied"]:
        log(f"copied {len(kc['copied'])} Keychain item(s) from {LEGACY_SERVICE!r} to the new name")
    if kc["failed"]:
        log(f"{len(kc['failed'])} Keychain item(s) could not be copied; will retry next launch")
    return record
