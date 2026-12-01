"""Start iClaude: the server, the model and a window. Quitting stops all three."""

from __future__ import annotations

import argparse
import contextlib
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
    url = f"http://{settings.host}:{port}/"

    if port_in_use(settings.host, port):
        print(f"iClaude is already running at {url}")
        if not args.no_window:
            webbrowser.open(url)
        return

    rt = Runtime(paths, settings, manage_model=not args.no_model)
    app = create_app(rt)
    config = uvicorn.Config(app, host=settings.host, port=port, log_level="warning")
    server = uvicorn.Server(config)
    app.state.quit = lambda: setattr(server, "should_exit", True)

    print(f"iClaude {url}  (data: {paths.home})")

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
