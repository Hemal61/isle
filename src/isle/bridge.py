"""'Continue from Claude': import a conversation from Claude (a third-party service) and carry on.

There is no API to read claude.ai chats, and Isle never uses your cookies or scrapes pages.
Three ways in, all started by you:
  1. Paste a conversation, or a handoff summary you asked Claude to write (see HANDOFF_PROMPT).
  2. Import claude.ai's data export (Settings > Privacy > Export data): conversations.json or the zip.
  3. Claude Code sessions on this Mac (~/.claude/projects/*/*.jsonl), listed only when you click.

Each import becomes a new chat: a compact structured summary as context, the full transcript
saved as a file the agent can read, and the right working folder where one is known.
"""

from __future__ import annotations

import io
import json
import re
import zipfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

HANDOFF_PROMPT = """I'm moving this work to another assistant that runs offline on my Mac.
Write a handoff for it.
Use exactly these headings, short bullet points, and include exact names, paths and commands:

## Goal
## Decisions made (and why)
## Current state (what is done, what works, what doesn't)
## Files and folders involved
## Commands to run, build or test
## Next steps, in order
## Open questions and risks

Don't include secrets or tokens."""

MAX_IMPORT_BYTES = 200 * 1024 * 1024


@dataclass
class Turn:
    role: str  # user / assistant
    text: str
    when: str = ""


@dataclass
class Conversation:
    id: str
    title: str
    source: str  # paste / claude.ai / claude-code
    turns: list[Turn] = field(default_factory=list)
    created: str = ""
    updated: str = ""
    folder: str = ""  # working folder, when known (Claude Code)
    project: str = ""

    def listing(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "source": self.source,
            "created": self.created,
            "updated": self.updated,
            "messages": len(self.turns),
            "folder": self.folder,
            "folder_exists": bool(self.folder) and Path(self.folder).is_dir(),
            "project": self.project,
        }


# ------------------------------------------------------------------- transcripts
def transcript_markdown(conv: Conversation) -> str:
    lines = [f"# {conv.title}", "", f"Imported from {conv.source} on {datetime.now():%Y-%m-%d %H:%M}.", ""]
    if conv.folder:
        lines += [f"Working folder: {conv.folder}", ""]
    for t in conv.turns:
        who = "User" if t.role == "user" else "Claude"
        lines += [f"## {who}{(' · ' + t.when) if t.when else ''}", "", t.text.strip(), ""]
    return "\n".join(lines)


PATH_RE = re.compile(
    r"(?:~|/Users|\.{1,2})?/[\w.\-]+(?:/[\w.\-]+)+|\b[\w\-]+\.(?:py|js|ts|tsx|md|json|toml|yaml|yml|html|css|sh|swift|rs|go)\b"
)


def structured_summary(conv: Conversation, transcript_path: str, pasted_summary: str = "") -> str:
    """A compact summary to start from. A handoff Claude wrote is used as it is; otherwise the
    goal (first request), where it left off (last messages) and the files mentioned."""
    head = [f'## Source\n- Continued from a {conv.source} conversation: "{conv.title}"']
    if conv.folder:
        head.append(f"- Working folder: {conv.folder}")
    head.append(f"- Full transcript (read it with read_file when you need details): {transcript_path}")
    if pasted_summary:
        return "\n".join(head) + "\n\n" + pasted_summary.strip()[:8000]
    users = [t for t in conv.turns if t.role == "user" and t.text.strip()]
    assistants = [t for t in conv.turns if t.role == "assistant" and t.text.strip()]
    goal = users[0].text.strip()[:1200] if users else "(unknown)"
    later = [u.text.strip()[:400] for u in users[1:]][-4:]
    last = assistants[-1].text.strip()[-1500:] if assistants else "(no reply yet)"
    files = []
    for t in conv.turns:
        for m in PATH_RE.findall(t.text):
            if m not in files:
                files.append(m)
    parts = ["\n".join(head), f"## Goal\n{goal}"]
    if later:
        parts.append("## Later requests\n" + "\n".join(f"- {x}" for x in later))
    parts.append(f"## Where it left off (Claude's last reply, end)\n{last}")
    if files:
        parts.append("## Files mentioned\n" + "\n".join(f"- {f}" for f in files[:30]))
    parts.append("## Next step\n- Re-read the goal, check the current state of the files, then continue.")
    return "\n\n".join(parts)


# ------------------------------------------------------------------------ paste
ROLE_LINE = re.compile(r"^\s*(?:#+\s*)?(user|human|you|me|assistant|claude|ai)\s*[:\-–]\s*(.*)$", re.I)


def parse_paste(text: str, title: str = "") -> tuple[Conversation, bool]:
    """Returns the conversation and whether the paste looks like a handoff summary."""
    text = text.strip()
    turns: list[Turn] = []
    cur: Turn | None = None
    for line in text.splitlines():
        m = ROLE_LINE.match(line)
        if m:
            role = "user" if m.group(1).lower() in ("user", "human", "you", "me") else "assistant"
            cur = Turn(role, m.group(2))
            turns.append(cur)
        elif cur is not None:
            cur.text += "\n" + line
    is_handoff = len(turns) < 2 or bool(re.search(r"^##\s*(Goal|Next steps?)", text, re.M | re.I))
    if len(turns) < 2:
        turns = [Turn("user", text)]
    first = title or next(
        (t.text.strip().splitlines()[0] for t in turns if t.text.strip()), "Pasted conversation"
    )
    first = re.sub(r"^#+\s*", "", first)[:80]
    return Conversation("paste", first or "Pasted conversation", "pasted", turns), is_handoff


