"""The model pool: several models in memory at once, loaded when needed and unloaded when not.

- iClaude's own model servers run on ports 8081 and up. A model another app already serves
  (like Pattern Tutor's on 8080) is "shared": used, never stopped.
- Every run holds a reference to its model. A model with references is busy and is never unloaded.
- Before loading, the memory pre-flight check runs. If there isn't room, idle iClaude models are
  unloaded, least recently used first. If busy models hold the memory, the task waits
  ("Waiting for memory (X is finishing)") instead of loading something that won't fit.
- Idle models are unloaded after a while (10 minutes by default) and first when macOS is short
  of memory.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from .config import ModelConfig
from .hardware import MemorySnapshot
from .models import Fit

Say = Callable[[str], Awaitable[None]]


class PoolError(RuntimeError):
    pass


@dataclass
class Slot:
    model: str
    cfg: ModelConfig
    manager: Any  # ModelManager-like: start(), stop(), status, detail, shared, own_pid()
    refs: int = 0
    last_used: float = field(default_factory=time.monotonic)
    loaded_at: float = field(default_factory=time.monotonic)

    @property
    def shared(self) -> bool:
        return bool(getattr(self.manager, "shared", False))

    @property
    def own_pid(self) -> int | None:
        return None if self.shared else self.manager.own_pid()


def short(model: str) -> str:
    return model.split("/")[-1].replace("-4bit", "").replace("-MXFP4-Q8", "")


class ModelPool:
    def __init__(
        self,
        make_manager: Callable[[ModelConfig], Any],
        read_memory: Callable[[], MemorySnapshot],
        fit_check: Callable[[str, int, MemorySnapshot, tuple[int, ...], int], Fit | None],
        first_port: int = 8081,
        idle_minutes: float = 10,
        port_free: Callable[[int], bool] | None = None,
        clock: Callable[[], float] = time.monotonic,
        wait_step: float = 2.0,
        outside: Callable[[Slot], list[str]] | None = None,
    ) -> None:
        self.outside = outside or (lambda slot: [])
        self.make_manager = make_manager
        self.read_memory = read_memory
        self.fit_check = fit_check
        self.first_port = first_port
        self.idle_minutes = idle_minutes
        self.port_free = port_free or (lambda p: True)
        self.clock = clock
        self.wait_step = wait_step
        self.slots: dict[str, Slot] = {}
        self._lock = asyncio.Lock()
        self._changed = asyncio.Condition()

    # ---------------------------------------------------------------- helpers
    def _port(self) -> int:
        used = {s.cfg.base_url for s in self.slots.values()}
        p = self.first_port
        while f"http://127.0.0.1:{p}/v1" in used or not self.port_free(p):
            p += 1
        return p

    def idle_own(self, exclude: str = "") -> list[Slot]:
        """iClaude's own models that nothing is using, least recently used first."""
        return sorted(
            (
                s
                for s in self.slots.values()
                if not s.shared and s.refs == 0 and s.model != exclude and not self.outside(s)
            ),  # another app connected to one of our servers makes it shared: not unloaded
            key=lambda s: s.last_used,
        )

    def busy_own(self) -> list[Slot]:
        return [s for s in self.slots.values() if not s.shared and s.refs > 0]

    def rss(self, mem: MemorySnapshot, pid: int | None) -> int:
        return next((p.rss for p in mem.servers if pid and p.pid == pid), 0)

    def plan(self, model: str, ctx: int) -> tuple[Fit | None, list[Slot]]:
        """The fit, and which idle models (if any) must be unloaded to get it."""
        mem = self.read_memory()
        idle = self.idle_own(exclude=model)
        fit: Fit | None = None
        for k in range(len(idle) + 1):
            evict = idle[:k]
            pids = tuple(p for p in (s.own_pid for s in evict) if p)
            fit = self.fit_check(model, ctx, mem, pids, sum(self.rss(mem, p) for p in pids))
            if fit is None or fit.level != "red":
                return fit, evict
        return fit, idle

    # --------------------------------------------------------------- acquire
    async def acquire(
        self, model: str, ctx: int, cfg_for: Callable[[int], ModelConfig], say: Say, timeout: float = 900
    ) -> Slot:
        """Get ``model`` loaded and hold it for one run. Call ``release`` when the run ends."""
        deadline = self.clock() + timeout
        told_wait = False
        while True:
            async with self._lock:
                slot = self.slots.get(model)
                if slot and slot.manager.status in ("ready", "loading"):
                    slot.refs += 1
                    slot.last_used = self.clock()
                    break
                if slot:  # stopped or failed earlier: forget it and load again
                    self.slots.pop(model, None)
                fit, evict = self.plan(model, ctx)
                if fit is None or fit.level != "red":
                    for s in evict:
                        await say(f"Unloading {short(s.model)} (idle) to make room…")
                        await self._stop(s)
                    cfg = cfg_for(self._port())
                    manager = self.make_manager(cfg)
                    slot = Slot(model, cfg, manager, refs=1, last_used=self.clock())
                    self.slots[model] = slot
                    await manager.start()
                    break
                busy = self.busy_own()
                if not busy:
                    raise PoolError(fit.message)
            if self.clock() > deadline:
                raise PoolError(f"Waited too long for memory. {fit.message}")
            if not told_wait:
                names = ", ".join(short(s.model) for s in busy)
                await say(f"Waiting for memory ({names} {'is' if len(busy) == 1 else 'are'} finishing)…")
                told_wait = True
            async with self._changed:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._changed.wait(), self.wait_step)
        await self._wait_ready(slot, say)
        return slot

    async def _wait_ready(self, slot: Slot, say: Say) -> None:
        started = self.clock()
        last = -10.0
        while slot.manager.status == "loading":
            waited = self.clock() - started
            if waited - last >= 5:
                await say(f"Loading {short(slot.model)}… {int(waited)} s")
                last = waited
            await asyncio.sleep(0.5)
        if slot.manager.status != "ready":
            self.release(slot.model)
            raise PoolError(slot.manager.detail or f"{short(slot.model)} did not start.")

    def release(self, model: str) -> None:
        slot = self.slots.get(model)
        if slot is None:
            return
        slot.refs = max(0, slot.refs - 1)
        slot.last_used = self.clock()
        asyncio.get_running_loop().create_task(self._notify())

    async def _notify(self) -> None:
        async with self._changed:
            self._changed.notify_all()

    # ---------------------------------------------------------------- unload
    async def _stop(self, slot: Slot) -> None:
        if slot.shared:  # another app's server: never stopped
            self.slots.pop(slot.model, None)
            return
        await slot.manager.stop()
        self.slots.pop(slot.model, None)

    async def unload(self, model: str) -> bool:
        async with self._lock:
            slot = self.slots.get(model)
            if slot is None or slot.refs > 0 or slot.shared or self.outside(slot):
                return False
            await self._stop(slot)
        await self._notify()
        return True

    async def reap_idle(self) -> list[str]:
        """Unload iClaude's own models that have been idle for longer than the limit."""
        limit = self.idle_minutes * 60
        gone = [s.model for s in self.idle_own() if self.clock() - s.last_used >= limit]
        for m in gone:
            await self.unload(m)
        return gone

    async def unload_idle_all(self) -> list[str]:
        gone = [s.model for s in self.idle_own()]
        for m in gone:
            await self.unload(m)
        return gone

    async def stop_all(self) -> None:
        for s in list(self.slots.values()):
            with contextlib.suppress(Exception):
                await self._stop(s)

    # ---------------------------------------------------------------- status
    def loaded(self) -> set[str]:
        return {m for m, s in self.slots.items() if s.manager.status in ("ready", "loading")}

    def status(self, mem: MemorySnapshot | None = None) -> list[dict[str, Any]]:
        now = self.clock()
        out = []
        for s in self.slots.values():
            out.append(
                {
                    "model": s.model,
                    "port": s.cfg.base_url.rsplit(":", 1)[-1].split("/")[0],
                    "shared": s.shared,
                    "state": s.manager.status,
                    "busy": s.refs > 0,
                    "refs": s.refs,
                    "idle_s": 0 if s.refs else int(now - s.last_used),
                    "rss_gb": round(self.rss(mem, s.own_pid) / 2**30, 1) if mem and s.own_pid else None,
                    "shared_with": self.outside(s),
                }
            )
        return out
