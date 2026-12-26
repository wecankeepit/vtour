"""The dense Street View inset of every drone-led tour, captured without anyone in the loop (the owner via the manager,
2026-11-23: "the two should never be redundant"; the inset and the place labels are part of every tour).

A Go queues the tour's inset here (data/tourd/insets/<request>.json); tourd's idle loop runs one capture batch at a
time (engine/insetcapture.py, a subprocess under cpu.lock) while the free pools have room. The tour never waits for
it: it is packaged with what is there and, once the inset is complete, republished with it (republish --inset, then
--ambient, whose view is remade on the new inset). Never paid.

The pools (the manager, 2026-11-23): Tiles first (32 tiles a pano; 13,500 tiles a day, 90,000 a month), then
Dynamic only above a reserve kept for new tours' own stop panos (DYNAMIC_RESERVE); never Static, whose panoramas
are stitched from 640 px views (about 2.5k px wide; the inset is 4096 px) - kept for a last resort that is not
taken automatically.

An entry: {request, slug, title, km, estPanos, queuedAt, state: queued | capturing | complete | republished | held,
panos, runs: [{at, batch, new, seconds, exhausted}], waitUntil?, reason?}. Written once by queue(); the manager
may set state "held" (with a reason) and it is left alone.
"""
from __future__ import annotations

import json
import math
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

SPACING_M = 20.0
PANOS_PER_KM = 43.0          # Kardamyli: 1,028 panos over 23.8 km at 20 m (86% of the slots; gaps and duplicates)
DYNAMIC_RESERVE = 1000       # Dynamic loads kept for new tours' own stop panos
TILES_BATCH = 421            # a Tiles day: 13,500 / 32
RUN_MAX = 50                 # panos a capture run, whatever the pool: each run takes cpu.lock and gives it back, so
                             # a package or a headless check waiting on it gets in between runs (the manager,
                             # 2026-11-23: LA's first run held the lock about 2 h). 50, not 150, since a run's raw
                             # views sit on C: until it stitches: about 14 MB a pano, 2.1 GB at 150, 0.7 GB at 50
                             # (LA's 150-pano runs took C: under its floor). A Dynamic run of 50 is about 16 min of
                             # lock (19 s a new pano with its cached metadata sweep)
DYNAMIC_BATCH = RUN_MAX
MIN_FREE_GB = 2.0            # the Dynamic capture drives a headless browser: the headless floor
MIN_FREE_DISK_GB = 17.0      # free on the data drive (C:) before a run: its 15 GB floor, the run's raw views and
                             # its stitched panoramas (the manager, 2026-11-23)
STATES_ACTIVE = ("queued", "capturing")


def inset_dir(work: Path) -> Path:
    return Path(work) / "insets"


def path_of(work: Path, rid: str) -> Path:
    return inset_dir(work) / f"{rid}.json"


def read(work: Path, rid: str) -> dict | None:
    try:
        return json.loads(path_of(work, rid).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def write(work: Path, rid: str, entry: dict) -> None:
    p = path_of(work, rid)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(entry, indent=1, ensure_ascii=False), encoding="utf-8")
    tmp.replace(p)


def now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def est_panos(length_m: float) -> int:
    return int(round(length_m / 1000.0 * PANOS_PER_KM))


def queue(work: Path, rid: str, slug: str, title: str, length_m: float) -> dict:
    """The request's entry, written once: an existing one (any state, the manager's hold included) is kept."""
    old = read(work, rid)
    if old:
        return old
    e = {"request": rid, "slug": slug, "title": title, "km": round(length_m / 1000.0, 1),
         "estPanos": est_panos(length_m), "spacingM": SPACING_M, "queuedAt": now_iso(), "state": "queued",
         "panos": 0, "runs": []}
    write(work, rid, e)
    return e


