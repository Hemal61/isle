"""Other apps sharing models: detection, the pop-up choices, remembered answers, and never
touching a process iClaude didn't start."""

from __future__ import annotations

import asyncio
import os
from typing import Any

import pytest

from iclaude.config import ModelConfig, Paths, Settings
from iclaude.hardware import GB, MemorySnapshot, ModelProcess
from iclaude.models import KVParams, LocalModel
from iclaude.pool import ModelPool, Slot
from iclaude.providers import FakeProvider
from iclaude.providers.fake import say
from iclaude.router import Route
from iclaude.runtime import Runtime
from iclaude.sharing import app_name, port_clients

Q38 = "mlx-community/Qwen3.8-27B-4bit"
A3B = "mlx-community/Qwen3.6-35B-A3B-4bit"
BIG = "mlx-community/Big-4bit"


# ------------------------------------------------------------------ detection
def test_app_name_walks_up_to_a_known_app() -> None:
    procs = {
        11: (10, "/x/python /x/mlx_lm.server --model m --port 8080"),
        10: (1, "/opt/homebrew/.../Python tutor.py launch --no-browser"),
        21: (20, "/Applications/LM Studio.app/Contents/MacOS/lms-helper"),
        31: (30, "/usr/local/bin/some-server --port 9000"),
        30: (1, "/sbin/launchd"),
    }
    ps = lambda pid: procs.get(pid, (0, ""))  # noqa: E731
    assert app_name(11, ps) == "Pattern Tutor"
    assert app_name(21, ps) == "LM Studio"
    assert app_name(31, ps) == "some-server"
    assert app_name(99, ps) == "another app"


def test_port_clients_finds_other_processes_connected_to_our_server() -> None:
    lsof = (
        "p500\ncmlx_lm.server\nn127.0.0.1:8081->127.0.0.1:61000\n"  # our server's end
        f"p{os.getpid()}\ncpython3\nn127.0.0.1:61001->127.0.0.1:8081\n"  # iClaude itself
        "p700\ncCursor Helper\nn127.0.0.1:61002->127.0.0.1:8081\n"  # another app
    )
    clients = port_clients(8081, {500, os.getpid()}, lsof)
    assert [(c.pid, c.name) for c in clients] == [(700, "Cursor Helper")]


async def test_an_iclaude_server_another_app_uses_is_never_unloaded_automatically() -> None:
    class M:
        status, shared, detail = "ready", False, ""

        def own_pid(self) -> int:
            return 4242

        async def stop(self) -> None:
            raise AssertionError("must not stop a server another app is using")

    pool = ModelPool(
        lambda c: M(),
        lambda: MemorySnapshot(64 * GB, 48 * GB, 30 * GB),
        lambda *a: None,
        outside=lambda slot: ["Cursor"],
        clock=lambda: 10_000,
    )
    pool.slots["x"] = Slot("x", ModelConfig(base_url="http://127.0.0.1:8081/v1"), M(), refs=0, last_used=0)
    assert pool.idle_own() == []
    assert await pool.reap_idle() == [] and await pool.unload("x") is False
    assert pool.status()[0]["shared_with"] == ["Cursor"]


# ------------------------------------------------------------- the pop-ups
def mem(available: float, servers: list[ModelProcess]) -> MemorySnapshot:
    return MemorySnapshot(64 * GB, 48 * GB, int(available * GB), servers=servers)


@pytest.fixture
def rt(paths: Paths) -> Runtime:
    settings = Settings()
    settings.agent.sandbox = False
    r = Runtime(paths, settings, manage_model=False)
    r.sharing_checks = True
    r.app_name = lambda pid: "Pattern Tutor" if pid == 1 else "LM Studio"
    r.known_models = {
        A3B: LocalModel(A3B, "a3b", "hf", weights=20 * GB, kv=KVParams(10, 2, 256)),
        BIG: LocalModel(BIG, "big", "hf", weights=30 * GB, kv=KVParams(10, 2, 256)),
        Q38: LocalModel(Q38, "q38", "hf", weights=16 * GB, kv=KVParams(16, 4, 256)),
    }
    r.provider_factory = lambda cfg: FakeProvider([say(f"answer from {cfg.model}")])
    r._pool_fit = lambda model, ctx, m, pids, rss: _fit(r, model, ctx, m, pids, rss)  # type: ignore[method-assign]
    return r


