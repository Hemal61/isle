"""Skills: reusable instruction files the agent loads when they fit.

A skill is a Markdown file in the skills folder, either ``name.md`` or
``name/SKILL.md``, starting with a small header:

    ---
    name: python-tests
    description: Use when writing or fixing pytest tests.
    ---
    (instructions…)

Only the name and description go in the system prompt; the agent calls
``load_skill`` to read the rest when a task matches.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path


@dataclass
class Skill:
    name: str
    description: str
    body: str
    path: Path


def parse_skill(path: Path) -> Skill | None:
    text = path.read_text()
    m = re.match(r"^---\s*\n(.*?)\n---\s*\n(.*)$", text, re.S)
    meta: dict[str, str] = {}
    body = text
    if m:
        for line in m.group(1).splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                meta[k.strip().lower()] = v.strip().strip("\"'")
        body = m.group(2)
    name = meta.get("name") or (path.parent.name if path.name == "SKILL.md" else path.stem)
    first_line = body.strip().splitlines()[0][:200] if body.strip() else ""
    desc = meta.get("description") or first_line
    return Skill(name=name, description=desc, body=body.strip(), path=path)


class SkillLibrary:
    def __init__(self, *dirs: Path) -> None:
        self.dirs = [d for d in dirs if d]

    def list(self) -> list[Skill]:
        found: dict[str, Skill] = {}
        for d in self.dirs:
            if not d.exists():
                continue
            for p in sorted([*d.glob("*.md"), *d.glob("*/SKILL.md")]):
                s = parse_skill(p)
                if s and s.name not in found:
                    found[s.name] = s
        return list(found.values())

    def get(self, name: str) -> Skill | None:
        for s in self.list():
            if s.name == name or s.name.lower() == name.lower():
                return s
        return None

    def prompt_section(self) -> str:
        skills = self.list()
        if not skills:
            return ""
        lines = [f"- {s.name}: {s.description}" for s in skills]
        return (
            "## Skills\nWhen a task matches one of these, call load_skill with its name first "
            "and follow it.\n" + "\n".join(lines)
        )
