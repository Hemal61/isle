"""Speculative decoding: Isle's own servers use a downloaded draft model, and nothing else changes."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

from isle import runtime as runtime_mod
from isle.config import ModelConfig, Paths, Settings
from isle.hardware import parse_model_processes
from isle.model_manager import ModelManager
from isle.models import DRAFTERS, local_drafter, scan_hf_cache
from isle.runtime import Runtime

QWEN = "mlx-community/Qwen3.8-27B-4bit"
DRAFT = DRAFTERS[QWEN]


def snapshot(hub: Path, repo: str, config: dict[str, Any], weights: bool = True) -> Path:
    snap = hub / ("models--" + repo.replace("/", "--")) / "snapshots" / "abc"
    snap.mkdir(parents=True)
    (snap / "config.json").write_text(json.dumps(config))
    if weights:
        (snap / "model.safetensors").write_bytes(b"x" * 100)
    return snap


# ------------------------------------------------------------------ the cache
def test_drafter_found_only_when_fully_downloaded(tmp_path: Path) -> None:
    assert local_drafter(QWEN, tmp_path) is None
    assert local_drafter("someone/Other", tmp_path) is None
    snapshot(tmp_path, DRAFT, {"model_type": "qwen3_5_mtp"}, weights=False)
    assert local_drafter(QWEN, tmp_path) is None  # a paused download isn't usable
    (
        next((tmp_path / f"models--{DRAFT.replace('/', '--')}" / "snapshots").glob("*")) / "model.safetensors"
    ).write_bytes(b"x")
    assert local_drafter(QWEN, tmp_path) == DRAFT


def test_drafters_never_show_up_as_chat_models(tmp_path: Path) -> None:
    snapshot(tmp_path, DRAFT, {"model_type": "qwen3_5_mtp", "quantization": {"bits": 4}})
    snapshot(tmp_path, "someone/Unknown-MTP", {"model_type": "qwen3_5_mtp"})
    snapshot(tmp_path, "mlx-community/Tiny-4bit", {"model_type": "qwen3", "quantization": {"bits": 4}})
    assert [m.id for m in scan_hf_cache(tmp_path)] == ["mlx-community/Tiny-4bit"]


def test_mlx_vlm_servers_are_recognised_with_their_model_and_port() -> None:
    ps = (
        "101 2048 /Users/h/Projects/iclaude/.venv/bin/python -m mlx_vlm.server --model "
        f"{QWEN} --draft-model {DRAFT} --host 127.0.0.1 --port 8081\n"
        f"102 2048 /Users/h/.local/bin/mlx_lm.server --model {QWEN} --port 8080\n"
    )
    procs = parse_model_processes(ps)
    assert [(p.kind, p.model, p.port) for p in procs] == [("mlx_lm", QWEN, 8081), ("mlx_lm", QWEN, 8080)]


# ------------------------------------------------------------------ the command line
@pytest.fixture
def rt(paths: Paths, monkeypatch: pytest.MonkeyPatch) -> Runtime:
    monkeypatch.setattr(runtime_mod, "vision_available", lambda: True)
    r = Runtime(paths, Settings(), manage_model=True)
    r.find_drafter = lambda repo: DRAFTERS.get(repo)
    return r


def test_own_server_runs_mlx_vlm_with_the_drafter(rt: Runtime) -> None:
    cfg = rt.cfg_for_model(QWEN, 32768)  # the configured model, started by Isle when nothing serves it
    assert cfg.command[:3] == [sys.executable, "-m", "mlx_vlm.server"]
    assert cfg.command[-2:] == ["--draft-model", DRAFT]
    assert cfg.command[3:5] == ["--model", QWEN] and "--port" in cfg.command
    assert cfg.draft_model == DRAFT
    again = rt.with_drafter(cfg, QWEN)
    assert again.command.count("--draft-model") == 1


def test_swap_server_gets_the_drafter_too(rt: Runtime) -> None:
    rt.settings.model = rt.settings.model.model_copy(update={"model": "mlx-community/Other-4bit"})
    cfg = rt.cfg_for_model(QWEN, 8192, port=8082)
    assert cfg.command[1:3] == ["-m", "mlx_vlm.server"] and cfg.command[-2:] == ["--draft-model", DRAFT]
    assert cfg.base_url == "http://127.0.0.1:8082/v1"


def test_no_drafter_no_change(rt: Runtime, monkeypatch: pytest.MonkeyPatch) -> None:
    base = rt.settings.model
    rt.find_drafter = lambda repo: None
    assert rt.with_drafter(base, QWEN).command == base.command
    rt.find_drafter = lambda repo: DRAFTERS.get(repo)
    monkeypatch.setattr(runtime_mod, "vision_available", lambda: False)  # mlx-vlm not installed
    assert rt.with_drafter(base, QWEN).command == base.command


def test_switched_off_unmanaged_and_custom_commands_are_left_alone(rt: Runtime) -> None:
    base = rt.settings.model
    off = base.model_copy(update={"speculative": False})
    assert rt.with_drafter(off, QWEN).command == base.command
    shared = base.model_copy(update={"manage": False})  # another app's server (e.g. Pattern Tutor)
    assert rt.with_drafter(shared, QWEN).draft_model == ""
    custom = base.model_copy(update={"command": ["/opt/my-server", "--model", QWEN]})
    assert rt.with_drafter(custom, QWEN).command == ["/opt/my-server", "--model", QWEN]


# ------------------------------------------------------------------ starting the server
class FakeProc:
    pid = 4242
    returncode = None

    def poll(self) -> None:
        return None


async def test_server_starts_offline_and_is_ready_only_once_it_answers(
    paths: Paths, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    seen: dict[str, Any] = {}

    def popen(cmd: list[str], **kw: Any) -> FakeProc:
        seen["cmd"], seen["env"] = cmd, kw.get("env") or {}
        return FakeProc()

    monkeypatch.setattr("isle.model_manager.subprocess.Popen", popen)
    exe = tmp_path / "server"
    exe.write_text("")
    cfg = ModelConfig(command=[str(exe), "--port", "8099"], base_url="http://127.0.0.1:8099/v1")
    cfg = cfg.model_copy(update={"draft_model": DRAFT})
    mm = ModelManager(cfg, paths.logs, served=lambda port: None)
    up = {"listed": False, "answers": 0}

    async def reachable() -> bool:
        return up["listed"]

    async def answers() -> bool:
        up["answers"] += 1
        return up["answers"] >= 3  # 503 twice while the weights load

    monkeypatch.setattr(mm, "_reachable", reachable)
    monkeypatch.setattr(mm, "_answers", answers)
    monkeypatch.setattr("isle.model_manager.asyncio.sleep", _no_sleep)
    await mm.start()
    assert seen["env"].get("HF_HUB_OFFLINE") == "1"
    up["listed"] = True
    assert mm._task is not None
    await mm._task
    assert mm.status == "ready" and up["answers"] == 3
    assert "draft model" in mm.detail and mm.info()["draft_model"] == DRAFT


_real_sleep = __import__("asyncio").sleep


async def _no_sleep(_: float) -> None:
    await _real_sleep(0)


def test_auto_never_routes_to_a_drafter(paths: Paths) -> None:
    """Regression: Auto picked the MTP drafter for short messages because it looked like a small model."""
    from isle.models import KVParams, LocalModel, is_drafter

    r = Runtime(paths, Settings(), manage_model=False)
    r.known_models = {
        DRAFT: LocalModel(DRAFT, "Qwen3.8-27B-MTP-4bit", "hf", "/x", 247_000_000, KVParams()),
        QWEN: LocalModel(QWEN, "Qwen3.8-27B-4bit", "hf", "/y", 16_000_000_000, KVParams()),
    }
    ids = [c.id for c in r.candidates(8192)]
    assert DRAFT not in ids and QWEN in ids
    for short in ("hi", "thanks!", "what time is it?"):
        assert not is_drafter(r.plan_route(None, short).model)  # type: ignore[arg-type]
    assert is_drafter("someone/Other-27B-MTP-8bit") and not is_drafter("mlx-community/Qwen3.8-27B-4bit")
