"""Local models: find them, check they fit in memory before loading, and download on request.

Fit check (before anything loads):
    need = (weights + KV cache) × 1.10 + 2 GB
    KV cache = 2 × layers × kv_heads × head_dim × context × 2 bytes, counted per layer type:
      full attention grows with the context, sliding-window layers stop at their window, and
      linear-attention layers (Qwen3.5/3.6 style) keep a small fixed state, so they add nothing.
    available = the smaller of (GPU limit − other model servers) and (memory free right now),
      plus Isle's own server if it is the one being swapped out.
    green: need ≤ 80% of available · amber: ≤ 100% · red: more (blocked).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import signal
import subprocess
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import httpx

from .hardware import GB, MemorySnapshot

KV_BYTES = 2  # fp16 cache
OVERHEAD = 1.10
FIXED_GB = 2.0


# --------------------------------------------------------------------- estimates
@dataclass
class KVParams:
    full_layers: int = 0
    full_kv_heads: int = 0
    full_head_dim: int = 0
    sliding_layers: int = 0
    sliding_kv_heads: int = 0
    sliding_head_dim: int = 0
    sliding_window: int = 0
    max_context: int = 0


def kv_params(config: dict[str, Any]) -> KVParams:
    c = config.get("text_config") or config
    layers = int(c.get("num_hidden_layers") or c.get("n_layer") or 0)
    heads = int(c.get("num_attention_heads") or 1)
    kvh = int(c.get("num_key_value_heads") or heads)
    hd = int(c.get("head_dim") or (int(c.get("hidden_size") or 0) // max(heads, 1)))
    types = list(c.get("layer_types") or [])
    if not types:
        fai = int(c.get("full_attention_interval") or 0)
        if fai > 1:
            types = ["full_attention" if (i + 1) % fai == 0 else "linear_attention" for i in range(layers)]
        else:
            types = ["full_attention"] * layers
    full = sum(1 for t in types if t in ("full_attention", "attention", "global"))
    sliding = sum(1 for t in types if "sliding" in t or t == "local")
    return KVParams(
        full_layers=full,
        full_kv_heads=int(c.get("num_global_key_value_heads") or kvh),
        full_head_dim=int(c.get("global_head_dim") or hd),
        sliding_layers=sliding,
        sliding_kv_heads=kvh,
        sliding_head_dim=hd,
        sliding_window=int(c.get("sliding_window") or 0),
        max_context=int(c.get("max_position_embeddings") or 0),
    )


def kv_bytes(p: KVParams, context: int) -> int:
    full = 2 * p.full_layers * p.full_kv_heads * p.full_head_dim * context * KV_BYTES
    win = min(context, p.sliding_window) if p.sliding_window else context
    sliding = 2 * p.sliding_layers * p.sliding_kv_heads * p.sliding_head_dim * win * KV_BYTES
    return full + sliding


def need_bytes(weights: int, p: KVParams, context: int) -> int:
    return int((weights + kv_bytes(p, context)) * OVERHEAD + FIXED_GB * GB)


@dataclass
class Fit:
    level: str  # green / amber / red / loaded
    need_gb: float
    available_gb: float
    message: str


def check_fit(
    weights: int,
    p: KVParams,
    context: int,
    mem: MemorySnapshot,
    own_rss: int = 0,
    own_pids: tuple[int, ...] = (),
    loaded_by: str = "",
) -> Fit:
    """Will this model at this context fit right now? ``own_rss`` is Isle's own server,
    which is stopped before a swap, so its memory counts as available."""
    need = need_bytes(weights, p, context)
    if loaded_by:
        return Fit(
            "loaded", round(need / GB, 1), 0, f"Already loaded by {loaded_by}: no extra memory needed."
        )
    others = [s for s in mem.servers if s.pid not in own_pids]
    others_rss = sum(s.rss for s in others)
    budget = min(mem.gpu_limit - others_rss, mem.available + own_rss)
    budget = max(budget, 0)
    n, a = need / GB, budget / GB
    if need <= 0.8 * budget:
        return Fit("green", round(n, 1), round(a, 1), f"Fits: needs ~{n:.0f} GB of ~{a:.0f} GB available.")
    if need <= budget:
        return Fit(
            "amber",
            round(n, 1),
            round(a, 1),
            f"Tight: needs ~{n:.0f} GB of ~{a:.0f} GB. Other apps may slow down.",
        )
    tips = []
    if p.full_layers and context > 8192:
        tips.append("a smaller context")
    tips.append("a smaller quant")
    if any(s.kind == "mlx_lm" for s in others):
        tips.append("closing Pattern Tutor (its model is using memory)")
    elif others:
        tips.append("stopping the other model server")
    if need > mem.gpu_limit:
        tips.append("raising macOS's GPU memory limit (iogpu.wired_limit_mb)")
    return Fit(
        "red", round(n, 1), round(a, 1), f"Needs ~{n:.0f} GB, ~{a:.0f} GB available. Try: {' / '.join(tips)}."
    )


# ---------------------------------------------------------------------- catalog
@dataclass
class CatalogEntry:
    repo: str
    label: str
    note: str
    weights: int  # bytes of .safetensors
    kv: KVParams
    vision: bool = False


def _kv(
    full: int, fkvh: int, fhd: int, sl: int = 0, skvh: int = 0, shd: int = 0, win: int = 0, mx: int = 262144
):
    return KVParams(full, fkvh, fhd, sl, skvh, shd, win, mx)


# Sizes and attention layouts read from each repo's files on Hugging Face (checked 2026-12-01).
CATALOG: list[CatalogEntry] = [
    CatalogEntry(
        "mlx-community/Qwen3.8-27B-4bit",
        "Qwen3.8 27B",
        "Current default. Strong all-round agent.",
        16_054_541_349,
        _kv(16, 4, 256),
        vision=True,
    ),
    CatalogEntry(
        "mlx-community/Qwen3.6-35B-A3B-4bit",
        "Qwen3.6 35B-A3B",
        "Fast mixture-of-experts. Good for agents.",
        20_402_204_271,
        _kv(10, 2, 256),
        vision=True,
    ),
    CatalogEntry(
        "mlx-community/Qwen3.6-27B-4bit",
        "Qwen3.6 27B",
        "Strong at coding.",
        16_054_541_599,
        _kv(16, 4, 256),
        vision=True,
    ),
    CatalogEntry(
        "mlx-community/gemma-4-31b-it-4bit",
        "Gemma 4 31B",
        "General reasoning and vision.",
        18_412_016_676,
        _kv(10, 4, 512, 50, 16, 256, 1024),
        vision=True,
    ),
    CatalogEntry(
        "mlx-community/gemma-4-26b-a4b-it-4bit",
        "Gemma 4 26B-A4B",
        "Fast mixture-of-experts.",
        15_341_205_776,
        _kv(5, 2, 512, 25, 8, 256, 1024),
        vision=True,
    ),
    CatalogEntry(
        "mlx-community/gpt-oss-20b-MXFP4-Q8",
        "gpt-oss 20B",
        "Light and quick reasoning.",
        12_076_207_568,
        _kv(12, 8, 64, 12, 8, 64, 128, 131072),
    ),
    CatalogEntry(
        "mlx-community/Qwen3-Coder-Next-4bit",
        "Qwen3-Coder-Next 80B-A3B",
        "Best coder here, but very large.",
        44_844_286_500,
        _kv(12, 2, 256),
    ),
]


# --------------------------------------------------------------------- discovery
@dataclass
class LocalModel:
    id: str  # what the server is asked for (repo id, path or tag)
    name: str
    source: str  # hf / lmstudio / ollama / server
    path: str = ""
    weights: int = 0
    kv: KVParams = field(default_factory=KVParams)
    runnable: bool = True  # Isle can start it with mlx_lm.server
    base_url: str = ""  # for models served by another app
    note: str = ""

    def to_json(self) -> dict[str, Any]:
        d = asdict(self)
        d["size_gb"] = round(self.weights / GB, 1)
        d.pop("kv")
        d["max_context"] = self.kv.max_context
        return d


def _weights(folder: Path) -> int:
    total = 0
    for f in folder.glob("*.safetensors"):
        with contextlib.suppress(OSError):
            total += f.stat().st_size  # follows the cache's symlinks to the real blobs
    return total


def _read_config(folder: Path) -> dict[str, Any] | None:
    try:
        return json.loads((folder / "config.json").read_text())
    except (OSError, json.JSONDecodeError):
        return None


def weights_complete(snap: Path) -> bool:
    """Every weight file is fully downloaded. A paused or interrupted download is not a model yet."""
    index = snap / "model.safetensors.index.json"
    if index.exists():
        try:
            needed = set(json.loads(index.read_text()).get("weight_map", {}).values())
        except (OSError, json.JSONDecodeError):
            return False
        return bool(needed) and all((snap / f).is_file() for f in needed)  # is_file follows the blob link
    return any(f.is_file() for f in snap.glob("*.safetensors"))


# Small "draft" models for speculative decoding: the drafter guesses a few tokens ahead and the
# big model checks them all in one pass, so replies come faster with the same answers. A drafter
# is not a model on its own, so it never shows up in the model list. They run in mlx-vlm's server.
DRAFTERS: dict[str, str] = {
    "mlx-community/Qwen3.8-27B-4bit": "mlx-community/Qwen3.8-27B-MTP-4bit",
    "mlx-community/Qwen3.8-27B-8bit": "mlx-community/Qwen3.8-27B-MTP-8bit",
}
DRAFTER_REPOS = set(DRAFTERS.values())


def is_drafter(model_id: str) -> bool:
    """A draft model (MTP head and the like): never a chat model, never an Auto pick."""
    name = model_id.split("/")[-1].lower()
    return model_id in DRAFTER_REPOS or "-mtp-" in name or name.endswith("-mtp")


def default_hub() -> Path:
    return Path(os.environ.get("HF_HUB_CACHE") or Path.home() / ".cache" / "huggingface" / "hub")


def local_drafter(repo: str, hub: Path | None = None) -> str | None:
    """The drafter for ``repo`` if it is fully downloaded (never downloads anything)."""
    drafter = DRAFTERS.get(repo)
    if drafter is None:
        return None
    snaps = (hub or default_hub()) / ("models--" + drafter.replace("/", "--")) / "snapshots"
    return drafter if any(weights_complete(s) for s in snaps.glob("*")) else None


def scan_hf_cache(hub: Path) -> list[LocalModel]:
    """Fully downloaded models only (see ``partial_downloads`` for paused ones)."""
    out = []
    for repo_dir in sorted(hub.glob("models--*")):
        snaps = sorted((repo_dir / "snapshots").glob("*"), key=lambda p: p.stat().st_mtime, reverse=True)
        for snap in snaps[:1]:
            cfg = _read_config(snap)
            weights = _weights(snap)
            if cfg is None or weights == 0 or not weights_complete(snap):
                continue
            repo = repo_dir.name[len("models--") :].replace("--", "/")
            if is_drafter(repo) or str(cfg.get("model_type", "")).endswith("_mtp"):
                continue  # a draft model only helps a bigger one; it can't chat by itself
            mlx = "quantization" in cfg or repo.startswith("mlx-community/")
            out.append(
                LocalModel(
                    repo,
                    repo.split("/")[-1],
                    "hf",
                    str(snap),
                    weights,
                    kv_params(cfg),
                    runnable=mlx,
                    note="" if mlx else "Not an MLX model.",
                )
            )
    return out


def scan_lmstudio(root: Path) -> list[LocalModel]:
    out: list[LocalModel] = []
    if not root.is_dir():
        return out
    for cfg_file in sorted(root.glob("*/*/config.json")):
        folder = cfg_file.parent
        cfg = _read_config(folder)
        weights = _weights(folder)
        if cfg is None or weights == 0:
            continue
        out.append(LocalModel(str(folder), folder.name, "lmstudio", str(folder), weights, kv_params(cfg)))
    for gguf in sorted(root.glob("*/*/*.gguf")):
        out.append(
            LocalModel(
                gguf.parent.name,
                gguf.stem,
                "lmstudio",
                str(gguf),
                gguf.stat().st_size,
                runnable=False,
                note="GGUF: run it in LM Studio, then pick it from the running servers.",
            )
        )
    return out


async def scan_servers(
    ports: tuple[int, ...] = (8080, 1234, 11434), timeout: float = 1.5
) -> list[LocalModel]:
    """Models offered by OpenAI-compatible servers that are already running (never starts one)."""
    out: list[LocalModel] = []
    async with httpx.AsyncClient(timeout=timeout) as c:
        for port in ports:
            base = f"http://127.0.0.1:{port}"
            if port == 11434:
                try:
                    r = await c.get(f"{base}/api/tags")
                    for m in r.json().get("models", []):
                        out.append(
                            LocalModel(
                                m["name"],
                                m["name"],
                                "ollama",
                                weights=int(m.get("size") or 0),
                                runnable=False,
                                base_url=f"{base}/v1",
                                note="Served by Ollama.",
                            )
                        )
                except Exception:
                    pass
                continue
            if port == 1234:
                try:
                    r = await c.get(f"{base}/v1/models")
                    for m in r.json().get("data", []):
                        out.append(
                            LocalModel(
                                m["id"],
                                m["id"],
                                "server",
                                runnable=False,
                                base_url=f"{base}/v1",
                                note="Served by LM Studio.",
                            )
                        )
                except Exception:
                    pass
    return [m for m in out if not is_drafter(m.id)]


def scan_local(home: Path | None = None) -> list[LocalModel]:
    home = home or Path.home()
    hub = Path(os.environ.get("HF_HUB_CACHE") or home / ".cache" / "huggingface" / "hub")
    return [*scan_hf_cache(hub), *scan_lmstudio(home / ".lmstudio" / "models")]


# --------------------------------------------------------------------- downloads
def mlx_python() -> Path | None:
    """The Python that runs mlx_lm.server: it already has huggingface_hub, so nothing is installed."""
    server = Path("~/.local/bin/mlx_lm.server").expanduser()
    try:
        real = server.resolve()
    except OSError:
        return None
    py = real.parent / "python"
    return py if py.exists() else None


def partial_downloads(hub: Path, complete: set[str]) -> dict[str, int]:
    """Catalog models that were started but not finished: repo -> bytes on disk so far."""
    out = {}
    for c in CATALOG:
        if c.repo in complete:
            continue
        have = repo_cache_bytes(hub, c.repo)
        if have > 0:
            out[c.repo] = have
    return out


def repo_cache_bytes(hub: Path, repo: str) -> int:
    d = hub / ("models--" + repo.replace("/", "--")) / "blobs"
    total = 0
    if d.is_dir():
        for f in d.iterdir():
            with contextlib.suppress(OSError):
                total += f.stat().st_size
    return total


DOWNLOAD_SCRIPT = (
    "import sys\n"
    "from huggingface_hub import snapshot_download\n"
    "snapshot_download(repo_id=sys.argv[1], allow_patterns=['*.json','*.safetensors','*.jinja','*.txt',"
    "'*.model','*.tiktoken','tokenizer*'])\n"
    "print('done')\n"
)


@dataclass
class Download:
    repo: str
    expected: int
    started: float = field(default_factory=time.time)
    status: str = "downloading"  # downloading / done / error / cancelled
    error: str = ""
    proc: subprocess.Popen[bytes] | None = None


class Downloader:
    """Runs one download at a time with the mlx_lm Python. Only starts when you click."""

    def __init__(self, hub: Path, log_dir: Path) -> None:
        self.hub = hub
        self.log_dir = log_dir
        self.current: Download | None = None
        self._task: asyncio.Task[None] | None = None

    def start(self, repo: str, expected: int) -> Download:
        if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
            raise ValueError("bad repo name")
        if self.current and self.current.status == "downloading":
            raise RuntimeError(f"Already downloading {self.current.repo}.")
        py = mlx_python()
        if py is None:
            raise RuntimeError("Can't find the mlx_lm Python (~/.local/bin/mlx_lm.server) to download with.")
        self.log_dir.mkdir(parents=True, exist_ok=True)
        log = open(self.log_dir / "downloads.log", "ab")  # noqa: SIM115
        log.write(f"\n=== {time.ctime()} download {repo}\n".encode())
        log.flush()
        proc = subprocess.Popen(
            [str(py), "-I", "-c", DOWNLOAD_SCRIPT, repo],
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        self.current = Download(repo, expected, proc=proc)
        self._task = asyncio.create_task(self._watch(self.current, log))
        return self.current

    async def _watch(self, d: Download, log: Any) -> None:
        try:
            while d.proc and d.proc.poll() is None:
                await asyncio.sleep(1)
            if d.status == "downloading":
                code = d.proc.returncode if d.proc else 1
                d.status = "done" if code == 0 else "error"
                if code != 0:
                    d.error = "The download stopped. See logs/downloads.log (are you online?)."
        finally:
            log.close()

    def cancel(self) -> None:
        d = self.current
        if d and d.proc and d.proc.poll() is None:
            d.status = "cancelled"
            with contextlib.suppress(ProcessLookupError):
                os.killpg(d.proc.pid, signal.SIGTERM)

    def progress(self) -> dict[str, Any] | None:
        d = self.current
        if d is None:
            return None
        have = repo_cache_bytes(self.hub, d.repo)
        pct = min(100.0, 100 * have / d.expected) if d.expected else 0
        if d.status == "done":
            pct = 100.0
        return {
            "repo": d.repo,
            "status": d.status,
            "percent": round(pct, 1),
            "error": d.error,
            "gb": round(have / GB, 1),
            "total_gb": round(d.expected / GB, 1),
        }
