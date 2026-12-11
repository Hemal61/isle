"""Browser tests for the bundled web UI: real Chromium, real server, scripted fake model.

They drive the page the way a person does (click, type, press Return) against the real FastAPI
app, so they catch what the text-only smoke tests can't: script errors, broken event wiring,
streaming that never renders, dialogs that don't open. No model, GPU or network is needed.

Run them with ``make ui-test`` (installs nothing outside .venv; Chromium comes from Playwright).
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from playwright.sync_api import ConsoleMessage, Page, expect

from .isle_ui_server import TOKEN, IsleServer


@pytest.fixture(scope="session")
def isle_server(tmp_path_factory: pytest.TempPathFactory) -> Iterator[IsleServer]:
    srv = IsleServer(tmp_path_factory.mktemp("isle-home"))
    srv.start()
    yield srv
    srv.stop()


@pytest.fixture
def isle(isle_server: IsleServer, page: Page) -> Iterator[Page]:
    """The Isle page, opened the way the launcher opens it (token in the URL fragment).

    Fails the test on any uncaught script error or console error, so a broken handler can't
    hide behind a passing click.
    """
    isle_server.script([])
    errors: list[str] = []

    def on_console(msg: ConsoleMessage) -> None:
        if msg.type == "error":
            errors.append(f"console: {msg.text}")

    page.on("console", on_console)
    page.on("pageerror", lambda exc: errors.append(f"page error: {exc}"))
    page.goto(f"{isle_server.url}/#t={TOKEN}")
    expect(page.locator("#input")).to_be_visible()
    yield page
    assert not errors, "the page logged errors:\n" + "\n".join(errors)


@pytest.fixture(scope="session")
def browser_context_args(browser_context_args: dict[str, Any]) -> dict[str, Any]:
    # A fixed, Mac-like window; dark is Isle's default look.
    return {**browser_context_args, "viewport": {"width": 1280, "height": 820}, "color_scheme": "dark"}
