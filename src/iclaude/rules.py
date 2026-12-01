"""Rules: instructions that are always in the system prompt.

- Global rules: ``<data>/rules/global.md``
- Project rules: ``<data>/rules/project-<id>.md``
- From the chat's working folder, like Claude Code: ``CLAUDE.md``, ``AGENTS.md`` and
  ``.iclaude/rules.md`` (read automatically, each up to 12,000 characters).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

FOLDER_FILES = ("CLAUDE.md", "AGENTS.md", ".iclaude/rules.md")
MAX_CHARS = 12_000


class Rules:
    def __init__(self, folder: Path) -> None:
        self.folder = folder

    def _file(self, project_id: str | None) -> Path:
        return self.folder / (f"project-{project_id}.md" if project_id else "global.md")

    def read(self, project_id: str | None = None) -> str:
        f = self._file(project_id)
        return f.read_text() if f.exists() else ""

    def write(self, text: str, project_id: str | None = None) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        f = self._file(project_id)
        tmp = f.with_suffix(".tmp")
        tmp.write_text(text)
        tmp.replace(f)

    def active(self, project_id: str | None, workdir: str | Path | None) -> list[dict[str, Any]]:
        """Every rule source that applies to a chat, in order."""
        out: list[dict[str, Any]] = []
        g = self.read(None).strip()
        if g:
            out.append({"source": "global", "label": "Global rules", "text": g})
        if project_id:
            p = self.read(project_id).strip()
            if p:
                out.append({"source": "project", "label": "Project rules", "text": p})
        if workdir:
            base = Path(workdir)
            for name in FOLDER_FILES:
                f = base / name
                try:
                    if f.is_file():
                        text = f.read_text(errors="replace").strip()
                        if text:
                            cut = len(text) > MAX_CHARS
                            out.append(
                                {
                                    "source": "folder",
                                    "label": name,
                                    "path": str(f),
                                    "text": text[:MAX_CHARS] + ("\n[... cut]" if cut else ""),
                                }
                            )
                except OSError:
                    continue
        return out

    @staticmethod
    def prompt_section(active: list[dict[str, Any]]) -> str:
        if not active:
            return ""
        parts = ["## Rules (always follow these)"]
        for r in active:
            parts.append(f"### {r['label']}\n{r['text']}")
        return "\n\n".join(parts)
