"""Start iClaude: the server, the model and a window. Quitting stops all three."""

from __future__ import annotations

import argparse
import contextlib
import os
import secrets
import socket
import sys
import threading
import time
import webbrowser

import uvicorn

from .config import Paths, load_settings
from .runtime import Runtime
from .server import create_app


def port_in_use(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex((host, port)) == 0


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="iclaude", description="Local Claude-style agent app")
    ap.add_argument("--port", type=int, help="port for the web UI (default from config, 8770)")
    ap.add_argument("--no-window", action="store_true", help="don't open a window or browser tab")
    ap.add_argument("--browser", action="store_true", help="use your browser instead of a native window")
    ap.add_argument("--no-model", action="store_true", help="don't start the model server on launch")
    args = ap.parse_args(argv)

    paths = Paths()
    settings = load_settings(paths)
    port = args.port or settings.port
    host = "127.0.0.1"  # never listen beyond this Mac, whatever config.json says
    token_file = paths.home / "session-token"

    if port_in_use(host, port):
        print(f"iClaude is already running at http://{host}:{port}/")
        if not args.no_window:
            token = token_file.read_text().strip() if token_file.exists() else ""
            webbrowser.open(f"http://{host}:{port}/#t={token}")
        return

    # A fresh random token each launch. Only the page we open gets it (in the URL fragment,
    # which browsers never send to servers), so other web pages and apps can't drive iClaude.
    token = secrets.token_urlsafe(32)
    fd = os.open(token_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(token)
    url = f"http://{host}:{port}/#t={token}"

    rt = Runtime(paths, settings, manage_model=not args.no_model)
    rt.oauth.redirect_uri = f"http://127.0.0.1:{port}/oauth/callback"  # the real port, even with --port
    app = create_app(rt, api_token=token)
    config = uvicorn.Config(app, host=host, port=port, log_level="warning")
    server = uvicorn.Server(config)
    app.state.quit = lambda: setattr(server, "should_exit", True)

    print(f"iClaude http://{host}:{port}/  (data: {paths.home})")

    want_window = settings.open_window and not args.no_window
    webview = None
    if want_window and not args.browser:
        try:
            import webview as _webview  # optional: pip extra "desktop"

            webview = _webview
        except ImportError:
            webview = None

    if webview is not None:
        # Native window: the server runs in a thread; closing the window quits everything.
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        for _ in range(100):
            if server.started:
                break
            time.sleep(0.1)
        webview.create_window(
            "iClaude", url, width=1320, height=880, min_size=(760, 520), background_color="#0b0d10"
        )
        webview.start()
        server.should_exit = True
        thread.join(timeout=20)
        if thread.is_alive():  # make sure the model really stops
            rt.model.stop_sync()
        return

    if want_window:

        def open_later() -> None:
            for _ in range(100):
                if server.started:
                    webbrowser.open(url)
                    return
                time.sleep(0.1)

        threading.Thread(target=open_later, daemon=True).start()
    try:
        server.run()  # handles Ctrl-C / SIGTERM and runs the shutdown that stops the model
    finally:
        with contextlib.suppress(Exception):
            rt.model.stop_sync()


if __name__ == "__main__":
    sys.exit(main())
