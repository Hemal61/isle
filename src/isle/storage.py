"""Chats, projects and memory, stored in SQLite and Markdown files with automatic backups."""

from __future__ import annotations

import json
import re
import shutil
import sqlite3
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from .config import Paths

SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    folder TEXT,
    created REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS chats (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    project_id TEXT,
    workdir TEXT NOT NULL,
    mode TEXT NOT NULL,
    summary TEXT NOT NULL DEFAULT '',
    context_start INTEGER NOT NULL DEFAULT 0,
    todos TEXT NOT NULL DEFAULT '[]',
    created REAL NOT NULL,
    updated REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS model_calls (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    chat_id TEXT NOT NULL,
    model TEXT NOT NULL DEFAULT '',
    effort TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL DEFAULT 'call',
    subagent INTEGER NOT NULL DEFAULT 0,
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    reasoning_tokens INTEGER NOT NULL DEFAULT 0,
    ttft REAL,
    tokens_per_sec REAL,
    duration REAL,
    note TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS model_calls_ts ON model_calls (ts);
CREATE TABLE IF NOT EXISTS messages (
    chat_id TEXT NOT NULL,
    idx INTEGER NOT NULL,
    data TEXT NOT NULL,
    PRIMARY KEY (chat_id, idx)
);
"""


def searchable_text(message: dict[str, Any]) -> str:
    """What chat search should find in a message: what the person and the model said.
    Tool output, Isle's internal notes and UI-only entries are left out, as they are noisy."""
    if message.get("role") not in ("user", "assistant") or message.get("internal") or message.get("ui_only"):
        return ""
    content = message.get("content")
    if isinstance(content, list):
        content = "\n".join(
            str(c.get("text", "")) for c in content if isinstance(c, dict) and c.get("type") == "text"
        )
    return content.strip() if isinstance(content, str) else ""


@dataclass
class Chat:
    id: str
    title: str
    project_id: str | None
    workdir: str
    mode: str
    summary: str = ""
    context_start: int = 0
    todos: list[dict[str, Any]] = field(default_factory=list)
    created: float = 0.0
    updated: float = 0.0
    model: str = ""  # "" = the default model
    context: int = 0  # 0 = the model's default context window
    effort: str = ""  # "" = the default effort
    ctx_used: int = 0  # last known context use, for the sidebar meters
    ctx_window: int = 0
    self_slug: str = ""  # set for 'Improve Isle' chats: the self-update branch they work on

    def to_dict(self) -> dict[str, Any]:
        return self.__dict__.copy()


class Store:
    def __init__(self, paths: Paths) -> None:
        self.paths = paths
        paths.ensure()
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(paths.db, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self._migrate()
        self.fts = self._setup_search()
        self.conn.commit()

    def _migrate(self) -> None:
        """Add columns that newer versions need, keeping every existing chat."""
        calls = {r["name"] for r in self.conn.execute("PRAGMA table_info(model_calls)").fetchall()}
        if "note" not in calls:
            self.conn.execute("ALTER TABLE model_calls ADD COLUMN note TEXT NOT NULL DEFAULT ''")
        have = {r["name"] for r in self.conn.execute("PRAGMA table_info(chats)").fetchall()}
        for col, ddl in (
            ("model", "TEXT NOT NULL DEFAULT ''"),
            ("context", "INTEGER NOT NULL DEFAULT 0"),
            ("effort", "TEXT NOT NULL DEFAULT ''"),
            ("ctx_used", "INTEGER NOT NULL DEFAULT 0"),
            ("ctx_window", "INTEGER NOT NULL DEFAULT 0"),
            ("self_slug", "TEXT NOT NULL DEFAULT ''"),
        ):
            if col not in have:
                self.conn.execute(f"ALTER TABLE chats ADD COLUMN {col} {ddl}")

    def _setup_search(self) -> bool:
        """A full-text index over what people and the model said in every chat, so the agent
        can look up earlier chats. Built once from the existing messages, then kept up to date
        as messages are added. Falls back to a plain scan if SQLite has no FTS5."""
        try:
            fresh = not self.conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='message_fts'"
            ).fetchone()
            self.conn.execute(
                "CREATE VIRTUAL TABLE IF NOT EXISTS message_fts USING fts5("
                "text, chat_id UNINDEXED, idx UNINDEXED, role UNINDEXED, "
                "tokenize='porter unicode61 remove_diacritics 2')"
            )
        except sqlite3.OperationalError:
            return False
        if fresh:
            rows = self.conn.execute("SELECT chat_id, idx, data FROM messages").fetchall()
            for r in rows:
                self._index(r["chat_id"], r["idx"], json.loads(r["data"]))
        return True

    def _index(self, cid: str, idx: int, message: dict[str, Any]) -> None:
        text = searchable_text(message)
        if text:
            self.conn.execute(
                "INSERT INTO message_fts (text, chat_id, idx, role) VALUES (?,?,?,?)",
                (text, cid, idx, message.get("role", "")),
            )

    def search_messages(
        self,
        query: str,
        limit: int = 8,
        exclude_chat: str | None = None,
        project_id: str | None = None,
    ) -> list[dict[str, Any]]:
        """Messages from past chats that match ``query``, best match first. Every word must
        match; if nothing does, any word may. Each hit carries the chat's title and date."""
        words = re.findall(r"\w+", query.lower())
        if not words:
            return []
        where, args = "", []
        if exclude_chat:
            where += " AND f.chat_id != ?"
            args.append(exclude_chat)
        if project_id:
            where += " AND c.project_id = ?"
            args.append(project_id)
        with self._lock:
            if self.fts:
                for joiner in (" AND ", " OR "):
                    match = joiner.join(f'"{w}"' for w in words)
                    rows = self.conn.execute(
                        "SELECT f.chat_id, f.idx, f.role, c.title, c.updated, "
                        "snippet(message_fts, 0, '[', ']', ' … ', 24) AS snippet "
                        "FROM message_fts f JOIN chats c ON c.id = f.chat_id "
                        f"WHERE message_fts MATCH ?{where} ORDER BY bm25(message_fts) LIMIT ?",
                        (match, *args, limit),
                    ).fetchall()
                    if rows or len(words) == 1:
                        break
            else:
                like = " AND ".join("lower(m.data) LIKE ?" for _ in words)
                rows = self.conn.execute(
                    "SELECT m.chat_id AS chat_id, m.idx AS idx, '' AS role, c.title, c.updated, "
                    "substr(m.data, 1, 240) AS snippet FROM messages m JOIN chats c ON c.id = m.chat_id "
                    f"WHERE {like}{where.replace('f.', 'm.')} ORDER BY c.updated DESC LIMIT ?",
                    (*[f"%{w}%" for w in words], *args, limit),
                ).fetchall()
        return [dict(r) for r in rows]

    # ---- projects -------------------------------------------------------
    def create_project(self, name: str, folder: str | None = None) -> dict[str, Any]:
        pid = uuid.uuid4().hex[:12]
        with self._lock:
            self.conn.execute("INSERT INTO projects VALUES (?,?,?,?)", (pid, name, folder, time.time()))
            self.conn.commit()
        return {"id": pid, "name": name, "folder": folder}

    def list_projects(self) -> list[dict[str, Any]]:
        rows = self.conn.execute("SELECT * FROM projects ORDER BY created").fetchall()
        return [dict(r) for r in rows]

    def get_project(self, pid: str) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT * FROM projects WHERE id=?", (pid,)).fetchone()
        return dict(row) if row else None

    def delete_project(self, pid: str) -> None:
        with self._lock:
            self.conn.execute("DELETE FROM projects WHERE id=?", (pid,))
            self.conn.execute("UPDATE chats SET project_id=NULL WHERE project_id=?", (pid,))
            self.conn.commit()

    # ---- chats ----------------------------------------------------------
    def create_chat(
        self,
        title: str = "New chat",
        project_id: str | None = None,
        workdir: str | None = None,
        mode: str = "ask",
    ) -> Chat:
        cid = uuid.uuid4().hex[:12]
        if not workdir:
            project = self.get_project(project_id) if project_id else None
            if project and project.get("folder"):
                workdir = project["folder"]
            else:
                wd = self.paths.workspaces / cid
                wd.mkdir(parents=True, exist_ok=True)
                workdir = str(wd)
        now = time.time()
        chat = Chat(cid, title, project_id, str(workdir), mode, created=now, updated=now)
        with self._lock:
            self.conn.execute(
                "INSERT INTO chats (id,title,project_id,workdir,mode,created,updated) VALUES (?,?,?,?,?,?,?)",
                (cid, title, project_id, chat.workdir, mode, now, now),
            )
            self.conn.commit()
        return chat

    def _row_to_chat(self, row: sqlite3.Row) -> Chat:
        d = dict(row)
        d["todos"] = json.loads(d.get("todos") or "[]")
        return Chat(**d)

    def get_chat(self, cid: str) -> Chat | None:
        row = self.conn.execute("SELECT * FROM chats WHERE id=?", (cid,)).fetchone()
        return self._row_to_chat(row) if row else None

    def list_chats(self) -> list[Chat]:
        rows = self.conn.execute("SELECT * FROM chats ORDER BY updated DESC").fetchall()
        return [self._row_to_chat(r) for r in rows]

    def update_chat(self, cid: str, **fields: Any) -> None:
        allowed = {
            "title",
            "project_id",
            "workdir",
            "mode",
            "summary",
            "context_start",
            "todos",
            "model",
            "context",
            "effort",
            "ctx_used",
            "ctx_window",
            "self_slug",
        }
        sets, vals = [], []
        for k, v in fields.items():
            if k not in allowed:
                raise ValueError(f"cannot update {k}")
            sets.append(f"{k}=?")
            vals.append(json.dumps(v) if k == "todos" else v)
        if not set(fields) <= {"ctx_used", "ctx_window"}:  # meter updates don't reorder the chat list
            sets.append("updated=?")
            vals.append(time.time())
        with self._lock:
            self.conn.execute(f"UPDATE chats SET {','.join(sets)} WHERE id=?", (*vals, cid))
            self.conn.commit()

    def delete_chat(self, cid: str) -> None:
        with self._lock:
            self.conn.execute("DELETE FROM chats WHERE id=?", (cid,))
            self.conn.execute("DELETE FROM messages WHERE chat_id=?", (cid,))
            if self.fts:
                self.conn.execute("DELETE FROM message_fts WHERE chat_id=?", (cid,))
            self.conn.commit()

    # ---- token statistics ------------------------------------------------
    def record_call(self, chat_id: str, ev: dict[str, Any], kind: str = "call") -> None:
        with self._lock:
            self.conn.execute(
                "INSERT INTO model_calls (ts,chat_id,model,effort,kind,subagent,prompt_tokens,"
                "completion_tokens,reasoning_tokens,ttft,tokens_per_sec,duration,note) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    ev.get("ts") or time.time(),
                    chat_id,
                    str(ev.get("model") or ""),
                    str(ev.get("effort") or ""),
                    kind,
                    int(bool(ev.get("subagent"))),
                    int(ev.get("prompt_tokens") or 0),
                    int(ev.get("completion_tokens") or 0),
                    int(ev.get("reasoning_tokens") or 0),
                    ev.get("ttft"),
                    ev.get("tokens_per_sec"),
                    ev.get("duration"),
                    str(ev.get("note") or ""),
                ),
            )
            self.conn.commit()

    def stats(self, days: int = 30) -> dict[str, Any]:
        """Totals by day, chat, model and effort, for the statistics page."""
        since = time.time() - days * 86400
        q = self.conn.execute
        tok = (
            "SUM(prompt_tokens) AS prompt, SUM(completion_tokens) AS completion, "
            "SUM(reasoning_tokens) AS reasoning"
        )
        perf = "AVG(ttft) AS ttft, AVG(tokens_per_sec) AS tps, SUM(duration) AS seconds"
        calls = "SUM(kind='call') AS calls, SUM(kind='compaction') AS compactions"
        where = "WHERE ts >= ?"

        def rows(sql: str) -> list[dict[str, Any]]:
            return [dict(r) for r in q(sql, (since,)).fetchall()]

        return {
            "days": days,
            "totals": dict(q(f"SELECT {calls}, {tok}, {perf} FROM model_calls {where}", (since,)).fetchone()),
            "by_day": rows(
                f"SELECT date(ts,'unixepoch','localtime') AS day, {calls}, {tok} FROM model_calls {where} "
                "GROUP BY day ORDER BY day"
            ),
            "by_model": rows(
                f"SELECT model, {calls}, SUM(kind='route') AS routed, {tok}, {perf} FROM model_calls {where} "
                "GROUP BY model"
            ),
            "routes": rows(
                f"SELECT model, note AS reason, COUNT(*) AS times FROM model_calls {where} AND kind='route' "
                "GROUP BY model, note ORDER BY times DESC LIMIT 50"
            ),
            "by_effort": rows(
                f"SELECT effort, {calls}, {tok}, {perf} FROM model_calls {where} AND kind='call' "
                "GROUP BY effort"
            ),
            "by_chat": rows(
                f"SELECT m.chat_id, COALESCE(c.title, '(deleted chat)') AS title, {calls}, {tok}, {perf} "
                f"FROM model_calls m LEFT JOIN chats c ON c.id = m.chat_id {where.replace('ts', 'm.ts')} "
                "GROUP BY m.chat_id ORDER BY MAX(m.ts) DESC LIMIT 200"
            ),
        }

    # ---- messages -------------------------------------------------------
    def messages(self, cid: str) -> list[dict[str, Any]]:
        rows = self.conn.execute("SELECT data FROM messages WHERE chat_id=? ORDER BY idx", (cid,)).fetchall()
        return [json.loads(r["data"]) for r in rows]

    def append_message(self, cid: str, message: dict[str, Any]) -> int:
        with self._lock:
            row = self.conn.execute(
                "SELECT COALESCE(MAX(idx), -1) + 1 AS n FROM messages WHERE chat_id=?", (cid,)
            ).fetchone()
            idx = int(row["n"])
            self.conn.execute("INSERT INTO messages VALUES (?,?,?)", (cid, idx, json.dumps(message)))
            if self.fts:
                self._index(cid, idx, message)
            self.conn.execute("UPDATE chats SET updated=? WHERE id=?", (time.time(), cid))
            self.conn.commit()
        return idx

    # ---- backups --------------------------------------------------------
    def backup(self, keep: int = 20) -> Path:
        """Copy the database, memory and skills into a dated folder; keep the newest ``keep``."""
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        dest = self.paths.backups / stamp
        n = 1
        while dest.exists():
            dest = self.paths.backups / f"{stamp}-{n}"
            n += 1
        dest.mkdir(parents=True)
        with self._lock:
            target = sqlite3.connect(dest / "chats.db")
            self.conn.backup(target)
            target.close()
        for name in ("memory", "skills"):
            src = self.paths.home / name
            if src.exists():
                shutil.copytree(src, dest / name)
        if self.paths.config.exists():
            shutil.copy2(self.paths.config, dest / "config.json")
        backups = sorted(p for p in self.paths.backups.iterdir() if p.is_dir())
        for old in backups[: max(0, len(backups) - keep)]:
            shutil.rmtree(old, ignore_errors=True)
        return dest


class Memory:
    """Plain Markdown memory: one global file plus one file per project."""

    def __init__(self, paths: Paths) -> None:
        self.dir = paths.memory
        self.dir.mkdir(parents=True, exist_ok=True)

    def _file(self, project_id: str | None) -> Path:
        return self.dir / (f"project-{project_id}.md" if project_id else "global.md")

    def read(self, project_id: str | None = None) -> str:
        f = self._file(project_id)
        return f.read_text() if f.exists() else ""

    def write(self, text: str, project_id: str | None = None) -> None:
        f = self._file(project_id)
        tmp = f.with_suffix(".tmp")
        tmp.write_text(text)
        tmp.replace(f)

    def append(self, note: str, project_id: str | None = None) -> None:
        current = self.read(project_id).rstrip()
        stamp = datetime.now().strftime("%Y-%m-%d")
        line = f"- ({stamp}) {note.strip()}"
        self.write((current + "\n" if current else "") + line + "\n", project_id)

    def combined(self, project_id: str | None) -> str:
        parts = []
        g = self.read(None).strip()
        if g:
            parts.append("## Global memory\n" + g)
        if project_id:
            p = self.read(project_id).strip()
            if p:
                parts.append("## Project memory\n" + p)
        return "\n\n".join(parts)
