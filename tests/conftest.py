from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

import pytest

from isle.agent import Agent, AgentServices, Conversation
from isle.config import AgentConfig, Paths
from isle.providers import FakeProvider
from isle.secrets_store import MemoryStore
from isle.skills import SkillLibrary
from isle.storage import Memory, Store
from isle.tools import BUILTIN_TOOLS

# Browser tests need Playwright (the "ui" dependency group): `make ui-test` runs them.
collect_ignore = [] if importlib.util.find_spec("playwright") else ["ui"]


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Tests marked ``macos`` (sandbox-exec, Keychain, PDFKit, Vision) only run on a Mac."""
    if sys.platform == "darwin":
        return
    skip = pytest.mark.skip(reason="needs macOS")
    for item in items:
        if "macos" in item.keywords:
            item.add_marker(skip)


@pytest.fixture(autouse=True)
def no_real_keychain(monkeypatch: pytest.MonkeyPatch) -> MemoryStore:
    """Tests never touch the real macOS Keychain."""
    store = MemoryStore()
    monkeypatch.setattr("isle.runtime.default_store", lambda: store)
    return store


TEST_HOSTS = ("127.0.0.1", "localhost", "testserver")


def make_test_client(app: Any) -> Any:
    from fastapi.testclient import TestClient

    return TestClient(app, headers={"X-Isle-Token": app.state.api_token})


@pytest.fixture
def paths(tmp_path: Path) -> Paths:
    p = Paths(tmp_path / "home")
    p.ensure()
    return p


@pytest.fixture
def workdir(tmp_path: Path) -> Path:
    w = tmp_path / "work"
    w.mkdir()
    return w


class Harness:
    """A fake model + agent + conversation, recording every event the UI would see."""

    def __init__(
        self,
        script: list[Any],
        workdir: Path,
        paths: Paths,
        mode: str = "auto",
        approve: bool = True,
        **cfg: Any,
    ) -> None:
        self.events: list[dict[str, Any]] = []
        self.permission_requests: list[dict[str, Any]] = []
        self.provider = FakeProvider(script, context_window=cfg.pop("context_window", 8192))
        self.memory = Memory(paths)
        self.skills = SkillLibrary(paths.skills)
        self.approve = approve

        async def emit(ev: dict[str, Any]) -> None:
            self.events.append(ev)

        async def ask(req: dict[str, Any]) -> bool:
            self.permission_requests.append(req)
            return self.approve

        self.agent = Agent(
            self.provider,
            BUILTIN_TOOLS,
            AgentConfig(sandbox=False, **cfg),
            AgentServices(memory=self.memory, skills=self.skills),
            emit=emit,
            ask_permission=ask,
        )
        self.conv = Conversation(id="c1", workdir=workdir, mode=mode)

    async def run(self, text: str) -> str:
        return await self.agent.run(self.conv, text)

    def types(self) -> list[str]:
        return [e["type"] for e in self.events]

    def tool_results(self) -> list[dict[str, Any]]:
        return [e for e in self.events if e["type"] == "tool_result"]


@pytest.fixture
def harness(workdir: Path, paths: Paths):
    def make(script: list[Any], **kw: Any) -> Harness:
        return Harness(script, workdir, paths, **kw)

    return make


@pytest.fixture
def store(paths: Paths) -> Store:
    return Store(paths)