def _fit(r: Runtime, model: str, ctx: int, m: MemorySnapshot, pids: tuple[int, ...], rss: int):
    from iclaude.models import check_fit

    lm = r.known_models[model]
    return check_fit(
        lm.weights,
        lm.kv,
        ctx,
        m,
        own_rss=rss,
        own_pids=pids,
        loaded_by=next((f"port {p.port}" for p in m.servers if p.model == model), ""),
    )


async def run_with_answers(rt: Runtime, plan: Route, answers: list[tuple[str, bool]]) -> list[dict[str, Any]]:
    chat = rt.store.create_chat("t")
    run = rt.start_run(chat, "hello", plan=plan)
    events: list[dict[str, Any]] = []
    while True:
        ev = await asyncio.wait_for(run.queue.get(), 5)
        if ev is None:
            break
        events.append(ev)
        if ev["type"] == "model_choice":
            choice, remember = answers.pop(0)
            assert rt.answer_choice(chat.id, ev["request_id"], choice, remember)
    return events


PT = ModelProcess(1, 15 * GB, "mlx_lm", Q38, 8080)


async def test_reusing_another_apps_model_asks_first_and_can_be_remembered(rt: Runtime) -> None:
    rt.read_memory = lambda: mem(25, [PT])
    plan = Route(Q38, "high effort", "effort_high")
    events = await run_with_answers(rt, plan, [("share", True)])
    ask = next(e for e in events if e["type"] == "model_choice")
    assert ask["kind"] == "foreign_model" and ask["app"] == "Pattern Tutor" and ask["held_gb"] == 15.0
    assert [o["id"] for o in ask["options"]][:2] == ["share", "wait"] and ask["options"][-1]["id"] == "cancel"
    assert any(e["type"] == "route" for e in events)  # it went ahead, sharing the model
    assert rt.settings.sharing_choices == {"Pattern Tutor": "share"}
    events2 = await run_with_answers(rt, plan, [])  # remembered: no pop-up this time
    assert not any(e["type"] == "model_choice" for e in events2) and any(
        e["type"] == "route" for e in events2
    )


async def test_tight_memory_offers_load_anyway_only_when_amber(rt: Runtime) -> None:
    other = ModelProcess(2, 15 * GB, "lmstudio", "something-else", 1234)
    rt.read_memory = lambda: mem(25, [PT])  # Pattern Tutor holds 15 GB: A3B needs ~25 of ~25 GB (amber)
    events = await run_with_answers(rt, Route(A3B, "tool-heavy task", "tool_heavy"), [("load_anyway", False)])
    ask = next(e for e in events if e["type"] == "model_choice")
    assert ask["kind"] == "tight_memory" and "load_anyway" in [o["id"] for o in ask["options"]]
    assert "never closes another app" in ask["text"]
    rt.read_memory = lambda: mem(20, [PT, other])
    events = await run_with_answers(rt, Route(BIG, "high effort", "effort_high"), [("smaller", False)])
    ask = next(e for e in events if e["type"] == "model_choice")
    ids = [o["id"] for o in ask["options"]]
    assert "load_anyway" not in ids and "smaller" in ids  # red: never offered "load anyway"
    route_ev = next(e for e in events if e["type"] == "route")
    assert route_ev["model"] != BIG and "smaller model" in route_ev["label"]


async def test_cancel_loads_nothing(rt: Runtime) -> None:
    rt.read_memory = lambda: mem(25, [PT])
    events = await run_with_answers(rt, Route(Q38, "x", "default"), [("cancel", False)])
    assert any(e["type"] == "error" and "Cancelled" in e["text"] for e in events)
    assert not rt.pool.slots


async def test_foreign_processes_are_never_signalled(rt: Runtime, monkeypatch) -> None:
    signalled: list[int] = []
    monkeypatch.setattr(os, "kill", lambda pid, sig: signalled.append(pid))
    monkeypatch.setattr(os, "killpg", lambda pid, sig: signalled.append(pid))
    rt.read_memory = lambda: mem(25, [PT])
    await run_with_answers(rt, Route(Q38, "x", "default"), [("share", False)])
    await rt.pool.unload_idle_all()
    await rt.pool.stop_all()
    await rt.shutdown()
    assert PT.pid not in signalled
