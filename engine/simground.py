"""MSFS's own ground along the route (2026-11-24, compass option A): the godseye bridge's ground probe reads the sim's
GROUND ALTITUDE under the route during the drone flight (<bridge stem>.probes.csv beside the camera path in the
journey folder: s, lat, lon, simGroundM, ...). From it, dz(s) = MSFS ground - the track's route ground: the height
the player adds where it puts route-ground points (the compass, the trail, the tourer) on the film. Kardamyli's
hairpin at s 17,800 is ~13 m lower in MSFS than in SRTM, so the compass sat ~50 px up the picture there.

Datum: the camera altitudes the bridge flew are the Rail's MSL (SRTM over EGM96) and the player's are those plus the
Rail's constant geoid offset, so MSFS's ground in the player's frame is simGroundM + geoidOffsetM, and dz compares
that with the track's route ground (Re:Earth, ellipsoid).

Cleaning: readings per point by their median; a reading more than OUTLIER_M from the median of its +-WINDOW_M
neighbours dropped; dz clamped to +-CLAMP_M; then a value every STEP_M of s from the readings within +-NEAR_M (their
mean), straight lines across gaps up to GAP_M, null beyond (the player reads null as 0), and a 3-point smoothing.

The sidecar: ground-<v>.json {format, stepM, dzM: [..] (decimetre-rounded or null), ...}, named by manifest.ground,
versioned like the inset (engine/insetfiles.py) so a republish switches in one step."""
from __future__ import annotations

import csv
import json
import re
import statistics
import time
from pathlib import Path

import numpy as np

STEP_M = 20.0
NEAR_M = 30.0
WINDOW_M = 100.0
OUTLIER_M = 6.0
CLAMP_M = 40.0
GAP_M = 300.0
STALE_M = 0.5
FORMAT = "vtour-sim-ground/1"
NAME_RE = re.compile(r"^ground(-\d{8}T\d{6})?\.json$")


def read_probes(jdir: Path) -> list[tuple[float, float]]:
    """Every probe reading in the journey folder's *.probes.csv files: (s, simGroundM), unsorted. A reading exactly
    equal to the one before it in its file (another point's) is the sim's GROUND ALTITUDE not yet updated after the
    move (25 of 380 in the 2026-11-24 check flight); it is dropped when its point has another reading that differs
    by more than STALE_M. Flat ground (the sea reads 0) repeats legitimately and is kept."""
    out = []
    for f in sorted(jdir.glob("*.probes.csv")):
        rows, prev = [], None
        with open(f, encoding="utf-8", newline="") as fh:
            for r in csv.DictReader(fh):
                try:
                    s, g = float(r["s"]), float(r["simGroundM"])
                except (KeyError, TypeError, ValueError):
                    continue
                if not (np.isfinite(s) and np.isfinite(g)):
                    continue
                rows.append((s, g, prev is not None and g == prev[1] and s != prev[0]))
                prev = (s, g)
        fresh: dict[float, list[float]] = {}
        for s, g, rep in rows:
            if not rep:
                fresh.setdefault(s, []).append(g)
        out += [(s, g) for s, g, rep in rows if not (rep and any(abs(x - g) > STALE_M for x in fresh.get(s, [])))]
    return out


