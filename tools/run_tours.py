"""The tour runner on any system: starts the player's page server and engine.tourd, and starts them again when they end.

    python -m tools.run_tours [--hold] [--no-spend]        (Ctrl+C stops both)

Sets the same choices as the Windows runner it was made from (tools/tour-runner.ps1), each only when you haven't set it yourself:
panoramas picked in continuous runs, stops sought across the whole area, the film from 3D map tiles with a wide view. The lookups
that need an account or a computer of your own (JE_PARALLEL, JE_WEBLOOKUP, JE_ONEBROWSER) stay off until you set them.
  --hold      plan only: route, stops, rail and narration, nothing captured
  --no-spend  never a paid stage, whatever was approved
"""
from __future__ import annotations

import argparse
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CHOICES = {"JE_PANO_RULE": "runs", "JE_SEED_MODE": "area", "JE_DRONE_BACKEND": "cesium", "JE_CESIUM_HFOV": "88"}
PORT = 4174


def environment(env: dict) -> dict:
    return {**CHOICES, "JE_SHARED_ROOT": str(ROOT), **env}


def wait_s(quick: int) -> int:
    """30 s before the next start; doubling up to 10 minutes while the runner keeps ending within 2 minutes."""
    return min(600, 30 * 2 ** max(0, quick - 1))


def is_open(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(1)
        return s.connect_ex(("localhost", port)) == 0


def stop(p: subprocess.Popen | None) -> None:
    if p and p.poll() is None:
        from engine import tourd
        tourd.kill_tree(p.pid)
        p.wait(30)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--hold", action="store_true")
    ap.add_argument("--no-spend", action="store_true")
    a = ap.parse_args(argv)
    extra = [f for f, on in (("--hold", a.hold), ("--no-spend", a.no_spend)) if on]
    env, player, quick = environment(dict(os.environ)), None, 0
    (ROOT / "data" / "tourd").mkdir(parents=True, exist_ok=True)
    run = None
    try:
        while True:
            if not is_open(PORT):
                stop(player)
                with open(ROOT / "data" / "tourd" / f"player-{PORT}.log", "ab") as log:
                    player = subprocess.Popen(["node", "node_modules/vite/bin/vite.js"], cwd=ROOT / "player", env=env, stdout=log, stderr=log)
            t0 = time.monotonic()
            run = subprocess.Popen([sys.executable, "-u", "-m", "engine.tourd", "--tourgen-root", str(ROOT), *extra], cwd=ROOT, env=env)
            code = run.wait()
            quick = quick + 1 if time.monotonic() - t0 < 120 else 0
            print(f"[run_tours] engine.tourd ended (exit {code}); starting it again in {wait_s(quick)} s", flush=True)
            time.sleep(wait_s(quick))
    except KeyboardInterrupt:
        print("[run_tours] stopping", flush=True)
        return 0
    finally:
        stop(run)
        stop(player)


if __name__ == "__main__":
    raise SystemExit(main())