def entries(work: Path) -> list[dict]:
    out = []
    for f in sorted(inset_dir(work).glob("*.json")):
        try:
            out.append(json.loads(f.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            out.append({"request": f.stem, "state": "unreadable"})
    return sorted(out, key=lambda e: e.get("queuedAt") or "")


def room(pools: dict, reserve: int = DYNAMIC_RESERVE) -> dict:
    """The inset's room in the pools now: tiles today (and this month), dynamic above the reserve (no day stop)."""
    t = pools.get("tiles") or {}
    tiles_today = min(int(t.get("freePanosToday", t.get("freePanos", 0)) or 0), int(t.get("freePanos") or 0))
    dyn = max(0, int((pools.get("dynamic") or {}).get("freeLeft") or 0) - reserve)
    return {"tilesToday": max(0, tiles_today), "tilesMonth": max(0, int(t.get("freePanos") or 0)), "dynamic": dyn}


def plan(length_m: float, pools: dict, reserve: int = DYNAMIC_RESERVE) -> dict:
    """The review's inset line: {km, perKm, panos, pools: [{pool, panos}], days, nextMonth, usd: 0, note}, as the
    queue spends them (next_batch): today's Tiles, then Dynamic above the reserve (no day stop, so all of it today),
    then the Tiles a day at a time while this month's last; the rest waits for next month's pools. days counts
    today."""
    n = est_panos(length_m)
    r = room(pools, reserve)
    today = min(n, r["tilesToday"])
    dyn = min(n - today, r["dynamic"])
    later = min(n - today - dyn, max(0, r["tilesMonth"] - r["tilesToday"]))
    left = n - today - dyn - later
    days = (1 + math.ceil(later / TILES_BATCH)) if n else 0
    shares = [x for x in ({"pool": "tiles", "panos": today + later}, {"pool": "dynamic", "panos": dyn}) if x["panos"]]
    note = "free pools only; the tour is published without it and gains it when it is done"
    if left:
        note += f"; {left} panoramas wait for next month's pools"
    return {"km": round(length_m / 1000.0, 1), "perKm": PANOS_PER_KM, "spacingM": SPACING_M, "panos": n,
            "pools": shares, "days": days, "nextMonth": left, "usd": 0, "note": note}


def next_batch(pools: dict, reserve: int = DYNAMIC_RESERVE) -> int:
    """How many panos the next capture run may take (at most RUN_MAX): the Tiles' room today first, else Dynamic
    above the reserve, else 0 (wait: tomorrow for the Tiles, next month for both)."""
    r = room(pools, reserve)
    if r["tilesToday"] > 0:
        return min(RUN_MAX, r["tilesToday"])
    return min(RUN_MAX, r["dynamic"])


def next_day(now: datetime | None = None) -> str:
    """The next quota day's start, as UTC ISO: when the Tiles' day stop opens again. Google's day, so svpools' ledger
    days, is US Pacific (engine/quotaday.py): 00:00 PST is 03:00 EST."""
    from .quotaday import next_midnight
    return next_midnight(now).strftime("%Y-%m-%dT%H:%M:%SZ")


def pick(work: Path, now_s: str | None = None) -> dict | None:
    """The oldest active entry not waiting (waitUntil in the future)."""
    now_s = now_s or now_iso()
    for e in entries(work):
        if e.get("state") in STATES_ACTIVE and (e.get("waitUntil") or "") <= now_s:
            return e
    return None


def after_run(e: dict, result: dict, batch: int, room_now: int, now_s: str | None = None) -> dict:
    """The entry after a capture run. result: insetcapture's last line {panos, new, seconds, exhausted, error?};
    room_now: next_batch() after it. Complete when the run took fewer than its batch with nothing left over, or when
    two runs in a row added nothing while the pools had room (panoramas no free pool can give). Waits for the next
    quota day (US Pacific) when the pools have no room, or after a failed run (never a loop)."""
    now_s = now_s or now_iso()
    e = dict(e)
    new = int(result.get("new") or 0)
    e["panos"] = int(result.get("panos") if result.get("panos") is not None else e.get("panos") or 0)
    e.setdefault("runs", []).append({"at": now_s, "batch": batch, "new": new,
                                     "seconds": round(float(result.get("seconds") or 0), 1),
                                     "exhausted": bool(result.get("exhausted")),
                                     **({"error": str(result["error"])[:200]} if result.get("error") else {})})
    e["runs"] = e["runs"][-50:]
    e["state"] = "capturing"
    for k in ("waitUntil", "reason"):
        e.pop(k, None)
    last2 = e["runs"][-2:]
    if result.get("error"):
        e["waitUntil"] = next_day()
        e["reason"] = str(result["error"])[:300]
    elif not result.get("exhausted") and new < batch:
        e["state"] = "complete"
    elif len(last2) == 2 and all(r["new"] == 0 and not r.get("error") for r in last2) and room_now > 0:
        e["state"] = "complete"
        e["reason"] = "some panoramas no free pool could give"
    elif room_now <= 0:
        e["waitUntil"] = next_day()
    if e["state"] == "complete":
        e["completedAt"] = now_s
    return e


def note_for(e: dict | None) -> str | None:
    """The library note while the inset is not complete."""
    if not e or e.get("state") in ("complete", "republished"):
        return None
    if e.get("state") == "held":
        return f"street inset held: {e.get('reason') or 'by the manager'}"
    return f"street inset: {int(e.get('panos') or 0)} of about {int(e.get('estPanos') or 0)} panoramas, more daily"


NOTE_PREFIXES = ("street inset: ", "street inset held: ")


def line(e: dict) -> str:
    """One line for tourd --insets."""
    runs = e.get("runs") or []
    secs = [r["seconds"] / r["new"] for r in runs if r.get("new")]
    return (f"{e.get('request')}  {e.get('state')}  {e.get('slug')}  {int(e.get('panos') or 0)} of about "
            f"{int(e.get('estPanos') or 0)} panos ({e.get('km')} km)  queued {e.get('queuedAt')}  runs {len(runs)}"
            + (f"  {sum(secs) / len(secs):.1f} s a pano" if secs else "")
            + (f"  waits until {e['waitUntil']}" if e.get("waitUntil") else "")
            + (f"  {e['reason']}" if e.get("reason") else ""))