def dz_grid(readings: list[tuple[float, float]], route: np.ndarray, geoid_m: float, length_m: float) -> dict:
    """route: [[s, lat, lon, groundEll], ...] (track.json's). Returns {stepM, dzM, probes, points, kept, ...}."""
    rs, rg = route[:, 0], route[:, 3]
    by_s: dict[float, list[float]] = {}
    for s, g in readings:
        by_s.setdefault(round(s, 1), []).append(g)
    pts = sorted((s, statistics.median(gs) + geoid_m - float(np.interp(s, rs, rg))) for s, gs in by_s.items())
    ss = np.array([p[0] for p in pts], float)
    dz = np.array([p[1] for p in pts], float)
    keep = np.ones(len(ss), bool)
    for i in range(len(ss)):
        near = np.abs(ss - ss[i]) <= WINDOW_M
        if near.sum() >= 3 and abs(dz[i] - float(np.median(dz[near]))) > OUTLIER_M:
            keep[i] = False
    ks, kd = ss[keep], np.clip(dz[keep], -CLAMP_M, CLAMP_M)
    n = int(np.floor(length_m / STEP_M)) + 1
    grid = np.full(n, np.nan)
    for k in range(n):
        near = np.abs(ks - k * STEP_M) <= NEAR_M
        if near.any():
            grid[k] = float(kd[near].mean())
    have = np.flatnonzero(~np.isnan(grid))
    for a, b in zip(have, have[1:]):  # straight across short gaps
        if 1 < b - a and (b - a) * STEP_M <= GAP_M:
            grid[a + 1:b] = np.interp(np.arange(a + 1, b), [a, b], [grid[a], grid[b]])
    sm = grid.copy()
    for k in range(n):  # 3-point smoothing over the cells that have a value
        w = [grid[j] for j in (k - 1, k, k + 1) if 0 <= j < n and not np.isnan(grid[j])]
        if not np.isnan(grid[k]):
            sm[k] = sum(w) / len(w)
    vals = [None if np.isnan(v) else round(float(v), 1) for v in sm]
    got = [v for v in vals if v is not None]
    return {"stepM": STEP_M, "dzM": vals, "probes": len(readings), "points": int(len(ss)), "kept": int(keep.sum()),
            "covered": round(len(got) / n, 3) if n else 0.0, "maxAbsDzM": round(max((abs(v) for v in got), default=0.0), 1)}


def export(jdir: Path, out: Path, track: dict, rail: dict, log=print, version: str | None = None) -> dict | None:
    """ground-<v>.json in the web package from the journey folder's probe readings; None (and older ground files left
    as they are) without readings. Returns manifest.ground {file, count, covered, maxAbsDzM}."""
    readings = read_probes(jdir)
    if not readings or not track.get("route"):
        return None
    geoid = float((rail.get("heightDatum") or {}).get("geoidOffsetM") or 0.0)
    route = np.array(track["route"], float)
    length = float(route[-1, 0])
    g = dz_grid(readings, route, geoid, length)
    name = f"ground-{version or time.strftime('%Y%m%dT%H%M%S')}.json"
    doc = {"format": FORMAT, **g, "geoidOffsetM": geoid,
           "source": "MSFS 2024 GROUND ALTITUDE under the route, read during the drone flight (gev-bridge ground probe)",
           "about": "dzM[k]: MSFS's ground minus track.json's route ground (ellipsoid) at s = k * stepM, metres; null: no "
                    "reading near (use 0). The player puts route-ground points at ground + dz."}
    tmp = out / (name + ".tmp")
    tmp.write_text(json.dumps(doc, separators=(",", ":")), encoding="utf-8")
    tmp.replace(out / name)
    for old in out.iterdir():
        if old.is_file() and NAME_RE.match(old.name) and old.name != name:
            old.unlink()
    log(f"ground: {g['probes']} readings at {g['points']} points, {g['kept']} kept; {g['covered'] * 100:.0f}% of the route "
        f"covered, |dz| up to {g['maxAbsDzM']} m ({name})")
    return {"file": name, "count": len(g["dzM"]), "covered": g["covered"], "maxAbsDzM": g["maxAbsDzM"]}


def current(out: Path) -> Path | None:
    """The local ground file the manifest names, else the newest, else None."""
    m = out / "manifest.json"
    if m.exists():
        try:
            f = (json.loads(m.read_text(encoding="utf-8")).get("ground") or {}).get("file")
        except (OSError, ValueError, AttributeError):
            f = None
        if f and (out / f).is_file():
            return out / f
    files = sorted(p for p in out.iterdir() if p.is_file() and NAME_RE.match(p.name)) if out.is_dir() else []
    return files[-1] if files else None


def stale(rels: list[str], keep: list[str]) -> list[str]:
    """Of a package's paths, the ground files other than the one kept."""
    return [r for r in rels if NAME_RE.match(r) and r not in keep]
