"""A real Isle server on a free local port, driven by a scripted fake model."""

from __future__ import annotations

import socket
import threading
import time
from pathlib import Path
from typing import Any

import uvicorn

from isle.config import Paths, Settings
from isle.providers import FakeProvider
from isle.runtime import Runtime
from isle.server import create_app

TOKEN = "ui-test-token"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class IsleServer:
    """One Isle server for the whole session; each test swaps in its own model script."""

    def __init__(self, home: Path) -> None:
        paths = Paths(home)
        paths.ensure()
        settings = Settings()
        settings.agent.sandbox = False  # sandbox-exec is macOS-only; the agent itself is tested elsewhere
        self.provider = FakeProvider([])
        self.rt = Runtime(paths, settings, provider=self.provider, manage_model=False)
        self.app = create_app(self.rt, api_token=TOKEN)
        self.app.state.open_url = lambda _url: None  # never open a real browser tab
        self.port = _free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        config = uvicorn.Config(self.app, host="127.0.0.1", port=self.port, log_level="warning")
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    def start(self) -> None:
        self.thread.start()
        deadline = time.monotonic() + 20
        while not self.server.started:
            if time.monotonic() > deadline or not self.thread.is_alive():
                raise RuntimeError("Isle's server did not start")
            time.sleep(0.05)

    def stop(self) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=10)

    def script(self, items: list[Any]) -> None:
        self.provider.script = list(items)
