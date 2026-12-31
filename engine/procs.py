"""Processes and memory on Linux and macOS, for the places that ask Windows directly (tourd, locks, memguard, tourroute).

On Windows those modules keep their own kernel calls; nothing here runs there except the thin wrappers that say so.
Linux is read from /proc, macOS from `ps` and `vm_stat`. A zombie (ended, its parent has not collected it) is NOT alive.
"""
from __future__ import annotations

import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

WINDOWS = os.name == "nt"
PROC = Path("/proc")
GB = 1 << 30


def _out(cmd: list[str], timeout: float = 20) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env={**os.environ, "LC_ALL": "C"}).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def _has_proc() -> bool:
    return sys.platform.startswith("linux") and (PROC / "self" / "stat").exists()


def created(pid: int) -> int | None:
    """When that process started, as a number that a later process with the same pid does not share; None when it does not
    run. Linux: clock ticks since boot; macOS: seconds since 1970."""
    if not isinstance(pid, int) or pid <= 0:
        return None
    if _has_proc():
        try:
            f = (PROC / str(pid) / "stat").read_text(encoding="utf-8", errors="replace").rpartition(")")[2].split()
        except OSError:
            return None
        return None if f[0] in ("Z", "X") else int(f[19])
    return parse_ps_created(_out(["ps", "-o", "stat=,lstart=", "-p", str(pid)]))


def parse_ps_created(line: str) -> int | None:
    """`ps -o stat=,lstart=`: 'Ss   Tue Dec 30 09:01:02 2026' -> seconds; a zombie or no line -> None; 0 when unreadable."""
    state, _, when = line.strip().partition(" ")
    if not state or state.startswith("Z"):
        return None
    try:
        return int(time.mktime(time.strptime(" ".join(when.split()), "%a %b %d %H:%M:%S %Y")))
    except ValueError:
        return 0


def alive(pid: int) -> bool:
    return created(pid) is not None


def table() -> list[tuple[int, int, str]]:
    """[(pid, parent pid, command line)] of every process that `ps` shows."""
    rows = []
    for ln in _out(["ps", "-axww", "-o", "pid=,ppid=,command="]).splitlines():
        m = re.match(r"\s*(\d+)\s+(\d+)\s+(.*)", ln)
        if m:
            rows.append((int(m[1]), int(m[2]), m[3]))
    return rows


def tree(pid: int, rows: list[tuple[int, int, str]] | None = None) -> list[int]:
    """pid and every process under it, parents first."""
    kids: dict[int, list[int]] = {}
    for p, pp, _ in table() if rows is None else rows:
        kids.setdefault(pp, []).append(p)
    out, seen, todo = [], set(), [pid]
    while todo:
        p = todo.pop(0)
        if p not in seen:
            seen.add(p)
            out.append(p)
            todo += kids.get(p, [])
    return out


def kill_tree(pid: int) -> None:
    """Stop a process and everything it started, by pid (never by a name pattern)."""
    if not isinstance(pid, int) or pid <= 1:
        return
    for p in tree(pid):
        try:
            os.kill(p, signal.SIGKILL)
        except OSError:
            pass


def detached() -> dict:
    """Popen arguments for a server that outlives the program that starts it."""
    if WINDOWS:
        return {"creationflags": subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}


# --- memory -----------------------------------------------------------------------------------------------------------

def parse_vm_stat(text: str) -> int | None:
    """Bytes macOS can hand out without paging: free, inactive, speculative and purgeable pages of `vm_stat`."""
    size = re.search(r"page size of (\d+) bytes", text)
    if not size:
        return None
    n = {k: int(v) for k, v in re.findall(r"Pages ([a-z ]+):\s+(\d+)\.", text)}
    return sum(n.get(k, 0) for k in ("free", "inactive", "speculative", "purgeable")) * int(size[1])


def free_bytes() -> int | None:
    """Memory available to a new job, or None where it cannot be read."""
    if _has_proc():
        try:
            m = re.search(r"^MemAvailable:\s+(\d+) kB", (PROC / "meminfo").read_text(), re.M)
        except OSError:
            return None
        return int(m[1]) * 1024 if m else None
    if sys.platform == "darwin":
        return parse_vm_stat(_out(["vm_stat"]))
    return None


def own_bytes() -> int:
    """What this process holds for itself; 0 where it cannot be read."""
    if _has_proc():
        try:
            f = dict(re.findall(r"^(RssAnon|VmSwap):\s+(\d+) kB", (PROC / "self" / "status").read_text(), re.M))
        except OSError:
            return 0
        return sum(int(v) for v in f.values()) * 1024
    rss = _out(["ps", "-o", "rss=", "-p", str(os.getpid())]).strip()
    return int(rss) * 1024 if rss.isdigit() else 0


def memory_gb() -> tuple[float, float]:
    """(free GB, this process's GB); (inf, 0) where it cannot be read."""
    free = free_bytes()
    return (float("inf"), 0.0) if free is None else (free / GB, own_bytes() / GB)
