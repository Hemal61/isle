"""Search across earlier chats: the index, the fallback, and the search_chats tool."""

from __future__ import annotations

import sqlite3

from isle.config import Paths
from isle.storage import Store
from isle.tools import BUILTIN_TOOLS, ToolContext

SEARCH = next(t for t in BUILTIN_TOOLS if t.name == "search_chats")


def _fill(store: Store) -> tuple[str, str, str]:
    a = store.create_chat("Pick a database")
    store.append_message(
        a.id, {"role": "user", "content": "Should we use Postgres or SQLite for the tracker?"}
    )
    store.append_message(a.id, {"role": "assistant", "content": "SQLite: one file, no server, easy backups."})
    store.append_message(a.id, {"role": "tool", "content": "postgres binary not found", "tool_call_id": "x"})
    b = store.create_chat("Trip ideas")
    store.append_message(
        b.id, {"role": "user", "content": [{"type": "text", "text": "Plan a weekend in Lisbon"}]}
    )
    store.append_message(b.id, {"role": "user", "internal": True, "content": "[Isle] Lisbon nudge"})
    c = store.create_chat("Now")
    store.append_message(c.id, {"role": "user", "content": "What did we decide about the database?"})
    return a.id, b.id, c.id


def test_finds_what_people_and_the_model_said_but_not_tool_output(paths: Paths):
    store = Store(paths)
    a, _, _ = _fill(store)
    hits = store.search_messages("sqlite backups")
    assert hits and hits[0]["chat_id"] == a and hits[0]["title"] == "Pick a database"
    assert "[" in hits[0]["snippet"]  # matches are marked
    assert all(h["role"] in ("user", "assistant") for h in store.search_messages("postgres"))
    assert len(store.search_messages("lisbon")) == 1  # the internal note is not indexed
    assert store.search_messages("databases")  # stemming: database ~ databases


def test_falls_back_to_any_word_and_excludes_the_current_chat(paths: Paths):
    store = Store(paths)
    a, _, c = _fill(store)
    assert store.search_messages("sqlite zebra")[0]["chat_id"] == a  # no chat has both words
    assert all(h["chat_id"] != c for h in store.search_messages("database", exclude_chat=c))
    assert store.search_messages("   ") == []
    assert store.search_messages('"; DROP TABLE chats; --') == []  # quotes and SQL are harmless
    assert store.get_chat(a) is not None


def test_index_is_built_for_existing_chats_and_cleared_on_delete(paths: Paths):
    store = Store(paths)
    a, _, _ = _fill(store)
    store.conn.execute("DROP TABLE message_fts")  # as before this feature existed
    store.conn.commit()
    store.conn.close()
    again = Store(paths)
    assert again.search_messages("sqlite")[0]["chat_id"] == a
    again.delete_chat(a)
    assert again.search_messages("sqlite") == []


def test_works_without_fts5(paths: Paths, monkeypatch):
    store = Store(paths)
    a, _, _ = _fill(store)
    store.fts = False
    assert store.search_messages("sqlite backups")[0]["chat_id"] == a


def test_project_scope(paths: Paths):
    store = Store(paths)
    p = store.create_project("Work")
    w = store.create_chat("Work chat", project_id=p["id"])
    store.append_message(w.id, {"role": "user", "content": "quarterly roadmap draft"})
    other = store.create_chat("Home")
    store.append_message(other.id, {"role": "user", "content": "roadmap for the garden"})
    assert {h["chat_id"] for h in store.search_messages("roadmap")} == {w.id, other.id}
    assert [h["chat_id"] for h in store.search_messages("roadmap", project_id=p["id"])] == [w.id]


async def test_search_chats_tool(paths: Paths, tmp_path):
    store = Store(paths)
    _, _, c = _fill(store)
    ctx = ToolContext(workdir=tmp_path, chat_id=c, services={"store": store})
    out = await SEARCH.run({"query": "sqlite"}, ctx)
    assert not out.is_error and '"Pick a database"' in out.output and "Now" not in out.output
    none = await SEARCH.run({"query": "kangaroo"}, ctx)
    assert "No earlier chats" in none.output
    assert (await SEARCH.run({"query": "x"}, ToolContext(workdir=tmp_path))).is_error
    assert SEARCH.kind == "read"


def test_sqlite_has_fts5():
    con = sqlite3.connect(":memory:")
    con.execute("CREATE VIRTUAL TABLE t USING fts5(x)")
