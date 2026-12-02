"""Other apps that share models with Isle.

Isle never stops, unloads or signals a process it didn't start. Before it reuses a model
another app has loaded, or loads one while other apps' models make memory tight, it asks you
(see Runtime.assess_models). This module only looks: ``ps`` and ``lsof``.
"""

from __future__ import annotations

import os
import re
import shlex
import subprocess
from collections.abc import Callable
from dataclasses import dataclass

# Apps that run their own local model server. Matched against each process's program and
# script only (never folder names in a path: Isle's own project folder could contain anything).
KNOWN_APPS = (
    (re.compile(r"(^|/)tutor\.py$|pattern[-_ ]?tutor|python ?tutor", re.I), "Pattern Tutor"),
    (re.compile(r"LM Studio|(^|/)lms$", re.I), "LM Studio"),
    (re.compile(r"(^|/)ollama$", re.I), "Ollama"),
)
# Working folders that identify an app when its server's ancestry doesn't.
KNOWN_FOLDERS = ((re.compile(r"pattern[-_ ]?tutor", re.I), "Pattern Tutor"),)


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


def _cwd(pid: int) -> str:
    """A process's working folder ("" if unknown)."""
    try:
        out = subprocess.run(
            ["lsof", "-a", "-p", str(pid), "-d", "cwd", "-Fn"], capture_output=True, text=True, timeout=5
        ).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return next((ln[1:] for ln in out.splitlines() if ln.startswith("n")), "")


def _programs(command: str) -> list[str]:
    """The program and, for interpreters, the script: ``python tutor.py launch`` -> both."""
    try:
        args = shlex.split(command)
    except ValueError:
        args = command.split()
    out: list[str] = []
    for a in args[:3]:
        if a.startswith("-"):
            break
        out.append(a)
    # an .app bundle path keeps its spaces: "/Applications/LM Studio.app/Contents/MacOS/x"
    m = re.search(r"/([^/]+)\.app/", command)
    if m:
        out.append(m.group(1))
    return out


def ancestors(pid: int, ps: Callable[[int], tuple[int, str]] = _ps, depth: int = 8) -> list[tuple[int, str]]:
    """``(pid, command)`` for the process and its parents, nearest first."""
    out: list[tuple[int, str]] = []
    cur = pid
    for _ in range(depth):
        ppid, cmd = ps(cur)
        if not cmd:
            break
        out.append((cur, cmd))
        if ppid <= 1:
            break
        cur = ppid
    return out


def descends_from(pid: int, ancestor: int, ps: Callable[[int], tuple[int, str]] = _ps) -> bool:
    return any(p == ancestor for p, _ in ancestors(pid, ps))


def app_name(pid: int, ps: Callable[[int], tuple[int, str]] = _ps, cwd: Callable[[int], str] = _cwd) -> str:
    """The app that runs this model server, from its ancestry or its working folder.

    Never guessed from apps that merely happen to be running or connected to the port.
    """
    chain = ancestors(pid, ps)
    for _p, cmd in chain:
        for prog in _programs(cmd):
            for pattern, name in KNOWN_APPS:
                if pattern.search(prog):
                    return name
    folder = cwd(pid)
    for pattern, name in KNOWN_FOLDERS:
        if folder and pattern.search(folder):
            return name
    if not chain:
        return "another app"
    cmd = chain[0][1]
    server = (
        "mlx_lm.server"
        if "mlx_lm.server" in cmd
        else os.path.basename(_programs(cmd)[0] if _programs(cmd) else cmd)
    )
    return f"another app ({server}, pid {pid})"


def listening_pid(port: int, lsof_text: str | None = None) -> int | None:
    """The process LISTENING on 127.0.0.1:<port> (clients connected to it are ignored)."""
    if lsof_text is None:
        try:
            lsof_text = subprocess.run(
                ["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-Fp"],
                capture_output=True,
                text=True,
                timeout=10,
            ).stdout
        except (OSError, subprocess.TimeoutExpired):
            return None
    pids = [int(ln[1:]) for ln in lsof_text.splitlines() if ln.startswith("p") and ln[1:].isdigit()]
    return pids[0] if pids else None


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
