"""One capture run of a tour's dense Street View inset (engine/insetq.py): packages/<slug>-dense-streetview, a
panorama about every 20 m, by the inset's pool rule: Tiles first, then Dynamic above insetq.DYNAMIC_RESERVE, never
Static (4096 px only). At most --batch new panoramas, coarse to fine (JE_CAPTURE_SPREAD), raw views dropped once
stitched, under cpu.lock at below-normal priority (the Dynamic capture's headless browser inherits it); refuses to
start with under insetq.MIN_FREE_GB of RAM free. The free metadata sweep asks a dropped connection again.

    python -m engine.insetcapture <slug> --batch 421

Its last stdout line is JSON: {"panos", "new", "seconds", "exhausted", "error"?} for tourd's queue.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

from . import insetq as Q


def free_gb() -> float:
    from . import memguard
    return memguard.status()[0]


def below_normal() -> None:
    if sys.platform == "win32":
        import ctypes
        k32 = ctypes.windll.kernel32
        k32.SetPriorityClass(k32.GetCurrentProcess(), 0x00004000)  # BELOW_NORMAL_PRIORITY_CLASS
    else:
        os.nice(10)


def inset_pools(SP, reserve: int) -> None:
    """svpools for this run: the inset's order and room, no Static (not even as the Tiles' fallback)."""
    real = SP.allowance

    def allowance(*args, **kw):
        out = real(*args, **kw)
        out["dynamic"]["freePanos"] = max(0, int(out["dynamic"]["freeLeft"]) - reserve)
        out["static"]["freePanos"] = 0
        return out
    SP.allowance = allowance
    SP.ORDER = ("tiles", "dynamic", "static")

    def no_static(*args, **kw):
        raise SP.PoolClosed("the inset takes no Static panoramas (4096 px only)")
    SP.fetch_static = no_static
    real_fetch_into = SP.fetch_into

    def fetch_into(*args, **kw):
        kw["fetch"] = {**(kw.get("fetch") or {}), "tiles": SP.fetch_tiles, "static": no_static}
        return real_fetch_into(*args, **kw)
    SP.fetch_into = fetch_into


def retried_meta(IM, PK) -> None:
    """The free metadata sweep: a dropped connection or a timeout is asked again (LA, 2026-11-23: one reset ended
    the first run)."""
    import requests
    real = IM._sv_meta

    def meta(*args, **kw):
        for attempt in range(4):
            try:
                return real(*args, **kw)
            except (requests.ConnectionError, requests.Timeout) as e:
                if attempt == 3:
                    raise
                print(f"[inset] metadata: {type(e).__name__}; again in {5 * (attempt + 1)} s", flush=True)
                time.sleep(5 * (attempt + 1))
    IM._sv_meta = meta
    PK._sv_meta = meta  # package imported it by name


def package_panos(PK, slug: str) -> int:
    """Panoramas in the dense package's panos/ (a Tiles pano is saved there at once, a Dynamic one when stitched; a
    run the pools cut short raises before package.json is written)."""
    d = PK.PACKAGES / f"{slug}-dense-streetview" / "panos"
    return sum(1 for _ in d.glob("*.jpg")) if d.is_dir() else 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("slug")
    ap.add_argument("--batch", type=int, required=True)
    ap.add_argument("--reserve", type=int, default=Q.DYNAMIC_RESERVE)
    ap.add_argument("--min-ram-gb", type=float, default=Q.MIN_FREE_GB)
    a = ap.parse_args(argv)
    out = {"panos": None, "new": 0, "seconds": 0.0, "exhausted": False}
    below_normal()
    if free_gb() < a.min_ram_gb:
        out["error"] = f"only {free_gb():.1f} GB of RAM free (under {a.min_ram_gb:g}): not started"
        print(json.dumps(out), flush=True)
        return 3
    from . import imagery as IM, locks, package as PK, svpools as SP
    rail_f = PK.ROOT / "rails" / f"{a.slug}.json"
    try:
        rail = json.loads(rail_f.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        out["error"] = f"no Rail ({rail_f.name}: {type(e).__name__})"
        print(json.dumps(out), flush=True)
        return 2
    os.environ["JE_METRIC_CRS"] = rail.get("metricCrs") or os.environ.get("JE_METRIC_CRS", "")
    os.environ["JE_CAPTURE_BATCH"] = str(a.batch)
    os.environ["JE_DROP_RAW"] = "1"
    os.environ["JE_CAPTURE_SPREAD"] = "1"
    inset_pools(SP, a.reserve)
    retried_meta(IM, PK)
    n0 = package_panos(PK, a.slug)
    t0 = time.time()
    try:
        with locks.cpu("tourd inset", f"dense Street View capture for {a.slug} (batch {a.batch})"):
            # Again once the lock is ours: the wait behind another job can be long and take the RAM with it (LA,
            # 2026-11-23: 3.0 GB free at the first check, 0.9 GB when the lock came 9 minutes later).
            if free_gb() < a.min_ram_gb:
                out["error"] = f"only {free_gb():.1f} GB of RAM free once the lock was ours (under {a.min_ram_gb:g}): not started"
                print(json.dumps(out), flush=True)
                return 3
            t0 = time.time()
            PK.build_streetview(a.slug, name=f"{a.slug}-dense-streetview", spacing_m=Q.SPACING_M, pools=True)
    except SP.PoolsExhausted as e:
        out["exhausted"] = True
        out["left"] = e.n
    except Exception as e:  # noqa: BLE001  reported to the queue, which tries again the next day
        out["error"] = f"{type(e).__name__}: {str(e)[:240]}"
    out["seconds"] = round(time.time() - t0, 1)
    out["panos"] = package_panos(PK, a.slug)
    out["new"] = max(0, out["panos"] - n0)
    print(json.dumps(out), flush=True)
    return 0 if "error" not in out else 1


if __name__ == "__main__":
    raise SystemExit(main())
