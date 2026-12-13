"""Starts, watches and stops the local model server (the status light and on/off toggle)."""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import IO, Literal
from urllib.parse import urlsplit

import httpx

from .config import ModelConfig

Status = Literal["off", "loading", "ready", "error"]


def served_model(port: int) -> str | None:
    """The model an mlx_lm.server on this port was started with (from its command line).

    mlx_lm.server loads whatever model a request names, so Isle must never send a different
    model to a server another app started (for example Pattern Tutor's): it would load a second
    model inside that app's process."""
    from .hardware import _run, parse_model_processes

    for proc in parse_model_processes(_run(["ps", "-axo", "pid=,rss=,command="])):
        if proc.kind == "mlx_lm" and proc.port == port:
            return proc.model
    return None


def _port(url: str) -> int:
    u = urlsplit(url)
    return u.port or (443 if u.scheme == "https" else 80)


class ModelManager:
    def __init__(
        self, cfg: ModelConfig, log_dir: Path, served: Callable[[int], str | None] = served_model
    ) -> None:
        self.cfg = cfg
        self.served = served
        self.log_dir = log_dir
        self.proc: subprocess.Popen[bytes] | None = None
        self.status: Status = "off"
        self.detail = ""
        self._task: asyncio.Task[None] | None = None
        self._log: IO[bytes] | None = None
        self.shared = False  # True when another app's server is being used (never stopped by us)

    def info(self) -> dict[str, object]:
        return {
            "status": self.status,
            "detail": self.detail,
            "model": self.cfg.model,
            "provider": self.cfg.name,
            "managed": self.cfg.manage,
            "shared": self.shared,
            "context_window": self.cfg.context_window,
            "draft_model": self.cfg.draft_model,
        }

    def own_pid(self) -> int | None:
        return self.proc.pid if self.proc and self.proc.poll() is None else None

    async def _reachable(self) -> bool:
        try:
            async with httpx.AsyncClient(timeout=2) as c:
                r = await c.get(self.cfg.base_url.rstrip("/") + "/models")
                return r.status_code < 500
        except httpx.HTTPError:
            return False

    async def _answers(self) -> bool:
        """A one-token reply works. Some servers (mlx-vlm) list models before the model is loaded
        and answer chats with 503 until then; that isn't ready yet."""
        body = {"model": self.cfg.model, "messages": [{"role": "user", "content": "hi"}], "max_tokens": 1}
        try:
            async with httpx.AsyncClient(timeout=120) as c:
                r = await c.post(self.cfg.base_url.rstrip("/") + "/chat/completions", json=body)
                return r.status_code == 200
        except httpx.HTTPError:
            return False

    async def start(self) -> None:
        if self.status in ("loading", "ready"):
            return
        if await self._reachable():
            # Something is already serving on that address (you started it yourself, or Ollama).
            other = self.served(_port(self.cfg.base_url))
            if other and other != self.cfg.model:
                self.status = "error"
                self.detail = (
                    f"Another app's model server on port {_port(self.cfg.base_url)} has {other} loaded. "
                    "Isle won't send it a different model."
                )
                return
            self.status, self.detail = "ready", "Using a model server that was already running."
            self.shared = True
            return
        if not self.cfg.manage:
            self.status, self.detail = "error", f"No model server answering at {self.cfg.base_url}."
            return
        cmd = [os.path.expanduser(part) for part in self.cfg.command]
        if not Path(cmd[0]).exists() and "/" in cmd[0]:
            self.status, self.detail = "error", f"Model server not found: {cmd[0]}"
            return
        self.log_dir.mkdir(parents=True, exist_ok=True)
        log = open(self.log_dir / "model-server.log", "ab")  # noqa: SIM115
        self._log = log
        log.write(f"\n=== start {time.ctime()} : {' '.join(cmd)}\n".encode())
        log.flush()
        # Offline means offline: without this, mlx-vlm's server asks huggingface.co about each model
        # at start (it already has them all in the local cache).
        env = {**os.environ, "HF_HUB_OFFLINE": "1"}
        self.proc = subprocess.Popen(
            cmd, stdout=log, stderr=subprocess.STDOUT, start_new_session=True, env=env
        )
        self.status, self.detail = "loading", "Loading the model into memory…"
        self._task = asyncio.create_task(self._wait_ready())

    async def _wait_ready(self) -> None:
        deadline = time.monotonic() + self.cfg.startup_timeout_s
        while time.monotonic() < deadline:
            if self.proc and self.proc.poll() is not None:
                self.status = "error"
                self.detail = f"Model server exited (code {self.proc.returncode}). See logs/model-server.log."
                return
            if await self._reachable() and await self._answers():
                self.status, self.detail = "ready", "Model loaded."
                if self.cfg.draft_model:
                    self.detail = "Model loaded, with a draft model for faster replies."
                return
            await asyncio.sleep(1.0)
        self.status, self.detail = "error", "Timed out waiting for the model server."

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            self._task = None
        if self.proc and self.proc.poll() is None:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(self.proc.pid, signal.SIGTERM)
            for _ in range(50):
                if self.proc.poll() is not None:
                    break
                await asyncio.sleep(0.1)
            if self.proc.poll() is None:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(self.proc.pid, signal.SIGKILL)
        self.proc = None
        if self._log:
            self._log.close()
            self._log = None
        self.status, self.detail = "off", "Model is off (saving power)."

    def stop_sync(self) -> None:
        """Used from signal/atexit handlers where no event loop is running."""
        if self.proc and self.proc.poll() is None:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(self.proc.pid, signal.SIGTERM)
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(self.proc.pid, signal.SIGKILL)
        self.status = "off"
