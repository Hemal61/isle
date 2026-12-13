"""How much memory this Mac has, how much is free, and which model servers already use it.

Everything here only reads (sysctl, vm_stat, ps). Nothing is changed.
"""

from __future__ import annotations

import re
import shlex
import subprocess
from dataclasses import dataclass, field

GB = 1024**3


def _run(cmd: list[str]) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=10).stdout
    except Exception:
        return ""


def _sysctl_int(name: str) -> int:
    out = _run(["sysctl", "-n", name]).strip()
    try:
        return int(out)
    except ValueError:
        return 0


@dataclass
class ModelProcess:
    pid: int
    rss: int  # bytes resident
    kind: str  # "mlx_lm" (mlx_lm or mlx_vlm server) / "ollama" / "lmstudio"
    model: str = ""
    port: int = 0
    command: str = ""


@dataclass
class MemorySnapshot:
    total: int  # physical RAM
    gpu_limit: int  # most the GPU may wire (iogpu.wired_limit_mb, or macOS's default)
    available: int  # free + inactive + purgeable + speculative, right now
    pressure: str = "normal"  # normal / warn / critical
    swap_used: int = 0
    servers: list[ModelProcess] = field(default_factory=list)

    def to_json(self) -> dict[str, object]:
        return {
            "total_gb": round(self.total / GB, 1),
            "gpu_limit_gb": round(self.gpu_limit / GB, 1),
            "available_gb": round(self.available / GB, 1),
            "pressure": self.pressure,
            "swap_used_gb": round(self.swap_used / GB, 1),
            "servers": [
                {
                    "pid": s.pid,
                    "kind": s.kind,
                    "model": s.model,
                    "port": s.port,
                    "rss_gb": round(s.rss / GB, 1),
                }
                for s in self.servers
            ],
        }


def default_gpu_limit(total: int) -> int:
    """macOS lets the GPU wire about 75% of RAM unless iogpu.wired_limit_mb is set."""
    return int(total * 0.75)


def parse_vm_stat(text: str) -> int:
    """Bytes that could be used right now: free + inactive + purgeable + speculative pages."""
    m = re.search(r"page size of (\d+) bytes", text)
    page = int(m.group(1)) if m else 16384
    pages = 0
    for key in ("Pages free", "Pages inactive", "Pages purgeable", "Pages speculative"):
        mm = re.search(rf"{key}:\s+(\d+)", text)
        if mm:
            pages += int(mm.group(1))
    return pages * page


def parse_model_processes(ps_text: str) -> list[ModelProcess]:
    """Model servers in ``ps -axo pid=,rss=,command=`` output (RSS in KB)."""
    out: list[ModelProcess] = []
    for line in ps_text.splitlines():
        parts = line.strip().split(None, 2)
        if len(parts) < 3 or not parts[0].isdigit() or not parts[1].isdigit():
            continue
        pid, rss_kb, command = int(parts[0]), int(parts[1]), parts[2]
        kind = ""
        if any(x in command for x in ("mlx_lm.server", "mlx_lm server", "mlx_vlm.server")):
            kind = "mlx_lm"  # an MLX model server (mlx_lm, or mlx_vlm for pictures and draft models)
        elif re.search(r"(^|/)ollama(\s|$)", command) and " runner" in command:
            kind = "ollama"
        elif "LM Studio" in command and "Helper" not in command and rss_kb > 1024 * 1024:
            kind = "lmstudio"
        if not kind:
            continue
        model, port = "", 0
        try:
            args = shlex.split(command)
        except ValueError:
            args = command.split()
        for i, a in enumerate(args):
            if a in ("--model", "-m") and i + 1 < len(args) and not args[i + 1].startswith("mlx_"):
                model = args[i + 1]  # (skips `python -m mlx_vlm.server`: that's the program, not a model)
            elif a.startswith("--model="):
                model = a.split("=", 1)[1]
            elif a == "--port" and i + 1 < len(args) and args[i + 1].isdigit():
                port = int(args[i + 1])
        if kind == "mlx_lm" and not port:
            port = 8080  # mlx_lm.server's default
        out.append(ModelProcess(pid, rss_kb * 1024, kind, model, port, command))
    return out


def parse_pressure(level: int) -> str:
    return {1: "normal", 2: "warn", 4: "critical"}.get(level, "normal")


def read_memory() -> MemorySnapshot:
    total = _sysctl_int("hw.memsize")
    wired_mb = _sysctl_int("iogpu.wired_limit_mb")
    gpu = wired_mb * 1024 * 1024 if wired_mb > 0 else default_gpu_limit(total)
    available = parse_vm_stat(_run(["vm_stat"]))
    pressure = parse_pressure(_sysctl_int("kern.memorystatus_vm_pressure_level"))
    swap = 0
    m = re.search(r"used = ([\d.]+)M", _run(["sysctl", "-n", "vm.swapusage"]))
    if m:
        swap = int(float(m.group(1)) * 1024 * 1024)
    servers = parse_model_processes(_run(["ps", "-axo", "pid=,rss=,command="]))
    return MemorySnapshot(total, gpu, available, pressure, swap, servers)
