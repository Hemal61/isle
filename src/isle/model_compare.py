"""'Comparable to' lines for the model picker (filled in with verified numbers only)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

CATALOG_FILE = Path(__file__).resolve().parents[2] / "assets" / "catalog" / "model_comparisons.json"


def _load() -> dict[str, Any]:
    try:
        return json.loads(CATALOG_FILE.read_text())
    except (OSError, json.JSONDecodeError):
        return {}


def comparison(model_id: str) -> dict[str, Any] | None:
    entry = _load().get("models", {}).get(model_id)
    return entry if isinstance(entry, dict) else None
