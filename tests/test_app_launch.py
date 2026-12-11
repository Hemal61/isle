"""Clicking the app when Isle is already running: focus our window, never touch others."""

from __future__ import annotations

import sys
from pathlib import Path

from conftest import TEST_HOSTS, make_test_client

from isle.app import hand_over_action, is_our_isle
from isle.config import Paths, Settings
from isle.runtime import Runtime
from isle.server import create_app


def test_only_this_projects_isle_counts_as_ours() -> None:
    ours = str(Path(sys.prefix) / "bin" / "isle")
    assert is_our_isle(f"{sys.executable} {ours}")
    assert is_our_isle(f"{sys.executable} {ours} --no-window")
    assert not is_our_isle("/usr/bin/python3 tutor.py launch")
    assert not is_our_isle("/other/project/.venv/bin/python /other/project/.venv/bin/isle")
    assert not is_our_isle("")


def test_focus_endpoint(paths: Paths) -> None:
    app = create_app(Runtime(paths, Settings(), manage_model=False), allowed_hosts=TEST_HOSTS)
    with make_test_client(app) as c:
        assert c.post("/api/focus").json() == {"focused": False}  # no window: the launcher restarts it
        calls = []
        app.state.focus = lambda: calls.append(1) or True
        assert c.post("/api/focus").json() == {"focused": True} and calls == [1]


def test_status_says_who_owns_the_backend(paths: Paths) -> None:
    app = create_app(Runtime(paths, Settings(), manage_model=False), allowed_hosts=TEST_HOSTS)
    with make_test_client(app) as c:
        assert c.get("/api/status").json()["owner"] == "launcher"
        app.state.owner = "shell"
        assert c.get("/api/status").json()["owner"] == "shell"


def test_the_old_launcher_never_quits_a_backend_the_shell_started() -> None:
    shell = {"owner": "shell", "version": "0.1.0"}
    assert hand_over_action(shell, focused=False) == "open-shell"
    assert hand_over_action(shell, focused=True) == "focused"
    # a windowless Isle the launcher started (or an old one) is still replaced
    assert hand_over_action({"owner": "launcher"}, focused=False) == "quit"
    assert hand_over_action({"version": "0.0.9"}, focused=False) == "quit"  # older: no owner field
    assert hand_over_action(None, focused=False) == "quit"


def test_bundle_ids_are_not_shared() -> None:
    root = Path(__file__).resolve().parents[1]
    legacy = (root / "launcher" / "make_app.sh").read_text()
    shell = (root / "macos" / "make_shell_app.sh").read_text()
    assert "<string>com.hemal.isle.legacy</string>" in legacy
    assert "<string>com.hemal.isle</string>" in shell
    assert "com.hemal.isle<" not in legacy
