from __future__ import annotations

from iclaude.agent.guard import check_call, repair_json
from iclaude.tools import BUILTIN_TOOLS

TOOLS = {t.name: t for t in BUILTIN_TOOLS}


def test_repair_variants():
    assert repair_json('{"a": 1}')[0] == {"a": 1}
    assert repair_json('```json\n{"a": 1}\n```')[0] == {"a": 1}
    assert repair_json('{"a": True, "b": None,}')[0] == {"a": True, "b": None}
    assert repair_json("{'a': 'x'}")[0] == {"a": "x"}
    assert repair_json('Sure! {"a": 1} hope that helps')[0] == {"a": 1}
    assert repair_json('"{\\"a\\": 1}"')[0] == {"a": 1}
    assert repair_json('{"a": "line1\nline2"}')[0] == {"a": "line1\nline2"}
    assert repair_json('{"a": {"b": 1}')[0] == {"a": {"b": 1}}  # missing closing brace
    assert repair_json("")[0] == {}
    assert repair_json("not json at all")[0] is None


def test_alias_and_coercion():
    g = check_call("edit_file", {"file": "a.py", "old": "x", "new": "y", "replace_all": "yes"}, TOOLS)
    assert g.ok, g.error
    assert g.args == {"path": "a.py", "old_string": "x", "new_string": "y", "replace_all": True}


def test_tool_name_variants():
    assert check_call("functions.read_file", '{"path": "a"}', TOOLS).tool.name == "read_file"
    assert check_call("ReadFile", '{"path": "a"}', TOOLS).tool.name == "read_file"
    assert check_call("run-shell", '{"command": "ls"}', TOOLS).tool.name == "run_shell"


def test_bare_value_for_single_required_arg():
    g = check_call("run_shell", '"ls -la"', TOOLS)
    assert g.ok and g.args == {"command": "ls -la"}


def test_missing_required_is_a_clear_error():
    g = check_call("write_file", '{"path": "a"}', TOOLS)
    assert not g.ok and "content" in g.error


def test_unknown_args_are_dropped():
    g = check_call("read_file", '{"path": "a", "encoding": "utf8"}', TOOLS)
    assert g.ok and "encoding" not in g.args
    assert any("dropped" in r for r in g.repairs)


def test_nested_array_items_and_enum_repair():
    g = check_call("todo_write", {"todos": '[{"content": "a", "status": "Done"}]'}, TOOLS)
    assert g.ok, g.error
    assert g.args["todos"] == [{"content": "a", "status": "done"}]


def test_invalid_enum_rejected():
    g = check_call("todo_write", {"todos": [{"content": "a", "status": "zzz"}]}, TOOLS)
    assert not g.ok and "one of" in g.error
