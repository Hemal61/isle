"""The tool-call guard: checks every call against its JSON schema and repairs what it safely can.

Small local models often write almost-right calls: JSON inside code fences, Python
``True``/``None``, trailing commas, ``file_path`` instead of ``path``, ``"5"``
instead of ``5``. Fixing those here saves a whole round trip to the model. When a
call can't be repaired, the guard writes a short, specific error the model can act on.
"""

from __future__ import annotations

import ast
import difflib
import json
import re
from dataclasses import dataclass, field
from typing import Any

from ..tools.base import Tool

ALIASES = {
    "file_path": "path",
    "filepath": "path",
    "filename": "path",
    "file": "path",
    "dir": "path",
    "directory": "path",
    "folder": "path",
    "cmd": "command",
    "shell_command": "command",
    "script": "code",
    "source": "code",
    "python_code": "code",
    "contents": "content",
    "text": "content",
    "data": "content",
    "old": "old_string",
    "old_str": "old_string",
    "search": "old_string",
    "new": "new_string",
    "new_str": "new_string",
    "replace": "new_string",
    "replacement": "new_string",
    "query": "pattern",
    "regex": "pattern",
    "items": "todos",
    "tasks": "todos",
    "prompt": "task",
    "skill": "name",
    "fact": "note",
}


@dataclass
class GuardResult:
    ok: bool
    tool: Tool | None
    args: dict[str, Any]
    repairs: list[str] = field(default_factory=list)
    error: str | None = None


