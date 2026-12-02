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

import builtins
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


STOP = {
    "the",
    "a",
    "an",
    "and",
    "or",
    "to",
    "of",
    "in",
    "on",
    "for",
    "with",
    "use",
    "when",
    "it",
    "is",
    "be",
    "this",
    "that",
    "my",
    "me",
    "i",
    "you",
    "your",
    "can",
    "please",
    "how",
    "what",
    "do",
    "make",
    "from",
    "into",
    "about",
    "any",
    "are",
    "as",
    "at",
    "by",
    "if",
    "so",
    "up",
    "out",
    "new",
    "get",
    "set",
    "help",
    "want",
    "need",
    "some",
}


def keywords(text: str) -> set[str]:
    words = re.findall(r"[a-z][a-z0-9+#.-]{1,}", text.lower())
    out = set()
    for w in words:
        w = w.strip(".-")
        if len(w) > 2 and w not in STOP:
            out.add(w[:-1] if w.endswith("s") and len(w) > 4 else w)
    return out


class SkillLibrary:
    def __init__(self, *dirs: Path, disabled: set[str] | None = None) -> None:
        self.dirs = [d for d in dirs if d]
        self.disabled: set[str] = set(disabled or ())

    def all(self) -> list[Skill]:
        """Every skill, enabled or not. Earlier folders win (your own skills override bundled ones)."""
        found: dict[str, Skill] = {}
        for d in self.dirs:
            if not d.exists():
                continue
            for p in sorted([*d.glob("*.md"), *d.glob("*/SKILL.md")]):
                s = parse_skill(p)
                if s and s.name not in found:
                    found[s.name] = s
        return list(found.values())

    def list(self) -> list[Skill]:
        return [s for s in self.all() if s.name not in self.disabled]

    def get(self, name: str) -> Skill | None:
        for s in self.list():
            if s.name == name or s.name.lower() == name.lower():
                return s
        return None

    def suggest(self, text: str, limit: int = 2) -> builtins.list[str]:
        """Skills whose name or description share words with the request (best first)."""
        want = keywords(text)
        if not want:
            return []
        scored = []
        for s in self.list():
            have = keywords(s.name.replace("-", " ") + " " + s.description)
            name_hit = bool(keywords(s.name.replace("-", " ")) & want)
            score = len(want & have) + (2 if name_hit else 0)
            if score >= 2:
                scored.append((score, s.name))
        return [n for _, n in sorted(scored, reverse=True)[:limit]]

    def prompt_section(self, request: str = "") -> str:
        skills = self.list()
        if not skills:
            return ""
        lines = [f"- {s.name}: {s.description}" for s in skills]
        text = (
            "## Skills\nWhen a task matches one of these, call load_skill with its name first "
            "and follow it.\n" + "\n".join(lines)
        )
        hits = self.suggest(request) if request else []
        if hits:
            text += "\n\nLikely useful for this request: " + ", ".join(hits) + " (load it before you start)."
        return text


# ------------------------------------------------------------------ managing skills
NAME_OK = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
MAX_IMPORT_BYTES = 10 * 1024 * 1024


def skill_text(name: str, description: str, body: str) -> str:
    desc = description.replace("\n", " ").strip()
    return f"---\nname: {name}\ndescription: {desc}\n---\n\n{body.strip()}\n"


def write_user_skill(user_dir: Path, name: str, text: str) -> Path:
    if not NAME_OK.match(name):
        raise ValueError(
            "Skill names use lowercase letters, numbers and dashes (for example 'python-tests')."
        )
    folder = user_dir / name
    folder.mkdir(parents=True, exist_ok=True)
    f = folder / "SKILL.md"
    tmp = f.with_suffix(".tmp")
    tmp.write_text(text)
    tmp.replace(f)
    return f


def scan_importable(*roots: Path) -> list[dict[str, str]]:
    """Claude-style skills (``<name>/SKILL.md`` or ``<name>.md``) under the given folders."""
    out = []
    seen: set[str] = set()
    for root in roots:
        if not root.is_dir():
            continue
        for p in sorted([*root.glob("*/SKILL.md"), *root.glob("*.md")]):
            if p.is_symlink():
                continue
            try:
                s = parse_skill(p)
            except (OSError, UnicodeDecodeError):
                continue
            if s is None or s.name in seen:
                continue
            seen.add(s.name)
            out.append(
                {"id": str(p), "name": s.name, "description": s.description[:300], "source": str(p.parent)}
            )
    return out


def import_skill(user_dir: Path, path: Path) -> str:
    """Copy one skill (its whole folder for SKILL.md skills, skipping links and huge files)."""
    import shutil

    s = parse_skill(path)
    if s is None:
        raise ValueError(f"Not a skill: {path}")
    name = re.sub(r"[^a-z0-9-]+", "-", s.name.lower()).strip("-")[:64] or "skill"
    dest = user_dir / name
    if dest.exists():
        raise FileExistsError(name)
    if path.name == "SKILL.md":
        total = 0
        for f in path.parent.rglob("*"):
            if f.is_symlink():
                continue
            if f.is_file():
                total += f.stat().st_size
        if total > MAX_IMPORT_BYTES:
            raise ValueError(f"{name} is bigger than 10 MB; not imported.")
        shutil.copytree(
            path.parent, dest, symlinks=False, ignore=shutil.ignore_patterns(".git", "__pycache__")
        )
    else:
        write_user_skill(user_dir, name, path.read_text())
    return name
