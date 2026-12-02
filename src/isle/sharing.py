"""Other apps that share models with Isle.

Isle never stops, unloads or signals a process it didn't start. Before it reuses a model
another app has loaded, or loads one while other apps' models make memory tight, it asks you
(see Runtime.assess_models). This module only looks: ``ps`` and ``lsof``.
"""

from __future__ import annotations

import os
import re
import subprocess
from collections.abc import Callable
from dataclasses import dataclass

KNOWN_APPS = (
    (re.compile(r"tutor\.py|pattern[-_ ]?tutor", re.I), "Pattern Tutor"),
    (re.compile(r"LM Studio", re.I), "LM Studio"),
    (re.compile(r"(^|/)ollama(\s|$)", re.I), "Ollama"),
    (re.compile(r"Cursor", re.I), "Cursor"),
    (re.compile(r"Claude", re.I), "Claude"),
)


def _ps(pid: int) -> tuple[int, str]:
    """(parent pid, command) of a process, or (0, "")."""
    try:
        out = subprocess.run(
            ["ps", "-o", "ppid=,command=", "-p", str(pid)], capture_output=True, text=True, timeout=5
        ).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return 0, ""
    m = re.match(r"\s*(\d+)\s+(.*)", out)
    return (int(m.group(1)), m.group(2)) if m else (0, "")


def app_name(pid: int, ps: Callable[[int], tuple[int, str]] = _ps) -> str:
    """The app a process belongs to: walks up a few parents looking for a name we know."""
    first = ""
    cur = pid
    for _ in range(5):
        ppid, cmd = ps(cur)
        if not cmd:
            break
        for pattern, name in KNOWN_APPS:
            if pattern.search(cmd):
                return name
        if not first:
            first = cmd
        if ppid <= 1:
            break
        cur = ppid
    if not first:
        return "another app"
    m = re.search(r"/([^/]+)\.app/", first)
    return m.group(1) if m else os.path.basename(first.split()[0])


@dataclass
class Client:
    pid: int
    name: str


def port_clients(port: int, exclude: set[int], lsof_text: str | None = None) -> list[Client]:
    """Processes (other than ``exclude``) with an open connection to 127.0.0.1:<port>."""
    if lsof_text is None:
        try:
            lsof_text = subprocess.run(
                ["lsof", "-nP", f"-iTCP@127.0.0.1:{port}", "-sTCP:ESTABLISHED", "-Fpcn"],
                capture_output=True,
                text=True,
                timeout=10,
            ).stdout
        except (OSError, subprocess.TimeoutExpired):
            return []
    out: dict[int, Client] = {}
    pid, name = 0, ""
    for line in lsof_text.splitlines():
        if line.startswith("p"):
            pid, name = int(line[1:]), ""
        elif line.startswith("c"):
            name = line[1:]
        elif line.startswith("n") and pid and pid not in exclude:
            conn = line[1:]
            # the client end of a connection to our port: "...:<their port>->127.0.0.1:<port>"
            if f"->127.0.0.1:{port}" in conn or f"->localhost:{port}" in conn:
                out[pid] = Client(pid, name)
    return list(out.values())