def _balanced_object(s: str) -> str | None:
    start = s.find("{")
    if start < 0:
        return None
    depth, in_str, esc = 0, False, False
    for i in range(start, len(s)):
        ch = s[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        elif ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return s[start : i + 1]
    return s[start:] + "}" * depth if depth > 0 else None


def repair_json(raw: str | dict[str, Any] | None) -> tuple[Any, list[str]]:
    """Best-effort parse of a model's argument text. Returns (value or None, notes)."""
    notes: list[str] = []
    if isinstance(raw, dict):
        return raw, notes
    s = (raw or "").strip()
    if not s:
        return {}, notes
    fence = re.match(r"^```(?:json)?\s*(.*?)\s*```$", s, re.S)
    if fence:
        s = fence.group(1)
        notes.append("removed code fences")
    attempts: list[tuple[str, str]] = [(s, "")]
    obj_text = _balanced_object(s)
    if obj_text and obj_text != s:
        attempts.append((obj_text, "extracted the JSON object"))
    for text, note in list(attempts):
        fixed = re.sub(r",\s*([}\]])", r"\1", text)
        fixed = re.sub(r"\bTrue\b", "true", fixed)
        fixed = re.sub(r"\bFalse\b", "false", fixed)
        fixed = re.sub(r"\bNone\b", "null", fixed)
        if fixed != text:
            attempts.append((fixed, (note + "; " if note else "") + "fixed Python literals/trailing commas"))
    for text, note in attempts:
        try:
            val = json.loads(text, strict=False)
        except json.JSONDecodeError:
            continue
        if isinstance(val, str):  # double-encoded JSON
            try:
                val = json.loads(val, strict=False)
                note = (note + "; " if note else "") + "decoded double-encoded JSON"
            except json.JSONDecodeError:
                pass
        if note:
            notes.append(note)
        return val, notes
    for text, _ in attempts:
        try:
            val = ast.literal_eval(text)
            notes.append("parsed Python-style dict")
            return val, notes
        except (ValueError, SyntaxError):
            continue
    return None, notes


def _coerce(value: Any, schema: dict[str, Any], key: str, notes: list[str]) -> tuple[Any, str | None]:
    t = schema.get("type")
    if t is None:
        return value, None
    if t == "string":
        if isinstance(value, str):
            pass
        elif isinstance(value, (int, float, bool)):
            notes.append(f"{key}: converted to string")
            value = str(value)
        elif isinstance(value, (list, dict)):
            notes.append(f"{key}: converted to JSON text")
            value = json.dumps(value)
        else:
            return value, f"'{key}' must be a string"
        enum = schema.get("enum")
        if enum and value not in enum:
            match = next((e for e in enum if e.lower() == value.lower().replace(" ", "_")), None)
            match = match or next(iter(difflib.get_close_matches(value, enum, 1, 0.6)), None)
            if match is None:
                return value, f"'{key}' must be one of {enum}"
            notes.append(f"{key}: '{value}' → '{match}'")
            value = match
        return value, None
    if t == "integer":
        if isinstance(value, bool):
            return value, f"'{key}' must be an integer"
        if isinstance(value, int):
            return value, None
        try:
            f = float(str(value).strip())
            if f.is_integer():
                notes.append(f"{key}: converted to integer")
                return int(f), None
        except ValueError:
            pass
        return value, f"'{key}' must be an integer"
    if t == "number":
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return value, None
        try:
            notes.append(f"{key}: converted to number")
            return float(str(value).strip()), None
        except ValueError:
            return value, f"'{key}' must be a number"
    if t == "boolean":
        if isinstance(value, bool):
            return value, None
        s = str(value).strip().lower()
        if s in ("true", "yes", "1", "y"):
            notes.append(f"{key}: converted to true")
            return True, None
        if s in ("false", "no", "0", "n", "", "none", "null"):
            notes.append(f"{key}: converted to false")
            return False, None
        return value, f"'{key}' must be true or false"
    if t == "array":
        if isinstance(value, str):
            parsed, _ = repair_json(value) if value.strip().startswith(("[", "{")) else (None, [])
            if isinstance(parsed, list):
                value = parsed
                notes.append(f"{key}: parsed array from text")
            else:
                value = [value]
                notes.append(f"{key}: wrapped single value in a list")
        elif isinstance(value, dict):
            value = [value]
            notes.append(f"{key}: wrapped single object in a list")
        if not isinstance(value, list):
            return value, f"'{key}' must be an array"
        item_schema = schema.get("items") or {}
        out = []
        for i, item in enumerate(value):
            v, err = _coerce(item, item_schema, f"{key}[{i}]", notes)
            if err:
                return value, err
            out.append(v)
        return out, None
    if t == "object":
        if isinstance(value, str):
            parsed, _ = repair_json(value)
            if isinstance(parsed, dict):
                value = parsed
        if not isinstance(value, dict):
            return value, f"'{key}' must be an object"
        if schema.get("properties"):
            fixed, err = _fit_object(value, schema, notes, prefix=f"{key}.")
            return fixed, err
        return value, None
    return value, None


def _fit_object(
    args: dict[str, Any], schema: dict[str, Any], notes: list[str], prefix: str = ""
) -> tuple[dict[str, Any], str | None]:
    props: dict[str, Any] = schema.get("properties", {})
    out: dict[str, Any] = {}
    for k, v in args.items():
        key = k
        if key not in props:
            alias = ALIASES.get(key.lower())
            if alias in props:
                key = alias
            else:
                close = difflib.get_close_matches(key, list(props), 1, 0.75)
                key = close[0] if close else key
            if key in props:
                notes.append(f"renamed '{prefix}{k}' to '{prefix}{key}'")
            elif schema.get("additionalProperties") is False:
                notes.append(f"dropped unknown argument '{prefix}{k}'")
                continue
        if key in out:
            continue
        if v is None and key not in schema.get("required", []):
            continue
        coerced, err = _coerce(v, props.get(key, {}), prefix + key, notes)
        if err:
            return out, err
        out[key] = coerced
    missing = [r for r in schema.get("required", []) if r not in out]
    if missing:
        names = ", ".join(f"'{prefix}{m}'" for m in missing)
        return out, f"missing required argument(s) {names}"
    return out, None


def find_tool(name: str, tools: dict[str, Tool]) -> tuple[Tool | None, str | None]:
    if name in tools:
        return tools[name], None
    clean = re.sub(r"^(functions|tools?)[./:]", "", name.strip()).strip()
    snake = re.sub(r"(?<=[a-z0-9])([A-Z])", r"_\1", clean).lower()
    for cand in (clean, clean.lower(), snake, clean.replace("-", "_"), clean.lower().replace(" ", "_")):
        if cand in tools:
            return tools[cand], f"tool name '{name}' → '{cand}'"
    close = difflib.get_close_matches(clean, list(tools), 1, 0.75)
    if close:
        return tools[close[0]], f"tool name '{name}' → '{close[0]}'"
    return None, None


def check_call(name: str, raw_args: str | dict[str, Any] | None, tools: dict[str, Tool]) -> GuardResult:
    tool, rename = find_tool(name, tools)
    if tool is None:
        avail = ", ".join(sorted(tools))
        return GuardResult(False, None, {}, error=f"Unknown tool '{name}'. Available tools: {avail}.")
    notes = [rename] if rename else []
    parsed, parse_notes = repair_json(raw_args)
    notes += parse_notes
    if parsed is None:
        return GuardResult(
            False,
            tool,
            {},
            notes,
            error="The arguments were not valid JSON. Send one JSON object, e.g. "
            + json.dumps({k: "..." for k in tool.parameters.get("required", [])}),
        )
    if not isinstance(parsed, dict):
        required = tool.parameters.get("required", [])
        if len(required) == 1:
            parsed = {required[0]: parsed}
            notes.append(f"wrapped bare value as '{required[0]}'")
        else:
            return GuardResult(False, tool, {}, notes, error="Arguments must be a JSON object.")
    args, err = _fit_object(parsed, tool.parameters, notes)
    if err:
        hint = json.dumps(tool.parameters.get("properties", {}))[:600]
        return GuardResult(
            False, tool, args, notes, error=f"Invalid call to {tool.name}: {err}. Schema: {hint}"
        )
    return GuardResult(True, tool, args, notes)
