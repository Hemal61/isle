"""Starts, watches and stops the local model server (the status light and on/off toggle)."""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
import subprocess
import time
from pathlib import Path
from typing import Literal

import httpx

from .config import ModelConfig

Status = Literal["off", "loading", "ready", "error"]


class ModelManager:
    def __init__(self, cfg: ModelConfig, log_dir: Path) -> None:
        self.cfg = cfg
        self.log_dir = log_dir
        self.proc: subprocess.Popen[bytes] | None = None
        self.status: Status = "off"
        self.detail = ""
        self._task: asyncio.Task[None] | None = None
        self._log = None

    def info(self) -> dict[str, object]:
        return {
            "status": self.status,
            "detail": self.detail,
            "model": self.cfg.model,
            "provider": self.cfg.name,
            "managed": self.cfg.manage,
            "context_window": self.cfg.context_window,
        }

    async def _reachable(self) -> bool:
        try:
            async with httpx.AsyncClient(timeout=2) as c:
                r = await c.get(self.cfg.base_url.rstrip("/") + "/models")
                return r.status_code < 500
        except httpx.HTTPError:
            return False

    async def start(self) -> None:
        if self.status in ("loading", "ready"):
            return
        if await self._reachable():
            # Something is already serving on that address (you started it yourself, or Ollama).
            self.status, self.detail = "ready", "Using a model server that was already running."
            return
        if not self.cfg.manage:
            self.status, self.detail = "error", f"No model server answering at {self.cfg.base_url}."
            return
        cmd = [os.path.expanduser(part) for part in self.cfg.command]
        if not Path(cmd[0]).exists() and "/" in cmd[0]:
            self.status, self.detail = "error", f"Model server not found: {cmd[0]}"
            return
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self._log = open(self.log_dir / "model-server.log", "ab")  # noqa: SIM115
        self._log.write(f"\n=== start {time.ctime()} : {' '.join(cmd)}\n".encode())
        self._log.flush()
        self.proc = subprocess.Popen(cmd, stdout=self._log, stderr=subprocess.STDOUT, start_new_session=True)
        self.status, self.detail = "loading", "Loading the model into memory…"
        self._task = asyncio.create_task(self._wait_ready())

    async def _wait_ready(self) -> None:
        deadline = time.monotonic() + self.cfg.startup_timeout_s
        while time.monotonic() < deadline:
            if self.proc and self.proc.poll() is not None:
                self.status = "error"
                self.detail = f"Model server exited (code {self.proc.returncode}). See logs/model-server.log."
                return
            if await self._reachable():
                self.status, self.detail = "ready", "Model loaded."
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
