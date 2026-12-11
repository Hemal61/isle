"""A scripted Isle backend for the native shell's UI tests.

It is the real FastAPI app with a fake model that answers "Echo: <your message>", so the tests
need no GPU, model download or network. Like the real backend it writes this launch's token to
$ISLE_HOME/session-token, which is how the shell finds and reuses an Isle already running.

    ISLE_HOME=/tmp/isle-uitest uv run python macos/UITests/fake_backend.py --port 8779
"""

from __future__ import annotations

import argparse
import os
import secrets
from typing import Any

import uvicorn

from isle.config import Paths, Settings
from isle.providers import FakeProvider
from isle.providers.fake import say
from isle.runtime import Runtime
from isle.server import create_app


def echo(messages: list[dict[str, Any]]) -> Any:
    last: dict[str, Any] = next((m for m in reversed(messages) if m.get("role") == "user"), {})
    text = last.get("content")
    if isinstance(text, list):  # content parts
        text = " ".join(p.get("text", "") for p in text if isinstance(p, dict))
    return say(f"Echo: {str(text or '').strip()}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8779)
    args = ap.parse_args()
    if not os.environ.get("ISLE_HOME"):
        raise SystemExit("set ISLE_HOME to a throwaway folder: this backend must never use your real data")

    paths = Paths()
    paths.ensure()
    settings = Settings()
    settings.agent.sandbox = False
    token = secrets.token_urlsafe(32)
    fd = os.open(paths.home / "session-token", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(token)

    rt = Runtime(paths, settings, provider=FakeProvider([echo] * 10_000), manage_model=False)
    app = create_app(rt, api_token=token)
    app.state.open_url = lambda _url: None
    print(f"fake Isle backend on http://127.0.0.1:{args.port}/ (data: {paths.home})", flush=True)
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
