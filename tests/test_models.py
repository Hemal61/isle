"""Model discovery, the memory pre-flight check and swapping, with fake numbers (no GPU)."""

from __future__ import annotations

import json
from pathlib import Path

from iclaude.config import Paths, Settings
from iclaude.hardware import GB, MemorySnapshot, ModelProcess, parse_model_processes, parse_vm_stat
from iclaude.model_manager import ModelManager
from iclaude.models import KVParams, LocalModel, check_fit, kv_bytes, kv_params, need_bytes, scan_hf_cache
from iclaude.runtime import Runtime
from iclaude.storage import Chat

QWEN_HYBRID = {
    "model_type": "qwen3_5",
    "quantization": {"bits": 4},
    "text_config": {
        "num_hidden_layers": 8,
        "num_attention_heads": 24,
        "num_key_value_heads": 4,
        "head_dim": 256,
        "layer_types": ["linear_attention"] * 3
        + ["full_attention"]
        + ["linear_attention"] * 3
        + ["full_attention"],
        "max_position_embeddings": 262144,
    },
}
GEMMA = {
    "text_config": {
        "num_hidden_layers": 6,
        "num_attention_heads": 16,
        "num_key_value_heads": 8,
        "head_dim": 256,
        "num_global_key_value_heads": 2,
        "global_head_dim": 512,
        "sliding_window": 1024,
        "layer_types": ["sliding_attention"] * 5 + ["full_attention"],
    }
}


def mem(total=64, gpu=48, available=40, servers=()) -> MemorySnapshot:
    return MemorySnapshot(total * GB, gpu * GB, available * GB, servers=list(servers))


def test_kv_params_understand_hybrid_sliding_and_interval_layouts() -> None:
    q = kv_params(QWEN_HYBRID)
    assert (q.full_layers, q.full_kv_heads, q.full_head_dim, q.sliding_layers) == (2, 4, 256, 0)
    g = kv_params(GEMMA)
    assert (g.full_layers, g.full_kv_heads, g.full_head_dim) == (1, 2, 512)
    assert (g.sliding_layers, g.sliding_window) == (5, 1024)
    fai = kv_params(
        {
            "num_hidden_layers": 48,
            "num_attention_heads": 16,
            "num_key_value_heads": 2,
            "head_dim": 256,
            "full_attention_interval": 4,
        }
    )
    assert fai.full_layers == 12
    plain = kv_params({"num_hidden_layers": 10, "num_attention_heads": 8, "hidden_size": 1024})
    assert (plain.full_layers, plain.full_kv_heads, plain.full_head_dim) == (10, 8, 128)


def test_kv_bytes_formula() -> None:
    q = kv_params(QWEN_HYBRID)
    assert kv_bytes(q, 32768) == 2 * 2 * 4 * 256 * 32768 * 2  # only the 2 full-attention layers grow
    g = kv_params(GEMMA)
    # sliding layers stop growing at their 1024-token window
    assert kv_bytes(g, 65536) == 2 * 1 * 2 * 512 * 65536 * 2 + 2 * 5 * 8 * 256 * 1024 * 2
    assert need_bytes(10 * GB, KVParams(), 1000) == int(10 * GB * 1.10 + 2 * GB)


def test_fit_levels_and_advice() -> None:
    p = KVParams(full_layers=16, full_kv_heads=4, full_head_dim=256)
    assert check_fit(16 * GB, p, 32768, mem(available=40)).level == "green"
    assert check_fit(16 * GB, p, 32768, mem(available=23)).level == "amber"
    pt = ModelProcess(1, 15 * GB, "mlx_lm", "mlx-community/Qwen3.8-27B-4bit", 8080)
    red = check_fit(45 * GB, p, 32768, mem(available=40, servers=[pt]))
    assert red.level == "red"
    assert "Needs ~" in red.message and "available" in red.message and "Pattern Tutor" in red.message
    assert "smaller context" in red.message
    # iClaude's own server is stopped before a swap, so its memory counts as available
    own = ModelProcess(2, 20 * GB, "mlx_lm", "old", 8081)
    assert (
        check_fit(25 * GB, p, 8192, mem(available=15, servers=[own]), own_rss=20 * GB, own_pids=(2,)).level
        != "red"
    )
    assert check_fit(16 * GB, p, 8192, mem(available=1), loaded_by="x").level == "loaded"


