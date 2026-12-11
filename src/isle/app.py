"""Start Isle: the server, the model and a window. Quitting stops all three.

Clicking the app while Isle is already running never opens a browser tab:
  - if the running Isle has its own window, it is brought to the front;
  - if it is an older Isle from this project without a window (for example one started
    before the window was set up), it is asked to quit and a fresh one starts with a window.
Anything else on the port is left alone, and you get a dialog explaining why.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import secrets
import socket
import subprocess
import sys
import threading
import time
import traceback
import urllib.request
import webbrowser
from pathlib import Path

import uvicorn

from . import migrate
from .config import Paths, default_home, load_settings
from .runtime import APP_DIR, Runtime
from .server import create_app


def port_in_use(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex((host, port)) == 0


def log(msg: str) -> None:
    print(f"[isle {time.strftime('%H:%M:%S')}] {msg}", flush=True)


def dialog(message: str) -> None:
    """A plain macOS alert (best effort; ignored where osascript is missing)."""
    if sys.platform != "darwin":
        return
    text = message.replace("\\", "\\\\").replace('"', '\\"')
    with contextlib.suppress(Exception):
        subprocess.run(
            ["osascript", "-e", f'display alert "Isle" message "{text}"'], timeout=120, check=False
        )


def listener_command(port: int) -> str:
    """The command line of the process listening on this port ("" if unknown)."""
    try:
        pid = subprocess.run(
            ["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-t"], capture_output=True, text=True, timeout=10
        ).stdout.split()
        if not pid:
            return ""
        return subprocess.run(
            ["ps", "-o", "command=", "-p", pid[0]], capture_output=True, text=True, timeout=10
        ).stdout.strip()
    except Exception:
        return ""


def is_our_isle(command: str) -> bool:
    """True only for Isle run from this same project (same virtual environment).

    The app's old name (``bin/iclaude``) counts too, so a still-running old copy is handed over.
    """
    for name in ("isle", "iclaude"):
        ours = str(Path(sys.prefix) / "bin" / name)
        if command.endswith(ours) or f" {ours} " in f" {command} ":
            return True
    return False


def _post(url: str, token: str, timeout: float = 5) -> dict[str, object] | None:
    req = urllib.request.Request(url, data=b"", method="POST", headers={"X-Isle-Token": token})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read() or b"{}")
    except Exception:
        return None


SHELL_BUNDLE_ID = "com.hemal.isle"  # the native Swift shell; the pywebview launcher is ".legacy"


def _get_json(url: str, token: str, timeout: float = 5) -> dict[str, object] | None:
    req = urllib.request.Request(url, headers={"X-Isle-Token": token})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(r.read() or b"{}")
            return data if isinstance(data, dict) else None
    except Exception:
        return None


def hand_over_action(status: dict[str, object] | None, focused: bool) -> str:
    """What to do about an Isle already running on our port.

    "focused": its window came to the front. "open-shell": the native shell owns it, so we bring
    the shell forward and never ask its backend to quit. "quit": an older Isle without a window,
    which we replace. The shell's backend reports ``owner: shell`` in /api/status.
    """
    if focused:
        return "focused"
    if status and status.get("owner") == "shell":
        return "open-shell"
    return "quit"


def hand_over(host: str, port: int, token_file: Path) -> str:
    """Deal with an Isle that is already running. Returns "focused", "restart" or "blocked"."""
    command = listener_command(port)
    if not is_our_isle(command):
        log(f"port {port} is used by something else: {command or 'unknown'}")
        return "blocked"
    token = ""
    for f in (token_file, migrate.legacy_home_for(token_file.parent) / "session-token"):
        if f.exists():
            token = f.read_text().strip()
            break
    base = f"http://{host}:{port}"
    status = _get_json(f"{base}/api/status", token) if token else None
    focused = False
    if token:
        r = _post(f"{base}/api/focus", token)
        focused = bool(r and r.get("focused"))
    action = hand_over_action(status, focused)
    if action == "focused":
        log("brought the running Isle window to the front")
        return "focused"
    if action == "open-shell":
        log("the native Isle app owns the running Isle: bringing it forward (never quitting it)")
        if sys.platform == "darwin":
            with contextlib.suppress(Exception):
                subprocess.run(["open", "-b", SHELL_BUNDLE_ID], timeout=20, check=False)
        return "focused"
    log("an older Isle without a window is running: asking it to quit")
    _post(f"{base}/api/quit", token)
    for _ in range(100):
        if not port_in_use(host, port):
            return "restart"
        time.sleep(0.2)
    log("the older Isle did not quit in time")
    return "blocked"


def load_webview() -> object | None:
    try:
        import webview  # optional: the "desktop" extra
    except Exception:
        log("pywebview is not installed: " + traceback.format_exc(limit=1).strip().splitlines()[-1])
        return None
    return webview


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="isle", description="Isle: a local, offline AI agent app")
    ap.add_argument("--port", type=int, help="port for the web UI (default from config, 8770)")
    ap.add_argument("--no-window", action="store_true", help="don't open a window or browser tab")
    ap.add_argument("--browser", action="store_true", help="use your browser instead of a native window")
    ap.add_argument("--no-model", action="store_true", help="don't start the model server on launch")
    args = ap.parse_args(argv)

    if not os.environ.get("ISLE_HOME"):
        # First launch after the rename: an old iClaude still running is asked to quit, then its
        # data and Keychain items are copied over (the old folder and items are kept).
        home = default_home()
        legacy = migrate.legacy_home_for(home)
        if legacy.is_dir() and not (home / "config.json").exists():
            old_port = 8770
            with contextlib.suppress(Exception):
                old_port = int(json.loads((legacy / "config.json").read_text()).get("port", 8770))
            if port_in_use("127.0.0.1", old_port) and is_our_isle(listener_command(old_port)):
                tok_file = legacy / "session-token"
                tok = tok_file.read_text().strip() if tok_file.exists() else ""
                _post(f"http://127.0.0.1:{old_port}/api/quit", tok)
                for _ in range(100):
                    if not port_in_use("127.0.0.1", old_port):
                        break
                    time.sleep(0.2)
        try:
            migrate.run(home, log=log)
        except Exception:
            log("moving data from iClaude failed; your old data is untouched:\n" + traceback.format_exc())
            dialog(
                "Isle could not move your data from iClaude, so nothing was changed. "
                "Details are in the launcher log."
            )
            return

    paths = Paths()
    settings = load_settings(paths)
    port = args.port or settings.port
    host = "127.0.0.1"  # never listen beyond this Mac, whatever config.json says
    token_file = paths.home / "session-token"
    want_window = settings.open_window and not args.no_window

    if port_in_use(host, port):
        if not want_window:
            log(f"Isle is already running at http://{host}:{port}/")
            return
        outcome = hand_over(host, port, token_file)
        if outcome == "focused":
            return
        if outcome == "blocked":
            dialog(
                f"Isle can't start because another program is using port {port}. "
                "Quit that program, or set a different port in Isle's config.json."
            )
            return

    # A fresh random token each launch. Only the window we open gets it (in the URL fragment,
    # which is never sent to servers), so other web pages and apps can't drive Isle.
    token = secrets.token_urlsafe(32)
    fd = os.open(token_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(token)
    url = f"http://{host}:{port}/#t={token}"

    rt = Runtime(paths, settings, manage_model=not args.no_model)
    rt.oauth.redirect_uri = f"http://127.0.0.1:{port}/oauth/callback"  # the real port, even with --port
    app = create_app(rt, api_token=token)
    if os.environ.get("ISLE_OWNER") == "shell":
        app.state.owner = "shell"  # started by the native shell (macos/): other launches never quit it
    config = uvicorn.Config(app, host=host, port=port, log_level="warning")
    server = uvicorn.Server(config)
    app.state.quit = lambda: setattr(server, "should_exit", True)

    log(f"Isle http://{host}:{port}/  (data: {paths.home})")

    webview = load_webview() if want_window and not args.browser else None
    if want_window and not args.browser and webview is None:
        dialog(
            "Isle is opening in your browser because its window component (pywebview) "
            "could not load. Double-click 'Set up Isle.command' in the Isle folder to fix it."
        )

    if webview is not None:
        # Native window: the server runs in a thread; closing the window quits everything.
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        for _ in range(100):
            if server.started:
                break
            time.sleep(0.1)
        try:
            native_url = url.replace("/#t=", "/?native=1#t=")  # the page lays out around the traffic lights
            window = webview.create_window(  # type: ignore[attr-defined]
                "Isle",
                native_url,
                width=1320,
                height=880,
                min_size=(760, 520),
                background_color="#1e1e1e",
                vibrancy=True,
                transparent=True,
                frameless=True,  # a see-through title bar; native_mac shows the traffic lights again
                easy_drag=False,  # only the page's toolbar row (.pywebview-drag-region) moves the window
            )

            def focus() -> bool:
                with contextlib.suppress(Exception):
                    window.restore()
                with contextlib.suppress(Exception):
                    window.show()
                with contextlib.suppress(Exception):
                    from AppKit import NSApp  # type: ignore[import-not-found]

                    NSApp.activateIgnoringOtherApps_(True)
                return True

            app.state.focus = focus

            def quit_all() -> None:
                # "Quit Isle" in the app: stop the server and close the window, so the process ends
                server.should_exit = True
                with contextlib.suppress(Exception):
                    window.destroy()

            app.state.quit = quit_all

            def native_setup() -> None:
                """Runs beside the GUI loop: once the window is up, add the Mac chrome and menus."""
                window.events.shown.wait(30)
                from . import native_mac

                def on_command(cmd: str) -> None:
                    with contextlib.suppress(Exception):
                        window.evaluate_js(native_mac.js_command(cmd))

                native_mac.run_on_main(lambda: native_mac.install(window, on_command, quit_all, APP_DIR))

            log("opening the Isle window")
            webview.start(native_setup)  # type: ignore[attr-defined]
        except Exception:
            log("the window could not open:\n" + traceback.format_exc())
            dialog(
                "Isle's window could not open, so it is using your browser instead. "
                "Details are in logs/launcher.log."
            )
            webbrowser.open(url)
            with contextlib.suppress(KeyboardInterrupt):
                thread.join()
        server.should_exit = True
        thread.join(timeout=20)
        if thread.is_alive():  # make sure the model really stops
            rt.model.stop_sync()
        log("Isle quit")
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
    main()
