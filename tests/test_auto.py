"""Auto mode: routing choices, the model pool (LRU, busy models, waiting, idle unload), no thrash,
switching models between runs when pictures appear, and never stopping another app's server."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from iclaude.config import ModelConfig, Paths, Settings
from iclaude.hardware import GB, MemorySnapshot
from iclaude.models import Fit, LocalModel
from iclaude.pool import ModelPool, PoolError
from iclaude.providers import FakeProvider
from iclaude.providers.fake import say
from iclaude.router import Candidate, Task, route, traits_for

Q38 = "mlx-community/Qwen3.8-27B-4bit"
A3B = "mlx-community/Qwen3.6-35B-A3B-4bit"
G26 = "mlx-community/gemma-4-26b-a4b-it-4bit"
OSS = "mlx-community/gpt-oss-20b-MXFP4-Q8"


def cand(
    mid: str, loaded: bool = False, fit: str = "green", vision_ok: bool = False, **over: Any
) -> Candidate:
    return Candidate(mid, loaded, fit, traits_for(mid, {mid: over} if over else {}, vision_ok))


# ------------------------------------------------------------------- routing
def test_routing_rules() -> None:
    pool = [cand(Q38, loaded=True), cand(A3B), cand(G26, vision_ok=True), cand(OSS, loaded=True)]
    assert route(Task("Look at this", images=True), pool).model == G26
    r = route(Task("Design the architecture for a sync engine", effort="high"), pool)
    assert r.model == Q38 and r.reason == "high effort"
    r = route(Task("Fix the failing test in parser.py and run the tests"), pool)
    assert r.model == A3B and r.reason == "tool-heavy task"
    r = route(Task("thanks!"), pool)
    assert r.model in (Q38, OSS) and pool[[c.id for c in pool].index(r.model)].loaded  # fastest loaded
    assert route(Task("hi", effort="low"), pool).model == OSS  # gpt-oss: fastest of the loaded ones
    assert route(Task("search the docs folder", subagent=True), pool).model in (A3B, OSS)
    long_task = Task("continue", tokens=60_000)
    assert route(long_task, pool).model != OSS  # gpt-oss has the smallest context (131K)


def test_pictures_without_a_vision_model_fall_back_with_a_note() -> None:
    r = route(Task("What's in this?", images=True), [cand(Q38, loaded=True), cand(G26, vision_ok=False)])
    assert not r.vision and "text found in the pictures" in r.reason


def test_red_models_are_never_chosen_and_nothing_fits_gives_none() -> None:
    assert route(Task("hard", effort="max"), [cand(Q38, fit="red"), cand(OSS, loaded=True)]).model == OSS
    assert route(Task("x"), [cand(Q38, fit="red")]) is None


LONG_Q = (
    "Tell me about the history of tea: where it was first grown, how it spread along the trade routes, "
    "and how drinking customs changed in each place it reached over the centuries."
)


def test_no_thrash_small_gain_keeps_the_loaded_model() -> None:
    loaded = cand(OSS, loaded=True)  # balanced score 3+5 = 8
    slightly_better = cand("someone/model", strength=4, speed=5, agentic=True)  # 9, minus switch penalty
    r = route(Task(LONG_Q), [loaded, slightly_better])
    assert r.model == OSS
    clearly_better = cand("someone/big", strength=5, speed=5, agentic=True)
    assert route(Task(LONG_Q), [loaded, clearly_better]).model == "someone/big"


def test_routing_table_is_configurable() -> None:
    pool = [cand(Q38, loaded=True), cand(A3B)]
    cfg = {"rules": [{"if": "tool_heavy", "prefer": "strongest", "label": "mine"}], "switch_penalty": 0}
    assert route(Task("fix the bug"), pool, cfg).model == Q38


# ---------------------------------------------------------------------- pool
class FakeManager:
    pid = 100

    def __init__(self, cfg: ModelConfig, shared: bool = False, slow: int = 0) -> None:
        self.cfg, self.shared, self.slow = cfg, shared, slow
        self.status, self.detail = "off", ""
        self.stopped = 0
        FakeManager.pid += 1
        self._pid = FakeManager.pid

    async def start(self) -> None:
        self.status = "loading" if self.slow else "ready"
        if self.slow:
            asyncio.get_running_loop().call_later(self.slow / 100, lambda: setattr(self, "status", "ready"))

    async def stop(self) -> None:
        assert not self.shared, "never stop another app's server"
        self.stopped += 1
        self.status = "off"

    def own_pid(self) -> int | None:
        return None if self.shared else self._pid


SIZES = {"A": 20, "B": 15, "C": 20, "PT": 15}


class World:
    """A fake Mac with a 40 GB budget. A model fits if its size fits beside the loaded ones."""

    def __init__(self, budget: int = 40) -> None:
        self.budget = budget
        self.t = 0.0
        self.pool: ModelPool | None = None
        self.said: list[str] = []
        self.made: dict[str, FakeManager] = {}

    def clock(self) -> float:
        return self.t

    def memory(self) -> MemorySnapshot:
        return MemorySnapshot(64 * GB, self.budget * GB, self.budget * GB)

    def fit(self, model: str, ctx: int, mem: MemorySnapshot, pids: tuple[int, ...], rss: int) -> Fit:
        assert self.pool is not None
        used = sum(SIZES[s.model] for s in self.pool.slots.values() if not s.shared and s.own_pid not in pids)
        ok = SIZES[model] <= self.budget - used
        return Fit(
            "green" if ok else "red", SIZES[model], self.budget - used, "fits" if ok else "Needs more memory"
        )

    def make(self, cfg: ModelConfig) -> FakeManager:
        m = FakeManager(cfg, shared=cfg.model == "PT")
        self.made[cfg.model] = m
        return m

    async def say(self, text: str) -> None:
        self.said.append(text)


@pytest.fixture
def world() -> World:
    w = World()
    w.pool = ModelPool(w.make, w.memory, w.fit, clock=w.clock, idle_minutes=10, wait_step=0.01)
    return w


def cfg_for(model: str):
    return lambda port: ModelConfig(model=model, base_url=f"http://127.0.0.1:{port}/v1")


async def take(w: World, model: str) -> None:
    assert w.pool is not None
    await w.pool.acquire(model, 8192, cfg_for(model), w.say)


async def test_lru_eviction_of_idle_models(world: World) -> None:
    pool = world.pool
    await take(world, "A")
    world.t = 1
    pool.release("A")
    await take(world, "B")
    world.t = 2
    pool.release("B")  # A idle since t=1, B since t=2: A is least recently used
    await take(world, "C")  # 20 GB: needs one of them gone
    assert set(pool.slots) == {"B", "C"} and world.made["A"].stopped == 1
    assert any("Unloading A" in s for s in world.said)
    assert {p for p in (8081, 8082)} >= {
        int(s.cfg.base_url.split(":")[-1].split("/")[0]) for s in pool.slots.values()
    }


async def test_a_busy_model_is_never_evicted_and_the_task_waits(world: World) -> None:
    pool = world.pool
    await take(world, "A")  # busy (not released)
    await take(world, "B")  # busy too: 35 of 40 GB
    waiter = asyncio.create_task(take(world, "C"))
    await asyncio.sleep(0.05)
    assert not waiter.done() and "C" not in pool.slots
    assert world.made["A"].stopped == 0 and world.made["B"].stopped == 0
    assert any(s.startswith("Waiting for memory (A, B are finishing)") for s in world.said)
    pool.release("A")  # A finishes: it becomes idle, so it can now be unloaded
    await asyncio.wait_for(waiter, 2)
    assert "C" in pool.slots and world.made["A"].stopped == 1 and pool.slots["B"].refs == 1


async def test_nothing_busy_and_no_room_fails_clearly(world: World) -> None:
    world.budget = 10
    with pytest.raises(PoolError, match="Needs more memory"):
        await take(world, "A")
    assert not world.pool.slots


async def test_idle_models_unload_after_the_limit_and_shared_ones_never(world: World) -> None:
    pool = world.pool
    await take(world, "PT")  # Pattern Tutor's server: shared
    await take(world, "B")
    pool.release("PT")
    pool.release("B")
    world.t = 9 * 60
    assert await pool.reap_idle() == []
    world.t = 11 * 60
    assert await pool.reap_idle() == ["B"]
    assert "PT" in pool.slots and world.made["PT"].status == "ready"
    assert await pool.unload("PT") is False  # can't unload another app's model
    await pool.unload_idle_all()
    await pool.stop_all()  # shutting down iClaude leaves the shared server running
    assert world.made["PT"].status == "ready"


async def test_a_loaded_model_is_reused_not_reloaded(world: World) -> None:
    await take(world, "A")
    world.pool.release("A")
    await take(world, "A")
    assert world.pool.slots["A"].refs == 1 and len([m for m in world.made if m == "A"]) == 1


# ----------------------------------------------------- runtime: switching models
async def test_pictures_mid_conversation_switch_to_a_vision_model_with_context(
    paths: Paths, monkeypatch
) -> None:
    from iclaude import runtime as rtmod
    from iclaude.runtime import Runtime

    monkeypatch.setattr(rtmod, "vision_available", lambda: True)
    settings = Settings()
    settings.agent.sandbox = False
    rt = Runtime(paths, settings, manage_model=False)
    rt.known_models = {
        A3B: LocalModel(A3B, "a3b", "hf"),
        G26: LocalModel(G26, "gemma", "hf"),
    }
    provs = {
        Q38: FakeProvider([say("default")]),
        A3B: FakeProvider([say("Fixed it.")]),
        G26: FakeProvider([say("I see a cat.")]),
    }
    rt.provider_factory = lambda cfg: provs[cfg.model]
    chat = rt.store.create_chat("t")

    async def finish(text: str, images: bool) -> None:
        plan = rt.plan_route(rt.store.get_chat(chat.id), text, images=images)
        parts = (
            [{"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}] if images else None
        )
        run = rt.start_run(rt.store.get_chat(chat.id), text, parts, None, plan)
        await run.task

    await finish("Fix the failing test in app.py and run the tests", images=False)
    await finish("What is in this picture?", images=True)
    msgs = rt.store.messages(chat.id)
    vias = [m.get("via") for m in msgs if m["role"] == "assistant"]
    assert vias[0].startswith("Auto → Qwen3.6-35B-A3B") and vias[1].startswith("Auto → gemma-4-26b-a4b-it")
    seen = provs[G26].requests[0]
    assert any("Fix the failing test" in str(m.get("content")) for m in seen)  # context carried over
    assert isinstance(seen[-1]["content"], list)  # the picture itself went to the vision model
    assert all(s.refs == 0 for s in rt.pool.slots.values())  # both runs released their model
    routes = rt.store.stats()["routes"]
    assert {r["model"] for r in routes} == {A3B, G26}


async def test_manual_choice_overrides_auto(paths: Paths) -> None:
    from iclaude.runtime import Runtime

    rt = Runtime(paths, Settings(), manage_model=False)
    chat = rt.store.create_chat("t")
    rt.store.update_chat(chat.id, model=OSS)
    r = rt.plan_route(rt.store.get_chat(chat.id), "Fix the failing tests")
    assert (r.model, r.rule) == (OSS, "manual") and rt.label_for(r).startswith("gpt-oss-20b")
