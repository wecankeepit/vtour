"""The GPU lock: one GPU job at a time across the workers sharing this PC.

Protocol (docs/HANDBOOK.md, "Sharing the GPU"):
- A job that uses the GPU (street-follow and air renders, which drive Cesium in
  headless Edge; street renders unless JOURNEY_NO_GPU=1) takes
  data/locks/gpu.lock before it starts and removes it when it ends.
- The lock file is JSON: owner (worker or session name), pid, purpose, started.
  It is created with O_EXCL, so two jobs cannot both take it.
- A lock whose pid is no longer running is stale and is taken over (logged).
- Jobs that predate the lock are caught by a process check: another Python
  `engine render --mode street-follow|hybrid|air`, a splat job (a Python command
  line naming splat), or an Edge window on the mesh capture page counts as the
  GPU being in use. The Street View capture page (profile je-svcap) does not: it
  is network-bound and draws one panorama at a time.
- JE_SHARED_ROOT (worktrees) points every worker at the main checkout's lock.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path

from . import procs

ROOT = Path(__file__).resolve().parents[1]
LOCKS = Path(os.environ.get("JE_SHARED_ROOT") or ROOT) / "data" / "locks"
GPU_LOCK = LOCKS / "gpu.lock"


class GpuBusy(RuntimeError):
    pass


def _alive(pid: int) -> bool:
    if os.name != "nt":
        return procs.alive(pid)
    r = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True)
    return str(pid) in r.stdout


def other_gpu_jobs() -> list[dict]:
    """GPU users that may not hold the lock: other street-follow/air renders, splat jobs, the mesh capture page in the browser."""
    if os.name != "nt":
        return _gpu_jobs(_posix_rows(procs.table()))
    ps = ("Get-CimInstance Win32_Process | Where-Object { ($_.Name -eq 'python.exe' -and ($_.CommandLine -like '*engine render*' "
          "-or $_.CommandLine -like '*splat*')) -or ($_.Name -eq 'msedge.exe' -and ($_.CommandLine -like '*mesh.html*' "
          "-or $_.CommandLine -like '*je-mesh*')) } | Select-Object ProcessId, Name, CommandLine | ConvertTo-Json -Compress")
    r = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True)
    try:
        rows = json.loads(r.stdout) if r.stdout.strip() else []
    except json.JSONDecodeError:
        return []
    return _gpu_jobs(rows if isinstance(rows, list) else [rows])


def _posix_rows(table: list[tuple[int, int, str]]) -> list[dict]:
    """The same rows from `ps`: this engine's Python jobs and browsers on the capture page's own profile (je-mesh...)."""
    rows = []
    for pid, _, cmd in table:
        exe = cmd.split(" -", 1)[0].rsplit("/", 1)[-1].lower()
        if exe.startswith("python") and ("engine render" in cmd or "splat" in cmd):
            rows.append({"ProcessId": pid, "Name": "python.exe", "CommandLine": cmd})
        elif "je-mesh" in cmd and re.search(r"chrom|edge", exe):
            rows.append({"ProcessId": pid, "Name": "browser", "CommandLine": cmd})
    return rows


def _gpu_jobs(rows: list[dict]) -> list[dict]:
    me = {os.getpid(), os.getppid()}
    out = []
    for p in rows:
        cmd = p.get("CommandLine") or ""
        if p["ProcessId"] in me or "--publish" in cmd:
            continue
        if p["Name"] == "python.exe" and "splat" not in cmd and \
                not any(f"--mode {m}" in cmd for m in ("street-follow", "hybrid", "air")):
            continue  # street renders (the default) do not hold the GPU for long
        out.append({"pid": p["ProcessId"], "name": p["Name"], "cmd": cmd[:160]})
    return out


def holder() -> dict | None:
    try:
        return json.loads(GPU_LOCK.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def acquire(owner: str, purpose: str, check_processes: bool = True) -> dict:
    LOCKS.mkdir(parents=True, exist_ok=True)
    h = holder()
    if h and _alive(int(h.get("pid", 0))):
        raise GpuBusy(f"GPU locked by {h.get('owner')} (pid {h.get('pid')}, {h.get('purpose')}, since {h.get('started')})")
    if h:
        GPU_LOCK.unlink(missing_ok=True)  # stale: its process is gone
    if check_processes:
        others = other_gpu_jobs()
        if others:
            raise GpuBusy("GPU in use by a job without the lock: " + "; ".join(f"{o['name']} {o['pid']}" for o in others))
    me = {"owner": owner, "pid": os.getpid(), "purpose": purpose, "started": time.strftime("%Y-%m-%dT%H:%M:%S")}
    try:
        fd = os.open(GPU_LOCK, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        raise GpuBusy(f"GPU lock taken meanwhile: {holder()}") from None
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(me, f)
    return me


def release() -> None:
    h = holder()
    if h and int(h.get("pid", -1)) == os.getpid():
        GPU_LOCK.unlink(missing_ok=True)


@contextmanager
def gpu(owner: str, purpose: str):
    acquire(owner, purpose)
    try:
        yield
    finally:
        release()


# --- the CPU lock (2026-11-12): one heavy CPU job at a time across the workers ---------------------------------
# Same protocol as gpu.lock (O_EXCL; owner, pid, purpose, started; stale when the pid is dead). Take it before a
# headless browser run, an encode, an export or a test suite longer than a minute; uploads and file edits do not
# need it. While another live job holds it, wait and retry.
#     python -m engine.locks cpu <owner> <purpose> -- <command ...>    runs the command under the lock

CPU_LOCK = LOCKS / "cpu.lock"


class CpuBusy(RuntimeError):
    pass


def _take(path: Path, owner: str, purpose: str) -> dict:
    LOCKS.mkdir(parents=True, exist_ok=True)
    try:
        h = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        h = None
    if h and _alive(int(h.get("pid", 0))):
        raise CpuBusy(f"CPU locked by {h.get('owner')} (pid {h.get('pid')}, {h.get('purpose')}, since {h.get('started')})")
    if h:
        path.unlink(missing_ok=True)  # stale: its process is gone
    me = {"owner": owner, "pid": os.getpid(), "purpose": purpose, "started": time.strftime("%Y-%m-%dT%H:%M:%S")}
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        raise CpuBusy("CPU lock taken meanwhile") from None
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(me, f)
    return me


@contextmanager
def cpu(owner: str, purpose: str, wait: bool = True, poll_s: float = 30.0, log=print):
    """Hold data/locks/cpu.lock for the block; waits (polling) while a live job holds it, unless wait=False."""
    said = False
    while True:
        try:
            _take(CPU_LOCK, owner, purpose)
            break
        except CpuBusy as e:
            if not wait:
                raise
            if not said:
                log(f"[locks] {e}; waiting")
                said = True
            time.sleep(poll_s)
    try:
        yield
    finally:
        try:
            h = json.loads(CPU_LOCK.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            h = None
        if h and int(h.get("pid", -1)) == os.getpid():
            CPU_LOCK.unlink(missing_ok=True)


def main(argv=None) -> int:
    import sys
    a = list(sys.argv[1:] if argv is None else argv)
    if len(a) < 5 or a[0] != "cpu" or a[3] != "--":
        print("usage: python -m engine.locks cpu <owner> <purpose> -- <command ...>", file=sys.stderr)
        return 2
    with cpu(a[1], a[2]):
        return subprocess.run(a[4:]).returncode


if __name__ == "__main__":
    raise SystemExit(main())
