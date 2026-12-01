"""Clicking the app when iClaude is already running: focus our window, never touch others."""

from __future__ import annotations

import sys
from pathlib import Path

from conftest import TEST_HOSTS, make_test_client

from iclaude.app import is_our_iclaude
from iclaude.config import Paths, Settings
from iclaude.runtime import Runtime
from iclaude.server import create_app


def test_only_this_projects_iclaude_counts_as_ours() -> None:
    ours = str(Path(sys.prefix) / "bin" / "iclaude")
    assert is_our_iclaude(f"{sys.executable} {ours}")
    assert is_our_iclaude(f"{sys.executable} {ours} --no-window")
    assert not is_our_iclaude("/usr/bin/python3 tutor.py launch")
    assert not is_our_iclaude("/other/project/.venv/bin/python /other/project/.venv/bin/iclaude")
    assert not is_our_iclaude("")


def test_focus_endpoint(paths: Paths) -> None:
    app = create_app(Runtime(paths, Settings(), manage_model=False), allowed_hosts=TEST_HOSTS)
    with make_test_client(app) as c:
        assert c.post("/api/focus").json() == {"focused": False}  # no window: the launcher restarts it
        calls = []
        app.state.focus = lambda: calls.append(1) or True
        assert c.post("/api/focus").json() == {"focused": True} and calls == [1]