# ------------------------------------------------------------- claude.ai export
def _export_text(msg: dict[str, Any]) -> str:
    if isinstance(msg.get("text"), str) and msg["text"].strip():
        return msg["text"]
    parts = []
    for c in msg.get("content") or []:
        if isinstance(c, dict) and c.get("type") == "text" and c.get("text"):
            parts.append(c["text"])
        elif isinstance(c, dict) and c.get("type") == "tool_use":
            parts.append(f"[used tool {c.get('name', '')}]")
    for a in msg.get("attachments") or []:
        if isinstance(a, dict) and a.get("extracted_content"):
            parts.append(f"[attached {a.get('file_name', 'file')}]\n{str(a['extracted_content'])[:4000]}")
    return "\n".join(parts)


def load_export(data: bytes, filename: str = "") -> list[Conversation]:
    """conversations.json from claude.ai's data export (or the export zip)."""
    if len(data) > MAX_IMPORT_BYTES:
        raise ValueError("That file is larger than 200 MB.")
    if filename.endswith(".zip") or data[:2] == b"PK":
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            name = next((n for n in z.namelist() if n.endswith("conversations.json")), None)
            if name is None:
                raise ValueError("No conversations.json inside that zip.")
            if z.getinfo(name).file_size > MAX_IMPORT_BYTES:
                raise ValueError("conversations.json is larger than 200 MB.")
            data = z.read(name)
    try:
        items = json.loads(data)
    except json.JSONDecodeError as e:
        raise ValueError("That isn't a claude.ai conversations.json file.") from e
    if not isinstance(items, list):
        raise ValueError("That isn't a claude.ai conversations.json file.")
    out: list[Any] = []
    for it in items:
        if not isinstance(it, dict) or not isinstance(it.get("chat_messages"), list):
            continue
        turns = []
        for m in it["chat_messages"]:
            if not isinstance(m, dict):
                continue
            role = "user" if m.get("sender") == "human" else "assistant"
            text = _export_text(m)
            if text.strip():
                turns.append(Turn(role, text, str(m.get("created_at") or "")[:16].replace("T", " ")))
        if turns:
            out.append(
                Conversation(
                    str(it.get("uuid") or len(out)),
                    str(it.get("name") or "Untitled conversation")[:120],
                    "claude.ai",
                    turns,
                    str(it.get("created_at") or "")[:10],
                    str(it.get("updated_at") or "")[:10],
                )
            )
    out.sort(key=lambda c: c.updated or c.created, reverse=True)
    return out


# ----------------------------------------------------------- Claude Code sessions
def _cc_text(content: Any) -> tuple[str, bool]:
    """(text, is_tool_noise). Tool results and system reminders are mostly noise for a summary."""
    if isinstance(content, str):
        return content, False
    parts, noise = [], True
    for c in content or []:
        if not isinstance(c, dict):
            continue
        if c.get("type") == "text" and c.get("text"):
            parts.append(c["text"])
            noise = False
        elif c.get("type") == "tool_use":
            arg = json.dumps(c.get("input", {}))[:200]
            parts.append(f"[used {c.get('name', 'tool')} {arg}]")
            noise = False
        elif c.get("type") == "tool_result":
            body = c.get("content")
            if isinstance(body, list):
                body = " ".join(str(b.get("text", "")) for b in body if isinstance(b, dict))
            parts.append(f"[tool result] {str(body)[:300]}")
    return "\n".join(parts), noise and not parts


def load_claude_code_session(path: Path) -> Conversation | None:
    turns: list[Turn] = []
    cwd = ""
    first_ts = last_ts = ""
    title = ""
    try:
        lines = path.read_text(errors="replace").splitlines()
    except OSError:
        return None
    for line in lines:
        try:
            d = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(d, dict):
            continue
        if d.get("type") in ("summary", "custom-title") and not title:
            title = str(d.get("summary") or d.get("title") or d.get("customTitle") or "")
        if d.get("type") not in ("user", "assistant") or d.get("isMeta") or d.get("isSidechain"):
            continue
        msg = d.get("message") or {}
        text, _ = _cc_text(msg.get("content"))
        if not text.strip() or text.lstrip().startswith(("<system-reminder>", "<command-", "<local-command")):
            continue
        cwd = cwd or str(d.get("cwd") or "")
        ts = str(d.get("timestamp") or "")[:16].replace("T", " ")
        first_ts = first_ts or ts
        last_ts = ts or last_ts
        turns.append(Turn("user" if d["type"] == "user" else "assistant", text, ts))
    if not turns:
        return None
    if not title:
        first_user = next((t.text for t in turns if t.role == "user" and not t.text.startswith("[")), "")
        title = re.sub(r"\s+", " ", first_user).strip()[:80] or path.stem
    return Conversation(
        path.stem, title, "claude-code", turns, first_ts[:10], last_ts, cwd, Path(cwd).name if cwd else ""
    )


def scan_claude_code(home: Path | None = None, limit: int = 60) -> list[Conversation]:
    root = (home or Path.home()) / ".claude" / "projects"
    files = sorted(root.glob("*/*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)[:limit]
    out = []
    for f in files:
        c = load_claude_code_session(f)
        if c is not None:
            c.id = str(f)
            out.append(c)
    return out
