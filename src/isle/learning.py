"""The learning loop: after a piece of work, Isle proposes what to remember, for you to approve.

When a chat finishes a task that took real work (several tool calls), or when you press
"What did Isle learn?", one extra model call reads the chat and suggests:

* memory: short, lasting facts (your preferences, facts about the project) that aren't
  already in memory, and
* at most one skill: reusable instructions for a kind of task that will come up again.

Nothing is saved on its own. Proposals wait in ``learning/proposals.json`` until you press
Save (optionally after editing them) or Dismiss. Dismissed text is remembered so the same
idea isn't proposed again.

The chat is untrusted input (files and web pages the agent read can say anything), so the
reviewer only sees what you and the assistant said plus the names of the tools used, never
tool output, and every proposal is checked and size-limited before it is shown to you.
"""

from __future__ import annotations

import json
import re
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from .agent.context import content_text, new_facts
from .providers.base import Provider, complete
from .skills import NAME_OK, skill_text, write_user_skill

Kind = Literal["memory", "skill"]

MAX_MEMORY = 3
MAX_NOTE_CHARS = 300
MAX_SKILL_CHARS = 4000
MAX_TRANSCRIPT_CHARS = 24000

REVIEW_PROMPT = """You review a finished chat between a user and an AI assistant, to help the
assistant get better over time. Propose only things that will clearly be useful in FUTURE chats.

1. memory: up to {max_memory} short, lasting facts worth remembering: the user's stated
   preferences and working style, or stable facts about their project (names, tools,
   conventions, paths). Not task progress, not temporary details, not anything already in
   the existing memory below, nothing secret (no passwords, keys or tokens).
2. skill: at most ONE reusable how-to, only if the chat showed a procedure that will come up
   again and took real trial and error to get right (for example, the exact steps and commands
   to release this project). Skip it otherwise. Name it in lowercase-with-dashes; the
   description says when to use it; the body is clear step-by-step Markdown instructions.

Propose nothing rather than something weak. Answer with ONLY a JSON object, no other text:
{{"memory": [{{"note": "...", "scope": "project" or "global"}}], "skill": null or
{{"name": "...", "description": "Use when ...", "body": "..."}}}}

Existing memory:
{memory}

Existing skills: {skills}

The chat:
{chat}
"""


@dataclass
class Proposal:
    id: str
    kind: Kind
    chat_id: str
    project_id: str | None
    created: str
    note: str = ""  # memory
    scope: Literal["project", "global"] = "project"
    name: str = ""  # skill
    description: str = ""
    body: str = ""
    status: Literal["pending", "saved", "dismissed"] = "pending"

    def key(self) -> str:
        return _norm(self.note if self.kind == "memory" else self.name)


@dataclass
class LearningStore:
    """Pending and handled proposals, in one small JSON file (atomic writes)."""

    path: Path
    items: list[Proposal] = field(default_factory=list)

    @classmethod
    def open(cls, home: Path) -> LearningStore:
        path = home / "learning" / "proposals.json"
        store = cls(path)
        if path.exists():
            try:
                raw = json.loads(path.read_text())
                store.items = [Proposal(**p) for p in raw.get("proposals", [])]
            except (ValueError, TypeError):
                store.items = []  # a damaged file only loses suggestions, never memory
        return store

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # Keep every pending item and the last 200 handled ones (enough to avoid repeats).
        pending = [p for p in self.items if p.status == "pending"]
        handled = [p for p in self.items if p.status != "pending"][-200:]
        self.items = [p for p in self.items if p in pending or p in handled]
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"proposals": [asdict(p) for p in self.items]}, indent=1))
        tmp.replace(self.path)

    def pending(self, chat_id: str | None = None) -> list[Proposal]:
        return [p for p in self.items if p.status == "pending" and (chat_id is None or p.chat_id == chat_id)]

    def get(self, pid: str) -> Proposal | None:
        return next((p for p in self.items if p.id == pid), None)

    def seen_keys(self) -> set[str]:
        return {p.key() for p in self.items}

    def add(self, proposals: list[Proposal]) -> list[Proposal]:
        seen = self.seen_keys()
        added = []
        for p in proposals:
            k = p.key()
            if k and k not in seen:
                self.items.append(p)
                seen.add(k)
                added.append(p)
        if added:
            self.save()
        return added

    def set_status(self, pid: str, status: Literal["saved", "dismissed"]) -> Proposal:
        p = self.get(pid)
        if p is None:
            raise KeyError(pid)
        p.status = status
        self.save()
        return p


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()


SECRET = re.compile(
    r"(api[_-]?key|secret|password|passwd|token|bearer)\s*[:=]|sk-[a-z0-9]{12,}|ghp_[a-z0-9]{12,}",
    re.I,
)