def test_parse_vm_stat_and_processes() -> None:
    vm = (
        "Mach Virtual Memory Statistics: (page size of 16384 bytes)\n"
        "Pages free:  100.\nPages active: 999.\nPages inactive: 200.\nPages speculative: 50.\n"
        "Pages purgeable: 25.\n"
    )
    assert parse_vm_stat(vm) == (100 + 200 + 50 + 25) * 16384
    ps = (
        "  68197 15184720 /x/python /x/mlx_lm.server --model mlx-community/Qwen3.8-27B-4bit --host 127.0.0.1 "
        '--port 8080 --chat-template-args {"enable_thinking": false}\n'
        "  500 1000 /usr/bin/python3 tutor.py launch\n"
        "  77 2048 /opt/homebrew/bin/ollama runner --model /m/blob --port 51000\n"
    )
    procs = parse_model_processes(ps)
    assert [(p.kind, p.model, p.port) for p in procs] == [
        ("mlx_lm", "mlx-community/Qwen3.8-27B-4bit", 8080),
        ("ollama", "/m/blob", 51000),
    ]
    assert procs[0].rss == 15184720 * 1024


def test_scan_hf_cache_follows_symlinks(tmp_path: Path) -> None:
    repo = tmp_path / "models--mlx-community--Tiny-4bit"
    snap = repo / "snapshots" / "abc"
    blobs = tmp_path / "elsewhere"
    snap.mkdir(parents=True)
    blobs.mkdir()
    (blobs / "w1").write_bytes(b"x" * 3000)
    (snap / "model.safetensors").symlink_to(blobs / "w1")
    (snap / "config.json").write_text(json.dumps(QWEN_HYBRID))
    (tmp_path / "models--someone--NoWeights" / "snapshots" / "z").mkdir(parents=True)
    found = scan_hf_cache(tmp_path)
    assert [(m.id, m.weights, m.runnable, m.kv.full_layers) for m in found] == [
        ("mlx-community/Tiny-4bit", 3000, True, 2)
    ]


def make_rt(paths: Paths) -> Runtime:
    return Runtime(paths, Settings(), manage_model=True)


def chat_with(model: str, context: int = 0) -> Chat:
    return Chat("c1", "t", None, "/tmp", "ask", model=model, context=context)


def test_other_models_run_in_icaudes_own_server_never_on_8080(paths: Paths) -> None:
    rt = make_rt(paths)
    default = rt.model_cfg_for(chat_with(""))
    assert default.base_url == "http://127.0.0.1:8080/v1" and default.model == rt.settings.model.model
    other = rt.model_cfg_for(chat_with("mlx-community/Other-4bit", 16384))
    assert other.base_url == "http://127.0.0.1:8081/v1" and other.context_window == 16384
    assert other.command[-1] == "8081" and "mlx-community/Other-4bit" in other.command
    rt.known_models["llama3"] = LocalModel("llama3", "llama3", "ollama", base_url="http://127.0.0.1:11434/v1")
    served = rt.model_cfg_for(chat_with("llama3"))
    assert served.manage is False and served.base_url.endswith(":11434/v1")


async def test_red_preflight_blocks_the_load_without_stopping_anything(paths: Paths) -> None:
    from iclaude.pool import PoolError

    rt = make_rt(paths)
    big = "mlx-community/Huge-4bit"
    rt.known_models[big] = LocalModel(big, "Huge", "hf", weights=45 * GB, kv=KVParams(12, 2, 256))
    pt = ModelProcess(1, 15 * GB, "mlx_lm", "mlx-community/Qwen3.8-27B-4bit", 8080)
    rt.read_memory = lambda: mem(available=40, servers=[pt])
    said: list[str] = []

    async def say(t: str) -> None:
        said.append(t)

    started: list[str] = []
    rt._make_manager = lambda cfg: started.append(cfg.model)  # type: ignore[method-assign]
    rt.pool.make_manager = rt._make_manager
    try:
        await rt.pool.acquire(big, 32768, lambda port: rt.cfg_for_model(big, 32768, port), say)
    except PoolError as e:
        assert str(e).startswith("Needs ~")
    else:
        raise AssertionError("should not load")
    assert started == [] and not rt.pool.slots and not said


async def test_model_manager_refuses_another_apps_different_model(paths: Paths, monkeypatch) -> None:
    cfg = Settings().model
    mm = ModelManager(cfg, paths.logs, served=lambda port: "mlx-community/Something-Else")

    async def up() -> bool:
        return True

    monkeypatch.setattr(mm, "_reachable", up)
    await mm.start()
    assert mm.status == "error" and "won't send it a different model" in mm.detail
    same = ModelManager(cfg, paths.logs, served=lambda port: cfg.model)
    monkeypatch.setattr(same, "_reachable", up)
    await same.start()
    assert same.status == "ready" and same.shared