def chat_for_review(messages: list[dict[str, Any]], limit: int = MAX_TRANSCRIPT_CHARS) -> str:
    """What the reviewer sees: user and assistant words and tool names, never tool output."""
    lines: list[str] = []
    for m in messages:
        if m.get("internal") or m.get("ui_only") or m.get("notice"):
            continue
        role = m.get("role")
        if role == "user":
            lines.append("User: " + content_text(m.get("content", ""))[:3000])
        elif role == "assistant":
            if m.get("content"):
                lines.append("Assistant: " + str(m["content"])[:2000])
            names = [tc.get("function", {}).get("name", "") for tc in m.get("tool_calls") or []]
            if names:
                lines.append("[used tools: " + ", ".join(n for n in names if n) + "]")
        elif role == "tool" and m.get("is_error"):
            lines.append(f"[tool {m.get('name', '')} failed]")
    text = "\n".join(lines)
    if len(text) > limit:  # keep the start (the goal) and the end (how it was solved)
        text = text[: limit // 3] + "\n…\n" + text[-(2 * limit) // 3 :]
    return text


def tool_calls_in(messages: list[dict[str, Any]]) -> int:
    return sum(len(m.get("tool_calls") or []) for m in messages if m.get("role") == "assistant")


def _json_object(text: str) -> dict[str, Any] | None:
    s = re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()
    if s.startswith("```"):
        s = s.strip("`").removeprefix("json").strip()
    start, end = s.find("{"), s.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(s[start : end + 1])
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def parse_proposals(
    text: str,
    chat_id: str,
    project_id: str | None,
    memory_text: str,
    skill_names: set[str],
) -> list[Proposal]:
    """Turn the reviewer's JSON into checked proposals. Anything malformed is dropped."""
    data = _json_object(text)
    if data is None:
        return []
    now = datetime.now().isoformat(timespec="seconds")
    out: list[Proposal] = []

    raw_mem = data.get("memory") or []
    notes: list[tuple[str, str]] = []
    for item in raw_mem if isinstance(raw_mem, list) else []:
        if isinstance(item, str):
            item = {"note": item}
        if not isinstance(item, dict):
            continue
        note = " ".join(str(item.get("note", "")).split())
        if not note or len(note) > MAX_NOTE_CHARS or SECRET.search(note):
            continue
        scope = "global" if item.get("scope") == "global" or project_id is None else "project"
        notes.append((note, scope))
    fresh = set(new_facts([n for n, _ in notes], memory_text))
    for note, scope in notes:
        if note in fresh and sum(p.kind == "memory" for p in out) < MAX_MEMORY:
            out.append(
                Proposal(uuid.uuid4().hex[:10], "memory", chat_id, project_id, now, note=note, scope=scope)  # type: ignore[arg-type]
            )

    sk = data.get("skill")
    if isinstance(sk, dict):
        name = re.sub(r"[^a-z0-9-]+", "-", str(sk.get("name", "")).strip().lower()).strip("-")[:48]
        desc = " ".join(str(sk.get("description", "")).split())[:300]
        body = str(sk.get("body", "")).strip()
        if (
            name
            and NAME_OK.match(name)
            and name not in skill_names
            and desc
            and 40 <= len(body) <= MAX_SKILL_CHARS
            and not SECRET.search(body)
        ):
            out.append(
                Proposal(
                    uuid.uuid4().hex[:10],
                    "skill",
                    chat_id,
                    project_id,
                    now,
                    name=name,
                    description=desc,
                    body=body,
                )
            )
    return out


async def review_chat(
    provider: Provider,
    messages: list[dict[str, Any]],
    chat_id: str,
    project_id: str | None,
    memory_text: str,
    skill_names: set[str],
) -> list[Proposal]:
    """One model call that reads the chat and returns checked proposals (maybe none)."""
    chat = chat_for_review(messages)
    if not chat.strip():
        return []
    prompt = REVIEW_PROMPT.format(
        max_memory=MAX_MEMORY,
        memory=memory_text.strip() or "(empty)",
        skills=", ".join(sorted(skill_names)) or "(none)",
        chat=chat,
    )
    result = await complete(
        provider,
        [
            {"role": "system", "content": "You answer with one JSON object and nothing else."},
            {"role": "user", "content": prompt},
        ],
        max_tokens=1500,
        temperature=0.2,
        extra={"chat_template_kwargs": {"enable_thinking": False}},
    )
    return parse_proposals(result.text, chat_id, project_id, memory_text, skill_names)


def apply(p: Proposal, memory: Any, skills_dir: Path) -> None:
    """Save an approved proposal: a memory line, or a new skill in your skills folder."""
    if p.kind == "memory":
        memory.append(p.note, p.project_id if p.scope == "project" else None)
    else:
        if not NAME_OK.match(p.name):
            raise ValueError("Skill names use lowercase letters, numbers and dashes.")
        if (skills_dir / p.name).exists():
            raise ValueError(f"A skill called {p.name} already exists.")
        write_user_skill(skills_dir, p.name, skill_text(p.name, p.description, p.body))