def test_chat_model_columns_are_migrated(paths: Paths) -> None:
    import sqlite3

    from iclaude.storage import Store

    conn = sqlite3.connect(paths.db)
    conn.executescript(
        "CREATE TABLE chats (id TEXT PRIMARY KEY, title TEXT NOT NULL, project_id TEXT,"
        " workdir TEXT NOT NULL,"
        " mode TEXT NOT NULL, summary TEXT NOT NULL DEFAULT '', context_start INTEGER NOT NULL DEFAULT 0,"
        " todos TEXT NOT NULL DEFAULT '[]', created REAL NOT NULL, updated REAL NOT NULL);"
        "INSERT INTO chats (id,title,workdir,mode,created,updated) VALUES ('old','Old','/tmp','ask',1,1);"
    )
    conn.commit()
    conn.close()
    store = Store(paths)
    c = store.get_chat("old")
    assert c is not None and c.model == "" and c.context == 0
    store.update_chat("old", model="m", context=8192, effort="high")
    c = store.get_chat("old")
    assert c is not None and (c.model, c.context, c.effort) == ("m", 8192, "high")


def test_meter_updates_are_saved_without_reordering_chats(paths: Paths) -> None:
    from iclaude.storage import Store

    store = Store(paths)
    a = store.create_chat("a")
    store.create_chat("b")
    before = [c.id for c in store.list_chats()]
    store.update_chat(a.id, ctx_used=500, ctx_window=8192)
    assert [c.id for c in store.list_chats()] == before
    c = store.get_chat(a.id)
    assert c is not None and (c.ctx_used, c.ctx_window) == (500, 8192)


def test_every_catalog_model_has_a_sourced_comparison_line() -> None:
    from iclaude.model_compare import comparison
    from iclaude.models import CATALOG

    for c in CATALOG:
        comp = comparison(c.repo)
        assert comp is not None, c.repo
        assert comp["source"].startswith("https://") and comp["tier"]
        if comp["benchmark"]:
            assert comp["score"]
    assert comparison("someone/unknown-model") is None


def _fake_repo(hub: Path, repo: str, shards_present: list[str]) -> Path:
    d = hub / ("models--" + repo.replace("/", "--"))
    snap, blobs = d / "snapshots" / "abc", d / "blobs"
    snap.mkdir(parents=True)
    blobs.mkdir()
    (snap / "config.json").write_text(json.dumps(QWEN_HYBRID))
    index = {
        "weight_map": {"a.w": "model-00001-of-00002.safetensors", "b.w": "model-00002-of-00002.safetensors"}
    }
    (snap / "model.safetensors.index.json").write_text(json.dumps(index))
    for i, name in enumerate(shards_present):
        (blobs / f"blob{i}").write_bytes(b"x" * 1000)
        (snap / name).symlink_to(blobs / f"blob{i}")
    (blobs / "blobX.incomplete").write_bytes(b"x" * 500)  # an interrupted download
    return snap


def test_paused_downloads_are_not_models_and_auto_never_uses_them(
    tmp_path: Path, paths: Paths, monkeypatch
) -> None:
    from iclaude.models import partial_downloads

    repo = "mlx-community/Qwen3.6-35B-A3B-4bit"
    snap = _fake_repo(tmp_path, repo, ["model-00001-of-00002.safetensors"])
    assert scan_hf_cache(tmp_path) == []  # one of two weight files: not usable yet
    assert partial_downloads(tmp_path, set()) == {repo: 1500}

    monkeypatch.setenv("HF_HUB_CACHE", str(tmp_path))
    rt = Runtime(paths, Settings(), manage_model=False)
    assert all(c.id != repo for c in rt.candidates(32768))
    assert rt.plan_route(None, "Fix the failing test in app.py").model != repo

    (tmp_path / ("models--" + repo.replace("/", "--")) / "blobs" / "blob9").write_bytes(b"y" * 1000)
    (snap / "model-00002-of-00002.safetensors").symlink_to(snap.parent.parent / "blobs" / "blob9")
    done = scan_hf_cache(tmp_path)
    assert [m.id for m in done] == [repo]
    assert partial_downloads(tmp_path, {repo}) == {}
